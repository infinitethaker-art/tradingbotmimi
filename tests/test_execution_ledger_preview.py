"""Offline regression coverage for the integrated execution ledger."""
from concurrent.futures import ThreadPoolExecutor
import sqlite3

import pytest

from tools.execution.position_tracker import LedgerMismatch, PositionTracker
from tools.reporting import trade_logger

STAMP = "2026-09-08T14:00:00+00:00"


def register(oid="entry", side="buy", qty=10, status="accepted", filled=0):
    with trade_logger._conn() as conn:
        conn.execute("""INSERT INTO order_events(order_id,client_order_id,symbol,data_feed,
            side,order_type,qty,filled_qty,status,notional_usd,stop_price,submitted_at,trading_date_et)
            VALUES (?,?,'SPY','iex',?,'bracket',?,?,?,1000,98,?,'2026-09-08')""",
            (oid,"client-"+oid,side,qty,filled,status,STAMP))


def update(oid="entry",side="buy",qty=3,price=100,requested=10,timestamp=STAMP):
    return {"timestamp":timestamp,"order":{"id":oid,"symbol":"SPY","side":side,
            "qty":requested,"filled_qty":qty,"filled_avg_price":price,"submitted_at":STAMP}}


def rows(table):
    with trade_logger._conn() as conn:
        return [dict(row) for row in conn.execute(f"SELECT * FROM {table}")]


@pytest.fixture
def tracker():
    register()
    return PositionTracker()


def open_position(tracker):
    tracker.on_order_update(update(qty=10),status="filled",stop_price=98,take_profit=104)
    verify_children(tracker)


def verify_children(tracker):
    parent={"id":"entry","symbol":"SPY","side":"buy","order_class":"bracket",
            "legs":[{"id":"exit","symbol":"SPY","side":"sell","type":"limit"},
                    {"id":"child","symbol":"SPY","side":"sell","type":"stop_limit"}]}
    tracker.register_bracket_children(parent,STAMP)
    return parent


def test_partial_entry_is_real_exposure_with_feed(tracker):
    applied=tracker.on_order_update(update(),status="partially_filled",stop_price=98,take_profit=104)
    assert applied.delta_qty == 3
    assert tracker.get("SPY").qty == 3
    assert tracker.get("SPY").data_feed == "iex"
    assert tracker.open_count() == 1
    assert rows("positions")[0]["qty"] == 3


def test_cancellation_preserves_partial_quantity_price_and_fill_timestamp(tracker):
    tracker.on_order_update(update(),status="partially_filled")
    later="2026-09-08T14:01:00+00:00"
    tracker.on_order_update(update(timestamp=later),status="canceled")
    order=rows("order_events")[0]
    assert (order["status"],order["filled_qty"],order["actual_fill_price"]) == ("canceled",3,100)
    assert order["filled_at"] == STAMP
    assert tracker.get("SPY").qty == 3


def test_cumulative_exits_apply_only_the_new_shares_and_value(tracker):
    open_position(tracker)
    tracker.on_order_update(update("exit","sell",3,102),status="partially_filled")
    applied=tracker.on_order_update(update("exit","sell",5,101.8),status="partially_filled")
    assert applied.delta_qty == 2
    assert applied.delta_price == pytest.approx(101.5)
    assert tracker.get("SPY").qty == 5
    assert tracker.get("SPY").pnl_realized == pytest.approx(9)


def test_duplicate_exit_does_not_reduce_position_or_double_profit(tracker):
    open_position(tracker)
    event=update("exit","sell",3,102)
    tracker.on_order_update(event,status="partially_filled")
    applied=tracker.on_order_update(event,status="partially_filled")
    assert applied.delta_qty == 0
    assert tracker.get("SPY").qty == 7
    assert tracker.get("SPY").pnl_realized == 6


