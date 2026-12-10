"""
Strict Request Validator for Night Watch API.
"""

from datetime import datetime
import re
from typing import Dict, Any, Tuple, Set, Optional

# Supported event types
VALID_TYPES: Set[str] = {
    "SESSION_START", "SESSION_END", "RULES_UPDATE", "LOGIN", "DEVICE_CHANGE",
    "SIM_SWAP", "PASSWORD_RESET", "BENEFICIARY_ADD", "TRANSFER", "MFS_CASHOUT",
    "CARD_TXN", "BILL_PAY", "SALARY_CREDIT", "REMITTANCE_IN", "ANALYST_VERDICT"
}

VALID_RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
VALID_ENTRY_MODES = {"ONLINE", "POS"}
VALID_SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
VALID_AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
VALID_VERDICTS = {"FRAUD", "LEGIT"}

# In-memory store for active session configurations: session_id -> dict of accounts {account_id: customer_id}
ACTIVE_SESSIONS: Dict[str, Dict[str, Any]] = {}

def is_iso8601(val: str) -> bool:
    if not isinstance(val, str):
        return False
    try:
        # Check standard ISO format parsing
        datetime.fromisoformat(val)
        return True
    except Exception:
        return False

def is_date_yyyy_mm_dd(val: str) -> bool:
    if not isinstance(val, str):
        return False
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", val):
        return False
    try:
        datetime.strptime(val, "%Y-%m-%d")
        return True
    except Exception:
        return False

def validate_field(data: Dict[str, Any], field: str, expected_type: type, allow_null: bool = False) -> Optional[str]:
    """
    Checks if a field exists and matches expected type without Python bool/int confusion.
    Returns error code string or None.
    """
    if field not in data:
        return "MISSING_FIELD"
    val = data[field]
    if val is None:
        if allow_null:
            return None
        return "MISSING_FIELD"
    
    # Python bool is a subclass of int, check explicitly
    if expected_type is int:
        if isinstance(val, bool) or not isinstance(val, int):
            return "INVALID_FIELD"
    elif expected_type is float:
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            return "INVALID_FIELD"
    elif expected_type is bool:
        if not isinstance(val, bool):
            return "INVALID_FIELD"
    else:
        if not isinstance(val, expected_type):
            return "INVALID_FIELD"
    return None

def validate_customer_block(customer: Any) -> Optional[str]:
    if customer is None:
        return "MISSING_FIELD"
    if not isinstance(customer, dict) or isinstance(customer, list):
        return "INVALID_FIELD"
    
    # Customer fields: id (str), segment (enum), age_band (enum), account_age_days (int), last_active_days (int), avg_monthly_out (int >= 0), home_geo (str)
    req_str_fields = ["id", "home_geo"]
    for f in req_str_fields:
        err = validate_field(customer, f, str)
        if err: return err
    
    err = validate_field(customer, "segment", str)
    if err: return err
    if customer["segment"] not in VALID_SEGMENTS:
        return "INVALID_FIELD"

    err = validate_field(customer, "age_band", str)
    if err: return err
    if customer["age_band"] not in VALID_AGE_BANDS:
        return "INVALID_FIELD"

    for f in ["account_age_days", "last_active_days"]:
        err = validate_field(customer, f, int)
        if err: return err

    err = validate_field(customer, "avg_monthly_out", int)
    if err: return err
    if customer["avg_monthly_out"] < 0:
        return "INVALID_FIELD"

    return None

def validate_sub_dict(data: Dict[str, Any], key: str, req_str_keys: list) -> Optional[str]:
    if key not in data:
        return "MISSING_FIELD"
    val = data[key]
    if val is None:
        return "MISSING_FIELD"
    if not isinstance(val, dict) or isinstance(val, list):
        return "INVALID_FIELD"
    for k in req_str_keys:
        err = validate_field(val, k, str)
        if err: return err
    return None

