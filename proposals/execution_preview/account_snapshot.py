"""Draft parser for Alpaca's post-July-2026 account contract.

This module never creates an order or grants execution authorization. It does
not replace risk_checks.py. The existing trade-count policy still needs an
explicit migration decision: a removed broker count is represented as None.
"""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Mapping, Any


class AccountUnavailable(ValueError):
    pass


def _field(account, name):
    return account.get(name) if isinstance(account, Mapping) else getattr(account, name, None)


def _money(value, name, *, positive=False):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise AccountUnavailable(f"Missing or invalid {name}") from exc
    if not result.is_finite() or result < 0 or (positive and result == 0):
        raise AccountUnavailable(f"Missing or invalid {name}")
    return result


@dataclass(frozen=True)
class AccountSnapshot:
    equity: Decimal
    last_equity: Decimal
    buying_power: Decimal
    active: bool
    blocked: bool
    legacy_daytrade_count: int | None

    def broker_entry_problem(self, required_usd) -> str | None:
        """Broker account checks only; a None result is not risk approval."""
        required = _money(required_usd, "entry buying-power requirement", positive=True)
        if not self.active or self.blocked:
            return "ACCOUNT_BLOCKED"
        if self.buying_power < required:
            return "INSUFFICIENT_BUYING_POWER"
        return None

    def legacy_count_problem(self) -> str | None:
        """Never invent a zero count or silently disable the configured cap."""
        return "TRADE_COUNT_POLICY_MIGRATION_REQUIRED" if self.legacy_daytrade_count is None else None


def read_account(account: Any) -> AccountSnapshot:
    if _field(account, "currency") != "USD":
        raise AccountUnavailable("Account currency must be USD for the configured sizing")
    status = _field(account, "status")
    status = getattr(status, "value", status)
    if not isinstance(status, str) or not status:
        raise AccountUnavailable("Missing account status")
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
        equity=_money(_field(account,"equity"), "equity", positive=True),
        last_equity=_money(_field(account,"last_equity"), "last equity", positive=True),
        buying_power=_money(_field(account,"buying_power"), "buying power"),
        active=status == "ACTIVE", blocked=any(flags), legacy_daytrade_count=count)
