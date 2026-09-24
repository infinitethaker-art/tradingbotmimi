import json
import threading
from unittest.mock import Mock

import pytest
from tools.execution import ws_client


class Socket:
    def __init__(self):
        self.messages=[]
        self.closed=threading.Event()
    def send(self,message):
        self.messages.append(json.loads(message))
    def close(self,**kwargs):
        self.closed.set()


@pytest.fixture
def transport(tmp_path,monkeypatch):
    monkeypatch.setattr(ws_client,'_HEARTBEAT_PATH',str(tmp_path/'heartbeat.txt'))
    return Socket()


def message(ws,socket,stream,data):
    ws._on_message(socket,json.dumps({'stream':stream,'data':data}))


def connect(ws,socket):
    ws._ws=socket
    ws._on_open(socket)
    message(ws,socket,'authorization',{'status':'authorized'})
    message(ws,socket,'listening',{'streams':['trade_updates']})


def test_readiness_requires_authentication_and_trade_subscription(transport):
    ready=Mock()
    ws=ws_client.AlpacaWSClient(on_ready=ready)
    ws._ws=transport
    ws._on_open(transport)
    assert not ws.is_connected()
    message(ws,transport,'authorization',{'status':'authorized'})
    assert not ws.is_connected()
    message(ws,transport,'listening',{'streams':['trade_updates']})
    assert ws.is_connected()
    ready.assert_called_once()
    assert transport.messages[-1]=={'action':'listen','data':{'streams':['trade_updates']}}


@pytest.mark.parametrize('authenticated,streams',[(False,['trade_updates']),(True,[]),(True,['quotes'])])
def test_incomplete_handshake_cannot_enable_entries(transport,authenticated,streams):
    fault=Mock()
    ws=ws_client.AlpacaWSClient(on_fault=fault)
    ws._ws=transport
    ws._authenticated=authenticated
    message(ws,transport,'listening',{'streams':streams})
    assert not ws.is_connected()
    assert transport.closed.is_set()
    fault.assert_called_once_with('WS_SUBSCRIPTION_NOT_CONFIRMED')


@pytest.mark.parametrize('event',['fill','partial_fill','canceled','rejected','expired','pending_cancel','new'])
def test_generic_callback_preserves_cumulative_snapshot_and_does_not_double_dispatch(transport,event):
    generic,legacy=Mock(),Mock()
    ws=ws_client.AlpacaWSClient(on_order_update=generic,on_fill=legacy,on_cancel=legacy,on_reject=legacy)
    connect(ws,transport)
    data={'event':event,'timestamp':'2026-09-08T14:00:00Z','order':{'id':'order','filled_qty':'3','filled_avg_price':'100'}}
    message(ws,transport,'trade_updates',data)
    generic.assert_called_once_with(data)
    legacy.assert_not_called()


def test_callback_failure_stops_transport_and_clears_readiness(transport):
    fault,disconnect=Mock(),Mock()
    ws=ws_client.AlpacaWSClient(on_order_update=Mock(side_effect=RuntimeError('ledger failed')),
        on_fault=fault,on_disconnect=disconnect)
    connect(ws,transport)
    message(ws,transport,'trade_updates',{'event':'fill','order':{'id':'order'}})
    assert not ws.is_connected() and transport.closed.is_set()
    fault.assert_called_once_with('WS_ORDER_CALLBACK_FAILED')
    disconnect.assert_called_once()
    message(ws,transport,'listening',{'streams':['trade_updates']})
    assert not ws.is_connected()


@pytest.mark.parametrize('event',['trade_bust','trade_correct','invented'])
def test_unsupported_corrections_are_quarantined(transport,event):
    fault=Mock()
    generic=Mock()
    ws=ws_client.AlpacaWSClient(on_order_update=generic,on_fault=fault)
    connect(ws,transport)
    message(ws,transport,'trade_updates',{'event':event,'order':{'id':'order'}})
    generic.assert_not_called()
    assert not ws.is_connected()
    fault.assert_called_once_with('WS_UNSUPPORTED_ORDER_EVENT')


def test_disconnect_notifies_once_and_stale_socket_cannot_restore_readiness(transport):
    disconnect=Mock()
    ws=ws_client.AlpacaWSClient(on_disconnect=disconnect)
    connect(ws,transport)
    ws._on_close(transport,1006,'lost')
    ws._on_close(transport,1006,'duplicate')
    disconnect.assert_called_once()
    newer=Socket()
    ws._ws=newer
    message(ws,transport,'authorization',{'status':'authorized'})
    message(ws,transport,'listening',{'streams':['trade_updates']})
    assert not ws.is_connected() and not ws._authenticated


def test_stop_joins_active_transport_and_heartbeat(tmp_path,monkeypatch):
    monkeypatch.setattr(ws_client,'_HEARTBEAT_PATH',str(tmp_path/'heartbeat.txt'))
    ready=threading.Event()
    class ActiveSocket(Socket):
        def __init__(self,url,**callbacks):
            super().__init__()
            self.callbacks=callbacks
            assert url=='wss://paper-api.alpaca.markets/stream'
        def run_forever(self,**kwargs):
            self.callbacks['on_open'](self)
            self.callbacks['on_message'](self,json.dumps({'stream':'authorization','data':{'status':'authorized'}}))
            self.callbacks['on_message'](self,json.dumps({'stream':'listening','data':{'streams':['trade_updates']}}))
            assert self.closed.wait(3)
            self.callbacks['on_close'](self,1000,'stopped')
    monkeypatch.setattr(ws_client.websocket,'WebSocketApp',ActiveSocket)
    ws=ws_client.AlpacaWSClient(on_ready=ready.set)
    runner=threading.Thread(target=ws.run)
    runner.start()
    try:
        assert ready.wait(3)
        assert ws.is_connected()
    finally:
        ws.stop()
        runner.join(timeout=3)
    assert not runner.is_alive()
    assert not ws._heartbeat_thread.is_alive()
    assert not ws.is_connected()


def test_stop_interrupts_reconnect_backoff(transport,monkeypatch):
    lost=threading.Event()
    class DroppedSocket(Socket):
        def __init__(self,url,**callbacks):
            super().__init__()
        def run_forever(self,**kwargs):
            lost.set()
    monkeypatch.setattr(ws_client.websocket,'WebSocketApp',DroppedSocket)
    ws=ws_client.AlpacaWSClient()
    runner=threading.Thread(target=ws.run)
    runner.start()
    try:
        assert lost.wait(3)
    finally:
        ws.stop()
        runner.join(timeout=3)
    assert not runner.is_alive()


def test_brief_authenticated_connection_does_not_reset_reconnect_backoff(transport):
    ws=ws_client.AlpacaWSClient()
    ws._attempt=4
    connect(ws,transport)
    ws._on_close(transport,1006,'dropped immediately')
    assert ws._attempt==4
