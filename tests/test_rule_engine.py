"""Comprehensive tests for Milestone 5: Deterministic Rule AST Evaluator."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from src.pipeline import process_event
from src.rule_engine import (
    eval_condition,
    eval_operator,
    evaluate_ruleset,
    resolve_event_field,
)
from src.session_store import Session

FIXTURE_NIGHT_0 = Path(__file__).resolve().parent / "fixtures" / "Night_Watch_Night_0.json"

TS_22_30 = "2026-12-10T22:30:00+06:00"
TS_23_00 = "2026-12-10T23:00:00+06:00"
TS_23_10 = "2026-12-10T23:10:00+06:00"
TS_23_20 = "2026-12-10T23:20:00+06:00"


# Compiled R-2 ruleset from docs/spec/03_rule_language.md §1.7
COMPILED_R2_RULESET: dict[str, Any] = {
    "version": "R-2",
    "default": {"decision": "APPROVE", "reason": "NONE"},
    "rules": [
        {
            "id": "R-ATO-02",
            "priority": 10,
            "enabled": True,
            "when": {
                "all": [
                    {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                    {"fact": "counterparty.is_new", "op": "eq", "value": True},
                    {
                        "any": [
                            {"fact": "event.amount", "op": "gte", "value": 50000},
                            {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                        ]
                    },
                ]
            },
            "then": {
                "decision": "DECLINE",
                "reason": "ACCOUNT_TAKEOVER",
                "freeze": True,
            },
            "stop": True,
        },
        {
            "id": "R-ATO-03",
            "priority": 20,
            "enabled": True,
            "when": {
                "all": [
                    {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
                    {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                ]
            },
            "then": {
                "decision": "HOLD",
                "reason": "ACCOUNT_TAKEOVER",
            },
            "stop": False,
        },
    ],
}


def make_customer(customer_id: str = "C-101", **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": customer_id,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 365,
        "last_active_days": 2,
        "avg_monthly_out": 30000,
        "home_geo": "Dhaka",
    }
    data.update(overrides)
    return data


def make_session(
    rules: dict[str, Any] | None = None,
    *,
    balance: int = 100000,
    hold_capacity_per_hour: int = 5,
    session_id: str = "S-RULE-TEST",
) -> Session:
    start_evt = {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": TS_22_30,
        "received_at": TS_22_30,
        "config": {
            "night_start": "2026-12-10T22:30:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": hold_capacity_per_hour,
            "gap_timeout_ms": 1500,
            "accounts": [
                {"account_id": "A-101", "customer_id": "C-101", "balance": balance},
            ],
            "rules": rules
            if rules is not None
            else {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }
    session = Session.from_start_event(start_evt)
    status, _ = process_event(session, start_evt)
    assert status == 200
    return session


def make_transfer(
    *,
    seq: int = 2,
    amount: int = 15000,
    rail: str = "NPSB",
    geo: str = "Dhaka",
    memo: Any = "rent payment",
    include_memo: bool = True,
    first_seen: str | None = None,
    ts: str = TS_23_20,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    evt: dict[str, Any] = {
        "session_id": "S-RULE-TEST",
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": ts,
        "customer": make_customer("C-101"),
        "account_id": "A-101",
        "amount": amount,
        "rail": rail,
        "device_id": "D-01",
        "geo": geo,
        "counterparty": {
            "account_id": "X-771",
            "bank": "Eastern Bank",
            "name": "Rakib Traders",
            "first_seen": first_seen,
        },
    }
    if include_memo:
        evt["memo"] = memo
    if extra:
        evt.update(extra)
    return evt


def make_cashout(*, seq: int = 2, amount: int = 5000, ts: str = TS_23_20) -> dict[str, Any]:
    return {
        "session_id": "S-RULE-TEST",
        "seq": seq,
        "type": "MFS_CASHOUT",
        "ts": ts,
        "received_at": ts,
        "customer": make_customer("C-101"),
        "account_id": "A-101",
        "amount": amount,
        "agent_id": "AG-01",
        "geo": "Dhaka",
    }


# ---------------------------------------------------------------------------
# 1. Night 0 (P-03) with compiled R-2 ruleset from §1.7
# ---------------------------------------------------------------------------


def test_night_0_p03_compiled_r2_exact_seq6_match() -> None:
    fixture = json.loads(FIXTURE_NIGHT_0.read_text(encoding="utf-8"))
    deliveries = {d["event"]["seq"]: d for d in fixture["deliveries"]}

    start_evt = copy.deepcopy(deliveries[1]["event"])
    session = Session.from_start_event(start_evt)
    assert process_event(session, start_evt)[0] == 200

    # seq 2 (LOGIN fail), seq 3 (LOGIN fail), seq 4 (SIM_SWAP)
    for seq in (2, 3, 4):
        status, body = process_event(session, copy.deepcopy(deliveries[seq]["event"]))
        assert status == 200
        assert body == deliveries[seq]["body"]

    # seq 5 (RULES_UPDATE) with compiled R-2 ruleset from §1.7
    rules_update_evt = copy.deepcopy(deliveries[5]["event"])
    rules_update_evt["rules"] = copy.deepcopy(COMPILED_R2_RULESET)
    status, body = process_event(session, rules_update_evt)
    assert status == 200
    assert body == deliveries[5]["body"]

    # seq 6 (TRANSFER 15000)
    seq6_evt = copy.deepcopy(deliveries[6]["event"])
    status, body = process_event(session, seq6_evt)
    expected = deliveries[6]["body"]

    assert status == 200
    assert body["decision"] == "HOLD" == expected["decision"]
    assert body["reason_codes"] == ["ACCOUNT_TAKEOVER"] == expected["reason_codes"]
    assert body["matched_rules"] == ["R-ATO-03"] == expected["matched_rules"]
    assert body["actions"] == [] == expected["actions"]
    assert body["balance_after"] == 65000 == expected["balance_after"]
    assert body["facts"] == expected["facts"] == {
        "f.mins_since_sim_swap": 15,
        "counterparty.is_new": True,
        "f.out_count_10m": 0,
        "f.failed_logins_45m": 2,
    }
    assert list(body["facts"].keys()) == [
        "f.mins_since_sim_swap",
        "counterparty.is_new",
        "f.out_count_10m",
        "f.failed_logins_45m",
    ]
    assert "event.amount" not in body["facts"]
    assert isinstance(body["explanation"], str) and body["explanation"]


def test_night_0_compiled_r2_stop_true_still_echoes_later_rule_facts() -> None:
    """When R-ATO-02 matches (stop: true), R-ATO-03 is not evaluated, yet its
    facts (`f.failed_logins_45m`) MUST still appear in `facts` (§8.2)."""
    fixture = json.loads(FIXTURE_NIGHT_0.read_text(encoding="utf-8"))
    deliveries = {d["event"]["seq"]: d for d in fixture["deliveries"]}

    start_evt = copy.deepcopy(deliveries[1]["event"])
    session = Session.from_start_event(start_evt)
    for seq in (1, 2, 3, 4):
        process_event(session, copy.deepcopy(deliveries[seq]["event"]))

    rules_update_evt = copy.deepcopy(deliveries[5]["event"])
    rules_update_evt["rules"] = copy.deepcopy(COMPILED_R2_RULESET)
    process_event(session, rules_update_evt)

    # Modify seq 6 amount to 50000 so R-ATO-02 matches and stops before R-ATO-03
    seq6_evt = copy.deepcopy(deliveries[6]["event"])
    seq6_evt["amount"] = 50000
    status, body = process_event(session, seq6_evt)

    assert status == 200
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["ACCOUNT_TAKEOVER"]
    assert body["matched_rules"] == ["R-ATO-02"]
    assert body["actions"] == [{"type": "FREEZE", "account_id": "A-113"}]
    assert body["balance_after"] == 80000
    assert session.accounts["A-113"].frozen is True
    # Must still include f.failed_logins_45m from R-ATO-03 and f.out_count_10m
    # (even though event.amount >= 50000 short-circuited the `any` branch!)
    assert body["facts"] == {
        "f.mins_since_sim_swap": 15,
        "counterparty.is_new": True,
        "f.out_count_10m": 0,
        "f.failed_logins_45m": 2,
    }


# ---------------------------------------------------------------------------
# 2. Strict JSON typing (§1.4)
# ---------------------------------------------------------------------------


def test_strict_json_typing_bool_is_never_int() -> None:
    # True vs 1, False vs 0 across all operators
    for op in ("eq", "neq", "gt", "gte", "lt", "lte"):
        assert eval_operator(op, True, 1) is False
        assert eval_operator(op, 1, True) is False
        assert eval_operator(op, False, 0) is False
        assert eval_operator(op, 0, False) is False
        assert eval_operator(op, True, 0) is False
        assert eval_operator(op, True, True) is (op == "eq")
        assert eval_operator(op, True, False) is (op == "neq")

    # Spec §1.4 explicit example: counterparty.is_new eq 1 never matches
    session = make_session()
    evt = make_transfer(first_seen=None)
    assert eval_condition({"fact": "counterparty.is_new", "op": "eq", "value": True}, session, evt) is True
    assert eval_condition({"fact": "counterparty.is_new", "op": "eq", "value": 1}, session, evt) is False
    assert eval_condition({"fact": "counterparty.is_new", "op": "neq", "value": 1}, session, evt) is False
    assert eval_condition({"not": {"fact": "counterparty.is_new", "op": "eq", "value": 1}}, session, evt) is True

    # String vs int mismatch
    assert eval_operator("eq", "7000", 7000) is False
    assert eval_operator("neq", "7000", 7000) is False
    assert eval_operator("eq", 7000, "7000") is False
    assert eval_operator("neq", 7000, "7000") is False
    assert eval_operator("gt", "7000", 5000) is False
    assert eval_operator("gt", 7000, "5000") is False

    # `in` / `not_in` strict element typing
    assert eval_operator("in", True, [1, "true"]) is False
    assert eval_operator("not_in", True, [1, "true"]) is True
    assert eval_operator("in", 1, [True, "1"]) is False
    assert eval_operator("not_in", 1, [True, "1"]) is True
    assert eval_operator("in", False, [0, "false"]) is False
    assert eval_operator("not_in", False, [0, "false"]) is True
    assert eval_operator("in", True, [1, True]) is True
    assert eval_operator("not_in", True, [1, True]) is False
    assert eval_operator("in", "1", [1, "1"]) is True
    assert eval_operator("not_in", "1", [1, "1"]) is False
    assert eval_operator("in", "BD", []) is False
    assert eval_operator("not_in", "BD", []) is True
    # Non-list value for in/not_in -> False
    assert eval_operator("in", "BD", "BD") is False
    assert eval_operator("not_in", "BD", "BD") is False


def test_exact_string_comparison_and_large_integers() -> None:
    # Case-sensitive, no trimming
    assert eval_operator("eq", "Dhaka", "Dhaka") is True
    assert eval_operator("eq", "Dhaka", "dhaka") is False
    assert eval_operator("neq", "Dhaka", "dhaka") is True
    assert eval_operator("eq", "Dhaka ", "Dhaka") is False
    assert eval_operator("neq", "Dhaka ", "Dhaka") is True

    # Arbitrary precision integers (> 64-bit) & negative numbers
    big_a = 10**25 + 1
    big_b = 10**25
    assert eval_operator("gt", big_a, big_b) is True
    assert eval_operator("gte", big_b, big_b) is True
    assert eval_operator("lt", -10, -5) is True
    assert eval_operator("lte", -5, -5) is True
    assert eval_operator("eq", big_a, big_a) is True


# ---------------------------------------------------------------------------
# 3. Missing-value semantics (§1.4 & §1.5)
# ---------------------------------------------------------------------------


def test_missing_fact_all_operators_and_not_flip() -> None:
    session = make_session()
    evt_missing_memo = make_transfer(include_memo=False)
    evt_null_memo = make_transfer(memo=None)
    evt_empty_memo = make_transfer(memo="")

    for evt in (evt_missing_memo, evt_null_memo):
        assert eval_condition({"fact": "event.memo", "op": "is_missing"}, session, evt) is True
        assert eval_condition({"fact": "event.memo", "op": "is_missing", "value": "ignored"}, session, evt) is True

        # Every operator except is_missing MUST be False on missing fact
        for leaf in (
            {"fact": "event.memo", "op": "eq", "value": ""},
            {"fact": "event.memo", "op": "neq", "value": "bonus"},
            {"fact": "event.memo", "op": "neq", "value": ""},
            {"fact": "event.memo", "op": "gt", "value": 0},
            {"fact": "event.memo", "op": "gte", "value": 0},
            {"fact": "event.memo", "op": "lt", "value": 100},
            {"fact": "event.memo", "op": "lte", "value": 100},
            {"fact": "event.memo", "op": "in", "value": ["a", ""]},
            {"fact": "event.memo", "op": "not_in", "value": ["a"]},
            {"fact": "event.memo", "op": "not_in", "value": []},
            {"fact": "event.memo", "op": "contains_any", "value": [""]},
            {"fact": "event.memo", "op": "contains_any", "value": ["bonus"]},
        ):
            assert eval_condition(leaf, session, evt) is False, f"Expected False for {leaf}"
            # Surrounding `not` flips that False to True
            assert eval_condition({"not": leaf}, session, evt) is True, f"Expected True for not({leaf})"

    # Empty string "" IS present (not missing)
    assert eval_condition({"fact": "event.memo", "op": "is_missing"}, session, evt_empty_memo) is False
    assert eval_condition({"fact": "event.memo", "op": "eq", "value": ""}, session, evt_empty_memo) is True
    assert eval_condition({"fact": "event.memo", "op": "neq", "value": "x"}, session, evt_empty_memo) is True
    assert eval_condition({"fact": "event.memo", "op": "not_in", "value": []}, session, evt_empty_memo) is True
    assert eval_condition({"fact": "event.memo", "op": "contains_any", "value": [""]}, session, evt_empty_memo) is True
    assert eval_condition({"fact": "event.memo", "op": "contains_any", "value": ["x"]}, session, evt_empty_memo) is False


def test_event_path_traversal_and_no_array_indexing() -> None:
    evt = make_transfer(
        extra={
            "tags": ["alpha", "beta"],
            "nested": {"deep": {"val": 42}},
            "float_val": 3.14,
        }
    )
    assert resolve_event_field(evt, "amount") == 15000
    assert resolve_event_field(evt, "customer.segment") == "SALARIED"
    assert resolve_event_field(evt, "nested.deep.val") == 42
    assert resolve_event_field(evt, "counterparty.first_seen") is None
    assert resolve_event_field(evt, "merchant.category") is None
    assert resolve_event_field(evt, "tags.0") is None
    assert resolve_event_field(evt, "tags.0.name") is None
    assert resolve_event_field(evt, "") is None

    session = make_session()
    # Non-scalar values (dict, list, float) fail scalar operators cleanly
    assert eval_condition({"fact": "event.customer", "op": "is_missing"}, session, evt) is False
    assert eval_condition({"fact": "event.customer", "op": "eq", "value": "C-101"}, session, evt) is False
    assert eval_condition({"fact": "event.tags", "op": "in", "value": ["alpha"]}, session, evt) is False
    assert eval_condition({"fact": "event.tags.0", "op": "is_missing"}, session, evt) is True
    assert eval_condition({"fact": "event.float_val", "op": "gt", "value": 1}, session, evt) is False


# ---------------------------------------------------------------------------
# 4. `contains_any` Unicode NFC + case-folding + edge cases
# ---------------------------------------------------------------------------


def test_contains_any_unicode_nfc_case_folding_and_edge_cases() -> None:
    # Latin NFD ("e" + combining acute) vs NFC ("é") with case difference
    assert eval_operator("contains_any", "Cafe\u0301 Bonus", ["CAF\u00c9"]) is True
    assert eval_operator("contains_any", "CAF\u00c9 BONUS", ["cafe\u0301"]) is True

    # Bangla NFD vs NFC: য় (\u09af\u09bc vs \u09df) and ো (\u09c7\u09be vs \u09cb)
    bangla_nfd = "টাকা পাঠা\u09af\u09bc ব\u09c7\u09beনাস"
    bangla_nfc_needle_1 = "পাঠা\u09df"
    bangla_nfc_needle_2 = "ব\u09cbনাস"
    assert eval_operator("contains_any", bangla_nfd, [bangla_nfc_needle_1]) is True
    assert eval_operator("contains_any", bangla_nfd, [bangla_nfc_needle_2]) is True

    # Empty string in list matches any present string (including "")
    assert eval_operator("contains_any", "anything", [""]) is True
    assert eval_operator("contains_any", "", [""]) is True
    assert eval_operator("contains_any", None, [""]) is False

    # Empty list -> False
    assert eval_operator("contains_any", "urgent cash", []) is False

    # Type mismatches -> False (including mixed list containing "" and non-str)
    assert eval_operator("contains_any", 12345, ["123"]) is False
    assert eval_operator("contains_any", True, ["true"]) is False
    assert eval_operator("contains_any", "urgent", "urgent") is False
    assert eval_operator("contains_any", "urgent", [123]) is False
    assert eval_operator("contains_any", "urgent", ["", 123]) is False
    assert eval_operator("contains_any", "urgent", ["urgent", None]) is False


# ---------------------------------------------------------------------------
# 5. Logical combinators (`all`, `any`, `not`)
# ---------------------------------------------------------------------------


def test_logical_combinators_empty_and_nested() -> None:
    session = make_session()
    evt = make_transfer(amount=10000, rail="NPSB")

    assert eval_condition({"all": []}, session, evt) is True
    assert eval_condition({"any": []}, session, evt) is False
    assert eval_condition({"not": {"all": []}}, session, evt) is False
    assert eval_condition({"not": {"any": []}}, session, evt) is True

    nested = {
        "all": [
            {"fact": "event.amount", "op": "gte", "value": 5000},
            {
                "any": [
                    {"fact": "event.rail", "op": "eq", "value": "RTGS"},
                    {
                        "not": {
                            "all": [
                                {"fact": "event.rail", "op": "eq", "value": "BEFTN"},
                                {"fact": "event.amount", "op": "lt", "value": 100},
                            ]
                        }
                    },
                ]
            },
        ]
    }
    assert eval_condition(nested, session, evt) is True


# ---------------------------------------------------------------------------
# 6. Priority & code-point `id` tie-breaking (§1.2)
# ---------------------------------------------------------------------------


def test_priority_and_code_point_id_tie_breaking() -> None:
    ruleset = {
        "version": "R-ORDER",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            # Same priority=10: Unicode code-point order is
            # "R-10" (ord('1')=49) < "R-2" (ord('2')=50) < "R-A" (65) < "R-a" (97) < "R-\u00e9" (233)
            {
                "id": "R-\u00e9",
                "priority": 10,
                "enabled": True,
                "when": {"all": []},
                "then": {"decision": "HOLD", "reason": "DORMANT_REACTIVATION"},
                "stop": False,
            },
            {
                "id": "R-2",
                "priority": 10,
                "enabled": True,
                "when": {"all": []},
                "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY"},
                "stop": False,
            },
            {
                "id": "R-a",
                "priority": 10,
                "enabled": True,
                "when": {"all": []},
                "then": {"decision": "HOLD", "reason": "CARD_TESTING"},
                "stop": False,
            },
            {
                "id": "R-10",
                "priority": 10,
                "enabled": True,
                "when": {"all": []},
                "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER"},
                "stop": False,
            },
            {
                "id": "R-A",
                "priority": 10,
                "enabled": True,
                "when": {"all": []},
                "then": {"decision": "HOLD", "reason": "SOCIAL_ENGINEERING_SCAM"},
                "stop": False,
            },
            # Lower priority (-5) runs before priority 10
            {
                "id": "R-Z-FIRST",
                "priority": -5,
                "enabled": True,
                "when": {"all": []},
                "then": {"decision": "APPROVE", "reason": "NONE"},
                "stop": False,
            },
            # Higher priority (20) runs last and overrides final decision
            {
                "id": "R-0-LAST",
                "priority": 20,
                "enabled": True,
                "when": {"all": []},
                "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER"},
                "stop": False,
            },
        ],
    }
    session = make_session(ruleset)
    evt = make_transfer()

    decision, reason_codes, matched_rules, should_freeze, facts = evaluate_ruleset(session, evt)
    assert matched_rules == ["R-Z-FIRST", "R-10", "R-2", "R-A", "R-a", "R-\u00e9", "R-0-LAST"]
    assert decision == "DECLINE"
    # Only matched rules matching the winning decision ("DECLINE") contribute reason_codes
    assert reason_codes == ["ACCOUNT_TAKEOVER"]
    assert should_freeze is False
    assert facts == {}


# ---------------------------------------------------------------------------
# 7. `stop`, multi-rule overrides, `reason_codes`, and `freeze` propagation
# ---------------------------------------------------------------------------


def test_stop_false_multi_rule_and_freeze_propagation_when_final_decline() -> None:
    """Rule 1: DECLINE + freeze=True + stop=False.
    Rule 2: DECLINE + freeze=False + stop=True.
    Final decision is DECLINE and a matched DECLINE rule had freeze=True -> FREEZE."""
    ruleset = {
        "version": "R-FREEZE-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-1",
                "priority": 10,
                "enabled": True,
                "when": {"fact": "event.amount", "op": "gte", "value": 1000},
                "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
                "stop": False,
            },
            {
                "id": "R-2",
                "priority": 20,
                "enabled": True,
                "when": {"fact": "event.amount", "op": "gte", "value": 5000},
                "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False},
                "stop": True,
            },
            {
                "id": "R-3-STOPPED",
                "priority": 30,
                "enabled": True,
                "when": {"all": []},
                "then": {"decision": "APPROVE", "reason": "NONE"},
                "stop": False,
            },
        ],
    }
    session = make_session(ruleset)
    status, body = process_event(session, make_transfer(amount=10000))

    assert status == 200
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["ACCOUNT_TAKEOVER", "MULE_ACTIVITY"]
    assert body["matched_rules"] == ["R-1", "R-2"]
    assert body["actions"] == [{"type": "FREEZE", "account_id": "A-101"}]
    assert session.accounts["A-101"].frozen is True


@pytest.mark.parametrize("less_strict_decision", ["HOLD", "APPROVE"])
def test_strictest_decision_wins_and_preserves_freeze_over_less_strict_match(
    less_strict_decision: str,
) -> None:
    """Organizer clarification: strictest decision (DECLINE > HOLD > APPROVE) wins
    across matched rules; a later HOLD/APPROVE match does not downgrade DECLINE or freeze."""
    ruleset = {
        "version": "R-STRICTEST-FREEZE",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-DECLINE-FREEZE",
                "priority": 10,
                "enabled": True,
                "when": {"all": []},
                "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
                "stop": False,
            },
            {
                "id": "R-LESS-STRICT",
                "priority": 20,
                "enabled": True,
                "when": {"all": []},
                "then": {"decision": less_strict_decision, "reason": "MULE_ACTIVITY"},
                "stop": True,
            },
        ],
    }
    session = make_session(ruleset)
    status, body = process_event(session, make_transfer(amount=5000))

    assert status == 200
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["ACCOUNT_TAKEOVER"]
    assert body["matched_rules"] == ["R-DECLINE-FREEZE", "R-LESS-STRICT"]
    assert body["actions"] == [{"type": "FREEZE", "account_id": "A-101"}]
    assert session.accounts["A-101"].frozen is True


def test_strictest_decision_decline_then_hold_keeps_only_winning_decision_reasons() -> None:
    """Rule 1 DECLINE (stop=False, reason A) + Rule 2 HOLD (reason B) ->
    winning decision DECLINE, matched_rules [R1, R2], reason_codes [A]."""
    ruleset = {
        "version": "R-STRICTEST-REASONS",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R1",
                "priority": 10,
                "enabled": True,
                "when": {"all": []},
                "then": {"decision": "DECLINE", "reason": "A", "freeze": False},
                "stop": False,
            },
            {
                "id": "R2",
                "priority": 20,
                "enabled": True,
                "when": {"all": []},
                "then": {"decision": "HOLD", "reason": "B"},
                "stop": False,
            },
        ],
    }
    session = make_session(ruleset)
    decision, reason_codes, matched_rules, should_freeze, facts = evaluate_ruleset(
        session, make_transfer()
    )
    assert decision == "DECLINE"
    assert matched_rules == ["R1", "R2"]
    assert reason_codes == ["A"]
    assert should_freeze is False
    assert facts == {}


def test_same_winning_decision_omits_none_alongside_real_reason() -> None:
    """Two matched rules with the same winning decision, one with NONE and one with VELOCITY
    -> reason_codes is ['VELOCITY'] (no NONE alongside real reasons)."""
    ruleset = {
        "version": "R-NONE-FILTER",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-NONE",
                "priority": 10,
                "enabled": True,
                "when": {"all": []},
                "then": {"decision": "HOLD", "reason": "NONE"},
                "stop": False,
            },
            {
                "id": "R-VELOCITY",
                "priority": 20,
                "enabled": True,
                "when": {"all": []},
                "then": {"decision": "HOLD", "reason": "VELOCITY"},
                "stop": False,
            },
        ],
    }
    session = make_session(ruleset)
    decision, reason_codes, matched_rules, should_freeze, _ = evaluate_ruleset(
        session, make_transfer()
    )
    assert decision == "HOLD"
    assert matched_rules == ["R-NONE", "R-VELOCITY"]
    assert reason_codes == ["VELOCITY"]
    assert should_freeze is False


def test_non_matching_stop_rule_does_not_stop_and_none_reasons_handled() -> None:
    ruleset = {
        "version": "R-NONSTOP",
        "default": {"decision": "HOLD", "reason": "DORMANT_REACTIVATION"},
        "rules": [
            {
                "id": "R-NO-MATCH-STOP",
                "priority": 5,
                "enabled": True,
                "when": {"fact": "event.amount", "op": "gt", "value": 999999},
                "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
                "stop": True,
            },
            {
                "id": "R-MATCH-NONE",
                "priority": 10,
                "enabled": True,
                "when": {"fact": "event.amount", "op": "eq", "value": 5000},
                "then": {"decision": "APPROVE", "reason": "NONE"},
                "stop": True,
            },
        ],
    }
    session = make_session(ruleset)

    # Matching rule with reason "NONE" -> reason_codes == ["NONE"]
    d1, rc1, mr1, frz1, _ = evaluate_ruleset(session, make_transfer(amount=5000))
    assert (d1, rc1, mr1, frz1) == ("APPROVE", ["NONE"], ["R-MATCH-NONE"], False)

    # No rule matches -> falls back to default decision and default reason
    d2, rc2, mr2, frz2, _ = evaluate_ruleset(session, make_transfer(amount=1000))
    assert (d2, rc2, mr2, frz2) == ("HOLD", ["DORMANT_REACTIVATION"], [], False)


# ---------------------------------------------------------------------------
# 8. `facts` dict filtering: disabled rules, `event.*`, unknown keywords, nulls
# ---------------------------------------------------------------------------


def test_disabled_rules_excluded_from_evaluation_and_facts() -> None:
    ruleset = {
        "version": "R-DISABLED",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-DISABLED-1",
                "priority": 1,
                "enabled": False,
                "when": {
                    "all": [
                        {"fact": "f.cashouts_10m", "op": "gte", "value": 0},
                        {"fact": "account.balance", "op": "gte", "value": 0},
                    ]
                },
                "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
                "stop": True,
            },
            {
                "id": "R-ENABLED-1",
                "priority": 10,
                "enabled": True,
                "when": {
                    "all": [
                        {"fact": "event.rail", "op": "eq", "value": "NPSB"},
                        {"fact": "txn.hour", "op": "gte", "value": 0},
                        {"fact": "f.made_up_risk_score", "op": "is_missing"},
                    ]
                },
                "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY"},
                "stop": True,
            },
            {
                "id": "R-ENABLED-2-AFTER-STOP",
                "priority": 20,
                "enabled": True,
                "when": {
                    "all": [
                        {"fact": "counterparty.is_new", "op": "eq", "value": True},
                        {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 30},
                    ]
                },
                "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER"},
                "stop": False,
            },
        ],
    }
    session = make_session(ruleset)
    status, body = process_event(session, make_cashout(amount=5000))

    # MFS_CASHOUT has no `event.rail`, so R-ENABLED-1 does not match;
    # R-DISABLED-1 is skipped; R-ENABLED-2 does not match (counterparty.is_new is None on MFS_CASHOUT).
    assert status == 200
    assert body["decision"] == "APPROVE"
    assert body["matched_rules"] == []
    assert body["facts"] == {
        "txn.hour": 23,
        "counterparty.is_new": None,
        "f.mins_since_sim_swap": None,
    }
    # Disabled rule facts, event.* fields, and unknown keywords must NOT be present
    assert "f.cashouts_10m" not in body["facts"]
    assert "account.balance" not in body["facts"]
    assert "event.rail" not in body["facts"]
    assert "f.made_up_risk_score" not in body["facts"]

    # Now test with TRANSFER where R-ENABLED-1 matches and stops early
    status2, body2 = process_event(session, make_transfer(seq=3, amount=5000))
    assert status2 == 200
    assert body2["decision"] == "HOLD"
    assert body2["matched_rules"] == ["R-ENABLED-1"]
    assert body2["facts"] == {
        "txn.hour": 23,
        "counterparty.is_new": True,
        "f.mins_since_sim_swap": None,
    }
    assert "f.cashouts_10m" not in body2["facts"]
    assert "account.balance" not in body2["facts"]
    assert "event.rail" not in body2["facts"]
    assert "f.made_up_risk_score" not in body2["facts"]


def test_unknown_keyword_evaluates_as_missing_and_omitted_from_facts() -> None:
    ruleset = {
        "version": "R-UNKNOWN-FACT",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-UNK-GT",
                "priority": 10,
                "enabled": True,
                "when": {"fact": "f.out_count_999m", "op": "gt", "value": 0},
                "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY"},
                "stop": True,
            },
            {
                "id": "R-UNK-NEQ",
                "priority": 20,
                "enabled": True,
                "when": {"fact": "risk.score", "op": "neq", "value": 100},
                "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY"},
                "stop": True,
            },
            {
                "id": "R-UNK-NOT-NEQ",
                "priority": 30,
                "enabled": True,
                "when": {"not": {"fact": "risk.score", "op": "neq", "value": 100}},
                "then": {"decision": "HOLD", "reason": "SOCIAL_ENGINEERING_SCAM"},
                "stop": True,
            },
        ],
    }
    session = make_session(ruleset)
    decision, reason_codes, matched_rules, should_freeze, facts = evaluate_ruleset(
        session, make_transfer()
    )
    assert decision == "HOLD"
    assert reason_codes == ["SOCIAL_ENGINEERING_SCAM"]
    assert matched_rules == ["R-UNK-NOT-NEQ"]
    assert should_freeze is False
    assert facts == {}
