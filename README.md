# tradinggroww — intraday engine: NSE options on Groww, US ETFs on IBKR paper

An index-options (NIFTY by default) intraday trading engine for the Groww Trade API. It **paper trades by
default**, measures every result **net of Groww charges**, and has a risk gate that can only say no.

> **Read this first.** No code can guarantee ₹10 a day. ₹10/day on ₹10,000 is 0.1% a day, about 28% a
> year compounded. Each round trip costs ≈ ₹59 in charges (about 6× the daily target), and one stopped-out
> trade costs ≈ ₹450, which is 45 days of target. SEBI found about 9 in 10 individual F&O traders lose money.
> Run `fno feasibility` and read the output before risking anything.

## Quick start

```bash
pip install -e '.[groww,dev]'
```

```bash
fno feasibility
```

```bash
fno backtest --days 250 --seeds 20
```

```bash
pytest
```

With Groww API credentials (set as environment variables, never committed):

```bash
export GROWW_API_KEY=...
export GROWW_TOTP_SECRET=...
```

```bash
fno doctor
```

```bash
fno fetch --days 90 && fno backtest --csv data/nifty_5m.csv
```

```bash
fno paper
```

## The path to live trading (enforced by `fno live`)

1. `fno feasibility` → `fno doctor` → backtest on **real** data with `fno fetch`.
2. `fno paper` during market hours until **≥ 20 trades** are journaled.
3. `fno learn` → read `LEARNINGS.md`. Negative expectancy means do not go live.
4. Set `mode = "live"` in `config/engine.toml` and `FNO_LIVE_CONFIRM=I_ACCEPT_REAL_MONEY_RISK`, then
   run `fno live`. Each entry needs a typed `yes`. Exits never wait for you, and an exchange-side SL order
   protects every position. Kill switch: `touch data/KILL`.

## How it trades

| Stage | Module | Rule |
|---|---|---|
| Signal | `strategy.py` | 09:15–09:30 opening range; a 5-min close beyond it, with VWAP and EMA9/21 agreeing. The range must be 25–160 points wide. |
| Option | `planner.py` | Nearest weekly expiry (never same-day). Delta ≈ 0.40, and the premium must fit 70% of capital. |
| Stop | `planner.py` | Underlying stop = the tighter of the OR midpoint and 1×ATR, converted to premium through delta. Capped so the net loss is ≤ ₹450. |
| Target | `planner.py` | ≥ 2R on premium, and ≥ 1.5× net risk **after charges**. |
| Size | `planner.py` | The smallest of max-loss, capital cap and cash. Reports which limit decided it. |
| Gate | `risk.py` | Entry window 09:30–14:30. Max 2 trades a day. Daily loss limit ₹600. Expiry-day cutoff 13:00. **No new trades once the day is up ₹10.** |
| Manage | `position.py` | Stop assumed before target inside a bar. Trail to charge-adjusted breakeven at +1R. Square off at 15:10. |
| Learn | `journal.py` | Every trade is journaled. A setup with negative recent expectancy is paused automatically. |

## What the backtests say (honestly)

On synthetic random-walk data (250 sessions × 20 seeds) the system lost money in 16 of 20 runs: mean
−₹7,332 a year, worst −₹20,338. Charges ran ≈ ₹62 per trade. That is what any strategy does on noise. It
proves the plumbing and the cost drag, not an edge. Only real data (`fno fetch`) and paper trading can show
whether the setup has an edge, and the engine will not let you go live without the paper trades.

## IBKR paper trading (US stocks/ETFs)

A second profile, `config/ibkr.toml`, runs the same strategy, risk gate and journal on a US ETF through an
**Interactive Brokers paper account**. It is long only and cash only, because that is all India's LRS
allows a resident to do abroad. The adapter refuses any account that isn't a paper account (`DU…`), and
`fno live` refuses the IBKR profile.

1. Open an IBKR account. In Client Portal, turn on paper trading and note your paper username.
2. Install TWS or IB Gateway. Log in with the **paper** username, then enable the API (TWS: *File →
   Global Configuration → API → Settings → Enable ActiveX and Socket Clients*). Ports: TWS paper 7497,
   Gateway paper 4002. Set `port` in `config/ibkr.toml` to match.
