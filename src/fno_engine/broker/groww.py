"""Groww Trade API adapter (official `growwapi` SDK).

Auth, from environment variables (never from files in the repo):
  GROWW_ACCESS_TOKEN                      a token you generated today, or
  GROWW_API_KEY + GROWW_TOTP_SECRET       TOTP flow (needs `pyotp`), or
  GROWW_API_KEY + GROWW_API_SECRET        key/secret approval flow.

Response shapes below follow Groww's SDK docs; parsing is defensive and every assumption is isolated in
a `_parse_*` helper. Run `fno doctor` with a real token to verify them before trading.
"""
from __future__ import annotations

import os
import time as _time
import uuid
from datetime import date, datetime
from zoneinfo import ZoneInfo

from ..models import Candle, OptionQuote
from .base import Executor, Fill, MarketData

IST = ZoneInfo("Asia/Kolkata")


def connect():
    try:
        from growwapi import GrowwAPI
    except ImportError as e:  # pragma: no cover
        raise SystemExit("pip install growwapi  (see requirements.txt)") from e
    token = os.environ.get("GROWW_ACCESS_TOKEN")
    if not token:
        key = os.environ.get("GROWW_API_KEY")
        if not key:
            raise SystemExit("Set GROWW_ACCESS_TOKEN, or GROWW_API_KEY with GROWW_TOTP_SECRET / GROWW_API_SECRET")
        if os.environ.get("GROWW_TOTP_SECRET"):
            import pyotp
            token = GrowwAPI.get_access_token(api_key=key, totp=pyotp.TOTP(os.environ["GROWW_TOTP_SECRET"]).now())
        else:
            token = GrowwAPI.get_access_token(api_key=key, secret=os.environ["GROWW_API_SECRET"])
    return GrowwAPI(token)


