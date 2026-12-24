"""
Main entry point. Starts Loop A and Loop B in separate threads.
Implements PID lock file to prevent duplicate instances.
Sends session-start Telegram alert after Loop B is reconciled and ready.
Loop A does not start until Loop B is ready.
"""
import datetime
import logging
import os
import queue
import signal
import sys
import threading
from zoneinfo import ZoneInfo

# Ensure project root is on path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import config
from tools.alerts import telegram_bot as tg
from tools.data import market_calendar
from tools.reporting import trade_logger
from tools.risk.risk_checks import RiskState
from tools.execution.position_tracker import PositionTracker
from scheduler.loop_a import LoopA
from scheduler.loop_b import LoopB

_DB_DIR = os.path.join(os.path.dirname(__file__), "../db")
_ET = ZoneInfo("America/New_York")


def _midday_monitor(symbol: str, position_tracker, stop_event: threading.Event) -> None:
    """Fire one Telegram status ping at noon ET, then exit."""
    now = datetime.datetime.now(_ET)
    noon = datetime.datetime.combine(now.date(), datetime.time(12, 0), tzinfo=_ET)
    if now >= noon:
        logger.info("Mid-session monitor: already past noon, skipping.")
        return
    wait_secs = (noon - now).total_seconds()
    logger.info("Mid-session monitor: status ping in %.0fs (noon ET).", wait_secs)
    if stop_event.wait(timeout=wait_secs):
        return  # Shutdown before noon
    try:
        from tools.reporting.trade_logger import daily_summary
        summary = daily_summary()
        pos = position_tracker.get(symbol)
        tg.send_midday_status(symbol, summary, pos)
    except Exception as exc:
        logger.error("Mid-session status failed: %s", exc)


_LOCK_PATH = os.path.join(_DB_DIR, "scheduler.lock")
_LOCK_HANDLE = None
_SERVICE_STOP = threading.Event()

# Create db/ directory BEFORE configuring FileHandler so the handler never fails
from logging.handlers import RotatingFileHandler as _RotatingFileHandler


def _configure_logging():
    os.makedirs(_DB_DIR, exist_ok=True)
    if getattr(_configure_logging, "configured", False):
        return
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[logging.StreamHandler(sys.stdout), _RotatingFileHandler(
            os.path.join(_DB_DIR, "bot.log"), maxBytes=10*1024*1024, backupCount=5)],
    )
    _configure_logging.configured = True
logger = logging.getLogger("main")


def _acquire_lock() -> None:
    """Hold an OS file lock; a PID alone is neither atomic nor portable."""
    global _LOCK_HANDLE
    if _LOCK_HANDLE is not None:
        raise RuntimeError("This process already holds the scheduler lock")
    os.makedirs(os.path.dirname(_LOCK_PATH), exist_ok=True)
    handle = open(_LOCK_PATH, "a+b")
    try:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()).encode("ascii"))
        handle.flush()
    except OSError as exc:
        handle.close()
        raise RuntimeError("Another scheduler holds the process lock") from exc
    _LOCK_HANDLE = handle


def _release_lock() -> None:
    global _LOCK_HANDLE
    if _LOCK_HANDLE is not None:
        # Retain the inode: unlinking can permit locks on two different files.
        _LOCK_HANDLE.close()
        _LOCK_HANDLE = None


def _readiness_action(ready: bool, thread_alive: bool, stopped: bool) -> str:
    """
    Decide what main() should do while waiting for Loop B to become ready.
      "proceed"  — Loop B is ready; continue startup.
      "shutdown" — a stop was requested; shut down cleanly.
      "exit"     — Loop B's thread died before becoming ready (WS failure / crash);
                   exit non-zero so the supervisor restarts the process.
      "wait"     — Loop B is alive and still working (reconciling/connecting); wait.
    """
    if stopped:
        return "shutdown"
    if not thread_alive:
        return "exit"
    return "proceed" if ready else "wait"


def _supervise_session(close_time, stop_event, threads, now=None):
    now = now or (lambda: datetime.datetime.now(_ET))
    while not stop_event.is_set() and not _SERVICE_STOP.is_set():
        if now() >= close_time:
            return
        if any(not thread.is_alive() for thread in threads):
            raise RuntimeError("A trading loop died during the session")
        stop_event.wait(timeout=1)


def main() -> None:
    _validate_runtime()
    _configure_logging()
    _acquire_lock()
    try:
        _run_session()
    finally:
        _release_lock()


