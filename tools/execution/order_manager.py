"""Durable paper-only submissions. Every order crosses deterministic risk gates."""
import copy
import datetime
import hashlib
import json
import logging
import math
import threading
import time

from alpaca.trading.requests import LimitOrderRequest, MarketOrderRequest, GetOrdersRequest
from alpaca.trading.enums import QueryOrderStatus
import config
from tools.alerts import telegram_bot as tg
from tools.execution import submission_journal as journal
from tools.execution.submission_journal import AmbiguousSubmission, SubmissionIdentityError
from tools.reporting import trade_logger
from tools.risk import risk_checks

logger = logging.getLogger(__name__)
UTC = datetime.timezone.utc
_LOCK = threading.RLock()
TERMINAL = {'filled','canceled','cancelled','expired','rejected','replaced'}


def _value(value):
    return str(getattr(value,'value',value)).split('.')[-1].lower()


def _number(value):
    if isinstance(value,bool):
        raise ValueError('Invalid order number')
    result = float(value)
    if not math.isfinite(result) or result <= 0:
        raise ValueError('Order price and quantity must be positive and finite')
    return result


def _paper(client):
    config.load()
    if not config.PAPER_TRADING:
        raise RuntimeError('PAPER_TRADING_REQUIRED')
    endpoint = getattr(client,'_base_url',None)
    if isinstance(endpoint,str) and endpoint.rstrip('/') != 'https://paper-api.alpaca.markets':
        raise RuntimeError('Broker client is not connected to the paper endpoint')


def make_client_order_id(symbol,signal_type,bar_timestamp):
    stamp = datetime.datetime.fromisoformat(bar_timestamp)
    if stamp.tzinfo is None:
        raise ValueError('Bar timestamp must be timezone-aware')
    stamp = stamp.astimezone(UTC)
    return f'{symbol}_{stamp:%Y%m%d}_{signal_type}_{stamp:%H%M}'


def compute_qty(bar_price):
    config.load()
    return int(_number(config.MVP_POSITION_NOTIONAL_USD)/_number(bar_price))


def _lookup(client,cid):
    try:
        order = client.get_order_by_client_id(cid)
    except Exception as exc:
        try:
            status = exc.status_code
        except (AttributeError,TypeError):
            status = None
        if status == 404:
            return None
        raise
    if order is None:
        raise AmbiguousSubmission('Broker lookup returned no explicit order or 404')
    return journal.plain(order)


def _already_submitted(client,cid):
    return _lookup(client,cid) is not None


def _open_orders(client):
    orders = client.get_orders(filter=GetOrdersRequest(status=QueryOrderStatus.OPEN,nested=False,limit=500))
    if not isinstance(orders,list) or len(orders)>=500:
        raise AmbiguousSubmission('Cannot establish complete working-order exposure')
    return orders


def _has_broker_exposure(client,symbol):
    return any(p.symbol==symbol for p in client.get_all_positions()) or any(o.symbol==symbol for o in _open_orders(client))


def _event(cid,symbol,side,qty,feed,*,signal_id=None,limit=None,stop=None,notional=0,smoke=False):
    result = {key:None for key in trade_logger._ORDER_REQUIRED}
    result.update(order_id='',client_order_id=cid,signal_event_id=signal_id,symbol=symbol,data_feed=feed,
        side=side,order_type='bracket' if side=='buy' else 'market',qty=qty,notional_usd=notional,
        limit_price=limit,stop_price=stop,submitted_at=datetime.datetime.now(UTC).isoformat(),
        filled_qty=0,partial_fill=0,expected_fill_price=limit,status='accepted',is_smoke_test=int(smoke))
    return result


def adopt_update(order_dict,conn=None):
    if not isinstance(order_dict.get('client_order_id'),str) or not order_dict.get('client_order_id'):
        return None
    return journal.acknowledge(order_dict,conn=conn)


