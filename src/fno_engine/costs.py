"""Exact-ish charges for an F&O round trip on Groww (brokerage + STT + exchange + SEBI + stamp + GST).

Every P&L number the engine reports is NET of these. Costs are the single biggest reason a
small account loses money in F&O, so they are modelled first, not as an afterthought.
"""
from __future__ import annotations

from dataclasses import dataclass

from .config import Costs, IbkrCosts


@dataclass(frozen=True)
class Charges:
    brokerage: float
    stt: float
    exchange: float
    sebi: float
    stamp: float
    gst: float

    @property
    def total(self) -> float:
        return self.brokerage + self.stt + self.exchange + self.sebi + self.stamp + self.gst


def _ibkr_commission(price: float, qty: float, c: IbkrCosts) -> float:
    value = price * qty
    return min(max(c.min_per_order, c.per_share * qty), c.max_pct_of_value * value) + c.third_party_per_share * qty


def round_trip(buy_price: float, sell_price: float, qty: int, costs: Costs | IbkrCosts,
               kind: str = "option") -> Charges:
    """Charges for one buy order and one sell order of `qty` units (options: price = premium).

    With IbkrCosts: brokerage = IBKR commission both sides, exchange = SEC fee + FINRA TAF on the sell.
    """
    if isinstance(costs, IbkrCosts):
        comm = _ibkr_commission(buy_price, qty, costs) + _ibkr_commission(sell_price, qty, costs)
        reg = sell_price * qty * costs.sec_fee_rate + min(costs.finra_taf_max, qty * costs.finra_taf_per_share)
        return Charges(comm, 0.0, reg, 0.0, 0.0, 0.0)
    if kind not in ("option", "future"):
        raise ValueError("kind must be 'option' or 'future'")
    buy_val, sell_val = buy_price * qty, sell_price * qty
    turnover = buy_val + sell_val
    brokerage = 2 * costs.brokerage_per_order
    if kind == "option":
        stt = sell_val * costs.stt_options_sell
        exch = turnover * costs.exchange_options
        stamp = buy_val * costs.stamp_options_buy
    else:
        stt = sell_val * costs.stt_futures_sell
        exch = turnover * costs.exchange_futures
        stamp = buy_val * costs.stamp_futures_buy
    sebi = turnover * costs.sebi_per_crore / 1e7
    gst = (brokerage + exch + sebi) * costs.gst
    return Charges(brokerage, stt, exch, sebi, stamp, gst)


def net_pnl(buy_price: float, sell_price: float, qty: int, costs: Costs, kind: str = "option") -> float:
    return (sell_price - buy_price) * qty - round_trip(buy_price, sell_price, qty, costs, kind).total


def breakeven_exit(buy_price: float, qty: int, costs: Costs, kind: str = "option") -> float:
    """Lowest sell price at which a long round trip nets >= 0 (bisection; costs are ~linear)."""
    lo, hi = buy_price, buy_price * 1.5 + 100
    for _ in range(60):
        mid = (lo + hi) / 2
        if net_pnl(buy_price, mid, qty, costs, kind) >= 0:
            hi = mid
        else:
            lo = mid
    return hi


def exit_for_net(buy_price: float, qty: int, net_target: float, costs: Costs, kind: str = "option") -> float:
    """Sell price needed to net `net_target` rupees after all charges (can be negative = a stop)."""
    lo, hi = max(0.0, buy_price - 10 * abs(net_target) / qty - 100), buy_price + 10 * abs(net_target) / qty + 100
    for _ in range(80):
        mid = (lo + hi) / 2
        if net_pnl(buy_price, mid, qty, costs, kind) >= net_target:
            hi = mid
        else:
            lo = mid
    return hi
