"""
Hard risk guardrails. Every check here is a gate, not a suggestion.
All checks run before any order is submitted. A single failure blocks the order.

Rejection reasons map to the DB schema's rejection_reason field:
  KILL_SWITCH        — manual override active
  DAILY_LIMIT        — session loss exceeds MAX_DAILY_LOSS_PCT × start equity
  MAX_POSITIONS      — already at MAX_OPEN_POSITIONS
  DAYTRADE_LIMIT     — verified five-session entry count >= MAX_DAYTRADE_COUNT
  ACCOUNT_BLOCKED   — broker account is inactive or blocks trading
  INSUFFICIENT_BUYING_POWER — proposed entry exceeds current broker buying power
  BROKER_STATE_UNAVAILABLE — fresh account/history/exposure evidence is unavailable
  TIME_WINDOW        — signal is outside the allowed trading window

DRY_RUN is handled by the caller (loop_a) before calling risk checks.
DRY_RUN signals are stamped disposition='DRY_RUN' by the caller and never reach here.
"""
import datetime
import logging
import math
from dataclasses import dataclass
from typing import Any

import config
from tools.risk.account_snapshot import AccountUnavailable, EntrySnapshot, fetch_entry_snapshot

logger = logging.getLogger(__name__)
_SNAPSHOT_MAX_AGE_SECONDS = 60


def _positive_finite(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be finite and positive")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be finite and positive") from exc
    if not math.isfinite(result) or result <= 0:
        raise ValueError(f"{name} must be finite and positive")
    return result


