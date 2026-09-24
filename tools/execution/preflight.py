"""Paper maintenance startup: back up and reconcile without broker writes.

Run with --serve to keep the maintenance container available for inspection.
This mode never starts scanners, execution workers, or Telegram delivery.
"""
import argparse
import datetime
import json
import logging
import os
from pathlib import Path
import platform
import signal
import threading

import config
from tools.execution import reconciler, recovery
from tools.execution.client import paper_client
from tools.execution.position_tracker import PositionTracker
from tools.reporting import trade_logger
from tools.reporting.db_backup import backup_before_upgrade
from tools.risk.account_snapshot import fetch_entry_snapshot

logger = logging.getLogger(__name__)


class ReadOnlyBroker:
    """Only expose the broker reads used by account validation and fill replay."""
    _READS = frozenset({"get_account", "get_calendar", "get_all_positions", "get_orders",
                       "get_order_by_id", "get_order_by_client_id", "get", "_base_url"})

    def __init__(self, client):
        self.__client = client

    def __getattr__(self, name):
        if name not in self._READS:
            raise AttributeError("Broker mutation is unavailable in maintenance mode")
        return getattr(self.__client, name)


def run_check(client=None):
    """Caller holds the scheduler lock. Persisted replay may change the ledger."""
    from scheduler.main import _validate_runtime
    _validate_runtime()
    if not config.KILL_SWITCH:
        raise RuntimeError("Maintenance startup requires KILL_SWITCH=true")
    saved = backup_before_upgrade(trade_logger._DB_PATH)
    client = ReadOnlyBroker(client if client is not None else paper_client())
    evidence = fetch_entry_snapshot(client)
    trade_logger.init_db()
    tracker = PositionTracker()
    tracker.load_from_db()
    replayed = recovery.synchronize(client, tracker)
    comparison = reconciler.run(client, send_alert=False)
    return dict(
        mode="PAPER_MAINTENANCE", paper_trading=config.PAPER_TRADING,
        kill_switch=config.KILL_SWITCH, data_feed=config.ALPACA_DATA_FEED,
        observed_at_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        deployment_id=os.environ.get("RAILWAY_DEPLOYMENT_ID"),
        python=platform.python_version(), platform=platform.system(),
        database=str(Path(trade_logger._DB_PATH).resolve()),
        backup=str(saved) if saved else None,
        status=comparison.status.value, messages=comparison.messages,
        replayed_snapshots=replayed, ledger_open_positions=tracker.summary(),
        broker_entry_count=evidence.entry_count,
        broker_pending_entry_count=len(evidence.pending_entry_order_ids),
        broker_exposed_symbols=sorted(evidence.exposed_symbols),
        count_sessions=[day.isoformat() for day in evidence.session_dates],
        account=dict(equity=str(evidence.account.equity),
                     buying_power=str(evidence.account.buying_power),
                     active=evidence.account.active, blocked=evidence.account.blocked),
    )


def main(argv=None):
    from scheduler import main as scheduler
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true", help="Remain in maintenance after checking")
    args = parser.parse_args(argv)
    scheduler._validate_runtime()
    if not config.KILL_SWITCH:
        raise RuntimeError("Maintenance startup requires KILL_SWITCH=true")
    scheduler._configure_logging()
    scheduler._log_runtime_mode()
    scheduler._acquire_lock()
    stopped = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stopped.set())
    try:
        try:
            report = run_check()
        except Exception as exc:
            # Keep the maintenance container inspectable after a legacy mismatch.
            # Raw SDK exception payloads may contain account details; omit them.
            report = dict(mode="PAPER_MAINTENANCE", status="HALT", error_type=type(exc).__name__,
                          observed_at_utc=datetime.datetime.now(datetime.timezone.utc).isoformat())
            logger.error("Maintenance check halted: %s", type(exc).__name__)
        destination = Path(trade_logger._DB_PATH).resolve().parent / "maintenance_report.json"
        destination.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        logger.info("Maintenance result: %s", json.dumps(report))
        if args.serve:
            logger.info("Maintenance container ready for inspection; order submission is unavailable.")
            while not stopped.wait(60):
                logger.info("Maintenance heartbeat: %s", report["status"])
        return 0 if report["status"] == "CLEAN" else 1
    finally:
        scheduler._release_lock()


if __name__ == "__main__":
    raise SystemExit(main())
