"""7-step bank decision pipeline for Night Watch events."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
import logging
from typing import Any

from src.compiler import CompilationError, compile_ruleset
from src.ledger import (
    apply_analyst_verdict,
    apply_approved_money_out,
    apply_held_money_out,
    credit_account,
    freeze_account,
    try_consume_hold_capacity,
)
from src.rule_engine import RuleEvalResult, evaluate_ruleset
from src.sequencer import EventResponse
from src.session_store import Session
from src.validator import MONEY_IN_TYPES, MONEY_OUT_TYPES

logger = logging.getLogger(__name__)

ERR_COMPILATION_FAILED = "COMPILATION_FAILED"

RuleEvaluator = Callable[[Session, dict[str, Any]], RuleEvalResult]
RuleCompiler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


def _record_event(session: Session, event: dict[str, Any]) -> None:
    """Append a processed event to night history and index it by `seq`."""
    session.history.append(event)
    session.events_by_seq[event["seq"]] = event


def evaluate_rules(session: Session, event: dict[str, Any]) -> RuleEvalResult:
    """Evaluate the session's active compiled ruleset against `event` (Step 4)."""
    return evaluate_ruleset(session, event)


def _format_fact_value(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _format_rule_explanation(
    decision: str,
    reason_codes: list[str],
    matched_rules: list[str],
    actions: list[dict[str, Any]],
    facts: dict[str, Any] | None = None,
) -> str:
    if reason_codes == ["HOLD_CAPACITY_EXCEEDED"]:
        rules_desc = ", ".join(matched_rules) if matched_rules else "default"
        base = f"APPROVE (HOLD_CAPACITY_EXCEEDED; matched {rules_desc})"
    elif matched_rules:
        freeze_suffix = " [FREEZE]" if actions else ""
        base = (
            f"{decision} by {', '.join(matched_rules)} "
            f"({', '.join(reason_codes)}){freeze_suffix}"
        )
    else:
        base = f"{decision} by default ({', '.join(reason_codes)})"

    if facts:
        facts_str = ", ".join(f"{k}={_format_fact_value(v)}" for k, v in facts.items())
        return f"{base}; facts: {facts_str}."
    return f"{base}."


def process_event(
    session: Session,
    event: dict[str, Any],
    *,
    rule_evaluator: RuleEvaluator | None = None,
) -> EventResponse:
    """Run a validated, in-order event through non-money handling or the 7-step pipeline."""
    event_type: str = event["type"]

    # Non-money events bypass the 7-step pipeline and return ACK.
    if event_type not in MONEY_IN_TYPES and event_type not in MONEY_OUT_TYPES:
        if event_type == "SESSION_START":
            session.active_rules = event["config"]["rules"]
        elif event_type == "ANALYST_VERDICT":
            apply_analyst_verdict(
                accounts=session.accounts,
                holds=session.holds,
                confirmed_fraud_payees=session.confirmed_fraud_payees,
                events_by_seq=session.events_by_seq,
                ref_seq=event["ref_seq"],
                verdict=event["verdict"],
            )
        elif event_type == "RULES_UPDATE":
            session.active_rules = event["rules"]
        elif event_type == "SESSION_END":
            session.mark_ended()

        _record_event(session, event)
        return (
            200,
            {
                "decision": "ACK",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
            },
        )

    account_id: str = event["account_id"]
    amount: int = event["amount"]

    # Step 1: Money coming in (credited even into a frozen account; no rules).
    if event_type in MONEY_IN_TYPES:
        new_balance = credit_account(session.accounts, account_id, amount)
        _record_event(session, event)
        return (
            200,
            {
                "decision": "APPROVE",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
                "balance_after": new_balance,
                "explanation": f"APPROVE incoming {event_type} of {amount} Taka to {account_id}.",
            },
        )

    # Money-out events proceed through Steps 2–7.
    account = session.accounts[account_id]

    # Step 2: Frozen account (checked before funds and rules).
    if account.frozen:
        _record_event(session, event)
        return (
            200,
            {
                "decision": "DECLINE",
                "reason_codes": ["ACCOUNT_FROZEN"],
                "matched_rules": [],
                "actions": [],
                "balance_after": account.available_balance,
                "explanation": (
                    f"DECLINE {event_type}: account {account_id} is frozen (ACCOUNT_FROZEN)."
                ),
            },
        )

    # Step 3: Insufficient funds (checked before rules).
    if account.available_balance < amount:
        _record_event(session, event)
        return (
            200,
            {
                "decision": "DECLINE",
                "reason_codes": ["INSUFFICIENT_FUNDS"],
                "matched_rules": [],
                "actions": [],
                "balance_after": account.available_balance,
                "explanation": (
                    f"DECLINE {event_type}: insufficient funds on {account_id} "
                    f"(available {account.available_balance} < amount {amount})."
                ),
            },
        )

    # Step 4: Rule engine evaluation.
    evaluator = evaluate_rules if rule_evaluator is None else rule_evaluator
    raw_decision, raw_reasons, raw_matched, should_freeze, facts = evaluator(session, event)
    decision = raw_decision
    reason_codes = list(raw_reasons)
    matched_rules = list(raw_matched)

    # Step 5: Per-Dhaka-hour analyst hold capacity.
    if decision == "HOLD":
        capacity: int = session.config["hold_capacity_per_hour"]
        if not try_consume_hold_capacity(session.hold_counts_by_hour, event["ts"], capacity):
            decision = "APPROVE"
            reason_codes = ["HOLD_CAPACITY_EXCEEDED"]

    # Step 6: Permanent account freeze on DECLINE with freeze=True.
    if decision == "DECLINE" and should_freeze:
        actions: list[dict[str, Any]] = [{"type": "FREEZE", "account_id": account_id}]
        freeze_account(session.accounts, account_id)
    else:
        actions = []

    # Step 7: Apply money effect, record event in history, and return response.
    if decision == "APPROVE":
        balance_after = apply_approved_money_out(session.accounts, event)
    elif decision == "HOLD":
        balance_after = apply_held_money_out(session.accounts, session.holds, event)
    else:
        balance_after = account.available_balance

    _record_event(session, event)
    explanation = _format_rule_explanation(decision, reason_codes, matched_rules, actions, facts)

    return (
        200,
        {
            "decision": decision,
            "reason_codes": reason_codes,
            "matched_rules": matched_rules,
            "actions": actions,
            "balance_after": balance_after,
            "facts": facts,
            "explanation": explanation,
        },
    )


def _fallback_empty_ruleset(raw_rules: Any) -> dict[str, Any]:
    """Build a zero-rule fallback ruleset preserving `version` and `default` (§1.8)."""
    if isinstance(raw_rules, dict):
        version = raw_rules.get("version", "")
        default_cfg = raw_rules.get("default", {"decision": "APPROVE", "reason": "NONE"})
    else:
        version = ""
        default_cfg = {"decision": "APPROVE", "reason": "NONE"}
    return {
        "version": version,
        "default": default_cfg,
        "rules": [],
    }


async def process_event_async(
    session: Session,
    event: dict[str, Any],
    *,
    rule_evaluator: RuleEvaluator | None = None,
    rule_compiler: RuleCompiler | None = None,
) -> EventResponse:
    """Async event handler that compiles English rulesets on SESSION_START and RULES_UPDATE."""
    event_type: str = event["type"]

    if event_type == "SESSION_START":
        raw_rules = event["config"]["rules"]
        compiler = compile_ruleset if rule_compiler is None else rule_compiler
        try:
            compiled = await compiler(raw_rules)
        except CompilationError as exc:
            logger.warning(
                "Rule compilation failed on SESSION_START (session=%s seq=%s): %s",
                session.session_id,
                event["seq"],
                exc,
            )
            session.active_rules = _fallback_empty_ruleset(raw_rules)
            return (422, {"error": ERR_COMPILATION_FAILED})

        session.active_rules = compiled
        _record_event(session, event)
        return (
            200,
            {
                "decision": "ACK",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
            },
        )

    if event_type == "RULES_UPDATE":
        raw_rules = event["rules"]
        compiler = compile_ruleset if rule_compiler is None else rule_compiler
        try:
            compiled = await compiler(raw_rules)
        except CompilationError as exc:
            logger.warning(
                "Rule compilation failed on RULES_UPDATE (session=%s seq=%s): %s",
                session.session_id,
                event["seq"],
                exc,
            )
            # §1.8: Keep the previous active ruleset untouched.
            return (422, {"error": ERR_COMPILATION_FAILED})

        session.active_rules = compiled
        _record_event(session, event)
        return (
            200,
            {
                "decision": "ACK",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
            },
        )

    return process_event(session, event, rule_evaluator=rule_evaluator)
