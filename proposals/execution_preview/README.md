# Execution repair preview — September 8, 2026

**Historical proposal, superseded September 14:** protected execution/risk repairs are now integrated; the September 13 release check passed with 202 tests and 3 subtests, with no expected failures. See [the current repair status](../../research/notebooks/2026-09-14_repair_status.md). The pending-implementation and approval statements below describe September 8; deployment verification and profitability remain unproven.

This directory is an isolated, incomplete repair proposal. The scheduler does not
import it. Do not copy these files into the runtime as a release: the submission,
WebSocket integration and legacy-ledger migration work described below remains.
No orders, deployments or production database mutations were made to test it.

## Implemented and tested here

| Draft | Verified behavior | Offline tests |
|---|---|---:|
| `position_tracker.py` | Cumulative fill quantities and executed values are applied once; partial buys create exposure; partial exits retain quantity and total realized PnL across restart; SQLite rollback leaves memory unchanged; only exact, persisted bracket-child relationships can introduce an unregistered protective exit. | 27 |
| `reconciler.py` | UUID identities normalize correctly; pending orders, quantities, cost bases and protection must agree; orphan orders, unrecorded executions, incomplete snapshots and unexplained closures halt comparison; quiet retries do not alert. | 17 |
| `account_snapshot.py` | Current account fields validate without fabricating the removed day-trade count; missing/invalid balances and block flags fail; account blocks and insufficient buying power are distinct; the old count cap explicitly requires a migration decision. | 23 |

All 67 draft tests pass. Their fixtures use IEX attribution, artificial broker
responses and disposable SQLite databases. They provide execution-accounting
evidence only, with no performance evidence. `reconciler.run()` performs broker
and SQLite reads. The tracker writes only the database selected by its caller;
in these tests that database is a temporary fixture.

The full working-tree release check at 20:11 UTC returned **exit 1: 139 passed,
12 expected failures, 3 passing subtests**. The expected failures are the actual
runtime execution regressions; draft passes do not remove them. There is one
upstream WebSocket deprecation warning. `pip check` passes.

```powershell
.venv/Scripts/python.exe -m pytest -q --release-check
```

## Protected implementation still required

1. Integrate cumulative fill handling in the execution callback path. Persist the
   order, fill cursor and position atomically; retain executed values when a
   partially filled order is canceled. Resolve bracket children using exact
   nested broker parent snapshots, and quarantine unsupported trade corrections.
2. Add a durable submission journal and deterministic exit identity. Handle
   broker acceptance followed by a timeout, and fills arriving before the submit
   response has been stored. An ambiguous submission must be queried by its
   identity before any retry. Alerts must not determine whether an order is saved.
3. Cancel the actual working protective legs and confirm broker cancellation and
   remaining holdings before a time exit. Preserve risk checks on every order
   path. A repeated exit intent must not submit a second exit.
4. Reconcile after each connection loss before enabling entries. Reconciliation
   must run without blocking delivery of execution events, and callback failures
   must clear readiness. Quiet retry and worker shutdown must remain reliable.
5. Establish an audited baseline for the Railway volume's existing ledger, then
   replay verified broker executions. The draft deliberately refuses ambiguous
   legacy progress and does not mark unexplained positions closed. Corporate
   actions, replacements and execution corrections need explicit handling.
6. Migrate the account risk integration to the current API contract. Preserve
   existing kill-switch, daily-loss, exposure and trading-window checks. Decide
   explicitly how to retain or replace the configured trade-count cap; the
   account parser does not authorize removing it or substituting a made-up zero.

These steps require approval to edit `tools/execution/` and `tools/risk/` under
the project's `CLAUDE.md`. This proposal does not provide an alternate execution
route around those directories. The protected files remain unchanged.

After integration, remove expected-failure annotations only when each original
regression passes, and add submission/reconnect/failure-injection integration
tests. Verify the Railway volume through a recovery process before a paper
deployment with entries disabled; confirm actual service variables and startup
logs. Neither Linux deployment testing nor the 90-day paper reliability gate is
complete. Profitability remains an independent, unproven requirement.

## Account contract evidence

Alpaca's [migration notice](https://alpaca.markets/blog/finra-retires-the-pdt-rule-introducing-alpacas-new-intraday-margin-framework/)
directs API users to replace the deprecated day-trade fields with `buying_power`
and identifies July 6, 2026 as their removal date. The earlier diagnostic label
“missing broker risk data” was incomplete: `daytrade_count` is intentionally
absent from the new contract. The [official SDK model documentation](https://alpaca.markets/sdks/python/api_reference/trading/models.html)
also makes the legacy count optional. This is an integration migration, not
evidence that the bot's configured trading-frequency limit should be changed.

The full research results and operational snapshot remain in
[the repair assessment](../../research/notebooks/2026-09-08_repair_assessment.md).
