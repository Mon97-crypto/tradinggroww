from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from fno_engine import backtest, costs as C
from fno_engine.broker.ibkr import IbkrExecutor, to_market_time
from fno_engine.cli import main
from fno_engine.config import IbkrCosts, load
from fno_engine.equity import build_plan, stock_quote
from fno_engine.models import Signal

CFG = "config/ibkr.toml"


@pytest.fixture
def cfg():
    return load(CFG)


def test_profile_loads(cfg):
    assert cfg.broker == "ibkr" and cfg.asset == "stock" and cfg.cur == "$"
    assert cfg.market.session_open.hour == 9 and cfg.market.session_open.minute == 30
    assert date(2026, 12, 25) in cfg.holidays


def test_ibkr_commissions():
    c = IbkrCosts()
    ch = C.round_trip(28, 28, 3, c)
    # min $0.35/order but capped at 1% of $84 = $0.84 -> 0.35 + 3*0.003 third-party, both sides
    assert ch.brokerage == pytest.approx(2 * (0.35 + 0.009))
    big = C.round_trip(100, 100, 1000, c)
    assert big.brokerage == pytest.approx(2 * (3.5 + 3.0))
    tiny = C.round_trip(10, 10, 1, c)  # 1% cap of $10 = $0.10 beats the $0.35 minimum
    assert tiny.brokerage == pytest.approx(2 * (0.10 + 0.003))


def _sig(side="LONG", px=28.0, stop=27.80):
    return Signal(datetime(2026, 12, 16, 10, 0), side, "orb_vwap_ema", px, stop, "t")


def test_equity_plan_long_only_and_sized(cfg):
    plan, why = build_plan(_sig(), stock_quote("SCHB", 28.0), cfg, 1_000_000)
    assert plan, why
    assert plan.qty * plan.entry <= cfg.capital * cfg.risk.max_capital_per_trade
    assert plan.max_loss <= cfg.risk.max_loss_per_trade
    assert plan.reward >= cfg.risk.min_reward_risk * plan.max_loss - 1e-6
    assert build_plan(_sig("SHORT"), stock_quote("SCHB", 28.0), cfg, 1e6)[0] is None
    assert "exceeds" in build_plan(_sig(px=600, stop=598), stock_quote("SPY", 600.0), cfg, 1e6)[1]


def test_stock_backtest_runs_us_session(cfg):
    rep = backtest.run(backtest.synthetic_for(cfg, 30, 2), cfg)
    assert rep.days
    for p in rep.trades:
        assert p.plan.signal.side == "LONG"
        assert p.entry_ts.time() >= cfg.risk.entry_start
        assert p.exit_ts.time() <= cfg.market.session_close


def test_bar_time_conversion():
    utc = datetime(2026, 12, 16, 14, 30, tzinfo=timezone.utc)  # 09:30 New York (EST)
    assert to_market_time(utc, "America/New_York") == datetime(2026, 12, 16, 9, 30)


# ---- fake ib_async objects: orders fill instantly at their limit/stop -------------------------
class FakeTrade:
    def __init__(self, order, contract, fill_px, fills=True):
        self.order, self.contract = order, contract
        self._filled = float(order.totalQuantity) if fills else 0.0
        self.orderStatus = SimpleNamespace(avgFillPrice=fill_px if fills else 0.0,
                                           status="Filled" if fills else "Submitted")

    def isDone(self):
        return self.orderStatus.status in ("Filled", "Cancelled")

    def filled(self):
        return self._filled


class FakeIB:
    def __init__(self):
        self.pos, self.next_id, self.placed = 0, 1, []

    def managedAccounts(self):
        return ["DU1234567"]

    def sleep(self, s):
        pass

    def placeOrder(self, contract, order):
        order.orderId = self.next_id
        self.next_id += 1
        self.placed.append((order.action, order.orderType, float(order.totalQuantity)))
        if order.orderType == "STP":
            return FakeTrade(order, contract, 0.0, fills=False)  # resting stop
        px = float(order.lmtPrice) if order.orderType == "LMT" else 28.0
        self.pos += float(order.totalQuantity) * (1 if order.action == "BUY" else -1)
        return FakeTrade(order, contract, px)

    def cancelOrder(self, order):
        pass

    def positions(self, account):
        return [SimpleNamespace(contract=SimpleNamespace(symbol="SCHB"), position=self.pos)] if self.pos else []

    def accountValues(self, account):
        return [SimpleNamespace(tag="AvailableFunds", value="1000000", currency="USD")]


class FakeMD:
    currency = "USD"

    def contract(self, symbol):
        return SimpleNamespace(symbol=symbol)


def test_executor_round_trip_with_protection():
    pytest.importorskip("ib_async")
    ib = FakeIB()
    ex = IbkrExecutor(ib, FakeMD())
    assert ex.cash() == 1_000_000
    f = ex.buy("SCHB", 3, 28.01)
    assert f.qty == 3 and f.price == pytest.approx(28.01)
    sid = ex.protect("SCHB", 3, 27.80)
    ex.move_protection(sid, "SCHB", 3, 28.05)
    ex.cancel_protection(sid)
    out = ex.sell("SCHB", 3, 28.10)
    assert out.qty == 3 and ib.pos == 0
    assert ("SELL", "STP", 3.0) in ib.placed
    assert ex.sell("SCHB", 3, 28.10) is None  # already flat: no accidental short


def test_ibkr_live_refused(capsys):
    with pytest.raises(SystemExit) as e:
        main(["--config", CFG, "live"])
    assert e.value.code == 2 and "paper-only" in capsys.readouterr().out


def test_engine_us_paper_days_end_flat(cfg, tmp_path, monkeypatch):
    import dataclasses
    import fno_engine.engine as eng
    from fno_engine import data
    from fno_engine.broker.base import MarketData
    from fno_engine.broker.paper import PaperExecutor
    from fno_engine.engine import Engine
    from fno_engine.journal import Journal
    monkeypatch.setattr(eng, "KILL", tmp_path / "KILL")
    cfg = dataclasses.replace(cfg, capital=2000.0)  # enough for several shares so some trades pass

    class MD(MarketData):
        def __init__(self, session):
            self.session, self.now = session, None

        def sleep(self, s):
            pass

        def spot_candles(self, u, start, end, i):
            return [c for c in self.session if c.ts <= end]

        def spot_ltp(self, u):
            done = [c for c in self.session if c.ts + timedelta(minutes=5) <= self.now]
            return done[-1].close if done else self.session[0].open

        def expiries(self, u): ...
        def option_chain(self, u, e): ...
        def option_ltp(self, s): ...

    entered = 0
    for day, session in list(data.by_day(backtest.synthetic_for(cfg, 25, 4)).items()):
        md = MD(session)
        t = [datetime.combine(day, datetime.min.time()).replace(hour=9, minute=31)]

        def clock():
            md.now = t[0]
            t[0] += timedelta(minutes=1)
            return md.now
        e = Engine(cfg, md, PaperExecutor(cfg.capital, 0.01), Journal(tmp_path, "ibkr_paper"),
                   clock=clock, poll_seconds=0, log=lambda m: None)
        e.run()
        assert e.pos is None
        assert e.risk.state.trades <= cfg.risk.max_trades_per_day
        entered += e.risk.state.trades
    assert entered > 0
