import datetime
import json
import queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import config
from scheduler import loop_a
from tools.data import data_feed
from tools.reporting import trade_logger
from tools.risk.risk_checks import RiskState
from tools.risk.account_snapshot import EntrySnapshot, read_account

UTC = datetime.timezone.utc


def test_inclusive_api_boundary_cannot_supply_incomplete_bar(monkeypatch):
    boundary = datetime.datetime(2026,9,8,14,0,tzinfo=UTC)
    def bar(minutes):
        return SimpleNamespace(timestamp=boundary+datetime.timedelta(minutes=minutes),
            open=100,high=101,low=99,close=100,volume=100,vwap=100,trade_count=10)
    # The API result includes the newly opened bar and is deliberately unsorted.
    client = Mock()
    client.get_stock_bars.return_value = SimpleNamespace(data={"SPY":[bar(0),bar(-30),bar(-15)]})
    monkeypatch.setattr(data_feed, "_client", lambda: client)
    result = data_feed.fetch_bars("SPY", n_bars=2, end=boundary)
    assert [r["timestamp"] for r in result] == [bar(-30).timestamp.isoformat(),bar(-15).timestamp.isoformat()]
    assert all(r["data_feed"] == "iex" for r in result)


@pytest.fixture
def scanner(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTO_EXECUTE", "true")
    monkeypatch.setattr(loop_a.market_calendar,"is_within_trading_window",lambda **kw:True)
    monkeypatch.setattr(loop_a.data_feed,"fetch_bars",lambda *a,**kw:[{}]*30)
    monkeypatch.setattr(loop_a.features,"compute",lambda *a:[{},{}])
    monkeypatch.setattr(loop_a.data_feed,"fetch_latest_quote",lambda *a:{})
    event = {key: None for key in trade_logger._SIGNAL_REQUIRED}
    event.update(event_id="signal",timestamp=datetime.datetime.now(UTC).isoformat(),
        symbol="SPY",data_feed="iex",signal_type="ENTER_LONG",disposition="PENDING",
        bar_close=100,bar_timestamp=(data_feed._last_completed_bar_end(15)-
                                    datetime.timedelta(minutes=15)).isoformat())
    monkeypatch.setattr(loop_a.sig,"evaluate",lambda *a:dict(event))
    monkeypatch.setattr("tools.execution.client.paper_client",lambda *a,**kw:
                        SimpleNamespace(get_account=lambda:SimpleNamespace(equity=10000)))
    def refresh(client,state):
        account=read_account(dict(equity='10000',last_equity='10000',buying_power='10000',currency='USD',
            status='ACTIVE',account_blocked=False,trading_blocked=False,trade_suspended_by_user=False))
        snapshot=EntrySnapshot(account,(),frozenset(),frozenset(),frozenset(),datetime.datetime.now(UTC))
        state.set_broker_snapshot(snapshot)
        return snapshot
    monkeypatch.setattr(loop_a.risk_checks,'refresh_entry_state',refresh)
    monkeypatch.setattr(loop_a,"_INTENT_PATH",str(tmp_path/"pending_intent.json"))
    tracker = SimpleNamespace(get=lambda s:None,has_open=lambda s:False,open_count=lambda:0)
    return tracker


def test_signal_is_committed_before_consumer_sees_approved_intent(scanner):
    received=[]
    class ImmediateConsumer:
        def put_nowait(self, event):
            with trade_logger._conn() as conn:
                row=conn.execute("SELECT disposition FROM signal_events WHERE event_id=?",
                                 (event["event_id"],)).fetchone()
                assert row[0]=="QUEUED"
                conn.execute("INSERT INTO order_events(order_id,client_order_id,signal_event_id,"
                             "symbol,data_feed,side,status) VALUES ('order','client','signal','SPY','iex','buy','accepted')")
            assert event["decision"]=="APPROVED" and event["intent_id"]
            assert datetime.datetime.fromisoformat(event["expires_at"])>datetime.datetime.now(UTC)
            received.append(event)
    loop_a.LoopA(RiskState(10000),scanner,ImmediateConsumer()).tick("SPY")
    assert len(received)==1


def test_full_queue_is_recorded_as_rejected(scanner):
    intents=queue.Queue(maxsize=1)
    intents.put({"existing":True})
    loop_a.LoopA(RiskState(10000),scanner,intents).tick("SPY")
    with trade_logger._conn() as conn:
        row=conn.execute("SELECT disposition,rejection_reason FROM signal_events").fetchone()
    assert tuple(row)==("REJECTED","QUEUE_FULL")


def test_stale_entry_is_logged_and_never_queued(scanner, monkeypatch):
    actual = loop_a.sig.evaluate
    def stale(*args):
        event = actual(*args)
        event["bar_timestamp"] = "2025-01-02T14:30:00+00:00"
        return event
    monkeypatch.setattr(loop_a.sig, "evaluate", stale)
    intents = queue.Queue()
    loop_a.LoopA(RiskState(10000), scanner, intents).tick("SPY")
    assert intents.empty()
    with trade_logger._conn() as conn:
        assert conn.execute("SELECT rejection_reason FROM signal_events").fetchone()[0] == "STALE_BAR"


def test_manual_approval_cannot_approve_another_intent(monkeypatch,tmp_path):
    monkeypatch.setattr(config,"AUTO_EXECUTE",False)
    target=tmp_path/"intent.json"
    target.write_text(json.dumps({"intent_id":"other", "decision":"APPROVED"}))
    monkeypatch.setattr(loop_a,"_INTENT_PATH",str(target))
    assert loop_a._wait_for_approval({"intent_id":"expected"})=="REJECTED"


def test_confirmed_submission_cannot_be_downgraded_by_duplicate_delivery(scanner):
    with trade_logger._conn() as conn:
        conn.execute("INSERT INTO signal_events(event_id,timestamp,symbol,data_feed,disposition) "
                     "VALUES ('s','2026-09-08T14:00:00Z','SPY','iex','SUBMITTED')")
        conn.execute("INSERT INTO order_events(order_id,client_order_id,signal_event_id,symbol,data_feed) "
                     "VALUES ('o','c','s','SPY','iex')")
    trade_logger.update_signal_disposition("s","REJECTED","SUBMISSION_SKIPPED")
    with trade_logger._conn() as conn:
        assert conn.execute("SELECT disposition FROM signal_events").fetchone()[0]=="SUBMITTED"


def _tick(tracker, equity=10000):
    state = RiskState(equity)
    intents = queue.Queue()
    loop_a.LoopA(state, tracker, intents).tick("SPY")
    with trade_logger._conn() as conn:
        row = dict(conn.execute("SELECT * FROM signal_events WHERE event_id='signal'").fetchone())
    return row, intents


def test_a_failed_quote_does_not_lose_the_scan(scanner, monkeypatch):
    monkeypatch.setattr(loop_a.data_feed, "fetch_latest_quote", Mock(side_effect=TimeoutError()))
    row, intents = _tick(scanner)
    assert row["disposition"] == "QUEUED" and intents.qsize() == 1


def test_size_below_one_share_is_rejected_before_approval(scanner, monkeypatch):
    monkeypatch.setenv("MVP_POSITION_NOTIONAL_USD", "99")
    approved = Mock()
    monkeypatch.setattr(loop_a.tg, "alert_intent_approved", approved)
    row, intents = _tick(scanner)
    assert row["rejection_reason"] == "NOTIONAL_BELOW_ONE_SHARE"
    assert intents.empty() and not approved.called


def test_session_pnl_is_recorded_with_the_signal(scanner):
    row, _ = _tick(scanner, equity=10050)
    assert row["session_pnl_at_signal"] == pytest.approx(-50)


@pytest.mark.parametrize("stopping, alerts", [(False, 1), (True, 0)])
def test_a_crash_alerts_once_and_still_propagates(monkeypatch, stopping, alerts):
    import threading
    from scheduler import main as service
    flag = threading.Event()
    if stopping:
        flag.set()
    sent = Mock()
    monkeypatch.setattr(service, "_SERVICE_STOP", flag)
    monkeypatch.setattr(service, "main", Mock(side_effect=RuntimeError("boom")))
    monkeypatch.setattr(service.tg, "send_raw", sent)
    with pytest.raises(RuntimeError, match="boom"):
        service._run_session_or_alert()
    assert sent.call_count == alerts
