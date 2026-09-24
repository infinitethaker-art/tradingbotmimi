"""Serialized paper execution with durable recovery and nonblocking stream intake."""
import copy
import datetime
import logging
import queue
import threading
import time

import config
from alpaca.trading.client import TradingClient
from tools.execution.client import paper_client
from tools.alerts import telegram_bot as tg
from tools.execution import reconciler, order_manager, recovery
from tools.execution.position_tracker import PositionTracker, TERMINAL
from tools.execution.ws_client import AlpacaWSClient
from tools.reporting import trade_logger
from tools.risk import risk_checks

logger = logging.getLogger(__name__)
_UTC = datetime.timezone.utc
RECONCILE_RETRY_BASE_SEC = 30.0
RECONCILE_RETRY_MAX_SEC = 600.0


class LoopB:
    def __init__(self, risk_state, position_tracker: PositionTracker, intent_queue: queue.Queue):
        self._risk_state = risk_state
        self._position_tracker = position_tracker
        self._intent_queue = intent_queue
        self._trading_client = None
        self._ws = None
        self._ready = threading.Event()
        self._reconciled = False
        self._bracket_prices = {}
        self._expected_prices = {}
        self._order_notionals = {}
        self._exit_pending = set()
        self._stop_event = threading.Event()
        self._consumer_thread = None
        self._recovery_thread = None
        self._execution_lock = threading.RLock()
        self._recovery_requested = threading.Event()
        self._updates = queue.Queue(maxsize=10000)
        self._connection_generation = 0
        self._protocol_fault = None

    def is_ready(self):
        return (self._ready.is_set() and self._reconciled and not self._protocol_fault
                and self._ws is not None and self._ws.is_connected() and self._updates.empty()
                and (self._consumer_thread is None or self._consumer_thread.is_alive())
                and (self._recovery_thread is None or self._recovery_thread.is_alive()))

    def start(self):
        config.load()
        if not config.PAPER_TRADING:
            raise RuntimeError("Execution service requires PAPER_TRADING=true")
        self._trading_client = paper_client()
        self._position_tracker.load_from_db()
        self._ws = AlpacaWSClient(on_order_update=self._queue_order_update,
            on_ready=self._on_ws_ready,on_disconnect=self._on_ws_disconnect,on_fault=self._on_ws_fault)
        self._consumer_thread = threading.Thread(target=self._consume_intents,name="LoopB-QueueConsumer",daemon=True)
        self._recovery_thread = threading.Thread(target=self._recovery_loop,name="LoopB-Recovery",daemon=True)
        try:
            self._consumer_thread.start()
            self._recovery_thread.start()
            self._ws.run()
        finally:
            self.stop()

    def _on_ws_disconnect(self):
        self._ready.clear()
        self._reconciled = False
        self._connection_generation += 1
        self._recovery_requested.set()

    def _on_ws_fault(self, reason):
        self._protocol_fault = str(reason)
        self._on_ws_disconnect()
        logger.critical("Execution stream fault: %s", reason)

    def _on_ws_ready(self):
        # REST and reconciliation run on the recovery worker, never the stream.
        self._ready.clear()
        self._reconciled = False
        self._connection_generation += 1
        self._recovery_requested.set()

    def _queue_order_update(self, data):
        self._ready.clear()
        try:
            self._updates.put_nowait(copy.deepcopy(data))
        except queue.Full as exc:
            self._on_ws_fault("Execution update queue overflow; broker replay required")
            raise RuntimeError(self._protocol_fault) from exc
        self._recovery_requested.set()

    def _drain_updates(self):
        while not self._stop_event.is_set():
            try:
                data = self._updates.get_nowait()
            except queue.Empty:
                return
            try:
                self._handle_order_update(data)
            finally:
                self._updates.task_done()

    def _recovery_loop(self):
        while not self._stop_event.is_set():
            if not self._recovery_requested.wait(timeout=0.5):
                continue
            self._recovery_requested.clear()
            if self._protocol_fault or self._ws is None or not self._ws.is_connected():
                continue
            generation = self._connection_generation
            result = self._reconcile_until_safe()
            with self._execution_lock:
                if (result is not None and generation == self._connection_generation
                        and not self._protocol_fault and self._updates.empty()
                        and not self._stop_event.is_set() and self._ws.is_connected()):
                    self._reconciled = True
                    self._ready.set()
                elif not self._stop_event.is_set():
                    self._recovery_requested.set()

    def _reconcile_until_safe(self):
        alerted = False
        attempt = 0
        while not self._stop_event.is_set() and not self._protocol_fault:
            if self._ws is not None and not self._ws.is_connected():
                return None
            try:
                with self._execution_lock:
                    self._drain_updates()
                    order_manager.resume_prepared_exits(self._trading_client,self._risk_state)
                    recovery.synchronize(self._trading_client,self._position_tracker)
                    result = reconciler.run(self._trading_client,send_alert=False)
                    self._risk_state.set_open_positions(self._position_tracker.open_count())
                    # Terminal exit snapshots may have arrived through REST replay.
                    current = {p["entry_order_id"] for p in self._position_tracker.summary()}
                    working_exits = {row['entry_order_id'] for row in order_manager.pending_exits()}
                    self._exit_pending.intersection_update(current & working_exits)
                if result.is_safe() and self._updates.empty():
                    return result
                messages = result.messages
            except Exception as exc:
                logger.exception("Broker recovery could not establish consistent state")
                messages = [str(exc)]
            self._ready.clear()
            self._reconciled = False
            if not alerted:
                try:
                    tg.alert_reconciliation_mismatch("; ".join(messages))
                except Exception:
                    logger.exception("Recovery alert failed")
                alerted = True
            attempt += 1
            delay = min(RECONCILE_RETRY_BASE_SEC*2**min(attempt-1,8),RECONCILE_RETRY_MAX_SEC)
            self._recovery_requested.wait(timeout=delay)
            self._recovery_requested.clear()
        return None

    def _consume_intents(self):
        while not self._stop_event.is_set():
            try:
                intent = self._intent_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                with self._execution_lock:
                    kind = intent.get("signal_type")
                    if kind == "ENTER_LONG":
                        if self.is_ready():
                            self._execute_entry(intent)
                        else:
                            self._reject_entry(intent,"LOOP_B_NOT_READY")
                    elif kind == "EXIT_TIME":
                        self._execute_time_exit(intent)
                    else:
                        logger.warning("Unknown intent type: %s",kind)
            except Exception:
                self._ready.clear()
                self._reconciled = False
                self._recovery_requested.set()
                logger.exception("Intent processing requires recovery")
            finally:
                self._intent_queue.task_done()

    def register_pending_order(self,order_id,tp_price,sl_stop,expected_price,notional_usd):
        oid = str(order_id)
        self._bracket_prices[oid] = (tp_price,sl_stop)
        self._expected_prices[oid] = expected_price
        self._order_notionals[oid] = notional_usd

    def _reject_entry(self,event,reason):
        event["disposition"] = "REJECTED"
        event["rejection_reason"] = reason
        trade_logger.update_signal_disposition(event["event_id"],"REJECTED",reason)
        logger.warning("Queued entry for %s rejected: %s",event.get("symbol"),reason)

    @staticmethod
    def _entry_intent_problem(event):
        if event.get("decision") != "APPROVED" or not event.get("intent_id"):
            return "INTENT_NOT_APPROVED"
        try:
            expires = datetime.datetime.fromisoformat(event["expires_at"])
            if expires.tzinfo is None or expires.utcoffset() is None:
                return "INVALID_INTENT_EXPIRY"
        except (KeyError,TypeError,ValueError):
            return "INVALID_INTENT_EXPIRY"
        if datetime.datetime.now(_UTC) >= expires:
            return "INTENT_EXPIRED"
        return None

    def _execute_entry(self,event):
        with self._execution_lock:
            config.load()
            problem = self._entry_intent_problem(event)
            if problem:
                self._reject_entry(event,problem)
                return
            if config.DRY_RUN:
                self._reject_entry(event,"DRY_RUN")
                return
            if not config.PAPER_TRADING:
                self._reject_entry(event,"PAPER_TRADING_REQUIRED")
                return
            result = risk_checks.preflight_entry(self._risk_state)
            if not result.passed:
                self._reject_entry(event,result.rejection_reason)
                return
            try:
                risk_snapshot = copy.copy(self._risk_state)
                snapshot = risk_checks.refresh_entry_state(self._trading_client,risk_snapshot)
                equity = float(snapshot.account.equity)
            except Exception:
                logger.exception("Cannot verify current broker risk state")
                self._reject_entry(event,"BROKER_STATE_UNAVAILABLE")
                return
            result = risk_checks.check_entry(event,risk_snapshot,equity)
            if not result.passed:
                if result.rejection_reason == "DAILY_LIMIT":
                    self._risk_state.halted = True
                self._reject_entry(event,result.rejection_reason or "RISK_REJECTED")
                return
            problem = self._entry_intent_problem(event)
            if problem:
                self._reject_entry(event,problem)
                return
            if self._stop_event.is_set():
                self._reject_entry(event,"SESSION_STOPPED")
                return
            if self._ws is not None and not self.is_ready():
                self._reject_entry(event,"LOOP_B_NOT_READY")
                return
            try:
                submission = order_manager.submit_bracket_entry(self._trading_client,event,
                    risk_state=risk_snapshot,current_equity=equity,
                    submission_guard=lambda: (not self._stop_event.is_set() and not self._risk_state.halted
                        and (self._ws is None or self.is_ready()) and self._entry_intent_problem(event) is None))
            except Exception:
                self._ready.clear()
                self._reconciled = False
                self._recovery_requested.set()
                event["disposition"] = "SUBMISSION_UNKNOWN"
                event["rejection_reason"] = "BROKER_ACCEPTANCE_UNCONFIRMED"
                trade_logger.update_signal_disposition(event["event_id"],event["disposition"],event["rejection_reason"])
                logger.exception("Submission needs broker verification")
                return
            if submission is None:
                self._reject_entry(event,"SUBMISSION_SKIPPED")
                return
            order,tp,stop = submission
            self.register_pending_order(order["order_id"],tp,stop,order["expected_fill_price"],order["notional_usd"])
            event["disposition"],event["rejection_reason"] = "SUBMITTED",None
            trade_logger.update_signal_disposition(event["event_id"],"SUBMITTED")
            if order.get("broker_snapshot"):
                self._handle_order_update(recovery.as_event(order["broker_snapshot"]))

    def _execute_time_exit(self,intent):
        with self._execution_lock:
            position = self._position_tracker.get(intent.get("symbol","?"))
            if position is None or position.entry_order_id in self._exit_pending:
                return
            result = risk_checks.check_exit(intent,self._risk_state,current_equity=0.0)
            if not result.passed:
                logger.error("Exit risk gate rejected: %s",result.details)
                return
            if order_manager.submit_market_exit(self._trading_client,position.symbol,position.qty,
                    entry_order_id=position.entry_order_id,risk_state=self._risk_state,current_equity=0.0):
                self._exit_pending.add(position.entry_order_id)
            self._ready.clear()
            self._reconciled = False
            self._recovery_requested.set()

    def _handle_order_update(self,data,status=None):
        with self._execution_lock:
            order = recovery.snapshot(data.get("order",{}))
            recovery.ensure_registered(self._trading_client,self._position_tracker,order)
            oid = str(order.get("id") or "")
            if order.get("legs"):
                self._position_tracker.register_bracket_children(order,datetime.datetime.now(_UTC).isoformat())
            params = recovery.protection(order)
            if oid in self._bracket_prices:
                params["take_profit"],params["stop_price"] = self._bracket_prices[oid]
            if oid in self._order_notionals:
                params["notional_usd"] = self._order_notionals[oid]
            event = data.get("event")
            states = {"fill":"filled","partial_fill":"partially_filled","cancelled":"canceled"}
            effective_status = status or order.get("status") or states.get(event,event)
            previous = self._position_tracker.get(order.get("symbol"))
            applied = self._position_tracker.on_order_update({**data,"order":order},status=effective_status,**params)
            self._risk_state.set_open_positions(self._position_tracker.open_count())
            if applied.status in TERMINAL:
                self._bracket_prices.pop(oid,None)
                self._expected_prices.pop(oid,None)
                self._order_notionals.pop(oid,None)
                if previous is not None and applied.side=="sell":
                    self._exit_pending.discard(previous.entry_order_id)
            if applied.delta_qty:
                logger.info("Applied %s %s qty=%s price=%s realized_increment=%s feed=%s",
                    applied.symbol,applied.side,applied.delta_qty,applied.delta_price,
                    applied.realized_increment,applied.data_feed)
                try:
                    tg.send_raw(f"Fill: {applied.symbol} {applied.side} {applied.delta_qty:g} @ ${applied.delta_price:.4f} ({applied.data_feed})")
                except Exception:
                    logger.exception("Fill alert failed after ledger commit")
            return applied

    def _handle_fill(self,data):
        return self._handle_order_update(data,"filled")

    def _handle_partial_fill(self,data):
        return self._handle_order_update(data,"partially_filled")

    def _handle_cancel(self,data):
        return self._handle_order_update(data,"canceled")

    def _handle_reject(self,data):
        return self._handle_order_update(data,"rejected")

    def stop(self):
        self._stop_event.set()
        self._ready.clear()
        self._recovery_requested.set()
        if self._ws is not None:
            self._ws.stop()
        for thread in (self._consumer_thread,self._recovery_thread):
            if thread is not None and thread is not threading.current_thread() and thread.ident is not None:
                thread.join(timeout=10)
                if thread.is_alive():
                    raise RuntimeError(f"Execution worker {thread.name} did not stop")
