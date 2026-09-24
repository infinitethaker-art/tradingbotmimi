"""Independent incremental-fill broker simulator; never imports execution code."""
import copy
import datetime
from types import SimpleNamespace
import pandas_market_calendars as mcal

UTC = datetime.timezone.utc
TERMINAL = {'filled','canceled','rejected','expired','replaced'}


class BrokerError(RuntimeError):
    def __init__(self,status):
        self.status_code = status
        super().__init__(f'Simulated broker status {status}')


def model(value):
    if isinstance(value,dict):
        return SimpleNamespace(**{k:model(v) for k,v in value.items()})
    if isinstance(value,list):
        return [model(v) for v in value]
    return value


class FakeBroker:
    _base_url = 'https://paper-api.alpaca.markets'

    def __init__(self):
        self.orders = {}
        self.positions = {}
        self.activities = []
        self.submitted = []
        self.cancelled = []
        self.account = dict(equity='10000',last_equity='10000',buying_power='10000',currency='USD',
            status='ACTIVE',account_blocked=False,trading_blocked=False,trade_suspended_by_user=False)
        self.cash = 10000.0
        self.drop_reply = False
        self.hide_lookups = False
        self.cancel_pending = False
        self.on_submit = None

    def get_account(self):
        return model(copy.deepcopy(self.account))

    def get_all_positions(self):
        return [model(dict(symbol=symbol,qty=str(q),avg_entry_price=str(price)))
                for symbol,(q,price) in self.positions.items() if q]

    def get_calendar(self,request):
        schedule=mcal.get_calendar('NYSE').schedule(start_date=request.start,end_date=request.end)
        return [SimpleNamespace(date=day.date()) for day in schedule.index]

    def _snapshot(self,oid):
        result=copy.deepcopy(self.orders[oid])
        result['legs']=[copy.deepcopy(self.orders[leg]) for leg in result.pop('leg_ids',[])] or None
        return result

    def get_order_by_id(self,oid,filter=None):
        if oid not in self.orders:
            raise BrokerError(404)
        return model(self._snapshot(oid))

    def get_order_by_client_id(self,cid):
        if self.hide_lookups:
            raise BrokerError(404)
        found=next((oid for oid,order in self.orders.items() if order['client_order_id']==cid),None)
        if found is None:
            raise BrokerError(404)
        return model(self._snapshot(found))

    def get_orders(self,filter=None):
        active=[self._snapshot(oid) for oid,order in self.orders.items() if order['status'] not in TERMINAL]
        return [model(o) for o in active]

    def get(self,path,data=None):
        params=data or {}
        if path=='/account/activities/FILL':
            rows=list(reversed(self.activities))
            if params.get('page_token'):
                i=next(i for i,r in enumerate(rows) if r['id']==params['page_token'])
                rows=rows[i+1:]
            return copy.deepcopy(rows[:params.get('page_size',100)])
        if path=='/orders':
            rows=[self._snapshot(oid) for oid in self.orders]
            rows.sort(key=lambda r:(r['submitted_at'],r['id']),reverse=True)
            if params.get('status')=='open':
                rows=[r for r in rows if r['status'] not in TERMINAL]
            if params.get('after'):
                rows=[r for r in rows if datetime.datetime.fromisoformat(r['submitted_at'])>datetime.datetime.fromisoformat(params['after'])]
            if params.get('before_order_id'):
                i=next(i for i,r in enumerate(rows) if r['id']==params['before_order_id'])
                rows=rows[i+1:]
            return rows[:params.get('limit',500)]
        raise AssertionError(f'Unexpected broker endpoint {path}')

    def submit_order(self,request):
        data=request.model_dump(mode='json',exclude_none=True)
        if any(o['client_order_id']==data['client_order_id'] for o in self.orders.values()):
            raise AssertionError('Duplicate order reached simulated broker')
        oid=f'order-{len(self.orders)+1}'
        stamp=datetime.datetime.now(UTC).isoformat()
        result={**data,'id':oid,'status':'accepted','filled_qty':'0','filled_avg_price':None,
                'submitted_at':stamp,'updated_at':stamp,'filled_at':None,'leg_ids':[]}
        result.setdefault('order_class','simple')
        result.setdefault('type','limit' if 'limit_price' in result else 'market')
        result['qty']=str(int(float(data['qty'])))
        self.orders[oid]=result
        if data.get('order_class')=='bracket':
            for tag,kind,prices in [('tp','limit',data['take_profit']),('sl','stop_limit',data['stop_loss'])]:
                child_id=f'{oid}-{tag}'
                child={**copy.deepcopy(result),**prices,'id':child_id,'client_order_id':child_id,
                       'side':'sell','type':kind,'order_class':'simple','status':'held','leg_ids':[],'parent_id':oid}
                self.orders[child_id]=child
                result['leg_ids'].append(child_id)
        self.submitted.append(oid)
        if self.on_submit:
            self.on_submit(oid)
        if self.drop_reply:
            self.drop_reply=False
            raise TimeoutError('Simulated accepted order with lost response')
        return model(self._snapshot(oid))

    def cancel_order_by_id(self,oid):
        order=self.orders[oid]
        if order['status'] in TERMINAL:
            raise BrokerError(422)
        self.cancelled.append(oid)
        order['status']='pending_cancel' if self.cancel_pending else 'canceled'
        order['updated_at']=datetime.datetime.now(UTC).isoformat()

    def fill(self,oid,delta,price):
        order=self.orders[oid]
        before=float(order['filled_qty'])
        assert delta>0 and before+delta<=float(order['qty'])
        value=before*float(order['filled_avg_price'] or 0)+delta*price
        order['filled_qty']=str(before+delta)
        order['filled_avg_price']=str(value/(before+delta))
        complete=before+delta==float(order['qty'])
        order['status']='filled' if complete else 'partially_filled'
        stamp=datetime.datetime.now(UTC).isoformat()
        order['updated_at']=stamp
        if complete:
            order['filled_at']=stamp
        symbol=order['symbol']
        held,basis=self.positions.get(symbol,(0,0))
        if order['side']=='buy':
            self.positions[symbol]=(held+delta,(held*basis+delta*price)/(held+delta))
            self.cash-=delta*price
            if complete:
                for child in order['leg_ids']:
                    self.orders[child]['status']='new'
        else:
            assert delta<=held,'Simulated oversell'
            self.positions[symbol]=(held-delta,basis)
            self.cash+=delta*price
            if order.get('parent_id'):
                for sibling in self.orders[order['parent_id']]['leg_ids']:
                    if sibling!=oid:
                        self.orders[sibling]['qty']=str(held-delta+float(self.orders[sibling]['filled_qty']))
                        if held==delta:
                            self.orders[sibling]['status']='canceled'
        self.activities.append(dict(id=f'activity-{len(self.activities)+1}',activity_type='FILL',
            order_id=oid,symbol=symbol,side=order['side'],qty=str(delta),price=str(price),transaction_time=stamp))
        return {'event':'fill' if complete else 'partial_fill','timestamp':stamp,'order':self._snapshot(oid)}
