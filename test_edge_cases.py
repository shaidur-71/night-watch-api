import pytest
from fastapi.testclient import TestClient
from main import app, engine
from validator import ACTIVE_SESSIONS

client = TestClient(app)


@pytest.fixture(autouse=True)
def reset_state():
    ACTIVE_SESSIONS.clear()
    engine.sessions.clear()


def env(ev_type: str, seq: int, session_id: str = "edge_s1", ts: str = "2026-12-10T23:00:00+06:00"):
    return {
        "session_id": session_id,
        "seq": seq,
        "type": ev_type,
        "ts": ts,
        "received_at": ts,
    }


def cust(avg_out: int = 1000):
    return {
        "id": "c1",
        "segment": "GENERAL",
        "age_band": "26-35",
        "account_age_days": 100,
        "last_active_days": 1,
        "avg_monthly_out": avg_out,
        "home_geo": "DHAKA",
    }


def start_sess(session_id: str = "edge_s1", rules=None, hold_cap: int = 1, gap_ms: int = 50):
    req = env("SESSION_START", 1, session_id=session_id)
    req["config"] = {
        "night_start": "22:00",
        "night_end": "06:00",
        "hold_capacity_per_hour": hold_cap,
        "gap_timeout_ms": gap_ms,
        "accounts": [
            {"account_id": "acc_1", "customer_id": "c1", "balance": 10000},
            {"account_id": "acc_2", "customer_id": "c2", "balance": 5000},
        ],
        "rules": rules or {"version": "v1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
    }
    return client.post("/decide", json=req)


def test_all_400_and_409_errors():
    # 1. MALFORMED_JSON
    r = client.post("/decide", content="{bad json", headers={"Content-Type": "application/json"})
    assert r.status_code == 400 and r.json() == {"error": "MALFORMED_JSON"}

    # 2. MISSING_FIELD
    r = client.post("/decide", json={"seq": 1, "type": "SESSION_START"})
    assert r.status_code == 400 and r.json() == {"error": "MISSING_FIELD"}

    # 3. INVALID_FIELD (bool as int)
    bad_seq = env("SESSION_START", True)  # type: ignore
    bad_seq["config"] = {}
    r = client.post("/decide", json=bad_seq)
    assert r.status_code == 400 and r.json() == {"error": "INVALID_FIELD"}

    # 4. UNKNOWN_TYPE
    r = client.post("/decide", json=env("NOT_A_TYPE", 1))
    assert r.status_code == 400 and r.json() == {"error": "UNKNOWN_TYPE"}

    # 5. UNKNOWN_SESSION
    r = client.post("/decide", json=env("SESSION_END", 1, session_id="no_such_sess"))
    assert r.status_code == 400 and r.json() == {"error": "UNKNOWN_SESSION"}

    # Start valid session
    assert start_sess().status_code == 200

    # 6. UNKNOWN_ACCOUNT
    tr = env("TRANSFER", 2)
    tr["customer"] = cust()
    tr["account_id"] = "acc_999"
    tr["amount"] = 100
    tr["rail"] = "NPSB"
    tr["device_id"] = "d1"
    tr["geo"] = "DHAKA"
    tr["counterparty"] = {"account_id": "ext_1", "bank": "B", "name": "N", "first_seen": None}
    r = client.post("/decide", json=tr)
    assert r.status_code == 400 and r.json() == {"error": "UNKNOWN_ACCOUNT"}

    # 7. PAYLOAD_MISMATCH (seq=1 with different config)
    r = start_sess(hold_cap=99)
    assert r.status_code == 409 and r.json() == {"error": "PAYLOAD_MISMATCH"}

    # 8. STALE_SEQ (send seq=3, wait gap_timeout, then send seq=2)
    sc = env("SALARY_CREDIT", 3)
    sc["customer"] = cust()
    sc["account_id"] = "acc_1"
    sc["amount"] = 100
    sc["source"] = "ACME"
    assert client.post("/decide", json=sc).status_code == 200

    sc2 = dict(sc, seq=2)
    r = client.post("/decide", json=sc2)
    assert r.status_code == 409 and r.json() == {"error": "STALE_SEQ"}


def test_verdict_confirmed_fraud_and_freeze_allows_salary():
    rules = {
        "version": "v1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R_HOLD",
                "priority": 1,
                "enabled": True,
                "text": "if sent by RTGS, then hold it for the analysts as mule activity, don't check any further rules",
            },
            {
                "id": "R_FREEZE",
                "priority": 2,
                "enabled": True,
                "text": "if counterparty.confirmed_fraud is true, then decline it as an account takeover and freeze the account, don't check any further rules",
            },
        ],
    }
    assert start_sess(rules=rules, hold_cap=5).status_code == 200

    # seq=2: RTGS transfer -> HOLD (balance 10000 -> 8000)
    tr = env("TRANSFER", 2)
    tr["customer"] = cust()
    tr["account_id"] = "acc_1"
    tr["amount"] = 2000
    tr["rail"] = "RTGS"
    tr["device_id"] = "d1"
    tr["geo"] = "DHAKA"
    tr["counterparty"] = {"account_id": "bad_cp", "bank": "B", "name": "N", "first_seen": None}
    r2 = client.post("/decide", json=tr)
    assert r2.status_code == 200 and r2.json()["decision"] == "HOLD" and r2.json()["balance_after"] == 8000

    # seq=3: ANALYST_VERDICT FRAUD -> releases 2000 back to acc_1 (balance 10000), marks bad_cp confirmed_fraud
    v = env("ANALYST_VERDICT", 3)
    v["ref_seq"] = 2
    v["verdict"] = "FRAUD"
    assert client.post("/decide", json=v).status_code == 200
    assert engine.sessions["edge_s1"].accounts["acc_1"]["balance"] == 10000

    # seq=4: NPSB transfer to bad_cp -> R_FREEZE matches -> DECLINE + FREEZE
    tr2 = dict(tr, seq=4, rail="NPSB")
    r4 = client.post("/decide", json=tr2)
    assert r4.status_code == 200
    assert r4.json()["decision"] == "DECLINE"
    assert r4.json()["actions"] == [{"type": "FREEZE", "account_id": "acc_1"}]

    # seq=5: Subsequent money-out -> ACCOUNT_FROZEN
    tr3 = dict(tr2, seq=5)
    tr3["counterparty"] = {"account_id": "good_cp", "bank": "B", "name": "N", "first_seen": None}
    r5 = client.post("/decide", json=tr3)
    assert r5.status_code == 200
    assert r5.json()["decision"] == "DECLINE"
    assert r5.json()["reason_codes"] == ["ACCOUNT_FROZEN"]

    # seq=6: SALARY_CREDIT still allowed on frozen account
    sc = env("SALARY_CREDIT", 6)
    sc["customer"] = cust()
    sc["account_id"] = "acc_1"
    sc["amount"] = 5000
    sc["source"] = "ACME"
    r6 = client.post("/decide", json=sc)
    assert r6.status_code == 200
    assert r6.json()["decision"] == "APPROVE"
    assert r6.json()["balance_after"] == 15000


