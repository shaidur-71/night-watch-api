"""
Compiler module for Night Watch fraud rule engine.
Parses natural English rule texts into structured ASTs and evaluates AST conditions.
"""

import re
import unicodedata
from typing import Dict, Any, List, Set, Union, Optional, Tuple

class CompilationError(Exception):
    """Raised when a rule text cannot be compiled into a valid AST."""
    pass

# Built-in fact names (for referenced_facts filter)
BUILTIN_FACTS = {
    "account.balance",
    "txn.hour",
    "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new",
    "counterparty.first_seen_days",
    "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add"
}

def is_referenced_fact(fact_name: str) -> bool:
    """Returns True if the fact string should be collected into referenced_facts."""
    if fact_name.startswith("f.") or fact_name in BUILTIN_FACTS:
        return True
    return False

def collect_referenced_facts(cond: Dict[str, Any], fact_set: Set[str]):
    """Recursively collects referenced facts from condition AST node."""
    if not isinstance(cond, dict):
        return
    if "fact" in cond:
        fact = cond["fact"]
        if is_referenced_fact(fact):
            fact_set.add(fact)
    elif "all" in cond:
        for sub in cond["all"]:
            collect_referenced_facts(sub, fact_set)
    elif "any" in cond:
        for sub in cond["any"]:
            collect_referenced_facts(sub, fact_set)
    elif "not" in cond:
        collect_referenced_facts(cond["not"], fact_set)


def parse_action_phrase(text: str) -> Tuple[Dict[str, Any], bool]:
    """
    Parses the action part of a rule text.
    Returns (then_dict, stop_bool).
    """
    t = text.strip().lower()

    # Determine stop
    stop = False
    if "don't check any further rules" in t or "dont check any further rules" in t or "stop" in t:
        stop = True
    elif "keep checking the rest" in t:
        stop = False

    # Determine decision
    decision = None
    if "approve it" in t or "approve" in t:
        decision = "APPROVE"
    elif "hold it for the analysts" in t or "hold it" in t or "hold" in t:
        decision = "HOLD"
    elif "decline it" in t or "decline" in t:
        decision = "DECLINE"
    else:
        raise CompilationError(f"Cannot parse decision from action phrase: {text}")

    # Determine reason
    reason = "NONE"
    if "as an account takeover" in t:
        reason = "ACCOUNT_TAKEOVER"
    elif "as mule activity" in t:
        reason = "MULE_ACTIVITY"
    elif "as a social engineering scam" in t:
        reason = "SOCIAL_ENGINEERING_SCAM"
    elif "as card testing" in t:
        reason = "CARD_TESTING"
    elif "as a dormant reactivation" in t:
        reason = "DORMANT_REACTIVATION"
    elif "with no fraud reason" in t:
        reason = "NONE"

    # Determine freeze (only on DECLINE)
    freeze = False
    if decision == "DECLINE" and ("and freeze the account" in t or "freeze the account" in t or "freeze" in t):
        freeze = True

    then_dict = {
        "decision": decision,
        "reason": reason,
        "freeze": freeze
    }
    return then_dict, stop


