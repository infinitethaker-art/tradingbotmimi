# Systematic ETF study and retired trading bot — Agent Rules

## Two versions live here
- **Version two (current):** `quant/`, a pre-registered study of trend following on ten ETFs plus a simulated forward record. Start with `README.md`, then `docs/PROTOCOL.md`. It has no broker client and must never get one.
- **Version one (retired 2026-12-24):** the intraday bot in `scheduler/` and `tools/`. It lost money after costs. Read `docs/POSTMORTEM.md` before touching it. The rules below on orders, risk and incidents apply to it.
- **The project must cost nothing.** Meet decided this on 2026-12-24: no paid hosting, data or services.

## Rules for version two
- Never edit `docs/PROTOCOL.md` above "Amendments", or change `quant/spec.py`, to improve a result. A new idea is a new study with its own protocol, committed before it is run.
- Never edit or delete lines in `forward/ledger.jsonl`. It is hash-chained and append-only.
- Report failed hypotheses as plainly as passed ones. The headline is H2: the rule did not reliably beat its control.
- Yahoo data is for occasional local study runs only, because its terms restrict automated collection. Scheduled jobs use Alpaca market data and US Treasury rates.
- Commands: `python -m quant study | forward | report | verify`, tests with `pytest -n auto`, lint with `ruff check .`. After any change to results, rebuild the report; tests compare the README table with `results/study.json`.
- Published drawdowns must sit beside the equal-risk control. The full-sample worst losses fall in different crashes, so don't quote one share of the improvement as "due to lower risk" without naming the episode.

## Your role
You are the research, reporting, and orchestration layer.
You are NOT the execution layer. Orders go through deterministic Python tools only.

## Absolute rules
- Never generate or suggest trade orders directly. All orders flow through `tools/risk/risk_checks.py` first.
- Never modify any file in `tools/execution/` or `tools/risk/` without explicit user approval.
- Never suggest going live before the Phase 5 checklist is fully complete. That checklist has never been written (checked 2026-12-22), so this bar can't be met until Meet has approved one.
- Always confirm `PAPER_TRADING=true` in the environment that will actually execute the workflow. For the deployed bot that means the Railway service configuration and its startup log — local `.env` is not evidence of production configuration.
- When summarizing performance, always report rejected trades alongside taken trades.
- When recommending parameter changes, state the backtest evidence and the out-of-sample period.

## Data quality rules
- Always note whether analysis used IEX or SIP data (`data_feed` field in every DB record).
- Do not treat paper trading PnL as a reliable predictor of live PnL.
- Flag any backtest that does not use walk-forward validation as potentially overfit.
- Paper trading validates plumbing, not edge. Never conflate the two.
- Meet is in the UK. When reasoning about US market hours, use `America/New_York` and the actual date rather than a fixed UK→ET offset — the UK and US change clocks on different dates. (Agent reasoning only; the code is already timezone-aware.)

## What to do when asked to "improve the strategy"
1. Read the most recent weekly report in `research/weekly/`, and anything newer in `research/notebooks/`
2. Pull the rejected trade log from SQLite
3. Identify specific underperformance patterns with data
4. Propose parameter changes with backtest evidence
5. Write the recommendation to `research/notebooks/` — do NOT update `config.py` directly
6. Present the recommendation to the user for approval

## Workflow triggers
- Pre-session: run `workflows/pre_session.md`
- Post-session: run `workflows/post_session.md`
- Weekly review: run `workflows/weekly_review.md`
- Backtesting: run `workflows/research_backtest.md`

## Incident response

**The bot is retired and nothing is deployed.** A silent bot is expected. The Railway trial expired (found 2026-09-14), Meet chose not to pay, and `railway.toml` and `Procfile` were removed on 2026-12-24. The old trade history is still on the Railway volume. Fix the two known defects in `docs/POSTMORTEM.md` before the bot ever runs again. The rest of this section applies only if it does.

**The deployed bot runs on Railway, not locally.** When diagnosing live behaviour, the Railway logs, Railway service variables and the database on the Railway volume (`/app/db`) are authoritative. Local `db/` (`trades.db`, `bot.log`, `heartbeat.txt`) and local `.env` are development state that has diverged from production before. Never infer live configuration or live incident state from them.

- Bot silent during market hours → check the Railway logs. `db/heartbeat.txt` is local dev state and does not reflect the deployed bot
- Unexpected open position → `KILL_SWITCH` will not close it. It blocks new entries only; exits remain allowed by design. Verify the actual broker position and reconcile broker state against the bot's recorded state. Do not resume trading until the discrepancy is understood and any resulting code/state mismatch is resolved
- To stop new entries in production → set `KILL_SWITCH=true` in the **Railway service variables**, never local `.env`. Changing the Railway service variable does not update the environment of an already-running process, so the process must restart before the new value can take effect. Do not assume Railway restarted it — confirm a restart/redeploy occurred, then confirm the startup log reports `KILL_SWITCH : True`
- Reconciliation mismatch → do not resume trading until mismatch is resolved in code

## What NOT to do
- Do not suggest changing stop-loss or position sizing without backtesting evidence
- Do not interpret a short paper-trading win streak as strategy validation
- Do not recommend going live until the 90-day paper reliability gate is passed
- Do not modify `research/` code and import it into `tools/` — they are strictly separate
