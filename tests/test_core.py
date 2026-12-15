from datetime import date, datetime, timedelta

import pytest

from fno_engine import costs as C
from fno_engine import greeks as G
from fno_engine import position
from fno_engine.config import load
from fno_engine.models import Candle, OptionQuote, Signal
from fno_engine.optsim import next_expiry
from fno_engine.planner import build_plan, choose_option
from fno_engine.risk import RiskManager
from fno_engine.strategy import OrbStrategy


@pytest.fixture
def cfg():
    return load()


def test_round_trip_charges(cfg):
    ch = C.round_trip(80, 80, 65, cfg.costs)
    assert ch.brokerage == 40
    assert ch.stt == pytest.approx(5200 * 0.0015)
    assert ch.exchange == pytest.approx(10400 * 0.0003503)
    assert ch.stamp == pytest.approx(5200 * 0.00003)
    assert ch.gst == pytest.approx((40 + ch.exchange + ch.sebi) * 0.18)
    assert 55 < ch.total < 65


def test_breakeven_and_net_target(cfg):
    be = C.breakeven_exit(80, 65, cfg.costs)
    assert C.net_pnl(80, be, 65, cfg.costs) == pytest.approx(0, abs=0.01)
    t = C.exit_for_net(80, 65, 10, cfg.costs)
    assert C.net_pnl(80, t, 65, cfg.costs) == pytest.approx(10, abs=0.01)
    s = C.exit_for_net(80, 65, -300, cfg.costs)
    assert C.net_pnl(80, s, 65, cfg.costs) == pytest.approx(-300, abs=0.01)


def test_put_call_parity_and_iv():
    s, k, t, iv = 25800, 25800, 5 / 252, 0.13
    c, p = G.price(s, k, t, iv, "CE"), G.price(s, k, t, iv, "PE")
    import math
    assert c - p == pytest.approx(s - k * math.exp(-G.RISK_FREE * t), abs=1e-6)
    assert G.implied_vol(c, s, k, t, "CE") == pytest.approx(iv, abs=1e-4)
    assert 0.45 < G.delta(s, k, t, iv, "CE") < 0.6
    assert G.theta_per_day(s, k, t, iv, "CE") < 0


def test_next_expiry_skips_today(cfg):
    tue = date(2026, 12, 15)  # a Tuesday
    assert next_expiry(tue, cfg.instrument) == date(2026, 12, 22)
    assert next_expiry(tue, cfg.instrument, skip_today=False) == tue
    assert next_expiry(date(2026, 12, 14), cfg.instrument) == tue


def _session(day, prices):
    t = datetime.combine(day, datetime.min.time()).replace(hour=9, minute=15)
    out = []
    for o, h, l, c in prices:
        out.append(Candle(t, o, h, l, c))
        t += timedelta(minutes=5)
    return out


def test_orb_long_signal_and_no_repeat(cfg):
    day = date(2026, 12, 16)
    bars = [(25800, 25830, 25790, 25820), (25820, 25840, 25800, 25810), (25810, 25835, 25795, 25825)]
    bars += [(25825, 25860, 25820, 25855), (25855, 25880, 25850, 25875)]
    st = OrbStrategy(cfg.strategy)
    sess = _session(day, bars)
    assert st.on_candles(sess[:3]) is None
    sig = st.on_candles(sess[:4])
    assert sig and sig.side == "LONG"
    assert sig.underlying_stop < sig.underlying_price
    assert st.on_candles(sess) is None  # one LONG per day


def test_orb_skips_narrow_range(cfg):
    bars = [(25800, 25805, 25795, 25800)] * 3 + [(25800, 25900, 25800, 25890)]
    assert OrbStrategy(cfg.strategy).on_candles(_session(date(2026, 12, 16), bars)) is None


def _signal(side="LONG", px=25850.0, stop=25830.0):
    return Signal(datetime(2026, 12, 16, 10, 0), side, "orb_vwap_ema", px, stop, "test")


