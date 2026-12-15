"""Load and validate engine configuration from config/engine.toml."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from datetime import date, time
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "config" / "engine.toml"


def _t(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


@dataclass(frozen=True)
class Instrument:
    name: str
    lot_size: int
    strike_step: int
    exchange: str
    weekly_expiry_weekday: int  # -1 = monthly only


@dataclass(frozen=True)
class Costs:
    brokerage_per_order: float = 20.0
    stt_options_sell: float = 0.0015
    stt_futures_sell: float = 0.0005
    exchange_options: float = 0.0003503
    exchange_futures: float = 0.0000173
    sebi_per_crore: float = 10.0
    stamp_options_buy: float = 0.00003
    stamp_futures_buy: float = 0.00002
    gst: float = 0.18


@dataclass(frozen=True)
class IbkrCosts:
    """IBKR Pro 'Fixed' US-stock pricing + US regulatory sell-side fees."""
    per_share: float = 0.0035          # IBKR Pro Tiered (<=300k shares/month)
    min_per_order: float = 0.35
    max_pct_of_value: float = 0.01
    third_party_per_share: float = 0.003  # Tiered adds exchange + clearing fees (approx.)
    sec_fee_rate: float = 0.0000278      # on sell value; SEC changes it yearly
    finra_taf_per_share: float = 0.000166  # on shares sold
    finra_taf_max: float = 8.30


@dataclass(frozen=True)
class Market:
    timezone: str = "Asia/Kolkata"
    session_open: time = time(9, 15)
    session_close: time = time(15, 30)
    currency: str = "INR"


@dataclass(frozen=True)
class Risk:
    max_loss_per_trade: float = 250.0
    daily_loss_limit: float = 400.0
    max_trades_per_day: int = 2
    max_capital_per_trade: float = 0.70
    min_reward_risk: float = 1.5
    entry_start: time = time(9, 30)
    entry_end: time = time(14, 30)
    square_off: time = time(15, 10)
    expiry_day_cutoff: time = time(13, 0)
    learning_window: int = 20
    learning_min_trades: int = 8


@dataclass(frozen=True)
class Strategy:
    underlying: str = "NIFTY"
    interval_minutes: int = 5
    opening_range_minutes: int = 15
    ema_fast: int = 9
    ema_slow: int = 21
    require_vwap: bool = True
    min_range_points: float = 25
    max_range_points: float = 160
    stop_atr_mult: float = 1.0
    target_r: float = 2.0
    trail_to_breakeven_at_r: float = 1.0
    target_delta: float = 0.45
    min_delta: float = 0.25
    assumed_iv: float = 0.13


@dataclass(frozen=True)
class Config:
    capital: float
    daily_profit_target: float
    mode: str
    risk: Risk
    strategy: Strategy
    costs: Costs | IbkrCosts
    instruments: dict[str, Instrument]
    holidays: frozenset[date] = field(default_factory=frozenset)
    market: Market = field(default_factory=Market)
    asset: str = "option"    # "option" (index options, Groww) or "stock" (cash equities/ETFs, IBKR)
    broker: str = "groww"    # "groww" or "ibkr"
    ibkr: dict = field(default_factory=dict)

    @property
    def instrument(self) -> Instrument:
        return self.instruments[self.strategy.underlying]

    @property
    def cur(self) -> str:
        return "₹" if self.market.currency == "INR" else "$"


def load(path: str | Path | None = None) -> Config:
    p = Path(path) if path else DEFAULT_PATH
    raw = tomllib.loads(p.read_text())
    acc, r, s = raw["account"], raw["risk"], raw["strategy"]
    time_keys = {"entry_start", "entry_end", "square_off", "expiry_day_cutoff"}
    risk = Risk(**{k: (_t(v) if k in time_keys else v) for k, v in r.items()})
    m = raw.get("market", {})
    market = Market(**{k: (_t(v) if k in ("session_open", "session_close") else v) for k, v in m.items()})
    broker = acc.get("broker", "groww")
    cost_cls = IbkrCosts if broker == "ibkr" else Costs
    cfg = Config(
        capital=float(acc["capital"]),
        daily_profit_target=float(acc["daily_profit_target"]),
        mode=acc.get("mode", "paper"),
        risk=risk,
        strategy=Strategy(**s),
        costs=cost_cls(**raw.get("costs", {})),
        instruments={
            k: Instrument(name=k, **v) for k, v in raw.get("instruments", {}).items()
        },
        holidays=frozenset(date.fromisoformat(d) for d in raw.get("calendar", {}).get("holidays", [])),
        market=market,
        asset=acc.get("asset", "option"),
        broker=broker,
        ibkr=raw.get("ibkr", {}),
    )
    validate(cfg)
    return cfg


def validate(cfg: Config) -> None:
    errs = []
    if cfg.mode not in ("paper", "live"):
        errs.append("account.mode must be 'paper' or 'live'")
    if cfg.capital <= 0:
        errs.append("capital must be positive")
    if not 0 < cfg.risk.max_loss_per_trade <= cfg.capital * 0.05:
        errs.append("max_loss_per_trade must be >0 and <= 5% of capital")
    if cfg.risk.daily_loss_limit < cfg.risk.max_loss_per_trade:
        errs.append("daily_loss_limit must be >= max_loss_per_trade")
    if cfg.risk.daily_loss_limit > cfg.capital * 0.10:
        errs.append("daily_loss_limit must be <= 10% of capital")
    if not 0 < cfg.risk.max_capital_per_trade <= 1:
        errs.append("max_capital_per_trade must be in (0, 1]")
    if cfg.asset not in ("option", "stock"):
        errs.append("account.asset must be 'option' or 'stock'")
    if cfg.broker not in ("groww", "ibkr"):
        errs.append("account.broker must be 'groww' or 'ibkr'")
    if cfg.broker == "ibkr" and cfg.asset != "stock":
        errs.append("IBKR profile supports asset='stock' only (LRS forbids derivatives/margin abroad)")
    if cfg.asset == "option" and cfg.strategy.underlying not in cfg.instruments:
        errs.append(f"no [instruments.{cfg.strategy.underlying}] section")
    if errs:
        raise ValueError("Invalid config: " + "; ".join(errs))
