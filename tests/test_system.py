from datetime import date, datetime, timedelta

import pytest

from fno_engine import backtest, data
from fno_engine.broker.groww import _parse_candles, _parse_chain
from fno_engine.broker.paper import PaperExecutor
from fno_engine.cli import main
from fno_engine.config import load
from fno_engine.engine import Engine
from fno_engine.journal import Journal, paused_setups, setup_stats
from fno_engine.broker.base import MarketData
from fno_engine import optsim


@pytest.fixture
def cfg():
    return load()


def test_backtest_runs_and_obeys_limits(cfg):
    rep = backtest.run(data.synthetic_history(60, seed=3), cfg)
    s = rep.summary(cfg)
    assert s["sessions"] == 60
    for d in rep.days:
        assert d.trades <= cfg.risk.max_trades_per_day
        # one trade can overshoot via slippage/gap, never by more than one trade's risk
        assert d.net >= -(cfg.risk.daily_loss_limit + cfg.risk.max_loss_per_trade)
    for p in rep.trades:
        assert p.exit_ts.time() <= cfg.risk.square_off or p.exit_reason != "square_off"
        assert p.charges > 0


def test_backtest_deterministic(cfg):
    a = backtest.run(data.synthetic_history(30, seed=5), cfg).summary(cfg)
    b = backtest.run(data.synthetic_history(30, seed=5), cfg).summary(cfg)
    assert a == b


def test_csv_roundtrip(tmp_path):
    c = data.synthetic_history(2, seed=1)
    data.save_csv(c, tmp_path / "x.csv")
    assert data.load_csv(tmp_path / "x.csv") == c


def test_journal_learning_pauses_losers(cfg, tmp_path):
    j = Journal(tmp_path, "paper")
    rows = [{"setup": "a", "net_pnl": -50, "r_multiple": -0.2, "charges": 60, "exit_reason": "stop"}] * 10
    rows += [{"setup": "b", "net_pnl": 40, "r_multiple": 0.2, "charges": 60, "exit_reason": "target"}] * 10
    assert paused_setups(rows, cfg) == {"a"}
    assert setup_stats(rows, 20)["b"]["win_rate"] == 1.0
    assert j.rows() == []


def test_groww_parsers():
    chain = {"underlying_ltp": 25800, "strikes": {
        "25800": {"CE": {"trading_symbol": "NIFTY26D2225800CE", "ltp": 95.5, "open_interest": 1000,
                         "greeks": {"delta": 0.52, "iv": 13.1}},
                  "PE": {"trading_symbol": "NIFTY26D2225800PE", "ltp": 88.0, "greeks": {"delta": -0.48, "iv": 0.135}}}}}
    q = _parse_chain(chain, date(2026, 12, 22))
    assert len(q) == 2 and q[0].iv == pytest.approx(0.131) and q[1].iv == pytest.approx(0.135)
    c = _parse_candles({"candles": [[1797392700, 1, 2, 0.5, 1.5, 100], ["2026-12-16T09:15:00", 1, 2, 0.5, 1.5]]})
    assert c[0].ts == datetime(2026, 12, 16, 9, 15) and c[0].volume == 100 and c[1].volume == 0


class FakeMD(MarketData):
    """Replays a synthetic session as if it were live Groww data."""

    def __init__(self, cfg, session):
        self.cfg, self.session, self.now = cfg, session, None

    def spot_candles(self, underlying, start, end, interval_min):
        return [c for c in self.session if c.ts <= end]

    def _spot(self):
        done = [c for c in self.session if c.ts + timedelta(minutes=5) <= self.now]
        return done[-1].close if done else self.session[0].open

    def spot_ltp(self, underlying):
        return self._spot()

    def expiries(self, underlying):
        return [optsim.next_expiry(self.now.date(), self.cfg.instrument)]

    def option_chain(self, underlying, expiry):
        self.chain = optsim.synthetic_chain(self._spot(), self.now, self.cfg)
        return self.chain

    def option_ltp(self, symbol):
        q = next(q for q in self.chain if q.symbol == symbol)
        return optsim.reprice(q, self._spot(), self.now, self.cfg)


def test_engine_paper_day_end_to_end(cfg, tmp_path, monkeypatch):
    import fno_engine.engine as eng
    monkeypatch.setattr(eng._time, "sleep", lambda s: None)
    monkeypatch.setattr(eng, "KILL", tmp_path / "KILL")
    hist = data.synthetic_history(40, seed=11)
    days = data.by_day(hist)
    traded = 0
    for day, session in list(days.items())[:15]:
        md = FakeMD(cfg, session)
        t = [datetime.combine(day, datetime.min.time()).replace(hour=9, minute=16)]

        def clock():
            md.now = t[0]
            t[0] += timedelta(minutes=1)
            return md.now
        logs = []
        e = Engine(cfg, md, PaperExecutor(cfg.capital), Journal(tmp_path, "paper"), clock=clock,
                   poll_seconds=0, log=logs.append)
        e.run()
        assert e.pos is None, "engine must end the day flat"
        traded += e.risk.state.trades
    assert traded > 0
    assert len(Journal(tmp_path, "paper").rows()) == traded


def test_live_refused_without_gates(monkeypatch, capsys):
    monkeypatch.delenv("FNO_LIVE_CONFIRM", raising=False)
    with pytest.raises(SystemExit) as e:
        main(["live"])
    assert e.value.code == 2
    assert "Live trading refused" in capsys.readouterr().out
