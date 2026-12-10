import pytest
from compiler import compile_ruleset, compile_rule_text, evaluate_condition, CompilationError

def test_compile_valid_ruleset():
    ruleset = {
        "version": "v1.0",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R001",
                "priority": 1,
                "enabled": True,
                "text": "if event.customer.segment is ELDERLY and f.amount_pct > 200, then decline it as an account takeover and freeze the account, don't check any further rules"
            },
            {
                "id": "R002",
                "priority": 2,
                "enabled": False,
                "text": "if sent by RTGS, then hold it for the analysts as mule activity, keep checking the rest"
            }
        ]
    }
    compiled = compile_ruleset(ruleset)
    assert len(compiled) == 2
    assert compiled[0]["id"] == "R001"
    assert compiled[0]["then"]["decision"] == "DECLINE"
    assert compiled[0]["then"]["reason"] == "ACCOUNT_TAKEOVER"
    assert compiled[0]["then"]["freeze"] is True
    assert compiled[0]["stop"] is True
    assert "f.amount_pct" in compiled[0]["referenced_facts"]
    assert "event.customer.segment" not in compiled[0]["referenced_facts"]

    assert compiled[1]["id"] == "R002"
    assert compiled[1]["then"]["decision"] == "HOLD"
    assert compiled[1]["then"]["reason"] == "MULE_ACTIVITY"
    assert compiled[1]["then"]["freeze"] is False
    assert compiled[1]["stop"] is False

def test_compilation_error_invalid_action():
    with pytest.raises(CompilationError):
        compile_rule_text("R_ERR", 1, True, "if sent by RTGS, do something weird")

def test_evaluate_condition_strict_types():
    # Bool vs Int
    cond_eq = {"fact": "f.val", "op": "eq", "value": 1}
    assert evaluate_condition(cond_eq, {"f.val": True}) is False
    assert evaluate_condition(cond_eq, {"f.val": 1}) is True

    # Missing fact returns False
    cond_gt = {"fact": "f.missing", "op": "gt", "value": 100}
    assert evaluate_condition(cond_gt, {}) is False

    # missing or null operator
    cond_missing = {"fact": "f.missing", "op": "is_missing", "value": None}
    assert evaluate_condition(cond_missing, {}) is True

def test_evaluate_contains_any_unicode():
    cond = {"fact": "f.memo", "op": "contains_any", "value": ["Urgent", "CRYPTO"]}
    assert evaluate_condition(cond, {"f.memo": "this is URGENT payment"}) is True
    assert evaluate_condition(cond, {"f.memo": "normal payment"}) is False

    # Empty array -> False
    cond_empty = {"fact": "f.memo", "op": "contains_any", "value": []}
    assert evaluate_condition(cond_empty, {"f.memo": "Urgent"}) is False

    # Empty string in array -> matches any present str
    cond_str_empty = {"fact": "f.memo", "op": "contains_any", "value": [""]}
    assert evaluate_condition(cond_str_empty, {"f.memo": "anything"}) is True
