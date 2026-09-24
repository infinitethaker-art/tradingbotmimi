import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from alpaca.trading.requests import LimitOrderRequest
from tools.risk import account_snapshot as accounts, risk_checks as risk

UTC=datetime.timezone.utc
NOW=datetime.datetime(2026,9,8,14,tzinfo=UTC)


def activity(oid,identifier,day='2026-09-08',side='buy'):
    return dict(id=identifier,activity_type='FILL',order_id=oid,symbol='SPY',side=side,
                qty='1',transaction_time=day+'T14:00:00+00:00')


def test_removed_count_uses_verified_history_and_real_sessions(broker):
    broker.activities=[activity('entry','part1'),activity('entry','part2'),activity('old','old','2026-08-31')]
    snap=accounts.fetch_entry_snapshot(broker,now=NOW)
    assert [d.isoformat() for d in snap.session_dates]==['2026-09-01','2026-09-02','2026-09-03','2026-09-04','2026-09-08']
    assert snap.account.legacy_daytrade_count is None
    assert snap.entry_count==1
    assert snap.filled_entry_order_ids=={'entry'}


def test_old_gtc_submission_with_recent_fill_consumes_count(broker):
    order=broker.submit_order(LimitOrderRequest(symbol='SPY',qty=1,side='buy',time_in_force='gtc',limit_price=100,client_order_id='old'))
    broker.orders[order.id]['submitted_at']='2026-01-01T14:00:00+00:00'
    broker.orders[order.id]['filled_at']='2026-09-08T14:00:00+00:00'
    broker.orders[order.id]['status']='filled'
    broker.orders[order.id]['filled_qty']='1'
    broker.activities=[activity(order.id,'execution')]
    assert accounts.fetch_entry_snapshot(broker,now=NOW).entry_count==1


def test_pending_entries_reserve_count_before_first_fill(broker):
    broker.submit_order(LimitOrderRequest(symbol='SPY',qty=1,side='buy',time_in_force='day',limit_price=100,client_order_id='pending'))
    snap=accounts.fetch_entry_snapshot(broker,now=NOW)
    assert snap.entry_count==1
    assert snap.exposed_symbols=={'SPY'}


def test_history_and_pending_identity_union_does_not_count_partial_entry_twice(broker):
    order=broker.submit_order(LimitOrderRequest(symbol='SPY',qty=5,side='buy',time_in_force='day',limit_price=100,client_order_id='part'))
    broker.orders[order.id]['filled_qty']='2'
    broker.orders[order.id]['status']='partially_filled'
    broker.activities=[activity(order.id,'one'),activity(order.id,'two')]
    assert accounts.fetch_entry_snapshot(broker,now=NOW).entry_count==1


def test_incomplete_fill_history_cannot_be_replaced_by_legacy_zero(broker):
    broker.account['daytrade_count']=0
    original=broker.get
    broker.get=lambda path,data=None: None if path.endswith('/FILL') else original(path,data)
    with pytest.raises(accounts.AccountUnavailable):
        accounts.fetch_entry_snapshot(broker,now=NOW)


def test_legacy_count_is_a_conservative_additional_bound(broker):
    broker.account['daytrade_count']=8
    assert accounts.fetch_entry_snapshot(broker,now=NOW).entry_count==8


def test_missing_exchange_session_is_not_accepted_as_complete_calendar(broker):
    original=broker.get_calendar
    broker.get_calendar=lambda req:original(req)[1:]
    with pytest.raises(accounts.AccountUnavailable,match='calendar'):
        accounts.fetch_entry_snapshot(broker,now=NOW)


def test_fill_pagination_follows_activity_id_and_deduplicates_order_ids(broker,monkeypatch):
    monkeypatch.setattr(accounts,'_ACTIVITY_PAGE_SIZE',2)
    broker.activities=[activity('one','a'),activity('one','b'),activity('two','c')]
    assert accounts.fetch_entry_snapshot(broker,now=NOW).entry_count==2


def test_repeated_fill_page_halts_instead_of_truncating_count(broker,monkeypatch):
    monkeypatch.setattr(accounts,'_ACTIVITY_PAGE_SIZE',2)
    original=broker.get
    broker.get=lambda path,data=None: [activity('a','a'),activity('b','b')] if path.endswith('/FILL') else original(path,data)
    with pytest.raises(accounts.AccountUnavailable,match='repeated'):
        accounts.fetch_entry_snapshot(broker,now=NOW)


def test_failed_refresh_invalidates_previously_valid_snapshot(broker):
    state=risk.RiskState(10000)
    risk.refresh_entry_state(broker,state)
    broker.get_account=Mock(side_effect=TimeoutError())
    with pytest.raises(accounts.AccountUnavailable):
        risk.refresh_entry_state(broker,state)
    assert state._broker_snapshot is None and state._daytrade_count is None
    assert risk.check_entry({},state,10000).rejection_reason=='BROKER_STATE_UNAVAILABLE'


def test_configured_count_cap_is_preserved_when_legacy_field_is_absent(broker):
    today=datetime.datetime.now(UTC).astimezone(accounts.ET).date()
    sessions=accounts.recent_session_dates(broker,datetime.datetime.now(UTC))
    broker.activities=[activity('one','a',sessions[-1].isoformat()),activity('two','b',sessions[-1].isoformat())]
    state=risk.RiskState(10000)
    risk.refresh_entry_state(broker,state)
    assert risk.check_entry({},state,10000).rejection_reason=='DAYTRADE_LIMIT'


def test_local_journal_reservation_survives_broker_visibility_delay(broker):
    state=risk.RiskState(10000)
    risk.refresh_entry_state(broker,state)
    state.reserve_entry('client:awaiting-response','SPY')
    assert risk.check_entry({},state,10000).rejection_reason=='MAX_POSITIONS'


@pytest.mark.parametrize('field,value,reason',[
    ('trading_blocked',True,'ACCOUNT_BLOCKED'),('buying_power','499.99','INSUFFICIENT_BUYING_POWER')])
def test_current_account_restrictions_block_submission(broker,field,value,reason):
    broker.account[field]=value
    state=risk.RiskState(10000)
    risk.refresh_entry_state(broker,state)
    assert risk.check_entry({},state,10000).rejection_reason==reason
