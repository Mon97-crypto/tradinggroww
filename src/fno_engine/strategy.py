"""Opening-range breakout with trend + VWAP confirmation (NIFTY index by default; any symbol works).

Rules (all on COMPLETED candles):
  * Opening range = high/low of the first `opening_range_minutes` after the session open.
  * Skip the day if the range is too narrow (chop) or too wide (stop too far).
  * LONG  (buy CE): a candle closes above the range high, above VWAP, with EMA fast > EMA slow.
  * SHORT (buy PE): a candle closes below the range low, below VWAP, with EMA fast < EMA slow.
  * Underlying stop = the TIGHTER of the opening-range midpoint and close ∓ stop_atr_mult × ATR(14).
    (One NIFTY lot is large for a small account; a wide structural stop would not fit the rupee risk.)
  * One signal per direction per day; a failed breakout is not chased.
"""
from __future__ import annotations

from datetime import time

from .config import Strategy
from .indicators import atr, ema, vwap
from .models import Candle, Signal

SESSION_OPEN = time(9, 15)


class OrbStrategy:
    name = "orb_vwap_ema"

    def __init__(self, cfg: Strategy, session_open: time = SESSION_OPEN):
        self.cfg = cfg
        self.session_open = session_open
        self.fired: set[str] = set()

    def reset(self) -> None:
        self.fired.clear()

    def opening_range(self, candles: list[Candle]) -> tuple[float, float] | None:
        n = self.cfg.opening_range_minutes // self.cfg.interval_minutes
        first = [c for c in candles if c.ts.time() >= self.session_open][:n]
        if len(first) < n:
            return None
        return max(c.high for c in first), min(c.low for c in first)

    def on_candles(self, candles: list[Candle]) -> Signal | None:
        """Call after every completed candle with the whole session so far."""
        rng = self.opening_range(candles)
        n_or = self.cfg.opening_range_minutes // self.cfg.interval_minutes
        if rng is None or len(candles) <= n_or:
            return None
        hi, lo = rng
        width = hi - lo
        if not (self.cfg.min_range_points <= width <= self.cfg.max_range_points):
            return None
        closes = [c.close for c in candles]
        ef, es, vw = ema(closes, self.cfg.ema_fast), ema(closes, self.cfg.ema_slow), vwap(candles)
        c, mid = candles[-1], (hi + lo) / 2
        a = atr(candles)[-1] * self.cfg.stop_atr_mult
        if "LONG" not in self.fired and c.close > hi and ef[-1] > es[-1] and (
                not self.cfg.require_vwap or c.close > vw[-1]):
            self.fired.add("LONG")
            return Signal(c.ts, "LONG", self.name, c.close, max(mid, c.close - a),
                          f"close {c.close:.1f} > OR high {hi:.1f}, EMA{self.cfg.ema_fast}>EMA{self.cfg.ema_slow}, > VWAP {vw[-1]:.1f}")
        if "SHORT" not in self.fired and c.close < lo and ef[-1] < es[-1] and (
                not self.cfg.require_vwap or c.close < vw[-1]):
            self.fired.add("SHORT")
            return Signal(c.ts, "SHORT", self.name, c.close, min(mid, c.close + a),
                          f"close {c.close:.1f} < OR low {lo:.1f}, EMA{self.cfg.ema_fast}<EMA{self.cfg.ema_slow}, < VWAP {vw[-1]:.1f}")
        return None
