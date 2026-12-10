"""Comprehensive tests for Milestone 3: Bank Ledger & 7-Step Decision Pipeline."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

import src.pipeline as pipeline
from src.main import app, reset_sessions, session_store
from src.pipeline import RuleEvalResult
from src.session_store import Session

FIXTURE_NIGHT_0 = Path(__file__).resolve().parent / "fixtures" / "Night_Watch_Night_0.json"

TS_22_30 = "2026-12-10T22:30:00+06:00"
TS_23_10 = "2026-12-10T23:10:00+06:00"
TS_23_20 = "2026-12-10T23:20:00+06:00"
TS_23_59 = "2026-12-10T23:59:59+06:00"
TS_00_00 = "2026-12-11T00:00:00+06:00"


@pytest.fixture(autouse=True)
def _clean_state() -> None:
    reset_sessions()


@pytest.fixture()
def client() -> TestClient:
    return TestClient(app)


def make_customer(customer_id: str = "C-101", **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": customer_id,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 365,
        "last_active_days": 2,
        "avg_monthly_out": 25000,
        "home_geo": "Dhaka",
    }
    data.update(overrides)
    return data


def make_session_start(
    session_id: str = "S-1",
    seq: int = 1,
    hold_capacity_per_hour: int = 2,
    accounts: list[dict[str, Any]] | None = None,
    rules: dict[str, Any] | None = None,
    ts: str = TS_22_30,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "SESSION_START",
        "ts": ts,
        "received_at": ts,
        "config": {
            "night_start": "2026-12-10T22:30:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": hold_capacity_per_hour,
            "gap_timeout_ms": 1500,
            "accounts": accounts
            if accounts is not None
            else [
                {"account_id": "A-101", "customer_id": "C-101", "balance": 50000},
                {"account_id": "A-102", "customer_id": "C-102", "balance": 10000},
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


def make_transfer(
    session_id: str = "S-1",
    seq: int = 2,
    account_id: str = "A-101",
    customer_id: str = "C-101",
    amount: int = 10000,
    rail: str = "NPSB",
    counterparty_account_id: str = "X-771",
    ts: str = TS_23_10,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": ts,
        "customer": make_customer(customer_id),
        "account_id": account_id,
        "amount": amount,
        "rail": rail,
        "device_id": "D-01",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": counterparty_account_id,
            "bank": "Byte City Bank" if rail == "INTERNAL" else "Eastern Bank",
            "name": "Payee Name",
            "first_seen": None,
        },
        "memo": "payment",
    }


def make_salary_credit(
    session_id: str = "S-1",
    seq: int = 2,
    account_id: str = "A-101",
    customer_id: str = "C-101",
    amount: int = 25000,
    ts: str = TS_23_10,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "SALARY_CREDIT",
        "ts": ts,
        "received_at": ts,
        "customer": make_customer(customer_id),
        "account_id": account_id,
        "amount": amount,
        "source": "Employer Ltd",
    }


def make_remittance_in(
    session_id: str = "S-1",
    seq: int = 2,
    account_id: str = "A-101",
    customer_id: str = "C-101",
    amount: int = 15000,
    ts: str = TS_23_10,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "REMITTANCE_IN",
        "ts": ts,
        "received_at": ts,
        "customer": make_customer(customer_id),
        "account_id": account_id,
        "amount": amount,
        "source_country": "UK",
    }


def make_verdict(
    session_id: str = "S-1",
    seq: int = 3,
    ref_seq: int = 2,
    verdict: str = "FRAUD",
    ts: str = TS_23_20,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "ANALYST_VERDICT",
        "ts": ts,
        "received_at": ts,
        "ref_seq": ref_seq,
        "verdict": verdict,
    }


def make_card_txn(
    session_id: str = "S-1",
    seq: int = 2,
    account_id: str = "A-101",
    amount: int = 5000,
    ts: str = TS_23_10,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "CARD_TXN",
        "ts": ts,
        "received_at": ts,
        "customer": make_customer(),
        "account_id": account_id,
        "amount": amount,
        "card_id": "CARD-1",
        "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
        "entry_mode": "ONLINE",
    }


def make_mfs_cashout(
    session_id: str = "S-1",
    seq: int = 2,
    account_id: str = "A-101",
    amount: int = 5000,
    ts: str = TS_23_10,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "MFS_CASHOUT",
        "ts": ts,
        "received_at": ts,
        "customer": make_customer(),
        "account_id": account_id,
        "amount": amount,
        "agent_id": "AG-1",
        "geo": "Dhaka",
    }


def make_bill_pay(
    session_id: str = "S-1",
    seq: int = 2,
    account_id: str = "A-101",
    amount: int = 5000,
    ts: str = TS_23_10,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "BILL_PAY",
        "ts": ts,
        "received_at": ts,
        "customer": make_customer(),
        "account_id": account_id,
        "amount": amount,
        "biller_category": "ELECTRICITY",
    }


def post_event(client: TestClient, event: dict[str, Any]) -> dict[str, Any]:
    resp = client.post("/decide", json=event)
    assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
    return resp.json()


# ---------------------------------------------------------------------------
# 1. Non-money ACK schema & Step 1: Money-in (including frozen account)
# ---------------------------------------------------------------------------


def test_non_money_ack_omits_balance_and_facts(client: TestClient) -> None:
    body = post_event(client, make_session_start("S-ACK"))
    assert body == {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }
    assert "balance_after" not in body
    assert "facts" not in body
    assert "explanation" not in body


def test_money_in_credits_frozen_account_without_running_rules(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rules_called = False

    def spy_rules(session: Session, event: dict[str, Any]) -> RuleEvalResult:
        nonlocal rules_called
        rules_called = True
        return ("DECLINE", ["ACCOUNT_TAKEOVER"], ["R-1"], False, {})

    monkeypatch.setattr(pipeline, "evaluate_rules", spy_rules)

    post_event(client, make_session_start("S-IN"))
    session = session_store.get("S-IN")
    assert session is not None
    session.accounts["A-101"].frozen = True

    salary_resp = post_event(client, make_salary_credit("S-IN", seq=2, amount=20000))
    assert salary_resp["decision"] == "APPROVE"
    assert salary_resp["reason_codes"] == ["NONE"]
    assert salary_resp["matched_rules"] == []
    assert salary_resp["actions"] == []
    assert salary_resp["balance_after"] == 70000
    assert "facts" not in salary_resp
    assert isinstance(salary_resp["explanation"], str) and salary_resp["explanation"]

    remit_resp = post_event(client, make_remittance_in("S-IN", seq=3, amount=5000))
    assert remit_resp["decision"] == "APPROVE"
    assert remit_resp["reason_codes"] == ["NONE"]
    assert remit_resp["matched_rules"] == []
    assert remit_resp["actions"] == []
    assert remit_resp["balance_after"] == 75000
    assert "facts" not in remit_resp
    assert not rules_called
    assert session.accounts["A-101"].frozen is True


# ---------------------------------------------------------------------------
# 2. Step 2: Frozen account declines money-out before funds & rules
# ---------------------------------------------------------------------------


def test_frozen_account_declines_money_out_before_funds_and_rules(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rules_called = False

    def spy_rules(session: Session, event: dict[str, Any]) -> RuleEvalResult:
        nonlocal rules_called
        rules_called = True
        return ("APPROVE", ["NONE"], [], False, {"x": 1})

    monkeypatch.setattr(pipeline, "evaluate_rules", spy_rules)

    post_event(client, make_session_start("S-FRZ"))
    session = session_store.get("S-FRZ")
    assert session is not None
    session.accounts["A-101"].frozen = True

    # Amount exceeds balance (999999 > 50000), yet Step 2 (ACCOUNT_FROZEN) MUST beat Step 3.
    events = [
        make_transfer("S-FRZ", seq=2, amount=999999),
        make_mfs_cashout("S-FRZ", seq=3, amount=1000),
        make_card_txn("S-FRZ", seq=4, amount=1000),
        make_bill_pay("S-FRZ", seq=5, amount=1000),
    ]
    for evt in events:
        body = post_event(client, evt)
        assert body["decision"] == "DECLINE"
        assert body["reason_codes"] == ["ACCOUNT_FROZEN"]
        assert body["matched_rules"] == []
        assert body["actions"] == []
        assert body["balance_after"] == 50000
        assert "facts" not in body
        assert isinstance(body["explanation"], str) and body["explanation"]

    assert not rules_called
    assert [e["seq"] for e in session.history] == [1, 2, 3, 4, 5]


# ---------------------------------------------------------------------------
# 3. Step 3: Insufficient funds declines before rules
# ---------------------------------------------------------------------------


def test_insufficient_funds_declines_before_rules_and_allows_exact_balance(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rule_calls: list[int] = []

    def spy_rules(session: Session, event: dict[str, Any]) -> RuleEvalResult:
        rule_calls.append(event["seq"])
        return ("APPROVE", ["NONE"], [], False, {"account.balance": session.accounts[event["account_id"]].available_balance})

    monkeypatch.setattr(pipeline, "evaluate_rules", spy_rules)

    post_event(client, make_session_start("S-FUNDS"))
    session = session_store.get("S-FUNDS")
    assert session is not None

    # 50001 > 50000 -> Step 3 decline without calling rules
    body_over = post_event(client, make_transfer("S-FUNDS", seq=2, amount=50001))
    assert body_over["decision"] == "DECLINE"
    assert body_over["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert body_over["matched_rules"] == []
    assert body_over["actions"] == []
    assert body_over["balance_after"] == 50000
    assert "facts" not in body_over
    assert rule_calls == []

    # Exact balance (50000 == 50000) -> passes Step 3 and reaches Step 4
    body_exact = post_event(client, make_transfer("S-FUNDS", seq=3, amount=50000))
    assert body_exact["decision"] == "APPROVE"
    assert body_exact["balance_after"] == 0
    assert body_exact["facts"] == {"account.balance": 50000}
    assert rule_calls == [3]

    # Now balance is 0 -> any money-out fails at Step 3
    body_empty = post_event(client, make_bill_pay("S-FUNDS", seq=4, amount=1))
    assert body_empty["decision"] == "DECLINE"
    assert body_empty["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert body_empty["balance_after"] == 0
    assert "facts" not in body_empty
    assert rule_calls == [3]


# ---------------------------------------------------------------------------
# 4. INTERNAL transfers: APPROVE vs HOLD -> LEGIT vs HOLD -> FRAUD
# ---------------------------------------------------------------------------


def test_internal_transfer_approve_credits_receiver_immediately(client: TestClient) -> None:
    post_event(client, make_session_start("S-INT-APP"))
    session = session_store.get("S-INT-APP")
    assert session is not None

    body = post_event(
        client,
        make_transfer(
            "S-INT-APP",
            seq=2,
            account_id="A-101",
            amount=12000,
            rail="INTERNAL",
            counterparty_account_id="A-102",
        ),
    )
    assert body["decision"] == "APPROVE"
    assert body["balance_after"] == 38000
    assert session.accounts["A-101"].available_balance == 38000
    assert session.accounts["A-102"].available_balance == 22000


def test_internal_transfer_hold_delayed_credit_on_legit_and_release_on_fraud(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def always_hold(session: Session, event: dict[str, Any]) -> RuleEvalResult:
        return ("HOLD", ["MULE_ACTIVITY"], ["R-MULE-1"], False, {"f.test": 1})

    monkeypatch.setattr(pipeline, "evaluate_rules", always_hold)

    post_event(client, make_session_start("S-INT-HOLD", hold_capacity_per_hour=5))
    session = session_store.get("S-INT-HOLD")
    assert session is not None

    # Freeze receiver A-102 to verify incoming INTERNAL capture still credits frozen receiver
    session.accounts["A-102"].frozen = True

    # Hold #1 (seq=2): INTERNAL 15000 A-101 -> A-102
    hold1 = post_event(
        client,
        make_transfer(
            "S-INT-HOLD",
            seq=2,
            account_id="A-101",
            amount=15000,
            rail="INTERNAL",
            counterparty_account_id="A-102",
        ),
    )
    assert hold1["decision"] == "HOLD"
    assert hold1["balance_after"] == 35000
    assert session.accounts["A-101"].available_balance == 35000
    assert session.accounts["A-102"].available_balance == 10000  # NOT credited while OPEN
    assert session.holds[2].status == "OPEN"
    assert session.holds[2].is_internal is True
    assert session.holds[2].receiver_account_id == "A-102"

    # Verdict LEGIT on seq=2: sender stays debited, receiver credited +15000
    v_legit = post_event(client, make_verdict("S-INT-HOLD", seq=3, ref_seq=2, verdict="LEGIT"))
    assert v_legit == {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
    assert session.holds[2].status == "LEGIT"
    assert session.accounts["A-101"].available_balance == 35000
    assert session.accounts["A-102"].available_balance == 25000
    assert "A-102" not in session.confirmed_fraud_payees

    # Repeated verdict on already-resolved seq=2 has NO money effect
    post_event(client, make_verdict("S-INT-HOLD", seq=4, ref_seq=2, verdict="LEGIT"))
    assert session.accounts["A-101"].available_balance == 35000
    assert session.accounts["A-102"].available_balance == 25000

    # Hold #2 (seq=5): INTERNAL 20000 A-101 -> A-102
    hold2 = post_event(
        client,
        make_transfer(
            "S-INT-HOLD",
            seq=5,
            account_id="A-101",
            amount=20000,
            rail="INTERNAL",
            counterparty_account_id="A-102",
        ),
    )
    assert hold2["decision"] == "HOLD"
    assert hold2["balance_after"] == 15000
    assert session.accounts["A-102"].available_balance == 25000

    # Verdict FRAUD on seq=5: releases 20000 back to sender, receiver untouched, payee marked fraud
    post_event(client, make_verdict("S-INT-HOLD", seq=6, ref_seq=5, verdict="FRAUD"))
    assert session.holds[5].status == "FRAUD"
    assert session.accounts["A-101"].available_balance == 35000
    assert session.accounts["A-102"].available_balance == 25000
    assert "A-102" in session.confirmed_fraud_payees

    # Repeated FRAUD or subsequent LEGIT verdict on already-resolved seq=5 has NO money effect
    post_event(client, make_verdict("S-INT-HOLD", seq=7, ref_seq=5, verdict="FRAUD"))
    post_event(client, make_verdict("S-INT-HOLD", seq=8, ref_seq=5, verdict="LEGIT"))
    assert session.accounts["A-101"].available_balance == 35000
    assert session.accounts["A-102"].available_balance == 25000


# ---------------------------------------------------------------------------
# 5. Hold capacity per Dhaka hour & capacity non-restoration on verdict
# ---------------------------------------------------------------------------


def test_hold_capacity_per_dhaka_hour_and_no_restore_on_verdict(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def always_hold(session: Session, event: dict[str, Any]) -> RuleEvalResult:
        return (
            "HOLD",
            ["ACCOUNT_TAKEOVER"],
            ["R-ATO-01", "R-ATO-02"],
            False,
            {"f.dummy": True},
        )

    monkeypatch.setattr(pipeline, "evaluate_rules", always_hold)

    post_event(client, make_session_start("S-CAP", hold_capacity_per_hour=2))
    session = session_store.get("S-CAP")
    assert session is not None

    # Hold 1 in hour 2026-12-10T23
    r1 = post_event(client, make_transfer("S-CAP", seq=2, amount=5000, ts=TS_23_10))
    assert r1["decision"] == "HOLD"
    assert r1["reason_codes"] == ["ACCOUNT_TAKEOVER"]
    assert r1["matched_rules"] == ["R-ATO-01", "R-ATO-02"]
    assert r1["balance_after"] == 45000
    assert session.hold_counts_by_hour == {"2026-12-10T23": 1}

    # Hold 2 in hour 2026-12-10T23
    r2 = post_event(client, make_transfer("S-CAP", seq=3, amount=5000, ts=TS_23_20))
    assert r2["decision"] == "HOLD"
    assert r2["balance_after"] == 40000
    assert session.hold_counts_by_hour == {"2026-12-10T23": 2}

    # Resolve Hold 1 as FRAUD -> balance returns (+5000 -> 45000), but hour capacity does NOT come back!
    post_event(client, make_verdict("S-CAP", seq=4, ref_seq=2, verdict="FRAUD", ts=TS_23_20))
    assert session.accounts["A-101"].available_balance == 45000
    assert session.hold_counts_by_hour == {"2026-12-10T23": 2}

    # Attempt Hold 3 in SAME Dhaka hour (23:59:59) -> flips to APPROVE with HOLD_CAPACITY_EXCEEDED
    # and preserves matched_rules! Also applies as APPROVE (immediate internal credit).
    r3 = post_event(
        client,
        make_transfer(
            "S-CAP",
            seq=5,
            amount=5000,
            rail="INTERNAL",
            counterparty_account_id="A-102",
            ts=TS_23_59,
        ),
    )
    assert r3["decision"] == "APPROVE"
    assert r3["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert r3["matched_rules"] == ["R-ATO-01", "R-ATO-02"]
    assert r3["actions"] == []
    assert r3["balance_after"] == 40000
    assert r3["facts"] == {"f.dummy": True}
    assert session.accounts["A-102"].available_balance == 15000  # Credited immediately on APPROVE
    assert 5 not in session.holds  # Not a hold
    assert session.hold_counts_by_hour == {"2026-12-10T23": 2}  # Not incremented

    # Next Dhaka hour (2026-12-11T00:00:00) has fresh capacity
    r4 = post_event(client, make_transfer("S-CAP", seq=6, amount=5000, ts=TS_00_00))
    assert r4["decision"] == "HOLD"
    assert r4["reason_codes"] == ["ACCOUNT_TAKEOVER"]
    assert r4["balance_after"] == 35000
    assert session.hold_counts_by_hour == {"2026-12-10T23": 2, "2026-12-11T00": 1}


def test_hold_capacity_zero_flips_first_hold(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        pipeline,
        "evaluate_rules",
        lambda s, e: ("HOLD", ["SOCIAL_ENGINEERING_SCAM"], ["R-SCAM"], False, {}),
    )
    post_event(client, make_session_start("S-CAP0", hold_capacity_per_hour=0))
    session = session_store.get("S-CAP0")
    assert session is not None

    resp = post_event(client, make_transfer("S-CAP0", seq=2, amount=1000, ts=TS_23_10))
    assert resp["decision"] == "APPROVE"
    assert resp["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert resp["matched_rules"] == ["R-SCAM"]
    assert resp["balance_after"] == 49000
    assert session.hold_counts_by_hour == {}


# ---------------------------------------------------------------------------
# 6. ANALYST_VERDICT FRAUD marks confirmed_fraud_payees regardless of decision
# ---------------------------------------------------------------------------


def test_analyst_verdict_fraud_marks_payee_for_approved_and_declined_transfers(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    decisions = {
        2: ("APPROVE", ["NONE"], [], False, {}),
        3: ("DECLINE", ["SOCIAL_ENGINEERING_SCAM"], ["R-SCAM"], False, {}),
    }
    monkeypatch.setattr(
        pipeline,
        "evaluate_rules",
        lambda s, e: decisions[e["seq"]],
    )

    post_event(client, make_session_start("S-VERD"))
    session = session_store.get("S-VERD")
    assert session is not None

    # seq=2: APPROVE transfer to X-APP
    r2 = post_event(
        client,
        make_transfer("S-VERD", seq=2, amount=5000, counterparty_account_id="X-APP"),
    )
    assert r2["decision"] == "APPROVE"
    assert r2["balance_after"] == 45000

    # seq=3: Rule-DECLINE transfer to X-DEC
    r3 = post_event(
        client,
        make_transfer("S-VERD", seq=3, amount=5000, counterparty_account_id="X-DEC"),
    )
    assert r3["decision"] == "DECLINE"
    assert r3["balance_after"] == 45000

    # seq=4: Step-3 INSUFFICIENT_FUNDS decline transfer to X-INSUFF
    r4 = post_event(
        client,
        make_transfer("S-VERD", seq=4, amount=999999, counterparty_account_id="X-INSUFF"),
    )
    assert r4["decision"] == "DECLINE"
    assert r4["reason_codes"] == ["INSUFFICIENT_FUNDS"]

    # Verdict FRAUD on seq=2 (APPROVE), seq=3 (rule DECLINE), seq=4 (Step-3 DECLINE)
    post_event(client, make_verdict("S-VERD", seq=5, ref_seq=2, verdict="FRAUD"))
    post_event(client, make_verdict("S-VERD", seq=6, ref_seq=3, verdict="FRAUD"))
    post_event(client, make_verdict("S-VERD", seq=7, ref_seq=4, verdict="FRAUD"))

    # No balance changes for non-HOLD verdicts
    assert session.accounts["A-101"].available_balance == 45000
    assert session.confirmed_fraud_payees == {"X-APP", "X-DEC", "X-INSUFF"}

    # Verdict referencing non-existent / future seq or non-transfer event has no effect
    post_event(client, make_verdict("S-VERD", seq=8, ref_seq=99, verdict="FRAUD"))
    post_event(client, make_verdict("S-VERD", seq=9, ref_seq=1, verdict="FRAUD"))
    assert session.accounts["A-101"].available_balance == 45000
    assert session.confirmed_fraud_payees == {"X-APP", "X-DEC", "X-INSUFF"}


# ---------------------------------------------------------------------------
# 7. Step 6: Permanent FREEZE action on DECLINE with freeze=True
# ---------------------------------------------------------------------------


def test_permanent_freeze_on_decline_with_freeze_true(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def rule_fn(session: Session, event: dict[str, Any]) -> RuleEvalResult:
        if event["seq"] == 2:
            # Non-DECLINE with should_freeze=True must NOT freeze
            return ("APPROVE", ["NONE"], ["R-NOOP"], True, {})
        if event["seq"] == 3:
            # DECLINE with should_freeze=False must NOT freeze
            return ("DECLINE", ["CARD_TESTING"], ["R-SOFT"], False, {})
        # seq=4: DECLINE with should_freeze=True MUST freeze permanently
        return ("DECLINE", ["ACCOUNT_TAKEOVER"], ["R-ATO-FREEZE"], True, {"f.sim": 10})

    monkeypatch.setattr(pipeline, "evaluate_rules", rule_fn)

    post_event(client, make_session_start("S-FREEZE"))
    session = session_store.get("S-FREEZE")
    assert session is not None

    r2 = post_event(client, make_transfer("S-FREEZE", seq=2, amount=1000))
    assert r2["decision"] == "APPROVE"
    assert r2["actions"] == []
    assert r2["balance_after"] == 49000
    assert session.accounts["A-101"].frozen is False

    r3 = post_event(client, make_transfer("S-FREEZE", seq=3, amount=1000))
    assert r3["decision"] == "DECLINE"
    assert r3["actions"] == []
    assert r3["balance_after"] == 49000
    assert session.accounts["A-101"].frozen is False

    r4 = post_event(client, make_transfer("S-FREEZE", seq=4, amount=1000))
    assert r4["decision"] == "DECLINE"
    assert r4["reason_codes"] == ["ACCOUNT_TAKEOVER"]
    assert r4["matched_rules"] == ["R-ATO-FREEZE"]
    assert r4["actions"] == [{"type": "FREEZE", "account_id": "A-101"}]
    assert r4["balance_after"] == 49000
    assert r4["facts"] == {"f.sim": 10}
    assert session.accounts["A-101"].frozen is True

    # Every later money-out is declined at Step 2 with ACCOUNT_FROZEN
    r5 = post_event(client, make_transfer("S-FREEZE", seq=5, amount=100))
    assert r5["decision"] == "DECLINE"
    assert r5["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert r5["matched_rules"] == []
    assert r5["actions"] == []
    assert r5["balance_after"] == 49000
    assert "facts" not in r5

    # Money-in still credits the frozen account
    r6 = post_event(client, make_salary_credit("S-FREEZE", seq=6, amount=10000))
    assert r6["decision"] == "APPROVE"
    assert r6["balance_after"] == 59000
    assert session.accounts["A-101"].frozen is True


# ---------------------------------------------------------------------------
# 8. History ordering, rules update default, idempotency, and Night 0 check
# ---------------------------------------------------------------------------


def test_history_excludes_current_event_during_step4_and_ignores_duplicates(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_history_seqs: list[list[int]] = []

    def spy_rules(session: Session, event: dict[str, Any]) -> RuleEvalResult:
        seen_history_seqs.append([e["seq"] for e in session.history])
        return ("APPROVE", ["NONE"], [], False, {})

    monkeypatch.setattr(pipeline, "evaluate_rules", spy_rules)

    post_event(client, make_session_start("S-HIST"))
    t2 = make_transfer("S-HIST", seq=2, amount=5000)
    r2_first = post_event(client, t2)
    r2_dup = post_event(client, t2)  # Exact duplicate
    assert r2_dup == r2_first

    r3 = post_event(client, make_transfer("S-HIST", seq=3, amount=5000))
    assert r3["balance_after"] == 40000

    session = session_store.get("S-HIST")
    assert session is not None
    # During seq=2, history had [1]; during seq=3, history had [1, 2]
    assert seen_history_seqs == [[1], [1, 2]]
    assert [e["seq"] for e in session.history] == [1, 2, 3]


def test_rules_update_changes_active_ruleset_default(client: TestClient) -> None:
    post_event(client, make_session_start("S-RMOD", hold_capacity_per_hour=5))
    post_event(
        client,
        {
            "session_id": "S-RMOD",
            "seq": 2,
            "type": "RULES_UPDATE",
            "ts": TS_23_10,
            "received_at": TS_23_10,
            "rules": {
                "version": "R-2",
                "default": {"decision": "HOLD", "reason": "NONE"},
                "rules": [],
            },
        },
    )
    resp = post_event(client, make_transfer("S-RMOD", seq=3, amount=4000))
    assert resp["decision"] == "HOLD"
    assert resp["reason_codes"] == ["NONE"]
    assert resp["balance_after"] == 46000


def test_night_0_seq6_balance_after_65000(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def noop_compiler(raw_rules: dict[str, Any]) -> dict[str, Any]:
        return {
            "version": raw_rules.get("version", ""),
            "default": raw_rules.get("default", {"decision": "APPROVE", "reason": "NONE"}),
            "rules": [],
        }

    monkeypatch.setattr(pipeline, "compile_ruleset", noop_compiler)
    fixture = json.loads(FIXTURE_NIGHT_0.read_text(encoding="utf-8"))
    responses_by_seq: dict[int, dict[str, Any]] = {}
    for delivery in fixture["deliveries"]:
        evt = delivery["event"]
        responses_by_seq[evt["seq"]] = post_event(client, evt)

    seq6 = responses_by_seq[6]
    assert seq6["decision"] == "APPROVE"
    assert seq6["balance_after"] == 65000
    assert seq6["reason_codes"] == ["NONE"]
    assert seq6["matched_rules"] == []
    assert seq6["actions"] == []
    assert seq6["facts"] == {}
    assert isinstance(seq6["explanation"], str) and seq6["explanation"]
