"""
Feature computation module for Night Watch fraud rule engine.
Computes Built-in Facts and Historical Features (f.*) on demand for needed_facts.
"""

from datetime import datetime, timezone, timedelta
from typing import Dict, Any, Set, Optional, List, Tuple

DHAKA_TZ = timezone(timedelta(hours=6))
MONEY_OUT_TYPES = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}


def _parse_ts_sec(ts_str: str) -> float:
    return datetime.fromisoformat(ts_str).timestamp()


def _parse_dhaka_dt(ts_str: str) -> datetime:
    dt = datetime.fromisoformat(ts_str)
    return dt.astimezone(DHAKA_TZ)


def _get_customer_id(ev: Dict[str, Any]) -> Optional[str]:
    cust = ev.get("customer")
    if isinstance(cust, dict):
        return cust.get("id")
    return None


def _get_cp_account_id(ev: Dict[str, Any]) -> Optional[str]:
    cp = ev.get("counterparty")
    if isinstance(cp, dict):
        return cp.get("account_id")
    return None


def _in_window(past_t: float, t: float, window_mins: int) -> bool:
    return (t - window_mins * 60) <= past_t <= t


def compute_facts(event: Dict[str, Any], session_state: Any, needed_facts: Set[str]) -> Dict[str, Any]:
    """
    Computes ONLY the keys present in needed_facts.
    Returns a dict mapping each requested fact name to its computed value (or None).
    """
    if not needed_facts:
        return {}

    result: Dict[str, Any] = {}
    ev_type = event.get("type")
    t = _parse_ts_sec(event["ts"])
    dt_dhaka = _parse_dhaka_dt(event["ts"])

    # Extract session_state attributes (supports both dict and object)
    if isinstance(session_state, dict):
        history: List[Dict[str, Any]] = session_state.get("history", [])
        accounts: Dict[str, Dict[str, Any]] = session_state.get("accounts", {})
        confirmed_fraud_cps: Set[str] = session_state.get("confirmed_fraud_cps", set())
    else:
        history = getattr(session_state, "history", [])
        accounts = getattr(session_state, "accounts", {})
        confirmed_fraud_cps = getattr(session_state, "confirmed_fraud_cps", set())

    account_id = event.get("account_id")
    customer_id = _get_customer_id(event)
    card_id = event.get("card_id")
    device_id = event.get("device_id")
    cp_account_id = _get_cp_account_id(event)

    # Precompute past timestamps once if needed
    # (history is in ascending seq order)
    def iter_history_rev():
        for past in reversed(history):
            yield past, _parse_ts_sec(past["ts"])

    for fact in needed_facts:
        # 1. Built-in Facts
        if fact == "account.balance":
            if ev_type in MONEY_OUT_TYPES and account_id in accounts:
                result[fact] = accounts[account_id].get("balance")
            else:
                result[fact] = None

        elif fact == "txn.hour":
            if ev_type in MONEY_OUT_TYPES:
                result[fact] = dt_dhaka.hour
            else:
                result[fact] = None

        elif fact == "txn.geo_is_home":
            if ev_type in {"TRANSFER", "MFS_CASHOUT"}:
                cust = event.get("customer") or {}
                result[fact] = (event.get("geo") == cust.get("home_geo"))
            else:
                result[fact] = None

        elif fact == "txn.amount_pct_of_monthly_avg":
            if ev_type in MONEY_OUT_TYPES:
                cust = event.get("customer") or {}
                avg_out = cust.get("avg_monthly_out", 0)
                result[fact] = (event["amount"] * 100) // max(1, avg_out)
            else:
                result[fact] = None

        elif fact == "counterparty.is_new":
            if ev_type == "TRANSFER":
                cp = event.get("counterparty") or {}
                result[fact] = (cp.get("first_seen") is None)
            else:
                result[fact] = None

        elif fact == "counterparty.first_seen_days":
            if ev_type == "TRANSFER":
                cp = event.get("counterparty") or {}
                fs = cp.get("first_seen")
                if fs is None:
                    result[fact] = None
                else:
                    fs_date = datetime.strptime(fs, "%Y-%m-%d").date()
                    result[fact] = (dt_dhaka.date() - fs_date).days
            else:
                result[fact] = None

        elif fact == "counterparty.confirmed_fraud":
            if ev_type == "TRANSFER" and cp_account_id is not None:
                result[fact] = (cp_account_id in confirmed_fraud_cps)
            else:
                result[fact] = None

        elif fact == "counterparty.mins_since_beneficiary_add":
            if ev_type == "TRANSFER" and customer_id is not None and cp_account_id is not None:
                found_mins = None
                for past, pt in iter_history_rev():
                    if past.get("type") == "BENEFICIARY_ADD" and _get_customer_id(past) == customer_id:
                        ben = past.get("beneficiary") or {}
                        if ben.get("account_id") == cp_account_id:
                            found_mins = int((t - pt) // 60)
                            break
                result[fact] = found_mins
            else:
                result[fact] = None

        # 2. Historical Features (f.*)
        elif fact == "f.agents_90m":
            if account_id is None:
                result[fact] = None
            else:
                distinct_vals: Set[Tuple[type, Any]] = set()
                for past, pt in iter_history_rev():
                    if past.get("type") == "MFS_CASHOUT" and past.get("account_id") == account_id and _in_window(pt, t, 90):
                        ag = past.get("agent_id")
                        if ag is not None:
                            distinct_vals.add((type(ag), ag))
                if ev_type == "MFS_CASHOUT":
                    ag = event.get("agent_id")
                    if ag is not None:
                        distinct_vals.add((type(ag), ag))
                result[fact] = len(distinct_vals)

        elif fact == "f.bills_20m":
            if account_id is None:
                result[fact] = None
            else:
                cnt = 0
                for past, pt in iter_history_rev():
                    if past.get("type") == "BILL_PAY" and past.get("account_id") == account_id and _in_window(pt, t, 20):
                        cnt += 1
                result[fact] = cnt

        elif fact in ("f.card_30m", "f.card_cnt_5m", "f.card_count_10m", "f.card_txn_15m"):
            win_map = {"f.card_30m": 30, "f.card_cnt_5m": 5, "f.card_count_10m": 10, "f.card_txn_15m": 15}
            w = win_map[fact]
            if card_id is None:
                result[fact] = None
            else:
                cnt = 0
                for past, pt in iter_history_rev():
                    if past.get("type") == "CARD_TXN" and past.get("card_id") == card_id and _in_window(pt, t, w):
                        cnt += 1
                result[fact] = cnt

        elif fact == "f.card_max_120m":
            if card_id is None:
                result[fact] = None
            else:
                max_val = None
                for past, pt in iter_history_rev():
                    if past.get("type") == "CARD_TXN" and past.get("card_id") == card_id and _in_window(pt, t, 120):
                        amt = past.get("amount")
                        if amt is not None:
                            max_val = amt if max_val is None else max(max_val, amt)
                if ev_type == "CARD_TXN":
                    amt = event.get("amount")
                    if amt is not None:
                        max_val = amt if max_val is None else max(max_val, amt)
                result[fact] = max_val

        elif fact == "f.card_max_30m":
            if card_id is None:
                result[fact] = None
            else:
                max_val = None
                for past, pt in iter_history_rev():
                    if past.get("type") == "CARD_TXN" and past.get("card_id") == card_id and _in_window(pt, t, 30):
                        amt = past.get("amount")
                        if amt is not None:
                            max_val = amt if max_val is None else max(max_val, amt)
                result[fact] = max_val

        elif fact == "f.cash_count_60m":
            if customer_id is None:
                result[fact] = None
            else:
                cnt = 0
                for past, pt in iter_history_rev():
                    if past.get("type") == "MFS_CASHOUT" and _get_customer_id(past) == customer_id and _in_window(pt, t, 60):
                        cnt += 1
                result[fact] = cnt

        elif fact == "f.cash_max_45m":
            if account_id is None:
                result[fact] = None
            else:
                max_val = None
                for past, pt in iter_history_rev():
                    if past.get("type") == "MFS_CASHOUT" and past.get("account_id") == account_id and _in_window(pt, t, 45):
                        amt = past.get("amount")
                        if amt is not None:
                            max_val = amt if max_val is None else max(max_val, amt)
                result[fact] = max_val

        elif fact == "f.cashouts_10m":
            if account_id is None:
                result[fact] = None
            else:
                cnt = 0
                for past, pt in iter_history_rev():
                    if past.get("type") == "MFS_CASHOUT" and past.get("account_id") == account_id and _in_window(pt, t, 10):
                        cnt += 1
                result[fact] = cnt

        elif fact == "f.cp_senders_30m":
            if cp_account_id is None:
                result[fact] = None
            else:
                distinct_vals = set()
                for past, pt in iter_history_rev():
                    if past.get("type") == "TRANSFER" and _get_cp_account_id(past) == cp_account_id and _in_window(pt, t, 30):
                        acc = past.get("account_id")
                        if acc is not None:
                            distinct_vals.add((type(acc), acc))
                if ev_type == "TRANSFER" and account_id is not None:
                    distinct_vals.add((type(account_id), account_id))
                result[fact] = len(distinct_vals)

        elif fact == "f.cust_amt_60m":
            if customer_id is None:
                result[fact] = None
            else:
                total = 0
                for past, pt in iter_history_rev():
                    if past.get("type") in ("TRANSFER", "LOGIN") and _get_customer_id(past) == customer_id and _in_window(pt, t, 60):
                        amt = past.get("amount")
                        if amt is not None:
                            total += amt
                result[fact] = total

        elif fact == "f.dev_big_60m":
            if device_id is None:
                result[fact] = None
            else:
                cnt = 0
                for past, pt in iter_history_rev():
                    if past.get("type") in ("TRANSFER", "MFS_CASHOUT") and past.get("device_id") == device_id and _in_window(pt, t, 60):
                        amt = past.get("amount")
                        if amt is not None and amt >= 10000:
                            cnt += 1
                result[fact] = cnt

        elif fact == "f.dev_fail_30m":
            if device_id is None:
                result[fact] = None
            else:
                cnt = 0
                for past, pt in iter_history_rev():
                    if past.get("type") == "LOGIN" and past.get("device_id") == device_id and past.get("success") is False and _in_window(pt, t, 30):
                        cnt += 1
                result[fact] = cnt

        elif fact == "f.dev_people_60m":
            if device_id is None:
                result[fact] = None
            else:
                distinct_vals = set()
                for past, pt in iter_history_rev():
                    if past.get("type") in ("LOGIN", "TRANSFER") and past.get("device_id") == device_id and _in_window(pt, t, 60):
                        cid = _get_customer_id(past)
                        if cid is not None:
                            distinct_vals.add((type(cid), cid))
                result[fact] = len(distinct_vals)

        elif fact == "f.devices_60m":
            if customer_id is None:
                result[fact] = None
            else:
                distinct_vals = set()
                for past, pt in iter_history_rev():
                    if past.get("type") == "LOGIN" and _get_customer_id(past) == customer_id and _in_window(pt, t, 60):
                        did = past.get("device_id")
                        if did is not None:
                            distinct_vals.add((type(did), did))
                result[fact] = len(distinct_vals)

        elif fact in ("f.failed_25m", "f.failed_logins_20m", "f.failed_logins_30m", "f.failed_logins_45m", "f.failed_logins_60m"):
            win_map = {
                "f.failed_25m": 25,
                "f.failed_logins_20m": 20,
                "f.failed_logins_30m": 30,
                "f.failed_logins_45m": 45,
                "f.failed_logins_60m": 60,
            }
            w = win_map[fact]
            if customer_id is None:
                result[fact] = None
            else:
                cnt = 0
                for past, pt in iter_history_rev():
                    if past.get("type") == "LOGIN" and _get_customer_id(past) == customer_id and past.get("success") is False and _in_window(pt, t, w):
                        cnt += 1
                result[fact] = cnt

        elif fact == "f.last_memo":
            if account_id is None:
                result[fact] = None
            else:
                found = None
                for past, _ in iter_history_rev():
                    if past.get("type") == "TRANSFER" and past.get("account_id") == account_id:
                        found = past.get("memo")
                        break
                result[fact] = found

        elif fact == "f.last_out_memo":
            if account_id is None:
                result[fact] = None
            else:
                found = None
                for past, _ in iter_history_rev():
                    if past.get("type") in ("TRANSFER", "MFS_CASHOUT") and past.get("account_id") == account_id:
                        found = past.get("memo")
                        break
                result[fact] = found

        elif fact == "f.last_reset_method":
            if customer_id is None:
                result[fact] = None
            else:
                found = None
                for past, _ in iter_history_rev():
                    if past.get("type") == "PASSWORD_RESET" and _get_customer_id(past) == customer_id:
                        found = past.get("method")
                        break
                result[fact] = found

        elif fact == "f.mins_since_device_change":
            if customer_id is None:
                result[fact] = None
            else:
                found = None
                for past, pt in iter_history_rev():
                    if past.get("type") == "DEVICE_CHANGE" and _get_customer_id(past) == customer_id:
                        found = int((t - pt) // 60)
                        break
                result[fact] = found

        elif fact == "f.mins_since_fail":
            if customer_id is None:
                result[fact] = None
            else:
                found = None
                for past, pt in iter_history_rev():
                    if past.get("type") == "LOGIN" and _get_customer_id(past) == customer_id and past.get("success") is False:
                        found = int((t - pt) // 60)
                        break
                result[fact] = found

        elif fact == "f.mins_since_login":
            if customer_id is None:
                result[fact] = None
            else:
                found = None
                for past, pt in iter_history_rev():
                    if past.get("type") == "LOGIN" and _get_customer_id(past) == customer_id and past.get("success") is True:
                        found = int((t - pt) // 60)
                        break
                result[fact] = found

        elif fact == "f.mins_since_out":
            if account_id is None:
                result[fact] = None
            else:
                found = None
                for past, pt in iter_history_rev():
                    if past.get("type") in MONEY_OUT_TYPES and past.get("account_id") == account_id:
                        found = int((t - pt) // 60)
                        break
                result[fact] = found

        elif fact == "f.mins_since_reset":
            if customer_id is None:
                result[fact] = None
            else:
                found = None
                for past, pt in iter_history_rev():
                    if past.get("type") == "PASSWORD_RESET" and _get_customer_id(past) == customer_id:
                        found = int((t - pt) // 60)
                        break
                result[fact] = found

        elif fact == "f.mins_since_sim_swap":
            if customer_id is None:
                result[fact] = None
            else:
                found = None
                for past, pt in iter_history_rev():
                    if past.get("type") == "SIM_SWAP" and _get_customer_id(past) == customer_id:
                        found = int((t - pt) // 60)
                        break
                result[fact] = found

        elif fact == "f.new_device":
            if customer_id is None:
                result[fact] = None
            else:
                found = None
                for past, _ in iter_history_rev():
                    if past.get("type") == "DEVICE_CHANGE" and _get_customer_id(past) == customer_id:
                        found = past.get("new_device_id")
                        break
                result[fact] = found

        elif fact in ("f.out_cnt_60m", "f.out_count_10m", "f.out_count_15m", "f.out_count_20m", "f.out_count_25m", "f.out_count_30m"):
            win_map = {
                "f.out_cnt_60m": 60,
                "f.out_count_10m": 10,
                "f.out_count_15m": 15,
                "f.out_count_20m": 20,
                "f.out_count_25m": 25,
                "f.out_count_30m": 30,
            }
            w = win_map[fact]
            if account_id is None:
                result[fact] = None
            else:
                cnt = 0
                for past, pt in iter_history_rev():
                    if past.get("type") in MONEY_OUT_TYPES and past.get("account_id") == account_id and _in_window(pt, t, w):
                        cnt += 1
                result[fact] = cnt

        elif fact == "f.out_new_sum_90m":
            if account_id is None:
                result[fact] = None
            else:
                total = 0
                for past, pt in iter_history_rev():
                    if past.get("type") == "TRANSFER" and past.get("account_id") == account_id and _in_window(pt, t, 90):
                        cp = past.get("counterparty") or {}
                        if cp.get("first_seen") is None:
                            amt = past.get("amount")
                            if amt is not None:
                                total += amt
                result[fact] = total

        elif fact == "f.out_sum_30m_inc":
            if account_id is None:
                result[fact] = None
            else:
                total = 0
                for past, pt in iter_history_rev():
                    if past.get("type") in MONEY_OUT_TYPES and past.get("account_id") == account_id and _in_window(pt, t, 30):
                        amt = past.get("amount")
                        if amt is not None:
                            total += amt
                if ev_type in MONEY_OUT_TYPES:
                    amt = event.get("amount")
                    if amt is not None:
                        total += amt
                result[fact] = total

        elif fact in ("f.out_sum_15m", "f.out_sum_30m", "f.out_sum_60m", "f.out_sum_90m"):
            win_map = {"f.out_sum_15m": 15, "f.out_sum_30m": 30, "f.out_sum_60m": 60, "f.out_sum_90m": 90}
            w = win_map[fact]
            if account_id is None:
                result[fact] = None
            else:
                total = 0
                for past, pt in iter_history_rev():
                    if past.get("type") in MONEY_OUT_TYPES and past.get("account_id") == account_id and _in_window(pt, t, w):
                        amt = past.get("amount")
                        if amt is not None:
                            total += amt
                result[fact] = total

        elif fact == "f.payers_60m":
            if cp_account_id is None:
                result[fact] = None
            else:
                distinct_vals = set()
                for past, pt in iter_history_rev():
                    if past.get("type") == "TRANSFER" and _get_cp_account_id(past) == cp_account_id and _in_window(pt, t, 60):
                        acc = past.get("account_id")
                        if acc is not None:
                            distinct_vals.add((type(acc), acc))
                result[fact] = len(distinct_vals)

        elif fact in ("f.senders_15m", "f.senders_to_cp_60m"):
            w = 15 if fact == "f.senders_15m" else 60
            if cp_account_id is None:
                result[fact] = None
            else:
                distinct_vals = set()
                for past, pt in iter_history_rev():
                    if past.get("type") == "TRANSFER" and _get_cp_account_id(past) == cp_account_id and _in_window(pt, t, w):
                        acc = past.get("account_id")
                        if acc is not None:
                            distinct_vals.add((type(acc), acc))
                if ev_type == "TRANSFER" and account_id is not None:
                    distinct_vals.add((type(account_id), account_id))
                result[fact] = len(distinct_vals)

        elif fact == "f.small_card_10m":
            if card_id is None:
                result[fact] = None
            else:
                cnt = 0
                for past, pt in iter_history_rev():
                    if past.get("type") == "CARD_TXN" and past.get("card_id") == card_id and _in_window(pt, t, 10):
                        amt = past.get("amount")
                        if amt is not None and amt <= 100:
                            cnt += 1
                result[fact] = cnt

        elif fact == "f.tr_max_60m":
            if account_id is None:
                result[fact] = None
            else:
                max_val = None
                for past, pt in iter_history_rev():
                    if past.get("type") == "TRANSFER" and past.get("account_id") == account_id and _in_window(pt, t, 60):
                        amt = past.get("amount")
                        if amt is not None:
                            max_val = amt if max_val is None else max(max_val, amt)
                result[fact] = max_val

        else:
            result[fact] = None

    return result
