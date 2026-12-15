"""Paper executor: fills at the requested limit plus slippage, tracks cash. The default — no real money moves."""
from __future__ import annotations

import itertools

from .base import Executor, Fill


class PaperExecutor(Executor):
    def __init__(self, capital: float, slippage: float = 0.10):
        self._cash = capital
        self.slippage = slippage  # rupees of premium lost per fill (bid/ask + latency)
        self._ids = itertools.count(1)
        self.fills: list[tuple[str, str, int, float]] = []

    def cash(self) -> float:
        return self._cash

    def buy(self, symbol: str, qty: int, limit: float) -> Fill | None:
        px = round(limit + self.slippage, 2)
        if px * qty > self._cash:
            return None
        self._cash -= px * qty
        self.fills.append(("BUY", symbol, qty, px))
        return Fill(f"PAPER-{next(self._ids)}", px, qty)

    def sell(self, symbol: str, qty: int, limit: float, ref: float | None = None) -> Fill | None:
        # A marketable sell limit fills near the bid, not at the limit: use the reference price.
        px = round(max(0.05, (ref if ref is not None else limit) - self.slippage), 2)
        self._cash += px * qty
        self.fills.append(("SELL", symbol, qty, px))
        return Fill(f"PAPER-{next(self._ids)}", px, qty)
