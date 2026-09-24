from types import SimpleNamespace
from unittest.mock import Mock
import uuid

import pytest

from tools.execution import reconciler
from tools.reporting import trade_logger


def order(oid,symbol="SPY",side="buy",status="accepted",kind="limit",legs=None):
    return SimpleNamespace(id=oid,symbol=symbol,side=side,status=status,type=kind,
                           filled_qty="0",qty="10",legs=legs,order_class="bracket")


def register(oid="entry",side="buy",status="accepted",qty=0):
    with trade_logger._conn() as conn:
        conn.execute("INSERT INTO order_events(order_id,client_order_id,symbol,data_feed,side,status,filled_qty) "
                     "VALUES (?,?,'SPY','iex',?,?,?)",(str(oid),str(oid),side,status,qty))


def position():
    register(status="filled",qty=10)
    with trade_logger._conn() as conn:
        conn.execute("INSERT INTO positions(symbol,entry_order_id,qty,entry_price,status) "
                     "VALUES ('SPY','entry',10,100,'open')")


@pytest.fixture
def client():
    result=Mock()
    result.get_all_positions.return_value=[]
    result.get_orders.return_value=[]
    return result


def test_empty_broker_and_ledger_are_clean(client):
    assert reconciler.run(client).is_safe()


def test_uuid_sdk_identity_matches_string_database_key(client):
    oid=uuid.UUID("7ab2e0ca-e26d-444b-80e9-afcb59f37a01")
    register(oid)
    client.get_orders.return_value=[order(oid)]
    assert reconciler.run(client).status==reconciler.ReconcileStatus.CLEAN


def test_only_verified_parent_legs_are_accepted(client):
    position()
    client.get_all_positions.return_value=[SimpleNamespace(symbol="SPY",qty=10,avg_entry_price=100)]
    legs=[order("tp",side="sell"),order("sl",side="sell",kind="stop_limit")]
    client.get_orders.return_value=legs
    client.get_order_by_id.return_value=order("entry",status="filled",legs=legs)
    result=reconciler.run(client)
    assert result.is_safe(), result.messages
    assert client.get_order_by_id.call_args.args[0]=="entry"
    assert client.get_order_by_id.call_args.kwargs["filter"].nested is True


@pytest.mark.parametrize("side",["buy","sell"])
def test_same_symbol_is_insufficient_proof_of_an_order_relationship(client,side):
    position()
    client.get_all_positions.return_value=[SimpleNamespace(symbol="SPY",qty=10,avg_entry_price=100)]
    client.get_orders.return_value=[order("unknown",side=side)]
    client.get_order_by_id.return_value=order("entry",status="filled",legs=[])
    result=reconciler.run(client)
    assert not result.is_safe()
    assert any("Orphan" in problem for problem in result.messages)


def test_quantity_mismatch_retry_does_not_send_alert(client,monkeypatch):
    position()
    client.get_all_positions.return_value=[SimpleNamespace(symbol="SPY",qty=9,avg_entry_price=100)]
    notify=Mock()
    monkeypatch.setattr(reconciler.tg,"alert_reconciliation_mismatch",notify)
    result=reconciler.run(client,send_alert=False)
    assert not result.is_safe()
    assert any("qty mismatch" in problem for problem in result.messages)
    notify.assert_not_called()


def test_stale_position_requires_verified_exit_instead_of_unexplained_close(client):
    position()
    result=reconciler.run(client,send_alert=False)
    assert not result.is_safe()
    with trade_logger._conn() as conn:
        row=conn.execute("SELECT status,pnl_realized FROM positions").fetchone()
    assert tuple(row)==("open",None)


def test_missing_pending_order_cannot_silently_pass(client):
    register()
    result=reconciler.run(client,send_alert=False)
    assert not result.is_safe()
    assert any("Pending ledger order" in problem for problem in result.messages)


def test_changed_cost_basis_requires_reconciliation(client):
    position()
    client.get_all_positions.return_value=[SimpleNamespace(symbol="SPY",qty=10,avg_entry_price=101)]
    result=reconciler.run(client,send_alert=False)
    assert any("cost basis mismatch" in problem for problem in result.messages)


def test_full_snapshot_limit_cannot_be_treated_as_complete(client):
    client.get_orders.return_value=[order(f"o-{n}") for n in range(500)]
    result=reconciler.run(client,send_alert=False)
    assert any("truncated" in problem for problem in result.messages)


def test_nested_terminal_parent_is_not_mistaken_for_working_entry(client):
    position()
    client.get_all_positions.return_value=[SimpleNamespace(symbol="SPY",qty=10,avg_entry_price=100)]
    legs=[order("tp",side="sell"),order("sl",side="sell",kind="stop_limit")]
    parent=order("entry",status="filled",legs=legs)
    client.get_orders.return_value=[parent]
    client.get_order_by_id.return_value=parent
    result=reconciler.run(client,send_alert=False)
    assert result.is_safe(),result.messages


def test_unapplied_partial_execution_is_not_clean(client):
    register()
    current=order("entry")
    current.filled_qty="3"
    client.get_orders.return_value=[current]
    result=reconciler.run(client,send_alert=False)
    assert any("Missing execution progress" in problem for problem in result.messages)


def test_unprotected_holding_is_not_clean_even_with_matching_quantity(client):
    position()
    client.get_all_positions.return_value=[SimpleNamespace(symbol="SPY",qty=10,avg_entry_price=100)]
    result=reconciler.run(client,send_alert=False)
    assert any("lacks verified protection" in problem for problem in result.messages)


def test_partial_child_requires_execution_replay_even_if_quantity_matches(client):
    position()
    client.get_all_positions.return_value=[SimpleNamespace(symbol="SPY",qty=10,avg_entry_price=100)]
    child=order("tp",side="sell")
    child.filled_qty="3"
    client.get_orders.return_value=[child]
    client.get_order_by_id.return_value=order("entry",status="filled",legs=[child])
    result=reconciler.run(client,send_alert=False)
    assert any("Missing execution progress for child" in problem for problem in result.messages)


def test_recorded_pending_market_exit_can_cover_a_holding(client):
    position()
    register("exit",side="sell")
    client.get_all_positions.return_value=[SimpleNamespace(symbol="SPY",qty=10,avg_entry_price=100)]
    client.get_orders.return_value=[order("exit",side="sell",kind="market")]
    result=reconciler.run(client,send_alert=False)
    assert result.is_safe(),result.messages


@pytest.mark.parametrize("field,value",[("qty","9"),("status","pending_cancel")])
def test_insufficient_or_canceling_protection_is_not_clean(client,field,value):
    position()
    client.get_all_positions.return_value=[SimpleNamespace(symbol="SPY",qty=10,avg_entry_price=100)]
    legs=[order("tp",side="sell"),order("sl",side="sell",kind="stop_limit")]
    setattr(legs[1],field,value)
    client.get_orders.return_value=legs
    client.get_order_by_id.return_value=order("entry",status="filled",legs=legs)
    result=reconciler.run(client,send_alert=False)
    assert any("lacks verified protection" in problem for problem in result.messages)