def parse_single_condition(text: str) -> Dict[str, Any]:
    """
    Parses a single atomic condition phrase.
    """
    s = text.strip()

    # Natural-language feature & preset phrases
    if "sim swap" in s.lower() or "sim was swapped" in s.lower():
        m_le = re.search(r"(\d+)\s+minutes?\s+ago\s+or\s+less", s, re.I)
        if m_le:
            return {"fact": "f.mins_since_sim_swap", "op": "lte", "value": int(m_le.group(1))}

    if "never paid before" in s.lower() and "transfer" in s.lower():
        return {
            "all": [
                {"fact": "event.type", "op": "eq", "value": "TRANSFER"},
                {"fact": "counterparty.is_new", "op": "eq", "value": True},
            ]
        }

    m_amt = re.search(r"(?:the\s+)?amount\s+is\s+at\s+least\s+(\d+)", s, re.I)
    if m_amt:
        return {"fact": "event.amount", "op": "gte", "value": int(m_amt.group(1))}

    m_out = re.search(r"at\s+least\s+(\d+)\s+outgoing\s+payment.*in\s+the\s+(\d+)\s+minutes\s+before", s, re.I)
    if m_out:
        w = int(m_out.group(2))
        fact_name = "f.out_cnt_60m" if w == 60 else f"f.out_count_{w}m"
        return {"fact": fact_name, "op": "gte", "value": int(m_out.group(1))}

    m_fail = re.search(r"failed\s+to\s+log\s+in\s+(\d+)\s+or\s+more\s+times\s+in\s+the\s+(\d+)\s+minutes\s+before", s, re.I)
    if m_fail:
        w = int(m_fail.group(2))
        fact_name = "f.failed_25m" if w == 25 else f"f.failed_logins_{w}m"
        return {"fact": fact_name, "op": "gte", "value": int(m_fail.group(1))}

    # Presets / Enum phrases
    if s in ["it's a transfer", "its a transfer", "the transaction is a transfer"]:
        return {"fact": "event.type", "op": "eq", "value": "TRANSFER"}
    if s in ["card payment", "it's a card payment", "the transaction is a card payment"]:
        return {"fact": "event.type", "op": "eq", "value": "CARD_TXN"}
    if s in ["MFS cash-out", "mfs cash-out", "it's an MFS cash-out"]:
        return {"fact": "event.type", "op": "eq", "value": "MFS_CASHOUT"}
    if s in ["bill payment", "it's a bill payment"]:
        return {"fact": "event.type", "op": "eq", "value": "BILL_PAY"}

    if "elderly customers" in s or "elderly customer" in s:
        return {"fact": "event.customer.segment", "op": "eq", "value": "ELDERLY"}
    if "aged 60 or more" in s or "age 60+" in s:
        return {"fact": "event.customer.age_band", "op": "eq", "value": "60+"}

    m_rail = re.search(r"sent by (NPSB|BEFTN|RTGS|INTERNAL)", s)
    if m_rail:
        return {"fact": "event.rail", "op": "eq", "value": m_rail.group(1)}

    # Empty list preset
    if "one of an empty list of values" in s:
        return {"fact": "unknown.empty_list", "op": "in", "value": []}
    if "all of an empty list of conditions" in s:
        return {"all": []}

    # Helper to parse literal values
    def parse_val(v_str: str) -> Any:
        v_str = v_str.strip()
        if v_str.startswith('the string "') and v_str.endswith('"'):
            return v_str[12:-1]
        if v_str.startswith('the number '):
            val_num = v_str[11:].strip()
            if '.' in val_num:
                return float(val_num)
            return int(val_num)
        if v_str == "true": return True
        if v_str == "false": return False
        if v_str == "null" or v_str == "None": return None
        if v_str.startswith('"') and v_str.endswith('"'):
            return v_str[1:-1]
        if v_str.startswith("'") and v_str.endswith("'"):
            return v_str[1:-1]
        if v_str.isdigit():
            return int(v_str)
        try:
            return float(v_str)
        except ValueError:
            return v_str

    # is_missing
    if "is missing or null" in s or "is missing" in s or "is null" in s:
        fact = s.split(" is ")[0].strip()
        return {"fact": fact, "op": "is_missing", "value": None}

    # contains_any
    if "contains any of these, ignoring case:" in s:
        parts = s.split("contains any of these, ignoring case:")
        fact = parts[0].strip()
        raw_list = parts[1].strip()
        # Parse list like ["a", "b"]
        import json
        try:
            val_list = json.loads(raw_list)
        except Exception:
            # Fallback split
            val_list = [x.strip().strip('"').strip("'") for x in raw_list.strip("[]").split(",") if x.strip()]
        return {"fact": fact, "op": "contains_any", "value": val_list}

    # Operators with keywords
    ops_patterns = [
        ("contains_any", r"contains any of (.*)"),
        ("not_in", r"is none of (.*)"),
        ("in", r"is one of (.*)"),
        ("gte", r"(?:is )?(?:at least|or more) (.*)"),
        ("lte", r"(?:is )?(?:no more than|or less) (.*)"),
        ("gt", r"(?:is )?more than (.*)"),
        ("lt", r"(?:is )?less than (.*)"),
        ("neq", r"(?:is not equal to|is something other than) (.*)"),
        ("eq", r"(?:is equal to|equals|is) (.*)"),
        ("gte", r">=\s*(.*)"),
        ("lte", r"<=\s*(.*)"),
        ("gt", r">\s*(.*)"),
        ("lt", r"<\s*(.*)"),
        ("neq", r"!=\s*(.*)"),
        ("eq", r"==\s*(.*)")
    ]

    # Handle "X or more" format where number comes first
    m_or_more = re.search(r"(.*) (?:is )?(\d+|the number \d+) or more$", s)
    if m_or_more:
        fact = m_or_more.group(1).strip()
        val = parse_val(m_or_more.group(2))
        return {"fact": fact, "op": "gte", "value": val}

    m_or_less = re.search(r"(.*) (?:is )?(\d+|the number \d+) or less$", s)
    if m_or_less:
        fact = m_or_less.group(1).strip()
        val = parse_val(m_or_less.group(2))
        return {"fact": fact, "op": "lte", "value": val}

    for op_name, pattern in ops_patterns:
        m = re.search(pattern, s)
        if m:
            fact = s[:m.start()].strip()
            raw_val = m.group(1).strip()

            # If op is in/not_in and value is list literal
            if op_name in ("in", "not_in") and (raw_val.startswith("[") or "list" in raw_val):
                import json
                try:
                    val = json.loads(raw_val)
                except Exception:
                    val = [parse_val(x) for x in raw_val.strip("[]").split(",") if x.strip()]
            else:
                val = parse_val(raw_val)

            # Check unknown concept
            if not fact.startswith("f.") and not fact.startswith("event.") and fact not in BUILTIN_FACTS:
                fact = f"unknown.{re.sub(r'[^a_z0-9_]', '_', fact.lower())}"

            return {"fact": fact, "op": op_name, "value": val}

    # If no pattern matched, map to unknown concept
    fact = f"unknown.{re.sub(r'[^a_z0-9_]', '_', s.lower())}"
    return {"fact": fact, "op": "is_missing", "value": None}


