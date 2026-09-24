# Integrated repair status — September 14, 2026

**The execution and risk repairs are integrated. The September 14 offline release check passed 212 tests and 3 subtests with no expected failures. Railway rejected deployment because its trial has expired; production startup and profitability remain unverified.** This document supersedes the implementation-status statements in the September 8 repair assessment, proposal README and runbook. Their historical observations and research results remain dated evidence.

The user approved the protected execution/risk work on September 12. This status records the resulting runtime implementation and test evidence; it does not claim a running Railway deployment, completed operational recovery, or permission to trade live.

## What is implemented

| Repair | Resulting behavior and evidence |
|---|---|
| Durable submission identity | [Submission journal](../../tools/execution/submission_journal.py) persists the request and client order identity before dispatch. Once the submission boundary is crossed, an uncertain response is resolved by looking up that identity; it is not blindly resubmitted. The order manager handles broker acceptance followed by a timeout and updates arriving before the HTTP reply. Alert failure cannot erase a saved acknowledgement. |
| Cumulative fill accounting | [Position tracker](../../tools/execution/position_tracker.py) commits order state, cumulative executed quantity/value, and position changes in one SQLite transaction. Partial buys create exposure immediately. Cancellation/rejection retains executed shares. Repeated snapshots do not apply the same fill twice; partial exits preserve remaining quantity and cumulative realized PnL across restart. Failed transactions do not advance memory independently of the database. |
| Protective order ownership | [Reconciler](../../tools/execution/reconciler.py) normalizes broker identities and verifies holdings, cost basis, working orders and protection. Bracket children must be linked to their exact recorded parent. An unrelated order on the same symbol is not accepted as protection. Unknown exposure and unexplained discrepancies halt readiness. |
| Time-exit recovery | [Order manager](../../tools/execution/order_manager.py) gives exits durable identities, cancels verified protective orders, and confirms terminal order state and the broker's explained remaining quantity before selling. Duplicate intents and ambiguous responses cannot blindly create a second exit. A partially filled and then canceled exit is retried only for its verified remainder. Prepared exits can recover after an interruption during cancellation. |
| Stream readiness and recovery | [WebSocket transport](../../tools/execution/ws_client.py) requires authentication and a confirmed `trade_updates` subscription. Disconnects clear readiness; malformed updates, unsupported execution corrections and callback failures stop the transport. [Loop B](../../scheduler/loop_b.py) queues updates promptly and serializes ledger updates and REST recovery on a separate worker. Reconnection requires successful reconciliation before entries resume; a protocol fault is not silently cleared. |
| Existing-ledger migration | [Recovery](../../tools/execution/recovery.py) reconstructs a legacy position only when verified entry/child snapshots explain its shares, cost basis and realized PnL. It retains the broker evidence and previous position in `ledger_migrations`. Unexplained holdings, uncertain historical standalone exits and ambiguous closed histories require a separate audit; they are not rewritten to make reconciliation pass. The actual Railway ledger has not yet been verified by this document. |
| Account contract and entry limits | [Account snapshot](../../tools/risk/account_snapshot.py) validates current account status, restrictions, equity and buying power without requiring a fabricated legacy `daytrade_count`. The existing numerical `MAX_DAYTRADE_COUNT` limit remains as a conservative house throttle: unique BUY orders with fills during the last five NYSE sessions, plus working BUY reservations. This is explicitly not a reconstruction of a regulatory PDT count. Paginated activity/order evidence and local pending submissions reserve capacity; incomplete or stale evidence blocks entry. |
| Risk checks at submission | [Risk checks](../../tools/risk/risk_checks.py) retain paper-only execution, kill switch, daily-loss halt, exposure, entry-window and buying-power checks. A fresh broker snapshot must agree with the equity supplied to the gate. An approval, expiry, stop request or disconnect that changes during a broker refresh can prevent final submission. Exits remain permitted through their risk-checked path when new entries are halted. |
| Bounded broker transport | [Paper client](../../tools/execution/client.py) constructs the paper endpoint, supplies finite connect/read timeouts, and disables automatic SDK POST retries. Recovery owns the decision about an uncertain submission. |
| Sessions, handoff and reporting | The integrated [scheduler](../../scheduler/main.py) handles same-day premarket starts, exchange sessions, early closes, interruptible service waits and worker supervision. It uses a process-held OS lock, defers log-file creation until startup, and preserves the daily baseline/halt on intraday restart. Signals are saved before queue handoff. Reporting distinguishes filled entries, submitted signals, rejected signals and broker rejections, with explicit feed attribution. |

The September 14 changes add a [maintenance startup](../../tools/execution/preflight.py) that exposes only broker reads, creates a verified [SQLite backup](../../tools/reporting/db_backup.py) before schema changes/replay, and keeps the container available for inspection without starting execution workers or sending alerts. The scheduler validates paper mode and the Railway volume at startup, including outside market hours, logs the executing configuration, and supervises its recovery worker. `BOT_MAINTENANCE=true` selects the maintenance path and requires `KILL_SWITCH=true`.

The [Docker build](../../Dockerfile) installs the constrained dependency set and runs the complete offline release check before producing a deployable image. Unused pandas-ta and APScheduler dependencies were removed after confirming no Python module imports them. Indicator formulas are unchanged. Docker's context allowlist and the curated release bundle exclude credentials, local databases, logs and raw research data.

No new MACD, RSI, relative-volume, stop-loss, take-profit, sizing or universe recommendation is justified by these reliability repairs. The account-count migration is documented above as a changed implementation of the retained house limit.

## Verified software result and its limits

The **September 14, 2026** release check on **Windows / Python 3.12.10** completed with **212 passed, 3 passing subtests, no expected failures, exit code 0**, in 44.90 seconds:

