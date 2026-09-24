"""
Loop A — Signal Scanning Loop.
Runs on a 15-minute interval aligned to bar boundaries during market hours.
Responsibilities: fetch bars, compute features, generate signal, run pre-signal
risk gate, publish SignalIntent to the shared execution queue (and intent file
for human inspection via approve.py).

Does NOT place orders. Orders are placed by Loop B when it consumes from the queue.
If Loop A crashes, Loop B continues protecting existing positions.
"""
import datetime
import copy
import json
import logging
import os
import queue
import threading
import time
import uuid
from zoneinfo import ZoneInfo

import config
from tools.alerts import telegram_bot as tg
from tools.data import data_feed, market_calendar
from tools.features import features
from tools.risk import risk_checks
from tools.signals import signal as sig
from tools.reporting import trade_logger

logger = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")
_UTC = datetime.timezone.utc

_INTENT_PATH = os.path.join(os.path.dirname(__file__), "../db/pending_intent.json")
_APPROVAL_LOCK = threading.Lock()


def _write_intent(signal_event: dict, intent_id: str) -> None:
    """Publish a pending intent file for human inspection via approve.py."""
    os.makedirs(os.path.dirname(_INTENT_PATH), exist_ok=True)
    intent = {
        **signal_event,
        "intent_id": intent_id,
        "expires_at": signal_event["expires_at"],
        "decision": "PENDING",
    }
    tmp_path = _INTENT_PATH + ".tmp"
    with open(tmp_path, "w") as f:
        json.dump(intent, f, indent=2)
    os.replace(tmp_path, _INTENT_PATH)


def _clear_intent() -> None:
    if os.path.exists(_INTENT_PATH):
        os.remove(_INTENT_PATH)


def _wait_for_approval(signal_event: dict) -> str:
    """
    Block for up to MANUAL_APPROVAL_WINDOW_SEC seconds, polling the intent file.
    Returns: 'APPROVED', 'REJECTED', or 'EXPIRED'
    """
    if config.AUTO_EXECUTE:
        return "APPROVED"

    deadline = time.time() + config.MANUAL_APPROVAL_WINDOW_SEC
    while time.time() < deadline:
        try:
            with open(_INTENT_PATH) as f:
                intent = json.load(f)
            if intent.get("intent_id") != signal_event.get("intent_id"):
                return "REJECTED"
            decision = intent.get("decision", "PENDING")
            if decision in ("APPROVED", "REJECTED"):
                return decision
        except (FileNotFoundError, json.JSONDecodeError):
            pass
        time.sleep(2)
    return "EXPIRED"


def _seconds_to_next_bar(bar_minutes: int = 15) -> float:
    """Compute seconds until the next 15-min bar boundary, plus a 5s buffer."""
    now = datetime.datetime.now(ET)
    elapsed_seconds = (now.minute % bar_minutes) * 60 + now.second
    remaining = bar_minutes * 60 - elapsed_seconds + 5
    return float(remaining)


