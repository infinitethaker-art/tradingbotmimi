"""Validated broker evidence for entry gates; read-only Alpaca API operations.

MAX_DAYTRADE_COUNT is retained as a conservative house entry throttle: unique
BUY orders with a fill during the last five NYSE sessions, plus all working
BUY reservations. This is not a reconstruction of the removed regulatory PDT
metric. Manual buys and buy-to-cover orders also consume capacity conservatively.

Fills, rather than submission dates, capture old GTC orders filled recently.
Recent order history supplements activity reporting latency; open orders reserve
capacity before their first fill. Incomplete evidence never becomes a zero count.

API contracts checked 2026-09-12:
https://docs.alpaca.markets/us/reference/getaccountactivitiesbyactivitytype-1
https://docs.alpaca.markets/us/reference/getallorders-1
https://docs.alpaca.markets/us/reference/getcalendar-1
"""
from __future__ import annotations

import datetime
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from alpaca.trading.requests import GetCalendarRequest
import pandas_market_calendars as mcal


UTC = datetime.timezone.utc
ET = ZoneInfo("America/New_York")
_NYSE = mcal.get_calendar("NYSE")
_ACTIVITY_PAGE_SIZE = 100
_ORDER_PAGE_SIZE = 500
_MAX_PAGES = 100
_TERMINAL_ORDERS = {"filled", "canceled", "cancelled", "expired", "rejected", "replaced"}


class AccountUnavailable(ValueError):
    """Account, history or exposure evidence is missing, malformed or incomplete."""


def _field(value, name):
    return value.get(name) if isinstance(value, Mapping) else getattr(value, name, None)


def _text(value, name):
    value = getattr(value, "value", value)
    if not isinstance(value, str) or not value.strip():
        raise AccountUnavailable(f"Missing or invalid {name}")
    return value


def _identifier(value, name):
    # SDK order IDs are UUID objects; raw REST responses contain strings.
    from uuid import UUID
    if isinstance(value, UUID):
        return str(value)
    return _text(value, name)


def _money(value, name, *, positive=False, signed=False):
    if isinstance(value, bool):
        raise AccountUnavailable(f"Missing or invalid {name}")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise AccountUnavailable(f"Missing or invalid {name}") from exc
    if not result.is_finite() or (not signed and result < 0) or (positive and result <= 0):
        raise AccountUnavailable(f"Missing or invalid {name}")
    return result


def _timestamp(value, name):
    try:
        result = value if isinstance(value, datetime.datetime) else datetime.datetime.fromisoformat(value)
    except (ValueError, TypeError) as exc:
        raise AccountUnavailable(f"Missing or invalid {name}") from exc
    if result.tzinfo is None or result.utcoffset() is None:
        raise AccountUnavailable(f"{name} must have an explicit timezone")
    return result.astimezone(UTC)


def _rows(value, name):
    if not isinstance(value, list):
        raise AccountUnavailable(f"{name} must be an explicit list")
    return value


@dataclass(frozen=True)
class AccountSnapshot:
    equity: Decimal
    last_equity: Decimal
    buying_power: Decimal
    active: bool
    blocked: bool
    legacy_daytrade_count: int | None

    def broker_entry_problem(self, required_usd) -> str | None:
        required = _money(required_usd, "entry buying-power requirement", positive=True)
        if not self.active or self.blocked:
            return "ACCOUNT_BLOCKED"
        if self.buying_power < required:
            return "INSUFFICIENT_BUYING_POWER"
        return None

    def legacy_count_problem(self) -> str | None:
        """Compatibility diagnostic only; verified entry history supplies the new policy."""
        return "TRADE_COUNT_POLICY_MIGRATION_REQUIRED" if self.legacy_daytrade_count is None else None


@dataclass(frozen=True)
class EntrySnapshot:
    account: AccountSnapshot
    session_dates: tuple[datetime.date, ...]
    filled_entry_order_ids: frozenset[str]
    pending_entry_order_ids: frozenset[str]
    exposed_symbols: frozenset[str]
    captured_at: datetime.datetime

    @property
    def derived_entry_count(self) -> int:
        return len(self.filled_entry_order_ids | self.pending_entry_order_ids)

    @property
    def entry_count(self) -> int:
        legacy = self.account.legacy_daytrade_count
        return max(self.derived_entry_count, legacy if legacy is not None else 0)

    @property
    def count_source(self) -> str:
        return "broker_fills_orders_and_reservations" if self.account.legacy_daytrade_count is None else \
            "max_legacy_and_broker_fills_orders_reservations"


