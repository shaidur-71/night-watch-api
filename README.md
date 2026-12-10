# Night Watch — Real-Time Banking Fraud Rule Engine

Submission for **BYTE CITY AI Hackathon (RUET CSE Fest 2K27) — Mission 01: Night Watch**.

## Problem Overview

Night Watch is a real-time banking fraud rule engine API that processes isolated overnight banking sessions (`seq = 1..N`), evaluates natural-English fraud rules against live transaction streams and rolling historical features, and enforces strict bank ledger, hold-capacity, idempotency, and out-of-order sequencing guarantees.

## System Architecture

1. **Strict Request Validation (`validator.py`, `schemas.py`)**:
   - Validates envelope fields (`session_id`, `seq >= 1`, `type`, ISO-8601 `ts` & `received_at`) and all 15 event types, ignoring unknown extra fields.
   - Rejects `bool` for `int` fields and enforces `counterparty.first_seen` key presence.
   - Returns HTTP `400` (`MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`) without consuming `seq` or mutating state.

2. **Deterministic English Rule Compiler (`compiler.py`)**:
   - Compiles natural-English rules into structured ASTs (`all`, `any`, `not`, and leaf predicates) with strict JSON type-safe evaluation (`evaluate_condition`).
   - Extracts `referenced_facts` (`f.*` and built-in facts, excluding `event.*`) for on-demand computation.
   - Raises `CompilationError` (`422 COMPILATION_FAILED`, consuming `seq`) on unparseable rules.

3. **Rolling Time-Window Feature Engine (`features.py`)**:
   - Computes built-in facts (`account.balance`, `txn.hour`, `txn.geo_is_home`, `txn.amount_pct_of_monthly_avg`, `counterparty.*`) and historical `f.*` features on demand for `needed_facts`.
   - Uses Dhaka time (`UTC+06:00`), inclusive `[t - W*60, t]` windows, and `(type(val), val)` distinctness tracking.

4. **Session State Machine & Bank Ledger (`engine.py`, `main.py`)**:
   - **Per-Session Async Locking**: Isolates each `session_id` with an `asyncio.Lock` to prevent race conditions during concurrent bursts.
   - **Out-of-Order `seq` Gap Buffer**: Buffers `seq > next_expected_seq` using `asyncio.Event` up to `gap_timeout_ms` (default `1500ms`), skipping missing gaps on timeout and returning `409 STALE_SEQ` on late arrivals.
   - **Idempotency**: Returns exact stored `(status, body)` for duplicate `seq` with identical payload, or `409 PAYLOAD_MISMATCH` if payload differs.
   - **7-Step Money Pipeline**: Money In -> Frozen Account -> Insufficient Funds -> Rule Engine -> Hold Capacity -> Freeze Actions -> Ledger & History Update.

## API Contract

- `GET /health` -> `200 {"status": "ok"}`
- `POST /decide` -> Processes any of the 15 event types and returns `200` (with `decision`, `reason_codes`, `matched_rules`, `actions`, and `balance_after` / `facts` / `explanation` on money events), `400`, `409`, or `422`.

## Local Setup & Testing

```bash
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8000
```

Run the full test suite:

```bash
pytest
```

## Live Deployment Verification

```bash
python verify_live.py https://<your-deployed-url>
```

## Tech Stack & Open-Source Credits

- **Language & Runtime**: Python 3
- **Web Framework & Server**: FastAPI, Uvicorn (single worker for shared in-memory session state), Pydantic
- **Testing & HTTP Client**: pytest, httpx
- **Hosting**: Render (Free Web Service)

## AI Tools Used

- **AI Coding Assistants**: Google Antigravity, Gemini (used for architecture design, code generation, test suite creation, and debugging).
- **Runtime AI**: The deployed API uses a deterministic natural-English rule compiler with zero external LLM API calls at runtime for guaranteed sub-second latency and reliability.
