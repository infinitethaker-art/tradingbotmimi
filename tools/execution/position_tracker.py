"""Persistent, transactionally consistent broker fill accounting.

This ledger applies cumulative broker snapshots atomically. A new fill changes
the order, its progress cursor and the position in one SQLite transaction.
"""
from contextlib import contextmanager
from dataclasses import dataclass, replace
import datetime
import math
import threading
from typing import Any

from tools.reporting import trade_logger

EPSILON = 1e-8
TERMINAL = {"filled", "canceled", "rejected", "expired", "replaced"}
WORKING = {"new", "accepted", "pending_new", "partially_filled", "pending_cancel",
           "pending_replace", "accepted_for_bidding", "held", "done_for_day", "stopped"}


class LedgerMismatch(RuntimeError):
    """An event cannot be safely applied without broker reconciliation."""


@dataclass
class Position:
    symbol: str
    entry_order_id: str
    entry_price: float
    qty: float
    notional_usd: float
    stop_price: float
    take_profit: float
    opened_at: str
    status: str = "open"
    closed_at: str | None = None
    exit_price: float | None = None
    pnl_realized: float = 0.0
    data_feed: str = ""

    def unrealized_pnl(self, current_price):
        return (current_price-self.entry_price)*self.qty

    def is_open(self):
        return self.status == "open"


@dataclass(frozen=True)
class AppliedFill:
    symbol: str
    side: str
    order_id: str
    delta_qty: float
    delta_price: float | None
    realized_increment: float
    closed_pnl: float | None
    status: str
    data_feed: str


def _number(value, label, *, positive=False):
    try:
        result = float(value)
    except (ValueError, TypeError) as exc:
        raise LedgerMismatch(f"Invalid {label}") from exc
    if not math.isfinite(result) or result < 0 or (positive and result <= 0):
        raise LedgerMismatch(f"Invalid {label}")
    return result


def _stamp(value):
    try:
        stamp = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            raise ValueError("Missing timezone")
        return stamp.astimezone(datetime.timezone.utc).isoformat()
    except (ValueError, TypeError) as exc:
        raise LedgerMismatch("Fill timestamp must be timezone-aware") from exc


def _value(value):
    return str(getattr(value, "value", value)).split(".")[-1].lower()


@contextmanager
def _transaction():
    connection = trade_logger._conn()
    try:
        connection.execute("BEGIN IMMEDIATE")
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