def read_account(account: Any) -> AccountSnapshot:
    """Parse current account fields; missing legacy daytrade_count remains None."""
    if _field(account, "currency") != "USD":
        raise AccountUnavailable("Account currency must be USD for the configured sizing")
    status = _text(_field(account, "status"), "account status")
    flags = [_field(account, name) for name in
             ("account_blocked", "trading_blocked", "trade_suspended_by_user")]
    if any(type(flag) is not bool for flag in flags):
        raise AccountUnavailable("Account block flags must be explicit booleans")
    raw_count = _field(account, "daytrade_count")
    count = None
    if raw_count is not None:
        parsed = _money(raw_count, "legacy day trade count")
        if parsed != parsed.to_integral_value():
            raise AccountUnavailable("Invalid legacy day trade count")
        count = int(parsed)
    return AccountSnapshot(
        equity=_money(_field(account, "equity"), "equity", positive=True),
        last_equity=_money(_field(account, "last_equity"), "last equity", positive=True),
        buying_power=_money(_field(account, "buying_power"), "buying power"),
        active=status == "ACTIVE", blocked=any(flags), legacy_daytrade_count=count)


def recent_session_dates(client, now: datetime.datetime) -> tuple[datetime.date, ...]:
    """Verify broker calendar coverage against the local NYSE exchange calendar."""
    today = now.astimezone(ET).date()
    first = today - datetime.timedelta(days=35)
    expected = tuple(day.date() for day in _NYSE.schedule(start_date=first, end_date=today).index)
    if len(expected) < 5:
        raise AccountUnavailable("Cannot identify five actual exchange sessions")
    response = _rows(client.get_calendar(GetCalendarRequest(start=first, end=today)), "Broker calendar")
    dates = []
    for session in response:
        raw = _field(session, "date")
        try:
            date = raw.date() if isinstance(raw, datetime.datetime) else \
                raw if isinstance(raw, datetime.date) else datetime.date.fromisoformat(raw)
        except (TypeError, ValueError) as exc:
            raise AccountUnavailable("Invalid broker calendar date") from exc
        dates.append(date)
    if len(dates) != len(set(dates)) or tuple(sorted(dates)) != expected:
        raise AccountUnavailable("Broker calendar is incomplete or disagrees with actual NYSE sessions")
    return expected[-5:]


def _fill_order_ids(client, sessions, window_start):
    params = {"after": (window_start - datetime.timedelta(seconds=1)).isoformat(),
              "direction": "desc", "page_size": _ACTIVITY_PAGE_SIZE}
    seen, orders = set(), set()
    for _ in range(_MAX_PAGES):
        page = _rows(client.get("/account/activities/FILL", data=dict(params)), "Fill activity page")
        if len(page) > _ACTIVITY_PAGE_SIZE:
            raise AccountUnavailable("Fill activity page exceeds the requested limit")
        for activity in page:
            activity_id = _identifier(_field(activity, "id"), "activity ID")
            if activity_id in seen:
                raise AccountUnavailable("Fill activity pagination repeated an ID")
            seen.add(activity_id)
            if _field(activity, "activity_type") != "FILL":
                raise AccountUnavailable("Unexpected activity type in fill history")
            transaction = _timestamp(_field(activity, "transaction_time"), "fill timestamp")
            side = _text(_field(activity, "side"), "fill side").lower()
            if side not in {"buy", "sell"}:
                raise AccountUnavailable("Unsupported side in fill history")
            _money(_field(activity, "qty"), "fill quantity", positive=True)
            order_id = _identifier(_field(activity, "order_id"), "filled order ID")
            _text(_field(activity, "symbol"), "fill symbol")
            if side == "buy" and transaction.astimezone(ET).date() in sessions:
                orders.add(order_id)
        if len(page) < _ACTIVITY_PAGE_SIZE:
            return orders
        params["page_token"] = _identifier(_field(page[-1], "id"), "last activity ID")
    raise AccountUnavailable("Fill history pagination did not complete")


