"""Deterministic Rule AST Evaluator for Night Watch (§1.1–§1.5, §8.2, §10.2).

Evaluates compiled rulesets against a session and current event with strict
JSON typing, exact missing-fact semantics, Unicode NFC + case-folded substring
matching, priority/code-point ordering, `stop` handling, multi-rule aggregation,
and exact `facts` echoing.
"""

from __future__ import annotations

import unicodedata
from typing import Any

from src.features import KNOWN_FACT_NAMES, compute_fact
from src.session_store import Session

# (decision, reason_codes, matched_rules, should_freeze, facts)
RuleEvalResult = tuple[str, list[str], list[str], bool, dict[str, Any]]

_DECISION_SEVERITY: dict[str, int] = {
    "APPROVE": 0,
    "HOLD": 1,
    "DECLINE": 2,
}


def _is_strict_int(value: Any) -> bool:
    """Return True iff `value` is a JSON integer (Python `int`, never `bool`)."""
    return isinstance(value, int) and not isinstance(value, bool)


def _scalar_type_tag(value: Any) -> str | None:
    """Return strict JSON scalar type tag ('bool', 'int', 'str') or None."""
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, str):
        return "str"
    return None


def resolve_event_field(event: dict[str, Any], path: str) -> Any:
    """Traverse a dotted path (after `event.`) on `event`.

    - Does not index lists/arrays.
    - Returns `None` if any segment is missing or its value is `None`.
    - Empty string `""`, `0`, and `False` are present values.
    """
    if not path:
        return None
    cur: Any = event
    for segment in path.split("."):
        if not isinstance(cur, dict) or segment not in cur:
            return None
        cur = cur[segment]
        if cur is None:
            return None
    return cur


def resolve_fact(
    session: Session,
    event: dict[str, Any],
    fact_name: Any,
    *,
    cache: dict[str, Any] | None = None,
) -> Any:
    """Resolve an `event.*` field, built-in fact, or `f.*` feature keyword.

    Returns `None` for any missing, null, inapplicable, or unknown fact.
    """
    if not isinstance(fact_name, str):
        return None
    if fact_name.startswith("event."):
        return resolve_event_field(event, fact_name[6:])

    if cache is not None and fact_name in cache:
        return cache[fact_name]

    val = compute_fact(session, event, fact_name)
    if cache is not None:
        cache[fact_name] = val
    return val


def eval_operator(op: str, fact_val: Any, value: Any = None) -> bool:
    """Evaluate a single leaf operator with strict JSON typing (§1.4).

    For every operator except `is_missing`, a missing (`None`) fact or type
    mismatch always returns `False` (including `neq` and `not_in`).
    `value` may be omitted or `None` when `op == "is_missing"`.
    """
    if op == "is_missing":
        return fact_val is None

    if fact_val is None:
        return False

    if op == "eq" or op == "neq":
        ft = _scalar_type_tag(fact_val)
        vt = _scalar_type_tag(value)
        if ft is None or ft != vt:
            return False
        return (fact_val == value) if op == "eq" else (fact_val != value)

    if op == "gt":
        return _is_strict_int(fact_val) and _is_strict_int(value) and fact_val > value
    if op == "gte":
        return _is_strict_int(fact_val) and _is_strict_int(value) and fact_val >= value
    if op == "lt":
        return _is_strict_int(fact_val) and _is_strict_int(value) and fact_val < value
    if op == "lte":
        return _is_strict_int(fact_val) and _is_strict_int(value) and fact_val <= value

    if op == "in" or op == "not_in":
        ft = _scalar_type_tag(fact_val)
        if ft is None or not isinstance(value, list):
            return False
        matched = any(_scalar_type_tag(elem) == ft and elem == fact_val for elem in value)
        return matched if op == "in" else (not matched)

    if op == "contains_any":
        if not isinstance(fact_val, str) or not isinstance(value, list) or not value:
            return False
        if not all(isinstance(elem, str) for elem in value):
            return False
        haystack = unicodedata.normalize("NFC", fact_val).lower()
        for needle in value:
            if unicodedata.normalize("NFC", needle).lower() in haystack:
                return True
        return False

    return False


def eval_condition(
    node: Any,
    session: Session,
    event: dict[str, Any],
    *,
    cache: dict[str, Any] | None = None,
) -> bool:
    """Recursively evaluate an AST condition node (`all`, `any`, `not`, or leaf)."""
    if not isinstance(node, dict):
        return False

    if "all" in node:
        children = node["all"]
        if not isinstance(children, list):
            return False
        return all(eval_condition(child, session, event, cache=cache) for child in children)

    if "any" in node:
        children = node["any"]
        if not isinstance(children, list):
            return False
        return any(eval_condition(child, session, event, cache=cache) for child in children)

    if "not" in node:
        return not eval_condition(node["not"], session, event, cache=cache)

    if "fact" in node and "op" in node:
        op = node["op"]
        if not isinstance(op, str):
            return False
        fact_val = resolve_fact(session, event, node["fact"], cache=cache)
        if op == "is_missing":
            return eval_operator(op, fact_val, node.get("value"))
        if "value" not in node:
            return False
        return eval_operator(op, fact_val, node["value"])

    return False


