"""Paper broker client with bounded network waits and explicit recovery retries."""
from requests.adapters import HTTPAdapter
import config


class BrokerHTTPAdapter(HTTPAdapter):
    def send(self,request,**kwargs):
        if kwargs.get('timeout') is None:
            kwargs['timeout']=(3.05,10)
        return super().send(request,**kwargs)


def paper_client():
    from alpaca.trading.client import TradingClient
    config.load()
    if not config.PAPER_TRADING:
        raise RuntimeError('PAPER_TRADING_REQUIRED')
    client=TradingClient(api_key=config.ALPACA_API_KEY,secret_key=config.ALPACA_SECRET_KEY,paper=True)
    client._session.mount('https://',BrokerHTTPAdapter(max_retries=0))
    # Execution recovery decides whether an uncertain POST was accepted. An SDK
    # retry must not independently send a second POST after a server error.
    client._retry=0
    return client
