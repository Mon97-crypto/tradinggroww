---
name: nse-fno-risk
description: Indian F&O risk and cost facts for small accounts — Groww charges, STT, lot sizes, expiry days, margin realities, position sizing, daily limits. Use whenever sizing a trade, changing risk settings in config/engine.toml, answering "how much can I make/lose", or when a user asks for a guaranteed daily profit.
---

# NSE F&O risk rules (learned building this engine)

## Hard truths to state plainly
- No strategy guarantees a daily profit. Never promise one; never describe a backtest as a forecast.
- SEBI's FY22–FY24 study: ~9 in 10 individual F&O traders lost money.
- ₹10/day on ₹10,000 is 0.1%/day ≈ 28% a year compounded — above what most professionals achieve.

## Costs dominate small accounts (Groww, verify against a contract note)
- Brokerage ₹20 per executed order → ₹40 per round trip before anything else.
- STT 0.15% of sell-side option premium; 0.05% on futures sell (Budget 2026, from 1 Apr 2026).
- NSE txn 0.03503% of option premium turnover; SEBI ₹10/crore; stamp 0.003% buy; GST 18% on
  brokerage + exchange + SEBI.
- One NIFTY lot at ₹80 premium: ~₹59 per round trip; breakeven ≈ +0.92 points. Always quote NET.

## Contract facts (re-check each NSE circular; they change)
- Lot sizes: NIFTY 65, BANKNIFTY 30, FINNIFTY 60, SENSEX 20.
- Weekly expiries: NIFTY Tuesday (NSE), SENSEX Thursday (BSE). BANKNIFTY/FINNIFTY monthly only.
- Index options are European, cash-settled. Do not trade same-day expiry with a small account.

## What ₹10,000 can and cannot do
- Futures: no (one NIFTY lot needs well over ₹1.5 lakh margin).
- Option selling / spreads: no (margin far above ₹10k; unlimited or large defined risk).
- Option buying, 1 lot: yes, barely. A sane stop costs ₹300–₹500 per trade, so a ₹250 risk cap
  produces zero valid trades — this engine proved it in backtest.

## Sizing rules
1. Every trade has a stop before entry. No stop, no trade.
2. Loss at stop (net of charges) ≤ `max_loss_per_trade`; daily realized + open risk ≥ −`daily_loss_limit`.
3. Net reward:risk ≥ `min_reward_risk` AFTER charges (charges shrink reward and grow risk).
4. After the daily target is hit: no new entries. After the daily loss limit: halt.
5. Never raise risk limits after a loss, to "make it back", or because a backtest looked good on
   synthetic data. Learning may only REDUCE risk.