def test_restart_retains_quantity_pnl_and_cumulative_cursor(tracker):
    open_position(tracker)
    tracker.on_order_update(update("exit","sell",3,102),status="partially_filled")
    restored=PositionTracker()
    restored.load_from_db()
    assert restored.get("SPY").qty == 7
    assert restored.get("SPY").pnl_realized == 6
    restored.on_order_update(update("exit","sell",5,102),status="partially_filled")
    assert restored.get("SPY").qty == 5
    assert restored.get("SPY").pnl_realized == 10


def test_final_average_price_gives_full_realized_profit_and_child_audit(tracker):
    open_position(tracker)
    tracker.on_order_update(update("child","sell",3,102),status="partially_filled")
    applied=tracker.on_order_update(update("child","sell",10,102.7),status="filled")
    assert applied.closed_pnl == pytest.approx(27)
    assert tracker.get("SPY") is None
    assert rows("positions")[0]["pnl_realized"] == pytest.approx(27)
    child=next(row for row in rows("order_events") if row["order_id"]=="child")
    assert child["pnl_realized"] == pytest.approx(27)
    assert child["data_feed"] == "iex"
    assert child["side"] == "sell"


def test_multiple_exit_orders_accumulate_into_one_position(tracker):
    open_position(tracker)
    register("exit-one","sell",qty=3)
    register("exit-two","sell",qty=7)
    tracker.on_order_update(update("exit-one","sell",3,102,requested=3),status="filled")
    result=tracker.on_order_update(update("exit-two","sell",7,103,requested=7),status="filled")
    assert result.closed_pnl == 27
    assert sum(row["pnl_realized"] or 0 for row in rows("order_events")) == 27


def test_out_of_order_partial_after_final_does_not_reopen_position(tracker):
    open_position(tracker)
    tracker.on_order_update(update("exit","sell",10,103),status="filled")
    result=tracker.on_order_update(update("exit","sell",3,102),status="partially_filled")
    assert result.delta_qty == 0 and result.status == "filled"
    assert not tracker.has_open("SPY")
    assert rows("positions")[0]["pnl_realized"] == 30


def test_out_of_order_partial_after_cancel_does_not_reopen_order(tracker):
    tracker.on_order_update(update(qty=5),status="canceled")
    result=tracker.on_order_update(update(qty=3),status="partially_filled")
    assert result.status == "canceled" and result.delta_qty == 0
    assert tracker.get("SPY").qty == 5


def test_partial_entries_use_weighted_actual_cost(tracker):
    tracker.on_order_update(update(qty=3),status="partially_filled")
    tracker.on_order_update(update(qty=5,price=100.8),status="canceled")
    assert tracker.get("SPY").entry_price == pytest.approx(100.8)
    verify_children(tracker)
    result=tracker.on_order_update(update("exit","sell",5,103,requested=5),status="filled")
    assert result.closed_pnl == pytest.approx(11)


def test_sql_failure_rolls_back_order_position_cursor_and_memory(tracker):
    open_position(tracker)
    tracker.on_order_update(update("exit","sell",3,102),status="partially_filled")
    with trade_logger._conn() as conn:
        conn.execute("""CREATE TRIGGER reject_update BEFORE UPDATE ON order_events
            WHEN NEW.order_id='exit' AND NEW.filled_qty=5 BEGIN
            SELECT RAISE(ABORT,'simulated disk/database failure'); END""")
    with pytest.raises(sqlite3.IntegrityError,match="simulated"):
        tracker.on_order_update(update("exit","sell",5,102),status="partially_filled")
    assert tracker.get("SPY").qty == 7
    assert rows("positions")[0]["qty"] == 7
    assert next(row for row in rows("execution_progress") if row["order_id"]=="exit")["cumulative_qty"] == 3


def test_parallel_duplicate_deliveries_apply_once(tracker):
    open_position(tracker)
    event=update("exit","sell",3,102)
    with ThreadPoolExecutor(max_workers=4) as pool:
        applied=list(pool.map(lambda _: tracker.on_order_update(event,status="partially_filled"),range(12)))
    assert sum(item.delta_qty for item in applied)==3
    assert tracker.get("SPY").qty==7
    assert rows("positions")[0]["pnl_realized"]==6


