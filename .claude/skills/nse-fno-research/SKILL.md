---
name: nse-fno-research
description: Research or add a new intraday setup for the F&O engine without fooling yourself — real data, costs included, out-of-sample checks, minimum trade counts. Use when the user asks to "improve the strategy", "add a new setup", "optimize parameters", "make it more profitable" or "find an edge".
---

# Strategy research protocol

1. Data: real index candles from Groww (`fno fetch --days 180`). Synthetic data (`fno backtest` without
   `--csv`) tests plumbing and cost drag only — on it, the ORB setup loses in ~16 of 20 random years,
   which is the expected result for any strategy on a random walk. Never present synthetic P&L as edge.
2. Split: first 70% of sessions to design, last 30% untouched until the end. One look at the holdout.
3. Costs on, slippage on (`--slippage 0.10` minimum; use 0.25 for illiquid strikes).
4. Minimum 100 trades before trusting a win rate; report expectancy with its spread across periods.
5. A new setup = a new class like `OrbStrategy` with its own `name` (the journal and learning guard key
   off it). Keep the Signal contract: side, underlying stop, human-readable reason.
6. Keep the backtest honest: decide on completed candles, stop-before-target inside a bar, square off
   at 15:10, BS option model at fixed IV is optimistic (no IV crush after breakouts) — say so.
7. Parallel research with ruflo: read-only researchers may run concurrently (one per setup or parameter
   region) and report numbers; only one integration owner edits `config/engine.toml` and `src/`.
8. Ship only if out-of-sample expectancy is positive net of charges; then paper trade it ≥20 trades.