def _opt(ltp=80.0, delta=0.4, right="CE"):
    return OptionQuote("NIFTY_TEST", 25900, right, date(2026, 12, 22), ltp, delta, 0.13)


def test_plan_sizing_and_limits(cfg):
    plan, why = build_plan(_signal(), _opt(), cfg, cash=10000)
    assert plan, why
    assert plan.qty == 65 and plan.lots == 1
    assert plan.max_loss <= cfg.risk.max_loss_per_trade + 1e-6
    assert plan.reward / plan.max_loss >= cfg.risk.min_reward_risk
    assert plan.stop < plan.entry < plan.target


def test_plan_refuses_unaffordable(cfg):
    plan, why = build_plan(_signal(), _opt(ltp=200), cfg, cash=10000)
    assert plan is None and "capital cap" in why


def test_choose_option_respects_budget_and_side(cfg):
    chain = [_opt(250, 0.55), _opt(90, 0.42), _opt(30, 0.2), _opt(85, -0.4, "PE")]
    q = choose_option(_signal(), chain, cfg, 10000)
    assert q.ltp == 90 and q.right == "CE"
    q = choose_option(_signal("SHORT"), chain, cfg, 10000)
    assert q.right == "PE"


def test_risk_gate(cfg):
    rm = RiskManager(cfg)
    rm.new_day(date(2026, 12, 16))
    plan, _ = build_plan(_signal(), _opt(), cfg, 10000)
    assert rm.check(plan, datetime(2026, 12, 16, 10, 0)) == (True, "ok")
    assert not rm.check(plan, datetime(2026, 12, 16, 9, 20))[0]           # before window
    assert not rm.check(plan, datetime(2026, 12, 16, 14, 45))[0]          # after window
    assert not rm.check(plan, datetime(2026, 12, 19, 10, 0))[0]           # Saturday
    rm.new_day(date(2026, 12, 15))                                         # Tuesday = NIFTY expiry
    assert "expiry" in rm.check(plan, datetime(2026, 12, 15, 13, 30))[1]
    rm.new_day(date(2026, 12, 16))
    rm.on_entry(plan)
    rm.on_exit(plan, 12.0)
    ok, why = rm.check(plan, datetime(2026, 12, 16, 11, 0))
    assert not ok and "target" in why                                      # target reached -> stop
    rm.new_day(date(2026, 12, 17))
    rm.on_entry(plan)
    rm.on_exit(plan, -cfg.risk.daily_loss_limit)
    assert rm.state.halted
    rm2 = RiskManager(cfg, paused_setups={"orb_vwap_ema"})
    rm2.new_day(date(2026, 12, 16))
    assert "paused" in rm2.check(plan, datetime(2026, 12, 16, 10, 0))[1]


def test_position_stop_before_target_and_trail(cfg):
    plan, _ = build_plan(_signal(), _opt(), cfg, 10000)
    pos = position.open_position(plan, datetime(2026, 12, 16, 10, 0), plan.entry)
    # bar touches both: stop assumed first
    assert position.update(pos, cfg, datetime(2026, 12, 16, 10, 5), plan.stop - 1, plan.target + 1, 80) == "stop"
    pos = position.open_position(plan, datetime(2026, 12, 16, 10, 0), plan.entry)
    one_r = plan.entry + (plan.entry - plan.stop)
    assert position.update(pos, cfg, datetime(2026, 12, 16, 10, 5), plan.entry, one_r + 0.1, one_r) is None
    assert pos.stop > plan.entry  # trailed to breakeven after charges
    r = position.update(pos, cfg, datetime(2026, 12, 16, 10, 10), pos.stop - 0.1, one_r, pos.stop)
    assert r == "breakeven_stop"
    net = position.close(pos, cfg, datetime(2026, 12, 16, 10, 10), pos.stop, r)
    assert net >= -0.01