```powershell
.venv/Scripts/python.exe -m pytest tests --release-check -q
```

This includes the September 13 result of 202 passing tests and ten maintenance/startup cases. It supersedes the September 8 checkpoints of 72/139 passing tests with 12 expected failures. The release command fails if expected failures remain; the former execution regressions are now ordinary passing cases. The 22 maintenance/scheduler tests also passed in a separate agent's check. Dependency resolution against the final constraints required no package changes; `git diff --check` passed with line-ending notices only.

Tests use fake paper credentials, blocked outbound network, mocked alerts and temporary SQLite databases. They exercise the integrated runtime, including broker timeout after acceptance, fill-before-response ordering, partial-fill/restart accounting, duplicate exits, cancellation uncertainty, reconnect recovery, account-history pagination, migration refusal and worker shutdown. The process lock is also checked using separate Python processes. Relevant suites include [execution lifecycle](../../tests/test_execution_lifecycle.py), [recovery migration](../../tests/test_recovery_migration.py), [risk migration](../../tests/test_risk_migration.py), [WebSocket lifecycle](../../tests/test_ws_lifecycle.py) and [scheduler lifecycle](../../tests/test_scheduler_lifecycle.py).

This establishes the tested software behavior, not actual broker execution quality, Linux startup, restored Railway-volume correctness, continuous operation, or profitability. The Docker/Linux build could not start because Railway refused the deployment request before upload/build. The release count covers the final runtime and maintenance implementation; later edits only adjusted test documentation and dependency packaging.

## Strategy evidence remains insufficient

The preserved [September 8 machine-readable screen](../backtest/2026-09-08_baseline_validation_results.json) uses January 2, 2025–September 4, 2026 inputs. Its chronological test folds cover **April 7, 2025–August 7, 2026**, with expanding prior training and an embargo. The **August 8–September 4** holdout remains marked **unevaluated** in the saved results. Only the frozen baseline was tested; earlier project research already inspected overlapping development history, so these are retrospective screening results with selection-bias limitations, not fresh independent evidence of skill.

The complete **SIP** screen treats SPY and QQQ independently, each with $100,000 initial cash and $1,600 fixed fractional exposure per simulated trade. Taken and rejected counts are paired below. Rejections include technical filters, an already-open position and entry timing; these are simulated candidate rejections, not Railway's production rejected-trade log.

| Symbol / feed | Cost, bps per side | Taken trades | Rejected candidates | Net simulated PnL |
|---|---:|---:|---:|---:|
| SPY / SIP | 0 | 264 | 1,793 | +$11.16 |
| SPY / SIP | 1 | 264 | 1,793 | −$73.32 |
| SPY / SIP | 2 | 264 | 1,793 | −$157.77 |
| SPY / SIP | 5 | 264 | 1,793 | −$411.04 |
| QQQ / SIP | 0 | 231 | 1,791 | +$133.22 |
| QQQ / SIP | 1 | 231 | 1,791 | +$59.29 |
| QQQ / SIP | 2 | 231 | 1,791 | −$14.64 |
| QQQ / SIP | 5 | 231 | 1,791 | −$236.32 |

Both symbols are negative at 2 bps per side. Costs are scenario assumptions, not measured execution costs. The `next_open_market_proxy` omits whole-share limit-entry nonfills, stop-limit gap exposure, real quotes, queue priority, latency, partial fills and shared portfolio risk. The integrated execution repairs do not make this historical proxy equivalent to the broker implementation.

The separately labeled **IEX** dataset failed completeness because the entire **March 10, 2025** regular session is missing for both SPY and QQQ—26 expected bars per symbol. The saved record confirms a targeted IEX requery also returned no bars. Full-period IEX performance was therefore **not computed**; SIP bars were not substituted into IEX. SIP screening does not recommend switching the production feed.

The [external evidence review](2026-09-08_external_evidence_review.md) documents the older simulator defects and comparable primary studies. Those studies support research hypotheses, not a proven profitable copy of this bot. None of the software test counts is strategy-performance evidence.

## Deployment blocked by expired Railway trial

On September 14 at approximately 00:55 UTC, the explicit deployment to project `6b144ecb-c9f2-4868-b803-c10bd9e7528e`, production, worker was rejected with exit code 1:

> Your trial has expired. Please select a plan to continue using Railway.

No deployment was created or started. The most recent listed deployment remains the June 22 deployment in `REMOVED` status. Railway also rejected read-only volume file access because the service has no active deployment. The production database has therefore not been downloaded, backed up, or migrated; the backup routine has been verified on disposable test databases only.

The actual service variables were reread after the attempted deployment and confirmed: `PAPER_TRADING=true`, paper Alpaca URL, `KILL_SWITCH=true`, `BOT_MAINTENANCE=true`, `DRY_RUN=false`, `AUTO_EXECUTE=true`, and `ALPACA_DATA_FEED=iex`. The two maintenance flags were set with `--skip-deploys` before the attempt. These are saved settings, not evidence of an executing process.

At 00:46 UTC the repaired read-only account adapter successfully queried Alpaca using Railway's credentials. It reported an active, unblocked paper account, no positions or pending BUY entries, and a derived entry count of zero over September 4, 8, 9, 10 and 11. The missing legacy count was handled without inventing a broker value. This account read did not verify the full absence of open SELL orders or reconcile the production ledger. No broker orders, cancellations, or Telegram messages were sent in these checks.

The [deployment recovery runbook](2026-09-14_deployment_recovery.md) records the prepared release and next verification steps. An active Railway plan is the immediate external prerequisite; selecting or purchasing a plan was not performed. After deployment becomes available, verify the Linux build result, actual startup banner, volume backup and reconciliation before enabling the paper scheduler. The 90-day reliability gate and Phase 5 remain incomplete, and strategy profitability remains unproven.
