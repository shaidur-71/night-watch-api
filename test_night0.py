import json
import os
import pytest
import httpx
from main import app, engine
from validator import ACTIVE_SESSIONS

NIGHT0_PATH = os.path.join(os.path.dirname(__file__), "Night_Watch_Night_0.json")


@pytest.fixture(autouse=True)
def clear_sessions():
    ACTIVE_SESSIONS.clear()
    engine.sessions.clear()


@pytest.mark.anyio
async def test_replay_night_0():
    if not os.path.exists(NIGHT0_PATH):
        pytest.skip("Night_Watch_Night_0.json not found in project directory")

    with open(NIGHT0_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    deliveries = data["deliveries"] if isinstance(data, dict) else data

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        failures = []
        for idx, item in enumerate(deliveries):
            req_body = item.get("request", item.get("event", item))
            expected = item.get("expected", {})
            expected_status = expected.get("status", item.get("status", 200))
            expected_body = expected.get("body", item.get("body", {}))
            seq = req_body.get("seq", idx)

            resp = await client.post("/decide", json=req_body)
            actual_status = resp.status_code
            actual_body = resp.json()

            diffs = []
            if actual_status != expected_status:
                diffs.append(f"status: expected {expected_status}, got {actual_status}")

            for field in ("decision", "reason_codes", "matched_rules", "actions", "balance_after"):
                if field in expected_body and actual_body.get(field) != expected_body[field]:
                    diffs.append(f"{field}: expected {expected_body[field]!r}, got {actual_body.get(field)!r}")

            if "facts" in expected_body:
                exp_facts = expected_body["facts"]
                act_facts = actual_body.get("facts", {})
                for k, v in exp_facts.items():
                    if k not in act_facts or act_facts[k] != v:
                        diffs.append(f"facts[{k!r}]: expected {v!r}, got {act_facts.get(k)!r}")

            if diffs:
                msg = f"FAIL seq={seq} (delivery #{idx}): " + "; ".join(diffs)
                print(msg)
                failures.append(msg)
            else:
                print(f"PASS seq={seq} (delivery #{idx})")

        assert not failures, "\n".join(failures)
