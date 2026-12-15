"""Plain data types shared across the engine."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime


@dataclass(frozen=True)
class Candle:
    ts: datetime  # candle OPEN time, IST
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


@dataclass(frozen=True)
class OptionQuote:
    symbol: str        # broker trading symbol
    strike: float
    right: str         # "CE" / "PE"
    expiry: date
    ltp: float
    delta: float | None = None
    iv: float | None = None
    bid: float | None = None
    ask: float | None = None
    oi: float | None = None


@dataclass(frozen=True)
class Signal:
    ts: datetime
    side: str            # "LONG" (buy CE) or "SHORT" (buy PE)
    setup: str           # name used by the learning journal
    underlying_price: float
    underlying_stop: float
    reason: str


@dataclass
class TradePlan:
    signal: Signal
    option: OptionQuote
    lots: int
    qty: int
    entry: float
    stop: float
    target: float
    max_loss: float      # net rupees lost at the stop, costs included
    reward: float        # net rupees made at the target
    limit_reason: str    # which limit decided the size
    notes: list[str] = field(default_factory=list)


@dataclass
class Position:
    plan: TradePlan
    entry_ts: datetime
    entry_price: float
    stop: float
    target: float
    open: bool = True
    exit_ts: datetime | None = None
    exit_price: float | None = None
    exit_reason: str = ""
    net_pnl: float = 0.0
    charges: float = 0.0
