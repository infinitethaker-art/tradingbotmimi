import datetime
import queue
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scheduler.loop_b import LoopB
from tools.execution import order_manager, recovery, reconciler, submission_journal as journal
from tools.execution.position_tracker import PositionTracker, LedgerMismatch
from tools.reporting import trade_logger
from tools.risk.risk_checks import RiskState


def loop(broker):
    result=LoopB(RiskState(10000),PositionTracker(),queue.Queue())
    result._trading_client=broker
    return result


def test_round_trip_partial_exit_restart_time_exit_matches_broker_cash(broker,signal_intent):
    lb=loop(broker)
    lb._execute_entry(signal_intent)
    parent=broker.submitted[0]
    lb._handle_fill(broker.fill(parent,5,100))
    take_profit=parent+'-tp'
    partial=broker.fill(take_profit,2,102)
    lb._handle_partial_fill(partial)
    assert lb._position_tracker.get('SPY').qty==3
    restored=loop(broker)
    recovery.synchronize(broker,restored._position_tracker)
    assert reconciler.run(broker,send_alert=False).is_safe()
    assert restored._position_tracker.get('SPY').pnl_realized==4
    restored._execute_time_exit({'symbol':'SPY','signal_type':'EXIT_TIME'})
    restored._execute_time_exit({'symbol':'SPY','signal_type':'EXIT_TIME'})
    assert len(broker.submitted)==2
    exit_id=broker.submitted[-1]
    assert float(broker.orders[exit_id]['qty'])==3
    restored._handle_fill(broker.fill(exit_id,3,103))
    recovery.synchronize(broker,restored._position_tracker)
    assert reconciler.run(broker,send_alert=False).is_safe()
    assert not restored._position_tracker.has_open('SPY')
    assert broker.cash==10013
    with journal.transaction() as conn:
        position=conn.execute('SELECT * FROM positions').fetchone()
        assert position['pnl_realized']==13
        assert position['exit_price']==pytest.approx(102.6)
        assert conn.execute('SELECT SUM(pnl_realized) FROM order_events WHERE side=\'sell\'').fetchone()[0]==13
    restored._handle_partial_fill(partial)
    assert not restored._position_tracker.has_open('SPY')
    assert broker.cash==10013


def test_accepted_then_timeout_uses_same_broker_order_without_resubmission(broker,signal_intent):
    broker.drop_reply=True
    result=order_manager.submit_bracket_entry(broker,signal_intent)
    repeat=order_manager.submit_bracket_entry(broker,signal_intent)
    assert result[0]['order_id']==repeat[0]['order_id']
    assert len(broker.submitted)==1
    assert journal.rows()[0]['state']=='ACKNOWLEDGED'


def test_ambiguous_submission_survives_restart_and_replays_missed_fill(broker,signal_intent):
    broker.drop_reply=True
    broker.on_submit=lambda oid:(broker.fill(oid,5,100),setattr(broker,'hide_lookups',True))
    lb=loop(broker)
    lb._execute_entry(signal_intent)
    assert signal_intent['disposition']=='SUBMISSION_UNKNOWN'
    assert journal.rows()[0]['state']=='AMBIGUOUS'
    with pytest.raises(journal.AmbiguousSubmission):
        recovery.synchronize(broker,lb._position_tracker)
    assert len(broker.submitted)==1
    broker.hide_lookups=False
    restored=loop(broker)
    recovery.synchronize(broker,restored._position_tracker)
    assert len(broker.submitted)==1
    assert restored._position_tracker.get('SPY').qty==5
    assert reconciler.run(broker,send_alert=False).is_safe()
    with journal.transaction() as conn:
        assert conn.execute('SELECT disposition FROM signal_events').fetchone()[0]=='SUBMITTED'


def test_fill_queued_before_submit_reply_is_applied_once_after_registration(broker,signal_intent):
    lb=loop(broker)
    broker.on_submit=lambda oid:lb._queue_order_update(broker.fill(oid,5,100))
    lb._execute_entry(signal_intent)
    lb._drain_updates()
    assert lb._position_tracker.get('SPY').qty==5
    with journal.transaction() as conn:
        assert conn.execute('SELECT cumulative_qty FROM execution_progress WHERE side=\'buy\'').fetchone()[0]==5
    assert len(broker.submitted)==1


