import datetime
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest

from scheduler import main as scheduler
from tools.reporting import trade_logger

ET = ZoneInfo("America/New_York")


@pytest.mark.parametrize("stamp,expected", [
    ("2026-09-08T08:00:00-04:00", "2026-09-08T09:30:00-04:00"),
    ("2026-09-08T16:00:00-04:00", "2026-09-09T09:30:00-04:00"),
    ("2026-09-07T09:00:00-04:00", "2026-09-08T09:30:00-04:00"),
    ("2026-11-27T13:30:00-05:00", "2026-11-30T09:30:00-05:00"),
    ("2026-03-09T12:00:00+00:00", "2026-03-09T09:30:00-04:00"),
])
def test_next_session_uses_current_date_holidays_early_close_and_dst(stamp, expected):
    assert scheduler._next_market_open(datetime.datetime.fromisoformat(stamp)).isoformat() == expected


def test_readiness_does_not_ignore_shutdown_or_dead_thread():
    assert scheduler._readiness_action(True, True, True) == "shutdown"
    assert scheduler._readiness_action(True, False, False) == "exit"


def test_session_supervisor_returns_at_early_close_and_detects_dead_loop(monkeypatch):
    monkeypatch.setattr(scheduler, "_SERVICE_STOP", threading.Event())
    close = datetime.datetime(2026, 11, 27, 13, tzinfo=ET)
    stop = Mock()
    stop.is_set.return_value = False
    alive = SimpleNamespace(is_alive=lambda: True)
    clock = iter([close-datetime.timedelta(seconds=1), close])
    scheduler._supervise_session(close, stop, [alive], now=lambda: next(clock))
    stop.wait.assert_called_once_with(timeout=1)
    with pytest.raises(RuntimeError, match="loop died"):
        scheduler._supervise_session(close, stop, [SimpleNamespace(is_alive=lambda: False)],
                                     now=lambda: close-datetime.timedelta(seconds=1))


def test_session_baseline_survives_intraday_restart_and_resets_next_date():
    baseline, halted = trade_logger.session_risk_baseline("2026-09-08", 10000, "iex")
    assert (baseline, halted) == (10000, False)
    with trade_logger._conn() as conn:
        conn.execute("INSERT INTO signal_events(event_id,timestamp,symbol,data_feed,trading_date_et,"
                     "rejection_reason) VALUES ('loss','2026-09-08T15:00:00Z','SPY','iex',"
                     "'2026-09-08','DAILY_LIMIT')")
    assert trade_logger.session_risk_baseline("2026-09-08", 9700, "iex") == (10000, True)
    assert trade_logger.session_risk_baseline("2026-09-09", 9750, "iex") == (9750, False)


def test_main_releases_process_lock_when_session_startup_fails(monkeypatch):
    import config
    monkeypatch.setattr(config, "validate", lambda: None)
    monkeypatch.setattr(scheduler, "_configure_logging", lambda: None)
    acquired, released = Mock(), Mock()
    monkeypatch.setattr(scheduler, "_acquire_lock", acquired)
    monkeypatch.setattr(scheduler, "_release_lock", released)
    monkeypatch.setattr(scheduler, "_run_session", Mock(side_effect=RuntimeError("broker error")))
    with pytest.raises(RuntimeError, match="broker error"):
        scheduler.main()
    acquired.assert_called_once()
    released.assert_called_once()


@pytest.mark.parametrize("startup_alert_fails", [False, True])
def test_session_wires_daily_baseline_report_and_cleanup(monkeypatch, startup_alert_fails):
    import config
    from tools.reporting import daily_report
    monkeypatch.setattr(scheduler, "_SERVICE_STOP", threading.Event())
    monkeypatch.setattr(scheduler.signal, "signal", lambda *a: None)
    monkeypatch.setattr(scheduler.market_calendar, "is_trading_day", lambda *a: True)
    close = datetime.datetime.now(ET) + datetime.timedelta(hours=1)
    monkeypatch.setattr(scheduler.market_calendar, "market_close_time", lambda *a: close)
    broker = SimpleNamespace(get_account=lambda: SimpleNamespace(equity=9700,last_equity=10000,daytrade_count=0))
    monkeypatch.setattr("tools.execution.client.paper_client", lambda *a, **kw: broker)
    threads, risks, loops = [], [], []
    class FakeThread:
        def __init__(self, target, name, **kwargs):
            self.name, self.alive = name, False
            threads.append(self)
        def start(self): self.alive = True
        def is_alive(self): return self.alive
        def join(self, timeout=None): self.alive = False
    class FakeLoop:
        def __init__(self, risk, *args):
            risks.append(risk)
            loops.append(self)
            self._ready = Mock()
            self._ws = Mock()
            self._consumer_thread = None
            self._recovery_thread = None
            self.stop = Mock()
        def start(self): pass
        def is_ready(self): return True
    monkeypatch.setattr(scheduler.threading, "Thread", FakeThread)
    monkeypatch.setattr(scheduler, "LoopB", FakeLoop)
    monitor = Mock()
    monkeypatch.setattr(scheduler, "_supervise_session", monitor)
    report = Mock()
    monkeypatch.setattr(daily_report, "send_daily_report", report)
    if startup_alert_fails:
        monkeypatch.setattr(scheduler.tg, "alert_session_start", Mock(side_effect=RuntimeError("alert failure")))
        with pytest.raises(RuntimeError, match="alert failure"):
            scheduler._run_session()
        report.assert_not_called()
    else:
        scheduler._run_session()
        report.assert_called_once()
        assert monitor.call_args.args[0] == close
    assert risks[0].session_start_equity == 10000
    assert loops[0].stop.call_count >= 1
    assert all(not thread.is_alive() for thread in threads)


def test_process_lock_rejects_a_second_process_and_can_be_reacquired(monkeypatch, tmp_path):
    lock = str(tmp_path / "scheduler.lock")
    monkeypatch.setattr(scheduler, "_LOCK_PATH", lock)
    code = """
import sys
from scheduler import main
main._LOCK_PATH = sys.argv[1]
try:
    main._acquire_lock()
except RuntimeError:
    sys.exit(17)
main._release_lock()
"""
    scheduler._acquire_lock()
    try:
        blocked = subprocess.run([sys.executable, "-c", code, lock], capture_output=True,
                                 text=True, timeout=30)
        assert blocked.returncode == 17, blocked.stderr
    finally:
        scheduler._release_lock()
    available = subprocess.run([sys.executable, "-c", code, lock], capture_output=True,
                               text=True, timeout=30)
    assert available.returncode == 0, available.stderr