def validate_request(payload: Any) -> Tuple[bool, Optional[str], Optional[int]]:
    """
    Validates payload dict.
    Returns (is_valid, error_code, http_status_code).
    """
    if not isinstance(payload, dict) or isinstance(payload, list):
        return False, "MALFORMED_JSON", 400

    # 1. Envelope validation
    env_str_fields = ["session_id", "type", "ts", "received_at"]
    for f in env_str_fields:
        err = validate_field(payload, f, str)
        if err: return False, err, 400

    err = validate_field(payload, "seq", int)
    if err: return False, err, 400
    if payload["seq"] < 1:
        return False, "INVALID_FIELD", 400

    # Validate timestamps format
    if not is_iso8601(payload["ts"]) or not is_iso8601(payload["received_at"]):
        return False, "INVALID_FIELD", 400

    msg_type = payload["type"]
    if msg_type not in VALID_TYPES:
        return False, "UNKNOWN_TYPE", 400

    session_id = payload["session_id"]
    if msg_type != "SESSION_START" and session_id not in ACTIVE_SESSIONS:
        return False, "UNKNOWN_SESSION", 400

    # 2. Event type specific payload validation
    if msg_type == "SESSION_START":
        if "config" not in payload or payload["config"] is None:
            return False, "MISSING_FIELD", 400
        config = payload["config"]
        if not isinstance(config, dict) or isinstance(config, list):
            return False, "INVALID_FIELD", 400

        # Required in config: night_start, night_end, hold_capacity_per_hour int, gap_timeout_ms int, accounts list, rules object
        for f in ["night_start", "night_end"]:
            err = validate_field(config, f, str)
            if err: return False, err, 400

        for f in ["hold_capacity_per_hour", "gap_timeout_ms"]:
            err = validate_field(config, f, int)
            if err: return False, err, 400

        if "accounts" not in config or config["accounts"] is None:
            return False, "MISSING_FIELD", 400
        accounts = config["accounts"]
        if not isinstance(accounts, list):
            return False, "INVALID_FIELD", 400

        acc_map = {}
        for acc in accounts:
            if not isinstance(acc, dict) or isinstance(acc, list):
                return False, "INVALID_FIELD", 400
            for f in ["account_id", "customer_id"]:
                err = validate_field(acc, f, str)
                if err: return False, err, 400
            err = validate_field(acc, "balance", int)
            if err: return False, err, 400
            acc_map[acc["account_id"]] = acc

        if "rules" not in config or config["rules"] is None:
            return False, "MISSING_FIELD", 400
        rules = config["rules"]
        if not isinstance(rules, dict) or isinstance(rules, list):
            return False, "INVALID_FIELD", 400

        # Store session config on success
        ACTIVE_SESSIONS[session_id] = {
            "accounts": acc_map,
            "config": config
        }
        return True, None, 200

    elif msg_type == "SESSION_END":
        return True, None, 200

    elif msg_type == "RULES_UPDATE":
        if "rules" not in payload or payload["rules"] is None:
            return False, "MISSING_FIELD", 400
        rules = payload["rules"]
        if not isinstance(rules, dict) or isinstance(rules, list):
            return False, "INVALID_FIELD", 400
        err = validate_field(rules, "version", str)
        if err: return False, err, 400
        
        if "default" not in rules or rules["default"] is None:
            return False, "MISSING_FIELD", 400
        if not isinstance(rules["default"], dict) or isinstance(rules["default"], list):
            return False, "INVALID_FIELD", 400
        for f in ["decision", "reason"]:
            err = validate_field(rules["default"], f, str)
            if err: return False, err, 400

        if "rules" not in rules or rules["rules"] is None:
            return False, "MISSING_FIELD", 400
        r_list = rules["rules"]
        if not isinstance(r_list, list):
            return False, "INVALID_FIELD", 400
        for r in r_list:
            if not isinstance(r, dict) or isinstance(r, list):
                return False, "INVALID_FIELD", 400
            for f in ["id", "text"]:
                err = validate_field(r, f, str)
                if err: return False, err, 400
            err = validate_field(r, "priority", int)
            if err: return False, err, 400
            err = validate_field(r, "enabled", bool)
            if err: return False, err, 400
        return True, None, 200

    elif msg_type == "LOGIN":
        err = validate_customer_block(payload.get("customer"))
        if err: return False, err, 400
        for f in ["device_id", "geo"]:
            err = validate_field(payload, f, str)
            if err: return False, err, 400
        err = validate_field(payload, "success", bool)
        if err: return False, err, 400
        return True, None, 200

    elif msg_type == "DEVICE_CHANGE":
        err = validate_customer_block(payload.get("customer"))
        if err: return False, err, 400
        for f in ["old_device_id", "new_device_id"]:
            err = validate_field(payload, f, str)
            if err: return False, err, 400
        return True, None, 200

    elif msg_type == "SIM_SWAP":
        err = validate_customer_block(payload.get("customer"))
        if err: return False, err, 400
        return True, None, 200

    elif msg_type == "PASSWORD_RESET":
        err = validate_customer_block(payload.get("customer"))
        if err: return False, err, 400
        for f in ["device_id", "method"]:
            err = validate_field(payload, f, str)
            if err: return False, err, 400
        return True, None, 200

    elif msg_type == "BENEFICIARY_ADD":
        err = validate_customer_block(payload.get("customer"))
        if err: return False, err, 400
        err = validate_sub_dict(payload, "beneficiary", ["account_id", "bank", "name"])
        if err: return False, err, 400
        return True, None, 200

    elif msg_type == "TRANSFER":
        err = validate_customer_block(payload.get("customer"))
        if err: return False, err, 400
        err = validate_field(payload, "account_id", str)
        if err: return False, err, 400
        err = validate_field(payload, "amount", int)
        if err: return False, err, 400
        if payload["amount"] <= 0:
            return False, "INVALID_FIELD", 400

        err = validate_field(payload, "rail", str)
        if err: return False, err, 400
        if payload["rail"] not in VALID_RAILS:
            return False, "INVALID_FIELD", 400

        for f in ["device_id", "geo"]:
            err = validate_field(payload, f, str)
            if err: return False, err, 400

        # Counterparty check: account_id, bank, name strings and first_seen which is YYYY-MM-DD str or null - key MUST be present
        if "counterparty" not in payload or payload["counterparty"] is None:
            return False, "MISSING_FIELD", 400
        cp = payload["counterparty"]
        if not isinstance(cp, dict) or isinstance(cp, list):
            return False, "INVALID_FIELD", 400

        for f in ["account_id", "bank", "name"]:
            err = validate_field(cp, f, str)
            if err: return False, err, 400

        if "first_seen" not in cp:
            return False, "MISSING_FIELD", 400
        fs_val = cp["first_seen"]
        if fs_val is not None:
            if not is_date_yyyy_mm_dd(fs_val):
                return False, "INVALID_FIELD", 400

        # Optional memo
        if "memo" in payload and payload["memo"] is not None:
            if not isinstance(payload["memo"], str):
                return False, "INVALID_FIELD", 400

        # Account existence checks
        session_accounts = ACTIVE_SESSIONS[session_id]["accounts"]
        if payload["account_id"] not in session_accounts:
            return False, "UNKNOWN_ACCOUNT", 400
        if payload["rail"] == "INTERNAL":
            if cp["account_id"] not in session_accounts:
                return False, "UNKNOWN_ACCOUNT", 400

        return True, None, 200

    elif msg_type == "MFS_CASHOUT":
        err = validate_customer_block(payload.get("customer"))
        if err: return False, err, 400
        err = validate_field(payload, "account_id", str)
        if err: return False, err, 400
        err = validate_field(payload, "amount", int)
        if err: return False, err, 400
        if payload["amount"] <= 0:
            return False, "INVALID_FIELD", 400
        for f in ["agent_id", "geo"]:
            err = validate_field(payload, f, str)
            if err: return False, err, 400
        if "memo" in payload and payload["memo"] is not None:
            if not isinstance(payload["memo"], str):
                return False, "INVALID_FIELD", 400

        session_accounts = ACTIVE_SESSIONS[session_id]["accounts"]
        if payload["account_id"] not in session_accounts:
            return False, "UNKNOWN_ACCOUNT", 400
        return True, None, 200

    elif msg_type == "CARD_TXN":
        err = validate_customer_block(payload.get("customer"))
        if err: return False, err, 400
        err = validate_field(payload, "account_id", str)
        if err: return False, err, 400
        err = validate_field(payload, "amount", int)
        if err: return False, err, 400
        if payload["amount"] <= 0:
            return False, "INVALID_FIELD", 400
        err = validate_field(payload, "card_id", str)
        if err: return False, err, 400

        err = validate_sub_dict(payload, "merchant", ["id", "category", "country"])
        if err: return False, err, 400

        err = validate_field(payload, "entry_mode", str)
        if err: return False, err, 400
        if payload["entry_mode"] not in VALID_ENTRY_MODES:
            return False, "INVALID_FIELD", 400

        session_accounts = ACTIVE_SESSIONS[session_id]["accounts"]
        if payload["account_id"] not in session_accounts:
            return False, "UNKNOWN_ACCOUNT", 400
        return True, None, 200

    elif msg_type == "BILL_PAY":
        err = validate_customer_block(payload.get("customer"))
        if err: return False, err, 400
        err = validate_field(payload, "account_id", str)
        if err: return False, err, 400
        err = validate_field(payload, "amount", int)
        if err: return False, err, 400
        if payload["amount"] <= 0:
            return False, "INVALID_FIELD", 400
        err = validate_field(payload, "biller_category", str)
        if err: return False, err, 400

        session_accounts = ACTIVE_SESSIONS[session_id]["accounts"]
        if payload["account_id"] not in session_accounts:
            return False, "UNKNOWN_ACCOUNT", 400
        return True, None, 200

    elif msg_type == "SALARY_CREDIT":
        err = validate_customer_block(payload.get("customer"))
        if err: return False, err, 400
        err = validate_field(payload, "account_id", str)
        if err: return False, err, 400
        err = validate_field(payload, "amount", int)
        if err: return False, err, 400
        if payload["amount"] <= 0:
            return False, "INVALID_FIELD", 400
        err = validate_field(payload, "source", str)
        if err: return False, err, 400

        session_accounts = ACTIVE_SESSIONS[session_id]["accounts"]
        if payload["account_id"] not in session_accounts:
            return False, "UNKNOWN_ACCOUNT", 400
        return True, None, 200

    elif msg_type == "REMITTANCE_IN":
        err = validate_customer_block(payload.get("customer"))
        if err: return False, err, 400
        err = validate_field(payload, "account_id", str)
        if err: return False, err, 400
        err = validate_field(payload, "amount", int)
        if err: return False, err, 400
        if payload["amount"] <= 0:
            return False, "INVALID_FIELD", 400
        err = validate_field(payload, "source_country", str)
        if err: return False, err, 400

        session_accounts = ACTIVE_SESSIONS[session_id]["accounts"]
        if payload["account_id"] not in session_accounts:
            return False, "UNKNOWN_ACCOUNT", 400
        return True, None, 200

    elif msg_type == "ANALYST_VERDICT":
        err = validate_field(payload, "ref_seq", int)
        if err: return False, err, 400
        err = validate_field(payload, "verdict", str)
        if err: return False, err, 400
        if payload["verdict"] not in VALID_VERDICTS:
            return False, "INVALID_FIELD", 400
        return True, None, 200

    return False, "UNKNOWN_TYPE", 400