def parse_condition_expr(text: str) -> Dict[str, Any]:
    """
    Parses condition expression recursively handling combinators and nested conditions.
    """
    s = text.strip()

    if s.startswith("if ") or s.startswith("If "):
        s = s[3:].strip()

    if s.startswith("it is not the case that "):
        inner_text = s[len("it is not the case that "):].strip()
        return {"not": parse_condition_expr(inner_text)}

    if s.startswith("both ") and " and " in s:
        body = s[5:].strip()
        parts = body.split(" and ", 1)
        return {"all": [parse_condition_expr(parts[0]), parse_condition_expr(parts[1])]}

    if s.startswith("either ") and " or " in s:
        body = s[7:].strip()
        parts = re.split(r"\s+or\s+(?!more\b|less\b|equal\b)", body, maxsplit=1)
        if len(parts) == 2:
            return {"any": [parse_condition_expr(parts[0]), parse_condition_expr(parts[1])]}

    if "all of these:" in s or "three things:" in s or "three things come together:" in s:
        colon_idx = s.find(":")
        list_str = s[colon_idx+1:].strip()
        if ";" in list_str:
            sub_items = [x.strip() for x in list_str.split(";") if x.strip()]
        else:
            # Split on ", and " then ", " outside parentheses
            parts = re.split(r"(?:,\s+and\s+|,\s+)(?![^()]*\))", list_str)
            sub_items = [x.strip() for x in parts if x.strip()]
        return {"all": [parse_condition_expr(item) for item in sub_items]}

    if "any one of these:" in s:
        colon_idx = s.find(":")
        list_str = s[colon_idx+1:].strip()
        sub_items = [x.strip() for x in list_str.split(";") if x.strip()]
        return {"any": [parse_condition_expr(item) for item in sub_items]}

    if " and " in s:
        parts = re.split(r"\s+and\s+(?![^()]*\))", s, maxsplit=1)
        if len(parts) == 2:
            return {"all": [parse_condition_expr(parts[0]), parse_condition_expr(parts[1])]}

    m_or = re.split(r"\s+or\s+(?!more\b|less\b|equal\b)(?![^()]*\))", s, maxsplit=1)
    if len(m_or) == 2:
        return {"any": [parse_condition_expr(m_or[0]), parse_condition_expr(m_or[1])]}

    return parse_single_condition(s)


