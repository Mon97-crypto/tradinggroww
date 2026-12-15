---
name: nse-fno-review
description: End-of-day / weekly review of the engine's trade journal — regenerate LEARNINGS.md, compute expectancy, charges vs P&L, exit-reason mix, and propose config changes backed by evidence. Use when the user says "review today", "how did the bot do", "what did we learn", "should I go live", or after any paper/live session.
---

# Trade review loop

1. `fno learn --mode paper` (or `--mode live`) → regenerates LEARNINGS.md from `data/journal/`.
2. Report, in rupees and net of charges: trades, win rate, expectancy per trade, average R, charges paid,
   best/worst trade, exit reasons (how many stops vs targets vs square-offs vs breakeven stops).
3. Diagnose with these rules of thumb:
   - Charges > |net P&L| → edge too small for the account; fewer trades, not more.
   - Mostly `square_off` exits → targets too far for intraday; mostly `stop` → entries late or stop noise.
   - Many `breakeven_stop` → trail is too eager; consider 1.5R before trailing.
4. Propose at most ONE config change at a time, with the evidence, and require ≥20 new trades before
   judging it. Never change several knobs at once (you will not know which one mattered).
5. Go-live readiness: ≥20 paper trades, positive expectancy net of charges, max drawdown the user can
   stomach in rupees, and the user has read `fno feasibility`. Otherwise say "not ready" and why.
6. Write durable insights into LEARNINGS.md under a "Human notes" heading (the auto section is regenerated).
