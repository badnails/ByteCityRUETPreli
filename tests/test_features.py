"""Unit and integration tests for built-in facts and historical `f.*` feature store."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
from typing import Any

import pytest

from src.features import (
    BUILTIN_FACT_NAMES,
    FEATURE_NAMES,
    FEATURE_SPECS,
    compute_fact,
    compute_facts,
)
from src.pipeline import process_event
from src.session_store import Session

DHAKA_TZ = timezone(timedelta(hours=6))
BASE_TIME = datetime(2026, 12, 10, 23, 0, 0, tzinfo=DHAKA_TZ)


def _ts(offset_seconds: int = 0, base: datetime = BASE_TIME) -> str:
    return (base + timedelta(seconds=offset_seconds)).strftime("%Y-%m-%dT%H:%M:%S+06:00")


def _customer(
    cust_id: str = "C-1",
    *,
    home_geo: str = "Dhaka",
    avg_monthly_out: int = 30000,
) -> dict[str, Any]:
    return {
        "id": cust_id,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 365,
        "last_active_days": 2,
        "avg_monthly_out": avg_monthly_out,
        "home_geo": home_geo,
    }


def _make_session(accounts: list[dict[str, Any]] | None = None) -> Session:
    if accounts is None:
        accounts = [
            {"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
            {"account_id": "A-2", "customer_id": "C-2", "balance": 50000},
            {"account_id": "A-3", "customer_id": "C-3", "balance": 75000},
        ]
    start_payload = {
        "session_id": "S-FEAT",
        "seq": 1,
        "type": "SESSION_START",
        "ts": _ts(-3600),
        "received_at": _ts(-3600),
        "config": {
            "night_start": _ts(-3600),
            "night_end": _ts(14400),
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": accounts,
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }
    return Session.from_start_event(start_payload)


def _transfer(
    seq: int,
    offset_seconds: int = 0,
    *,
    account_id: str = "A-1",
    cust_id: str = "C-1",
    amount: int = 10000,
    rail: str = "NPSB",
    device_id: str = "D-1",
    geo: str = "Dhaka",
    home_geo: str = "Dhaka",
    avg_monthly_out: int = 30000,
    cp_account_id: str = "X-100",
    first_seen: str | None = None,
    memo: Any = ...,
    ts_override: str | None = None,
    received_at_offset: int | None = None,
) -> dict[str, Any]:
    ts = ts_override if ts_override is not None else _ts(offset_seconds)
    recv_ts = _ts(offset_seconds if received_at_offset is None else received_at_offset)
    ev: dict[str, Any] = {
        "session_id": "S-FEAT",
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": recv_ts,
        "customer": _customer(cust_id, home_geo=home_geo, avg_monthly_out=avg_monthly_out),
        "account_id": account_id,
        "amount": amount,
        "rail": rail,
        "device_id": device_id,
        "geo": geo,
        "counterparty": {
            "account_id": cp_account_id,
            "bank": "Other Bank",
            "name": "Payee",
            "first_seen": first_seen,
        },
    }
    if memo is not ...:
        ev["memo"] = memo
    return ev


def _mfs(
    seq: int,
    offset_seconds: int = 0,
    *,
    account_id: str = "A-1",
    cust_id: str = "C-1",
    amount: int = 5000,
    agent_id: Any = "AG-1",
    geo: str = "Dhaka",
    home_geo: str = "Dhaka",
    avg_monthly_out: int = 30000,
    memo: Any = ...,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ev: dict[str, Any] = {
        "session_id": "S-FEAT",
        "seq": seq,
        "type": "MFS_CASHOUT",
        "ts": _ts(offset_seconds),
        "received_at": _ts(offset_seconds),
        "customer": _customer(cust_id, home_geo=home_geo, avg_monthly_out=avg_monthly_out),
        "account_id": account_id,
        "amount": amount,
        "agent_id": agent_id,
        "geo": geo,
    }
    if memo is not ...:
        ev["memo"] = memo
    if extra:
        ev.update(extra)
    return ev


def _card(
    seq: int,
    offset_seconds: int = 0,
    *,
    account_id: str = "A-1",
    cust_id: str = "C-1",
    amount: int = 2000,
    card_id: str = "CARD-1",
    avg_monthly_out: int = 30000,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ev: dict[str, Any] = {
        "session_id": "S-FEAT",
        "seq": seq,
        "type": "CARD_TXN",
        "ts": _ts(offset_seconds),
        "received_at": _ts(offset_seconds),
        "customer": _customer(cust_id, avg_monthly_out=avg_monthly_out),
        "account_id": account_id,
        "amount": amount,
        "card_id": card_id,
        "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
        "entry_mode": "ONLINE",
    }
    if extra:
        ev.update(extra)
    return ev


def _bill_pay(
    seq: int,
    offset_seconds: int = 0,
    *,
    account_id: str = "A-1",
    cust_id: str = "C-1",
    amount: int = 1500,
    avg_monthly_out: int = 30000,
) -> dict[str, Any]:
    return {
        "session_id": "S-FEAT",
        "seq": seq,
        "type": "BILL_PAY",
        "ts": _ts(offset_seconds),
        "received_at": _ts(offset_seconds),
        "customer": _customer(cust_id, avg_monthly_out=avg_monthly_out),
        "account_id": account_id,
        "amount": amount,
        "biller_category": "ELECTRICITY",
    }


def _login(
    seq: int,
    offset_seconds: int = 0,
    *,
    cust_id: str = "C-1",
    device_id: Any = "D-1",
    geo: str = "Dhaka",
    success: bool = False,
) -> dict[str, Any]:
    return {
        "session_id": "S-FEAT",
        "seq": seq,
        "type": "LOGIN",
        "ts": _ts(offset_seconds),
        "received_at": _ts(offset_seconds),
        "customer": _customer(cust_id),
        "device_id": device_id,
        "geo": geo,
        "success": success,
    }


def _sim_swap(seq: int, offset_seconds: int = 0, *, cust_id: str = "C-1") -> dict[str, Any]:
    return {
        "session_id": "S-FEAT",
        "seq": seq,
        "type": "SIM_SWAP",
        "ts": _ts(offset_seconds),
        "received_at": _ts(offset_seconds),
        "customer": _customer(cust_id),
    }


def _device_change(
    seq: int,
    offset_seconds: int = 0,
    *,
    cust_id: str = "C-1",
    old_device_id: str = "D-old",
    new_device_id: str | None = "D-new",
) -> dict[str, Any]:
    ev: dict[str, Any] = {
        "session_id": "S-FEAT",
        "seq": seq,
        "type": "DEVICE_CHANGE",
        "ts": _ts(offset_seconds),
        "received_at": _ts(offset_seconds),
        "customer": _customer(cust_id),
        "old_device_id": old_device_id,
    }
    if new_device_id is not None:
        ev["new_device_id"] = new_device_id
    return ev


def _password_reset(
    seq: int,
    offset_seconds: int = 0,
    *,
    cust_id: str = "C-1",
    device_id: str = "D-1",
    method: str | None = "SMS_OTP",
) -> dict[str, Any]:
    ev: dict[str, Any] = {
        "session_id": "S-FEAT",
        "seq": seq,
        "type": "PASSWORD_RESET",
        "ts": _ts(offset_seconds),
        "received_at": _ts(offset_seconds),
        "customer": _customer(cust_id),
        "device_id": device_id,
    }
    if method is not None:
        ev["method"] = method
    return ev


def _beneficiary_add(
    seq: int,
    offset_seconds: int = 0,
    *,
    cust_id: str = "C-1",
    ben_account_id: str = "X-100",
) -> dict[str, Any]:
    return {
        "session_id": "S-FEAT",
        "seq": seq,
        "type": "BENEFICIARY_ADD",
        "ts": _ts(offset_seconds),
        "received_at": _ts(offset_seconds),
        "customer": _customer(cust_id),
        "beneficiary": {
            "account_id": ben_account_id,
            "bank": "Other Bank",
            "name": "Beneficiary",
        },
    }


def _salary_credit(
    seq: int,
    offset_seconds: int = 0,
    *,
    account_id: str = "A-1",
    cust_id: str = "C-1",
    amount: int = 25000,
) -> dict[str, Any]:
    return {
        "session_id": "S-FEAT",
        "seq": seq,
        "type": "SALARY_CREDIT",
        "ts": _ts(offset_seconds),
        "received_at": _ts(offset_seconds),
        "customer": _customer(cust_id),
        "account_id": account_id,
        "amount": amount,
        "source": "Employer",
    }


# ---------------------------------------------------------------------------
# 1. Spec table completeness check
# ---------------------------------------------------------------------------

def test_keyword_table_completeness() -> None:
    """Verify every built-in fact (8) and every concrete f.* feature (49) in §2 is registered."""
    spec_path = Path(__file__).resolve().parent.parent / "docs" / "spec" / "04_keyword_table.md"
    text = spec_path.read_text(encoding="utf-8")

    # Extract Built-in facts section
    builtin_section = text.split("## Built-in facts", 1)[1].split("## Features", 1)[0]
    spec_builtins = set(re.findall(r"^\| `([^`]+)` \|", builtin_section, flags=re.MULTILINE))
    assert len(spec_builtins) == 8
    assert BUILTIN_FACT_NAMES == spec_builtins

    # Extract Features section and expand {N} parameterizations
    features_section = text.split("## Features", 1)[1].split("## Outcome words", 1)[0]
    rows = re.findall(r"^\| `([^`]+)` \| (.+) \|$", features_section, flags=re.MULTILINE)
    assert len(rows) == 39

    expanded: set[str] = set()
    for kw, desc in rows:
        if "{N}" in kw:
            # Parse explicit listed windows from "`N` is `20`, `30`, `45` or `60`"
            match = re.search(r"`N` is ([^;]+);", desc)
            assert match is not None, f"Could not parse N values for {kw}"
            nums = re.findall(r"`(\d+)`", match.group(1))
            for n in nums:
                expanded.add(kw.replace("{N}", n))
        else:
            expanded.add(kw)

    assert len(expanded) == 49
    assert FEATURE_NAMES == expanded

    # Verify the exact 6 current-event-inclusive features
    inclusive = {name for name, spec in FEATURE_SPECS.items() if spec.include_current}
    assert inclusive == {
        "f.agents_90m",
        "f.card_max_120m",
        "f.cp_senders_30m",
        "f.out_sum_30m_inc",
        "f.senders_15m",
        "f.senders_to_cp_60m",
    }


# ---------------------------------------------------------------------------
# 2. All 8 Built-in Facts
# ---------------------------------------------------------------------------

def test_builtin_account_balance_before_deduction_and_applicability() -> None:
    session = _make_session()
    seen_balances: list[int | None] = []

    def capture_balance_evaluator(sess: Session, ev: dict[str, Any]):
        seen_balances.append(compute_fact(sess, ev, "account.balance"))
        return "APPROVE", ["NONE"], [], False, {"account.balance": compute_fact(sess, ev, "account.balance")}

    # First transfer: balance before is 100000, after is 70000
    status, body = process_event(
        session,
        _transfer(2, 0, amount=30000),
        rule_evaluator=capture_balance_evaluator,
    )
    assert status == 200
    assert seen_balances[-1] == 100000
    assert body["facts"]["account.balance"] == 100000
    assert body["balance_after"] == 70000

    # Second money-out (MFS): balance before is 70000
    status, body = process_event(
        session,
        _mfs(3, 60, amount=10000),
        rule_evaluator=capture_balance_evaluator,
    )
    assert seen_balances[-1] == 70000
    assert body["balance_after"] == 60000

    # CARD_TXN and BILL_PAY also get account.balance
    assert compute_fact(session, _card(4, 120, amount=5000), "account.balance") == 60000
    assert compute_fact(session, _bill_pay(5, 180, amount=2000), "account.balance") == 60000

    # Non-money-out events return None
    assert compute_fact(session, _salary_credit(6, 240), "account.balance") is None
    assert compute_fact(session, _login(7, 300), "account.balance") is None


def test_builtin_txn_hour_dhaka_clock() -> None:
    session = _make_session()

    ev_23 = _transfer(2, ts_override="2026-12-10T23:59:59+06:00")
    ev_00 = _mfs(3, 0)
    ev_00["ts"] = "2026-12-11T00:00:00+06:00"
    ev_02 = _card(4, 0)
    ev_02["ts"] = "2026-12-11T02:45:10+06:00"
    ev_09 = _bill_pay(5, 0)
    ev_09["ts"] = "2026-12-11T09:10:00+06:00"

    assert compute_fact(session, ev_23, "txn.hour") == 23
    assert compute_fact(session, ev_00, "txn.hour") == 0
    assert compute_fact(session, ev_02, "txn.hour") == 2
    assert compute_fact(session, ev_09, "txn.hour") == 9

    # Non-money-out events return None
    assert compute_fact(session, _salary_credit(6, 0), "txn.hour") is None
    assert compute_fact(session, _login(7, 0), "txn.hour") is None


def test_builtin_txn_geo_is_home() -> None:
    session = _make_session()

    assert compute_fact(session, _transfer(2, geo="Dhaka", home_geo="Dhaka"), "txn.geo_is_home") is True
    assert compute_fact(session, _transfer(3, geo="dhaka", home_geo="Dhaka"), "txn.geo_is_home") is False
    assert compute_fact(session, _mfs(4, geo="Rajshahi", home_geo="Rajshahi"), "txn.geo_is_home") is True
    assert compute_fact(session, _mfs(5, geo="Chattogram", home_geo="Rajshahi"), "txn.geo_is_home") is False

    # CARD_TXN, BILL_PAY, LOGIN, SALARY_CREDIT -> None (even if unknown extra geo is attached)
    assert compute_fact(session, _card(6, extra={"geo": "Dhaka"}), "txn.geo_is_home") is None
    assert compute_fact(session, _bill_pay(7), "txn.geo_is_home") is None
    assert compute_fact(session, _login(8, geo="Dhaka"), "txn.geo_is_home") is None
    assert compute_fact(session, _salary_credit(9), "txn.geo_is_home") is None


def test_builtin_txn_amount_pct_of_monthly_avg() -> None:
    session = _make_session()

    # Exact floor division: 2 * 100 // 3 == 66 (not rounded to 67)
    assert compute_fact(session, _transfer(2, amount=2, avg_monthly_out=3), "txn.amount_pct_of_monthly_avg") == 66
    assert compute_fact(session, _mfs(3, amount=15000, avg_monthly_out=30000), "txn.amount_pct_of_monthly_avg") == 50
    # avg_monthly_out == 0 -> max(1, 0) == 1
    assert compute_fact(session, _card(4, amount=5000, avg_monthly_out=0), "txn.amount_pct_of_monthly_avg") == 500000
    # Large >64-bit integer exact precision
    big_amt = 10**20 + 2
    assert compute_fact(session, _bill_pay(5, amount=big_amt, avg_monthly_out=3), "txn.amount_pct_of_monthly_avg") == (
        (big_amt * 100) // 3
    )

    # Non-money-out returns None
    assert compute_fact(session, _salary_credit(6, amount=10000), "txn.amount_pct_of_monthly_avg") is None
    assert compute_fact(session, _login(7), "txn.amount_pct_of_monthly_avg") is None


def test_builtin_counterparty_is_new_and_first_seen_days() -> None:
    session = _make_session()

    new_tr = _transfer(2, first_seen=None, ts_override="2026-12-10T23:20:00+06:00")
    assert compute_fact(session, new_tr, "counterparty.is_new") is True
    assert compute_fact(session, new_tr, "counterparty.first_seen_days") is None

    # Cross-midnight Dhaka date: 2026-12-11T01:30:00+06:00 is Dec 11 in Dhaka (still Dec 10 in UTC!)
    known_tr = _transfer(3, first_seen="2026-12-10", ts_override="2026-12-11T01:30:00+06:00")
    assert compute_fact(session, known_tr, "counterparty.is_new") is False
    assert compute_fact(session, known_tr, "counterparty.first_seen_days") == 1

    same_day_tr = _transfer(4, first_seen="2026-12-10", ts_override="2026-12-10T23:59:59+06:00")
    assert compute_fact(session, same_day_tr, "counterparty.first_seen_days") == 0

    older_tr = _transfer(5, first_seen="2026-01-01", ts_override="2026-12-10T23:00:00+06:00")
    assert compute_fact(session, older_tr, "counterparty.first_seen_days") == 343

    # Non-TRANSFER events return None
    for ev in (_mfs(6), _card(7), _bill_pay(8), _login(9)):
        assert compute_fact(session, ev, "counterparty.is_new") is None
        assert compute_fact(session, ev, "counterparty.first_seen_days") is None


def test_builtin_counterparty_confirmed_fraud() -> None:
    session = _make_session()
    tr1 = _transfer(2, 0, cp_account_id="X-999")
    assert compute_fact(session, tr1, "counterparty.confirmed_fraud") is False

    # Process tr1 and then mark it FRAUD via ANALYST_VERDICT
    process_event(session, tr1)
    verdict = {
        "session_id": "S-FEAT",
        "seq": 3,
        "type": "ANALYST_VERDICT",
        "ts": _ts(60),
        "received_at": _ts(60),
        "ref_seq": 2,
        "verdict": "FRAUD",
    }
    process_event(session, verdict)

    assert compute_fact(session, _transfer(4, 120, cp_account_id="X-999"), "counterparty.confirmed_fraud") is True
    assert compute_fact(session, _transfer(5, 120, cp_account_id="X-111"), "counterparty.confirmed_fraud") is False
    assert compute_fact(session, _mfs(6, 120), "counterparty.confirmed_fraud") is None


def test_builtin_counterparty_mins_since_beneficiary_add() -> None:
    session = _make_session()

    # Never added -> None
    assert compute_fact(session, _transfer(2, 0, cp_account_id="X-500"), "counterparty.mins_since_beneficiary_add") is None

    # Another customer adds X-500 -> does not count for C-1
    session.history.append(_beneficiary_add(2, -300, cust_id="C-2", ben_account_id="X-500"))
    # C-1 adds a different payee X-600 -> does not count for X-500
    session.history.append(_beneficiary_add(3, -240, cust_id="C-1", ben_account_id="X-600"))
    assert compute_fact(session, _transfer(4, 0, cust_id="C-1", cp_account_id="X-500"), "counterparty.mins_since_beneficiary_add") is None

    # C-1 adds X-500 twice: first at -600s (10 min), then at -119s (1 min 59s -> floors to 1)
    session.history.append(_beneficiary_add(5, -600, cust_id="C-1", ben_account_id="X-500"))
    session.history.append(_beneficiary_add(6, -119, cust_id="C-1", ben_account_id="X-500"))
    assert compute_fact(session, _transfer(7, 0, cust_id="C-1", cp_account_id="X-500"), "counterparty.mins_since_beneficiary_add") == 1

    # 59 seconds -> floors to 0; 60 seconds -> 1
    assert compute_fact(session, _transfer(8, -60, cust_id="C-1", cp_account_id="X-500"), "counterparty.mins_since_beneficiary_add") == 0
    assert compute_fact(session, _transfer(9, -59, cust_id="C-1", cp_account_id="X-500"), "counterparty.mins_since_beneficiary_add") == 1

    # Non-TRANSFER -> None
    assert compute_fact(session, _mfs(10, 0, cust_id="C-1"), "counterparty.mins_since_beneficiary_add") is None


# ---------------------------------------------------------------------------
# 3. Window Boundaries, Floor Rounding, Declined Events, Undefined Features
# ---------------------------------------------------------------------------

def test_closed_window_boundaries_and_ignores_received_at() -> None:
    session = _make_session()
    # Current event at offset 0. Window W=10m => [-600, 0] inclusive.
    session.history.extend([
        _transfer(2, -601, amount=1000, received_at_offset=-10),   # 1s outside window (received_at inside!)
        _transfer(3, -600, amount=2000, received_at_offset=-500),  # exact lower bound -> INCLUDED
        _transfer(4, -300, amount=3000),                           # middle -> INCLUDED
        _transfer(5, 0, amount=4000),                              # exact upper bound -> INCLUDED
        _transfer(6, 1, amount=5000),                              # 1s in future -> EXCLUDED
    ])

    curr = _transfer(7, 0, amount=9999)
    assert compute_fact(session, curr, "f.out_count_10m") == 3
    # For W=15m => [-900, 0], seq=2 (-601) IS included (4 events: 2,3,4,5)
    assert compute_fact(session, curr, "f.out_count_15m") == 4
    assert compute_fact(session, curr, "f.out_sum_15m") == 1000 + 2000 + 3000 + 4000


def test_mins_since_floor_rounding() -> None:
    session = _make_session()
    session.history.append(_sim_swap(2, 0, cust_id="C-1"))

    assert compute_fact(session, _transfer(3, 0, cust_id="C-1"), "f.mins_since_sim_swap") == 0
    assert compute_fact(session, _transfer(4, 59, cust_id="C-1"), "f.mins_since_sim_swap") == 0
    assert compute_fact(session, _transfer(5, 60, cust_id="C-1"), "f.mins_since_sim_swap") == 1
    assert compute_fact(session, _transfer(6, 119, cust_id="C-1"), "f.mins_since_sim_swap") == 1
    assert compute_fact(session, _transfer(7, 120, cust_id="C-1"), "f.mins_since_sim_swap") == 2


def test_declined_events_count_in_history() -> None:
    session = _make_session(accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 5000}])

    # Step 3 DECLINE (INSUFFICIENT_FUNDS)
    _, r1 = process_event(session, _transfer(2, -120, amount=9000))
    assert r1["decision"] == "DECLINE"
    assert r1["reason_codes"] == ["INSUFFICIENT_FUNDS"]

    # Step 4 rule DECLINE
    def decline_all(sess: Session, ev: dict[str, Any]):
        return "DECLINE", ["ACCOUNT_TAKEOVER"], ["R-1"], False, {}

    _, r2 = process_event(session, _transfer(3, -60, amount=2000), rule_evaluator=decline_all)
    assert r2["decision"] == "DECLINE"

    # Both declined events MUST count in feature history for seq=4
    curr = _transfer(4, 0, amount=1000)
    assert compute_fact(session, curr, "f.out_count_10m") == 2
    assert compute_fact(session, curr, "f.out_sum_15m") == 11000
    assert compute_fact(session, curr, "f.mins_since_out") == 1


def test_empty_set_defaults_and_missing_join_key() -> None:
    session = _make_session()

    # TRANSFER has account_id, customer.id, device_id, counterparty.account_id, NO card_id
    tr = _transfer(2, 0)
    # Count / sum / distinct_count with present join key -> 0
    assert compute_fact(session, tr, "f.out_count_10m") == 0
    assert compute_fact(session, tr, "f.out_sum_15m") == 0
    assert compute_fact(session, tr, "f.failed_logins_45m") == 0
    assert compute_fact(session, tr, "f.devices_60m") == 0
    assert compute_fact(session, tr, "f.payers_60m") == 0
    assert compute_fact(session, tr, "f.agents_90m") == 0
    # Max / last_* / mins_since_* with present join key -> None
    assert compute_fact(session, tr, "f.tr_max_60m") is None
    assert compute_fact(session, tr, "f.cash_max_45m") is None
    assert compute_fact(session, tr, "f.last_memo") is None
    assert compute_fact(session, tr, "f.last_out_memo") is None
    assert compute_fact(session, tr, "f.last_reset_method") is None
    assert compute_fact(session, tr, "f.new_device") is None
    assert compute_fact(session, tr, "f.mins_since_sim_swap") is None
    assert compute_fact(session, tr, "f.mins_since_out") is None

    # Missing join key (card_id absent on TRANSFER) -> None even for counts!
    assert compute_fact(session, tr, "f.card_cnt_5m") is None
    assert compute_fact(session, tr, "f.card_30m") is None
    assert compute_fact(session, tr, "f.small_card_10m") is None
    assert compute_fact(session, tr, "f.card_max_120m") is None

    # CARD_TXN has card_id (count=0, max=None/own), lacks device_id and counterparty.account_id -> None
    card = _card(3, 0, amount=500)
    assert compute_fact(session, card, "f.card_cnt_5m") == 0
    assert compute_fact(session, card, "f.card_max_30m") is None
    assert compute_fact(session, card, "f.dev_fail_30m") is None
    assert compute_fact(session, card, "f.dev_big_60m") is None
    assert compute_fact(session, card, "f.dev_people_60m") is None
    assert compute_fact(session, card, "f.payers_60m") is None
    assert compute_fact(session, card, "f.cp_senders_30m") is None


def test_undefined_features_return_none() -> None:
    session = _make_session()
    session.history.append(_login(2, -60, cust_id="C-1", success=False))
    session.history.append(_transfer(3, -60, amount=1000))
    curr = _transfer(4, 0, amount=1000)

    undefined_names = [
        "f.failed_logins_10m",
        "f.failed_logins_15m",
        "f.failed_logins_90m",
        "f.out_count_5m",
        "f.out_count_45m",
        "f.out_count_60m",
        "f.out_sum_10m",
        "f.out_sum_45m",
        "f.out_sum_120m",
        "f.risk_score",
        "risk_score",
        "f.mins_since_beneficiary_add",
        "account.unknown",
        "event.amount",
    ]
    for name in undefined_names:
        assert compute_fact(session, curr, name) is None, f"{name} must return None"


# ---------------------------------------------------------------------------
# 4. All 6 Current-Event-Inclusive Features (qualifying & non-qualifying)
# ---------------------------------------------------------------------------

def test_inclusive_f_agents_90m() -> None:
    session = _make_session()
    session.history.extend([
        _mfs(2, -5401, account_id="A-1", agent_id="AG-OLD"),  # outside 90m
        _mfs(3, -5400, account_id="A-1", agent_id="AG-1"),    # exact boundary
        _mfs(4, -600, account_id="A-2", agent_id="AG-OTHER"), # other account
    ])

    # Qualifying current event with NEW agent -> 2
    assert compute_fact(session, _mfs(5, 0, account_id="A-1", agent_id="AG-2"), "f.agents_90m") == 2
    # Qualifying current event with SAME agent -> still 1
    assert compute_fact(session, _mfs(6, 0, account_id="A-1", agent_id="AG-1"), "f.agents_90m") == 1
    # Non-qualifying current event type (TRANSFER has account_id, not MFS_CASHOUT) -> only history (1)
    assert compute_fact(session, _transfer(7, 0, account_id="A-1"), "f.agents_90m") == 1


def test_inclusive_f_card_max_120m() -> None:
    session = _make_session()

    # Empty history + qualifying CARD_TXN -> current event's own amount
    assert compute_fact(session, _card(2, 0, card_id="CARD-1", amount=750), "f.card_max_120m") == 750

    # Add history inside and outside 120m (7200s)
    session.history.extend([
        _card(2, -7201, card_id="CARD-1", amount=99999),  # outside 120m
        _card(3, -7200, card_id="CARD-1", amount=5000),   # exact boundary
        _card(4, -600, card_id="CARD-2", amount=80000),   # different card
    ])

    # Current amount smaller than history -> 5000
    assert compute_fact(session, _card(5, 0, card_id="CARD-1", amount=2000), "f.card_max_120m") == 5000
    # Current amount larger than history -> 12000
    assert compute_fact(session, _card(6, 0, card_id="CARD-1", amount=12000), "f.card_max_120m") == 12000
    # Non-qualifying event type carrying card_id (synthetic) -> ignores current amount (5000)
    non_card = _transfer(7, 0, amount=50000)
    non_card["card_id"] = "CARD-1"
    assert compute_fact(session, non_card, "f.card_max_120m") == 5000
    # Non-qualifying event with empty history for CARD-9 -> None
    non_card_empty = _transfer(8, 0, amount=50000)
    non_card_empty["card_id"] = "CARD-9"
    assert compute_fact(session, non_card_empty, "f.card_max_120m") is None


def test_inclusive_f_out_sum_30m_inc_vs_exclusive() -> None:
    session = _make_session()
    session.history.extend([
        _transfer(2, -1801, account_id="A-1", amount=9000),  # outside 30m
        _bill_pay(3, -1800, account_id="A-1", amount=1500),  # exact boundary
        _card(4, -300, account_id="A-1", amount=2500),       # inside 30m
        _mfs(5, -60, account_id="A-2", amount=7000),         # other account
    ])

    curr_tr = _transfer(6, 0, account_id="A-1", amount=4000)
    assert compute_fact(session, curr_tr, "f.out_sum_30m_inc") == 1500 + 2500 + 4000
    assert compute_fact(session, curr_tr, "f.out_sum_30m") == 1500 + 2500

    # Non-qualifying current event type (SALARY_CREDIT has account_id & amount, not money-out)
    curr_sal = _salary_credit(7, 0, account_id="A-1", amount=50000)
    assert compute_fact(session, curr_sal, "f.out_sum_30m_inc") == 1500 + 2500


def test_inclusive_counterparty_sender_features_vs_payers_60m() -> None:
    session = _make_session()
    session.history.extend([
        _transfer(2, -3601, account_id="A-OLD", cp_account_id="X-MULE"),  # outside 60m
        _transfer(3, -3600, account_id="A-1", cp_account_id="X-MULE"),    # in 60m, outside 30m
        _transfer(4, -1800, account_id="A-2", cp_account_id="X-MULE"),    # in 30m, outside 15m
        _transfer(5, -900, account_id="A-3", cp_account_id="X-MULE"),     # in 15m
        _transfer(6, -300, account_id="A-4", cp_account_id="X-OTHER"),    # different payee
    ])

    # Qualifying current TRANSFER from brand-new sender A-5 to X-MULE
    curr_new = _transfer(7, 0, account_id="A-5", cp_account_id="X-MULE")
    assert compute_fact(session, curr_new, "f.senders_15m") == 2          # A-3, A-5
    assert compute_fact(session, curr_new, "f.cp_senders_30m") == 3       # A-2, A-3, A-5
    assert compute_fact(session, curr_new, "f.senders_to_cp_60m") == 4    # A-1, A-2, A-3, A-5
    assert compute_fact(session, curr_new, "f.payers_60m") == 3           # excludes current -> A-1, A-2, A-3

    # Qualifying current TRANSFER from EXISTING sender A-3 to X-MULE (deduplicated)
    curr_dup = _transfer(8, 0, account_id="A-3", cp_account_id="X-MULE")
    assert compute_fact(session, curr_dup, "f.senders_15m") == 1          # A-3
    assert compute_fact(session, curr_dup, "f.cp_senders_30m") == 2       # A-2, A-3
    assert compute_fact(session, curr_dup, "f.senders_to_cp_60m") == 3    # A-1, A-2, A-3

    # Non-qualifying event type carrying counterparty.account_id -> excludes current
    non_tr = _mfs(9, 0, account_id="A-9")
    non_tr["counterparty"] = {"account_id": "X-MULE"}
    assert compute_fact(session, non_tr, "f.senders_15m") == 1
    assert compute_fact(session, non_tr, "f.cp_senders_30m") == 2
    assert compute_fact(session, non_tr, "f.senders_to_cp_60m") == 3


# ---------------------------------------------------------------------------
# 5. Distinct Value Strict Type Distinction
# ---------------------------------------------------------------------------

def test_distinct_values_different_types_differ() -> None:
    session = _make_session()
    # Python treats True == 1 and hash(True) == hash(1); feature store must distinguish them!
    session.history.extend([
        _mfs(2, -120, account_id="A-1", agent_id=1),
        _mfs(3, -60, account_id="A-1", agent_id=True),
        _mfs(4, -30, account_id="A-1", agent_id="1"),
    ])
    curr = _mfs(5, 0, account_id="A-1", agent_id=1)  # duplicate of int 1
    assert compute_fact(session, curr, "f.agents_90m") == 3


# ---------------------------------------------------------------------------
# 6. Comprehensive Coverage of All Remaining `f.*` Features
# ---------------------------------------------------------------------------

def test_card_features() -> None:
    session = _make_session()
    session.history.extend([
        _card(2, -1800, card_id="CARD-1", amount=8000),  # 30m ago
        _card(3, -900, card_id="CARD-1", amount=100),    # 15m ago (outside 10m)
        _card(4, -600, card_id="CARD-1", amount=100),    # 10m ago (<=100 -> small)
        _card(5, -300, card_id="CARD-1", amount=101),    # 5m ago (>100 -> NOT small)
        _card(6, -120, card_id="CARD-1", amount=50),     # 2m ago (<=100 -> small)
        _card(7, -60, card_id="CARD-2", amount=10),      # different card
    ])
    curr = _card(8, 0, card_id="CARD-1", amount=99999)
    assert compute_fact(session, curr, "f.card_cnt_5m") == 2       # seq 5, 6
    assert compute_fact(session, curr, "f.card_count_10m") == 3    # seq 4, 5, 6
    assert compute_fact(session, curr, "f.card_txn_15m") == 4      # seq 3, 4, 5, 6
    assert compute_fact(session, curr, "f.card_30m") == 5          # seq 2, 3, 4, 5, 6
    assert compute_fact(session, curr, "f.small_card_10m") == 2    # seq 4 (100), seq 6 (50)
    assert compute_fact(session, curr, "f.card_max_30m") == 8000   # excludes current 99999


def test_bills_cashouts_and_transfers_features() -> None:
    session = _make_session()
    session.history.extend([
        _bill_pay(2, -1201, account_id="A-1", amount=500),  # outside 20m
        _bill_pay(3, -1200, account_id="A-1", amount=600),  # inside 20m
        _mfs(4, -3600, account_id="A-1", cust_id="C-1", amount=7000),  # 60m ago (outside 45m)
        _mfs(5, -2700, account_id="A-1", cust_id="C-1", amount=4000),  # 45m ago
        _mfs(6, -600, account_id="A-1", cust_id="C-1", amount=2000),   # 10m ago
        _transfer(7, -3600, account_id="A-1", amount=12000, first_seen="2026-01-01"),
        _transfer(8, -5400, account_id="A-1", amount=15000, first_seen=None),          # 90m ago, new payee
        _transfer(9, -1800, account_id="A-1", amount=25000, first_seen=None),          # 30m ago, new payee
    ])
    curr = _transfer(10, 0, account_id="A-1", cust_id="C-1", amount=99999, first_seen=None)

    assert compute_fact(session, curr, "f.bills_20m") == 1
    assert compute_fact(session, curr, "f.cashouts_10m") == 1
    assert compute_fact(session, curr, "f.cash_max_45m") == 4000
    assert compute_fact(session, curr, "f.cash_count_60m") == 3
    assert compute_fact(session, curr, "f.tr_max_60m") == 25000
    assert compute_fact(session, curr, "f.out_new_sum_90m") == 15000 + 25000


def test_cust_amt_and_device_features() -> None:
    session = _make_session()
    session.history.extend([
        _login(2, -1800, cust_id="C-1", device_id="D-1", success=False),
        _login(3, -1200, cust_id="C-2", device_id="D-1", success=True),
        _login(4, -600, cust_id="C-1", device_id="D-2", success=True),
        _transfer(5, -300, account_id="A-1", cust_id="C-1", device_id="D-1", amount=10000),
        _transfer(6, -200, account_id="A-1", cust_id="C-1", device_id="D-1", amount=9999),
        _mfs(7, -100, account_id="A-2", cust_id="C-2", amount=20000, extra={"device_id": "D-1"}),
        _transfer(8, -50, account_id="A-3", cust_id="C-3", device_id="D-1", amount=500),
    ])

    curr = _transfer(9, 0, account_id="A-1", cust_id="C-1", device_id="D-1", amount=50000)
    # f.cust_amt_60m: TRANSFER + LOGIN of C-1 (skips LOGIN without amount) -> 10000 + 9999
    assert compute_fact(session, curr, "f.cust_amt_60m") == 19999
    # f.dev_big_60m: TRANSFER/MFS on D-1 with amount >= 10000 -> seq 5 (10000), seq 7 (20000)
    assert compute_fact(session, curr, "f.dev_big_60m") == 2
    # f.dev_fail_30m: failed LOGIN on D-1 in 30m -> seq 2
    assert compute_fact(session, curr, "f.dev_fail_30m") == 1
    # f.dev_people_60m: distinct customer.id on D-1 across LOGIN/TRANSFER -> C-1, C-2, C-3
    assert compute_fact(session, curr, "f.dev_people_60m") == 3
    # f.devices_60m: distinct device_id across LOGIN of C-1 -> D-1, D-2
    assert compute_fact(session, curr, "f.devices_60m") == 2


def test_failed_login_windows_and_out_windows() -> None:
    session = _make_session()
    # Place failed logins at -60m, -45m, -30m, -25m, -20m and one successful login at -5m
    session.history.extend([
        _login(2, -3600, cust_id="C-1", success=False),
        _login(3, -2700, cust_id="C-1", success=False),
        _login(4, -1800, cust_id="C-1", success=False),
        _login(5, -1500, cust_id="C-1", success=False),
        _login(6, -1200, cust_id="C-1", success=False),
        _login(7, -300, cust_id="C-1", success=True),
    ])
    # Place money-out events at -90m, -60m, -30m, -25m, -20m, -15m, -10m
    session.history.extend([
        _transfer(8, -5400, account_id="A-1", amount=100),
        _mfs(9, -3600, account_id="A-1", amount=200),
        _card(10, -1800, account_id="A-1", amount=300),
        _bill_pay(11, -1500, account_id="A-1", amount=400),
        _transfer(12, -1200, account_id="A-1", amount=500),
        _mfs(13, -900, account_id="A-1", amount=600),
        _card(14, -600, account_id="A-1", amount=700),
    ])

    curr = _transfer(15, 0, account_id="A-1", cust_id="C-1", amount=1000)

    assert compute_fact(session, curr, "f.failed_logins_20m") == 1
    assert compute_fact(session, curr, "f.failed_25m") == 2
    assert compute_fact(session, curr, "f.failed_logins_30m") == 3
    assert compute_fact(session, curr, "f.failed_logins_45m") == 4
    assert compute_fact(session, curr, "f.failed_logins_60m") == 5

    assert compute_fact(session, curr, "f.out_count_10m") == 1
    assert compute_fact(session, curr, "f.out_count_15m") == 2
    assert compute_fact(session, curr, "f.out_count_20m") == 3
    assert compute_fact(session, curr, "f.out_count_25m") == 4
    assert compute_fact(session, curr, "f.out_count_30m") == 5
    assert compute_fact(session, curr, "f.out_cnt_60m") == 6

    assert compute_fact(session, curr, "f.out_sum_15m") == 600 + 700
    assert compute_fact(session, curr, "f.out_sum_30m") == 300 + 400 + 500 + 600 + 700
    assert compute_fact(session, curr, "f.out_sum_60m") == 200 + 300 + 400 + 500 + 600 + 700
    assert compute_fact(session, curr, "f.out_sum_90m") == 100 + 200 + 300 + 400 + 500 + 600 + 700


def test_last_value_and_mins_since_features() -> None:
    session = _make_session()
    session.history.extend([
        _login(2, -1800, cust_id="C-1", success=False),
        _login(3, -1200, cust_id="C-1", success=True),
        _device_change(4, -900, cust_id="C-1", new_device_id="D-NEW-1"),
        _password_reset(5, -600, cust_id="C-1", method="CALL_CENTER"),
        _sim_swap(6, -300, cust_id="C-1"),
        _transfer(7, -240, account_id="A-1", memo="rent"),
        _mfs(8, -120, account_id="A-1", memo="cashout note"),
    ])

    curr = _transfer(9, 0, account_id="A-1", cust_id="C-1")
    assert compute_fact(session, curr, "f.mins_since_fail") == 30
    assert compute_fact(session, curr, "f.mins_since_login") == 20
    assert compute_fact(session, curr, "f.mins_since_device_change") == 15
    assert compute_fact(session, curr, "f.mins_since_reset") == 10
    assert compute_fact(session, curr, "f.mins_since_sim_swap") == 5
    assert compute_fact(session, curr, "f.mins_since_out") == 2
    assert compute_fact(session, curr, "f.new_device") == "D-NEW-1"
    assert compute_fact(session, curr, "f.last_reset_method") == "CALL_CENTER"
    assert compute_fact(session, curr, "f.last_memo") == "rent"
    assert compute_fact(session, curr, "f.last_out_memo") == "cashout note"

    # Latest event has memo=None -> f.last_memo & f.last_out_memo MUST be None (not earlier "rent")
    session.history.append(_transfer(9, -60, account_id="A-1", memo=None))
    curr2 = _transfer(10, 0, account_id="A-1", cust_id="C-1")
    assert compute_fact(session, curr2, "f.last_memo") is None
    assert compute_fact(session, curr2, "f.last_out_memo") is None

    # Latest event has empty string memo="" -> present, NOT missing!
    session.history.append(_transfer(10, -30, account_id="A-1", memo=""))
    curr3 = _transfer(11, 0, account_id="A-1", cust_id="C-1")
    assert compute_fact(session, curr3, "f.last_memo") == ""
    assert compute_fact(session, curr3, "f.last_out_memo") == ""


def test_night_0_facts_match_fixture() -> None:
    """Verify exact facts computed on Night 0 (P-03) seq=6 match the fixture."""
    session = _make_session(accounts=[{"account_id": "A-113", "customer_id": "C-113", "balance": 80000}])
    base = datetime(2026, 12, 10, 22, 30, 0, tzinfo=DHAKA_TZ)

    # seq=2: LOGIN failed at 22:40:00
    ev2 = _login(2, 0, cust_id="C-113", device_id="D-ff02", success=False)
    ev2["ts"] = _ts(600, base=base)
    # seq=3: LOGIN failed at 23:03:00
    ev3 = _login(3, 0, cust_id="C-113", device_id="D-ff02", success=False)
    ev3["ts"] = _ts(1980, base=base)
    # seq=4: SIM_SWAP at 23:05:00
    ev4 = _sim_swap(4, 0, cust_id="C-113")
    ev4["ts"] = _ts(2100, base=base)

    for ev in (ev2, ev3, ev4):
        process_event(session, ev)

    # seq=6: TRANSFER at 23:20:00
    ev6 = _transfer(
        6,
        0,
        account_id="A-113",
        cust_id="C-113",
        amount=15000,
        device_id="D-ff02",
        geo="Dhaka",
        home_geo="Rajshahi",
        cp_account_id="X-771",
        first_seen=None,
        ts_override=_ts(3000, base=base),
    )

    facts = compute_facts(
        session,
        ev6,
        ["f.mins_since_sim_swap", "counterparty.is_new", "f.out_count_10m", "f.failed_logins_45m"],
    )
    assert facts == {
        "f.mins_since_sim_swap": 15,
        "counterparty.is_new": True,
        "f.out_count_10m": 0,
        "f.failed_logins_45m": 2,
    }