def compile_rule_text(rule_id: str, priority: int, enabled: bool, rule_text: str) -> Dict[str, Any]:
    """
    Compiles a single rule text string into an AST rule dictionary.
    Raises CompilationError if unable to parse.
    """
    try:
        # Handle "<action> when <cond>. <stop_phrase>"
        if " when " in rule_text and not rule_text.lower().startswith("if "):
            act_part, rest = rule_text.split(" when ", 1)
            if ". " in rest:
                cond_str, stop_part = rest.split(". ", 1)
                act_str = f"{act_part}, {stop_part}"
            else:
                cond_str = rest
                act_str = act_part
        # Split condition and action (usually separated by ', then ' or ', ')
        elif ", then " in rule_text:
            cond_str, act_str = rule_text.split(", then ", 1)
        elif " then " in rule_text:
            cond_str, act_str = rule_text.split(" then ", 1)
        elif ", hold it" in rule_text.lower() or ", decline it" in rule_text.lower() or ", approve it" in rule_text.lower():
            m_act = re.search(r",\s*(?:hold it|decline it|approve it)", rule_text, re.I)
            cond_str = rule_text[:m_act.start()]
            act_str = rule_text[m_act.start()+1:]
        elif "," in rule_text:
            parts = rule_text.rsplit(",", 1)
            cond_str, act_str = parts[0], parts[1]
        else:
            raise CompilationError(f"Could not separate condition and action in rule: {rule_text}")

        when_ast = parse_condition_expr(cond_str)
        then_ast, stop_bool = parse_action_phrase(act_str)

        ref_facts: Set[str] = set()
        collect_referenced_facts(when_ast, ref_facts)

        return {
            "id": rule_id,
            "priority": priority,
            "enabled": enabled,
            "when": when_ast,
            "then": then_ast,
            "stop": stop_bool,
            "referenced_facts": ref_facts
        }
    except Exception as e:
        if isinstance(e, CompilationError):
            raise e
        raise CompilationError(f"Failed to compile rule {rule_id}: {str(e)}") from e


def compile_ruleset(ruleset: Dict[str, Any]) -> List[Dict[str, Any]]:
    """
    Compiles full ruleset payload into a list of compiled AST rules sorted by priority.
    Raises CompilationError on invalid rule texts.
    """
    raw_rules = ruleset.get("rules", [])
    compiled_rules = []
    for r in raw_rules:
        r_id = r["id"]
        priority = r["priority"]
        enabled = r["enabled"]
        text = r["text"]
        ast = compile_rule_text(r_id, priority, enabled, text)
        compiled_rules.append(ast)
    
    # Sort by priority ascending
    compiled_rules.sort(key=lambda r: r["priority"])
    return compiled_rules


def evaluate_condition(cond: Dict[str, Any], context_facts: Dict[str, Any]) -> bool:
    """
    Evaluates condition AST node against context_facts dictionary.
    Strict JSON types:
    - Never treat bool as int.
    - For all ops except is_missing, if fact is missing/None or wrong type, returns False.
    """
    if "all" in cond:
        for sub in cond["all"]:
            if not evaluate_condition(sub, context_facts):
                return False
        return True

    if "any" in cond:
        for sub in cond["any"]:
            if evaluate_condition(sub, context_facts):
                return True
        return False

    if "not" in cond:
        return not evaluate_condition(cond["not"], context_facts)

    if "fact" in cond:
        fact_name = cond["fact"]
        op = cond["op"]
        expected_val = cond["value"]

        val = context_facts.get(fact_name)

        if op == "is_missing":
            return val is None

        if val is None:
            return False

        # Helper to check type compatibility without treating bool as int
        def types_match(a: Any, b: Any) -> bool:
            if isinstance(a, bool) or isinstance(b, bool):
                return isinstance(a, bool) and isinstance(b, bool)
            if isinstance(a, (int, float)) and isinstance(b, (int, float)):
                return True
            return type(a) == type(b)

        if op in ("eq", "neq", "gt", "gte", "lt", "lte"):
            if not types_match(val, expected_val):
                return False

        if op == "eq":
            return val == expected_val
        elif op == "neq":
            return val != expected_val
        elif op == "gt":
            return val > expected_val
        elif op == "gte":
            return val >= expected_val
        elif op == "lt":
            return val < expected_val
        elif op == "lte":
            return val <= expected_val
        elif op == "in":
            if not isinstance(expected_val, (list, set, tuple)):
                return False
            if len(expected_val) == 0:
                return False
            for item in expected_val:
                if types_match(val, item) and val == item:
                    return True
            return False
        elif op == "not_in":
            if not isinstance(expected_val, (list, set, tuple)):
                return False
            if len(expected_val) == 0:
                return False
            for item in expected_val:
                if types_match(val, item) and val == item:
                    return False
            return True
        elif op == "contains_any":
            if not isinstance(val, str) or not isinstance(expected_val, (list, set, tuple)):
                return False
            if len(expected_val) == 0:
                return False

            val_norm = unicodedata.normalize("NFC", val).lower()
            for item in expected_val:
                if not isinstance(item, str):
                    continue
                item_norm = unicodedata.normalize("NFC", item).lower()
                if item_norm == "" or item_norm in val_norm:
                    return True
            return False

    return False
