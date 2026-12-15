---
name: nse-fno-engine
description: Operate the Groww F&O trading engine in this repo (NIFTY/BANKNIFTY/SENSEX index options, intraday). Use when the user says "run the engine", "paper trade today", "backtest", "fetch data", "go live", "check my Groww connection", or asks how the engine works. Paper trading is the default; live trading has hard gates.
---

# NSE F&O Engine — operator guide

The engine lives in `src/fno_engine/`, configured by `config/engine.toml`. CLI: `fno <command>`
(install with `pip install -e '.[groww,dev]'`).

## The only sanctioned path to real money

1. `fno feasibility` — show the user the maths of their daily target, charges and breakeven FIRST.
2. `fno doctor` — verify Groww credentials (env vars only: `GROWW_ACCESS_TOKEN`, or `GROWW_API_KEY`
   + `GROWW_TOTP_SECRET` / `GROWW_API_SECRET`). Never write keys to files, never echo them.
3. `fno fetch --days 90` → `fno backtest --csv data/nifty_5m.csv` — real index data, net of charges.
4. `fno paper` during market hours (09:15–15:30 IST) for at least 20 journaled trades.
5. `fno learn` — read LEARNINGS.md with the user. Negative expectancy = do not go live.
6. Only then: `mode = "live"` in config, `FNO_LIVE_CONFIRM=I_ACCEPT_REAL_MONEY_RISK`, `fno live`.
   Each entry asks for a typed `yes`. Exits never wait for a human.

Never skip a step on the user's behalf, never pass `--auto-confirm` or `--skip-paper-check` unless the
user explicitly asks in their own words, and say what that removes.

## Pipeline (mirrors the day-trader skill chain, adapted to India)

scanner/strategy (`strategy.py`, ORB + VWAP + EMA on completed 5-min index candles)
→ option choice (`planner.choose_option`: nearest non-today weekly expiry, delta ~0.40 that fits capital)
→ exit plan (premium stop from underlying stop × delta, capped by rupee risk; target ≥ min R:R NET of charges)
→ sizing (smallest of max-loss / capital-cap / cash, reports which limit decided)
→ risk gate (`risk.py`, can only say no) → executor (paper default; Groww LIMIT MIS + exchange SL order)
→ position manager (stop-before-target, trail to charge-adjusted breakeven at +1R, square off 15:10)
→ journal (`data/journal/trades_<mode>.jsonl`) → learning guard (pauses losing setups).

## Kill switch
`touch data/KILL` — the loop flattens and exits on its next poll. Tell the user about it before any live run.

## Groww facts the code relies on
- SDK `growwapi`; F&O orders: `segment="FNO"`, `product="MIS"`, `exchange="NSE"`.
- LTP keys look like `NSE_NIFTY` (CASH) and `NSE_<trading_symbol>` (FNO).
- Option chain via `get_option_chain(exchange, underlying, expiry_date)`; parsing is defensive —
  run `fno doctor` and fix `_parse_chain` if a real response differs.