def test_alert_failure_after_acceptance_cannot_lose_order(broker,signal_intent,monkeypatch):
    monkeypatch.setattr(order_manager.tg,'alert_order_submitted',Mock(side_effect=RuntimeError('alert down')))
    result=order_manager.submit_bracket_entry(broker,signal_intent)
    assert result is not None
    assert journal.rows()[0]['state']=='ACKNOWLEDGED'
    assert len(broker.submitted)==1


def test_unconfirmed_leg_cancellation_never_submits_exit(broker,signal_intent):
    lb=loop(broker)
    lb._execute_entry(signal_intent)
    lb._handle_fill(broker.fill(broker.submitted[0],5,100))
    broker.cancel_pending=True
    lb._execute_time_exit({'symbol':'SPY','signal_type':'EXIT_TIME'})
    assert len(broker.submitted)==1
    assert order_manager.pending_exits()[0]['state']=='PREPARED'


def test_prepared_exit_recovers_after_crash_after_cancelling_protection(broker,signal_intent,monkeypatch):
    lb=loop(broker)
    lb._execute_entry(signal_intent)
    lb._handle_fill(broker.fill(broker.submitted[0],5,100))
    real=order_manager._dispatch
    monkeypatch.setattr(order_manager,'_dispatch',Mock(side_effect=RuntimeError('process died before claim')))
    with pytest.raises(RuntimeError):
        lb._execute_time_exit({'symbol':'SPY','signal_type':'EXIT_TIME'})
    assert order_manager.pending_exits()[0]['state']=='PREPARED'
    assert len(broker.submitted)==1
    monkeypatch.setattr(order_manager,'_dispatch',real)
    order_manager.resume_prepared_exits(broker,RiskState(10000))
    order_manager.resume_prepared_exits(broker,RiskState(10000))
    assert len(broker.submitted)==2


def test_partial_market_exit_cancel_retries_only_verified_remainder(broker,signal_intent):
    lb=loop(broker)
    lb._execute_entry(signal_intent)
    lb._handle_fill(broker.fill(broker.submitted[0],5,100))
    lb._execute_time_exit({'symbol':'SPY','signal_type':'EXIT_TIME'})
    first=broker.submitted[-1]
    partial=broker.fill(first,2,101)
    lb._handle_partial_fill(partial)
    broker.cancel_order_by_id(first)
    lb._handle_cancel(recovery.as_event(broker._snapshot(first)))
    lb._execute_time_exit({'symbol':'SPY','signal_type':'EXIT_TIME'})
    assert len(broker.submitted)==3
    second=broker.submitted[-1]
    assert float(broker.orders[second]['qty'])==3
    assert broker.orders[second]['client_order_id']!=broker.orders[first]['client_order_id']


def test_disconnect_during_manager_refresh_prevents_final_send(broker,signal_intent):
    guard=Mock(return_value=False)
    assert order_manager.submit_bracket_entry(broker,signal_intent,submission_guard=guard) is None
    assert broker.submitted==[]
    assert journal.rows()[0]['state']=='NOT_SENT'


def test_reconnect_worker_does_not_block_stream_and_requires_successful_reconcile(broker,monkeypatch):
    lb=loop(broker)
    lb._ws=SimpleNamespace(is_connected=lambda:True,stop=lambda:None)
    entered,release=threading.Event(),threading.Event()
    def reconcile():
        entered.set()
        assert release.wait(3)
        return reconciler.ReconcileResult(reconciler.ReconcileStatus.CLEAN,['verified'])
    monkeypatch.setattr(lb,'_reconcile_until_safe',reconcile)
    lb._recovery_thread=threading.Thread(target=lb._recovery_loop)
    lb._recovery_thread.start()
    try:
        lb._on_ws_ready()
        assert entered.wait(3)
        assert not lb.is_ready()
        release.set()
        assert lb._ready.wait(3)
        assert lb.is_ready()
        lb._on_ws_disconnect()
        assert not lb.is_ready()
    finally:
        release.set()
        lb.stop()
