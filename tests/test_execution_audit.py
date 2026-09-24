"""Offline execution regressions with no credentials, network, or workspace DB writes.

Run with ``python -m pytest tests/test_execution_audit.py --release-check``.
These formerly failing cases now exercise the repaired runtime as ordinary
passing regressions. The release check rejects remaining expected failures.
All simulated data is labelled IEX; these tests measure plumbing, not returns.
"""
import datetime
import gc
import os
from pathlib import Path
import queue
import socket
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
import uuid
from tools.risk.account_snapshot import _NYSE


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
UTC = datetime.timezone.utc
STAMP = "2026-09-08T14:00:00+00:00"


class ExecutionAuditTests(unittest.TestCase):
    def setUp(self):
        self._patch(mock.patch.dict(os.environ, {
            "PAPER_TRADING": "true",
            "DRY_RUN": "false",
            "KILL_SWITCH": "false",
            "ALPACA_API_KEY": "offline-test-key",
            "ALPACA_SECRET_KEY": "offline-test-secret",
            "ALPACA_BASE_URL": "https://paper-api.alpaca.markets",
            "ALPACA_DATA_FEED": "iex",
            "TELEGRAM_BOT_TOKEN": "offline-test-token",
            "TELEGRAM_CHAT_ID": "offline-test-chat",
            "MAX_OPEN_POSITIONS": "1",
            "MAX_DAYTRADE_COUNT": "2",
            "MAX_DAILY_LOSS_PCT": "0.03",
            "MVP_POSITION_NOTIONAL_USD": "1000",
            "LIVE_CONFIRMED": "",
        }))
        self._patch(mock.patch.object(
            socket.socket, "connect", side_effect=AssertionError("Network disabled in execution audit")
        ))
        self._patch(mock.patch(
            "requests.sessions.Session.request", side_effect=AssertionError("HTTP disabled in execution audit")
        ))
        import config
        config.load()
        self.assertEqual(os.environ["PAPER_TRADING"], "true")
        self.assertIs(config.PAPER_TRADING, True)
        self.config = config
        self._patch(mock.patch.object(config, "load", return_value=None))

        from scheduler import loop_b
        from tools.alerts import telegram_bot
        from tools.execution import order_manager, reconciler
        from tools.execution.position_tracker import PositionTracker
        from tools.execution.ws_client import AlpacaWSClient
        from tools.reporting import trade_logger
        from tools.risk import risk_checks

        self.loop_b_module = loop_b
        self.order_manager = order_manager
        self.reconciler = reconciler
        self.trade_logger = trade_logger
        self.risk_checks = risk_checks
        self.ws_type = AlpacaWSClient
        self.tracker_type = PositionTracker
        self.alerts = {
            name: self._patch(mock.patch.object(telegram_bot, name))
            for name in dir(telegram_bot)
            if name.startswith("alert_") or name == "send_raw"
        }
        self.tmp = tempfile.TemporaryDirectory(prefix="execution-audit-")
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(gc.collect)
        self._patch(mock.patch.object(trade_logger, "_DB_PATH", str(Path(self.tmp.name) / "test.db")))
        # sqlite's context manager commits but does not close. Expected-failure
        # tracebacks can retain those connections, so close every handle before
        # TemporaryDirectory attempts removal on Windows.
        original_conn = trade_logger._conn
        connections = []

        def isolated_conn():
            conn = original_conn()
            connections.append(conn)
            return conn

        self._patch(mock.patch.object(trade_logger, "_conn", side_effect=isolated_conn))
        self.addCleanup(lambda: [conn.close() for conn in connections])
        trade_logger.init_db()
        self.update_disposition = self._patch(mock.patch.object(
            trade_logger, "update_signal_disposition", create=True
        ))
        self.tracker = PositionTracker()
        self.risk = risk_checks.RiskState(10000)
        self.lb = loop_b.LoopB(self.risk, self.tracker, queue.Queue())
        self.broker = mock.Mock()
        self.broker.get_account.return_value = SimpleNamespace(equity="10000", last_equity="10000", buying_power="10000",
            currency="USD",status="ACTIVE",account_blocked=False,trading_blocked=False,
            trade_suspended_by_user=False,daytrade_count=0)
        self.broker.get_all_positions.return_value = []
        self.broker.get_orders.return_value = []
        self.broker.get_calendar.side_effect = lambda request: [SimpleNamespace(date=day.date())
            for day in _NYSE.schedule(start_date=request.start,end_date=request.end).index]
        def broker_get(path,data=None):
            if path=='/account/activities/FILL':
                return []
            if path=='/orders':
                return [dict(id=f'pending-{i}',symbol=o.symbol,side=o.side,qty='10',filled_qty='0',
                    status='accepted',submitted_at=datetime.datetime.now(UTC).isoformat())
                    for i,o in enumerate(self.broker.get_orders())]
            raise AssertionError(path)
        self.broker.get.side_effect = broker_get
        self.lb._trading_client = self.broker
        self._patch(mock.patch("tools.data.market_calendar.is_within_trading_window", return_value=True))
        self.submit = self._patch(mock.patch.object(order_manager, "submit_bracket_entry", return_value=None))
        self._patch(mock.patch.object(loop_b.time, "sleep", return_value=None))

    def _patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def _insert_order(self, order_id="entry", side="buy", status="accepted"):
        with self.trade_logger._conn() as conn:
            conn.execute(
                "INSERT INTO order_events (order_id, client_order_id, symbol, data_feed, side, "
                "order_type, qty, filled_qty, status) VALUES (?, ?, 'SPY', 'iex', ?, 'bracket', 10, 0, ?)",
                (order_id, "client-" + order_id, side, status),
            )

    def _open_long(self):
        self._insert_order("entry", status="filled")
        return self.tracker.on_entry_fill("SPY", "entry", 100.0, 10, 1000, 98.0, 104.0, STAMP)

    @staticmethod
    def _fill(order_id, side, cumulative_qty, average_price=102.0):
        return {
            "timestamp": STAMP,
            "order": {
                "id": order_id, "symbol": "SPY", "side": side,
                "qty": "10", "filled_qty": str(cumulative_qty),
                "filled_avg_price": str(average_price), "submitted_at": STAMP,
            },
        }

    @staticmethod
    def _intent():
        return {
            "event_id": "signal", "intent_id": "approval", "decision": "APPROVED",
            "signal_type": "ENTER_LONG", "symbol": "SPY", "data_feed": "iex",
            "bar_timestamp": STAMP, "bar_close": 100,
            "expires_at": (datetime.datetime.now(UTC) + datetime.timedelta(seconds=60)).isoformat(),
        }

    def _reconcile(self, positions, orders, send_alert=False):
        self.broker.get_all_positions.return_value = positions
        self.broker.get_orders.return_value = orders
        return self.reconciler.run(self.broker, send_alert=send_alert)

    def test_buy_partial_fill_creates_position_and_reserves_risk_capacity(self):
        self._insert_order()
        self.lb._handle_partial_fill(self._fill("entry", "buy", 3, 100))
        pos = self.tracker.get("SPY")
        self.assertIsNotNone(pos, "A partial buy is real exposure")
        self.assertEqual(pos.qty, 3)
        self.assertEqual(self.risk.summary()["open_positions"], 1)

    def test_cancel_after_partial_preserves_executed_quantity(self):
        self._insert_order()
        event = self._fill("entry", "buy", 3, 100)
        self.lb._handle_partial_fill(event)
        self.lb._handle_cancel(event)
        with self.trade_logger._conn() as conn:
            row = conn.execute("SELECT * FROM order_events WHERE order_id='entry'").fetchone()
        self.assertEqual(row["status"], "canceled")
        self.assertEqual(row["filled_qty"], 3)
        self.assertEqual(row["actual_fill_price"], 100)
        self.assertTrue(self.tracker.has_open("SPY"))

    def test_cumulative_sell_fills_reduce_only_new_quantity(self):
        self._open_long()
        self._insert_order("exit", "sell")
        self.lb._handle_partial_fill(self._fill("exit", "sell", 3))
        self.lb._handle_partial_fill(self._fill("exit", "sell", 5))
        self.assertEqual(self.tracker.get("SPY").qty, 5, "Cumulative 3 then 5 means 5 shares sold")

    def test_repeated_partial_fill_is_idempotent(self):
        self._open_long()
        self._insert_order("exit", "sell")
        event = self._fill("exit", "sell", 3)
        self.lb._handle_partial_fill(event)
        self.lb._handle_partial_fill(event)
        self.assertEqual(self.tracker.get("SPY").qty, 7)

    def test_partial_exit_remaining_quantity_survives_restart(self):
        self._open_long()
        self._insert_order("exit", "sell")
        self.tracker.on_exit_fill("SPY", "exit", 102, 3, STAMP)
        restored = self.tracker_type()
        restored.load_from_db()
        self.assertEqual(restored.get("SPY").qty, 7)

    def test_full_close_includes_all_partial_exit_profit(self):
        self._open_long()
        self._insert_order("exit", "sell")
        self.tracker.on_exit_fill("SPY", "exit", 102, 3, STAMP)
        pnl = self.tracker.on_exit_fill("SPY", "exit", 103, 7, STAMP)
        self.assertEqual(pnl, 27, "3 * $2 + 7 * $3 must include both executions")
        with self.trade_logger._conn() as conn:
            row = conn.execute("SELECT pnl_realized FROM positions").fetchone()
        self.assertEqual(row["pnl_realized"], 27)

    def test_bracket_child_exit_has_auditable_order_pnl(self):
        self._open_long()
        parent = self._fill('entry','buy',10,100)['order']
        parent.update(order_class='bracket',status='filled',legs=[dict(id='broker-child-tp',symbol='SPY',side='sell',type='limit')])
        self.broker.get_order_by_id.return_value = parent
        self.lb._handle_fill(self._fill("broker-child-tp", "sell", 10))
        with self.trade_logger._conn() as conn:
            row = conn.execute("SELECT * FROM order_events WHERE order_id='broker-child-tp'").fetchone()
        self.assertIsNotNone(row, "Protective child executions must appear in execution reports")
        self.assertEqual(row["pnl_realized"], 20)

    def test_reconciliation_normalizes_sdk_uuid_order_ids(self):
        oid = uuid.UUID("7ab2e0ca-e26d-444b-80e9-afcb59f37a01")
        self._insert_order(str(oid))
        result = self._reconcile([], [SimpleNamespace(id=oid, symbol="SPY", side="buy",status='accepted',filled_qty='0',qty='10',type='limit')])
        self.assertEqual(result.status, self.reconciler.ReconcileStatus.CLEAN, result.messages)

    def test_unknown_buy_on_held_symbol_is_not_a_protective_leg(self):
        self._open_long()
        result = self._reconcile(
            [SimpleNamespace(symbol="SPY", qty="10")],
            [SimpleNamespace(id="unknown-buy", symbol="SPY", side="buy", order_class="simple")],
        )
        self.assertEqual(result.status, self.reconciler.ReconcileStatus.HALT, result.messages)

    def test_quantity_mismatch_retry_respects_send_alert_false(self):
        self._open_long()
        result = self._reconcile([SimpleNamespace(symbol="SPY", qty="9")], [])
        self.assertEqual(result.status, self.reconciler.ReconcileStatus.HALT)
        self.alerts["alert_reconciliation_mismatch"].assert_not_called()

    def test_disconnected_websocket_clears_effective_readiness(self):
        ws = self.ws_type()
        self.lb._ws = ws
        self.lb._reconciled = True
        self.lb._ready.set()
        ws._connected.set()
        self.assertTrue(self.lb.is_ready())
        ws._on_close(None, 1006, "simulated disconnect")
        self.assertFalse(self.lb.is_ready())

    def test_reconnected_websocket_reconciles_before_enabling_execution(self):
        self.lb._reconciled = True
        self.lb._ws = self.ws_type()
        self.lb._ws._connected.set()
        self.lb._on_ws_ready()
        self.assertTrue(self.lb._recovery_requested.is_set())
        self.assertFalse(self.lb._reconciled)
        self.assertFalse(self.lb.is_ready())

    def test_repeated_time_exit_intent_cannot_submit_two_market_exits(self):
        self._open_long()
        with mock.patch.object(self.order_manager, "cancel_open_bracket", return_value=True), \
                mock.patch.object(self.order_manager, "submit_market_exit", return_value=True) as submit:
            self.lb._execute_time_exit({"symbol": "SPY", "signal_type": "EXIT_TIME"})
            self.lb._execute_time_exit({"symbol": "SPY", "signal_type": "EXIT_TIME"})
        self.assertEqual(submit.call_count, 1, "Pending exit must block duplicate intents")

    def test_entry_rechecks_daily_halt_after_approval(self):
        self.risk.halted = True
        self.lb._execute_entry(self._intent())
        self.submit.assert_not_called()
        self.update_disposition.assert_called_once_with("signal", "REJECTED", "DAILY_LIMIT")

    def test_entry_rechecks_broker_daytrade_count(self):
        self.broker.get_account.return_value.daytrade_count = 2
        self.lb._execute_entry(self._intent())
        self.submit.assert_not_called()
        self.update_disposition.assert_called_once_with("signal", "REJECTED", "DAYTRADE_LIMIT")

    def test_missing_broker_daytrade_count_is_not_invented_as_zero(self):
        self.broker.get_account.return_value.daytrade_count = None
        original = self.broker.get.side_effect
        self.broker.get.side_effect = lambda path,data=None: None if path=='/account/activities/FILL' else original(path,data)
        self.lb._execute_entry(self._intent())
        self.submit.assert_not_called()
        self.update_disposition.assert_called_once_with("signal", "REJECTED", "BROKER_STATE_UNAVAILABLE")

    def test_session_stopped_during_broker_refresh_cannot_submit(self):
        def orders():
            self.lb._stop_event.set()
            return []
        self.broker.get_orders.side_effect = orders
        self.lb._execute_entry(self._intent())
        self.submit.assert_not_called()
        self.update_disposition.assert_called_once_with("signal", "REJECTED", "SESSION_STOPPED")

    def test_disconnect_during_broker_refresh_cannot_submit(self):
        self.lb._ws = SimpleNamespace(is_connected=lambda: False)
        self.lb._ready.set()
        self.lb._reconciled = True
        self.lb._execute_entry(self._intent())
        self.submit.assert_not_called()
        self.update_disposition.assert_called_once_with("signal", "REJECTED", "LOOP_B_NOT_READY")

    def test_concurrent_tracker_update_cannot_erase_pending_broker_exposure(self):
        self.broker.get_orders.return_value = [SimpleNamespace(symbol="AAPL", side="buy")]
        check = self.risk_checks.check_entry
        def concurrent_check(event, snapshot, equity):
            self.risk.set_open_positions(0)
            return check(event, snapshot, equity)
        with mock.patch.object(self.risk_checks, "check_entry", side_effect=concurrent_check):
            self.lb._execute_entry(self._intent())
        self.submit.assert_not_called()
        self.update_disposition.assert_called_once_with("signal", "REJECTED", "MAX_POSITIONS")

    def test_dead_consumer_disables_readiness(self):
        self.lb._ready.set()
        self.lb._reconciled = True
        self.lb._ws = SimpleNamespace(is_connected=lambda: True)
        self.lb._consumer_thread = SimpleNamespace(is_alive=lambda: False)
        self.assertFalse(self.lb.is_ready())

    def test_pending_entry_in_another_symbol_reserves_global_position_limit(self):
        self.broker.get_orders.return_value = [SimpleNamespace(symbol="AAPL", side="buy")]
        self.lb._execute_entry(self._intent())
        self.submit.assert_not_called()
        self.update_disposition.assert_called_once_with("signal", "REJECTED", "MAX_POSITIONS")

    def test_entry_blocks_after_kill_switch_changes(self):
        with mock.patch.object(self.config, "KILL_SWITCH", True):
            self.lb._execute_entry(self._intent())
        self.submit.assert_not_called()
        self.update_disposition.assert_called_once_with("signal", "REJECTED", "KILL_SWITCH")

    def test_entry_blocks_expired_approval_without_broker_requests(self):
        intent = self._intent()
        intent["expires_at"] = (datetime.datetime.now(UTC) - datetime.timedelta(seconds=1)).isoformat()
        self.lb._execute_entry(intent)
        self.submit.assert_not_called()
        self.broker.get_account.assert_not_called()
        self.update_disposition.assert_called_once_with("signal", "REJECTED", "INTENT_EXPIRED")

    def test_entry_rejects_missing_naive_and_invalid_expiries(self):
        for expiry in (None, "bad", "2026-09-08T14:00:00"):
            with self.subTest(expiry=expiry):
                self.update_disposition.reset_mock()
                intent = self._intent()
                intent["expires_at"] = expiry
                self.lb._execute_entry(intent)
                self.update_disposition.assert_called_once_with("signal", "REJECTED", "INVALID_INTENT_EXPIRY")
        self.submit.assert_not_called()
        self.broker.get_account.assert_not_called()

    def test_entry_requires_explicit_approval(self):
        intent = self._intent()
        intent.pop("decision")
        self.lb._execute_entry(intent)
        self.submit.assert_not_called()
        self.broker.get_account.assert_not_called()
        self.update_disposition.assert_called_once_with("signal", "REJECTED", "INTENT_NOT_APPROVED")

    def test_entry_fails_closed_on_broker_account_error(self):
        self.broker.get_account.side_effect = RuntimeError("simulated timeout")
        self.lb._execute_entry(self._intent())
        self.submit.assert_not_called()
        self.update_disposition.assert_called_once_with("signal", "REJECTED", "BROKER_STATE_UNAVAILABLE")

    def test_entry_fails_closed_on_nonfinite_equity(self):
        self.broker.get_account.return_value.equity = "nan"
        self.lb._execute_entry(self._intent())
        self.submit.assert_not_called()
        self.update_disposition.assert_called_once_with("signal", "REJECTED", "BROKER_STATE_UNAVAILABLE")

    def test_dry_run_cannot_execute_a_queued_entry(self):
        with mock.patch.object(self.config, "DRY_RUN", True):
            self.lb._execute_entry(self._intent())
        self.submit.assert_not_called()
        self.broker.get_account.assert_not_called()
        self.update_disposition.assert_called_once_with("signal", "REJECTED", "DRY_RUN")

    def test_nonpaper_configuration_cannot_execute_a_queued_entry(self):
        with mock.patch.object(self.config, "PAPER_TRADING", False):
            self.lb._execute_entry(self._intent())
        self.submit.assert_not_called()
        self.broker.get_account.assert_not_called()
        self.update_disposition.assert_called_once_with("signal", "REJECTED", "PAPER_TRADING_REQUIRED")

    def test_submission_skipped_is_reported_as_rejected(self):
        self.lb._execute_entry(self._intent())
        self.submit.assert_called_once()
        self.update_disposition.assert_called_once_with("signal", "REJECTED", "SUBMISSION_SKIPPED")

    def test_successful_submission_is_reported_after_broker_response(self):
        self.submit.return_value = ({
            "order_id": "entry", "expected_fill_price": 100, "notional_usd": 1000,
        }, 104, 98)
        self.lb._execute_entry(self._intent())
        self.submit.assert_called_once()
        self.update_disposition.assert_called_once_with("signal", "SUBMITTED")
        self.assertEqual(self.lb._bracket_prices["entry"], (104, 98))

    def test_exit_calls_risk_checks_and_remains_allowed_under_kill_switch(self):
        self._open_long()
        with mock.patch.object(self.config, "KILL_SWITCH", True), \
                mock.patch.object(self.risk_checks, "check_exit", wraps=self.risk_checks.check_exit) as check, \
                mock.patch.object(self.order_manager, "cancel_open_bracket", return_value=True), \
                mock.patch.object(self.order_manager, "submit_market_exit", return_value=True) as submit:
            self.lb._execute_time_exit({"symbol": "SPY", "signal_type": "EXIT_TIME"})
        check.assert_called_once()
        submit.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
