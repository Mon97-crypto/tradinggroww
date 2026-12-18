"""Command line: fno feasibility | backtest | fetch | paper | live | learn | doctor | plan."""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta

from . import config as config_mod
from . import feasibility
from .journal import Journal, write_learnings

LIVE_ENV = "FNO_LIVE_CONFIRM"
LIVE_PHRASE = "I_ACCEPT_REAL_MONEY_RISK"


def _summary(rep, cfg) -> None:
    s = rep.summary(cfg)
    print(f"sessions {s['sessions']} (traded {s['sessions_traded']}), trades {s['trades']}, win rate {s['win_rate']:.0%}")
    c = cfg.cur
    print(f"net P&L {c}{s['net_pnl']:,.2f} after charges {c}{s['charges']:,.2f}  "
          f"({s['return_on_capital']:.1%} of capital)")
    print(f"average per session {c}{s['avg_per_session']:.2f} | expectancy per trade {c}{s['expectancy_per_trade']:.2f}")
    print(f"days with ≥ {c}{cfg.daily_profit_target:.2f}: {s['days_target_hit']} ({s['pct_days_target_hit']:.0%})")
    print(f"best day {c}{s['best_day']:.2f}, worst day {c}{s['worst_day']:.2f}, max drawdown {c}{s['max_drawdown']:.2f}")
    if rep.refusals:
        print("signals skipped: " + ", ".join(f"{k} ×{v}" for k, v in sorted(rep.refusals.items(), key=lambda x: -x[1])))


def cmd_feasibility(a, cfg):
    print(feasibility.report(cfg, a.premium))


def cmd_backtest(a, cfg):
    from . import backtest, data
    if a.csv:
        candles = data.load_csv(a.csv)
        print(f"backtest on {a.csv}: {len(candles)} candles")
        _summary(backtest.run(candles, cfg, a.slippage), cfg)
        return
    print(f"SYNTHETIC data, {a.days} sessions × {a.seeds} seeds — tests plumbing and cost drag, not real edge.\n")
    totals = []
    for seed in range(1, a.seeds + 1):
        rep = backtest.run(backtest.synthetic_for(cfg, a.days, seed), cfg, a.slippage)
        totals.append(rep.summary(cfg)["net_pnl"])
        if a.seeds == 1 or a.verbose:
            print(f"--- seed {seed}")
            _summary(rep, cfg)
    if a.seeds > 1:
        pos = sum(1 for t in totals if t > 0)
        c = cfg.cur
        print(f"\nacross {a.seeds} runs: mean net {c}{sum(totals) / len(totals):,.2f}, "
              f"profitable runs {pos}/{a.seeds}, best {c}{max(totals):,.2f}, worst {c}{min(totals):,.2f}")


def _journal_key(cfg, mode: str) -> str:
    return mode if cfg.broker == "groww" else f"{cfg.broker}_{mode}"


def _market_data(cfg):
    if cfg.broker == "ibkr":
        from .broker.ibkr import IbkrMarketData, connect
        return IbkrMarketData(connect(cfg.ibkr), cfg.market.timezone, cfg.market.currency)
    from .broker.groww import GrowwMarketData
    return GrowwMarketData(exchange=cfg.instrument.exchange)


def cmd_fetch(a, cfg):
    from .data import save_csv
    md = _market_data(cfg)
    end = datetime.now()
    out, cur = [], end - timedelta(days=a.days)
    while cur < end:  # Groww limits intraday ranges per request; fetch in chunks
        nxt = min(end, cur + timedelta(days=a.chunk))
        out.extend(md.spot_candles(cfg.strategy.underlying, cur, nxt, cfg.strategy.interval_minutes))
        cur = nxt
    uniq = {c.ts: c for c in out}
    save_csv([uniq[k] for k in sorted(uniq)], a.out)
    print(f"saved {len(uniq)} candles to {a.out}")


def _run_engine(cfg, live: bool, auto_confirm: bool, poll: int, local_fills: bool = False):
    from .broker.paper import PaperExecutor
    from .engine import Engine
    md = _market_data(cfg)
    if cfg.broker == "ibkr":
        from .broker.ibkr import IbkrExecutor
        # Orders go to your IBKR PAPER account (simulated money) unless --local-fills.
        ex = PaperExecutor(cfg.capital, slippage=0.01) if local_fills else IbkrExecutor(md.ib, md)
    else:
        from .broker.groww import GrowwExecutor
        ex = GrowwExecutor(md.api, cfg.instrument.exchange, auto_confirm) if live else PaperExecutor(cfg.capital)
    Engine(cfg, md, ex, Journal(mode=_journal_key(cfg, "live" if live else "paper")), poll_seconds=poll).run()


def cmd_paper(a, cfg):
    _run_engine(cfg, live=False, auto_confirm=False, poll=a.poll, local_fills=a.local_fills)


