import pytest
from features import compute_facts

def make_session(history=None, accounts=None, confirmed_fraud_cps=None):
    return {
        "history": history or [],
        "accounts": accounts or {
            "acc_1": {"account_id": "acc_1", "customer_id": "c1", "balance": 50000},
            "acc_2": {"account_id": "acc_2", "customer_id": "c2", "balance": 10000},
        },
        "confirmed_fraud_cps": confirmed_fraud_cps or set(),
    }

def test_builtin_facts_transfer():
    session = make_session(
        history=[
            {
                "type": "BENEFICIARY_ADD",
                "ts": "2026-12-10T10:00:00+06:00",
                "customer": {"id": "c1"},
                "beneficiary": {"account_id": "ext_1", "bank": "B", "name": "N"},
            }
        ],
        confirmed_fraud_cps={"ext_1"},
    )
    event = {
        "type": "TRANSFER",
        "ts": "2026-12-10T10:15:30+06:00",
        "account_id": "acc_1",
        "amount": 2500,
        "geo": "DHAKA",
        "customer": {"id": "c1", "home_geo": "DHAKA", "avg_monthly_out": 1000},
        "counterparty": {"account_id": "ext_1", "bank": "B", "name": "N", "first_seen": "2026-12-01"},
    }
    needed = {
        "account.balance",
        "txn.hour",
        "txn.geo_is_home",
        "txn.amount_pct_of_monthly_avg",
        "counterparty.is_new",
        "counterparty.first_seen_days",
        "counterparty.confirmed_fraud",
        "counterparty.mins_since_beneficiary_add",
    }
    facts = compute_facts(event, session, needed)
    assert facts == {
        "account.balance": 50000,
        "txn.hour": 10,
        "txn.geo_is_home": True,
        "txn.amount_pct_of_monthly_avg": 250,
        "counterparty.is_new": False,
        "counterparty.first_seen_days": 9,
        "counterparty.confirmed_fraud": True,
        "counterparty.mins_since_beneficiary_add": 15,
    }

def test_historical_features_windows_and_inclusive():
    session = make_session(
        history=[
            {
                "type": "MFS_CASHOUT",
                "ts": "2026-12-10T09:00:00+06:00",
                "account_id": "acc_1",
                "agent_id": "ag_1",
                "amount": 1000,
                "customer": {"id": "c1"},
            },
            {
                "type": "MFS_CASHOUT",
                "ts": "2026-12-10T10:00:00+06:00",
                "account_id": "acc_1",
                "agent_id": "ag_1",
                "amount": 2000,
                "customer": {"id": "c1"},
            },
        ]
    )
    event = {
        "type": "MFS_CASHOUT",
        "ts": "2026-12-10T10:30:00+06:00",
        "account_id": "acc_1",
        "agent_id": "ag_2",
        "amount": 500,
        "customer": {"id": "c1"},
    }
    needed = {"f.agents_90m", "f.cashouts_10m", "f.cash_max_45m", "f.out_sum_30m_inc", "f.out_sum_30m"}
    facts = compute_facts(event, session, needed)
    assert facts["f.agents_90m"] == 2  # ag_1 (from history) + ag_2 (current)
    assert facts["f.cashouts_10m"] == 0
    assert facts["f.cash_max_45m"] == 2000
    assert facts["f.out_sum_30m"] == 2000
    assert facts["f.out_sum_30m_inc"] == 2500

def test_missing_grouping_key_returns_none():
    session = make_session()
    event = {
        "type": "LOGIN",
        "ts": "2026-12-10T10:00:00+06:00",
        "customer": {"id": "c1"},
        "device_id": "dev_1",
    }
    facts = compute_facts(event, session, {"f.card_30m", "f.out_cnt_60m", "f.devices_60m"})
    assert facts["f.card_30m"] is None
    assert facts["f.out_cnt_60m"] is None
    assert facts["f.devices_60m"] == 0