def _f(x, default=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _parse_candles(resp: dict) -> list[Candle]:
    out = []
    for row in resp.get("candles", []) or []:
        ts = row[0]
        if isinstance(ts, (int, float)):
            dt = datetime.fromtimestamp(ts / 1000 if ts > 1e11 else ts, IST)
        else:
            dt = datetime.fromisoformat(str(ts))
            dt = dt.astimezone(IST) if dt.tzinfo else dt.replace(tzinfo=IST)
        out.append(Candle(dt.replace(tzinfo=None), _f(row[1]), _f(row[2]), _f(row[3]), _f(row[4]),
                          _f(row[5], 0.0) if len(row) > 5 else 0.0))
    return out


def _parse_chain(resp: dict, expiry: date) -> list[OptionQuote]:
    out = []
    strikes = resp.get("strikes", resp.get("option_chain", {})) or {}
    items = strikes.items() if isinstance(strikes, dict) else ((s.get("strike_price"), s) for s in strikes)
    for strike, legs in items:
        for right in ("CE", "PE"):
            leg = (legs or {}).get(right)
            if not leg:
                continue
            g = leg.get("greeks", {}) or {}
            iv = _f(g.get("iv", leg.get("iv")))
            if iv is not None and iv > 3:  # percent -> fraction
                iv /= 100
            out.append(OptionQuote(
                symbol=leg.get("trading_symbol", ""), strike=_f(strike), right=right, expiry=expiry,
                ltp=_f(leg.get("ltp"), 0.0), delta=_f(g.get("delta")), iv=iv,
                bid=_f(leg.get("bid_price")), ask=_f(leg.get("offer_price", leg.get("ask_price"))),
                oi=_f(leg.get("open_interest"))))
    return [q for q in out if q.symbol]


class GrowwMarketData(MarketData):
    def __init__(self, api=None, exchange: str = "NSE"):
        self.api = api or connect()
        self.exchange = exchange

    def spot_candles(self, underlying, start, end, interval_min):
        resp = self.api.get_historical_candles(
            exchange=self.exchange, segment="CASH", groww_symbol=f"{self.exchange}-{underlying}",
            start_time=start.strftime("%Y-%m-%d %H:%M:%S"), end_time=end.strftime("%Y-%m-%d %H:%M:%S"),
            candle_interval=f"{interval_min}minute")
        return _parse_candles(resp)

    def spot_ltp(self, underlying):
        key = f"{self.exchange}_{underlying}"
        return _f(self.api.get_ltp((key,), segment="CASH").get(key))

    def expiries(self, underlying):
        resp = self.api.get_expiries(exchange=self.exchange, underlying_symbol=underlying)
        return sorted(date.fromisoformat(str(d)[:10]) for d in resp.get("expiries", []))

    def option_chain(self, underlying, expiry):
        resp = self.api.get_option_chain(exchange=self.exchange, underlying=underlying,
                                         expiry_date=expiry.isoformat())
        return _parse_chain(resp, expiry)

    def option_ltp(self, symbol):
        key = f"{self.exchange}_{symbol}"
        return _f(self.api.get_ltp((key,), segment="FNO").get(key))


class GrowwExecutor(Executor):
    """REAL MONEY. Every order needs an explicit typed 'yes' unless auto_confirm=True."""

    def __init__(self, api, exchange: str = "NSE", auto_confirm: bool = False, fill_timeout: int = 20):
        self.api, self.exchange, self.auto_confirm, self.fill_timeout = api, exchange, auto_confirm, fill_timeout

    def _confirm(self, text: str) -> bool:
        print("\n" + "=" * 60 + f"\nLIVE ORDER (real money): {text}\n" + "=" * 60)
        if self.auto_confirm:
            return True
        return input("Type 'yes' to send: ").strip().lower() == "yes"

    def cash(self) -> float:
        m = self.api.get_available_margin_details()
        fno = m.get("fno_margin_details", {}) or {}
        return _f(fno.get("option_buy_balance_available"), None) or _f(m.get("clear_cash"), 0.0)

    def _place(self, side: str, symbol: str, qty: int, order_type: str, price: float = 0.0,
               trigger: float | None = None) -> str:
        resp = self.api.place_order(
            validity="DAY", exchange=self.exchange, order_type=order_type, product="MIS", quantity=qty,
            segment="FNO", trading_symbol=symbol, transaction_type=side, price=round(price, 2),
            trigger_price=round(trigger, 2) if trigger else None, order_reference_id=uuid.uuid4().hex[:20])
        return resp["groww_order_id"]

    def _await_fill(self, oid: str) -> float | None:
        end = _time.time() + self.fill_timeout
        while _time.time() < end:
            st = self.api.get_order_status(segment="FNO", groww_order_id=oid)
            status = str(st.get("order_status", "")).upper()
            if status in ("EXECUTED", "COMPLETED"):
                det = self.api.get_order_detail(segment="FNO", groww_order_id=oid)
                return _f(det.get("average_fill_price"), None)
            if status in ("REJECTED", "CANCELLED", "FAILED"):
                print(f"order {oid} {status}: {st.get('remark', '')}")
                return None
            _time.sleep(1)
        self.api.cancel_order(groww_order_id=oid, segment="FNO")
        print(f"order {oid} not filled in {self.fill_timeout}s — cancelled")
        return None

    def buy(self, symbol, qty, limit):
        if not self._confirm(f"BUY {qty} {symbol} LIMIT ₹{limit:.2f} (MIS)"):
            return None
        oid = self._place("BUY", symbol, qty, "LIMIT", limit)
        px = self._await_fill(oid)
        return Fill(oid, px, qty) if px else None

    def sell(self, symbol, qty, limit, ref=None):
        # Exits are not gated by a prompt: getting OUT must never wait on a human.
        oid = self._place("SELL", symbol, qty, "LIMIT", limit)
        px = self._await_fill(oid)
        return Fill(oid, px, qty) if px else None

    def protect(self, symbol, qty, stop):
        return self._place("SELL", symbol, qty, "SL", price=max(0.05, stop - 2.0), trigger=stop)

    def move_protection(self, order_id, symbol, qty, stop):
        if order_id:
            self.api.modify_order(order_type="SL", segment="FNO", groww_order_id=order_id, quantity=qty,
                                  price=round(max(0.05, stop - 2.0), 2), trigger_price=round(stop, 2))

    def cancel_protection(self, order_id):
        if order_id:
            self.api.cancel_order(groww_order_id=order_id, segment="FNO")
