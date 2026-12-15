"""Turn a Signal into a fully-sized TradePlan: pick the option, set stop/target on premium, size in lots.

Sizing takes the SMALLEST of three limits and says which one decided it:
  * max_loss_per_trade  — net loss at the stop (charges included) must fit
  * capital cap         — premium outlay <= capital * max_capital_per_trade
  * cash                — premium outlay <= available cash
A plan whose single lot breaks a limit is refused rather than squeezed.
"""
from __future__ import annotations

import math

from . import costs as C
from .config import Config
from .models import OptionQuote, Signal, TradePlan

TICK = 0.05


def tick_down(p: float) -> float:
    return math.floor(p / TICK + 1e-9) * TICK


def tick_up(p: float) -> float:
    return math.ceil(p / TICK - 1e-9) * TICK


def choose_option(signal: Signal, chain: list[OptionQuote], cfg: Config, cash: float) -> OptionQuote | None:
    right = "CE" if signal.side == "LONG" else "PE"
    lot = cfg.instrument.lot_size
    budget = min(cash, cfg.capital * cfg.risk.max_capital_per_trade)
    cands = [q for q in chain if q.right == right and q.ltp > 0 and q.delta is not None
             and abs(q.delta) >= cfg.strategy.min_delta and q.ltp * lot <= budget]
    if not cands:
        return None
    return min(cands, key=lambda q: (abs(abs(q.delta) - cfg.strategy.target_delta), q.ltp))


def build_plan(signal: Signal, option: OptionQuote, cfg: Config, cash: float) -> tuple[TradePlan | None, str]:
    """Return (plan, "") or (None, reason it was refused)."""
    lot, costs, r = cfg.instrument.lot_size, cfg.costs, cfg.risk
    entry = tick_up(option.ask or option.ltp)
    d = abs(option.delta or 0.5)
    und_risk = abs(signal.underlying_price - signal.underlying_stop)
    structure_stop = tick_down(entry - d * und_risk)
    # Rupee stop: the premium at which ONE lot loses exactly max_loss_per_trade after charges.
    rupee_stop = tick_up(C.exit_for_net(entry, lot, -r.max_loss_per_trade, costs))
    notes = []
    stop = max(structure_stop, rupee_stop)
    if rupee_stop > structure_stop:
        notes.append(f"stop tightened from structure {structure_stop:.2f} to rupee cap {rupee_stop:.2f}")
    if stop <= TICK or stop >= entry:
        return None, f"no valid stop (entry {entry:.2f}, stop {stop:.2f})"
    if (entry - stop) < 0.25 * d * und_risk:
        return None, "rupee cap leaves a stop far tighter than the setup needs — skip (noise would hit it)"
    loss_1 = -C.net_pnl(entry, stop, lot, costs)
    by_loss = int(r.max_loss_per_trade // loss_1) if loss_1 > 0 else 0
    by_cap = int((cfg.capital * r.max_capital_per_trade) // (entry * lot))
    by_cash = int(cash // (entry * lot))
    limits = {"max loss per trade": by_loss, "capital cap": by_cap, "cash": by_cash}
    lots = min(limits.values())
    decided = min(limits, key=limits.get)
    if lots < 1:
        return None, f"one lot breaks the {decided} limit (1 lot = ₹{entry * lot:,.0f} premium, ₹{loss_1:,.0f} risk)"
    qty = lots * lot
    max_loss = -C.net_pnl(entry, stop, qty, costs)
    # Target: the larger of target_r on premium points and the price that nets min_reward_risk after charges.
    gross_t = entry + cfg.strategy.target_r * (entry - stop)
    net_t = C.exit_for_net(entry, qty, r.min_reward_risk * max_loss, costs)
    target = tick_up(max(gross_t, net_t))
    if target > entry + 0.6 * entry:
        return None, f"target {target:.2f} needs a >60% premium move — unrealistic intraday"
    reward = C.net_pnl(entry, target, qty, costs)
    if reward <= 0 or reward / max_loss < r.min_reward_risk:
        return None, f"net reward:risk {reward:.0f}:{max_loss:.0f} below {r.min_reward_risk} after charges"
    be = C.breakeven_exit(entry, qty, costs)
    notes.append(f"breakeven exit after charges: {be:.2f} (+{be - entry:.2f} pts)")
    return TradePlan(signal, option, lots, qty, entry, stop, target, round(max_loss, 2),
                     round(reward, 2), decided, notes), ""