@pytest.mark.parametrize("quantity,price", [(float("nan"),100),(3,float("inf")),(-1,100),(11,100),(3,0),(1e308,1e308)])
def test_invalid_fill_numbers_do_not_mutate_state(tracker,quantity,price):
    with pytest.raises(LedgerMismatch):
        tracker.on_order_update(update(qty=quantity,price=price),status="partially_filled")
    assert not rows("positions")
    assert not rows("execution_progress")


def test_oversell_fails_atomically(tracker):
    tracker.on_order_update(update(),status="canceled")
    verify_children(tracker)
    with pytest.raises(LedgerMismatch,match="exceeds"):
        tracker.on_order_update(update("exit","sell",4,102,requested=4),status="filled")
    assert tracker.get("SPY").qty==3
    assert len(rows("order_events"))==1


def test_same_quantity_price_correction_requires_reconciliation(tracker):
    tracker.on_order_update(update(),status="partially_filled")
    with pytest.raises(LedgerMismatch,match="correction"):
        tracker.on_order_update(update(price=101),status="partially_filled")
    assert tracker.get("SPY").entry_price==100


def test_unregistered_entry_and_identity_change_fail_atomically(tracker):
    with pytest.raises(LedgerMismatch,match="Unregistered"):
        tracker.on_order_update(update("unknown"),status="partially_filled")
    with pytest.raises(LedgerMismatch,match="identity"):
        tracker.on_order_update(update(side="sell"),status="partially_filled")
    assert not rows("positions")


def test_legacy_executed_row_requires_explicit_migration(tracker):
    with trade_logger._conn() as conn:
        conn.execute("UPDATE order_events SET filled_qty=3,actual_fill_price=100 WHERE order_id='entry'")
    with pytest.raises(LedgerMismatch,match="migration baseline"):
        tracker.on_order_update(update(),status="partially_filled")
    assert not rows("positions")


def test_public_position_snapshot_cannot_mutate_tracker_state(tracker):
    open_position(tracker)
    observed=tracker.get("SPY")
    observed.qty=999
    assert tracker.get("SPY").qty==10


def test_legacy_incremental_interface_accumulates_pnl(tracker):
    tracker.on_entry_fill("SPY","entry",100,10,1000,98,104,STAMP)
    register("exit","sell")
    tracker.on_exit_fill("SPY","exit",102,3,STAMP)
    assert tracker.on_exit_fill("SPY","exit",103,7,STAMP)==pytest.approx(27)


def test_unknown_same_symbol_sell_cannot_change_a_position(tracker):
    open_position(tracker)
    with pytest.raises(LedgerMismatch,match="verified bracket relationship"):
        tracker.on_order_update(update("unrelated","sell",3,102),status="partially_filled")
    assert tracker.get("SPY").qty==10
    assert len(rows("order_events"))==1


def test_child_relationship_is_persistent_and_cannot_be_reassigned(tracker):
    parent=verify_children(tracker)
    restored=PositionTracker()
    assert restored.register_bracket_children(parent,STAMP)=={"exit","child"}
    register("entry-two")
    parent["id"]="entry-two"
    with pytest.raises(LedgerMismatch,match="relationship changed"):
        restored.register_bracket_children(parent,STAMP)
    assert {row["parent_order_id"] for row in rows("bracket_relationships")}=={"entry"}


def test_invalid_leg_rolls_back_entire_parent_registration(tracker):
    parent={"id":"entry","symbol":"SPY","side":"buy","order_class":"bracket",
            "legs":[{"id":"valid","symbol":"SPY","side":"sell","type":"limit"},
                    {"id":"invalid","symbol":"SPY","side":"buy","type":"limit"}]}
    with pytest.raises(LedgerMismatch,match="child identity"):
        tracker.register_bracket_children(parent,STAMP)
    assert rows("bracket_relationships")==[]