def _validate_runtime():
    config.validate()
    if not config.PAPER_TRADING:
        raise RuntimeError("This deployment requires PAPER_TRADING=true")
    if os.environ.get("RAILWAY_ENVIRONMENT_ID"):
        mount = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH")
        if (not mount or os.path.realpath(mount) != os.path.realpath(_DB_DIR)
                or not os.path.isdir(mount)):
            raise RuntimeError("Railway database volume must be mounted at the configured db directory")


def _log_runtime_mode() -> None:
    # ── Runtime mode banner — unambiguous record in every log session ──────────
    logger.info("=" * 60)
    logger.info("RUNTIME MODE")
    logger.info("  PAPER_TRADING : %s", config.PAPER_TRADING)
    logger.info("  DRY_RUN       : %s", config.DRY_RUN)
    logger.info("  AUTO_EXECUTE  : %s", config.AUTO_EXECUTE)
    logger.info("  KILL_SWITCH   : %s", config.KILL_SWITCH)
    logger.info("  DATA_FEED     : %s", config.ALPACA_DATA_FEED)
    logger.info("  DATABASE      : %s", os.path.realpath(trade_logger._DB_PATH))
    logger.info("=" * 60)


def _run_session() -> None:
    _log_runtime_mode()
    stop_event = threading.Event()

    def _shutdown(signum, frame):
        logger.info("Shutdown signal received (%s). Stopping…", signum)
        _SERVICE_STOP.set()
        stop_event.set()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    from tools.reporting.db_backup import backup_before_upgrade
    saved = backup_before_upgrade(trade_logger._DB_PATH)
    logger.info("Pre-upgrade database backup: %s", saved or "new database")
    trade_logger.init_db()

    if not market_calendar.is_trading_day():
        logger.info("Today is not a trading day. Exiting cleanly.")
        tg.send_raw("📅 Market closed today — bot exiting.")
        _release_lock()
        return

    # Fetch session-start equity from Alpaca
    from tools.execution.client import paper_client
    trading_client = paper_client()
    account = trading_client.get_account()
    session_start_equity, session_halted = trade_logger.session_risk_baseline(
        datetime.datetime.now(_ET).date().isoformat(),
        float(getattr(account, "last_equity", None) or account.equity),
        config.ALPACA_DATA_FEED,
    )

    risk_state = RiskState(session_start_equity)
    risk_state.halted = session_halted
    position_tracker = PositionTracker()

    # Shared queue for Loop A -> Loop B intent handoff (bounded to MAX_OPEN_POSITIONS)
    intent_queue: queue.Queue = queue.Queue(maxsize=config.MAX_OPEN_POSITIONS)

    # Boot Loop B in a thread (handles reconciliation + WebSocket)
    loop_b = LoopB(risk_state, position_tracker, intent_queue)
    loop_b_thread = threading.Thread(target=loop_b.start, name="LoopB", daemon=True)
    session_threads = [loop_b_thread]
    loop_b_thread.start()

    try:
        # Wait for Loop B to be reconciled and WebSocket-connected before doing anything
        # else. A genuine reconciliation HALT is handled INSIDE Loop B (it holds the
        # process alive and retries on a backoff), so we must NOT kill the process on a
        # fixed timeout — that is exactly what turned a halt into a restart storm. We keep
        # waiting while Loop B's thread is alive and working; we only exit if that thread
        # dies before becoming ready (a real WebSocket failure or crash).
        logger.info("Waiting for Loop B to reconcile and connect…")
        while True:
            loop_b._ready.wait(timeout=1)
            ready = loop_b.is_ready()
            action = _readiness_action(
                ready=ready,
                thread_alive=loop_b_thread.is_alive(),
                stopped=stop_event.is_set() or _SERVICE_STOP.is_set()
                or datetime.datetime.now(_ET) >= market_calendar.market_close_time(),
            )
            if action == "proceed":
                break
            if action == "shutdown":
                logger.info("Shutdown requested before Loop B was ready. Stopping.")
                loop_b.stop()
                return
            if action == "exit":
                logger.critical(
                    "Loop B thread exited before becoming ready "
                    "(WebSocket failure or crash). Exiting for supervisor restart."
                )
                sys.exit(1)
            logger.info("Loop B not ready yet (reconciling/connecting) — continuing to wait.")

        # Session start alert — sent only after Loop B is confirmed ready
        close_time = market_calendar.market_close_time()
        tg.alert_session_start(
            equity=session_start_equity,
            loss_limit=risk_state.daily_loss_limit_usd,
            symbols=config.WATCHLIST,
            market_close=close_time.strftime("%H:%M"),
            feed=config.ALPACA_DATA_FEED,
        )

        # Boot one Loop A thread per symbol — only starts after Loop B is ready
        scanner_threads = []
        for sym in config.WATCHLIST:
            la = LoopA(risk_state, position_tracker, intent_queue, ws_client=loop_b._ws)
            scanner_thread = threading.Thread(
                target=la.run, args=(sym, stop_event), name=f"LoopA-{sym}", daemon=True
            )
            scanner_threads.append(scanner_thread)
            session_threads.append(scanner_thread)
            scanner_thread.start()

        # Midday monitor sends summary keyed to first symbol (representative)
        symbol = config.WATCHLIST[0]
        midday_thread = threading.Thread(
            target=_midday_monitor,
            args=(symbol, position_tracker, stop_event),
            name="MidSessionMonitor",
            daemon=True,
        )
        midday_thread.start()
        session_threads.append(midday_thread)

        logger.info("Bot running. Symbols=%s Feed=%s Mode=%s",
                    ",".join(config.WATCHLIST), config.ALPACA_DATA_FEED,
                    "PAPER" if config.PAPER_TRADING else "LIVE")

        # End this session at the actual close so the next session gets fresh risk
        # state and the report is generated without requiring a process restart.
        failure = None
        try:
            watched = [loop_b_thread, *scanner_threads]
            if loop_b._consumer_thread is not None:
                watched.append(loop_b._consumer_thread)
            if loop_b._recovery_thread is not None:
                watched.append(loop_b._recovery_thread)
            _supervise_session(close_time, stop_event, watched)
        except RuntimeError as exc:
            failure = exc
        finally:
            stop_event.set()
            logger.info("Shutdown initiated.")
            loop_b.stop()
            for thread in [loop_b_thread, midday_thread, *scanner_threads]:
                thread.join(timeout=10)
                if thread.is_alive():
                    failure = RuntimeError("Session thread did not stop; refusing a second session")

        # Send daily report
        try:
            from tools.reporting.daily_report import send_daily_report
            send_daily_report()
        except Exception as exc:
            logger.error("Daily report failed: %s", exc)

        logger.info("Shutdown complete.")
        if failure:
            raise failure
    finally:
        stop_event.set()
        try:
            loop_b.stop()
        finally:
            for thread in session_threads:
                thread.join(timeout=10)
            if any(thread.is_alive() for thread in session_threads):
                raise RuntimeError("Session cleanup failed; refusing another session")


