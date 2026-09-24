"""Replay verified broker snapshots after startup, reconnect, or missed updates.

All broker operations here are reads. Unknown orders and ambiguous historical
ownership halt recovery; they are never invented or silently closed.
"""
import datetime
import json

from alpaca.trading.requests import GetOrderByIdRequest
from tools.execution.position_tracker import LedgerMismatch, _number, _stamp, _value, _transaction, TERMINAL
from tools.reporting import trade_logger

UTC = datetime.timezone.utc


def snapshot(value):
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return {key:snapshot(item) for key,item in value.items()}
    if isinstance(value, (list, tuple)):
        return [snapshot(item) for item in value]
    if isinstance(value, datetime.datetime):
        return value.isoformat()
    if hasattr(value, "value"):
        return value.value
    if hasattr(value, "__dict__"):
        return snapshot(vars(value))
    return value


def as_event(order):
    stamp = order.get("updated_at") or order.get("filled_at") or order.get("submitted_at")
    if not stamp:
        if _number(order.get("filled_qty", 0), "broker fill quantity"):
            raise LedgerMismatch("Executed order has no attributable broker timestamp")
        stamp = datetime.datetime.now(UTC).isoformat()
    return {"timestamp":_stamp(stamp),"order":order}


def fetch_order(client, order_id):
    order = snapshot(client.get_order_by_id(str(order_id), filter=GetOrderByIdRequest(nested=True)))
    if not isinstance(order, dict) or str(order.get("id")) != str(order_id):
        raise LedgerMismatch("Broker returned a different order identity")
    return order


def protection(parent):
    stop = target = None
    for leg in parent.get("legs") or []:
        if _value(leg.get("type")) in {"stop","stop_limit"}:
            stop = leg.get("stop_price")
        elif _value(leg.get("type")) == "limit":
            target = leg.get("limit_price")
    return {"stop_price":stop,"take_profit":target}


