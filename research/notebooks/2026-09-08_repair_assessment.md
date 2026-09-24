# Repair and validation assessment — September 8, 2026

**Historical checkpoint, superseded September 14:** the approved execution/risk repairs are integrated, and the September 13 release check passed with 202 tests and 3 subtests, with no expected failures. See [the current repair status](2026-09-14_repair_status.md). The unresolved-code and approval statements below retain their September 8 context; deployment verification is pending and profitability remains unproven.

**The bot is not ready to restart, and profitability is not established.** This assessment distinguishes verified repairs from the remaining execution defects. No live trading, paper orders, deployment, strategy-parameter change, or real alert was performed.

**20:11 UTC update:** An isolated execution repair preview now has 67 passing
tests. The complete working tree has **139 passing tests, 12 expected failures
and 3 passing subtests**; the release command correctly returns exit 1. The
protected runtime files remain unchanged. See [the reviewable preview and its
remaining integration work](../../proposals/execution_preview/README.md).
The software-test counts below describe the earlier 72-test checkpoint.

The account-field diagnosis is also clarified: Alpaca intentionally removed
`daytrade_count` on July 6, 2026, and [directs integrations to use
`buying_power`](https://alpaca.markets/blog/finra-retires-the-pdt-rule-introducing-alpacas-new-intraday-margin-framework/).
The current runtime's dependency on the removed field therefore blocks entries.
The preview validates the current contract, but migration of the existing
trade-count policy and integration into the protected risk path remain pending.

## What is verified

At 00:42 UTC, read-only requests using the Railway service's paper credentials returned an active paper account with no open positions or working orders. A fresh Railway status query showed zero active worker deployments. Its service variables specify paper mode and IEX; an executing startup log and the database on `/app/db` could not be inspected without an active deployment. This does not establish when the worker stopped or how many historical production signals were rejected. The local May 21 development database has zero taken entries and one manually rejected entry, on IEX; it is not production evidence.

Upstream Git was fetched read-only. Its additional commits concern README/license material; the execution fixes are not already present upstream. Local safety guidance and research history were retained. No commits were pushed.

## Repairs made in the working tree

- Session scheduling recognizes a same-day premarket boot, holidays, changing DST offsets, and early closes. Sessions now end, report, and start again with a fresh daily state; an intraday restart retains the first daily equity baseline and any recorded daily halt. A real OS file lock replaces the unsafe PID-only check. Startup failures and thread death trigger cleanup.
- Entry intents carry explicit approval and expiry. Signals are committed before queue handoff, avoiding an order/parent foreign-key race. Manual approval cannot cross symbols or intents. Queue failures are recorded. The consumer checks fresh broker equity, day-trade state and held/pending exposure immediately before submission; concurrent tracker updates cannot erase that snapshot. Stop/disconnect during refresh blocks submission.
- The data path discards the newly opened bar returned by Alpaca's inclusive endpoint and rejects stale entry bars. Feed labels remain explicit.
- Reporting distinguishes actual filled entries, submitted signals, rejected signals and broker-rejected orders. Realized PnL is sourced from closed positions, with unresolved closures flagged, and smoke trades excluded. Remaining partial-fill accounting defects mean the ledger is not yet certified.
- An isolated research harness validates input hashes, calendar completeness, causal bar timing, costs, gaps, initial-capital drawdown, and train/test/embargo boundaries. It is explicitly a market-execution proxy. Remote smoke-order triggering is disabled until its protected execution path is repaired and tested.

## Software tests

The complete offline release command produced **72 passing tests, 12 expected failures, and 3 passing subtests** on Python 3.12/Windows. It returned exit code **1**, as required: expected failures are known blockers, not successful checks. Network and alerts were mocked and SQLite isolated. Separate processes verified the actual process lock. `pip check` found no broken dependencies. One upstream WebSocket deprecation warning remains. Linux/Railway execution is not verified.

The 12 unresolved cases concern partial-buy tracking, cancel-after-partial accounting, cumulative and duplicate sells, persisted remaining quantity, full cumulative realized PnL, bracket-child auditability, UUID reconciliation, unknown same-symbol orders, quiet retry alerts, reconnect reconciliation, and duplicate time exits. The broker snapshot also lacks a usable `daytrade_count`; the new gate deliberately blocks on unavailable risk state rather than inventing zero. See the repair scope in [the validation runbook](2026-09-08_validation_runbook.md).

## Strategy evidence

Input window: January 2, 2025–September 4, 2026. Chronological test folds: April 7, 2025–August 7, 2026. The latest four-week holdout, August 8–September 4, is untouched. The current technical parameters were frozen before downloading/evaluating this dataset. Because previous project studies inspected overlapping history, these folds are a retrospective screen and are potentially affected by selection bias; they are not new independent evidence of skill.

Full-period **IEX** evaluation failed its completeness gate: March 10, 2025 is entirely absent for SPY and QQQ, confirmed by a second targeted request. No missing session was discarded and no feed was mixed into it. A separate complete **SIP** dataset was evaluated with the same frozen technical settings, a $100,000 account and $1,600 fixed exposure per trade. Each symbol is independent. Rejected counts include filtered technical candidates, occupied-position and timing rejections; they are not the inaccessible production rejected-trade log.

| Symbol / SIP | Cost, bps per side | Taken | Rejected candidates | Net simulated PnL | Account return |
|---|---:|---:|---:|---:|---:|
| SPY | 0 | 264 | 1793 | $+11.16 | +0.0112% |
| SPY | 1 | 264 | 1793 | $-73.32 | -0.0733% |
| SPY | 2 | 264 | 1793 | $-157.77 | -0.1578% |
| SPY | 5 | 264 | 1793 | $-411.04 | -0.4110% |
| QQQ | 0 | 231 | 1791 | $+133.22 | +0.1332% |
| QQQ | 1 | 231 | 1791 | $+59.29 | +0.0593% |
| QQQ | 2 | 231 | 1791 | $-14.64 | -0.0146% |
| QQQ | 5 | 231 | 1791 | $-236.32 | -0.2363% |

At 2 bps per side both screens are negative. This does not support a profitable implementation or a production parameter change. The market proxy omits whole-share limit-entry nonfills, stop-limit gap exposure, actual quotes, queue priority, partial fills and shared portfolio risk. It therefore cannot certify the deployed strategy even if a gross or low-cost scenario is positive. The old backtests' same-close fills, exit mismatch and overstated validation claims are documented in [the primary-source research review](2026-09-08_external_evidence_review.md). Published comparable studies provide hypotheses, not a proven copy of this bot.

Machine-readable summaries, hashes, assumptions and split boundaries are saved in `research/backtest/2026-09-08_baseline_validation_results.json`; the immutable raw inputs and full trade/rejection ledgers remain under `.tmp/validation_data/`. Reproduction commands are in the runbook.

## Decision still required

The authorized scheduler, data, reporting and research work is implemented and tested. `tools/execution/` and `tools/risk/` remain unchanged because `CLAUDE.md` explicitly requires user approval. Approval is needed for the scoped fill-ledger, reconciliation and idempotency repairs before the bot can pass its release check. The full protected implementation is not yet prepared or tested; this is approval to perform those code changes, not approval of an already completed execution patch or a deployment.

After those repairs, the Railway database must be recovered and reconciled, a paper deployment with entries disabled must be checked through its actual startup logs, and the remaining reliability gates must be satisfied. Neither the 90-day paper gate nor the missing authoritative Phase 5 checklist can be declared passed. The original working-and-profitable objective remains open.
