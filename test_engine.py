import pytest
from fastapi.testclient import TestClient
from main import app, engine
from validator import ACTIVE_SESSIONS

client = TestClient(app)


@pytest.fixture(autouse=True)
def reset_state():
    ACTIVE_SESSIONS.clear()
    engine.sessions.clear()


def base_env(ev_type: str, seq: int, session_id: str = "s1", ts: str = "2026-12-10T22:00:00+06:00"):
    return {
        "session_id": session_id,
        "seq": seq,
        "type": ev_type,
        "ts": ts,
        "received_at": ts,
    }


def start_session(session_id: str = "s1", rules=None, hold_cap: int = 1, gap_ms: int = 100):
    req = base_env("SESSION_START", 1, session_id=session_id)
    req["config"] = {
        "night_start": "22:00",
        "night_end": "06:00",
        "hold_capacity_per_hour": hold_cap,
        "gap_timeout_ms": gap_ms,
        "accounts": [
            {"account_id": "acc_1", "customer_id": "c1", "balance": 10000},
            {"account_id": "acc_2", "customer_id": "c2", "balance": 5000},
        ],
        "rules": rules
        or {
            "version": "v1",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R1",
                    "priority": 1,
                    "enabled": True,
                    "text": "if sent by RTGS, then hold it for the analysts as mule activity, don't check any further rules",
                },
                {
                    "id": "R2",
                    "priority": 2,
                    "enabled": True,
                    "text": "if event.amount is more than 8000, then decline it as an account takeover and freeze the account, don't check any further rules",
                },
            ],
        },
    }
    return client.post("/decide", json=req)


def test_health():
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json() == {"status": "ok"}


def test_idempotency_and_payload_mismatch():
    res1 = start_session()
    assert res1.status_code == 200
    assert res1.json()["decision"] == "ACK"

    # Exact duplicate returns same response
    res1_dup = start_session()
    assert res1_dup.status_code == 200
    assert res1_dup.json() == res1.json()

    # Different payload with same seq returns 409 PAYLOAD_MISMATCH
    res_mismatch = start_session(hold_cap=99)
    assert res_mismatch.status_code == 409
    assert res_mismatch.json() == {"error": "PAYLOAD_MISMATCH"}


def test_gap_timeout_and_stale_seq():
    assert start_session(gap_ms=50).status_code == 200

    # Send seq=3 without seq=2 -> waits gap_timeout_ms (50ms), then advances past seq=2
    tr = base_env("SALARY_CREDIT", 3)
    tr["customer"] = {
        "id": "c1", "segment": "GENERAL", "age_band": "26-35",
        "account_age_days": 100, "last_active_days": 1, "avg_monthly_out": 1000, "home_geo": "DHAKA"
    }
    tr["account_id"] = "acc_1"
    tr["amount"] = 500
    tr["source"] = "ACME"
    res3 = client.post("/decide", json=tr)
    assert res3.status_code == 200
    assert res3.json()["balance_after"] == 10500

    # Late arrival of seq=2 -> 409 STALE_SEQ
    tr2 = dict(tr, seq=2)
    res2 = client.post("/decide", json=tr2)
    assert res2.status_code == 409
    assert res2.json() == {"error": "STALE_SEQ"}


def test_hold_capacity_and_analyst_verdict():
    assert start_session(hold_cap=1).status_code == 200

    # seq=2: RTGS transfer -> HOLD (uses 1/1 capacity)
    t1 = base_env("TRANSFER", 2)
    t1["customer"] = {
        "id": "c1", "segment": "GENERAL", "age_band": "26-35",
        "account_age_days": 100, "last_active_days": 1, "avg_monthly_out": 1000, "home_geo": "DHAKA"
    }
    t1["account_id"] = "acc_1"
    t1["amount"] = 2000
    t1["rail"] = "RTGS"
    t1["device_id"] = "d1"
    t1["geo"] = "DHAKA"
    t1["counterparty"] = {"account_id": "ext_1", "bank": "B", "name": "N", "first_seen": None}

    r1 = client.post("/decide", json=t1)
    assert r1.status_code == 200
    assert r1.json()["decision"] == "HOLD"
    assert r1.json()["balance_after"] == 8000

    # seq=3: another RTGS transfer in same hour -> HOLD_CAPACITY_EXCEEDED -> APPROVE
    t2 = dict(t1, seq=3)
    r2 = client.post("/decide", json=t2)
    assert r2.status_code == 200
    assert r2.json()["decision"] == "APPROVE"
    assert r2.json()["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert r2.json()["matched_rules"] == ["R1"]
    assert r2.json()["balance_after"] == 6000

    # seq=4: ANALYST_VERDICT FRAUD on seq=2 -> releases 2000 back to acc_1
    v = base_env("ANALYST_VERDICT", 4)
    v["ref_seq"] = 2
    v["verdict"] = "FRAUD"
    rv = client.post("/decide", json=v)
    assert rv.status_code == 200
    assert engine.sessions["s1"].accounts["acc_1"]["balance"] == 8000
    assert "ext_1" in engine.sessions["s1"].confirmed_fraud_cps


def test_compilation_failed_consumes_seq():
    res = start_session(
        rules={
            "version": "v1",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{"id": "BAD", "priority": 1, "enabled": True, "text": "invalid rule text"}],
        }
    )
    assert res.status_code == 422
    assert res.json() == {"error": "COMPILATION_FAILED"}
    assert 1 in engine.sessions["s1"].processed
