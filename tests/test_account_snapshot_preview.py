from decimal import Decimal
from types import SimpleNamespace

import pytest

from tools.risk.account_snapshot import AccountUnavailable, read_account


def account(**changes):
    values=dict(currency="USD",status="ACTIVE",equity="99903.02",last_equity="99903.02",
                buying_power="10000",account_blocked=False,trading_blocked=False,
                trade_suspended_by_user=False)
    values.update(changes)
    return values


def test_current_api_contract_does_not_fabricate_removed_daytrade_count():
    result=read_account(account())
    assert result.equity==Decimal("99903.02")
    assert result.broker_entry_problem("1600") is None
    assert result.legacy_daytrade_count is None
    assert result.legacy_count_problem()=="TRADE_COUNT_POLICY_MIGRATION_REQUIRED"


def test_sdk_model_optional_none_and_mapping_have_identical_contracts():
    assert read_account(SimpleNamespace(**account(daytrade_count=None)))==read_account(account())


def test_existing_legacy_value_is_preserved_for_policy_review():
    result=read_account(account(daytrade_count="10"))
    assert result.legacy_daytrade_count==10
    assert result.legacy_count_problem() is None


@pytest.mark.parametrize("name",["account_blocked","trading_blocked","trade_suspended_by_user"])
def test_any_broker_block_prevents_entry(name):
    assert read_account(account(**{name:True})).broker_entry_problem(1600)=="ACCOUNT_BLOCKED"


def test_inactive_account_and_insufficient_buying_power_are_distinct():
    assert read_account(account(status="ACCOUNT_CLOSED")).broker_entry_problem(1600)=="ACCOUNT_BLOCKED"
    assert read_account(account(buying_power="1599.99")).broker_entry_problem(1600)=="INSUFFICIENT_BUYING_POWER"
    assert read_account(account(buying_power="0")).broker_entry_problem(1600)=="INSUFFICIENT_BUYING_POWER"


@pytest.mark.parametrize("name,value",[("equity","NaN"),("equity","0"),
    ("last_equity",None),("buying_power","Infinity"),("buying_power",None),
    ("buying_power","-1"),("daytrade_count","1.5"),("daytrade_count",False),
    ("trading_blocked","false"),("currency","GBP"),("status",None)])
def test_incomplete_or_invalid_account_state_cannot_pass(name,value):
    with pytest.raises(AccountUnavailable):
        read_account(account(**{name:value}))


@pytest.mark.parametrize("required",[0,-1,"NaN","Infinity",None])
def test_invalid_required_buying_power_is_rejected(required):
    with pytest.raises(AccountUnavailable):
        read_account(account()).broker_entry_problem(required)