def _orders(client, *, status, after=None):
    """Use the supported order-ID cursor; timestamp pagination can lose tied orders."""
    params = {"status": status, "limit": _ORDER_PAGE_SIZE, "direction": "desc", "nested": False}
    if after is not None:
        params["after"] = (after - datetime.timedelta(seconds=1)).isoformat()
    seen, rows = set(), []
    for _ in range(_MAX_PAGES):
        page = _rows(client.get("/orders", data=dict(params)), "Order history page")
        if len(page) > _ORDER_PAGE_SIZE:
            raise AccountUnavailable("Order page exceeds the requested limit")
        reached_start = False
        previous_submission = None
        for order in page:
            order_id = _identifier(_field(order, "id"), "order ID")
            if order_id in seen:
                raise AccountUnavailable("Order history pagination repeated an ID")
            seen.add(order_id)
            submitted = _timestamp(_field(order, "submitted_at"), "order submission timestamp")
            if previous_submission is not None and submitted > previous_submission:
                raise AccountUnavailable("Order history is not in the requested descending order")
            previous_submission = submitted
            if after is not None and submitted < after:
                reached_start = True
            else:
                rows.append(order)
        if len(page) < _ORDER_PAGE_SIZE or reached_start:
            return rows
        # Alpaca forbids combining before_order_id with after/until.
        params.pop("after", None)
        params["before_order_id"] = _identifier(_field(page[-1], "id"), "last order ID")
    raise AccountUnavailable("Order history pagination did not complete")


def fetch_entry_snapshot(client, *, now=None) -> EntrySnapshot:
    """Read fresh complete broker evidence. Caller must serialize entry submissions.

    Account refresh is last so buying power and account block flags reflect the
    latest REST read. No .env loading, client construction, orders or DB writes.
    Exceptions are intentionally converted to one fail-closed interface.
    """
    try:
        observed = _timestamp(now if now is not None else datetime.datetime.now(UTC), "snapshot time")
        sessions = recent_session_dates(client, observed)
        window_start = datetime.datetime.combine(sessions[0], datetime.time(), ET).astimezone(UTC)
        # Read opens first: a fill between calls remains a reservation even if it
        # disappears from the next snapshot before its activity becomes visible.
        open_orders = _orders(client, status="open")
        recent_orders = _orders(client, status="all", after=window_start)
        filled_ids = _fill_order_ids(client, sessions, window_start)
        pending_ids, symbols = set(), set()
        for order in recent_orders + open_orders:
            side = _text(_field(order, "side"), "order side").lower()
            if side not in {"buy", "sell"}:
                raise AccountUnavailable("Unsupported side in order history")
            if side == "sell":
                continue
            order_id = _identifier(_field(order, "id"), "order ID")
            symbol = _text(_field(order, "symbol"), "order symbol")
            filled = _money(_field(order, "filled_qty"), "order filled quantity")
            state = _text(_field(order, "status"), "order status").lower()
            submitted = _timestamp(_field(order, "submitted_at"), "order submission timestamp")
            filled_at = _field(order, "filled_at")
            if filled > 0:
                # Recent submission guarantees any fill is recent. An older open
                # partially-filled order conservatively continues to reserve one.
                if submitted >= window_start or (filled_at is not None and
                        _timestamp(filled_at, "order fill timestamp").astimezone(ET).date() in sessions):
                    filled_ids.add(order_id)
            if state not in _TERMINAL_ORDERS:
                pending_ids.add(order_id)
                symbols.add(symbol)
        # A record in the open response is evidence of a reservation, even if its
        # status races to terminal by the time another endpoint is read.
        for order in open_orders:
            if _text(_field(order, "side"), "order side").lower() == "buy":
                pending_ids.add(_identifier(_field(order, "id"), "open order ID"))
                symbols.add(_text(_field(order, "symbol"), "open order symbol"))
        for position in _rows(client.get_all_positions(), "Broker positions"):
            quantity = _money(_field(position, "qty"), "position quantity", signed=True)
            if quantity == 0:
                raise AccountUnavailable("Broker position has zero quantity")
            symbols.add(_text(_field(position, "symbol"), "position symbol"))
        account = read_account(client.get_account())
        captured = observed if now is not None else datetime.datetime.now(UTC)
        return EntrySnapshot(account, sessions, frozenset(filled_ids), frozenset(pending_ids),
                             frozenset(symbols), captured)
    except AccountUnavailable:
        raise
    except Exception as exc:
        raise AccountUnavailable("Cannot verify complete broker entry risk state") from exc
