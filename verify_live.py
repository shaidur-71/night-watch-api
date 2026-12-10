"""
Live deployment verifier for Night Watch API.
Usage: python verify_live.py <BASE_URL>
Example: python verify_live.py https://my-app.onrender.com
"""

import json
import os
import sys
import httpx


def main():
    if len(sys.argv) < 2:
        print("Usage: python verify_live.py <BASE_URL>")
        sys.exit(1)

    base_url = sys.argv[1].rstrip("/")
    night0_path = os.path.join(os.path.dirname(__file__), "Night_Watch_Night_0.json")
    if not os.path.exists(night0_path):
        print(f"ERROR: {night0_path} not found.")
        sys.exit(1)

    with open(night0_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    deliveries = data["deliveries"] if isinstance(data, dict) else data

    with httpx.Client(base_url=base_url, timeout=90.0) as client:
        # 1. Check /health
        print(f"Checking GET {base_url}/health ...")
        h_resp = client.get("/health")
        if h_resp.status_code != 200 or h_resp.json() != {"status": "ok"}:
            print(f"FAIL /health: status={h_resp.status_code}, body={h_resp.text}")
            sys.exit(1)
        print("PASS /health -> 200 {'status': 'ok'}")

        # 2. Replay Night_Watch_Night_0.json
        failures = []
        for idx, item in enumerate(deliveries):
            req_body = item.get("request", item.get("event", item))
            expected = item.get("expected", {})
            expected_status = expected.get("status", item.get("status", 200))
            expected_body = expected.get("body", item.get("body", {}))
            seq = req_body.get("seq", idx)

            resp = client.post("/decide", json=req_body)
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

        if failures:
            print("\nLIVE VERIFICATION FAILED!")
            sys.exit(1)

        print("\nALL LIVE CHECKS PASSED — READY FOR SUBMISSION!")


if __name__ == "__main__":
    main()