def _legacy_baseline(tracker, parent, broker_positions):
    """Migrate only a provable, single bracket-owned legacy position.

    Complete entry/child snapshots reconstruct both holdings and realized PnL.
    A standalone historical exit without parent provenance needs manual review.
    The audit retains broker evidence and the pre-migration database position.
    """
    oid = str(parent["id"])
    with tracker._lock:
        with _transaction() as conn:
            entry = conn.execute("SELECT * FROM order_events WHERE order_id=?", (oid,)).fetchone()
            cursor = conn.execute("SELECT 1 FROM execution_progress WHERE order_id=?", (oid,)).fetchone()
            if entry is None or cursor or not float(entry["filled_qty"] or 0):
                return
            rows = conn.execute("SELECT * FROM positions WHERE entry_order_id=? AND status='open'", (oid,)).fetchall()
            if len(rows)>1:
                raise LedgerMismatch("Legacy executed order has ambiguous position records")
            old = rows[0] if rows else None
            if old is None and conn.execute('SELECT 1 FROM positions WHERE entry_order_id=?',(oid,)).fetchone():
                raise LedgerMismatch('Legacy closed position requires a separate historical audit')
            if (_value(parent.get("side")) != "buy" or parent.get("symbol") != entry["symbol"]
                    or _value(parent.get("order_class")) != "bracket"):
                raise LedgerMismatch("Legacy entry is not a verified bracket")
            legs = parent.get("legs") or []
            ids = {str(leg["id"]) for leg in legs}
            # Bracket relationships have already been verified by the tracker.
            linked = {r[0] for r in conn.execute("SELECT child_order_id FROM bracket_relationships WHERE parent_order_id=?",(oid,))}
            if not ids.issubset(linked):
                raise LedgerMismatch("Legacy child provenance is incomplete")
            other_exits = conn.execute("SELECT order_id,submitted_at FROM order_events WHERE symbol=? AND side='sell'", (entry["symbol"],)).fetchall()
            opened = datetime.datetime.fromisoformat(_stamp(old['opened_at'] if old is not None else entry['submitted_at']))
            for row in other_exits:
                if row["order_id"] in ids:
                    continue
                if not row["submitted_at"] or datetime.datetime.fromisoformat(_stamp(row["submitted_at"])) >= opened:
                    raise LedgerMismatch("Legacy standalone exit lacks verified parent provenance")
            quantity = _number(parent["filled_qty"],"legacy entry quantity",positive=True)
            price = _number(parent["filled_avg_price"],"legacy entry price",positive=True)
            sold = value = 0.0
            for leg in legs:
                q = _number(leg.get("filled_qty",0),"legacy exit quantity")
                sold += q
                if q:
                    value += q*_number(leg.get("filled_avg_price"),"legacy exit price",positive=True)
            remaining = quantity-sold
            if remaining < -1e-8:
                raise LedgerMismatch("Legacy bracket sold more than its entry")
            broker = broker_positions.get(entry["symbol"])
            actual = _number(broker.qty,"broker quantity") if broker is not None else 0.0
            if abs(actual-remaining)>1e-8:
                raise LedgerMismatch("Legacy broker quantity cannot be explained by verified fills")
            if broker is not None and abs(_number(broker.avg_entry_price,"broker cost basis",positive=True)-price)>1e-4:
                raise LedgerMismatch("Legacy broker cost basis differs from verified entry")
            feed = entry["data_feed"]
            if feed not in {"iex","sip","delayed_sip"}:
                raise LedgerMismatch("Legacy entry lacks feed attribution")
            stamp = datetime.datetime.now(UTC).isoformat()
            evidence = json.dumps({"parent":parent,"prior_position":dict(old) if old is not None else None},sort_keys=True)
            conn.execute("""CREATE TABLE IF NOT EXISTS ledger_migrations (
                entry_order_id TEXT PRIMARY KEY,data_feed TEXT NOT NULL,verified_at TEXT NOT NULL,evidence_json TEXT NOT NULL)""")
            conn.execute("INSERT INTO ledger_migrations VALUES (?,?,?,?)",(oid,feed,stamp,evidence))
            pnl = value-price*sold
            closed = remaining <= 1e-8
            last_exit = max((as_event(leg)["timestamp"] for leg in legs if float(leg.get("filled_qty") or 0)),default=None)
            prices = protection(parent)
            if old is None:
                conn.execute("""INSERT INTO positions(symbol,entry_order_id,entry_price,qty,notional_usd,
                    stop_price,take_profit,opened_at,status,data_feed) VALUES (?,?,?,?,?,?,?,?,'open',?)""",
                    (entry['symbol'],oid,price,quantity,entry['notional_usd'] or quantity*price,
                     prices['stop_price'],prices['take_profit'],opened.isoformat(),feed))
                old=conn.execute("SELECT * FROM positions WHERE entry_order_id=? AND status='open'",(oid,)).fetchone()
            conn.execute("""UPDATE positions SET qty=?,entry_price=?,pnl_realized=?,status=?,closed_at=?,
                exit_price=?,closed_qty=?,closed_value=?,data_feed=?,stop_price=COALESCE(?,stop_price),
                take_profit=COALESCE(?,take_profit) WHERE id=?""",
                (max(0,remaining),price,pnl,"closed" if closed else "open",last_exit if closed else None,
                 value/sold if closed and sold else None,sold,value,feed,prices["stop_price"],prices["take_profit"],old["id"]))
            for order in [parent,*legs]:
                item_id = str(order["id"])
                q = _number(order.get("filled_qty",0),"legacy cumulative quantity")
                avg = _number(order["filled_avg_price"],"legacy average",positive=True) if q else None
                item_stamp = as_event(order)["timestamp"]
                side = _value(order["side"])
                conn.execute("""INSERT OR IGNORE INTO order_events(order_id,client_order_id,signal_event_id,
                    symbol,data_feed,side,order_type,qty,filled_qty,status,submitted_at,trading_date_et,is_smoke_test)
                    VALUES (?,?,?,?,?,?,?,?,0,'accepted',?,?,?)""",
                    (item_id,str(order.get("client_order_id") or item_id),entry["signal_event_id"],entry["symbol"],feed,side,
                     _value(order.get("type") or "bracket"),float(order["qty"]),order.get("submitted_at") or item_stamp,
                     trade_logger._trading_date_et(item_stamp),int(entry["is_smoke_test"] or 0)))
                conn.execute("""UPDATE order_events SET filled_qty=?,actual_fill_price=?,filled_at=?,status=?,
                    pnl_realized=? WHERE order_id=?""",(q,avg,item_stamp if q else None,_value(order["status"]),
                    q*(avg-price) if side=="sell" and q else (0 if side=="sell" else None),item_id))
                conn.execute("INSERT INTO execution_progress VALUES (?,?,?,?,?,?,?)",
                    (item_id,entry["symbol"],side,feed,q,q*avg if q else 0,item_stamp))
            positions = tracker._reload(conn)
        tracker._positions = positions


