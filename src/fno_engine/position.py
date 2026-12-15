"""Exit management shared by the backtester and the live loop, so both behave identically."""
from __future__ import annotations

from datetime import datetime

from . import costs as C
from .config import Config
from .models import Position, TradePlan


def open_position(plan: TradePlan, ts: datetime, fill: float) -> Position:
    return Position(plan, ts, fill, plan.stop, plan.target)


def update(pos: Position, cfg: Config, ts: datetime, low: float, high: float, last: float) -> str | None:
    """Feed the option's price range since the last update. Returns an exit reason or None.

    Conservative ordering inside one bar: the stop is assumed to be hit before the target.
    """
    if not pos.open:
        return None
    if low <= pos.stop:
        return "stop" if pos.stop < pos.entry_price else "breakeven_stop"
    if high >= pos.target:
        return "target"
    if ts.time() >= cfg.risk.square_off:
        return "square_off"
    risk = pos.plan.entry - pos.plan.stop
    if high >= pos.entry_price + cfg.strategy.trail_to_breakeven_at_r * risk:
        be = C.breakeven_exit(pos.entry_price, pos.plan.qty, cfg.costs)
        if be > pos.stop:
            pos.stop = be
    return None


def exit_price_for(pos: Position, reason: str, last: float) -> float:
    if reason in ("stop", "breakeven_stop"):
        return pos.stop
    if reason == "target":
        return pos.target
    return last


def close(pos: Position, cfg: Config, ts: datetime, price: float, reason: str) -> float:
    ch = C.round_trip(pos.entry_price, price, pos.plan.qty, cfg.costs)
    pos.open, pos.exit_ts, pos.exit_price, pos.exit_reason = False, ts, price, reason
    pos.charges = round(ch.total, 2)
    pos.net_pnl = round((price - pos.entry_price) * pos.plan.qty - ch.total, 2)
    return pos.net_pnl
