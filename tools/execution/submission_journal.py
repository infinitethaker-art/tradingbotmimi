"""Durable identities for broker submissions; this module never sends orders.

SUBMITTING is committed before the broker request. Once that boundary has been
crossed, recovery may only look up the same client ID; it must never send again.
Order rows start at zero executed quantity so the execution ledger can apply a
broker snapshot exactly once, including a fill received before the HTTP reply.
"""
from contextlib import contextmanager
import datetime
import json
from typing import Any, Mapping

from tools.reporting import trade_logger


class AmbiguousSubmission(RuntimeError):
    """Broker acceptance is uncertain; new entries must stop until reconciled."""


class SubmissionIdentityError(AmbiguousSubmission):
    """A broker response does not match its durable submission identity."""


_UTC = datetime.timezone.utc
UNRESOLVED = {"SUBMITTING", "AMBIGUOUS"}
TERMINAL_ORDERS = {"filled", "canceled", "cancelled", "expired", "rejected"}


def _now() -> str:
    return datetime.datetime.now(_UTC).isoformat()


def value(obj: Any, name: str, default=None):
    return obj.get(name, default) if isinstance(obj, Mapping) else getattr(obj, name, default)


def plain(obj: Any):
    """Make SDK models, enums, UUIDs and datetimes JSON-compatible."""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, Mapping):
        return {str(key): plain(item) for key, item in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [plain(item) for item in obj]
    if isinstance(obj, (datetime.datetime, datetime.date)):
        return obj.isoformat()
    if hasattr(obj, "model_dump"):
        return plain(obj.model_dump(mode="json"))
    if hasattr(obj, "value"):
        return plain(obj.value)
    if hasattr(obj, "__dict__"):
        return {key: plain(item) for key, item in vars(obj).items() if not key.startswith("_")}
    return str(obj)


def ensure_schema(conn) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS submission_journal (
        client_order_id TEXT PRIMARY KEY,
        broker_order_id TEXT UNIQUE,
        symbol TEXT NOT NULL,
        side TEXT NOT NULL,
        data_feed TEXT NOT NULL,
        entry_order_id TEXT,
        state TEXT NOT NULL,
        request_json TEXT NOT NULL,
        event_json TEXT NOT NULL,
        metadata_json TEXT NOT NULL,
        broker_status TEXT,
        snapshot_json TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        error TEXT
    )""")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(submission_journal)")}
    for name in ("broker_status", "snapshot_json"):
        if name not in columns:
            conn.execute(f"ALTER TABLE submission_journal ADD COLUMN {name} TEXT")


@contextmanager
def transaction(conn=None):
    if conn is not None:
        ensure_schema(conn)
        yield conn
        return
    connection = trade_logger._conn()
    try:
        ensure_schema(connection)
        connection.execute("BEGIN IMMEDIATE")
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def get(client_order_id: str, conn=None) -> dict | None:
    with transaction(conn) as connection:
        row = connection.execute("SELECT * FROM submission_journal WHERE client_order_id=?",
                                 (client_order_id,)).fetchone()
        return dict(row) if row else None


def prepare(client_order_id: str, request: dict, event: dict, *, metadata=None,
            entry_order_id: str | None = None) -> tuple[dict, bool]:
    """Commit provenance before submission. Repeated identities are immutable."""
    if event.get("data_feed") not in {"iex", "sip", "delayed_sip"}:
        raise ValueError("Submission journal requires a known data feed")
    request_json = json.dumps(plain(request), sort_keys=True, allow_nan=False)
    with transaction() as conn:
        existing = conn.execute("SELECT * FROM submission_journal WHERE client_order_id=?",
                                (client_order_id,)).fetchone()
        if existing:
            if (existing["request_json"] != request_json or existing["symbol"] != event["symbol"]
                    or existing["side"] != event["side"] or existing["data_feed"] != event["data_feed"]
                    or existing["entry_order_id"] != entry_order_id):
                raise SubmissionIdentityError("Client ID reused for a different request")
            return dict(existing), False
        if event.get("signal_event_id") and conn.execute(
                "SELECT 1 FROM signal_events WHERE event_id=?", (event["signal_event_id"],)
        ).fetchone() is None:
            raise ValueError("Signal must be persisted before its order is prepared")
        now = _now()
        conn.execute("""INSERT INTO submission_journal (
            client_order_id,symbol,side,data_feed,entry_order_id,state,request_json,
            event_json,metadata_json,created_at,updated_at)
            VALUES (?,?,?,?,?,'PREPARED',?,?,?,?,?)""",
            (client_order_id, event["symbol"], event["side"], event["data_feed"], entry_order_id,
             request_json, json.dumps(event, sort_keys=True, allow_nan=False),
             json.dumps(metadata or {}, sort_keys=True, allow_nan=False), now, now))
        return dict(conn.execute("SELECT * FROM submission_journal WHERE client_order_id=?",
                                 (client_order_id,)).fetchone()), True


def claim_dispatch(client_order_id: str) -> bool:
    """Only one process/thread can cross the submission boundary for an ID."""
    with transaction() as conn:
        cursor = conn.execute("""UPDATE submission_journal SET state='SUBMITTING',updated_at=?
            WHERE client_order_id=? AND state='PREPARED'""", (_now(), client_order_id))
        return cursor.rowcount == 1


def mark_ambiguous(client_order_id: str, error: str) -> None:
    with transaction() as conn:
        # A WS fill may already have acknowledged the order. Never erase that proof.
        conn.execute("""UPDATE submission_journal SET state='AMBIGUOUS',error=?,updated_at=?
            WHERE client_order_id=? AND state='SUBMITTING'""", (error, _now(), client_order_id))


def retire_prepared(client_order_id: str, reason: str) -> None:
    with transaction() as conn:
        conn.execute("""UPDATE submission_journal SET state='NOT_SENT',error=?,updated_at=?
            WHERE client_order_id=? AND state='PREPARED'""", (reason, _now(), client_order_id))


def resize_prepared_exit(client_order_id: str, qty: int) -> bool:
    """Use the post-cancellation broker remainder, before any submit can occur."""
    if isinstance(qty, bool) or not isinstance(qty, int) or qty <= 0:
        raise ValueError("Exit quantity must be a positive whole number")
    with transaction() as conn:
        row = conn.execute("SELECT * FROM submission_journal WHERE client_order_id=?", (client_order_id,)).fetchone()
        if row is None or row["state"] != "PREPARED" or row["side"] != "sell":
            return False
        request, event = json.loads(row["request_json"]), json.loads(row["event_json"])
        request["qty"], event["qty"] = qty, qty
        conn.execute("""UPDATE submission_journal SET request_json=?,event_json=?,updated_at=?
            WHERE client_order_id=?""", (json.dumps(request, sort_keys=True),
                                         json.dumps(event, sort_keys=True), _now(), client_order_id))
        return True


def rows(states: set[str] | None = None) -> list[dict]:
    with transaction() as conn:
        result = conn.execute("SELECT * FROM submission_journal ORDER BY created_at,client_order_id").fetchall()
        return [dict(row) for row in result if states is None or row["state"] in states]


def pending_entry_reservations() -> list[dict]:
    with transaction() as conn:
        rows = conn.execute("""SELECT j.* FROM submission_journal j
            LEFT JOIN order_events o ON o.order_id=j.broker_order_id
            WHERE j.side='buy' AND (j.state IN ('PREPARED','SUBMITTING','AMBIGUOUS')
                OR (j.state='ACKNOWLEDGED' AND COALESCE(o.status,'accepted')
                    NOT IN ('filled','canceled','cancelled','expired','rejected')))""").fetchall()
        return [dict(row) for row in rows]


def acknowledge(order: Any, conn=None) -> dict | None:
    """Register an exact journaled identity without pre-applying any executions."""
    payload = plain(order)
    cid = payload.get("client_order_id")
    oid = payload.get("id")
    if not isinstance(cid, str) or not cid or not isinstance(oid, str) or not oid:
        raise SubmissionIdentityError("Broker order lacks a durable client/order identity")
    with transaction(conn) as connection:
        saved = connection.execute("SELECT * FROM submission_journal WHERE client_order_id=?", (cid,)).fetchone()
        if saved is None:
            return None
        request = json.loads(saved["request_json"])
        if (payload.get("symbol") != saved["symbol"] or payload.get("side") != saved["side"]
                or str(payload.get("qty")) != str(request["qty"])):
            # SDK uses "2" while JSON requests use 2.0; compare quantities numerically.
            from decimal import Decimal, InvalidOperation
            try:
                qty_matches = Decimal(str(payload.get("qty"))) == Decimal(str(request["qty"]))
            except (InvalidOperation, ValueError, TypeError):
                qty_matches = False
            if payload.get("symbol") != saved["symbol"] or payload.get("side") != saved["side"] or not qty_matches:
                raise SubmissionIdentityError("Broker order symbol, side, or quantity does not match journal")
        if saved["broker_order_id"] not in (None, oid):
            raise SubmissionIdentityError("Broker changed the order ID for a journaled client ID")
        for name in ('type','time_in_force','order_class'):
            if name in request and payload.get(name) != request[name]:
                raise SubmissionIdentityError(f'Broker {name} does not match journal')
        if request.get('limit_price') is not None:
            from decimal import Decimal
            if Decimal(str(payload.get('limit_price'))) != Decimal(str(request['limit_price'])):
                raise SubmissionIdentityError('Broker limit price does not match journal')
        if saved["state"] == "NOT_SENT":
            raise SubmissionIdentityError("Broker reports an order whose request was never dispatched")
        event = json.loads(saved["event_json"])
        event.update(order_id=oid, filled_qty=0, partial_fill=0, status="accepted")
        event["submitted_at"] = payload.get("submitted_at") or event["submitted_at"]
        event["trading_date_et"] = trade_logger._trading_date_et(event["submitted_at"])
        columns = sorted(trade_logger._ORDER_REQUIRED | {"is_smoke_test", "trading_date_et"})
        event.setdefault("is_smoke_test", 0)
        connection.execute(
            f"INSERT OR IGNORE INTO order_events ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
            tuple(event[column] for column in columns))
        recorded = connection.execute("SELECT * FROM order_events WHERE order_id=?", (oid,)).fetchone()
        if (recorded["client_order_id"] != cid or recorded["symbol"] != saved["symbol"]
                or recorded["side"] != saved["side"] or recorded["data_feed"] != saved["data_feed"]):
            raise SubmissionIdentityError("Existing order row disagrees with journal identity")
        prior_status = saved["broker_status"]
        new_status = payload.get("status")
        if prior_status not in TERMINAL_ORDERS or new_status == "filled":
            broker_status = new_status
            snapshot_json = json.dumps(payload, sort_keys=True, allow_nan=False)
        else:
            broker_status = prior_status
            snapshot_json = saved["snapshot_json"]
        connection.execute("""UPDATE submission_journal SET broker_order_id=?,state='ACKNOWLEDGED',
            broker_status=?,snapshot_json=?,updated_at=?,error=NULL WHERE client_order_id=?""",
            (oid, broker_status, snapshot_json, _now(), cid))
        if event.get('signal_event_id'):
            connection.execute("UPDATE signal_events SET disposition='SUBMITTED',rejection_reason=NULL WHERE event_id=?",
                               (event['signal_event_id'],))
        return dict(recorded)
