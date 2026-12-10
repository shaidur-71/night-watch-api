"""
Session state machine and 7-step decision pipeline for Night Watch.
"""

import asyncio
import time
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, List, Set, Tuple, Optional

from compiler import compile_ruleset, evaluate_condition, CompilationError
from features import compute_facts

DHAKA_TZ = timezone(timedelta(hours=6))
MONEY_IN_TYPES = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT_TYPES = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}


def _flatten_event_facts(event: Dict[str, Any]) -> Dict[str, Any]:
    """Flattens event.* fields for rule condition evaluation."""
    flat: Dict[str, Any] = {}

    def _walk(obj: Any, prefix: str):
        if isinstance(obj, dict):
            for k, v in obj.items():
                key = f"{prefix}.{k}"
                if isinstance(v, dict):
                    _walk(v, key)
                else:
                    flat[key] = v

    _walk(event, "event")
    return flat


class SessionState:
    def __init__(self, session_id: str, config: Dict[str, Any]):
        self.session_id = session_id
        self.config = config
        self.gap_timeout_ms: int = config.get("gap_timeout_ms", 1500)
        self.hold_capacity_per_hour: int = config.get("hold_capacity_per_hour", 0)

        # Accounts: account_id -> {"account_id": str, "customer_id": str, "balance": int}
        self.accounts: Dict[str, Dict[str, Any]] = {
            acc["account_id"]: dict(acc) for acc in config.get("accounts", [])
        }
        self.frozen_accounts: Set[str] = set()
        self.confirmed_fraud_cps: Set[str] = set()
        self.open_holds: Dict[int, Dict[str, Any]] = {}
        self.holds_used_in_dhaka_hour: Dict[Tuple[str, int], int] = {}

        self.ruleset_meta: Dict[str, Any] = config.get("rules", {})
        self.compiled_rules: List[Dict[str, Any]] = []

        self.history: List[Dict[str, Any]] = []
        self.processed: Dict[int, Tuple[Dict[str, Any], int, Dict[str, Any]]] = {}
        self.next_expected_seq: int = 1
        self.pending: Dict[int, asyncio.Event] = {}
        self.lock = asyncio.Lock()

    def _wake_next_pending(self):
        """Wakes up the next pending seq if it matches next_expected_seq."""
        ev = self.pending.get(self.next_expected_seq)
        if ev is not None:
            ev.set()

    def _advance_past_gap(self, target_seq: int):
        """Advances next_expected_seq to the smallest pending seq <= target_seq (or target_seq)."""
        candidates = [s for s in self.pending.keys() if self.next_expected_seq <= s <= target_seq]
        if candidates:
            self.next_expected_seq = min(candidates)
        else:
            self.next_expected_seq = target_seq
        self._wake_next_pending()


