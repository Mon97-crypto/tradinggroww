"""Intraday indicators computed on completed candles only (no look-ahead)."""
from __future__ import annotations

from .models import Candle


def ema(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    k = 2 / (period + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def vwap(candles: list[Candle]) -> list[float]:
    """Session VWAP. Index candles carry no volume, so fall back to a typical-price running mean."""
    out, pv, vol, n, tp_sum = [], 0.0, 0.0, 0, 0.0
    for c in candles:
        tp = (c.high + c.low + c.close) / 3
        n += 1
        tp_sum += tp
        if c.volume > 0:
            pv += tp * c.volume
            vol += c.volume
        out.append(pv / vol if vol > 0 else tp_sum / n)
    return out


def atr(candles: list[Candle], period: int = 14) -> list[float]:
    out, prev_close, val = [], None, None
    for c in candles:
        tr = c.high - c.low if prev_close is None else max(
            c.high - c.low, abs(c.high - prev_close), abs(c.low - prev_close))
        val = tr if val is None else (val * (period - 1) + tr) / period
        out.append(val)
        prev_close = c.close
    return out


def rsi(values: list[float], period: int = 14) -> list[float]:
    out, gain, loss = [50.0], 0.0, 0.0
    for i in range(1, len(values)):
        ch = values[i] - values[i - 1]
        g, l = max(ch, 0.0), max(-ch, 0.0)
        if i <= period:
            gain += g / period
            loss += l / period
        else:
            gain = (gain * (period - 1) + g) / period
            loss = (loss * (period - 1) + l) / period
        out.append(100.0 if loss == 0 else 100 - 100 / (1 + gain / loss))
    return out
