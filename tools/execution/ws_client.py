"""Paper trade-update transport with explicit readiness and fail-closed faults.

Callbacks must return promptly: the owner queues ledger/reconciliation work on its
own worker. Subscription readiness alone never authorizes new entries.
"""
import datetime
import json
import logging
import math
import os
import threading
import time
from typing import Any, Callable

import websocket

import config

logger = logging.getLogger(__name__)
_HEARTBEAT_PATH = os.path.join(os.path.dirname(__file__), "../../db/heartbeat.txt")
_WS_URL_PAPER = "wss://paper-api.alpaca.markets/stream"
_UTC = datetime.timezone.utc
_JOIN_TIMEOUT_SEC = 2.0

# Unknown events, including execution corrections/busts, require explicit recovery.
_ORDER_EVENTS = frozenset({
    "new", "fill", "partial_fill", "canceled", "cancelled", "expired",
    "done_for_day", "replaced", "accepted", "pending_new", "stopped",
    "pending_cancel", "pending_replace", "calculated", "suspended",
    "rejected", "order_replace_rejected", "order_cancel_rejected",
    "accepted_for_bidding",
})
_LEGACY_INFORMATIONAL_EVENTS = frozenset({
    "new", "accepted", "pending_new", "pending_cancel", "pending_replace",
    "accepted_for_bidding",
})


def _write_heartbeat() -> None:
    os.makedirs(os.path.dirname(_HEARTBEAT_PATH), exist_ok=True)
    with open(_HEARTBEAT_PATH, "w", encoding="utf-8") as heartbeat_file:
        heartbeat_file.write(datetime.datetime.now(_UTC).isoformat())