def _count(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a nonnegative integer")
    return value


@dataclass
class RiskResult:
    passed: bool
    rejection_reason: str | None  # None if passed
    details: str = ""


class RiskState:
    """
    Mutable session state for risk tracking.
    One instance lives for the duration of a trading session.
    Reset on each startup after reconciliation.
    """

    def __init__(self, session_start_equity: float) -> None:
        self.session_start_equity = _positive_finite(session_start_equity, "Session start equity")
        loss_fraction = _positive_finite(config.MAX_DAILY_LOSS_PCT, "Daily loss fraction")
        if loss_fraction > 0.20:
            raise ValueError("Daily loss fraction exceeds the configured maximum of 0.20")
        self.daily_loss_limit_usd = self.session_start_equity * loss_fraction
        self.halted = False  # set True when daily limit is hit — stays True for the session
        self._open_positions: int = 0
        self._daytrade_count: int | None = None
        self._broker_snapshot: EntrySnapshot | None = None
        self._reserved_entry_ids: frozenset[str] = frozenset()
        self._reserved_symbols: frozenset[str] = frozenset()

    def set_open_positions(self, count: int) -> None:
        self._open_positions = _count(count, "Open positions")

    def set_daytrade_count(self, count: int) -> None:
        # Legacy compatibility only. This never verifies missing broker history.
        self._daytrade_count = _count(count, "Day trade count")
        if count >= config.MAX_DAYTRADE_COUNT:
            logger.warning(
                "Day trade count %d >= threshold %d — new entries blocked.",
                count, config.MAX_DAYTRADE_COUNT,
            )

    def set_broker_snapshot(self, snapshot: EntrySnapshot) -> None:
        if not isinstance(snapshot, EntrySnapshot):
            raise ValueError("A validated EntrySnapshot is required")
        self._broker_snapshot = snapshot
        self._reserved_entry_ids = snapshot.filled_entry_order_ids | snapshot.pending_entry_order_ids
        self._reserved_symbols = snapshot.exposed_symbols
        self._open_positions = len(self._reserved_symbols)
        self.set_daytrade_count(snapshot.entry_count)

    def reserve_entry(self, reservation_id: str, symbol: str) -> None:
        """Add a durable local pending BUY reservation after broker refresh.

        Use its broker order ID where known, otherwise 'client:'+client_order_id.
        Adding a reservation can only tighten gates. Callers resolve journal
        state before removing reservations, then refresh the entire snapshot.
        """
        if not self._broker_snapshot:
            raise AccountUnavailable("Broker state must be refreshed before local reservations")
        if not isinstance(reservation_id, str) or not reservation_id.strip():
            raise ValueError("Reservation ID must be a nonempty string")
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("Reservation symbol must be a nonempty string")
        self._reserved_entry_ids = self._reserved_entry_ids | {reservation_id}
        self._reserved_symbols = self._reserved_symbols | {symbol}
        self._open_positions = max(self._open_positions, len(self._reserved_symbols))
        self._daytrade_count = max(self._daytrade_count or 0, len(self._reserved_entry_ids))

    def session_loss(self, current_equity: float) -> float:
        return self.session_start_equity - _positive_finite(current_equity, "Current equity")

    def summary(self) -> dict[str, Any]:
        return {
            "session_start_equity": self.session_start_equity,
            "daily_loss_limit_usd": round(self.daily_loss_limit_usd, 2),
            "daily_loss_limit_pct": config.MAX_DAILY_LOSS_PCT,
            "halted": self.halted,
            "open_positions": self._open_positions,
            "daytrade_count": self._daytrade_count,
            "entry_count_source": self._broker_snapshot.count_source if self._broker_snapshot else None,
            "entry_count_sessions": [day.isoformat() for day in self._broker_snapshot.session_dates]
            if self._broker_snapshot else [],
        }


def preflight_entry(risk_state: RiskState) -> RiskResult:
    """Cheapest entry gates, callable before any broker network requests."""
    config.load()
    if config.KILL_SWITCH:
        return RiskResult(False, "KILL_SWITCH", "KILL_SWITCH env var is true.")
    if risk_state.halted:
        return RiskResult(False, "DAILY_LIMIT", "Session already halted by daily loss limit.")
    if not config.PAPER_TRADING:
        return RiskResult(False, "PAPER_TRADING_REQUIRED", "Entry execution requires PAPER_TRADING=true.")
    return RiskResult(True, None, "Entry preflight passed; broker risk gates are still required.")


def refresh_entry_state(client, risk_state: RiskState, *, now=None) -> EntrySnapshot:
    """Read current broker state; never authorize an order by refreshing alone."""
    preflight = preflight_entry(risk_state)
    if not preflight.passed:
        raise AccountUnavailable(preflight.details)
    # Invalidate evidence first: a failed refresh must not leave usable stale data.
    risk_state._broker_snapshot = None
    risk_state._daytrade_count = None
    snapshot = fetch_entry_snapshot(client, now=now)
    risk_state.set_broker_snapshot(snapshot)
    return snapshot


def check_entry(
    signal_event: dict[str, Any],
    risk_state: RiskState,
    current_equity: float,
    *,
    required_usd: Any = None,
) -> RiskResult:
    """
    Run all entry checks. Returns the first failure found, or a pass.
    Order of checks matters — cheapest/most critical first.

    DRY_RUN mode is handled before this function is called; it never reaches here.
    """
    preflight = preflight_entry(risk_state)
    if not preflight.passed:
        return preflight

    # 3. Current session loss check
    try:
        equity = _positive_finite(current_equity, "Current equity")
        _positive_finite(risk_state.session_start_equity, "Session start equity")
        _positive_finite(risk_state.daily_loss_limit_usd, "Daily loss limit")
        loss = risk_state.session_loss(equity)
    except ValueError as exc:
        return RiskResult(False, "BROKER_STATE_UNAVAILABLE", str(exc))
    if loss >= risk_state.daily_loss_limit_usd:
        risk_state.halted = True
        logger.critical(
            "Daily loss limit hit: loss=$%.2f >= limit=$%.2f. Halting session.",
            loss, risk_state.daily_loss_limit_usd,
        )
        return RiskResult(
            False, "DAILY_LIMIT",
            f"Session loss ${loss:.2f} >= limit ${risk_state.daily_loss_limit_usd:.2f}."
        )

    snapshot = risk_state._broker_snapshot
    if snapshot is None:
        return RiskResult(False, "BROKER_STATE_UNAVAILABLE", "A verified broker risk snapshot is required.")
    try:
        age = (datetime.datetime.now(datetime.timezone.utc) - snapshot.captured_at).total_seconds()
        if not 0 <= age <= _SNAPSHOT_MAX_AGE_SECONDS:
            return RiskResult(False, "BROKER_STATE_UNAVAILABLE", "Broker risk snapshot is stale or future-dated.")
        if not math.isclose(equity, float(snapshot.account.equity), rel_tol=1e-12, abs_tol=1e-6):
            return RiskResult(False, "BROKER_STATE_UNAVAILABLE", "Current equity differs from the broker snapshot.")
        required = config.MVP_POSITION_NOTIONAL_USD if required_usd is None else required_usd
        problem = snapshot.account.broker_entry_problem(required)
        if problem:
            return RiskResult(False, problem, "Broker account blocks this entry or lacks its required buying power.")
        positions = max(_count(risk_state._open_positions, "Open positions"), len(risk_state._reserved_symbols))
        count = max(_count(risk_state._daytrade_count, "Verified entry count"),
                    snapshot.entry_count, len(risk_state._reserved_entry_ids))
    except (ValueError, TypeError, OverflowError) as exc:
        return RiskResult(False, "BROKER_STATE_UNAVAILABLE", str(exc))

    # Broker positions and both broker/local pending buys reserve capacity.
    if positions >= config.MAX_OPEN_POSITIONS:
        return RiskResult(
            False, "MAX_POSITIONS",
            f"Open or reserved positions={positions} >= max={config.MAX_OPEN_POSITIONS}."
        )

    # Keep the existing numeric cap as a conservative five-session entry throttle.
    if count >= config.MAX_DAYTRADE_COUNT:
        return RiskResult(
            False, "DAYTRADE_LIMIT",
            f"Verified filled or reserved entry count={count} >= limit={config.MAX_DAYTRADE_COUNT}."
        )

    # 6. Time window check (belt-and-suspenders — signal.py no longer checks this)
    from tools.data.market_calendar import is_within_trading_window
    if not is_within_trading_window(
        start_offset_min=config.TRADE_START_OFFSET_MIN,
        end_offset_min=config.TRADE_END_OFFSET_MIN,
    ):
        return RiskResult(False, "TIME_WINDOW", "Outside tradeable time window.")

    return RiskResult(True, None, "All checks passed.")


def check_exit(
    signal_event: dict[str, Any],
    risk_state: RiskState,
    current_equity: float,
) -> RiskResult:
    """
    Exit orders have a minimal check.
    Kill switch logs a warning but does NOT block exits — positions must be closeable.
    DRY_RUN does NOT block exits.
    """
    config.load()

    if not config.PAPER_TRADING:
        return RiskResult(False, 'PAPER_TRADING_REQUIRED', 'Execution requires PAPER_TRADING=true.')

    if config.KILL_SWITCH:
        logger.warning(
            "KILL_SWITCH is active but allowing exit order to proceed for %s.",
            signal_event.get("symbol", "?"),
        )

    return RiskResult(True, None, "Exit checks passed.")


def apply_result(signal_event: dict[str, Any], result: RiskResult) -> dict[str, Any]:
    """
    Stamp the signal event with the risk check outcome.
    Returns the modified event dict (mutates in place and returns for chaining).

    Passed check -> disposition='SUBMITTED' (cleared for order submission).
    Failed check -> disposition='REJECTED' with rejection_reason set.

    Mode (paper vs live) is a separate account-level fact, not a disposition value.
    """
    if result.passed:
        signal_event["disposition"] = "SUBMITTED"
        signal_event["rejection_reason"] = None
    else:
        signal_event["disposition"] = "REJECTED"
        signal_event["rejection_reason"] = result.rejection_reason
    return signal_event
