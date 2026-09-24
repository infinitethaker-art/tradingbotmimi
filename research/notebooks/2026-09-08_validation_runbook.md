# Validation and repair runbook — September 8, 2026

**Historical runbook, superseded September 14:** the protected repairs are integrated and the September 13 release check passed with 202 tests and 3 subtests, with no expected failures. See [the current repair status](2026-09-14_repair_status.md) for implementation, test and deployment status. Research reproduction commands and dated evidence below remain useful; the pending-repair and approval sections describe September 8, not the current code.

Status: development repair in progress. No deployment, strategy parameter change, broker order, or Telegram message was sent by this work. The release check remains blocked by known execution regressions.

## Offline software verification

From the project root on Windows:

```powershell
.venv/Scripts/python.exe -m pip install -r requirements-dev.txt
.venv/Scripts/python.exe -m pytest -q --release-check
```

Tests install fake credentials before collecting modules, confirm paper mode in the test process, block outbound network, isolate SQLite, and mock alerts. The process-lock test additionally uses actual separate Python processes. This is software verification; it does not validate profit or the Railway process. The release command intentionally returns a nonzero exit while any known expected failure remains. Normal `pytest -q` alone can return zero with expected failures and must not be treated as release approval.

The inspected environment is Python 3.12 on Windows. Linux/Railway startup and operational replay still require verification after the protected execution fixes. `pip check` currently reports no broken dependencies; there is an upstream WebSocket deprecation warning.

## Reproduce the historical research screen

The standalone harness `research/backtest/validation.py` imports neither production tools nor configuration. It consumes an explicit CSV manifest with data/schedule SHA256 hashes, timezone-aware bar-start timestamps, a single feed and symbol, frozen candidate parameters, and fixed cost assumptions. It rejects incomplete regular sessions, invalid OHLCV, mixed feeds, and changed input hashes.

`research/backtest/fetch_baseline_dataset.py --feed sip` downloads this frozen study from the historical-data endpoint using the identified Railway paper service's credentials in memory. It makes read-only API requests, does not print secrets or read local `.env`, and preserves existing dataset provenance after checking hashes. `--feed iex` downloads the separately labelled IEX dataset. An authenticated Railway CLI is required; this script is intentionally tied to this project's September 8 baseline.

```powershell
.venv/Scripts/python.exe research/backtest/validation.py --manifest .tmp/validation_data/sip/SPY_manifest.json --output .tmp/validation_data/sip/SPY_validation_results.json
.venv/Scripts/python.exe research/backtest/validation.py --manifest .tmp/validation_data/sip/QQQ_manifest.json --output .tmp/validation_data/sip/QQQ_validation_results.json
```

The current preserved datasets span January 2, 2025–September 4, 2026. The first 63 sessions are training, followed by one embargo session and sequential 21-session test folds. Training expands using past sessions only. The single candidate is the frozen current technical baseline, so this run does not optimize parameters. The latest four weeks, August 8–September 4, remain unevaluated. Earlier project research already used part of the development history; chronology does not undo that selection history. Treat these as retrospective screening results, not a newly independent proof of skill.

The technical reference reproduces MACD crossover or positive-histogram acceleration, rolling-50-bar indicator initialization/rounding, RSI/volume filters, and the lack of runtime MACD exits. Its execution is explicitly `next_open_market_proxy`: fractional fixed-dollar exposure, market-stop gap handling, conservative ambiguous-bar ordering, and exchange-calendar flattening. It does **not** reproduce the broker's whole-share limit entries, stop-limit nonfills, intrabar quotes, submission latency, partial fills, or cross-symbol risk limits. There is no production execution-equivalence claim. Every result records taken trades and candidate rejections with a feed label.

Full-period IEX evaluation deliberately fails because both symbols lack the entire March 10, 2025 regular session. A targeted IEX requery also returned no bars; the separate SIP request returned 26 bars per symbol. No feed was substituted into IEX, no data was filled forward, and no missing session was silently dropped. SIP research does not recommend changing the deployed feed.

## Remaining execution repair scope

The reproducible tests are in `tests/test_execution_audit.py`. Expected-failure markers identify known defects; they are not waivers. Before enabling entries, the following need a cohesive repair and successful release check:

1. Persist cumulative fill quantity and cumulative value per order and apply only newly executed shares/value. Duplicate/out-of-order events must not change position or PnL twice.
2. Record partial buys immediately. Preserve their quantity and cost on cancellation/rejection. Persist remaining position quantity and cumulative realized PnL so restarts restore the same state.
3. Make bracket-child sell executions auditable without duplicating realized PnL across positions and orders; attribute each record to its actual feed and entry.
4. Normalize broker SDK UUIDs and classify protective legs by verified order identity and side, rather than accepting every same-symbol order.
5. Reconcile after a WebSocket reconnect before enabling entries, and respect quiet retry alerts on quantity mismatches.
6. Make time exits idempotent across retries, repeated intents and process restarts, including asynchronous bracket cancellation and ambiguous broker responses.
7. Resolve the currently missing broker `daytrade_count` field through supported authoritative broker data. The new submission gate fails closed if this required state cannot be established; zero must not be fabricated.

The likely protected edits are `tools/execution/position_tracker.py`, `order_manager.py`, `reconciler.py`, and `ws_client.py`, with any necessary risk-state changes in `tools/risk/risk_checks.py`. Current `CLAUDE.md` requires explicit user approval before editing these directories. They remain unchanged. Scheduler, reporting, and tests are prepared for the reviewed fixes, but the full execution patch is not yet implemented or validated.

## Restoring Railway paper operation

Observed service: Trading Bot Mimi / production / worker. The September 8 status query returned no active deployments; the recent deployments were removed. The configured volume remains at `/app/db`. Read-only broker requests using the Railway service credentials confirmed the paper endpoint was reachable and reported no open positions or working orders. The service variables specify `PAPER_TRADING=true`; a running startup banner could not be verified because no deployment was active.

After execution repairs, retrieve and inspect the Railway volume database, reconcile it with a fresh broker snapshot, prepare a paper deployment with entries disabled, and verify its actual startup mode/logs, volume, and readiness. Entries require resolved broker/database discrepancies and successful release tests. Remote smoke-order triggering is currently disabled in scheduler startup because its protected execution path has not passed these gates. Restore it only through the deterministic risk-checked path after validation.

The 90-day paper reliability gate and Phase 5 checklist remain unmet or unverified. The repository still has no authoritative Phase 5 checklist. Paper operation can validate plumbing; none of this work authorizes live trading or establishes a profitable strategy.
