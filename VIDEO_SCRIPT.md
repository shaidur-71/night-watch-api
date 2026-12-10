# Night Watch — 2-Minute Explanation Video Script

**Target Duration:** 2:00 – 2:30  
**Goal:** Walk through our Night Watch architecture, key engineering decisions, and live verification.

---

### [0:00 – 0:20] Introduction & Problem
- "Hi everyone, this is our submission for **RUET CSE Fest 2K27 — Mission 01: Night Watch**, a real-time banking fraud rule engine built with Python, FastAPI, and Uvicorn."
- "The system processes isolated overnight banking sessions (`seq = 1..N`), compiles natural-English fraud rules on the fly, computes rolling time-window features, and enforces strict bank ledger and concurrency guarantees."

### [0:20 – 0:50] Validation & English Rule Compiler (`validator.py`, `compiler.py`)
- *(Show `validator.py`)*: "In `validator.py`, `validate_request` enforces strict JSON types across all 15 event types—explicitly rejecting `bool` for `int` fields and checking `counterparty.first_seen`—returning `400` errors without consuming `seq`."
- *(Show `compiler.py`)*: "In `compiler.py`, `compile_ruleset` and `parse_condition_expr` deterministically compile natural-English rules into ASTs, extracting `referenced_facts` for on-demand computation and raising `CompilationError` (`422`) on invalid rules."

### [0:50 – 1:25] Feature Engine & Session State Machine (`features.py`, `engine.py`)
- *(Show `features.py`)*: "In `features.py`, `compute_facts` computes only the `needed_facts` referenced by enabled rules, using Dhaka time (`+06:00`) and inclusive `[t - W*60, t]` windows."
- *(Show `engine.py`)*: "In `engine.py`, `NightWatchEngine.process_event` uses a per-session `asyncio.Lock` and `asyncio.Event` gap buffer (`gap_timeout_ms`) to handle out-of-order deliveries, idempotency (`PAYLOAD_MISMATCH` / `STALE_SEQ`), and the 7-step money pipeline including hold capacity, account freezing, and `ANALYST_VERDICT`."

### [1:25 – 2:10] Live Deployment Verification (`verify_live.py`)
- *(Switch to terminal)*: "Now let's run `verify_live.py` against our live deployed URL:"
  ```bash
  python verify_live.py https://<your-deployed-url>
  ```
- *(Show output)*: "It verifies `GET /health` returns `200 {"status": "ok"}`, then replays `Night_Watch_Night_0.json` in exact order, checking every `decision`, `reason_codes`, `matched_rules`, `actions`, `balance_after`, and `facts`—ending with `ALL LIVE CHECKS PASSED — READY FOR SUBMISSION!`."

### [2:10 – 2:20] Closing
- "That's our Night Watch API. Thank you!"
