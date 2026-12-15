"""Live / paper trading loop on real Groww market data.

Polls every `poll_seconds`. Decisions are taken only on COMPLETED candles. Kill switch: create the file
data/KILL and the engine flattens any open position and exits on its next poll.
"""
from __future__ import annotations

import time as _time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import position
from .broker.base import Executor, MarketData
from .config import Config
from .journal import Journal, paused_setups
from .models import Position
from .optsim import next_expiry
from .planner import build_plan, choose_option, tick_down
from .risk import RiskManager
from .strategy import OrbStrategy

IST = ZoneInfo("Asia/Kolkata")
KILL = Path(__file__).resolve().parents[2] / "data" / "KILL"
EXIT_BUFFER = 1.0  # sell limit this far below LTP so exits fill


def now_ist() -> datetime:
    return datetime.now(IST).replace(tzinfo=None)


class Engine:
    def __init__(self, cfg: Config, md: MarketData, ex: Executor, journal: Journal,
                 clock=now_ist, poll_seconds: int = 15, log=print):
        self.cfg, self.md, self.ex, self.journal = cfg, md, ex, journal
        self.clock, self.poll, self.log = clock, poll_seconds, log
        self.risk = RiskManager(cfg, paused_setups(journal.rows(), cfg))
        self.strat = OrbStrategy(cfg.strategy)
        self.pos: Position | None = None
        self.protect_id: str | None = None
        self.last_candle_ts = None

    def run(self) -> None:
        start = self.clock()
        self.risk.new_day(start.date())
        if self.risk.paused_setups:
            self.log(f"learning guard: paused setups {sorted(self.risk.paused_setups)}")
        self.log(f"[{self.cfg.mode.upper()}] engine started {start:%Y-%m-%d %H:%M} IST, capital ₹{self.cfg.capital:,.0f}, "
                 f"target ₹{self.cfg.daily_profit_target:.0f}, daily loss limit ₹{self.cfg.risk.daily_loss_limit:.0f}")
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
            _time.sleep(self.poll)
        s = self.risk.state
        self.log(f"day done: net ₹{s.realized:.2f} over {s.trades} trade(s). {s.halted}")

    def step(self, now: datetime) -> None:
        if self.pos is not None:
            self._manage(now)
            return
        if now.time() > self.cfg.risk.entry_end:
            return
        iv = self.cfg.strategy.interval_minutes
        sess_start = now.replace(hour=9, minute=15, second=0, microsecond=0)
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
        if not plan:
            self.log(f"  skip: {why}")
            return
        ok, why = self.risk.check(plan, now)
        if not ok:
            self.log(f"  BLOCKED by risk: {why}")
            return
        self.log(f"  PLAN {plan.option.symbol} x{plan.qty} ({plan.lots} lot) entry {plan.entry:.2f} "
                 f"stop {plan.stop:.2f} target {plan.target:.2f} | risk ₹{plan.max_loss:.0f} reward ₹{plan.reward:.0f} "
                 f"| size set by {plan.limit_reason}; " + "; ".join(plan.notes))
        fill = self.ex.buy(plan.option.symbol, plan.qty, plan.entry)
        if not fill:
            self.log("  entry not filled / not confirmed — no position")
            return
        self.pos = position.open_position(plan, now, fill.price)
        self.risk.on_entry(plan)
        self.protect_id = self.ex.protect(plan.option.symbol, plan.qty, plan.stop)
        self.log(f"  FILLED @ {fill.price:.2f}" + (f", exchange stop {self.protect_id}" if self.protect_id else ""))

    def _manage(self, now: datetime) -> None:
        pos = self.pos
        ltp = self.md.option_ltp(pos.plan.option.symbol)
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
        ltp = ltp if ltp is not None else self.md.option_ltp(pos.plan.option.symbol) or pos.stop
        self.ex.cancel_protection(self.protect_id)
        fill = self.ex.sell(pos.plan.option.symbol, pos.plan.qty, tick_down(max(0.05, ltp - EXIT_BUFFER)), ref=ltp)
        if not fill:
            self.log("!! EXIT NOT FILLED — check the Groww app NOW and close the position manually")
            return
        net = position.close(pos, self.cfg, now, fill.price, reason)
        self.risk.on_exit(pos.plan, net)
        self.journal.record(pos)
        self.log(f"{now:%H:%M} EXIT {reason} @ {fill.price:.2f} net ₹{net:.2f} (charges ₹{pos.charges:.2f}) "
                 f"| day ₹{self.risk.state.realized:.2f}")
        self.pos, self.protect_id = None, None
