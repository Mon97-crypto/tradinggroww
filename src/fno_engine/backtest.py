"""Event-driven backtest: same strategy, planner, risk gate and exit logic as live, on index candles.

Option prices are modelled with Black-Scholes at a fixed IV (no smile, no IV crush), filled with
slippage. Treat results as optimistic: real fills, IV drops after breakouts and gaps are worse.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import equity, optsim, position
from .config import Config
from .data import by_day, synthetic_history
from .models import Candle, Position
from .planner import build_plan, choose_option
from .risk import RiskManager
from .strategy import OrbStrategy


@dataclass
class DayResult:
    day: date
    net: float
    trades: int
    note: str = ""


@dataclass
class Report:
    days: list[DayResult] = field(default_factory=list)
    trades: list[Position] = field(default_factory=list)
    refusals: dict[str, int] = field(default_factory=dict)

    def summary(self, cfg: Config) -> dict:
        nets = [d.net for d in self.days]
        traded = [d for d in self.days if d.trades]
        wins = [p for p in self.trades if p.net_pnl > 0]
        equity, peak, mdd = 0.0, 0.0, 0.0
        for n in nets:
            equity += n
            peak = max(peak, equity)
            mdd = min(mdd, equity - peak)
        hit = sum(1 for n in nets if n >= cfg.daily_profit_target)
        return {
            "sessions": len(nets),
            "sessions_traded": len(traded),
            "trades": len(self.trades),
            "win_rate": len(wins) / len(self.trades) if self.trades else 0.0,
            "net_pnl": round(sum(nets), 2),
            "charges": round(sum(p.charges for p in self.trades), 2),
            "avg_per_session": round(statistics.mean(nets), 2) if nets else 0.0,
            "expectancy_per_trade": round(sum(p.net_pnl for p in self.trades) / len(self.trades), 2) if self.trades else 0.0,
            "max_drawdown": round(mdd, 2),
            "days_target_hit": hit,
            "pct_days_target_hit": hit / len(nets) if nets else 0.0,
            "worst_day": round(min(nets), 2) if nets else 0.0,
            "best_day": round(max(nets), 2) if nets else 0.0,
            "return_on_capital": sum(nets) / cfg.capital,
        }


def run(candles: list[Candle], cfg: Config, slippage: float = 0.10) -> Report:
    rep = Report()
    risk = RiskManager(cfg)
    strat = OrbStrategy(cfg.strategy, cfg.market.session_open)
    stock = cfg.asset == "stock"
    step = timedelta(minutes=cfg.strategy.interval_minutes)
    for day, session in by_day(candles).items():
        if day.weekday() >= 5 or day in cfg.holidays:
            continue
        risk.new_day(day)
        strat.reset()
        pos: Position | None = None
        for i, c in enumerate(session):
            close_ts = c.ts + step  # decisions happen when the candle completes
            if pos is not None:
                if stock:
                    p_lo, p_hi, last = c.low, c.high, c.close
                else:
                    q = pos.plan.option
                    p_hi = optsim.reprice(q, c.high if q.right == "CE" else c.low, close_ts, cfg)
                    p_lo = optsim.reprice(q, c.low if q.right == "CE" else c.high, close_ts, cfg)
                    last = optsim.reprice(q, c.close, close_ts, cfg)
                reason = position.update(pos, cfg, close_ts, p_lo, p_hi, last)
                if reason is None and i == len(session) - 1:
                    reason = "square_off"
                if reason:
                    px = position.exit_price_for(pos, reason, last)
                    slip = 0.01 if stock else slippage
                    px = px - slip if reason in ("stop", "square_off") else px
                    net = position.close(pos, cfg, close_ts, max(0.05, px), reason)
                    risk.on_exit(pos.plan, net)
                    rep.trades.append(pos)
                    pos = None
                continue
            sig = strat.on_candles(session[: i + 1])
            if not sig:
                continue
            sig = type(sig)(close_ts, sig.side, sig.setup, sig.underlying_price, sig.underlying_stop, sig.reason)
            cash = cfg.capital + risk.state.realized
            if stock:
                plan, why = equity.build_plan(sig, equity.stock_quote(cfg.strategy.underlying, c.close), cfg, cash)
            else:
                opt = choose_option(sig, optsim.synthetic_chain(c.close, close_ts, cfg), cfg, cash)
                plan, why = build_plan(sig, opt, cfg, cash) if opt else (None, "no affordable option")
            if not plan:
                key = why.split("(")[0].split(" — ")[0].strip()
                rep.refusals[key] = rep.refusals.get(key, 0) + 1
                continue
            ok, why = risk.check(plan, close_ts)
            if not ok:
                key = why.split("(")[0].split("₹")[0].strip()
                rep.refusals[key] = rep.refusals.get(key, 0) + 1
                continue
            pos = position.open_position(plan, close_ts, plan.entry + (0.01 if stock else slippage))
            risk.on_entry(plan)
        s = risk.state
        rep.days.append(DayResult(day, round(s.realized, 2), s.trades, s.halted))
    return rep


def synthetic_for(cfg: Config, days: int, seed: int) -> list[Candle]:
    """Synthetic candles shaped for the configured market (NSE index or a US ETF)."""
    o, c = cfg.market.session_open, cfg.market.session_close
    minutes = (c.hour * 60 + c.minute) - (o.hour * 60 + o.minute)
    if cfg.asset == "stock":
        px = float(cfg.ibkr.get("synthetic_price", 28.0))
        return synthetic_history(days, open_px=px, seed=seed, open_hm=(o.hour, o.minute), minutes=minutes,
                                 daily_vol=0.011)
    return synthetic_history(days, seed=seed, open_hm=(o.hour, o.minute), minutes=minutes)