3. Real-time US data needs a market-data subscription. With `market_data_type = 3` you get free 15-minute
   delayed data, which is fine to check the connection but useless for intraday entries.

```bash
pip install -e '.[ibkr,dev]'
```

```bash
fno --config config/ibkr.toml feasibility
```

```bash
fno --config config/ibkr.toml doctor
```

```bash
fno --config config/ibkr.toml paper
```

Orders go to your IBKR paper account: a limit entry, a resting stop order at IB, a stop that trails to
breakeven, and a limit exit that falls back to a market order. Add `--local-fills` to simulate fills
without sending orders. `--capital 2000` experiments with a larger paper stake. Trades are journaled to
`data/journal/trades_ibkr_paper.jsonl`. Review them with `fno --config config/ibkr.toml learn`.

**What the numbers say:** at $115 (≈ ₹10,000) you can buy about 3 shares of a $28 ETF. IBKR's minimum
commissions make a round trip cost ≈ $0.72, which is 0.86% of the position and about 5× the price risk of
a sensible intraday stop. On synthetic data no trade reached its target in 250 sessions. Small-account
intraday trading is even more cost-bound in the US than in India, before counting the LRS remittance fees.

## PULSE: 5–10 minute decision card (read-only)

`src/fno_engine/decision.py` answers **BUY CE / BUY PE / NO TRADE** (or **HOLD / EXIT** for an open
trade) for the next 10 minutes. It never places orders. NO TRADE is the default. A BUY needs all of these:
- trend, VWAP and momentum all agree
- the opening range doesn't disagree
- |score| ≥ 0.55
- every veto passes: time window, daily limits, overextension, capital, charges, risk, and reward:risk
  after charges

```bash
fno decide --watch
```

```bash
fno --capital 500 decide-eval --days 40
```

```bash
fno decide-eval --csv data/nifty_1m.csv
```

The first command decides every minute on live Groww data. The second shows what ₹500 can do (nothing).
The third scores the engine on real 1-minute data; set `interval_minutes = 1` before `fno fetch`.

**In Chrome:** the same rules, written for Claude in Chrome, are in `.claude/skills/groww-pulse/SKILL.md`.
Open Groww → F&O → NIFTY, set the chart to 1-minute with VWAP, EMA 9, EMA 21, RSI 14 and ATR 14, then:
- **Saved prompt (if your Claude for Chrome supports one):** save the skill body (everything after the
  second `---`) as a shortcut named `pulse`.
- **Otherwise:** paste the skill body as the first message of a chat. From then on just type **PULSE**.
- **claude.ai skill:** zip the `groww-pulse` folder and upload it in Claude's settings under Skills. Use the
  paste method if the extension doesn't pick it up.

**Honest numbers:**
- **₹500:** 0 trades in 15,000 evaluated minutes. One NIFTY lot (65 units) caps the premium at ₹7.69,
  which is lottery-ticket strikes only.
- **₹10,000:** it trades in about 0.1% of minutes. Synthetic results range from −₹5,901 to +₹1,251, the
  no-edge baseline.
- Its strength is unproven until `decide-eval` on real data shows positive expectancy after charges.

## Ruflo + Claude Code

`ruflo init` set up multi-agent orchestration: `CLAUDE.md`, `.mcp.json` (the ruflo MCP server),
`.claude-flow/` and the swarm skills. The project skills in `.claude/skills/nse-fno-*` hold what was learned
building this engine:

- `nse-fno-engine`: how to operate the engine, and the only sanctioned path to live trading
- `nse-fno-risk`: Indian F&O charges, lot sizes, expiries, margin realities and sizing rules
- `nse-fno-review`: the daily and weekly journal review, with one config change at a time
- `nse-fno-research`: how to add or optimise a setup without overfitting
- `ibkr-paper`: the IBKR paper profile, the LRS rules for trading abroad, and US cost facts
- `groww-pulse`: the magic word **PULSE**, a read-only decision card from the Groww page in the browser

Validated decision rules and evaluation findings are also stored in ruflo memory (namespace `trading`).

Charges, lot sizes and expiry days change with NSE/SEBI circulars and the Union Budget. Verify
`config/engine.toml` against your Groww contract note before trading.
