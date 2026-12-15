"""Interactive Brokers adapter (US stocks/ETFs) via `ib_async`, for IBKR PAPER accounts.

You run TWS or IB Gateway yourself, logged in to your PAPER account, with the API enabled
(TWS: File → Global Configuration → API → Settings → "Enable ActiveX and Socket Clients").
Default ports: TWS paper 7497, IB Gateway paper 4002.

Safety: this adapter refuses any account that is not a paper account (paper ids start with "D", e.g.
DU1234567). Live IBKR trading is deliberately not wired up: from India it would be LRS-funded, cash-only,
long-only, and the remittance costs alone are large next to a small account.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from ..models import Candle, OptionQuote
from .base import Executor, Fill, MarketData


def _num(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) or v <= 0 else v


def connect(settings: dict):
    try:
        from ib_async import IB
    except ImportError as e:  # pragma: no cover
        raise SystemExit("pip install ib_async  (see requirements.txt)") from e
    ib = IB()
    ib.connect(settings.get("host", "127.0.0.1"), int(settings.get("port", 7497)),
               clientId=int(settings.get("client_id", 17)), timeout=15)
    accounts = ib.managedAccounts()
    if not accounts or not all(a.upper().startswith("D") for a in accounts):
        ib.disconnect()
        raise SystemExit(f"Refusing: connected accounts {accounts} are not IBKR PAPER accounts (expected DU...). "
                         "Log TWS/Gateway in with your paper-trading username.")
    ib.reqMarketDataType(int(settings.get("market_data_type", 1)))  # 1 live, 3 delayed
    return ib


def to_market_time(dt, tz: str) -> datetime:
    """IB bar dates (formatDate=2) are UTC; convert to naive market-local time."""
    if isinstance(dt, date) and not isinstance(dt, datetime):
        dt = datetime(dt.year, dt.month, dt.day)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(ZoneInfo(tz)).replace(tzinfo=None)


class IbkrMarketData(MarketData):
    def __init__(self, ib, tz: str = "America/New_York", currency: str = "USD"):
        self.ib, self.tz, self.currency = ib, tz, currency
        self._contracts: dict = {}

    def contract(self, symbol: str):
        if symbol not in self._contracts:
            from ib_async import Stock
            c = Stock(symbol, "SMART", self.currency)
            q = self.ib.qualifyContracts(c)
            if not q or q[0] is None:
                raise ValueError(f"IBKR does not recognise {symbol}")
            self._contracts[symbol] = q[0]
        return self._contracts[symbol]

    def sleep(self, secs: float) -> None:
        self.ib.sleep(secs)  # keeps ib_async's event loop (order/fill updates) running

    def spot_candles(self, underlying, start, end, interval_min):
        days = max(1, (end.date() - start.date()).days + 1)
        bars = self.ib.reqHistoricalData(
            self.contract(underlying), endDateTime="", durationStr=f"{days} D",
            barSizeSetting=f"{interval_min} mins", whatToShow="TRADES", useRTH=True, formatDate=2)
        out = [Candle(to_market_time(b.date, self.tz), b.open, b.high, b.low, b.close, float(b.volume or 0))
               for b in bars]
        return [c for c in out if start <= c.ts <= end]

    def spot_ltp(self, underlying):
        t = self.ib.reqTickers(self.contract(underlying))
        if not t:
            return None
        t = t[0]
        return _num(t.marketPrice()) or _num(t.last) or _num(t.close)

    def expiries(self, underlying):
        raise NotImplementedError("IBKR profile trades stocks/ETFs only")

    def option_chain(self, underlying, expiry) -> list[OptionQuote]:
        raise NotImplementedError("IBKR profile trades stocks/ETFs only")

    def option_ltp(self, symbol):
        raise NotImplementedError("IBKR profile trades stocks/ETFs only")


class IbkrExecutor(Executor):
    """Sends real orders to your IBKR PAPER account (simulated money, real order handling)."""

    def __init__(self, ib, md: IbkrMarketData, fill_timeout: int = 20):
        self.ib, self.md, self.fill_timeout = ib, md, fill_timeout
        self.account = ib.managedAccounts()[0]
        self._protect: dict[str, object] = {}
        self._stopped: Fill | None = None

    def cash(self) -> float:
        vals = {v.tag: v.value for v in self.ib.accountValues(self.account) if v.currency == self.md.currency}
        return _num(vals.get("AvailableFunds")) or _num(vals.get("TotalCashValue")) or 0.0

    def held(self, symbol: str) -> float:
        return sum(p.position for p in self.ib.positions(self.account) if p.contract.symbol == symbol)

    def _wait(self, trade) -> float:
        waited = 0.0
        while not trade.isDone() and waited < self.fill_timeout:
            self.ib.sleep(0.5)
            waited += 0.5
        return float(trade.filled())

    def buy(self, symbol, qty, limit):
        from ib_async import LimitOrder
        trade = self.ib.placeOrder(self.md.contract(symbol),
                                   LimitOrder("BUY", qty, round(limit, 2), tif="DAY", account=self.account))
        filled = self._wait(trade)
        if not trade.isDone():
            self.ib.cancelOrder(trade.order)
            self.ib.sleep(1)
            filled = float(trade.filled())
        if filled <= 0:
            return None
        return Fill(str(trade.order.orderId), float(trade.orderStatus.avgFillPrice), int(filled))

    def sell(self, symbol, qty, limit, ref=None):
        from ib_async import LimitOrder, MarketOrder
        held = int(self.held(symbol))
        if held <= 0:  # the exchange-side stop already took us out
            f, self._stopped = self._stopped, None
            return f
        qty = min(qty, held)
        trade = self.ib.placeOrder(self.md.contract(symbol),
                                   LimitOrder("SELL", qty, round(limit, 2), tif="DAY", account=self.account))
        self._wait(trade)
        if trade.filled() < qty:  # exits must complete: cancel the rest and go to market
            self.ib.cancelOrder(trade.order)
            self.ib.sleep(1)
            rest = qty - int(trade.filled())
            if rest > 0:
                mkt = self.ib.placeOrder(self.md.contract(symbol), MarketOrder("SELL", rest, account=self.account))
                self._wait(mkt)
                done = float(trade.filled()) + float(mkt.filled())
                if done <= 0:
                    return None
                px = (float(trade.filled()) * (trade.orderStatus.avgFillPrice or 0)
                      + float(mkt.filled()) * (mkt.orderStatus.avgFillPrice or 0)) / done
                return Fill(str(mkt.order.orderId), px, int(done))
        return Fill(str(trade.order.orderId), float(trade.orderStatus.avgFillPrice), int(trade.filled()))

    def protect(self, symbol, qty, stop):
        from ib_async import StopOrder
        trade = self.ib.placeOrder(self.md.contract(symbol),
                                   StopOrder("SELL", qty, round(stop, 2), tif="DAY", account=self.account))
        oid = str(trade.order.orderId)
        self._protect[oid] = trade
        return oid

    def move_protection(self, order_id, symbol, qty, stop):
        trade = self._protect.get(order_id or "")
        if trade and not trade.isDone():
            trade.order.auxPrice = round(stop, 2)
            self.ib.placeOrder(trade.contract, trade.order)

    def cancel_protection(self, order_id):
        trade = self._protect.pop(order_id or "", None)
        if trade is None:
            return
        if trade.orderStatus.status == "Filled":
            self._stopped = Fill(str(trade.order.orderId), float(trade.orderStatus.avgFillPrice),
                                 int(trade.filled()))
            return
        if not trade.isDone():
            self.ib.cancelOrder(trade.order)
            self.ib.sleep(1)
        if trade.filled() > 0:  # filled while we were cancelling
            self._stopped = Fill(str(trade.order.orderId), float(trade.orderStatus.avgFillPrice),
                                 int(trade.filled()))

    def is_flat(self, symbol: str) -> bool | None:
        return self.held(symbol) <= 0
