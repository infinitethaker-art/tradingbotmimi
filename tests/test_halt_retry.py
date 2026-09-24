"""One alert per recovery episode, quiet backoff and interruptible shutdown."""
import queue
from unittest.mock import Mock
from types import SimpleNamespace
from scheduler import loop_b
from tools.execution import reconciler
from tools.execution.position_tracker import PositionTracker
from tools.risk.risk_checks import RiskState


def test_reconciler_suppresses_alert_when_send_alert_false(broker,monkeypatch):
    broker.positions['NVDA']=(1,100)
    alert=Mock()
    monkeypatch.setattr(reconciler.tg,'alert_reconciliation_mismatch',alert)
    assert not reconciler.run(broker,send_alert=False).is_safe()
    alert.assert_not_called()


def test_reconciler_sends_alert_by_default(broker,monkeypatch):
    broker.positions['NVDA']=(1,100)
    alert=Mock()
    monkeypatch.setattr(reconciler.tg,'alert_reconciliation_mismatch',alert)
    assert not reconciler.run(broker).is_safe()
    alert.assert_called_once()


def test_reconcile_until_safe_retries_then_proceeds_alerting_once(broker,monkeypatch):
    lb=loop_b.LoopB(RiskState(10000),PositionTracker(),queue.Queue())
    lb._trading_client=broker
    monkeypatch.setattr(loop_b,'RECONCILE_RETRY_BASE_SEC',0)
    monkeypatch.setattr(loop_b,'RECONCILE_RETRY_MAX_SEC',0)
    sequence=[reconciler.ReconcileResult(reconciler.ReconcileStatus.HALT,['mismatch']),
              reconciler.ReconcileResult(reconciler.ReconcileStatus.HALT,['mismatch']),
              reconciler.ReconcileResult(reconciler.ReconcileStatus.CLEAN,['ok'])]
    compare=Mock(side_effect=sequence)
    monkeypatch.setattr(reconciler,'run',compare)
    alert=Mock()
    monkeypatch.setattr(reconciler.tg,'alert_reconciliation_mismatch',alert)
    assert lb._reconcile_until_safe().is_safe()
    assert compare.call_count==3
    assert all(call.kwargs['send_alert'] is False for call in compare.call_args_list)
    alert.assert_called_once()


def test_reconcile_until_safe_returns_none_when_stopped(broker):
    lb=loop_b.LoopB(RiskState(10000),PositionTracker(),queue.Queue())
    lb._trading_client=broker
    lb._stop_event.set()
    assert lb._reconcile_until_safe() is None


def test_readiness_action_decisions():
    from scheduler.main import _readiness_action
    assert _readiness_action(True,True,False)=='proceed'
    assert _readiness_action(False,True,True)=='shutdown'
    assert _readiness_action(False,False,False)=='exit'
    assert _readiness_action(False,True,False)=='wait'