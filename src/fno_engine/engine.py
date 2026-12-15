"""Live / paper trading loop on real Groww market data.

Polls every `poll_seconds`. Decisions are taken only on COMPLETED candles. Kill switch: create the file
data/KILL and the engine flattens any open position and exits on its next poll.
"""
from __future__ import annotations

import time as _time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import equity, position
from .broker.base import Executor, MarketData
from .config import Config
from .journal import Journal, paused_setups
from .models import Position
from .optsim import next_expiry
from .planner import build_plan, choose_option, tick_down
from .risk import RiskManager
from .strategy import OrbStrategy

KILL = Path(__file__).resolve().parents[2] / "data" / "KILL"
EXIT_BUFFER = 1.0  # sell limit this far below LTP so exits fill


def market_clock(tz: str):
    zone = ZoneInfo(tz)
    return lambda: datetime.now(zone).replace(tzinfo=None)


class Engine:
    def __init__(self, cfg: Config, md: MarketData, ex: Executor, journal: Journal,
                 clock=None, poll_seconds: int = 15, log=print):
        self.cfg, self.md, self.ex, self.journal = cfg, md, ex, journal
        self.clock = clock or market_clock(cfg.market.timezone)
        self.poll, self.log = poll_seconds, log
        self.sleep = getattr(md, "sleep", _time.sleep)
        self.risk = RiskManager(cfg, paused_setups(journal.rows(), cfg))
        self.strat = OrbStrategy(cfg.strategy, cfg.market.session_open)
        self.pos: Position | None = None
        self.protect_id: str | None = None
        self.last_candle_ts = None

    def run(self) -> None:
        start = self.clock()
        self.risk.new_day(start.date())
        if self.risk.paused_setups:
            self.log(f"learning guard: paused setups {sorted(self.risk.paused_setups)}")
        c = self.cfg.cur
        self.log(f"[{self.cfg.broker.upper()} {self.cfg.mode.upper()}] engine started {start:%Y-%m-%d %H:%M} "
                 f"({self.cfg.market.timezone}), {self.cfg.strategy.underlying}, capital {c}{self.cfg.capital:,.2f}, "
                 f"target {c}{self.cfg.daily_profit_target:.2f}, daily loss limit {c}{self.cfg.risk.daily_loss_limit:.2f}")
        while True:
            now = self.clock()
            if KILL.exists():
                self.log("KILL file found — flattening and stopping")
                self._exit(now, "kill_switch")
                break
            try:
                self.step(now)
            except Exception as e:  # never die holding a position silently
                self.log(f"error: {e!r}")
            if self.pos is None and (now.time() >= self.cfg.risk.square_off or self.risk.state.halted):
                break
            self.sleep(self.poll)
        s = self.risk.state
        self.log(f"day done: net {self.cfg.cur}{s.realized:.2f} over {s.trades} trade(s). {s.halted}")

    def step(self, now: datetime) -> None:
        if self.pos is not None:
            self._manage(now)
            return
        if now.time() > self.cfg.risk.entry_end:
            return
        iv = self.cfg.strategy.interval_minutes
        o = self.cfg.market.session_open
        sess_start = now.replace(hour=o.hour, minute=o.minute, second=0, microsecond=0)
        candles = self.md.spot_candles(self.cfg.strategy.underlying, sess_start, now, iv)
        candles = [c for c in candles if c.ts.date() == now.date() and c.ts + timedelta(minutes=iv) <= now]
        if not candles or candles[-1].ts == self.last_candle_ts:
            return
        self.last_candle_ts = candles[-1].ts
        sig = self.strat.on_candles(candles)
        if sig:
            self._try_enter(sig, now)

    def _try_enter(self, sig, now: datetime) -> None:
        self.log(f"{now:%H:%M} SIGNAL {sig.side}: {sig.reason}")
        if self.cfg.asset == "stock":
            und = self.cfg.strategy.underlying
            plan, why = equity.build_plan(sig, equity.stock_quote(und, self.md.spot_ltp(und)), self.cfg, self.ex.cash())
            return self._submit(plan, why, now)
        und = self.cfg.strategy.underlying
        exps = [e for e in self.md.expiries(und) if e > now.date()]
        want = next_expiry(now.date(), self.cfg.instrument, self.cfg.holidays)
        expiry = min(exps, key=lambda e: abs((e - want).days)) if exps else want
        chain = self.md.option_chain(und, expiry)
        cash = self.ex.cash()
        opt = choose_option(sig, chain, self.cfg, cash)
        if not opt:
            self.log("  skip: no option with enough delta fits the capital cap")
            return
        plan, why = build_plan(sig, opt, self.cfg, cash)
        self._submit(plan, why, now)

    def _ltp(self, symbol: str) -> float | None:
        return self.md.spot_ltp(symbol) if self.cfg.asset == "stock" else self.md.option_ltp(symbol)

    def _submit(self, plan, why: str, now: datetime) -> None:
        c = self.cfg.cur
        if not plan:
            self.log(f"  skip: {why}")
            return
        ok, why = self.risk.check(plan, now)
        if not ok:
            self.log(f"  BLOCKED by risk: {why}")
            return
        self.log(f"  PLAN {plan.option.symbol} x{plan.qty} entry {plan.entry:.2f} "
                 f"stop {plan.stop:.2f} target {plan.target:.2f} | risk {c}{plan.max_loss:.2f} reward {c}{plan.reward:.2f} "
                 f"| size set by {plan.limit_reason}; " + "; ".join(plan.notes))
        fill = self.ex.buy(plan.option.symbol, plan.qty, plan.entry)
        if not fill:
            self.log("  entry not filled / not confirmed — no position")
            return
        if fill.qty != plan.qty:  # partial fill: shrink the plan to what we actually hold
            self.log(f"  partial fill {fill.qty}/{plan.qty}")
            plan.max_loss = round(plan.max_loss * fill.qty / plan.qty, 2)
            plan.reward = round(plan.reward * fill.qty / plan.qty, 2)
            plan.qty = fill.qty
        self.pos = position.open_position(plan, now, fill.price)
        self.risk.on_entry(plan)
        self.protect_id = self.ex.protect(plan.option.symbol, plan.qty, plan.stop)
        self.log(f"  FILLED @ {fill.price:.2f}" + (f", exchange stop {self.protect_id}" if self.protect_id else ""))

    def _manage(self, now: datetime) -> None:
        pos = self.pos
        if self.ex.is_flat(pos.plan.option.symbol):
            self._exit(now, "stop")  # the exchange-side stop fired between polls
            return
        ltp = self._ltp(pos.plan.option.symbol)
        if ltp is None:
            return
        old_stop = pos.stop
        reason = position.update(pos, self.cfg, now, ltp, ltp, ltp)
        if reason:
            self._exit(now, reason, ltp)
        elif pos.stop != old_stop:
            self.log(f"{now:%H:%M} stop trailed {old_stop:.2f} -> {pos.stop:.2f} (breakeven after charges)")
            self.ex.move_protection(self.protect_id, pos.plan.option.symbol, pos.plan.qty, pos.stop)

    def _exit(self, now: datetime, reason: str, ltp: float | None = None) -> None:
        pos = self.pos
        if pos is None:
            return
        ltp = ltp if ltp is not None else self._ltp(pos.plan.option.symbol) or pos.stop
        self.ex.cancel_protection(self.protect_id)
        buffer = max(0.02, ltp * 0.002) if self.cfg.asset == "stock" else EXIT_BUFFER
        fill = self.ex.sell(pos.plan.option.symbol, pos.plan.qty, round(tick_down(max(0.05, ltp - buffer)), 2), ref=ltp)
        if not fill:
            self.log("!! EXIT NOT FILLED — check the Groww app NOW and close the position manually")
            return
        net = position.close(pos, self.cfg, now, fill.price, reason)
        self.risk.on_exit(pos.plan, net)
        self.journal.record(pos)
        c = self.cfg.cur
        self.log(f"{now:%H:%M} EXIT {reason} @ {fill.price:.2f} net {c}{net:.2f} (charges {c}{pos.charges:.2f}) "
                 f"| day {c}{self.risk.state.realized:.2f}")
        self.pos, self.protect_id = None, None