class LoopA:
    def __init__(
        self,
        risk_state: risk_checks.RiskState,
        position_tracker,
        intent_queue: queue.Queue,
        ws_client=None,
    ) -> None:
        self._risk_state = risk_state
        self._position_tracker = position_tracker
        self._intent_queue = intent_queue  # shared queue to Loop B
        self._ws_client = ws_client
        self._session_pnl = 0.0
        # Track which dates have already had session-start / noon ping sent.
        # Initialised to today so we don't duplicate what main.py sends at startup.
        _today = datetime.datetime.now(ET).date()
        self._session_alerted_date = _today
        self._noon_alerted_date = _today

    def tick(self, symbol: str) -> None:
        """Run one signal evaluation cycle for *symbol*."""
        config.load()

        # Check for time-based exit FIRST — must run even outside the entry window
        self._check_time_exit(symbol)

        # Skip new entries if outside trading window
        if not market_calendar.is_within_trading_window(
            start_offset_min=config.TRADE_START_OFFSET_MIN,
            end_offset_min=config.TRADE_END_OFFSET_MIN,
        ):
            logger.debug("Outside trading window — skipping entry scan.")
            return

        # Fetch bars
        bars = data_feed.fetch_bars(symbol, n_bars=50)
        if not bars or len(bars) < 27:
            logger.warning("Insufficient bars for %s (%d). Skipping.", symbol, len(bars) if bars else 0)
            return

        # Compute features
        feat_series = features.compute(bars)
        if len(feat_series) < 2:
            logger.warning("Insufficient feature rows for %s. Skipping.", symbol)
            return

        # Fetch quote for spread logging
        quote = data_feed.fetch_latest_quote(symbol)

        # Build session context
        context = {
            "symbol": symbol,
            "session_start_equity": self._risk_state.session_start_equity,
            "daily_loss_limit_usd": self._risk_state.daily_loss_limit_usd,
            "session_pnl_at_signal": self._session_pnl,
            "market_regime": "UNKNOWN",  # Phase 2 adds regime tagger
        }

        # Generate signal (purely technical — no time-window gating in signal engine)
        signal_event = sig.evaluate(feat_series, quote, context)

        # A completed but stale bar is still unusable for a new entry. Sparse
        # feeds and outages must not replay yesterday's technical signal today.
        if signal_event["signal_type"] == "ENTER_LONG":
            try:
                bar_start = datetime.datetime.fromisoformat(signal_event["bar_timestamp"])
                expected_end = data_feed._last_completed_bar_end(15)
                current = (bar_start.tzinfo is not None and
                           bar_start + datetime.timedelta(minutes=15) == expected_end)
            except (KeyError, TypeError, ValueError):
                current = False
            if not current:
                signal_event["disposition"] = "REJECTED"
                signal_event["rejection_reason"] = "STALE_BAR"
                trade_logger.log_signal(signal_event)
                return

        # Handle DRY_RUN before touching risk checks
        if config.DRY_RUN:
            signal_event["disposition"] = "DRY_RUN"
            signal_event["rejection_reason"] = None
            trade_logger.log_signal(signal_event)
            logger.info("DRY_RUN: signal logged as DRY_RUN, no intent published.")
            return

        if signal_event["signal_type"] == "ENTER_LONG":
            # Block re-entry on the same symbol while a position is already open.
            # risk_checks only gates on total count — this is the per-symbol guard.
            if self._position_tracker.has_open(symbol):
                signal_event["disposition"] = "REJECTED"
                signal_event["rejection_reason"] = "SYMBOL_ALREADY_OPEN"
                trade_logger.log_signal(signal_event)
                logger.info("ENTER_LONG %s rejected: position already open.", symbol)
                return

            from tools.execution.client import paper_client
            trading_client = paper_client()
            preflight = risk_checks.preflight_entry(self._risk_state)
            current_equity = self._risk_state.session_start_equity
            if not preflight.passed:
                result = preflight
            else:
                try:
                    risk_snapshot = copy.copy(self._risk_state)
                    snapshot = risk_checks.refresh_entry_state(trading_client, risk_snapshot)
                    current_equity = float(snapshot.account.equity)
                    result = risk_checks.check_entry(signal_event, risk_snapshot, current_equity)
                    if result.rejection_reason == 'DAILY_LIMIT':
                        self._risk_state.halted = True
                except Exception:
                    logger.exception('Cannot verify broker risk state for signal')
                    result = risk_checks.RiskResult(False, 'BROKER_STATE_UNAVAILABLE', 'Broker refresh failed')
            risk_checks.apply_result(signal_event, result)

            if result.passed:
                # Check Loop B is ready before publishing intent
                if self._ws_client and not self._ws_client.is_connected():
                    logger.warning("Loop B WebSocket not connected — skipping intent publish for %s.", symbol)
                    signal_event["disposition"] = "REJECTED"
                    signal_event["rejection_reason"] = "LOOP_B_NOT_READY"
                    trade_logger.log_signal(signal_event)
                    return

                intent_id = str(uuid.uuid4())
                logger.info("ENTER_LONG signal for %s — publishing intent %s.", symbol, intent_id[:8])
                signal_event.update({
                    "intent_id": intent_id,
                    "expires_at": (datetime.datetime.now(_UTC) + datetime.timedelta(
                        seconds=config.MANUAL_APPROVAL_WINDOW_SEC)).isoformat(),
                })
                if config.AUTO_EXECUTE:
                    tg.alert_signal(signal_event)
                    decision = "APPROVED"
                elif not _APPROVAL_LOCK.acquire(blocking=False):
                    signal_event["disposition"] = "REJECTED"
                    signal_event["rejection_reason"] = "MANUAL_APPROVAL_BUSY"
                    trade_logger.log_signal(signal_event)
                    return
                else:
                    try:
                        _write_intent(signal_event, intent_id)
                        tg.alert_signal(signal_event)
                        decision = _wait_for_approval(signal_event)
                    finally:
                        _clear_intent()
                        _APPROVAL_LOCK.release()

                if decision == "APPROVED":
                    tg.alert_intent_approved(symbol, "ENTER_LONG")
                    signal_event["decision"] = "APPROVED"
                    signal_event["disposition"] = "QUEUED"
                    # Commit the parent record before the consumer can submit
                    # and write an order with this signal's foreign key.
                    trade_logger.log_signal(signal_event)
                    # Put onto the queue for Loop B to execute
                    try:
                        self._intent_queue.put_nowait(dict(signal_event))
                        logger.info("Intent queued for Loop B execution: %s", intent_id[:8])
                    except queue.Full:
                        logger.warning(
                            "Intent queue full — Loop B has not consumed the previous intent. "
                            "Discarding intent %s.", intent_id[:8],
                        )
                        signal_event["disposition"] = "REJECTED"
                        signal_event["rejection_reason"] = "QUEUE_FULL"
                        trade_logger.update_signal_disposition(
                            signal_event["event_id"], "REJECTED", "QUEUE_FULL")
                    return

                elif decision == "REJECTED":
                    tg.alert_intent_rejected_by_user(symbol, "ENTER_LONG")
                    signal_event["disposition"] = "REJECTED"
                    signal_event["rejection_reason"] = "MANUAL_REJECT"

                else:  # EXPIRED
                    tg.alert_intent_expired(symbol, "ENTER_LONG")
                    signal_event["disposition"] = "EXPIRED"
                    signal_event["rejection_reason"] = "MANUAL_EXPIRE"

            else:
                logger.info("Signal REJECTED: %s — %s", signal_event["rejection_reason"], result.details)
                if result.rejection_reason == "DAILY_LIMIT":
                    tg.alert_daily_limit_hit(
                        self._risk_state.session_loss(current_equity),
                        self._risk_state.daily_loss_limit_usd,
                    )

        # Stamp any scan that never reached risk checks so reports show NO_SIGNAL, not PENDING
        if signal_event.get("disposition") == "PENDING":
            signal_event["disposition"] = "NO_SIGNAL"

        trade_logger.log_signal(signal_event)

    def _check_time_exit(self, symbol: str) -> None:
        """If a position is open and we're past the exit deadline, queue a time-based exit."""
        pos = self._position_tracker.get(symbol)
        if pos is None:
            return

        now = datetime.datetime.now(ET)
        today = now.date()
        if not market_calendar.is_trading_day(today):
            return

        close_t = market_calendar.market_close_time(today)
        exit_deadline = close_t - datetime.timedelta(minutes=config.TRADE_END_OFFSET_MIN)
        if now >= exit_deadline:
            logger.info("Time-based exit triggered for %s — queuing EXIT_TIME intent.", symbol)
            exit_intent = {
                "signal_type": "EXIT_TIME",
                "symbol": symbol,
                "decision": "APPROVED",
                "intent_id": str(uuid.uuid4()),
                "expires_at": (
                    datetime.datetime.now(_UTC) + datetime.timedelta(seconds=60)
                ).isoformat(),
            }
            try:
                self._intent_queue.put_nowait(exit_intent)
            except queue.Full:
                logger.warning("Intent queue full — could not queue EXIT_TIME for %s.", symbol)

    def _send_daily_session_start(self, symbol: str) -> None:
        """Fetch fresh equity and send the session-start Telegram for a new trading day."""
        try:
            from tools.execution.client import paper_client
            trading_client = paper_client()
            account = trading_client.get_account()
            equity = float(account.equity)
            today = datetime.datetime.now(ET).date()
            close_time = market_calendar.market_close_time(today)
            tg.alert_session_start(
                equity=equity,
                loss_limit=self._risk_state.daily_loss_limit_usd,
                symbols=config.WATCHLIST,
                market_close=close_time.strftime("%H:%M"),
                feed=config.ALPACA_DATA_FEED,
            )
            logger.info("Daily session-start alert sent for %s.", today)
        except Exception as exc:
            logger.error("Daily session-start alert failed: %s", exc)

    def _send_noon_ping(self, symbol: str) -> None:
        """Send mid-session Telegram ping."""
        try:
            from tools.reporting.trade_logger import daily_summary
            summary = daily_summary()
            pos = self._position_tracker.get(symbol)
            tg.send_midday_status(symbol, summary, pos)
            logger.info("Mid-session ping sent.")
        except Exception as exc:
            logger.error("Mid-session ping failed: %s", exc)

    def run(self, symbol: str, stop_event: threading.Event | None = None) -> None:
        """Blocking run loop. Sleeps to next bar boundary between ticks."""
        if stop_event is None:
            stop_event = threading.Event()

        logger.info("Loop A started for %s.", symbol)
        while not stop_event.is_set():
            now = datetime.datetime.now(ET)
            today = now.date()

            if market_calendar.is_trading_day(today):
                open_time = market_calendar.market_open_time(today)

                # Daily session-start alert (skips startup day — main.py already sent it)
                if today != self._session_alerted_date and now >= open_time:
                    self._send_daily_session_start(symbol)
                    self._session_alerted_date = today

                # Noon mid-session ping (skips startup day — main.py thread handles it)
                if today != self._noon_alerted_date and now.hour >= 12:
                    self._send_noon_ping(symbol)
                    self._noon_alerted_date = today

                try:
                    self.tick(symbol)
                except Exception as exc:
                    logger.exception("Loop A tick error: %s", exc)

            sleep_secs = _seconds_to_next_bar()
            logger.debug("Next tick in %.0fs.", sleep_secs)
            stop_event.wait(timeout=sleep_secs)

        logger.info("Loop A stopped.")
