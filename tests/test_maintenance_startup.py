import logging
from pathlib import Path
import sqlite3
import threading

import pytest

import config
from scheduler import main as scheduler
from tools.execution import preflight
from tools.reporting import trade_logger
from tools.reporting.db_backup import backup_before_upgrade


def test_backup_includes_wal_and_preserves_first_snapshot(tmp_path):
    database = tmp_path / "history.db"
    writer = sqlite3.connect(database)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE evidence (value TEXT)")
        writer.execute("INSERT INTO evidence VALUES ('before upgrade')")
        writer.commit()
        saved = backup_before_upgrade(database)
        writer.execute("INSERT INTO evidence VALUES ('after upgrade')")
        writer.commit()
        assert backup_before_upgrade(database) == saved
        with sqlite3.connect(saved) as original:
            assert original.execute("SELECT * FROM evidence").fetchall() == [('before upgrade',)]
            assert original.execute("PRAGMA integrity_check").fetchone() == ('ok',)
    finally:
        writer.close()


def test_backup_corruption_prevents_startup(tmp_path):
    database = tmp_path / "history.db"
    with sqlite3.connect(database) as source:
        source.execute("CREATE TABLE evidence (value TEXT)")
    saved = backup_before_upgrade(database)
    saved.write_bytes(b"changed backup")
    with pytest.raises(RuntimeError, match="has changed"):
        backup_before_upgrade(database)


def test_new_database_needs_no_fabricated_backup(tmp_path):
    assert backup_before_upgrade(tmp_path / "new.db") is None


def test_maintenance_reconciles_empty_paper_ledger_with_no_broker_writes(broker, monkeypatch):
    monkeypatch.setenv("KILL_SWITCH", "true")
    def forbidden(*args, **kwargs):
        pytest.fail("Maintenance attempted a broker mutation")
    monkeypatch.setattr(broker, "submit_order", forbidden)
    monkeypatch.setattr(broker, "cancel_order_by_id", forbidden)
    report = preflight.run_check(broker)
    assert report['status'] == 'CLEAN'
    assert report['mode'] == 'PAPER_MAINTENANCE'
    assert report['replayed_snapshots'] == 0
    assert report['broker_exposed_symbols'] == []
    assert Path(report['backup']).is_file()
    assert report['kill_switch'] is True
    with pytest.raises(AttributeError, match="mutation"):
        preflight.ReadOnlyBroker(broker).submit_order


def test_maintenance_requires_entries_blocked_before_backup(broker, monkeypatch):
    monkeypatch.setattr(preflight, 'backup_before_upgrade', lambda *args: pytest.fail('backup before gate'))
    with pytest.raises(RuntimeError, match='KILL_SWITCH=true'):
        preflight.run_check(broker)


def test_runtime_checks_paper_mode_even_when_service_stopped(monkeypatch):
    monkeypatch.setattr(config, 'validate', lambda: None)
    monkeypatch.setattr(config, 'PAPER_TRADING', False)
    with pytest.raises(RuntimeError, match='PAPER_TRADING=true'):
        scheduler.run_forever()


def test_runtime_banner_exists_without_entering_market_session(monkeypatch, caplog):
    stopped = threading.Event()
    stopped.set()
    monkeypatch.setattr(scheduler, '_SERVICE_STOP', stopped)
    monkeypatch.setattr(scheduler, '_configure_logging', lambda: None)
    monkeypatch.setattr(scheduler.signal, 'signal', lambda *args: None)
    with caplog.at_level(logging.INFO):
        scheduler.run_forever()
    assert 'PAPER_TRADING : True' in caplog.text
    assert 'DATA_FEED     : iex' in caplog.text


def test_railway_requires_actual_configured_volume(monkeypatch, tmp_path):
    monkeypatch.setenv('RAILWAY_ENVIRONMENT_ID', 'test-environment')
    monkeypatch.delenv('RAILWAY_VOLUME_MOUNT_PATH', raising=False)
    with pytest.raises(RuntimeError, match='database volume'):
        scheduler._validate_runtime()
    monkeypatch.setenv('RAILWAY_VOLUME_MOUNT_PATH', str(tmp_path))
    monkeypatch.setattr(scheduler, '_DB_DIR', str(tmp_path))
    scheduler._validate_runtime()


def test_maintenance_entrypoint_cannot_start_trading_loop(monkeypatch):
    monkeypatch.setenv('BOT_MAINTENANCE', 'true')
    monkeypatch.setattr(scheduler, 'run_forever', lambda: pytest.fail('Trading loop started'))
    calls = []
    monkeypatch.setattr(preflight, 'main', lambda args: calls.append(args) or 0)
    assert scheduler.entrypoint() == 0
    assert calls == [['--serve']]


def test_invalid_maintenance_flag_cannot_start_trading_loop(monkeypatch):
    monkeypatch.setenv('BOT_MAINTENANCE', 'treu')
    monkeypatch.setattr(scheduler, 'run_forever', lambda: pytest.fail('Trading loop started'))
    with pytest.raises(RuntimeError, match='BOT_MAINTENANCE'):
        scheduler.entrypoint()
