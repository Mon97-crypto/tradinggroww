"""TradePlan for a long-only cash stock/ETF trade (IBKR profile).

Long only: under India's LRS a resident may buy foreign shares with their own money, but may not short,
use margin or trade derivatives abroad. So a SHORT signal is skipped, not flipped into a short sale.
"""
from __future__ import annotations

import math

from . import costs as C
from .config import Config
from .models import OptionQuote, Signal, TradePlan

CENT = 0.01


def cents_down(p: float) -> float:
    return math.floor(p / CENT + 1e-9) * CENT


def cents_up(p: float) -> float:
    return math.ceil(p / CENT - 1e-9) * CENT


def stock_quote(symbol: str, last: float, bid: float | None = None, ask: float | None = None) -> OptionQuote:
    """Stocks reuse OptionQuote with right='STK' (no strike/expiry/greeks)."""
    return OptionQuote(symbol, 0.0, "STK", None, last, 1.0, None, bid, ask)


def build_plan(signal: Signal, quote: OptionQuote, cfg: Config, cash: float) -> tuple[TradePlan | None, str]:
    if signal.side != "LONG":
        return None, "short signals skipped (cash account, long only)"
    r, costs, cur = cfg.risk, cfg.costs, cfg.cur
    entry = cents_up(quote.ask or quote.ltp)
    stop = cents_down(signal.underlying_stop)
    if stop >= entry or entry - stop < max(0.02, entry * 0.0005):
        return None, f"stop {stop:.2f} too close to entry {entry:.2f} to survive the spread"
    budget = min(cash, cfg.capital * r.max_capital_per_trade)
    by_cap = int(budget // entry)
    if by_cap < 1:
        return None, f"one share ({cur}{entry:.2f}) exceeds the capital cap {cur}{budget:.2f}"
    qty, decided = by_cap, "capital cap" if budget < cash else "cash"
    while qty >= 1 and -C.net_pnl(entry, stop, qty, costs) > r.max_loss_per_trade:
        qty -= 1
        decided = "max loss per trade"
    if qty < 1:
        return None, f"even 1 share loses more than {cur}{r.max_loss_per_trade:.2f} at the stop (charges included)"
    max_loss = -C.net_pnl(entry, stop, qty, costs)
    gross_t = entry + cfg.strategy.target_r * (entry - stop)
    net_t = C.exit_for_net(entry, qty, r.min_reward_risk * max_loss, costs)
    target = cents_up(max(gross_t, net_t))
    if target > entry * 1.04:
        return None, (f"target {target:.2f} needs +{target / entry - 1:.1%} intraday — charges "
                      f"({cur}{C.round_trip(entry, entry, qty, costs).total:.2f} round trip) are too large for this size")
    reward = C.net_pnl(entry, target, qty, costs)
    be = C.breakeven_exit(entry, qty, costs)
    notes = [f"breakeven exit after charges: {be:.2f} (+{be - entry:.2f})"]
    return TradePlan(signal, quote, 1, qty, entry, stop, target, round(max_loss, 2), round(reward, 2),
                     decided, notes), ""