def _dispatch(client,cid,request_type,guard=None):
    saved = journal.get(cid)
    if saved['state']=='NOT_SENT':
        return None
    if saved['state'] in journal.UNRESOLVED or saved['state']=='ACKNOWLEDGED':
        found = _lookup(client,cid)
        if found is None:
            raise AmbiguousSubmission('Dispatched order is not yet visible by its client ID')
        journal.acknowledge(found)
        return found
    # This also recognizes a same-identity order from a prior process before
    # crossing the send boundary. Unrelated symbol-only orders are never adopted.
    found = _lookup(client,cid)
    if found is not None:
        journal.acknowledge(found)
        return found
    if guard is not None and not guard():
        journal.retire_prepared(cid,'Execution approval/readiness expired before dispatch')
        return None
    if not journal.claim_dispatch(cid):
        raise AmbiguousSubmission('Another worker owns the submission boundary')
    try:
        saved = journal.get(cid)
        result = client.submit_order(request_type(**json.loads(saved['request_json'])))
        payload = journal.plain(result)
        journal.acknowledge(payload)
        return payload
    except Exception as exc:
        journal.mark_ambiguous(cid,type(exc).__name__)
        try:
            found = _lookup(client,cid)
            if found is not None:
                journal.acknowledge(found)
                return found
        except Exception:
            pass
        raise AmbiguousSubmission('Submission acceptance requires broker verification') from exc


def _approved(event):
    if event.get('decision')!='APPROVED' or not event.get('intent_id'):
        return False
    try:
        expiry = datetime.datetime.fromisoformat(event['expires_at'])
        return expiry.tzinfo is not None and datetime.datetime.now(UTC)<expiry
    except (ValueError,TypeError,KeyError):
        return False


def submit_bracket_entry(client,signal_event,notional_usd=None,is_smoke_test=False,alert_prefix='',
                         *,risk_state=None,current_equity=None,submission_guard=None):
    with _LOCK:
        _paper(client)
        if config.DRY_RUN or not _approved(signal_event):
            return None
        symbol = signal_event['symbol']
        price = round(_number(signal_event['bar_close']),2)
        notional = _number(config.MVP_POSITION_NOTIONAL_USD if notional_usd is None else notional_usd)
        qty = int(notional/price)
        if qty<1:
            return None
        target = round(price*(1+config.TAKE_PROFIT_PCT),2)
        stop = round(price*(1-config.STOP_LOSS_PCT),2)
        stop_limit = round(stop-0.02,2)
        if not 0<stop_limit<stop<price<target:
            raise ValueError('Invalid bracket prices')
        cid = make_client_order_id(symbol,'SMOKE' if is_smoke_test else 'ENTER',signal_event['bar_timestamp'])
        existing = journal.get(cid)
        if existing is not None and existing['state']!='PREPARED':
            if existing['state']=='NOT_SENT':
                return None
            found = _lookup(client,cid)
            if found is None:
                raise AmbiguousSubmission('Existing submission is not visible at broker')
            row = journal.acknowledge(found)
            metadata = json.loads(existing['metadata_json'])
            return {**row,'broker_snapshot':found},metadata['take_profit'],metadata['stop_price']
        if risk_state is None:
            account = client.get_account()
            risk_state = risk_checks.RiskState(float(account.last_equity))
        state = copy.copy(risk_state)
        preflight = risk_checks.preflight_entry(state)
        if not preflight.passed:
            return None
        snap = risk_checks.refresh_entry_state(client,state)
        for reserved in journal.pending_entry_reservations():
            if reserved['client_order_id'] != cid:
                state.reserve_entry(reserved['broker_order_id'] or 'client:'+reserved['client_order_id'],reserved['symbol'])
        result = risk_checks.check_entry(signal_event,state,float(snap.account.equity),required_usd=qty*price)
        if not result.passed:
            if result.rejection_reason=='DAILY_LIMIT':
                risk_state.halted=True
            return None
        if symbol in state._reserved_symbols or _has_broker_exposure(client,symbol):
            return None
        event = _event(cid,symbol,'buy',qty,signal_event.get('data_feed',config.ALPACA_DATA_FEED),
            signal_id=signal_event['event_id'],limit=price,stop=stop,notional=notional,smoke=is_smoke_test)
        request = dict(symbol=symbol,qty=qty,side='buy',time_in_force='day',limit_price=price,
            order_class='bracket',take_profit={'limit_price':target},stop_loss={'stop_price':stop,'limit_price':stop_limit},
            client_order_id=cid,extended_hours=False)
        journal.prepare(cid,request,event,metadata={'take_profit':target,'stop_price':stop})
        guard = lambda: (_approved(signal_event) and risk_checks.check_entry(signal_event,state,
                         float(snap.account.equity),required_usd=qty*price).passed
                         and (submission_guard is None or submission_guard()))
        payload = _dispatch(client,cid,LimitOrderRequest,guard)
        if payload is None:
            return None
        row = journal.acknowledge(payload)
        try:
            tg.alert_order_submitted(client_order_id=cid,symbol=symbol,side='buy',qty=qty,
                                     limit_price=price,notional=notional,prefix=alert_prefix)
        except Exception:
            logger.exception('Submission alert failed after durable acknowledgement')
        return {**row,'broker_snapshot':payload},target,stop


