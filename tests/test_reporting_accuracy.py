from unittest.mock import Mock

import pytest

from tools.reporting import trade_logger
from tools.alerts import telegram_bot

_DAILY_REPORT = telegram_bot.daily_report


def test_report_uses_filled_entries_and_position_pnl_not_submission_count():
    with trade_logger._conn() as conn:
        for event, disposition in [('taken','SUBMITTED'),('unfilled','SUBMITTED'),('blocked','REJECTED')]:
            conn.execute("INSERT INTO signal_events(event_id,timestamp,symbol,data_feed,signal_type,"
                         "disposition,trading_date_et) VALUES (?, '2026-09-08T14:00:00Z', 'SPY','iex',"
                         "'ENTER_LONG',?,'2026-09-08')",(event,disposition))
        for oid, sid, qty, status in [('entry','taken',10,'filled'),('pending','unfilled',0,'accepted'),
                                     ('reject',None,0,'rejected')]:
            conn.execute("INSERT INTO order_events(order_id,client_order_id,signal_event_id,symbol,"
                         "data_feed,side,filled_qty,status,trading_date_et,pnl_realized) "
                         "VALUES (?, ?, ?, 'SPY','iex','buy',?,?,'2026-09-08',NULL)",
                         (oid,oid,sid,qty,status))
        conn.execute("INSERT INTO positions(symbol,entry_order_id,closed_at,pnl_realized,status) "
                     "VALUES ('SPY','entry','2026-09-08T19:30:00Z',12.50,'closed')")
    result=trade_logger.daily_summary('2026-09-08')
    assert result['submitted']==2 and result['taken']==1
    assert result['rejected']==1 and result['broker_rejected']==1
    assert result['total_pnl']==12.50
    assert result['data_feeds']==['iex']


def test_unknown_closure_pnl_is_flagged_and_smoke_test_pnl_excluded():
    with trade_logger._conn() as conn:
        conn.execute("INSERT INTO order_events(order_id,client_order_id,symbol,data_feed,is_smoke_test) "
                     "VALUES ('smoke','smoke','SPY','iex',1)")
        conn.execute("INSERT INTO positions(symbol,entry_order_id,closed_at,pnl_realized,status) "
                     "VALUES ('SPY','smoke','2026-09-08T19:30:00Z',100,'closed')")
        conn.execute("INSERT INTO positions(symbol,entry_order_id,closed_at,pnl_realized,status) "
                     "VALUES ('QQQ','missing','2026-09-08T19:30:00Z',NULL,'closed')")
    result=trade_logger.daily_summary('2026-09-08')
    assert result['total_pnl']==0
    assert result['unresolved_closed_positions']==1


def test_telegram_report_discloses_feed_and_rejections_without_sending(monkeypatch):
    send=Mock(return_value=True)
    monkeypatch.setattr(telegram_bot,'_send',send)
    _DAILY_REPORT({'date':'2026-09-08','taken':2,'rejected':3,'broker_rejected':1,
                  'data_feeds':['iex'],'total_pnl':-5,'unresolved_closed_positions':1})
    message=send.call_args.args[0]
    assert 'iex' in message and 'Rejected:  3' in message
    assert 'Broker rejected orders: 1' in message
    assert 'Closures needing reconciliation: 1' in message