class AlpacaWSClient:
    """Single-use reconnecting client. stop() interrupts waits and joins workers.

    on_disconnect() clears the owner's readiness on any transport loss.
    on_fault(reason) reports a sticky fault: this client will not reconnect.
    When supplied, on_order_update(data) receives all supported order events
    instead of legacy callbacks, so an execution is never delivered twice.
    Original event payloads, including cumulative fills on terminal events, are
    preserved. The owner handles deduplication and broker reconciliation.
    """

    def __init__(
        self,
        on_fill: Callable[[dict[str, Any]], None] | None = None,
        on_partial_fill: Callable[[dict[str, Any]], None] | None = None,
        on_reject: Callable[[dict[str, Any]], None] | None = None,
        on_cancel: Callable[[dict[str, Any]], None] | None = None,
        on_ready: Callable[[], None] | None = None,
        *,
        on_disconnect: Callable[[], None] | None = None,
        on_fault: Callable[[str], None] | None = None,
        on_order_update: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._on_fill = on_fill
        self._on_partial_fill = on_partial_fill
        self._on_reject = on_reject
        self._on_cancel = on_cancel
        self._on_ready = on_ready
        self._on_disconnect = on_disconnect
        self._on_fault = on_fault
        self._on_order_update = on_order_update
        self._ws: websocket.WebSocketApp | None = None
        self._stop_event = threading.Event()
        self._connected = threading.Event()
        self._state_lock = threading.RLock()
        self._authenticated = False
        self._disconnect_notified = False
        self._fault_reason: str | None = None
        self._attempt = 0
        self._connected_since = None
        self._max_attempts = 10
        self._heartbeat_thread: threading.Thread | None = None
        self._run_thread: threading.Thread | None = None

    def run(self) -> None:
        """Block until stopped or faulted, reconnecting ordinary transport loss."""
        with self._state_lock:
            if self._run_thread is not None:
                raise RuntimeError("AlpacaWSClient.run() may only be called once")
            self._run_thread = threading.current_thread()
        try:
            config.load()
            if not config.PAPER_TRADING:
                self._fault("PAPER_TRADING_REQUIRED")
                return
            interval = float(config.HEARTBEAT_INTERVAL_SEC)
            if not math.isfinite(interval) or interval <= 0:
                self._fault("INVALID_HEARTBEAT_INTERVAL")
                return
            self._start_heartbeat_thread()
            while not self._stop_event.is_set():
                if self._attempt >= self._max_attempts:
                    self._fault("WS_RECONNECT_EXHAUSTED")
                    break
                if self._attempt:
                    delay = min(2 ** min(self._attempt, 6), 60)
                    logger.warning("WS reconnect attempt %d in %ds", self._attempt + 1, delay)
                    if self._stop_event.wait(delay):
                        break
                self._attempt += 1
                with self._state_lock:
                    self._authenticated = False
                    self._disconnect_notified = False
                ws = None
                try:
                    ws = websocket.WebSocketApp(
                        _WS_URL_PAPER,
                        on_open=self._on_open,
                        on_message=self._on_message,
                        on_error=self._on_error,
                        on_close=self._on_close,
                    )
                    self._ws = ws
                    if self._stop_event.is_set():
                        break
                    ws.run_forever(ping_interval=30, ping_timeout=10)
                except Exception as exc:
                    # Raw payloads/connection objects can contain account secrets.
                    logger.warning("WS transport failed (%s)", type(exc).__name__)
                finally:
                    self._mark_disconnected()
                    self._close_socket(ws)
        except Exception as exc:
            logger.error("WS run loop failed (%s)", type(exc).__name__)
            self._fault("WS_RUN_FAILED")
        finally:
            self._stop_event.set()
            self._mark_disconnected()
            self._close_socket(self._ws)
            self._join_thread(self._heartbeat_thread)

    def stop(self) -> None:
        self._stop_event.set()
        self._mark_disconnected()
        self._close_socket(self._ws)
        self._join_thread(self._heartbeat_thread)
        self._join_thread(self._run_thread)

    def is_connected(self) -> bool:
        return self._connected.is_set() and not self._stop_event.is_set()

    @staticmethod
    def _join_thread(thread: threading.Thread | None) -> None:
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=_JOIN_TIMEOUT_SEC)
            if thread.is_alive():
                logger.error("WS thread did not stop within timeout: %s", thread.name)

    @staticmethod
    def _close_socket(ws: websocket.WebSocketApp | None) -> None:
        if ws is not None:
            try:
                ws.close(timeout=1)
            except Exception as exc:
                logger.warning("WS close failed (%s)", type(exc).__name__)

    def _mark_disconnected(self) -> None:
        with self._state_lock:
            if self._connected_since is not None and time.monotonic()-self._connected_since>=60:
                self._attempt=0
            self._connected_since=None
            self._connected.clear()
            self._authenticated = False
            notify = not self._disconnect_notified
            self._disconnect_notified = True
        if notify and self._on_disconnect is not None:
            try:
                self._on_disconnect()
            except Exception as exc:
                logger.error("WS disconnect callback failed (%s)", type(exc).__name__)
                self._fault("WS_DISCONNECT_CALLBACK_FAILED")

    def _fault(self, reason: str) -> None:
        with self._state_lock:
            if self._fault_reason is not None:
                return
            self._fault_reason = reason
            self._stop_event.set()
            self._connected.clear()
        logger.error("WS halted: %s", reason)
        self._mark_disconnected()
        if self._on_fault is not None:
            try:
                self._on_fault(reason)
            except Exception as exc:
                # Stay stopped even if the fault handler itself fails.
                logger.critical("WS fault callback failed (%s)", type(exc).__name__)
        self._close_socket(self._ws)

    def _current_socket(self, ws: websocket.WebSocketApp | None) -> bool:
        return self._ws is None or ws is self._ws

    def _on_open(self, ws: websocket.WebSocketApp) -> None:
        if self._stop_event.is_set() or not self._current_socket(ws):
            self._close_socket(ws)
            return
        logger.info("WS transport open; authenticating.")
        try:
            ws.send(json.dumps({
                "action": "auth", "key": config.ALPACA_API_KEY,
                "secret": config.ALPACA_SECRET_KEY,
            }))
        except Exception:
            self._mark_disconnected()
            self._close_socket(ws)

    def _on_message(self, ws: websocket.WebSocketApp, raw: str | bytes) -> None:
        if self._stop_event.is_set() or not self._current_socket(ws):
            return
        try:
            msg = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError, TypeError):
            self._fault("WS_MALFORMED_MESSAGE")
            return
        if not isinstance(msg, dict) or not isinstance(msg.get("data"), dict):
            self._fault("WS_MALFORMED_MESSAGE")
            return
        stream, data = msg.get("stream"), msg["data"]
        if msg.get("action") == "error":
            self._fault("WS_SERVER_ERROR")
        elif stream == "authorization":
            if data.get("status") != "authorized":
                self._fault("WS_AUTHORIZATION_FAILED")
                return
            self._authenticated = True
            try:
                ws.send(json.dumps({"action": "listen", "data": {"streams": ["trade_updates"]}}))
            except Exception:
                self._mark_disconnected()
                self._close_socket(ws)
        elif stream == "listening":
            streams = data.get("streams")
            if not self._authenticated or not isinstance(streams, list) or "trade_updates" not in streams:
                self._fault("WS_SUBSCRIPTION_NOT_CONFIRMED")
                return
            if self._connected.is_set():
                return
            self._connected.set()
            self._connected_since=time.monotonic()
            if not self._heartbeat_once():
                return
            if self._on_ready is not None:
                try:
                    self._on_ready()
                except Exception as exc:
                    logger.error("WS ready callback failed (%s)", type(exc).__name__)
                    self._fault("WS_READY_CALLBACK_FAILED")
                    return
            logger.info("WS authenticated and subscribed to trade_updates.")
        elif stream == "trade_updates":
            if not self.is_connected():
                self._fault("WS_UPDATE_BEFORE_READY")
                return
            self._dispatch(data)
        else:
            self._fault("WS_UNSUPPORTED_STREAM")

    def _on_error(self, ws: websocket.WebSocketApp, error: Exception) -> None:
        if self._current_socket(ws):
            logger.warning("WS error (%s)", type(error).__name__)
            self._mark_disconnected()
            self._close_socket(ws)

    def _on_close(self, ws: websocket.WebSocketApp, code: int | None, reason: str | None) -> None:
        if self._current_socket(ws):
            self._mark_disconnected()
            if not self._stop_event.is_set():
                logger.warning("WS closed (code=%s); reconnect pending.", code)

    def _dispatch(self, data: dict[str, Any]) -> None:
        if self._stop_event.is_set():
            return
        if (not isinstance(data, dict) or not isinstance(data.get("event"), str)
                or not isinstance(data.get("order"), dict)
                or not isinstance(data["order"].get("id"), str) or not data["order"]["id"]):
            self._fault("WS_MALFORMED_ORDER_UPDATE")
            return
        event = data["event"]
        if event not in _ORDER_EVENTS:
            self._fault("WS_UNSUPPORTED_ORDER_EVENT")
            return
        callback = self._on_order_update
        if callback is None:
            callback = {
                "fill": self._on_fill, "partial_fill": self._on_partial_fill,
                "rejected": self._on_reject, "canceled": self._on_cancel,
                "cancelled": self._on_cancel, "expired": self._on_cancel,
            }.get(event)
        if callback is None:
            if event in _LEGACY_INFORMATIONAL_EVENTS:
                logger.debug("WS order status: %s", event)
            else:
                self._fault("WS_UNHANDLED_ORDER_EVENT")
            return
        try:
            callback(data)
        except Exception as exc:
            logger.error("WS order callback failed (%s)", type(exc).__name__)
            self._fault("WS_ORDER_CALLBACK_FAILED")

    def _heartbeat_once(self) -> bool:
        try:
            with self._state_lock:
                if not self.is_connected():
                    return False
                _write_heartbeat()
            return True
        except Exception as exc:
            logger.error("WS heartbeat failed (%s)", type(exc).__name__)
            self._fault("WS_HEARTBEAT_FAILED")
            return False

    def _start_heartbeat_thread(self) -> None:
        def beat() -> None:
            while not self._stop_event.wait(float(config.HEARTBEAT_INTERVAL_SEC)):
                self._heartbeat_once()

        self._heartbeat_thread = threading.Thread(target=beat, daemon=True, name="WS-Heartbeat")
        self._heartbeat_thread.start()