def _parent(client,entry_id,symbol):
    from tools.execution.recovery import fetch_order
    with journal.transaction() as conn:
        row = conn.execute('SELECT * FROM order_events WHERE order_id=?',(entry_id,)).fetchone()
    parent = fetch_order(client,entry_id)
    if (row is None or row['symbol']!=symbol or row['side']!='buy' or parent['symbol']!=symbol
            or _value(parent['side'])!='buy' or _value(parent['order_class'])!='bracket'):
        raise SubmissionIdentityError('Exit does not have a verified recorded entry parent')
    return parent


def cancel_open_bracket(client,order_id):
    _paper(client)
    from tools.execution.recovery import fetch_order
    parent = fetch_order(client,order_id)
    if _value(parent.get('side'))!='buy' or _value(parent.get('order_class'))!='bracket':
        raise SubmissionIdentityError('Cancellation requires a bracket parent')
    for leg in parent.get('legs') or []:
        if (not leg.get('id') or leg.get('symbol')!=parent.get('symbol') or _value(leg.get('side'))!='sell'
                or _value(leg.get('type')) not in {'limit','stop','stop_limit'}):
            raise SubmissionIdentityError('Cannot cancel an unverified protective child')
    for order in [parent,*(parent.get('legs') or [])]:
        if _value(order['status']) not in TERMINAL:
            try:
                client.cancel_order_by_id(str(order['id']))
            except Exception:
                latest = fetch_order(client,str(order['id']))
                if _value(latest['status']) not in TERMINAL:
                    return False
    return True


def _exit_rows(entry_id):
    return [row for row in journal.rows() if row['side']=='sell' and row['entry_order_id']==entry_id]


def pending_exits():
    with journal.transaction() as conn:
        return [dict(row) for row in conn.execute("SELECT j.* FROM submission_journal j LEFT JOIN order_events o ON o.order_id=j.broker_order_id WHERE j.side='sell' AND (j.state IN ('PREPARED','SUBMITTING','AMBIGUOUS') OR (j.state='ACKNOWLEDGED' AND COALESCE(o.status,'accepted') NOT IN ('filled','canceled','expired','rejected','replaced')))")]


