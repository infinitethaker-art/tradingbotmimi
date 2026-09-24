"""Offline tests use fake credentials, disposable state, and no outbound network."""
import os
import socket
import sys
import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Set these before collecting modules: config.load() must never see real secrets.
_TEST_ENV = {
    "PAPER_TRADING": "true", "DRY_RUN": "false", "LIVE_CONFIRMED": "",
    "ALPACA_API_KEY": "offline-test-key", "ALPACA_SECRET_KEY": "offline-test-secret",
    "ALPACA_BASE_URL": "https://paper-api.alpaca.markets",
    "ALPACA_DATA_URL": "https://data.alpaca.markets", "ALPACA_DATA_FEED": "iex",
    "TELEGRAM_BOT_TOKEN": "offline-test-token", "TELEGRAM_CHAT_ID": "offline-test-chat",
    "KILL_SWITCH": "false", "AUTO_EXECUTE": "false", "WATCHLIST": "SPY",
    "MAX_OPEN_POSITIONS": "1", "MVP_POSITION_NOTIONAL_USD": "500",
    "MAX_DAYTRADE_COUNT": "2", "MAX_DAILY_LOSS_PCT": "0.03",
    "STOP_LOSS_PCT": "0.02", "TAKE_PROFIT_PCT": "0.04",
    "RSI_LOW": "35", "RSI_HIGH": "65", "MIN_RELATIVE_VOLUME": "1.2",
    "TRADE_START_OFFSET_MIN": "15", "TRADE_END_OFFSET_MIN": "30",
    "SMOKE_TEST_MODE": "false", "ENABLE_SCAN_LOGS": "false",
}
os.environ.update(_TEST_ENV)


def pytest_addoption(parser):
    parser.addoption("--release-check", action="store_true",
                     help="Fail if any known regression is still an expected failure")


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if (session.config.getoption("--release-check") and reporter is not None
            and reporter.stats.get("xfailed")):
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


@pytest.fixture(autouse=True)
def offline_environment(monkeypatch, tmp_path):
    import config
    from tools.alerts import telegram_bot
    from tools.reporting import trade_logger

    for key, value in _TEST_ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_ID", raising=False)
    monkeypatch.delenv("RAILWAY_VOLUME_MOUNT_PATH", raising=False)
    config.load()
    assert config.PAPER_TRADING is True
    monkeypatch.setattr(trade_logger, "_DB_PATH", str(tmp_path / "trades.db"))
    trade_logger.init_db()

    def no_network(*args, **kwargs):
        raise AssertionError("Outbound network is disabled in offline tests")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket.socket, "connect_ex", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    # Preserve real alert functions between tests, including older manual patches.
    for name in dir(telegram_bot):
        if name.startswith("alert_") or name in ("send_raw", "daily_report", "send_midday_status"):
            monkeypatch.setattr(telegram_bot, name, lambda *args, **kwargs: True)
    yield


@pytest.fixture
def broker(monkeypatch):
    from tests.fake_broker import FakeBroker
    monkeypatch.setattr('tools.data.market_calendar.is_within_trading_window',lambda **kwargs:True)
    return FakeBroker()


@pytest.fixture
def signal_intent():
    from tools.reporting import trade_logger
    now=datetime.datetime.now(datetime.timezone.utc)
    event={key:None for key in trade_logger._SIGNAL_REQUIRED}
    event.update(event_id='signal-1',timestamp=now.isoformat(),symbol='SPY',data_feed='iex',
        signal_type='ENTER_LONG',bar_close=100,bar_timestamp=now.isoformat(),disposition='QUEUED',
        intent_id='approved-1',decision='APPROVED',expires_at=(now+datetime.timedelta(minutes=2)).isoformat())
    trade_logger.log_signal(event)
    return event
