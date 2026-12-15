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
    print(f"net P&L ₹{s['net_pnl']:,.2f} after charges ₹{s['charges']:,.2f}  "
          f"({s['return_on_capital']:.1%} of capital)")
    print(f"average per session ₹{s['avg_per_session']:.2f} | expectancy per trade ₹{s['expectancy_per_trade']:.2f}")
    print(f"days with ≥ ₹{cfg.daily_profit_target:.0f}: {s['days_target_hit']} ({s['pct_days_target_hit']:.0%})")
    print(f"best day ₹{s['best_day']:.2f}, worst day ₹{s['worst_day']:.2f}, max drawdown ₹{s['max_drawdown']:.2f}")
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
        rep = backtest.run(data.synthetic_history(a.days, seed=seed), cfg, a.slippage)
        totals.append(rep.summary(cfg)["net_pnl"])
        if a.seeds == 1 or a.verbose:
            print(f"--- seed {seed}")
            _summary(rep, cfg)
    if a.seeds > 1:
        pos = sum(1 for t in totals if t > 0)
        print(f"\nacross {a.seeds} runs: mean net ₹{sum(totals) / len(totals):,.2f}, "
              f"profitable runs {pos}/{a.seeds}, best ₹{max(totals):,.2f}, worst ₹{min(totals):,.2f}")


def cmd_fetch(a, cfg):
    from .broker.groww import GrowwMarketData
    from .data import save_csv
    md = GrowwMarketData(exchange=cfg.instrument.exchange)
    end = datetime.now()
    out, cur = [], end - timedelta(days=a.days)
    while cur < end:  # Groww limits intraday ranges per request; fetch in chunks
        nxt = min(end, cur + timedelta(days=a.chunk))
        out.extend(md.spot_candles(cfg.strategy.underlying, cur, nxt, cfg.strategy.interval_minutes))
        cur = nxt
    uniq = {c.ts: c for c in out}
    save_csv([uniq[k] for k in sorted(uniq)], a.out)
    print(f"saved {len(uniq)} candles to {a.out}")


def _run_engine(cfg, live: bool, auto_confirm: bool, poll: int):
    from .broker.groww import GrowwExecutor, GrowwMarketData
    from .broker.paper import PaperExecutor
    from .engine import Engine
    md = GrowwMarketData(exchange=cfg.instrument.exchange)
    ex = GrowwExecutor(md.api, cfg.instrument.exchange, auto_confirm) if live else PaperExecutor(cfg.capital)
    Engine(cfg, md, ex, Journal(mode="live" if live else "paper"), poll_seconds=poll).run()


def cmd_paper(a, cfg):
    _run_engine(cfg, live=False, auto_confirm=False, poll=a.poll)


def cmd_live(a, cfg):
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


def cmd_learn(a, cfg):
    j = Journal(mode=a.mode)
    print(write_learnings(j.rows(), cfg))


def cmd_doctor(a, cfg):
    from .broker.groww import GrowwMarketData
    md = GrowwMarketData(exchange=cfg.instrument.exchange)
    und = cfg.strategy.underlying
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
    p = argparse.ArgumentParser(prog="fno", description="Indian F&O intraday engine for Groww (paper by default)")
    p.add_argument("--config", help="path to engine.toml")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("feasibility", help="the maths of your daily target")
    s.add_argument("--premium", type=float, default=80.0)
    s = sub.add_parser("backtest", help="backtest on a CSV or synthetic data")
    s.add_argument("--csv")
    s.add_argument("--days", type=int, default=120)
    s.add_argument("--seeds", type=int, default=1)
    s.add_argument("--slippage", type=float, default=0.10)
    s.add_argument("-v", "--verbose", action="store_true")
    s = sub.add_parser("fetch", help="download index candles from Groww to CSV")
    s.add_argument("--days", type=int, default=90)
    s.add_argument("--chunk", type=int, default=25)
    s.add_argument("--out", default="data/nifty_5m.csv")
    for name in ("paper", "live"):
        s = sub.add_parser(name, help=f"run the {name} trading loop on live Groww data")
        s.add_argument("--poll", type=int, default=15)
        if name == "live":
            s.add_argument("--auto-confirm", action="store_true", help="skip per-order 'yes' prompt (not advised)")
            s.add_argument("--skip-paper-check", action="store_true")
    s = sub.add_parser("learn", help="rebuild LEARNINGS.md from the journal")
    s.add_argument("--mode", default="paper", choices=["paper", "live"])
    sub.add_parser("doctor", help="verify Groww credentials and response shapes")
    a = p.parse_args(argv)
    cfg = config_mod.load(a.config)
    {"feasibility": cmd_feasibility, "backtest": cmd_backtest, "fetch": cmd_fetch, "paper": cmd_paper,
     "live": cmd_live, "learn": cmd_learn, "doctor": cmd_doctor}[a.cmd](a, cfg)


if __name__ == "__main__":
    main()