def synchronize(client, tracker):
    """Resolve durable submissions and replay current snapshots of owned orders."""
    from tools.execution import order_manager
    recovered = order_manager.recover_pending(client)
    with _transaction() as conn:
        rows = [dict(row) for row in conn.execute("SELECT * FROM order_events")]
        held = {row[0] for row in conn.execute("SELECT entry_order_id FROM positions WHERE status='open'")}
    pending = {str(row["order_id"]) for row in rows if _value(row["status"]) not in TERMINAL}
    wanted = pending | held | {str(order["id"]) for order in recovered}
    snapshots = {oid:fetch_order(client,oid) for oid in wanted}
    # Fetch filled legacy entries whose old partial-fill handler never created a
    # position. Terminal closed histories remain outside automatic migration.
    with _transaction() as conn:
        missing = conn.execute("""SELECT o.order_id FROM order_events o
            LEFT JOIN execution_progress x ON x.order_id=o.order_id
            WHERE o.side='buy' AND COALESCE(o.filled_qty,0)>0 AND x.order_id IS NULL
              AND NOT EXISTS (SELECT 1 FROM positions p WHERE p.entry_order_id=o.order_id)""").fetchall()
    for row in missing:
        snapshots.setdefault(str(row[0]),fetch_order(client,str(row[0])))
    broker_positions = {position.symbol:position for position in client.get_all_positions()}
    for parent in list(snapshots.values()):
        if _value(parent.get("side"))=="buy" and _value(parent.get("order_class"))=="bracket":
            tracker.register_bracket_children(parent,datetime.datetime.now(UTC).isoformat())
            _legacy_baseline(tracker,parent,broker_positions)
            for leg in parent.get("legs") or []:
                snapshots.setdefault(str(leg["id"]),leg)
    # Entry snapshots precede their dependent exits. The long-only bot permits
    # one entry per symbol; ambiguous interleaved legacy ownership is refused.
    ordered = sorted(snapshots.values(),key=lambda o:(_value(o["side"])!="buy",as_event(o)["timestamp"],str(o["id"])))
    for order in ordered:
        tracker.on_order_update(as_event(order),status=_value(order["status"]),**protection(order))
    tracker.load_from_db()
    return len(ordered)


def ensure_registered(client, tracker, order):
    """Resolve only an exact journal identity or exact broker bracket child ID."""
    oid = str(order.get("id") or "")
    with _transaction() as conn:
        if conn.execute("SELECT 1 FROM order_events WHERE order_id=?",(oid,)).fetchone():
            return
    from tools.execution import order_manager
    if order_manager.adopt_update(order) is not None:
        return
    with _transaction() as conn:
        linked = conn.execute("SELECT 1 FROM bracket_relationships WHERE child_order_id=?",(oid,)).fetchone()
        parents = {str(row[0]) for row in conn.execute("SELECT entry_order_id FROM positions WHERE symbol=? AND status='open'",(order.get("symbol"),))}
        parents.update(str(row[0]) for row in conn.execute("SELECT order_id FROM order_events WHERE symbol=? AND side='buy' AND status NOT IN ('filled','canceled','rejected','expired','replaced')",(order.get("symbol"),)))
    if linked:
        return
    for parent_id in parents:
        parent = fetch_order(client,parent_id)
        child_ids = tracker.register_bracket_children(parent,datetime.datetime.now(UTC).isoformat())
        if oid in child_ids:
            return
    raise LedgerMismatch("Unknown broker order has no verified submission or parent identity")
