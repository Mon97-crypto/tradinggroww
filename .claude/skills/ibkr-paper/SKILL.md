---
name: ibkr-paper
description: Run the engine against an Interactive Brokers PAPER account (US stocks/ETFs, long only, cash only) and explain what an Indian resident can legally do abroad. Use when the user mentions IBKR, Interactive Brokers, TWS, IB Gateway, US stocks, foreign markets, LRS, or "trade abroad".
---

# IBKR paper profile

Profile: `config/ibkr.toml` (pass `--config config/ibkr.toml` before the subcommand).
Adapter: `src/fno_engine/broker/ibkr.py` (`ib_async`). Planner: `src/fno_engine/equity.py`.

## Setup checklist (user's machine, not this container)
1. IBKR account → Client Portal → enable paper trading → paper username.
2. TWS or IB Gateway logged in with the PAPER username; API enabled; port 7497 (TWS) / 4002 (Gateway).
3. US market-data subscription for real-time bars, or `market_data_type = 3` (delayed — connection test only).
4. `pip install -e '.[ibkr,dev]'` → `fno --config config/ibkr.toml doctor` → `... paper`.

## Hard rules
- Paper only: the adapter refuses non-`D…` accounts; `fno live` refuses this profile. Do not remove either
  guard unless the user explicitly asks and has read `feasibility` — and then point out the LRS rules.
- Long only, cash only. LRS forbids residents margin, shorting and derivatives abroad. Never suggest
  offshore forex/CFD apps (Exness, OctaFX, IQ Option, Olymp Trade, Binomo…): many are on RBI's alert list.
  Legal forex for residents = currency derivatives on NSE/BSE via an Indian broker.
- Exits never wait on a human; an IB-side STP order protects every position; `sell()` checks the held
  quantity first so a fired stop can never turn an exit into a short.

## Cost facts (IBKR Pro Tiered, verify)
$0.0035/share, $0.35 min, capped at 1% of value, plus ~$0.003/share exchange/clearing; SEC fee and FINRA
TAF on sells. With ~$115, ~3 shares: ≈ $0.72 per round trip ≈ 0.86% of the position — more than a normal
intraday stop. Also LRS remittance fees + FX markup each way. State this before any "make money" claim.
