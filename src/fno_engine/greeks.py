"""Black-Scholes pricing, greeks and implied volatility for European index options (NSE index options are European)."""
from __future__ import annotations

import math

RISK_FREE = 0.065  # ~ Indian 91-day T-bill


def _ncdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _npdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)


def _d1d2(s: float, k: float, t: float, iv: float, r: float) -> tuple[float, float]:
    v = iv * math.sqrt(t)
    d1 = (math.log(s / k) + (r + 0.5 * iv * iv) * t) / v
    return d1, d1 - v


def price(s: float, k: float, t: float, iv: float, right: str, r: float = RISK_FREE) -> float:
    """t in years. right: 'CE' or 'PE'. Returns intrinsic value at/after expiry."""
    if t <= 0 or iv <= 0:
        return max(0.0, s - k) if right == "CE" else max(0.0, k - s)
    d1, d2 = _d1d2(s, k, t, iv, r)
    if right == "CE":
        return s * _ncdf(d1) - k * math.exp(-r * t) * _ncdf(d2)
    return k * math.exp(-r * t) * _ncdf(-d2) - s * _ncdf(-d1)


def delta(s: float, k: float, t: float, iv: float, right: str, r: float = RISK_FREE) -> float:
    if t <= 0 or iv <= 0:
        itm = s > k if right == "CE" else s < k
        return (1.0 if itm else 0.0) * (1 if right == "CE" else -1)
    d1, _ = _d1d2(s, k, t, iv, r)
    return _ncdf(d1) if right == "CE" else _ncdf(d1) - 1.0


def gamma(s: float, k: float, t: float, iv: float, r: float = RISK_FREE) -> float:
    if t <= 0 or iv <= 0:
        return 0.0
    d1, _ = _d1d2(s, k, t, iv, r)
    return _npdf(d1) / (s * iv * math.sqrt(t))


def theta_per_day(s: float, k: float, t: float, iv: float, right: str, r: float = RISK_FREE) -> float:
    if t <= 0 or iv <= 0:
        return 0.0
    d1, d2 = _d1d2(s, k, t, iv, r)
    first = -s * _npdf(d1) * iv / (2 * math.sqrt(t))
    if right == "CE":
        th = first - r * k * math.exp(-r * t) * _ncdf(d2)
    else:
        th = first + r * k * math.exp(-r * t) * _ncdf(-d2)
    return th / 365.0


def vega(s: float, k: float, t: float, iv: float, r: float = RISK_FREE) -> float:
    if t <= 0 or iv <= 0:
        return 0.0
    d1, _ = _d1d2(s, k, t, iv, r)
    return s * _npdf(d1) * math.sqrt(t) / 100.0  # per 1 vol point


def implied_vol(mkt: float, s: float, k: float, t: float, right: str, r: float = RISK_FREE) -> float | None:
    intrinsic = max(0.0, s - k) if right == "CE" else max(0.0, k - s)
    if t <= 0 or mkt <= intrinsic:
        return None
    lo, hi = 1e-4, 5.0
    for _ in range(100):
        mid = (lo + hi) / 2
        if price(s, k, t, mid, right, r) > mkt:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def years_to_expiry(minutes_left_in_session: float, trading_days_after_today: int) -> float:
    """Time to expiry in years on a trading-time clock (375 min/session, 252 sessions/yr)."""
    sessions = trading_days_after_today + max(0.0, minutes_left_in_session) / 375.0
    return max(sessions, 1e-6) / 252.0
