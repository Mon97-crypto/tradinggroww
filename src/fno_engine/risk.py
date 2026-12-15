"""Risk gate. Every plan passes through `check()` before any order can be sent. It can only say no."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

from .config import Config
from .models import TradePlan


@dataclass
class DayState:
    day: date
    realized: float = 0.0
    trades: int = 0
    open_risk: float = 0.0
    halted: str = ""
    log: list[str] = field(default_factory=list)


class RiskManager:
    def __init__(self, cfg: Config, paused_setups: set[str] | None = None):
        self.cfg = cfg
        self.state: DayState | None = None
        self.paused_setups = paused_setups or set()

    def new_day(self, d: date) -> DayState:
        self.state = DayState(d)
        return self.state

    def is_expiry_day(self, d: date) -> bool:
        if self.cfg.asset != "option":
            return False
        wd = self.cfg.instrument.weekly_expiry_weekday
        return wd >= 0 and d.weekday() == wd

    def check(self, plan: TradePlan, now: datetime) -> tuple[bool, str]:
        cfg, r, s = self.cfg, self.cfg.risk, self.state
        assert s is not None, "call new_day() first"
        t = now.time()
        if now.date() in cfg.holidays or now.weekday() >= 5:
            return False, "market closed (weekend/holiday)"
        if s.halted:
            return False, f"halted for the day: {s.halted}"
        if s.realized >= cfg.daily_profit_target:
            return False, f"daily target {cfg.cur}{cfg.daily_profit_target:.2f} reached ({cfg.cur}{s.realized:.2f}) — protecting it"
        if t < r.entry_start or t > r.entry_end:
            return False, f"outside entry window {r.entry_start:%H:%M}–{r.entry_end:%H:%M}"
        if self.is_expiry_day(now.date()) and t > r.expiry_day_cutoff:
            return False, f"expiry day, past {r.expiry_day_cutoff:%H:%M} cutoff"
        if s.trades >= r.max_trades_per_day:
            return False, f"max {r.max_trades_per_day} trades/day reached"
        if plan.signal.setup in self.paused_setups:
            return False, f"setup '{plan.signal.setup}' paused by learning guard (negative recent expectancy)"
        if plan.stop <= 0 or plan.stop >= plan.entry:
            return False, "plan has no valid stop"
        if plan.max_loss > r.max_loss_per_trade + 1e-6:
            return False, f"loss at stop {cfg.cur}{plan.max_loss:.2f} > max {cfg.cur}{r.max_loss_per_trade:.2f}"
        if plan.reward / plan.max_loss < r.min_reward_risk:
            return False, "reward:risk below minimum"
        worst_day = s.realized - s.open_risk - plan.max_loss
        if worst_day < -r.daily_loss_limit:
            return False, f"would risk breaching daily loss limit {cfg.cur}{r.daily_loss_limit:.2f} (worst case {cfg.cur}{worst_day:.2f})"
        if plan.entry * plan.qty > cfg.capital * r.max_capital_per_trade + 1e-6:
            return False, "premium exceeds per-trade capital cap"
        return True, "ok"

    def on_entry(self, plan: TradePlan) -> None:
        assert self.state
        self.state.trades += 1
        self.state.open_risk += plan.max_loss

    def on_exit(self, plan: TradePlan, net: float) -> None:
        s = self.state
        assert s
        s.open_risk = max(0.0, s.open_risk - plan.max_loss)
        s.realized += net
        if s.realized <= -self.cfg.risk.daily_loss_limit:
            s.halted = f"daily loss limit hit ({self.cfg.cur}{s.realized:.2f})"
