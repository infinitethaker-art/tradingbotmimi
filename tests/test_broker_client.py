from unittest.mock import Mock
import pytest
import requests
from alpaca.common.exceptions import APIError
from tools.execution.client import paper_client, BrokerHTTPAdapter


def test_broker_client_is_paper_and_disables_automatic_post_retry(monkeypatch):
    client=paper_client()
    assert str(getattr(client._base_url,'value',client._base_url))=='https://paper-api.alpaca.markets'
    response=requests.Response()
    response.status_code=503
    response._content=b'{"message":"simulated upstream failure","code":503}'
    send=Mock(return_value=response)
    monkeypatch.setattr(client._session,'request',send)
    with pytest.raises(APIError):
        client.post('/offline-test',data={})
    assert send.call_count==1


def test_broker_network_adapter_supplies_finite_connect_and_read_timeouts(monkeypatch):
    send=Mock(return_value=None)
    monkeypatch.setattr(requests.adapters.HTTPAdapter,'send',send)
    adapter=BrokerHTTPAdapter()
    adapter.send(object(),timeout=None)
    assert send.call_args.kwargs['timeout']==(3.05,10)
    adapter.send(object(),timeout=2)
    assert send.call_args.kwargs['timeout']==2


def test_nonpaper_environment_cannot_construct_execution_client(monkeypatch):
    monkeypatch.setenv('PAPER_TRADING','false')
    with pytest.raises(RuntimeError,match='PAPER_TRADING_REQUIRED'):
        paper_client()