def cmd_live(a, cfg):
    if cfg.broker == "ibkr":
        print("Live trading refused: the IBKR adapter is paper-only. From India it would be LRS-funded, cash-only "
              "and long-only; prove an edge on paper first.")
        sys.exit(2)
    problems = []
    if cfg.mode != "live":
        problems.append('config/engine.toml [account] mode must be "live"')
    if os.environ.get(LIVE_ENV) != LIVE_PHRASE:
        problems.append(f"environment variable {LIVE_ENV}={LIVE_PHRASE} must be set")
    paper = Journal(mode="paper").rows()
    if len(paper) < 20 and not a.skip_paper_check:
        problems.append(f"only {len(paper)} paper trades journaled; trade paper for at least 20 trades first "
                        "(--skip-paper-check to override)")
    if problems:
        print("Live trading refused:\n  - " + "\n  - ".join(problems))
        sys.exit(2)
    _run_engine(cfg, live=True, auto_confirm=a.auto_confirm, poll=a.poll)


def cmd_decide(a, cfg):
    """One read-only decision on live Groww data (or every minute with --watch). Never places orders."""
    import time as _t
    from .decision import OpenTrade, Snapshot, decide
    from .engine import market_clock
    from .optsim import next_expiry
    if cfg.asset != "option":
        raise SystemExit("decide supports the Groww options profile")
    md, clock, und = _market_data(cfg), market_clock(cfg.market.timezone), cfg.strategy.underlying
    while True:
        now = clock()
        o = cfg.market.session_open
        start = now.replace(hour=o.hour, minute=o.minute, second=0, microsecond=0)
        candles = [c for c in md.spot_candles(und, start, now, a.interval)
                   if c.ts.date() == now.date() and c.ts + timedelta(minutes=a.interval) <= now]
        want = next_expiry(now.date(), cfg.instrument, cfg.holidays)
        exps = [e for e in md.expiries(und) if e > now.date()]
        expiry = min(exps, key=lambda e: abs((e - want).days)) if exps else want
        pos = None
        if a.holding:
            h, mi = map(int, a.opened.split(":"))
            pos = OpenTrade(a.holding, a.holding[-2:], a.entry, a.qty, now.replace(hour=h, minute=mi), a.stop, a.target)
        snap = Snapshot(now, candles, md.option_chain(und, expiry), a.capital or cfg.capital, a.day_pnl, a.trades, pos)
        print(f"\n[{now:%H:%M:%S}] {und}")
        print(decide(snap, cfg, a.horizon).render(cfg.cur))
        if not a.watch:
            return
        _t.sleep(60)


def cmd_decide_eval(a, cfg):
    from . import data
    from .decision_eval import evaluate
    cap = a.capital or cfg.capital
    if a.csv:
        sets = [("csv", data.load_csv(a.csv))]
    else:
        print(f"SYNTHETIC 1-min data, {a.days} sessions × {a.seeds} seeds — the no-edge baseline, not proof.\n")
        sets = [(f"seed {k}", data.synthetic_history(a.days, seed=k, interval=1)) for k in range(1, a.seeds + 1)]
    totals = []
    for name, candles in sets:
        rep = evaluate(candles, cfg, cap, a.horizon)
        s = rep.summary()
        totals.append(s["net_total"])
        print(f"--- {name}: {s['sessions']} sessions, capital {cfg.cur}{cap:,.0f}")
        print(f"NO_TRADE {s['no_trade_pct']:.1%} of {s['minutes_evaluated']} minutes; trades {s['trades']}, "
              f"win rate {s['win_rate']:.0%}, direction right {s['direction_hit_rate']:.0%}")
        print(f"net {cfg.cur}{s['net_total']:,.2f} (avg {cfg.cur}{s['avg_net']:.2f}/trade) after charges "
              f"{cfg.cur}{s['charges']:,.2f}; best {s['best']}, worst {s['worst']}; exits {s['exits']}")
        top = sorted(rep.veto_counts.items(), key=lambda x: -x[1])[:5]
        print("most common vetoes: " + "; ".join(f"{k} ×{v}" for k, v in top))
    if len(totals) > 1:
        print(f"\nacross runs: {sum(1 for t in totals if t > 0)}/{len(totals)} profitable, "
              f"mean {cfg.cur}{sum(totals) / len(totals):,.2f}")


def cmd_learn(a, cfg):
    j = Journal(mode=_journal_key(cfg, a.mode))
    print(write_learnings(j.rows(), cfg))


