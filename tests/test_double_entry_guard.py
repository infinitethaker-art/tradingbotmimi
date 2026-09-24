"""Broker exposure blocks duplicate entries without bypassing global limits."""
from alpaca.trading.requests import LimitOrderRequest
from tools.execution import order_manager


def test_skips_entry_when_broker_holds_position(broker,signal_intent,monkeypatch):
    monkeypatch.setenv('MAX_OPEN_POSITIONS','3')
    broker.positions['SPY']=(1,100)
    assert order_manager.submit_bracket_entry(broker,signal_intent) is None
    assert broker.submitted==[]


def test_skips_entry_when_broker_has_open_order(broker,signal_intent,monkeypatch):
    monkeypatch.setenv('MAX_OPEN_POSITIONS','3')
    broker.submit_order(LimitOrderRequest(symbol='SPY',qty=1,side='buy',time_in_force='day',limit_price=100,client_order_id='prior'))
    assert order_manager.submit_bracket_entry(broker,signal_intent) is None
    assert len(broker.submitted)==1


def test_submits_when_broker_flat(broker,signal_intent):
    assert order_manager.submit_bracket_entry(broker,signal_intent) is not None
    assert len(broker.submitted)==1


def test_open_order_for_other_symbol_does_not_block_when_global_capacity_available(broker,signal_intent,monkeypatch):
    monkeypatch.setenv('MAX_OPEN_POSITIONS','3')
    broker.positions['TSLA']=(1,100)
    broker.submit_order(LimitOrderRequest(symbol='NVDA',qty=1,side='buy',time_in_force='day',limit_price=100,client_order_id='prior'))
    assert order_manager.submit_bracket_entry(broker,signal_intent) is not None
    assert len(broker.submitted)==2