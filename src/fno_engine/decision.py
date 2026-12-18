"""Read-only 5–10 minute decision engine: BUY_CE / BUY_PE / NO_TRADE for a new trade, HOLD / EXIT for an open one.

Design principles (each one exists because of something this repo measured):
  * NO_TRADE is the default. A trade is suggested only when every factor agrees AND every veto passes.
  * Charges are a veto, not a footnote: if the option's expected 10-minute move cannot cover ~2× the
    round-trip charges, the answer is NO_TRADE however good the chart looks.
  * Capital is a veto: if one lot of an option with real delta does not fit the account, say so.
  * Every answer lists its reasons, its vetoes and what would change its mind.
  * It never places orders. It returns text for a human to act on (or ignore).

Factors (on completed underlying candles, + = bullish):
  trend  — EMA fast vs slow, in ATRs           momentum — last 5 bars' move, in ATRs
  vwap   — price vs session VWAP, in ATRs      orb      — beyond the opening range (+1 / -1 / 0)
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta

from . import costs as C
from . import greeks as G
from . import optsim
from .config import Config
from .indicators import atr, ema, rsi, vwap
from .models import Candle, OptionQuote
from .planner import tick_down, tick_up

WEIGHTS = {"trend": 0.30, "vwap": 0.25, "momentum": 0.25, "orb": 0.20}
THRESHOLD = 0.55          # |score| needed to act
HIGH_CONF = 0.75
LUNCH = (time(11, 45), time(13, 0))   # NSE midday lull: score × 0.8
STALE_AFTER = timedelta(minutes=3)


def _clip(x: float) -> float:
    return max(-1.0, min(1.0, x))


@dataclass
class OpenTrade:
    symbol: str
    right: str
    entry: float
    qty: int
    opened: datetime
    stop: float
    target: float


@dataclass
class Snapshot:
    now: datetime
    candles: list[Candle]            # today's completed underlying candles (1-min or 5-min)
    chain: list[OptionQuote]         # current option chain (nearest sensible expiry)
    capital: float                   # money available for this trade
    day_pnl: float = 0.0             # net P&L already booked today
    trades_today: int = 0
    position: OpenTrade | None = None


@dataclass
class Decision:
    action: str                      # BUY_CE, BUY_PE, NO_TRADE, HOLD, EXIT
    score: float = 0.0
    confidence: str = "none"
    factors: dict[str, float] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)
    vetoes: list[str] = field(default_factory=list)
    option: OptionQuote | None = None
    qty: int = 0
    entry: float = 0.0
    stop: float = 0.0
    target: float = 0.0
    time_stop: datetime | None = None
    charges: float = 0.0
    net_if_target: float = 0.0
    net_if_stop: float = 0.0
    flip: str = ""                   # what would change the decision

    def render(self, cur: str = "₹") -> str:
        lines = [f"DECISION: {self.action}" + (f"  (confidence {self.confidence}, score {self.score:+.2f})"
                                               if self.action.startswith("BUY") else f"  (score {self.score:+.2f})")]
        if self.option and self.action.startswith("BUY"):
            lines += [f"  Option : {self.option.symbol}  qty {self.qty}  (delta {self.option.delta:+.2f})",
                      f"  Entry  : limit {self.entry:.2f}",
                      f"  Stop   : {self.stop:.2f}  → net {cur}{self.net_if_stop:.2f}",
                      f"  Target : {self.target:.2f}  → net {cur}{self.net_if_target:.2f}",
                      f"  Time stop: exit by {self.time_stop:%H:%M} whatever happens",
                      f"  Charges (round trip): {cur}{self.charges:.2f}"]
        if self.factors:
            lines.append("  Factors: " + ", ".join(f"{k} {v:+.2f}" for k, v in self.factors.items()))
        lines += [f"  + {r}" for r in self.reasons] + [f"  ✗ {v}" for v in self.vetoes]
        if self.flip:
            lines.append(f"  Would change if: {self.flip}")
        lines.append("  Not advice. No order has been placed. You decide.")
        return "\n".join(lines)


def _bar_minutes(candles: list[Candle]) -> int:
    if len(candles) < 2:
        return 1
    return max(1, int(round((candles[-1].ts - candles[-2].ts).total_seconds() / 60)))


def factors(candles: list[Candle], cfg: Config, session_open: time) -> tuple[dict[str, float], dict]:
    """Directional factors in [-1, 1] plus the raw context used to compute them."""
    closes = [c.close for c in candles]
    m = _bar_minutes(candles)
    a = atr(candles)[-1] or 1e-9
    ef, es = ema(closes, cfg.strategy.ema_fast), ema(closes, cfg.strategy.ema_slow)
    vw = vwap(candles)[-1]
    n_or = max(1, cfg.strategy.opening_range_minutes // m)
    first = [c for c in candles if c.ts.time() >= session_open][:n_or]
    or_hi, or_lo = max(c.high for c in first), min(c.low for c in first)
    last = closes[-1]
    back = min(5, len(closes) - 1)
    f = {
        "trend": _clip((ef[-1] - es[-1]) / a),
        "vwap": _clip((last - vw) / (2 * a)),
        "momentum": _clip((last - closes[-1 - back]) / (2 * a)),
        "orb": 1.0 if last > or_hi else -1.0 if last < or_lo else 0.0,
    }
    diffs = [closes[i] - closes[i - 1] for i in range(max(1, len(closes) - 30), len(closes))]
    sd = statistics.pstdev(diffs) if len(diffs) > 2 else a
    ctx = {"atr": a, "vwap": vw, "or_hi": or_hi, "or_lo": or_lo, "ema_fast": ef[-1], "ema_slow": es[-1],
           "rsi": rsi(closes)[-1], "bar_min": m, "sd_bar": sd, "last": last, "n_or": n_or}
    return f, ctx


def _pick_option(chain: list[OptionQuote], right: str, budget: float, cfg: Config) -> OptionQuote | None:
    lot = cfg.instrument.lot_size
    c = [q for q in chain if q.right == right and q.ltp > 0 and q.delta is not None
         and abs(q.delta) >= cfg.strategy.min_delta and q.ltp * lot <= budget]
    return min(c, key=lambda q: (abs(abs(q.delta) - cfg.strategy.target_delta), q.ltp)) if c else None


def _theta_cost(q: OptionQuote, spot: float, now: datetime, cfg: Config, minutes: int) -> float:
    if q.expiry is None or not q.iv:
        return 0.0
    t = optsim.years_left(now, q.expiry, cfg.holidays)
    return abs(G.theta_per_day(spot, q.strike, t, q.iv, q.right)) * minutes / 375


def decide(s: Snapshot, cfg: Config, horizon: int = 10) -> Decision:
    r = cfg.risk
    open_t = cfg.market.session_open
    m = _bar_minutes(s.candles)
    need = max(cfg.strategy.ema_slow + 5, cfg.strategy.opening_range_minutes // m + 5)
    if len(s.candles) < need:
        return Decision("NO_TRADE", vetoes=[f"warming up: {len(s.candles)}/{need} completed candles"],
                        flip="more of the session has printed")
    f, ctx = factors(s.candles, cfg, open_t)
    score = sum(WEIGHTS[k] * v for k, v in f.items())
    t = s.now.time()
    if LUNCH[0] <= t <= LUNCH[1]:
        score *= 0.8
    if s.position:
        return _manage(s, cfg, score, f, ctx)

    d = Decision("NO_TRADE", round(score, 3), factors={k: round(v, 2) for k, v in f.items()})
    side = "LONG" if score > 0 else "SHORT"
    sgn = 1 if score > 0 else -1
    # ---- vetoes that do not depend on the option --------------------------------------------------
    if s.now - (s.candles[-1].ts + timedelta(minutes=m)) > STALE_AFTER:
        d.vetoes.append(f"data is stale (last candle {s.candles[-1].ts:%H:%M})")
    if not r.entry_start <= t <= r.entry_end:
        d.vetoes.append(f"outside entry window {r.entry_start:%H:%M}–{r.entry_end:%H:%M}")
    if (datetime.combine(s.now.date(), r.square_off) - s.now) < timedelta(minutes=horizon):
        d.vetoes.append("not enough time before square-off for a full trade")
    wd = cfg.instrument.weekly_expiry_weekday if cfg.asset == "option" else -1
    if wd >= 0 and s.now.weekday() == wd and t > r.expiry_day_cutoff:
        d.vetoes.append("expiry day afternoon: premiums decay too fast")
    if s.day_pnl >= cfg.daily_profit_target:
        d.vetoes.append(f"daily target already made ({s.day_pnl:.2f}) — protect it")
    if s.day_pnl <= -r.daily_loss_limit:
        d.vetoes.append("daily loss limit reached — done for today")
    if s.trades_today >= r.max_trades_per_day:
        d.vetoes.append(f"already {s.trades_today} trade(s) today (max {r.max_trades_per_day})")
    agree = [v for k, v in f.items() if k != "orb"]
    if not all(v * sgn > 0.05 for v in agree):
        d.vetoes.append("trend, VWAP and momentum do not all agree")
    if f["orb"] * sgn < 0:
        d.vetoes.append("price is on the wrong side of the opening range")
    if abs(score) < THRESHOLD:
        d.vetoes.append(f"edge too weak (|score| {abs(score):.2f} < {THRESHOLD})")
    if side == "LONG" and ctx["rsi"] > 78:
        d.vetoes.append(f"overextended (RSI {ctx['rsi']:.0f}) — chasing a spike")
    if side == "SHORT" and ctx["rsi"] < 22:
        d.vetoes.append(f"overextended (RSI {ctx['rsi']:.0f}) — chasing a flush")
    # ---- option, capital and charge vetoes ---------------------------------------------------------
    right = "CE" if side == "LONG" else "PE"
    lot = cfg.instrument.lot_size
    risk_cap = min(r.max_loss_per_trade, s.capital * 0.05)
    budget = s.capital * r.max_capital_per_trade
    q = _pick_option(s.chain, right, budget, cfg)
    sigma = ctx["sd_bar"] * math.sqrt(horizon / m)
    if q is None:
        cheapest = min((x.ltp for x in s.chain if x.right == right and x.ltp > 0), default=None)
        d.vetoes.append(f"capital: {cfg.cur}{s.capital:,.0f} cannot buy one lot ({lot} units) of a {right} with "
                        f"delta ≥ {cfg.strategy.min_delta}" + (f"; cheapest {right} is {cfg.cur}{cheapest * lot:,.0f}/lot"
                                                               if cheapest else ""))
    else:
        entry = tick_up(q.ask or q.ltp)
        dlt = abs(q.delta)
        theta = _theta_cost(q, ctx["last"], s.now, cfg, horizon)
        stop = tick_down(max(0.05, entry - dlt * 0.6 * sigma - theta))
        target = tick_up(entry + dlt * 1.2 * sigma - theta)
        charges = C.round_trip(entry, entry, lot, cfg.costs).total
        d.option, d.qty, d.entry, d.stop, d.target, d.charges = q, lot, entry, stop, target, round(charges, 2)
        d.net_if_target = round(C.net_pnl(entry, target, lot, cfg.costs), 2)
        d.net_if_stop = round(C.net_pnl(entry, stop, lot, cfg.costs), 2)
        d.time_stop = s.now + timedelta(minutes=horizon)
        exp_move = (dlt * sigma - theta) * lot
        if exp_move < 2 * charges:
            d.vetoes.append(f"charges: expected {horizon}-min move ≈ {cfg.cur}{exp_move:.0f} on one lot, less than "
                            f"2× charges ({cfg.cur}{2 * charges:.0f})")
        if -d.net_if_stop > risk_cap:
            d.vetoes.append(f"risk: loss at stop {cfg.cur}{-d.net_if_stop:.0f} > cap {cfg.cur}{risk_cap:.0f} "
                            f"(5% of capital or max_loss_per_trade)")
        if d.net_if_target <= 0:
            d.vetoes.append("even the target loses money after charges")
        elif d.net_if_stop < 0 and d.net_if_target / -d.net_if_stop < 1.2:
            d.vetoes.append(f"reward:risk after charges {d.net_if_target / -d.net_if_stop:.2f} < 1.2")
    # ---- verdict ----------------------------------------------------------------------------------
    d.reasons = [f"price {ctx['last']:.1f} vs VWAP {ctx['vwap']:.1f}, EMA{cfg.strategy.ema_fast} "
                 f"{ctx['ema_fast']:.1f} vs EMA{cfg.strategy.ema_slow} {ctx['ema_slow']:.1f}, "
                 f"opening range {ctx['or_lo']:.1f}–{ctx['or_hi']:.1f}, RSI {ctx['rsi']:.0f}",
                 f"typical {horizon}-min move ≈ ±{sigma:.1f} points"]
    if d.vetoes:
        d.flip = ("all factors line up the same way with |score| ≥ 0.55 and the option's move can beat charges"
                  if not any(v.startswith("capital") for v in d.vetoes) else "more capital, or a smaller lot size")
        return d
    d.action = f"BUY_{right}"
    d.confidence = "high" if abs(score) >= HIGH_CONF else "medium"
    lvl = ctx["vwap"]
    d.flip = f"underlying closes back {'below' if side == 'LONG' else 'above'} VWAP {lvl:.1f} — then skip/exit"
    return d


def _manage(s: Snapshot, cfg: Config, score: float, f: dict, ctx: dict) -> Decision:
    p = s.position
    ltp = next((q.ltp for q in s.chain if q.symbol == p.symbol), None)
    d = Decision("HOLD", round(score, 3), factors={k: round(v, 2) for k, v in f.items()})
    if ltp is None:
        d.action = "EXIT"
        d.vetoes.append("cannot see the option's price — exit rather than fly blind")
        return d
    net_now = C.net_pnl(p.entry, ltp, p.qty, cfg.costs)
    against = (score < -0.3) if p.right == "CE" else (score > 0.3)
    end = datetime.combine(s.now.date(), cfg.risk.square_off)
    why = None
    if ltp <= p.stop:
        why = f"stop hit ({ltp:.2f} ≤ {p.stop:.2f})"
    elif ltp >= p.target:
        why = f"target hit ({ltp:.2f} ≥ {p.target:.2f})"
    elif s.now >= p.opened + timedelta(minutes=10):
        why = "time stop: the 10-minute idea has had its 10 minutes"
    elif against:
        why = f"factors flipped against the position (score {score:+.2f})"
    elif s.now >= end:
        why = "square-off time"
    if why:
        d.action = "EXIT"
        d.reasons.append(why)
    else:
        d.reasons.append(f"stop {p.stop:.2f} < LTP {ltp:.2f} < target {p.target:.2f}")
    d.reasons.append(f"net if closed now ≈ {cfg.cur}{net_now:.2f}")
    return d
