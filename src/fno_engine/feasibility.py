"""The honest maths behind "₹10 a day from ₹10,000"."""
from __future__ import annotations

from . import costs as C
from .config import Config


def report_stock(cfg: Config, price: float) -> str:
    c, cap = cfg.cur, cfg.capital
    qty = max(1, int(cap * cfg.risk.max_capital_per_trade // price))
    ch = C.round_trip(price, price, qty, cfg.costs).total
    be = C.breakeven_exit(price, qty, cfg.costs)
    need = C.exit_for_net(price, qty, cfg.daily_profit_target, cfg.costs)
    daily = cfg.daily_profit_target / cap
    return "\n".join([
        f"Target: {c}{cfg.daily_profit_target:.2f}/day on {c}{cap:,.2f} = {daily:.2%} per day "
        f"= {(1 + daily) ** 250 - 1:.1%} a year compounded.",
        f"{qty} share(s) of {cfg.strategy.underlying} at {c}{price:.2f} = {c}{qty * price:,.2f} position.",
        f"IBKR commissions + fees for one round trip: {c}{ch:.2f} ({ch / (qty * price):.2%} of the position).",
        f"Breakeven exit {c}{be:.2f} (+{be / price - 1:.2%}); to net {c}{cfg.daily_profit_target:.2f}: "
        f"{c}{need:.2f} (+{need / price - 1:.2%}).",
        "",
        "Before the first trade, from India:",
        "  • Sending money abroad (LRS) costs a bank/wire fee plus ~0.5–1% FX markup each way — on ₹10,000 that",
        "    can be ₹1,000+ round trip, i.e. ~100 days of the ₹10 target.",
        "  • LRS allows buying shares with your own money only: no margin, no shorting, no options/futures abroad.",
        "  • Cash account: sale proceeds settle T+1, so you can recycle the same money once a day at most.",
        "  • Gains are taxable in India and foreign holdings must be reported in Schedule FA of your ITR.",
        "This profile is for PAPER trading — to learn whether the setup has an edge before any money moves.",
    ])


def report(cfg: Config, premium: float = 80.0) -> str:
    if cfg.asset == "stock":
        return report_stock(cfg, premium if premium != 80.0 else float(cfg.ibkr.get("synthetic_price", 28.0)))
    lot = cfg.instrument.lot_size
    qty = lot
    ch = C.round_trip(premium, premium, qty, cfg.costs).total
    be = C.breakeven_exit(premium, qty, cfg.costs)
    need = C.exit_for_net(premium, qty, cfg.daily_profit_target, cfg.costs)
    daily = cfg.daily_profit_target / cfg.capital
    annual = (1 + daily) ** 250 - 1
    r_risk = cfg.risk.max_loss_per_trade
    lines = [
        f"Target: ₹{cfg.daily_profit_target:.0f}/day on ₹{cfg.capital:,.0f} = {daily:.2%} per day "
        f"= {annual:.1%} a year compounded (about {daily * 250:.0%} simple).",
        f"For comparison: Nifty's long-run average is about 12% a year; a fixed deposit pays about 7%.",
        "",
        f"One {cfg.instrument.name} option lot = {lot} units. At ₹{premium:.0f} premium that costs ₹{premium * lot:,.0f}.",
        f"Charges for one round trip (buy + sell) at that price: ₹{ch:.2f}  "
        f"(₹{2 * cfg.costs.brokerage_per_order:.0f} of it is Groww brokerage).",
        f"Breakeven exit: ₹{be:.2f} (+{be - premium:.2f} points just to cover charges).",
        f"To net ₹{cfg.daily_profit_target:.0f}: exit at ₹{need:.2f} (+{need - premium:.2f} points).",
        "",
        "Why this is hard:",
        f"  • Charges are ~₹{ch:.0f} per trade, {ch / cfg.daily_profit_target:.1f}x the daily target, paid on winners AND losers.",
        f"  • A loss at the stop is ₹{r_risk:.0f}. One losing trade wipes out {r_risk / cfg.daily_profit_target:.0f} days of target.",
        f"  • To earn ₹{cfg.daily_profit_target:.0f}/day you must AVERAGE ₹{cfg.daily_profit_target:.0f} net across all days, losing days included.",
        "  • SEBI's FY22–FY24 study: about 9 in 10 individual F&O traders lost money; average loss ~₹2 lakh over the period.",
        f"  • ₹{cfg.capital:,.0f} rules out futures (margin for one NIFTY lot is over ₹1.5 lakh) and option selling",
        "    (naked or spreads need far more margin). Only buying options fits, and buyers fight time decay every minute.",
        "",
        "What the engine does about it: one or two high-quality trades at most, a hard stop on every trade, a daily loss",
        "limit, no new trades once the day's target is reached, and a journal that pauses any setup that loses money.",
        "What it cannot do: guarantee a profit on any day. Nobody can.",
    ]
    return "\n".join(lines)
