"""Broker interfaces: market data and order execution are separate, so paper trading can use real Groww data."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime

from ..models import Candle, OptionQuote


class MarketData(ABC):
    @abstractmethod
    def spot_candles(self, underlying: str, start: datetime, end: datetime, interval_min: int) -> list[Candle]: ...

    @abstractmethod
    def spot_ltp(self, underlying: str) -> float: ...

    @abstractmethod
    def expiries(self, underlying: str) -> list[date]: ...

    @abstractmethod
    def option_chain(self, underlying: str, expiry: date) -> list[OptionQuote]: ...

    @abstractmethod
    def option_ltp(self, symbol: str) -> float: ...


@dataclass
class Fill:
    order_id: str
    price: float
    qty: int


class Executor(ABC):
    @abstractmethod
    def cash(self) -> float: ...

    @abstractmethod
    def buy(self, symbol: str, qty: int, limit: float) -> Fill | None: ...

    @abstractmethod
    def sell(self, symbol: str, qty: int, limit: float, ref: float | None = None) -> Fill | None:
        """`limit` is marketable (below LTP); `ref` is the LTP it was derived from."""

    def protect(self, symbol: str, qty: int, stop: float) -> str | None:
        """Place an exchange-side stop so the position is protected even if the engine dies."""
        return None

    def move_protection(self, order_id: str | None, symbol: str, qty: int, stop: float) -> None:
        return None

    def cancel_protection(self, order_id: str | None) -> None:
        return None

    def is_flat(self, symbol: str) -> bool | None:
        """True if the broker shows no position (e.g. the exchange stop fired). None = unknown."""
        return None
