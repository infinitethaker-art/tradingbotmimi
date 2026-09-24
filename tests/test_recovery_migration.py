import json
import pytest

from tools.execution import order_manager, recovery, reconciler, submission_journal as journal
from tools.execution.position_tracker import PositionTracker, LedgerMismatch


def legacy_entry(broker,signal_intent,quantity=5,create_position=True):
    result=order_manager.submit_bracket_entry(broker,signal_intent)
    oid=result[0]['order_id']
    broker.fill(oid,quantity,100)
    tracker=PositionTracker()
    with journal.transaction() as conn:
        conn.execute("UPDATE order_events SET filled_qty=?,actual_fill_price=100,status=? WHERE order_id=?",
                     (quantity,'filled' if quantity==5 else 'partially_filled',oid))
        if create_position:
            conn.execute("INSERT INTO positions(symbol,entry_order_id,entry_price,qty,notional_usd,stop_price,take_profit,opened_at,status) VALUES ('SPY',?,100,?,500,98,104,?,'open')",
                         (oid,quantity,broker.orders[oid]['submitted_at']))
    return tracker,oid


def test_legacy_partial_exit_reconstructs_quantity_pnl_and_records_evidence(broker,signal_intent):
    tracker,oid=legacy_entry(broker,signal_intent)
    broker.fill(oid+'-tp',2,102)
    recovery.synchronize(broker,tracker)
    assert tracker.get('SPY').qty==3
    assert tracker.get('SPY').pnl_realized==4
    assert reconciler.run(broker,send_alert=False).is_safe()
    recovery.synchronize(broker,tracker)
    assert tracker.get('SPY').qty==3
    with journal.transaction() as conn:
        row=conn.execute('SELECT * FROM ledger_migrations').fetchone()
        assert row['data_feed']=='iex'
        assert json.loads(row['evidence_json'])['prior_position']['qty']==5
        assert conn.execute('SELECT COUNT(*) FROM ledger_migrations').fetchone()[0]==1


def test_verified_full_bracket_exit_can_close_legacy_position_with_explained_profit(broker,signal_intent):
    tracker,oid=legacy_entry(broker,signal_intent)
    broker.fill(oid+'-tp',5,103)
    recovery.synchronize(broker,tracker)
    assert not tracker.has_open('SPY')
    with journal.transaction() as conn:
        row=conn.execute('SELECT status,pnl_realized,qty FROM positions').fetchone()
        assert tuple(row)==('closed',15,0)
    assert reconciler.run(broker,send_alert=False).is_safe()


def test_legacy_partial_buy_without_position_can_be_recovered_from_verified_fills(broker,signal_intent):
    tracker,oid=legacy_entry(broker,signal_intent,quantity=3,create_position=False)
    recovery.synchronize(broker,tracker)
    assert tracker.get('SPY').qty==3
    assert tracker.get('SPY').entry_price==100
    # An uncompleted bracket may lack full protection: comparison stays halted.
    assert not reconciler.run(broker,send_alert=False).is_safe()


def test_unexplained_legacy_holdings_are_never_rewritten(broker,signal_intent):
    tracker,oid=legacy_entry(broker,signal_intent)
    broker.positions['SPY']=(4,100)
    with pytest.raises(LedgerMismatch,match='cannot be explained'):
        recovery.synchronize(broker,tracker)
    with journal.transaction() as conn:
        assert conn.execute('SELECT qty FROM positions').fetchone()[0]==5
        assert conn.execute('SELECT COUNT(*) FROM execution_progress').fetchone()[0]==0


def test_unattributed_old_market_exit_blocks_automatic_migration(broker,signal_intent):
    tracker,oid=legacy_entry(broker,signal_intent)
    with journal.transaction() as conn:
        conn.execute("INSERT INTO order_events(order_id,client_order_id,symbol,data_feed,side,status,submitted_at) VALUES ('manual','manual','SPY','iex','sell','filled',?)",(broker.orders[oid]['submitted_at'],))
    with pytest.raises(LedgerMismatch,match='standalone exit'):
        recovery.synchronize(broker,tracker)
