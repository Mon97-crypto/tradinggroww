"""Expiry selection and a Black-Scholes option chain for backtests (no historical option data needed)."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from . import greeks as G
from .config import Config, Instrument
from .models import OptionQuote


def next_expiry(d: date, inst: Instrument, holidays: frozenset[date] = frozenset(), skip_today: bool = True) -> date:
    """Next weekly expiry (monthly-only instruments: last expiry-weekday of month, Tuesday default).

    skip_today=True: on expiry day itself, trade the NEXT expiry — same-day options lose value too fast
    for a small account to survive normal noise.
    """
    wd = inst.weekly_expiry_weekday if inst.weekly_expiry_weekday >= 0 else 1
    cand = d + timedelta(days=1 if skip_today else 0)
    while True:
        if cand.weekday() == wd:
            if inst.weekly_expiry_weekday >= 0 or (cand + timedelta(days=7)).month != cand.month:
                e = cand
                while e in holidays or e.weekday() >= 5:  # holiday -> previous trading day
                    e -= timedelta(days=1)
                if e >= d + timedelta(days=1 if skip_today else 0):
                    return e
        cand += timedelta(days=1)


def trading_days_between(a: date, b: date, holidays: frozenset[date] = frozenset()) -> int:
    n, d = 0, a + timedelta(days=1)
    while d <= b:
        if d.weekday() < 5 and d not in holidays:
            n += 1
        d += timedelta(days=1)
    return n


def years_left(now: datetime, expiry: date, holidays: frozenset[date] = frozenset()) -> float:
    mins_left = max(0.0, (now.replace(hour=15, minute=30) - now).total_seconds() / 60)
    return G.years_to_expiry(mins_left, trading_days_between(now.date(), expiry, holidays))


def synthetic_chain(spot: float, now: datetime, cfg: Config, width: int = 12) -> list[OptionQuote]:
    inst, iv = cfg.instrument, cfg.strategy.assumed_iv
    exp = next_expiry(now.date(), inst, cfg.holidays)
    t = years_left(now, exp, cfg.holidays)
    atm = round(spot / inst.strike_step) * inst.strike_step
    out = []
    for i in range(-width, width + 1):
        k = atm + i * inst.strike_step
        for right in ("CE", "PE"):
            p = max(0.05, round(G.price(spot, k, t, iv, right), 2))
            out.append(OptionQuote(f"{inst.name}{exp:%y%m%d}{int(k)}{right}", k, right, exp, p,
                                   round(G.delta(spot, k, t, iv, right), 3), iv, p - 0.05, p + 0.05))
    return out


def reprice(q: OptionQuote, spot: float, now: datetime, cfg: Config) -> float:
    t = years_left(now, q.expiry, cfg.holidays)
    return max(0.05, G.price(spot, q.strike, t, q.iv or cfg.strategy.assumed_iv, q.right))
