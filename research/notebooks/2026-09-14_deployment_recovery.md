# Resume paper deployment after Railway hosting is active

The September 14 release is prepared and passed 212 local tests plus 3 subtests. Railway refused the deployment because the trial expired. No new container is running and the production database has not been modified. The [repair status](2026-09-14_repair_status.md) records the tests and limits.

The existing project is `Trading Bot Mimi` (`6b144ecb-c9f2-4868-b803-c10bd9e7528e`), environment `production`, service `worker` (`2ebc6ac4-396a-4eab-915e-6607e17c965a`). Its existing volume is `cfb359ed-5c31-47fa-9029-49d7a87e187a`, mounted at `/app/db`.

## Prepared state

Railway's saved service variables were verified as paper trading with `BOT_MAINTENANCE=true` and `KILL_SWITCH=true`. No new plan was selected or purchased. Keep both flags true for the first deployment; the maintenance container performs broker reads and audited SQLite recovery, with no execution workers or alerts.

The local curated bundle at `.tmp/railway-release-20260914T005502Z` contains 71 files and no credentials, databases, logs or raw datasets. Its manifest is `.tmp/2026-09-14_release_manifest.json`; its source digest is `6b3d6b2ca664ef0787529fa172432cd8148afd4118fd1191c98fb81a91193e30`. Later root edits only changed test docstrings and reporting documents, so this prepared bundle retains the tested runtime. The bundle is ignored local state; recreate it from reviewed source if it is unavailable rather than deploying an old remote Git revision.

## Deployment and verification

After hosting is active, first reread the **actual Railway service variables** without printing secrets and verify the paper URL and both maintenance flags. Then, from this project directory, deploy the prepared bundle:

```powershell
railway up .tmp/railway-release-20260914T005502Z --path-as-root --detach --json -p 6b144ecb-c9f2-4868-b803-c10bd9e7528e -s worker -e production --message 'Paper maintenance recovery; source 6b3d6b2ca664'
```

This command starts an attempt; it does not prove readiness. Inspect the resulting deployment ID, build logs, and startup logs. The Docker build runs `pip check` and `pytest tests --release-check -q`; a failed check must prevent deployment. No Linux pass has yet been observed.

The startup log must show `PAPER_TRADING : True`, `KILL_SWITCH : True`, IEX, and database `/app/db/trades.db`. It must then report `PAPER_MAINTENANCE` and write `/app/db/maintenance_report.json`. A configured variable alone is not runtime confirmation.

Before any ledger upgrade the maintenance path creates a SQLite backup under `/app/db/backups`, including committed WAL records, and saves its SHA-256 manifest. Download and verify that backup and the maintenance report. A `HALT` report leaves the maintenance process available for inspection; do not classify that as trading readiness or clear the halt without explaining the discrepancy. Production history and its taken/rejected counts still need an authoritative review.

Only after the production ledger and broker agree should the paper scheduler be enabled by changing the maintenance flag and verifying the resulting restart. Keep new entries blocked during startup/readiness acceptance. Then conduct a separately recorded paper operating session through the normal signal and risk gates; do not use remote smoke-order commands or treat synthetic lifecycle tests as broker fills. Record feed, taken/rejected signals, order acknowledgements, fills, reconnect behavior and session shutdown. Paper PnL is not proof of strategy edge.

Current Railway references: [configuration](https://docs.railway.com/config-as-code/reference) and [volumes](https://docs.railway.com/volumes). The volume is available at container startup, not during Docker build or a pre-deploy command; backup/recovery therefore runs at startup. An expired plan must be resolved before the runtime evidence above can be collected.
