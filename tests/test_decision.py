import random
from datetime import date, datetime, timedelta

import pytest

from fno_engine import optsim
from fno_engine.config import load
from fno_engine.decision import OpenTrade, Snapshot, decide
from fno_engine.decision_eval import evaluate
from fno_engine.models import Candle

DAY = date(2026, 12, 16)  # a Wednesday (not NIFTY expiry)


@pytest.fixture
def cfg():
    return load()


def trend_session(minutes: int, start=25800.0, step=4.0, noise=3.0):
    """A clean 1-minute up-trend: an opening range, then steady higher closes."""
    out, px = [], start
    t = datetime.combine(DAY, datetime.min.time()).replace(hour=9, minute=15)
    for i in range(minutes):
        o = px
        px = px + (0.0 if i < 15 else step) + (noise if i % 2 else -noise) * 0.3
        out.append(Candle(t, o, max(o, px) + noise, min(o, px) - noise, px))
        t += timedelta(minutes=1)
    return out


def noisy_trend(minutes: int, seed: int = 0, drift: float = 1.6, sd: float = 9.0):
    """A realistic noisy 1-minute up-trend (NIFTY-like noise)."""
    rng, out, px = random.Random(seed), [], 25800.0
    t = datetime.combine(DAY, datetime.min.time()).replace(hour=9, minute=15)
    for i in range(minutes):
        o = px
        px = px + (0 if i < 15 else drift) + rng.gauss(0, sd)
        out.append(Candle(t, o, max(o, px) + abs(rng.gauss(0, 3)), min(o, px) - abs(rng.gauss(0, 3)), px))
        t += timedelta(minutes=1)
    return out


def snap(candles, capital=10000, **kw):
    now = candles[-1].ts + timedelta(minutes=1)
    chain = optsim.synthetic_chain(candles[-1].close, now, load())
    return Snapshot(now, candles, chain, capital, **kw)


def test_warmup_is_no_trade(cfg):
    d = decide(snap(trend_session(10)), cfg)
    assert d.action == "NO_TRADE" and "warming up" in d.vetoes[0]


def test_noisy_uptrend_buys_call_with_full_card(cfg):
    d = decide(snap(noisy_trend(60)), cfg)
    assert d.action == "BUY_CE", d.vetoes
    assert d.option.right == "CE" and d.qty == cfg.instrument.lot_size
    assert d.stop < d.entry < d.target and d.time_stop is not None
    assert d.net_if_target > 0 > d.net_if_stop >= -cfg.risk.max_loss_per_trade
    assert "Not advice" in d.render()


def test_smooth_spike_is_refused_as_chasing_and_too_small(cfg):
    d = decide(snap(trend_session(60)), cfg)
    assert d.action == "NO_TRADE"
    assert any("overextended" in v for v in d.vetoes)
    assert any(v.startswith("charges") for v in d.vetoes)


def test_tiny_account_vetoed_on_capital(cfg):
    d = decide(snap(noisy_trend(60), capital=500), cfg)
    assert d.action == "NO_TRADE"
    assert any(v.startswith("capital") for v in d.vetoes)
    assert "more capital" in d.flip


def test_daily_limits_and_windows(cfg):
    s = trend_session(60)
    assert any("daily target" in v for v in decide(snap(s, day_pnl=50), cfg).vetoes)
    assert any("loss limit" in v for v in decide(snap(s, day_pnl=-1000), cfg).vetoes)
    assert any("trade(s) today" in v for v in decide(snap(s, trades_today=2), cfg).vetoes)
    late = trend_session(320)  # ends ~14:35, past the 14:30 entry window
    assert any("entry window" in v for v in decide(snap(late), cfg).vetoes)


def test_stale_data_vetoed(cfg):
    s = trend_session(60)
    sn = snap(s)
    sn.now += timedelta(minutes=10)
    assert any("stale" in v for v in decide(sn, cfg).vetoes)


def test_manage_open_position(cfg):
    s = trend_session(60)
    sn = snap(s)
    q = next(q for q in sn.chain if q.right == "CE" and abs(q.delta - 0.4) < 0.15)
    opened = sn.now - timedelta(minutes=3)
    sn.position = OpenTrade(q.symbol, "CE", q.ltp, 65, opened, q.ltp - 5, q.ltp + 50)
    assert decide(sn, cfg).action == "HOLD"
    sn.position = OpenTrade(q.symbol, "CE", q.ltp, 65, opened, q.ltp + 1, q.ltp + 50)
    d = decide(sn, cfg)
    assert d.action == "EXIT" and "stop" in d.reasons[0]
    sn.position = OpenTrade(q.symbol, "CE", q.ltp, 65, sn.now - timedelta(minutes=11), q.ltp - 5, q.ltp + 50)
    assert "time stop" in decide(sn, cfg).reasons[0]
    sn.position = OpenTrade("UNKNOWN", "CE", 50, 65, opened, 40, 70)
    assert decide(sn, cfg).action == "EXIT"


def test_evaluator_respects_limits(cfg):
    from fno_engine import data
    rep = evaluate(data.synthetic_history(6, seed=2, interval=1), cfg, 10000)
    s = rep.summary()
    assert s["sessions"] == 6 and s["no_trade_pct"] > 0.9
    per_day = {}
    for t in rep.trades:
        per_day[t["ts"][:10]] = per_day.get(t["ts"][:10], 0) + 1
        assert t["net"] >= -(cfg.risk.max_loss_per_trade + 50)
    assert all(v <= cfg.risk.max_trades_per_day for v in per_day.values())
    assert evaluate(data.synthetic_history(3, seed=2, interval=1), cfg, 500).summary()["trades"] == 0