def test_hold_capacity_exceeded():
    rules = {
        "version": "v1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R_HOLD",
                "priority": 1,
                "enabled": True,
                "text": "if sent by RTGS, then hold it for the analysts as mule activity, don't check any further rules",
            }
        ],
    }
    assert start_sess(rules=rules, hold_cap=1).status_code == 200

    tr = env("TRANSFER", 2)
    tr["customer"] = cust()
    tr["account_id"] = "acc_1"
    tr["amount"] = 1000
    tr["rail"] = "RTGS"
    tr["device_id"] = "d1"
    tr["geo"] = "DHAKA"
    tr["counterparty"] = {"account_id": "ext_1", "bank": "B", "name": "N", "first_seen": None}

    r2 = client.post("/decide", json=tr)
    assert r2.json()["decision"] == "HOLD"

    r3 = client.post("/decide", json=dict(tr, seq=3))
    assert r3.json()["decision"] == "APPROVE"
    assert r3.json()["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]


def test_complex_english_rule_phrasings():
    from compiler import compile_rule_text, evaluate_condition

    # contains_any, not_in, it is not the case that, the number 1, unknown fact
    r1 = compile_rule_text(
        "C1", 1, True,
        'if event.memo contains any of these, ignoring case: ["crypto", "urgent"], then hold it for the analysts as a social engineering scam, don\'t check any further rules'
    )
    assert evaluate_condition(r1["when"], {"event.memo": "URGENT transfer"}) is True
    assert evaluate_condition(r1["when"], {"event.memo": "rent"}) is False

    r2 = compile_rule_text(
        "C2", 2, True,
        "if it is not the case that f.out_count_10m is equal to the number 1, then approve it with no fraud reason, keep checking the rest"
    )
    assert evaluate_condition(r2["when"], {"f.out_count_10m": 0}) is True
    assert evaluate_condition(r2["when"], {"f.out_count_10m": 1}) is False

    r3 = compile_rule_text(
        "C3", 3, True,
        'if event.rail is none of ["RTGS", "BEFTN"], then approve it with no fraud reason, keep checking the rest'
    )
    assert evaluate_condition(r3["when"], {"event.rail": "NPSB"}) is True
    assert evaluate_condition(r3["when"], {"event.rail": "RTGS"}) is False

    # Unknown concept maps to unknown.* and evaluates as missing (False for eq/gt)
    r4 = compile_rule_text(
        "C4", 4, True,
        "if risk score is more than 80, then decline it as card testing, don't check any further rules"
    )
    assert r4["when"]["fact"].startswith("unknown.")
    assert evaluate_condition(r4["when"], {}) is False