def collect_ast_facts(node: Any, out: list[str], seen: set[str]) -> None:
    """Collect distinct known built-in/feature fact keywords referenced in an AST."""
    if not isinstance(node, dict):
        return

    if "all" in node and isinstance(node["all"], list):
        for child in node["all"]:
            collect_ast_facts(child, out, seen)
        return

    if "any" in node and isinstance(node["any"], list):
        for child in node["any"]:
            collect_ast_facts(child, out, seen)
        return

    if "not" in node:
        collect_ast_facts(node["not"], out, seen)
        return

    if "fact" in node:
        fact_name = node["fact"]
        if (
            isinstance(fact_name, str)
            and not fact_name.startswith("event.")
            and fact_name in KNOWN_FACT_NAMES
            and fact_name not in seen
        ):
            seen.add(fact_name)
            out.append(fact_name)


def get_sorted_enabled_rules(ruleset: Any) -> list[dict[str, Any]]:
    """Filter to compiled enabled rules and sort by `(priority ASC, id ASC)`."""
    if not isinstance(ruleset, dict):
        return []
    raw_rules = ruleset.get("rules")
    if not isinstance(raw_rules, list):
        return []

    enabled: list[dict[str, Any]] = [
        rule
        for rule in raw_rules
        if (
            isinstance(rule, dict)
            and rule.get("enabled", True) is True
            and "when" in rule
            and "then" in rule
        )
    ]
    enabled.sort(key=lambda r: (r.get("priority", 0), r["id"]))
    return enabled


def evaluate_ruleset(
    session: Session,
    event: dict[str, Any],
    ruleset: dict[str, Any] | None = None,
) -> RuleEvalResult:
    """Evaluate the active (or supplied) compiled ruleset against `(session, event)`.

    Returns `(decision, reason_codes, matched_rules, should_freeze, facts)`.
    """
    active = session.active_rules if ruleset is None else ruleset
    default_cfg = active.get("default") if isinstance(active, dict) else None
    if isinstance(default_cfg, dict):
        default_decision: str = default_cfg.get("decision", "APPROVE")
        default_reason: str = default_cfg.get("reason", "NONE")
    else:
        default_decision = "APPROVE"
        default_reason = "NONE"

    enabled_rules = get_sorted_enabled_rules(active)

    matched_rules: list[str] = []
    matched_entries: list[tuple[str, str, bool]] = []
    fact_cache: dict[str, Any] = {}

    for rule in enabled_rules:
        if eval_condition(rule["when"], session, event, cache=fact_cache):
            matched_rules.append(rule["id"])
            then = rule["then"]
            rule_decision: str = then["decision"]
            rule_reason: str = then.get("reason", "NONE")
            rule_freeze: bool = rule_decision == "DECLINE" and then.get("freeze", False) is True
            matched_entries.append((rule_decision, rule_reason, rule_freeze))
            if rule.get("stop", False) is True:
                break

    if not matched_entries:
        decision = default_decision
        reason_codes = [default_reason]
        should_freeze = False
    else:
        decision = max(
            (d for d, _, _ in matched_entries),
            key=lambda d: _DECISION_SEVERITY.get(d, -1),
        )
        collected_reasons: list[str] = []
        for rule_decision, rule_reason, _ in matched_entries:
            if (
                rule_decision == decision
                and rule_reason != "NONE"
                and rule_reason not in collected_reasons
            ):
                collected_reasons.append(rule_reason)
        reason_codes = collected_reasons if collected_reasons else ["NONE"]
        should_freeze = decision == "DECLINE" and any(
            rule_freeze
            for rule_decision, _, rule_freeze in matched_entries
            if rule_decision == "DECLINE"
        )

    # Collect all known built-in & f.* facts referenced by ALL enabled rules
    # (even rules not reached due to `stop: true` or short-circuited branches).
    referenced_facts: list[str] = []
    seen_facts: set[str] = set()
    for rule in enabled_rules:
        collect_ast_facts(rule["when"], referenced_facts, seen_facts)

    facts: dict[str, Any] = {
        name: resolve_fact(session, event, name, cache=fact_cache)
        for name in referenced_facts
    }

    return decision, reason_codes, matched_rules, should_freeze, facts
