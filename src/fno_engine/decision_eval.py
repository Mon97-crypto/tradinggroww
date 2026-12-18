"""Measure the decision engine honestly: replay every minute of past sessions, act on every BUY_* exactly
as the card says (limit entry, stop, target, time stop), and score the result net of charges.

Option prices are Black-Scholes at a fixed IV (no smile, no IV crush) — optimistic. Real data from
`fno fetch` (1-minute candles) is the only meaningful input; synthetic data shows the no-edge baseline.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from . import costs as C
from . import optsim
from .config import Config
from .data import by_day
from .decision import OpenTrade, Snapshot, decide
from .models import Candle


@dataclass
class EvalReport:
    sessions: int = 0
    decisions: int = 0
    no_trade: int = 0
    trades: list[dict] = field(default_factory=list)
    veto_counts: dict[str, int] = field(default_factory=dict)

    def summary(self) -> dict:
        n = len(self.trades)
        nets = [t["net"] for t in self.trades]
        wins = [x for x in nets if x > 0]
        dir_hits = sum(1 for t in self.trades if t["direction_right"])
        return {
            "sessions": self.sessions, "minutes_evaluated": self.decisions,
            "no_trade_pct": self.no_trade / self.decisions if self.decisions else 1.0,
            "trades": n, "win_rate": len(wins) / n if n else 0.0,
            "direction_hit_rate": dir_hits / n if n else 0.0,
            "net_total": round(sum(nets), 2), "avg_net": round(sum(nets) / n, 2) if n else 0.0,
            "charges": round(sum(t["charges"] for t in self.trades), 2),
            "best": round(max(nets), 2) if nets else 0.0, "worst": round(min(nets), 2) if nets else 0.0,
            "exits": {k: sum(1 for t in self.trades if t["exit"] == k) for k in {t["exit"] for t in self.trades}},
        }


def _veto_key(v: str) -> str:
    return v.split(":")[0].split("(")[0].split("—")[0].strip()[:40]


def evaluate(candles: list[Candle], cfg: Config, capital: float, horizon: int = 10, slippage: float = 0.10,
             step: int = 1) -> EvalReport:
    rep = EvalReport()
    for day, sess in by_day(candles).items():
        if day.weekday() >= 5 or day in cfg.holidays:
            continue
        rep.sessions += 1
        m = max(1, int((sess[1].ts - sess[0].ts).total_seconds() // 60)) if len(sess) > 1 else 1
        day_pnl, trades, i = 0.0, 0, 0
        while i < len(sess):
            now = sess[i].ts + timedelta(minutes=m)
            done = sess[: i + 1]
            chain = optsim.synthetic_chain(done[-1].close, now, cfg)
            d = decide(Snapshot(now, done, chain, capital + day_pnl, day_pnl, trades), cfg, horizon)
            rep.decisions += 1
            if not d.action.startswith("BUY"):
                rep.no_trade += 1
                for v in d.vetoes:
                    k = _veto_key(v)
                    rep.veto_counts[k] = rep.veto_counts.get(k, 0) + 1
                i += step
                continue
            q, fill = d.option, d.entry + slippage
            pos = OpenTrade(q.symbol, q.right, fill, d.qty, now, d.stop, d.target)
            exit_px, why, j = None, "time", i + 1
            while j < len(sess):
                c = sess[j]
                t = c.ts + timedelta(minutes=m)
                fav, adv = (c.high, c.low) if q.right == "CE" else (c.low, c.high)
                p_adv = optsim.reprice(q, adv, t, cfg)
                p_fav = optsim.reprice(q, fav, t, cfg)
                if p_adv <= pos.stop:
                    exit_px, why = pos.stop - slippage, "stop"
                elif p_fav >= pos.target:
                    exit_px, why = pos.target, "target"
                elif t >= pos.opened + timedelta(minutes=horizon) or j == len(sess) - 1:
                    exit_px, why = optsim.reprice(q, c.close, t, cfg) - slippage, "time"
                if exit_px is not None:
                    break
                j += 1
            if exit_px is None:  # no candles left
                break
            exit_px = max(0.05, exit_px)
            net = C.net_pnl(pos.entry, exit_px, pos.qty, cfg.costs)
            und_move = sess[min(j, len(sess) - 1)].close - done[-1].close
            rep.trades.append({"ts": now.isoformat(), "action": d.action, "net": round(net, 2), "exit": why,
                               "charges": round(C.round_trip(pos.entry, exit_px, pos.qty, cfg.costs).total, 2),
                               "direction_right": (und_move > 0) == (q.right == "CE"), "score": d.score})
            day_pnl += net
            trades += 1
            i = j + 1
    return rep