def submit_market_exit(client,symbol,qty,*,entry_order_id=None,risk_state=None,current_equity=None):
    with _LOCK:
        _paper(client)
        with journal.transaction() as conn:
            positions = conn.execute("SELECT * FROM positions WHERE symbol=? AND status='open'",(symbol,)).fetchall()
        if len(positions)!=1:
            raise SubmissionIdentityError('Exit requires exactly one recorded open position')
        position = positions[0]
        entry_id = str(entry_order_id or position['entry_order_id'])
        if entry_id != position['entry_order_id']:
            raise SubmissionIdentityError('Exit parent does not match open position')
        intent = {'symbol':symbol,'signal_type':'EXIT_TIME'}
        if risk_state is None:
            risk_state = risk_checks.RiskState(float(client.get_account().last_equity))
        if not risk_checks.check_exit(intent,risk_state,current_equity or 0).passed:
            return False
        parent = _parent(client,entry_id,symbol)
        prior = _exit_rows(entry_id)
        prepared = next((row for row in prior if row['state']=='PREPARED'),None)
        prior_sold = 0.0
        for row in prior:
            if row['state'] in {'PREPARED','NOT_SENT'}:
                continue
            actual = _lookup(client,row['client_order_id'])
            if actual is None:
                raise AmbiguousSubmission('Existing exit acceptance is unresolved')
            journal.acknowledge(actual)
            if _value(actual['status']) not in TERMINAL:
                return True
            prior_sold += float(actual.get('filled_qty') or 0)
        if prepared is None:
            generation = len(prior)
            cid = 'EXIT_'+hashlib.sha256(entry_id.encode()).hexdigest()[:28]+f'_{generation}'
            amount = _number(qty)
            if amount != int(amount):
                raise ValueError('Bracket position exit requires whole shares')
            event = _event(cid,symbol,'sell',int(amount),position['data_feed'] or config.ALPACA_DATA_FEED)
            request = dict(symbol=symbol,qty=int(amount),side='sell',time_in_force='day',client_order_id=cid)
            prepared,_ = journal.prepare(cid,request,event,entry_order_id=entry_id)
        cid = prepared['client_order_id']
        if not cancel_open_bracket(client,entry_id):
            return False
        for attempt in range(5):
            parent = _parent(client,entry_id,symbol)
            members = [parent,*(parent.get('legs') or [])]
            if all(_value(order['status']) in TERMINAL for order in members):
                break
            if attempt == 4:
                return False
            time.sleep(0.1)
        legs = parent.get('legs') or []
        if any(leg.get('symbol')!=symbol or _value(leg.get('side'))!='sell' for leg in legs):
            raise SubmissionIdentityError('Protective child identity mismatch')
        expected = float(parent.get('filled_qty') or 0)-sum(float(leg.get('filled_qty') or 0) for leg in legs)-prior_sold
        broker_positions = [p for p in client.get_all_positions() if p.symbol==symbol]
        if len(broker_positions)>1:
            raise SubmissionIdentityError('Broker returned duplicate holdings')
        actual = float(broker_positions[0].qty) if broker_positions else 0.0
        if not math.isfinite(expected) or not math.isfinite(actual) or expected<0 or abs(actual-expected)>1e-8:
            raise SubmissionIdentityError('Broker remainder is not explained by verified entry/exit executions')
        if actual == 0:
            journal.retire_prepared(cid,'Verified bracket has already closed the position')
            return True
        if actual != int(actual):
            raise SubmissionIdentityError('Broker remainder is not a whole-share bracket position')
        if abs(float(broker_positions[0].avg_entry_price)-float(parent['filled_avg_price']))>1e-4:
            raise SubmissionIdentityError('Broker cost basis differs from verified entry')
        if any(order.symbol==symbol for order in _open_orders(client)):
            return False
        journal.resize_prepared_exit(cid,int(actual))
        if not risk_checks.check_exit(intent,risk_state,current_equity or 0).passed:
            return False
        payload = _dispatch(client,cid,MarketOrderRequest)
        if payload is None:
            return False
        try:
            tg.send_raw(f'Time exit submitted: {symbol}, {actual:g} shares ({position["data_feed"] or config.ALPACA_DATA_FEED})')
        except Exception:
            logger.exception('Exit alert failed after durable acknowledgement')
        return True


def recover_pending(client):
    _paper(client)
    result = []
    for row in journal.rows({'PREPARED','SUBMITTING','AMBIGUOUS','ACKNOWLEDGED'}):
        if row['state']=='PREPARED':
            if row['side']=='buy':
                journal.retire_prepared(row['client_order_id'],'Restart before dispatch; original approval is not reused')
            continue
        if row['state']=='ACKNOWLEDGED':
            continue
        order = _lookup(client,row['client_order_id'])
        if order is None:
            raise AmbiguousSubmission('Dispatched client ID still absent at broker; explicit recovery required')
        journal.acknowledge(order)
        result.append(order)
    return result


def resume_prepared_exits(client,risk_state):
    _paper(client)
    for row in pending_exits():
        if row['state']=='PREPARED':
            request = json.loads(row['request_json'])
            submit_market_exit(client,row['symbol'],request['qty'],entry_order_id=row['entry_order_id'],risk_state=risk_state)


def on_fill_event(fill_data,expected_price_map):
    raise RuntimeError('Fill accounting must use PositionTracker.on_order_update atomically')