def _next_market_open(now=None) -> datetime.datetime:
    now = now or datetime.datetime.now(_ET)
    if now.tzinfo is None:
        raise ValueError("Scheduler time must be timezone-aware")
    now = now.astimezone(_ET)
    check = now.date()
    for _ in range(15):
        if market_calendar.is_trading_day(check):
            opened = market_calendar.market_open_time(check)
            if now < opened:
                return opened
        check += datetime.timedelta(days=1)
    raise RuntimeError("No upcoming exchange session found")


def _run_session_or_alert():
    """A crash must reach a person: the watchdog only runs when started by hand."""
    try:
        main()
    except BaseException as exc:
        if not _SERVICE_STOP.is_set():
            logger.critical("Session ended abnormally: %r", exc)
            try:
                tg.send_raw(f"Bot stopped unexpectedly: {type(exc).__name__}. Check the log.")
            except Exception:
                logger.exception("Crash alert could not be sent")
        raise


def run_forever():
    _validate_runtime()
    _configure_logging()
    _log_runtime_mode()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: _SERVICE_STOP.set())
    while not _SERVICE_STOP.is_set():
        now = datetime.datetime.now(_ET)
        if market_calendar.is_trading_day(now.date()):
            open_t = market_calendar.market_open_time(now.date())
            close = market_calendar.market_close_time(now.date())
            if open_t <= now < close:
                _run_session_or_alert()

        if _SERVICE_STOP.is_set():
            break

        try:
            next_open = _next_market_open()
            sleep_secs = max(60, (next_open - datetime.datetime.now(_ET)).total_seconds())
            logger.info("Next session %s ET — sleeping %.1fh.",
                        next_open.strftime("%Y-%m-%d %H:%M"), sleep_secs / 3600)
            while not _SERVICE_STOP.is_set():
                remaining = (next_open - datetime.datetime.now(_ET)).total_seconds()
                if remaining <= 0:
                    break
                _SERVICE_STOP.wait(min(60, remaining))
        except Exception as exc:
            logger.error("Sleep loop error: %s. Retrying in 60s.", exc)
            _SERVICE_STOP.wait(60)


def entrypoint():
    maintenance = os.environ.get("BOT_MAINTENANCE", "false").strip().lower()
    if maintenance == "true":
        from tools.execution.preflight import main as maintenance_main
        return maintenance_main(["--serve"])
    if maintenance != "false":
        raise RuntimeError("BOT_MAINTENANCE must be explicitly true or false")
    run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(entrypoint())
