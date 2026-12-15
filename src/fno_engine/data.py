"""Candle data: CSV load/save and a synthetic NIFTY-like session generator for testing.

Synthetic data is a random walk with regime switches (trend vs chop days). It is for testing plumbing and
for measuring how much of a result is just costs + noise. It is NOT evidence that a strategy works —
only real data (e.g. `fno fetch` from Groww) can give that.
"""
from __future__ import annotations

import csv
import math
import random
from collections import OrderedDict
from datetime import date, datetime, timedelta
from pathlib import Path

from .models import Candle


def load_csv(path: str | Path) -> list[Candle]:
    out = []
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            out.append(Candle(datetime.fromisoformat(row["ts"]), float(row["open"]), float(row["high"]),
                              float(row["low"]), float(row["close"]), float(row.get("volume") or 0)))
    return sorted(out, key=lambda c: c.ts)


def save_csv(candles: list[Candle], path: str | Path) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["ts", "open", "high", "low", "close", "volume"])
        for c in candles:
            w.writerow([c.ts.isoformat(), c.open, c.high, c.low, c.close, c.volume])


def by_day(candles: list[Candle]) -> "OrderedDict[date, list[Candle]]":
    days: OrderedDict[date, list[Candle]] = OrderedDict()
    for c in candles:
        days.setdefault(c.ts.date(), []).append(c)
    return days


def trading_days(start: date, n: int, holidays: frozenset[date] = frozenset()) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5 and d not in holidays:
            out.append(d)
        d += timedelta(days=1)
    return out


def synthetic_session(day: date, open_px: float, rng: random.Random, interval: int = 5,
                      daily_vol: float = 0.009, open_hm: tuple[int, int] = (9, 15),
                      minutes: int = 375) -> list[Candle]:
    """One session (default NSE 09:15–15:30). daily_vol ≈ NIFTY's ~0.9% daily stdev."""
    n = minutes // interval
    sub = 5  # sub-steps per candle for realistic highs/lows
    step_vol = daily_vol / math.sqrt(n * sub)
    regime = rng.random()
    drift = 0.0
    if regime < 0.30:  # trend day
        drift = rng.choice([-1, 1]) * daily_vol * rng.uniform(0.6, 1.4) / (n * sub)
    elif regime > 0.85:  # high-vol chop
        step_vol *= 1.5
    px, out, t = open_px * (1 + rng.gauss(0, daily_vol / 3)), [], datetime.combine(day, datetime.min.time()).replace(hour=open_hm[0], minute=open_hm[1])
    for _ in range(n):
        o = hi = lo = px
        for _ in range(sub):
            px *= math.exp(drift + rng.gauss(0, step_vol))
            hi, lo = max(hi, px), min(lo, px)
        out.append(Candle(t, round(o, 2), round(hi, 2), round(lo, 2), round(px, 2)))
        t += timedelta(minutes=interval)
    return out


def synthetic_history(days: int, start: date = date(2026, 1, 5), open_px: float = 25800.0,
                      seed: int = 7, interval: int = 5, open_hm: tuple[int, int] = (9, 15),
                      minutes: int = 375, daily_vol: float = 0.009) -> list[Candle]:
    rng = random.Random(seed)
    out, px = [], open_px
    for d in trading_days(start, days):
        s = synthetic_session(d, px, rng, interval, daily_vol, open_hm, minutes)
        out.extend(s)
        px = s[-1].close
    return out