def cmd_doctor(a, cfg):
    md = _market_data(cfg)
    und = cfg.strategy.underlying
    if cfg.broker == "ibkr":
        from .broker.ibkr import IbkrExecutor
        ex = IbkrExecutor(md.ib, md)
        print(f"connected to PAPER account {ex.account}; available {cfg.market.currency} funds {ex.cash():,.2f} "
              f"(engine will use at most {cfg.cur}{cfg.capital:,.2f})")
        print(f"{und} last: {md.spot_ltp(und)}")
        now = datetime.now()
        c = md.spot_candles(und, now - timedelta(days=5), now, cfg.strategy.interval_minutes)
        print(f"candles (5d): {len(c)}; last: {c[-1] if c else None}")
        md.ib.disconnect()
        return
    print("spot LTP:", md.spot_ltp(und))
    exps = md.expiries(und)
    print("expiries:", [e.isoformat() for e in exps[:4]])
    if exps:
        chain = md.option_chain(und, exps[0])
        print(f"chain rows: {len(chain)}; sample:", chain[len(chain) // 2] if chain else None)
    now = datetime.now()
    c = md.spot_candles(und, now - timedelta(days=3), now, cfg.strategy.interval_minutes)
    print(f"candles (3d): {len(c)}; last: {c[-1] if c else None}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="fno", description="Intraday engine: NSE options on Groww, US ETFs on IBKR paper")
    p.add_argument("--config", help="path to a profile: config/engine.toml (Groww, default) or config/ibkr.toml")
    p.add_argument("--capital", type=float, help="override capital for this run (paper/backtest experiments)")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("feasibility", help="the maths of your daily target")
    s.add_argument("--premium", type=float, default=80.0)
    s = sub.add_parser("backtest", help="backtest on a CSV or synthetic data")
    s.add_argument("--csv")
    s.add_argument("--days", type=int, default=120)
    s.add_argument("--seeds", type=int, default=1)
    s.add_argument("--slippage", type=float, default=0.10)
    s.add_argument("-v", "--verbose", action="store_true")
    s = sub.add_parser("fetch", help="download candles from the profile's broker to CSV")
    s.add_argument("--days", type=int, default=90)
    s.add_argument("--chunk", type=int, default=25)
    s.add_argument("--out", default="data/nifty_5m.csv")
    for name in ("paper", "live"):
        s = sub.add_parser(name, help=f"run the {name} trading loop on live market data")
        s.add_argument("--poll", type=int, default=15)
        if name == "paper":
            s.add_argument("--local-fills", action="store_true",
                           help="IBKR: simulate fills locally instead of sending orders to the paper account")
        if name == "live":
            s.add_argument("--auto-confirm", action="store_true", help="skip per-order 'yes' prompt (not advised)")
            s.add_argument("--skip-paper-check", action="store_true")
    s = sub.add_parser("learn", help="rebuild LEARNINGS.md from the journal")
    s.add_argument("--mode", default="paper", choices=["paper", "live"])
    sub.add_parser("doctor", help="verify Groww credentials and response shapes")
    s = sub.add_parser("decide", help="read-only BUY_CE / BUY_PE / NO_TRADE for the next 5-10 min (Groww data)")
    s.add_argument("--interval", type=int, default=1, help="candle minutes (1 or 5)")
    s.add_argument("--horizon", type=int, default=10)
    s.add_argument("--day-pnl", type=float, default=0.0, help="net P&L already booked today")
    s.add_argument("--trades", type=int, default=0, help="trades already taken today")
    s.add_argument("--watch", action="store_true", help="re-decide every minute")
    s.add_argument("--holding", help="option symbol you hold (switches to HOLD/EXIT)")
    s.add_argument("--entry", type=float, default=0.0)
    s.add_argument("--qty", type=int, default=0)
    s.add_argument("--opened", default="09:15", help="HH:MM you entered")
    s.add_argument("--stop", type=float, default=0.0)
    s.add_argument("--target", type=float, default=0.0)
    s = sub.add_parser("decide-eval", help="replay the decision engine minute by minute and score it")
    s.add_argument("--csv", help="1-minute candles (fno fetch with interval_minutes = 1)")
    s.add_argument("--days", type=int, default=40)
    s.add_argument("--seeds", type=int, default=3)
    s.add_argument("--horizon", type=int, default=10)
    a = p.parse_args(argv)
    cfg = config_mod.load(a.config)
    if a.capital and a.cmd not in ("decide", "decide-eval"):  # decide uses capital per snapshot instead
        import dataclasses
        cfg = dataclasses.replace(cfg, capital=a.capital)
        config_mod.validate(cfg)
    {"feasibility": cmd_feasibility, "backtest": cmd_backtest, "fetch": cmd_fetch, "paper": cmd_paper,
     "live": cmd_live, "learn": cmd_learn, "doctor": cmd_doctor,
     "decide": cmd_decide, "decide-eval": cmd_decide_eval}[a.cmd](a, cfg)


if __name__ == "__main__":
    main()