class PositionTracker:
    def __init__(self):
        self._lock = threading.RLock()
        self._positions: dict[str, Position] = {}
        with _transaction() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS execution_progress (
                order_id TEXT PRIMARY KEY, symbol TEXT NOT NULL, side TEXT NOT NULL,
                data_feed TEXT NOT NULL, cumulative_qty REAL NOT NULL,
                cumulative_value REAL NOT NULL, applied_at TEXT NOT NULL
            )""")
            conn.execute("""CREATE TABLE IF NOT EXISTS bracket_relationships (
                child_order_id TEXT PRIMARY KEY, parent_order_id TEXT NOT NULL,
                symbol TEXT NOT NULL, order_type TEXT NOT NULL, data_feed TEXT NOT NULL,
                verified_at TEXT NOT NULL
            )""")
            fields = {row[1] for row in conn.execute("PRAGMA table_info(positions)")}
            if "data_feed" not in fields:
                conn.execute("ALTER TABLE positions ADD COLUMN data_feed TEXT")
            if "exit_price" not in fields:
                conn.execute("ALTER TABLE positions ADD COLUMN exit_price REAL")
            if "closed_qty" not in fields:
                conn.execute("ALTER TABLE positions ADD COLUMN closed_qty REAL NOT NULL DEFAULT 0")
            if "closed_value" not in fields:
                conn.execute("ALTER TABLE positions ADD COLUMN closed_value REAL NOT NULL DEFAULT 0")

    @staticmethod
    def _position(row):
        return Position(symbol=row["symbol"], entry_order_id=row["entry_order_id"],
            entry_price=float(row["entry_price"]), qty=float(row["qty"]),
            notional_usd=float(row["notional_usd"] or 0), stop_price=float(row["stop_price"] or 0),
            take_profit=float(row["take_profit"] or 0), opened_at=row["opened_at"],
            status=row["status"], closed_at=row["closed_at"], exit_price=row["exit_price"],
            pnl_realized=float(row["pnl_realized"] or 0), data_feed=row["data_feed"] or "")

    def _reload(self, conn):
        rows = conn.execute("SELECT * FROM positions WHERE status='open'").fetchall()
        if len({row["symbol"] for row in rows}) != len(rows):
            raise LedgerMismatch("Multiple open position records for one symbol")
        result = {}
        for row in rows:
            _number(row["qty"], "open position quantity", positive=True)
            _number(row["entry_price"], "open position cost basis", positive=True)
            result[row["symbol"]] = self._position(row)
        return result

    def load_from_db(self):
        with self._lock:
            with _transaction() as conn:
                positions = self._reload(conn)
            self._positions = positions

    def open_count(self):
        with self._lock:
            return len(self._positions)

    def has_open(self, symbol):
        with self._lock:
            return symbol in self._positions

    def get(self, symbol):
        with self._lock:
            position = self._positions.get(symbol)
            return replace(position) if position is not None else None

    def summary(self):
        with self._lock:
            return [dict(vars(position)) for position in self._positions.values()]

    def register_bracket_children(self, parent: dict[str, Any], verified_at: str):
        """Persist exact child IDs from a nested broker parent-order read.

        The caller must obtain this snapshot using get_order_by_id on a recorded
        entry. No relationship is inferred from matching symbols or prices.
        Registration records identity only; executions still use on_order_update.
        """
        stamp = _stamp(verified_at)
        parent_id = str(parent.get("id") or "")
        with self._lock:
            with _transaction() as conn:
                recorded = conn.execute("SELECT * FROM order_events WHERE order_id=?", (parent_id,)).fetchone()
                if (recorded is None or _value(recorded["side"]) != "buy"
                        or parent.get("symbol") != recorded["symbol"]
                        or _value(parent.get("side")) != "buy"
                        or _value(parent.get("order_class")) != "bracket"):
                    raise LedgerMismatch("Protective parent must match a recorded bracket entry")
                seen = set()
                for child in parent.get("legs") or []:
                    oid = str(child.get("id") or "")
                    kind = _value(child.get("type"))
                    if (not oid or oid == parent_id or oid in seen
                            or child.get("symbol") != recorded["symbol"]
                            or _value(child.get("side")) != "sell"
                            or kind not in {"limit", "stop", "stop_limit"}):
                        raise LedgerMismatch("Invalid protective child identity")
                    seen.add(oid)
                    existing = conn.execute("SELECT * FROM bracket_relationships WHERE child_order_id=?", (oid,)).fetchone()
                    if existing is not None and (existing["parent_order_id"] != parent_id
                            or existing["symbol"] != recorded["symbol"] or existing["order_type"] != kind):
                        raise LedgerMismatch("Protective child relationship changed")
                    conn.execute("""INSERT INTO bracket_relationships VALUES (?,?,?,?,?,?)
                        ON CONFLICT(child_order_id) DO UPDATE SET verified_at=excluded.verified_at""",
                        (oid,parent_id,recorded["symbol"],kind,recorded["data_feed"],stamp))
        return seen

    def on_order_update(self, data: dict[str, Any], *, status=None,
                        stop_price=None, take_profit=None, notional_usd=None) -> AppliedFill:
        """Consume a broker cumulative fill snapshot, including terminal updates.

        A legacy row with executed shares but no progress cursor is deliberately
        refused. Reconciliation must establish a migration baseline; replaying it
        as a new fill could double a real position.
        """
        order = data.get("order", {})
        oid = str(order.get("id") or "")
        symbol = str(order.get("symbol") or "")
        side = _value(order.get("side", "")).lower()
        if not oid or not symbol or side not in {"buy", "sell"}:
            raise LedgerMismatch("Order identity, symbol and side are required")
        timestamp = _stamp(data.get("timestamp") or order.get("updated_at") or order.get("filled_at"))
        new_status = _value(status or order.get("status") or "partially_filled")
        if new_status not in TERMINAL | WORKING:
            raise LedgerMismatch(f"Unsupported order state {new_status}")
        with self._lock:
            with _transaction() as conn:
                recorded = conn.execute("SELECT * FROM order_events WHERE order_id=?", (oid,)).fetchone()
                progress = conn.execute("SELECT * FROM execution_progress WHERE order_id=?", (oid,)).fetchone()
                position_rows = conn.execute("SELECT * FROM positions WHERE symbol=? AND status='open'",
                                             (symbol,)).fetchall()
                if len(position_rows) > 1:
                    raise LedgerMismatch("Ambiguous open positions")
                position = position_rows[0] if position_rows else None
                if recorded is not None and (recorded["symbol"] != symbol or
                                              _value(recorded["side"]) != side):
                    raise LedgerMismatch("Order identity changed symbol or side")
                if progress is not None and (progress["symbol"] != symbol or progress["side"] != side):
                    raise LedgerMismatch("Fill progress identity mismatch")
                if progress is None and recorded is not None and float(recorded["filled_qty"] or 0) > EPSILON:
                    raise LedgerMismatch("Legacy executed order requires an audited migration baseline")
                prior_qty = float(progress["cumulative_qty"]) if progress else 0.0
                prior_value = float(progress["cumulative_value"]) if progress else 0.0
                cumulative_qty = _number(order.get("filled_qty", prior_qty), "cumulative filled quantity")
                average = order.get("filled_avg_price")
                if cumulative_qty > EPSILON:
                    average = _number(average, "cumulative average fill price", positive=True)
                else:
                    average = None
                cumulative_value = (_number(cumulative_qty * average, "cumulative executed value", positive=True)
                                    if average is not None else 0.0)
                requested = _number(order.get("qty", recorded["qty"] if recorded else cumulative_qty),
                                    "requested quantity")
                if cumulative_qty > requested + EPSILON:
                    raise LedgerMismatch("Filled quantity exceeds order quantity")
                if cumulative_qty < prior_qty - EPSILON:
                    # An older quantity snapshot may accompany a cancellation.
                    # Preserve executed shares/value; never subtract progress.
                    cumulative_qty, cumulative_value = prior_qty, prior_value
                    average = prior_value/prior_qty if prior_qty else None
                delta_qty = cumulative_qty-prior_qty
                delta_value = cumulative_value-prior_value
                if abs(delta_qty) <= EPSILON:
                    delta_qty = 0.0
                    if abs(delta_value) > max(1e-6, abs(prior_value)*1e-10):
                        raise LedgerMismatch("Fill value correction requires reconciliation")
                    delta_value = 0.0
                elif delta_value <= 0:
                    raise LedgerMismatch("Additional shares require positive executed value")
                delta_price = delta_value/delta_qty if delta_qty else None
                if recorded is not None:
                    feed = recorded["data_feed"]
                elif side == "sell":
                    relationship = conn.execute("SELECT * FROM bracket_relationships WHERE child_order_id=?", (oid,)).fetchone()
                    if (relationship is None or (position is not None and relationship["parent_order_id"] != position["entry_order_id"])
                            or relationship["symbol"] != symbol
                            or (order.get("type") is not None and
                                _value(order["type"]) != relationship["order_type"])):
                        raise LedgerMismatch("Unregistered sell requires a verified bracket relationship")
                    parent = conn.execute("SELECT * FROM order_events WHERE order_id=?",
                                          (relationship["parent_order_id"],)).fetchone()
                    if parent is None:
                        raise LedgerMismatch("Exit cannot be attributed to a recorded entry")
                    feed = parent["data_feed"]
                    conn.execute("""INSERT INTO order_events (
                        order_id,client_order_id,signal_event_id,symbol,data_feed,side,order_type,
                        qty,filled_qty,status,submitted_at,trading_date_et,is_smoke_test)
                        VALUES (?,?,?,?,?,'sell',?,?,0,'accepted',?,?,?)""",
                        (oid, str(order.get("client_order_id") or oid), parent["signal_event_id"],
                         symbol, feed, relationship["order_type"], requested,
                         order.get("submitted_at") or timestamp, trade_logger._trading_date_et(timestamp),
                         int(parent["is_smoke_test"] or 0)))
                    recorded = conn.execute("SELECT * FROM order_events WHERE order_id=?", (oid,)).fetchone()
                else:
                    raise LedgerMismatch("Unregistered order requires reconciliation before applying fills")
                if feed not in {"iex", "sip", "delayed_sip"}:
                    raise LedgerMismatch("An execution must have an attributable data feed")
                if progress is not None and progress["data_feed"] != feed:
                    raise LedgerMismatch("Order feed attribution changed")
                current_status = _value(recorded["status"] or "accepted")
                if current_status in TERMINAL:
                    # Do not let delayed nonterminal updates reopen a canceled order.
                    if current_status == "filled" or new_status != "filled":
                        new_status = current_status
                if new_status == "filled" and abs(cumulative_qty-requested) > EPSILON:
                    raise LedgerMismatch("A filled order does not contain its requested quantity")
                realized = 0.0
                closed_pnl = None
                if delta_qty and side == "buy":
                    if position is not None and position["entry_order_id"] != oid:
                        raise LedgerMismatch("Additional entry order in an already-held symbol")
                    if position is None:
                        closed = conn.execute("SELECT 1 FROM positions WHERE entry_order_id=?", (oid,)).fetchone()
                        if closed:
                            raise LedgerMismatch("New entry execution after position closure requires reconciliation")
                        stop = _number(stop_price if stop_price is not None else recorded["stop_price"] or 0,
                                       "stop price")
                        target = _number(take_profit or 0, "take profit")
                        notional = _number(notional_usd if notional_usd is not None else
                                           recorded["notional_usd"] or cumulative_value, "notional")
                        conn.execute("""INSERT INTO positions(symbol,entry_order_id,entry_price,qty,
                            notional_usd,stop_price,take_profit,opened_at,status,pnl_realized,data_feed)
                            VALUES (?,?,?,?,?,?,?,?,'open',0,?)""",
                            (symbol,oid,delta_price,delta_qty,notional,stop,target,timestamp,feed))
                    else:
                        old_qty, old_price = float(position["qty"]), float(position["entry_price"])
                        next_qty = old_qty+delta_qty
                        basis = (old_qty*old_price+delta_value)/next_qty
                        conn.execute("UPDATE positions SET entry_price=?,qty=?,data_feed=? WHERE id=?",
                                     (basis,next_qty,feed,position["id"]))
                elif delta_qty and side == "sell":
                    if position is None or delta_qty > float(position["qty"])+EPSILON:
                        raise LedgerMismatch("Exit exceeds the recorded long position")
                    remaining = max(0.0, float(position["qty"])-delta_qty)
                    realized = delta_value-float(position["entry_price"])*delta_qty
                    total = float(position["pnl_realized"] or 0)+realized
                    closed_qty = float(position["closed_qty"] or 0)+delta_qty
                    closed_value = float(position["closed_value"] or 0)+delta_value
                    is_closed = remaining <= EPSILON
                    if is_closed:
                        remaining, closed_pnl = 0.0, total
                    conn.execute("""UPDATE positions SET qty=?,pnl_realized=?,status=?,
                        closed_at=?,exit_price=?,data_feed=?,closed_qty=?,closed_value=? WHERE id=?""",
                        (remaining,total,"closed" if is_closed else "open",timestamp if is_closed else None,
                         closed_value/closed_qty if is_closed else None,feed,closed_qty,closed_value,position["id"]))
                partial = int(0 < cumulative_qty < requested-EPSILON)
                expected = recorded["expected_fill_price"]
                slippage = (round((average-float(expected))/float(expected)*100, 6)
                            if average is not None and expected is not None and float(expected)>0 else None)
                latency = None
                if delta_qty and recorded["submitted_at"]:
                    latency = max(0, int((datetime.datetime.fromisoformat(timestamp)-
                        datetime.datetime.fromisoformat(_stamp(recorded["submitted_at"]))).total_seconds()*1000))
                conn.execute("""UPDATE order_events SET filled_qty=?,actual_fill_price=?,filled_at=?,
                    partial_fill=?,status=?,pnl_realized=?,broker_reject_reason=?,slippage_pct=?,
                    fill_latency_ms=? WHERE order_id=?""",
                    (cumulative_qty,average,timestamp if delta_qty else recorded["filled_at"],partial,
                     new_status,(float(recorded["pnl_realized"] or 0)+realized) if side == "sell" else None,
                     order.get("reject_reason") or order.get("reason") or recorded["broker_reject_reason"],
                     slippage,latency if delta_qty else recorded["fill_latency_ms"],oid))
                conn.execute("""INSERT INTO execution_progress VALUES (?,?,?,?,?,?,?)
                    ON CONFLICT(order_id) DO UPDATE SET cumulative_qty=excluded.cumulative_qty,
                    cumulative_value=excluded.cumulative_value,applied_at=excluded.applied_at""",
                    (oid,symbol,side,feed,cumulative_qty,cumulative_value,timestamp))
                positions = self._reload(conn)
            # Publish memory only after the whole transaction committed.
            self._positions = positions
            return AppliedFill(symbol,side,oid,delta_qty,delta_price,realized,closed_pnl,new_status,feed)

    def on_entry_fill(self,symbol,entry_order_id,fill_price,qty,notional_usd,stop_price,take_profit,filled_at):
        """Compatibility entry point: qty is the broker's cumulative entry fill."""
        with self._lock:
            with _transaction() as conn:
                row = conn.execute("SELECT qty FROM order_events WHERE order_id=?", (str(entry_order_id),)).fetchone()
            if row is None:
                raise LedgerMismatch("Entry order must be recorded before applying fills")
            requested = float(row["qty"] or qty)
            state = "filled" if abs(float(qty)-requested) <= EPSILON else "partially_filled"
            self.on_order_update({"timestamp":filled_at,"order":{"id":str(entry_order_id),
                "symbol":symbol,"side":"buy","qty":requested,"filled_qty":qty,
                "filled_avg_price":fill_price}}, status=state,notional_usd=notional_usd,
                stop_price=stop_price,take_profit=take_profit)
            return self.get(symbol)

    def on_exit_fill(self,symbol,exit_order_id,exit_price,qty,filled_at,reason="signal"):
        """Legacy direct call accepts an incremental execution; WS uses on_order_update.

        New callers must supply broker cumulative snapshots for replay safety.
        This compatibility method cannot deduplicate repeated increments without
        an execution identifier and is not used by the proposed WS integration.
        """
        with self._lock:
            with _transaction() as conn:
                progress=conn.execute("SELECT * FROM execution_progress WHERE order_id=?",(str(exit_order_id),)).fetchone()
                order=conn.execute("SELECT * FROM order_events WHERE order_id=?",(str(exit_order_id),)).fetchone()
            prior_qty=float(progress["cumulative_qty"]) if progress else 0.0
            prior_value=float(progress["cumulative_value"]) if progress else 0.0
            qty=_number(qty,"incremental fill quantity",positive=True)
            price=_number(exit_price,"incremental fill price",positive=True)
            cumulative=prior_qty+qty
            requested=float(order["qty"] or cumulative) if order else cumulative
            state="filled" if abs(cumulative-requested)<=EPSILON else "partially_filled"
            result=self.on_order_update({"timestamp":filled_at,"order":{"id":str(exit_order_id),
                "symbol":symbol,"side":"sell","qty":requested,"filled_qty":cumulative,
                "filled_avg_price":(prior_value+qty*price)/cumulative}},status=state)
            return result.closed_pnl
