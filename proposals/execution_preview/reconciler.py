"""Draft strict reconciliation; unresolved history is never silently closed.

This comparison performs only broker reads and SQLite reads. Fill replay and
legacy migration must run separately before a mismatch can become clean.
"""
from dataclasses import dataclass
from enum import Enum
import math

from alpaca.trading.enums import QueryOrderStatus
from alpaca.trading.requests import GetOrderByIdRequest, GetOrdersRequest
from tools.alerts import telegram_bot as tg
from tools.reporting import trade_logger

TERMINAL = {"filled", "canceled", "rejected", "expired", "replaced"}


class ReconcileStatus(str, Enum):
    CLEAN = "CLEAN"
    FIXED = "FIXED"
    HALT = "HALT"


@dataclass
class ReconcileResult:
    status: ReconcileStatus
    messages: list[str]

    def is_safe(self):
        return self.status in (ReconcileStatus.CLEAN, ReconcileStatus.FIXED)


def _value(value):
    return str(getattr(value, "value", value)).split(".")[-1].lower()


def _number(value, label, positive=False):
    result = float(value)
    if not math.isfinite(result) or result < 0 or (positive and result == 0):
        raise ValueError(f"Invalid {label}")
    return result


def _open_orders(orders):
    result = {}
    pending = list(orders)
    seen = set()
    while pending:
        order = pending.pop()
        oid = str(order.id)
        if not oid:
            raise ValueError("Broker order ID is missing")
        if oid in seen:
            continue
        seen.add(oid)
        pending.extend(getattr(order, "legs", None) or [])
        if _value(order.status) not in TERMINAL:
            result[oid] = order
    return result


def run(trading_client, send_alert=True):
    problems = []
    try:
        broker_positions = trading_client.get_all_positions()
        snapshots = trading_client.get_orders(filter=GetOrdersRequest(
            status=QueryOrderStatus.OPEN, nested=True, limit=500))
        if len(snapshots) >= 500:
            raise ValueError("Broker open-order snapshot may be truncated")
        orders = _open_orders(snapshots)
        if len({p.symbol for p in broker_positions}) != len(broker_positions):
            raise ValueError("Duplicate broker position symbols")
        broker = {p.symbol: p for p in broker_positions}
        connection = trade_logger._conn()
        try:
            positions = connection.execute("SELECT * FROM positions WHERE status='open'").fetchall()
            recorded = {str(row["order_id"]): row for row in connection.execute("SELECT * FROM order_events")}
        finally:
            connection.close()
        if len({p["symbol"] for p in positions}) != len(positions):
            raise ValueError("Duplicate open position records")
        ledger = {p["symbol"]: p for p in positions}
        for symbol in sorted(set(broker)-set(ledger)):
            problems.append(f"Broker position {symbol} is absent from the ledger")
        for symbol in sorted(set(ledger)-set(broker)):
            problems.append(f"Ledger position {symbol} is absent from the broker; verified exit replay required")
        for symbol in sorted(set(ledger)&set(broker)):
            actual_qty = _number(broker[symbol].qty,"broker quantity",positive=True)
            stored_qty = _number(ledger[symbol]["qty"],"ledger quantity",positive=True)
            if abs(actual_qty-stored_qty)>1e-8:
                problems.append(f"Position qty mismatch for {symbol}: broker={actual_qty}, ledger={stored_qty}")
            actual_price = _number(broker[symbol].avg_entry_price,"broker entry price",positive=True)
            stored_price = _number(ledger[symbol]["entry_price"],"ledger entry price",positive=True)
            if abs(actual_price-stored_price)>1e-4:
                problems.append(f"Position cost basis mismatch for {symbol}")

        unknown = {oid:order for oid,order in orders.items() if oid not in recorded}
        possible_symbols = {order.symbol for order in unknown.values() if _value(order.side)=="sell"}
        parent_ids = {str(position["entry_order_id"]) for position in positions
                      if position["symbol"] in possible_symbols}
        parent_ids.update(oid for oid,row in recorded.items() if row["symbol"] in possible_symbols
                          and _value(row["side"])=="buy" and _value(row["status"]) not in TERMINAL)
        verified_legs = {}
        for parent_id in parent_ids:
            if parent_id not in recorded:
                problems.append(f"Position parent {parent_id} is absent from the order ledger")
                continue
            parent = trading_client.get_order_by_id(parent_id, filter=GetOrderByIdRequest(nested=True))
            entry = recorded[parent_id]
            if (str(parent.id)!=parent_id or parent.symbol!=entry["symbol"]
                    or _value(parent.side)!="buy" or _value(parent.order_class)!="bracket"):
                problems.append(f"Invalid protective parent identity {parent_id}")
                continue
            for leg in parent.legs or []:
                if (leg.symbol==parent.symbol and _value(leg.side)=="sell"
                        and _value(leg.type) in {"limit","stop","stop_limit"}):
                    verified_legs[str(leg.id)] = leg

        for oid,order in orders.items():
            row = recorded.get(oid)
            if row is None:
                leg = verified_legs.get(oid)
                if (leg is None or order.symbol!=leg.symbol or _value(order.side)!="sell"
                        or _value(order.type)!=_value(leg.type)):
                    problems.append(f"Orphan broker order {oid} for {order.symbol}")
                if _number(order.filled_qty,"broker child filled quantity") > 1e-8:
                    problems.append(f"Missing execution progress for child {oid}; verified replay required")
                continue
            if order.symbol!=row["symbol"] or _value(order.side)!=_value(row["side"]):
                problems.append(f"Recorded broker order identity mismatch {oid}")
            if _value(row["status"]) in TERMINAL:
                problems.append(f"Recorded terminal order is still open at the broker: {oid}")
            filled = _number(order.filled_qty,"broker filled quantity")
            if abs(filled-_number(row["filled_qty"] or 0,"ledger filled quantity"))>1e-8:
                problems.append(f"Missing execution progress for order {oid}; verified replay required")
        # Every recorded holding must have either a matching pending market exit
        # or its own verified bracket legs. An unprotected holding is not clean.
        for symbol,position in ledger.items():
            quantity = _number(position["qty"],"ledger quantity",positive=True)
            exits = []
            for oid,order in orders.items():
                if order.symbol != symbol or _value(order.side) != "sell":
                    continue
                if _value(order.status) in {"pending_cancel","pending_replace","suspended"}:
                    continue
                remaining = _number(order.qty,"broker order quantity") - _number(order.filled_qty,"broker filled quantity")
                if abs(remaining-quantity) > 1e-8:
                    continue
                if oid in recorded or oid in verified_legs:
                    exits.append(_value(order.type))
            if "market" not in exits and not ("limit" in exits and any(kind in exits for kind in ("stop","stop_limit"))):
                problems.append(f"Position {symbol} lacks verified protection or a complete pending exit")
        # A pending local order missing from the open snapshot may have filled or
        # expired while disconnected. Its terminal snapshot must be replayed.
        for oid,row in recorded.items():
            if _value(row["status"]) not in TERMINAL and oid not in orders:
                problems.append(f"Pending ledger order {oid} is absent from the broker open snapshot")
    except Exception as exc:
        problems.append(f"Reconciliation could not establish complete state: {exc}")
    if problems:
        if send_alert:
            tg.alert_reconciliation_mismatch("; ".join(problems))
        return ReconcileResult(ReconcileStatus.HALT,problems)
    return ReconcileResult(ReconcileStatus.CLEAN,["Broker positions and open orders agree with the ledger"])