class NightWatchEngine:
    def __init__(self):
        self.sessions: Dict[str, SessionState] = {}

    async def process_event(self, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        session_id = payload["session_id"]
        seq = payload["seq"]
        ev_type = payload["type"]

        # 1. Session initialization on SESSION_START (seq == 1)
        if ev_type == "SESSION_START":
            if session_id not in self.sessions:
                session = SessionState(session_id, payload["config"])
                self.sessions[session_id] = session
            else:
                session = self.sessions[session_id]
        else:
            session = self.sessions.get(session_id)
            if session is None:
                return 400, {"error": "UNKNOWN_SESSION"}

        # 2. Idempotency & 409 Conflicts (checked before ordering)
        async with session.lock:
            if seq in session.processed:
                stored_payload, stored_status, stored_resp = session.processed[seq]
                if payload == stored_payload:
                    return stored_status, stored_resp
                return 409, {"error": "PAYLOAD_MISMATCH"}

            if seq < session.next_expected_seq:
                return 409, {"error": "STALE_SEQ"}

            # 3. Out-of-order sequencing
            if seq > session.next_expected_seq:
                wait_ev = asyncio.Event()
                session.pending[seq] = wait_ev
            else:
                wait_ev = None

        if wait_ev is not None:
            timeout_sec = max(0.05, session.gap_timeout_ms / 1000.0)
            try:
                await asyncio.wait_for(wait_ev.wait(), timeout=timeout_sec)
            except asyncio.TimeoutError:
                pass

            async with session.lock:
                session.pending.pop(seq, None)
                # Re-check idempotency / stale after waking
                if seq in session.processed:
                    stored_payload, stored_status, stored_resp = session.processed[seq]
                    if payload == stored_payload:
                        return stored_status, stored_resp
                    return 409, {"error": "PAYLOAD_MISMATCH"}
                if seq < session.next_expected_seq:
                    return 409, {"error": "STALE_SEQ"}
                if session.next_expected_seq < seq:
                    session._advance_past_gap(seq)

        # 4. Execute under session lock
        async with session.lock:
            # Final idempotency check
            if seq in session.processed:
                stored_payload, stored_status, stored_resp = session.processed[seq]
                if payload == stored_payload:
                    return stored_status, stored_resp
                return 409, {"error": "PAYLOAD_MISMATCH"}

            status_code, resp_body = self._execute_in_order(session, payload)
            session.processed[seq] = (payload, status_code, resp_body)
            if seq >= session.next_expected_seq:
                session.next_expected_seq = seq + 1
            session._wake_next_pending()
            return status_code, resp_body

    def _execute_in_order(self, session: SessionState, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        seq = payload["seq"]
        ev_type = payload["type"]

        # Handle SESSION_START compilation
        if ev_type == "SESSION_START":
            rules_obj = payload["config"].get("rules", {})
            if rules_obj and "rules" in rules_obj:
                try:
                    session.compiled_rules = compile_ruleset(rules_obj)
                    session.ruleset_meta = rules_obj
                except CompilationError:
                    return 422, {"error": "COMPILATION_FAILED"}
            else:
                session.compiled_rules = []
                session.ruleset_meta = rules_obj
            session.history.append(payload)
            return 200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}

        # Handle RULES_UPDATE compilation
        if ev_type == "RULES_UPDATE":
            rules_obj = payload["rules"]
            try:
                compiled = compile_ruleset(rules_obj)
            except CompilationError:
                return 422, {"error": "COMPILATION_FAILED"}
            session.compiled_rules = compiled
            session.ruleset_meta = rules_obj
            session.history.append(payload)
            return 200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}

        # Handle ANALYST_VERDICT
        if ev_type == "ANALYST_VERDICT":
            ref_seq = payload["ref_seq"]
            verdict = payload["verdict"]
            if ref_seq in session.open_holds:
                hold_info = session.open_holds.pop(ref_seq)
                amt = hold_info["amount"]
                sender_acc = hold_info["account_id"]
                if verdict == "FRAUD":
                    session.accounts[sender_acc]["balance"] += amt
                elif verdict == "LEGIT":
                    if hold_info.get("rail") == "INTERNAL" and hold_info.get("cp_account_id") in session.accounts:
                        session.accounts[hold_info["cp_account_id"]]["balance"] += amt

            if verdict == "FRAUD" and ref_seq in session.processed:
                ref_payload = session.processed[ref_seq][0]
                if ref_payload.get("type") == "TRANSFER":
                    cp_acc = (ref_payload.get("counterparty") or {}).get("account_id")
                    if cp_acc:
                        session.confirmed_fraud_cps.add(cp_acc)

            session.history.append(payload)
            return 200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}

        # Other non-money events
        if ev_type not in MONEY_IN_TYPES and ev_type not in MONEY_OUT_TYPES:
            session.history.append(payload)
            return 200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}

        account_id = payload["account_id"]
        amount = payload["amount"]

        # Step 1: Money In
        if ev_type in MONEY_IN_TYPES:
            session.accounts[account_id]["balance"] += amount
            session.history.append(payload)
            return 200, {
                "decision": "APPROVE",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
                "balance_after": session.accounts[account_id]["balance"],
                "explanation": "Approved incoming funds.",
            }

        # Step 2: Frozen Account
        if account_id in session.frozen_accounts:
            session.history.append(payload)
            return 200, {
                "decision": "DECLINE",
                "reason_codes": ["ACCOUNT_FROZEN"],
                "matched_rules": [],
                "actions": [],
                "balance_after": session.accounts[account_id]["balance"],
                "explanation": "Account is frozen.",
            }

        # Step 3: Insufficient Funds
        avail_bal = session.accounts[account_id]["balance"]
        if avail_bal < amount:
            session.history.append(payload)
            return 200, {
                "decision": "DECLINE",
                "reason_codes": ["INSUFFICIENT_FUNDS"],
                "matched_rules": [],
                "actions": [],
                "balance_after": avail_bal,
                "explanation": "Insufficient funds.",
            }

        # Step 4: Rule Engine
        enabled_rules = [r for r in session.compiled_rules if r.get("enabled", True)]
        enabled_rules.sort(key=lambda r: (r["priority"], r["id"]))

        needed_facts: Set[str] = set()
        for r in enabled_rules:
            needed_facts.update(r.get("referenced_facts", set()))

        facts = compute_facts(payload, session, needed_facts)
        context_facts = _flatten_event_facts(payload)
        context_facts.update(facts)

        matched_rules: List[str] = []
        matched_decisions: List[str] = []
        matched_reasons: List[str] = []
        should_freeze = False

        for r in enabled_rules:
            if evaluate_condition(r["when"], context_facts):
                matched_rules.append(r["id"])
                then_obj = r["then"]
                matched_decisions.append(then_obj["decision"])
                reason = then_obj["reason"]
                if reason not in matched_reasons:
                    matched_reasons.append(reason)
                if then_obj["decision"] == "DECLINE" and then_obj.get("freeze"):
                    should_freeze = True
                if r.get("stop"):
                    break

        if matched_rules:
            # Use the last matched rule's decision (or highest severity if needed; evaluation order)
            decision = matched_decisions[-1]
            reason_codes = matched_reasons if matched_reasons else ["NONE"]
        else:
            default_cfg = session.ruleset_meta.get("default", {})
            decision = default_cfg.get("decision", "APPROVE")
            reason_codes = [default_cfg.get("reason", "NONE")]

        # Step 5: Hold Capacity
        if decision == "HOLD":
            dt_dhaka = datetime.fromisoformat(payload["ts"]).astimezone(DHAKA_TZ)
            hour_key = (dt_dhaka.strftime("%Y-%m-%d"), dt_dhaka.hour)
            used = session.holds_used_in_dhaka_hour.get(hour_key, 0)
            if used < session.hold_capacity_per_hour:
                session.holds_used_in_dhaka_hour[hour_key] = used + 1
            else:
                decision = "APPROVE"
                reason_codes = ["HOLD_CAPACITY_EXCEEDED"]

        # Step 6: Freeze
        actions: List[Dict[str, Any]] = []
        if decision == "DECLINE" and should_freeze:
            actions = [{"type": "FREEZE", "account_id": account_id}]
            session.frozen_accounts.add(account_id)

        # Step 7: Apply & Store
        if decision == "APPROVE":
            session.accounts[account_id]["balance"] -= amount
            if ev_type == "TRANSFER" and payload.get("rail") == "INTERNAL":
                cp_acc = payload["counterparty"]["account_id"]
                if cp_acc in session.accounts:
                    session.accounts[cp_acc]["balance"] += amount
        elif decision == "HOLD":
            session.accounts[account_id]["balance"] -= amount
            cp_acc = (payload.get("counterparty") or {}).get("account_id") if ev_type == "TRANSFER" else None
            session.open_holds[seq] = {
                "account_id": account_id,
                "amount": amount,
                "rail": payload.get("rail"),
                "cp_account_id": cp_acc,
            }

        session.history.append(payload)
        balance_after = session.accounts[account_id]["balance"]

        return 200, {
            "decision": decision,
            "reason_codes": reason_codes,
            "matched_rules": matched_rules,
            "actions": actions,
            "balance_after": balance_after,
            "facts": facts,
            "explanation": f"Decision {decision} based on rules {matched_rules}." if matched_rules else f"Default decision {decision}.",
        }
