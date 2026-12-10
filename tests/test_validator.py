"""Comprehensive tests for Milestone 1 request schema validation and 400 error codes."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

from src.main import app, reset_sessions, session_store
from src.validator import (
    CUSTOMER_AGE_BANDS,
    CUSTOMER_SEGMENTS,
    ENTRY_MODES,
    RAILS,
    VERDICTS,
)

FIXTURE_NIGHT_0 = Path(__file__).resolve().parent / "fixtures" / "Night_Watch_Night_0.json"

TS_BASE = "2026-12-10T22:30:00+06:00"
TS_RECV = "2026-12-10T22:30:02+06:00"


def make_customer(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "C-101",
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
    accounts: list[dict[str, Any]] | None = None,
    rules: Any = None,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "SESSION_START",
        "ts": TS_BASE,
        "received_at": TS_RECV,
        "config": {
            "night_start": "2026-12-10T22:30:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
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
    **overrides: Any,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "session_id": session_id,
        "seq": seq,
        "type": "TRANSFER",
        "ts": TS_BASE,
        "received_at": TS_RECV,
        "customer": make_customer(),
        "account_id": "A-101",
        "amount": 5000,
        "rail": "NPSB",
        "device_id": "D-01",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": "X-999",
            "bank": "Other Bank",
            "name": "Receiver Name",
            "first_seen": None,
        },
        "memo": "rent",
    }
    data.update(overrides)
    return data


@pytest.fixture(autouse=True)
def _clean_state() -> None:
    reset_sessions()


@pytest.fixture()
def client() -> TestClient:
    return TestClient(app)


def start_default_session(client: TestClient, session_id: str = "S-1") -> None:
    resp = client.post("/decide", json=make_session_start(session_id=session_id))
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# 1. MALFORMED_JSON
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_body",
    [
        b"",
        b"{not valid json",
        b'{"trailing": 1,}',
        b"\xff\xfe\xfd",
        b"[]",
        b"[1, 2, 3]",
        b'"just a string"',
        b"123",
        b"true",
        b"null",
        b'{"amount": NaN}',
        b'{"amount": Infinity}',
        b'{"amount": -Infinity}',
    ],
)
def test_malformed_json(client: TestClient, raw_body: bytes) -> None:
    resp = client.post("/decide", content=raw_body, headers={"content-type": "application/json"})
    assert resp.status_code == 400
    assert resp.json() == {"error": "MALFORMED_JSON"}


# ---------------------------------------------------------------------------
# 2. UNKNOWN_TYPE
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_type", ["WIRE_TRANSFER", "transfer", "UNKNOWN", ""])
def test_unknown_type(client: TestClient, bad_type: str) -> None:
    start_default_session(client)
    event = {
        "session_id": "S-1",
        "seq": 2,
        "type": bad_type,
        "ts": TS_BASE,
        "received_at": TS_RECV,
    }
    resp = client.post("/decide", json=event)
    assert resp.status_code == 400
    assert resp.json() == {"error": "UNKNOWN_TYPE"}


# ---------------------------------------------------------------------------
# 3. MISSING_FIELD & Exceptions (memo, counterparty.first_seen)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("field", ["session_id", "seq", "type", "ts", "received_at"])
def test_missing_or_null_envelope_fields(client: TestClient, field: str) -> None:
    start_default_session(client)
    base = {
        "session_id": "S-1",
        "seq": 2,
        "type": "SESSION_END",
        "ts": TS_BASE,
        "received_at": TS_RECV,
    }

    missing = copy.deepcopy(base)
    del missing[field]
    resp = client.post("/decide", json=missing)
    assert resp.status_code == 400
    assert resp.json() == {"error": "MISSING_FIELD"}

    null_val = copy.deepcopy(base)
    null_val[field] = None
    resp = client.post("/decide", json=null_val)
    assert resp.status_code == 400
    assert resp.json() == {"error": "MISSING_FIELD"}


@pytest.mark.parametrize(
    "field",
    ["customer", "account_id", "amount", "rail", "device_id", "geo", "counterparty"],
)
def test_missing_or_null_transfer_fields(client: TestClient, field: str) -> None:
    start_default_session(client)
    evt = make_transfer()
    del evt[field]
    assert client.post("/decide", json=evt).json() == {"error": "MISSING_FIELD"}

    evt_null = make_transfer()
    evt_null[field] = None
    resp = client.post("/decide", json=evt_null)
    assert resp.status_code == 400
    assert resp.json() == {"error": "MISSING_FIELD"}


@pytest.mark.parametrize(
    "cust_field",
    [
        "id",
        "segment",
        "age_band",
        "account_age_days",
        "last_active_days",
        "avg_monthly_out",
        "home_geo",
    ],
)
def test_missing_or_null_customer_fields(client: TestClient, cust_field: str) -> None:
    start_default_session(client)
    evt = make_transfer()
    del evt["customer"][cust_field]
    assert client.post("/decide", json=evt).json() == {"error": "MISSING_FIELD"}

    evt_null = make_transfer()
    evt_null["customer"][cust_field] = None
    assert client.post("/decide", json=evt_null).json() == {"error": "MISSING_FIELD"}


def test_counterparty_first_seen_null_vs_missing_vs_valid(client: TestClient) -> None:
    start_default_session(client)

    # first_seen present as null -> VALID
    evt_null = make_transfer(seq=2)
    evt_null["counterparty"]["first_seen"] = None
    assert client.post("/decide", json=evt_null).status_code == 200

    # first_seen present as valid YYYY-MM-DD -> VALID
    evt_date = make_transfer(seq=3)
    evt_date["counterparty"]["first_seen"] = "2024-02-29"
    assert client.post("/decide", json=evt_date).status_code == 200

    # first_seen key missing -> MISSING_FIELD
    evt_missing = make_transfer(seq=4)
    del evt_missing["counterparty"]["first_seen"]
    resp = client.post("/decide", json=evt_missing)
    assert resp.status_code == 400
    assert resp.json() == {"error": "MISSING_FIELD"}

    # other counterparty fields missing or null -> MISSING_FIELD
    for key in ("account_id", "bank", "name"):
        evt_cp = make_transfer(seq=5)
        evt_cp["counterparty"][key] = None
        resp_cp = client.post("/decide", json=evt_cp)
        assert resp_cp.status_code == 400
        assert resp_cp.json() == {"error": "MISSING_FIELD"}


@pytest.mark.parametrize("bad_date", ["2026-02-29", "2026-13-01", "2026/12/01", "2026-12-01T00:00:00+06:00", "", 20261201, True])
def test_counterparty_first_seen_invalid_values(client: TestClient, bad_date: Any) -> None:
    start_default_session(client)
    evt = make_transfer()
    evt["counterparty"]["first_seen"] = bad_date
    resp = client.post("/decide", json=evt)
    assert resp.status_code == 400
    assert resp.json() == {"error": "INVALID_FIELD"}


def test_memo_optional_absent_or_null_on_transfer_and_mfs_cashout(client: TestClient) -> None:
    start_default_session(client)

    # TRANSFER without memo
    t_absent = make_transfer(seq=2)
    del t_absent["memo"]
    assert client.post("/decide", json=t_absent).status_code == 200

    # TRANSFER with memo=null
    t_null = make_transfer(seq=3, memo=None)
    assert client.post("/decide", json=t_null).status_code == 200

    # TRANSFER with Bangla/empty memo
    assert client.post("/decide", json=make_transfer(seq=4, memo="")).status_code == 200
    assert client.post("/decide", json=make_transfer(seq=5, memo="টাকা পাঠালাম")).status_code == 200

    # TRANSFER with invalid non-string memo
    resp = client.post("/decide", json=make_transfer(seq=6, memo=123))
    assert resp.status_code == 400
    assert resp.json() == {"error": "INVALID_FIELD"}

    # MFS_CASHOUT absent / null / valid / invalid memo (seq=6 was NOT consumed by the 400 above)
    mfs_base = {
        "session_id": "S-1",
        "seq": 6,
        "type": "MFS_CASHOUT",
        "ts": TS_BASE,
        "received_at": TS_RECV,
        "customer": make_customer(),
        "account_id": "A-101",
        "amount": 1000,
        "agent_id": "AG-1",
        "geo": "Dhaka",
    }
    assert client.post("/decide", json=mfs_base).status_code == 200
    assert client.post("/decide", json={**mfs_base, "seq": 7, "memo": None}).status_code == 200
    assert client.post("/decide", json={**mfs_base, "seq": 8, "memo": "cash"}).status_code == 200
    resp_mfs = client.post("/decide", json={**mfs_base, "seq": 9, "memo": True})
    assert resp_mfs.status_code == 400
    assert resp_mfs.json() == {"error": "INVALID_FIELD"}


# ---------------------------------------------------------------------------
# 4. INVALID_FIELD (bool-as-int trap, numeric bounds, timestamps, enums, types)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bool_val", [True, False])
def test_bool_as_int_rejected_everywhere(client: TestClient, bool_val: bool) -> None:
    # SESSION_START integer fields
    for cfg_key in ("hold_capacity_per_hour", "gap_timeout_ms"):
        ss = make_session_start(session_id="S-BOOL")
        ss["config"][cfg_key] = bool_val
        resp = client.post("/decide", json=ss)
        assert resp.status_code == 400
        assert resp.json() == {"error": "INVALID_FIELD"}

    ss_bal = make_session_start(session_id="S-BOOL")
    ss_bal["config"]["accounts"][0]["balance"] = bool_val
    assert client.post("/decide", json=ss_bal).json() == {"error": "INVALID_FIELD"}

    start_default_session(client)

    # seq
    t_seq = make_transfer(seq=bool_val)  # type: ignore[arg-type]
    assert client.post("/decide", json=t_seq).json() == {"error": "INVALID_FIELD"}

    # amount
    t_amt = make_transfer(amount=bool_val)
    assert client.post("/decide", json=t_amt).json() == {"error": "INVALID_FIELD"}

    # customer integer fields
    for cust_int_field in ("avg_monthly_out", "account_age_days", "last_active_days"):
        t_cust = make_transfer()
        t_cust["customer"][cust_int_field] = bool_val
        resp = client.post("/decide", json=t_cust)
        assert resp.status_code == 400
        assert resp.json() == {"error": "INVALID_FIELD"}

    # ref_seq on ANALYST_VERDICT
    verdict = {
        "session_id": "S-1",
        "seq": 2,
        "type": "ANALYST_VERDICT",
        "ts": TS_BASE,
        "received_at": TS_RECV,
        "ref_seq": bool_val,
        "verdict": "FRAUD",
    }
    resp = client.post("/decide", json=verdict)
    assert resp.status_code == 400
    assert resp.json() == {"error": "INVALID_FIELD"}


@pytest.mark.parametrize("bad_seq", [0, -1, -100, 1.5, 2.0, "1", []])
def test_invalid_seq(client: TestClient, bad_seq: Any) -> None:
    start_default_session(client)
    evt = {
        "session_id": "S-1",
        "seq": bad_seq,
        "type": "SESSION_END",
        "ts": TS_BASE,
        "received_at": TS_RECV,
    }
    resp = client.post("/decide", json=evt)
    assert resp.status_code == 400
    assert resp.json() == {"error": "INVALID_FIELD"}


@pytest.mark.parametrize("bad_amount", [0, -1, -5000, 100.5, 100.0, "1000", []])
def test_invalid_amount(client: TestClient, bad_amount: Any) -> None:
    start_default_session(client)
    resp = client.post("/decide", json=make_transfer(amount=bad_amount))
    assert resp.status_code == 400
    assert resp.json() == {"error": "INVALID_FIELD"}


def test_large_64bit_amount_and_zero_customer_ints_accepted(client: TestClient) -> None:
    start_default_session(client)
    evt = make_transfer(
        amount=10_000_000_000_000,
        customer=make_customer(avg_monthly_out=0, account_age_days=0, last_active_days=0),
    )
    assert client.post("/decide", json=evt).status_code == 200


@pytest.mark.parametrize("cust_int_field", ["avg_monthly_out", "account_age_days", "last_active_days"])
@pytest.mark.parametrize("bad_val", [-1, -50, 1.0, "0"])
def test_invalid_customer_non_negative_ints(
    client: TestClient, cust_int_field: str, bad_val: Any
) -> None:
    start_default_session(client)
    evt = make_transfer(customer=make_customer(**{cust_int_field: bad_val}))
    resp = client.post("/decide", json=evt)
    assert resp.status_code == 400
    assert resp.json() == {"error": "INVALID_FIELD"}


@pytest.mark.parametrize(
    "bad_ts",
    [
        "2026-12-10T22:30:00Z",
        "2026-12-10T22:30:00+00:00",
        "2026-12-10T22:30:00-06:00",
        "2026-12-10T22:30:00+0600",
        "2026-12-10T22:30:00.000+06:00",
        "2026-12-10 22:30:00+06:00",
        "2026-12-10t22:30:00+06:00",
        "2026-12-10T22:30:00+06:00\n",
        "2026-02-29T22:30:00+06:00",
        "2026-13-10T22:30:00+06:00",
        "2026-12-10T24:00:00+06:00",
        "2026-12-10T22:60:00+06:00",
        "2026-12-10T22:30:60+06:00",
        "২০২৬-১২-১০T২২:৩০:০০+06:00",
        "2026-12-10",
        1700000000,
    ],
)
@pytest.mark.parametrize("ts_field", ["ts", "received_at"])
def test_invalid_timestamps(client: TestClient, ts_field: str, bad_ts: Any) -> None:
    start_default_session(client)
    evt = {
        "session_id": "S-1",
        "seq": 2,
        "type": "SESSION_END",
        "ts": TS_BASE,
        "received_at": TS_RECV,
    }
    evt[ts_field] = bad_ts
    resp = client.post("/decide", json=evt)
    assert resp.status_code == 400
    assert resp.json() == {"error": "INVALID_FIELD"}


def test_exact_enums(client: TestClient) -> None:
    start_default_session(client)
    seq = 2

    # rail
    for rail in sorted(RAILS):
        cp_acct = "A-102" if rail == "INTERNAL" else "X-999"
        evt = make_transfer(seq=seq, rail=rail)
        evt["counterparty"]["account_id"] = cp_acct
        assert client.post("/decide", json=evt).status_code == 200
        seq += 1
    for bad_rail in ("npsb", "SWIFT", "", 123, ["NPSB"]):
        resp = client.post("/decide", json=make_transfer(seq=seq, rail=bad_rail))
        assert resp.status_code == 400
        assert resp.json() == {"error": "INVALID_FIELD"}

    # entry_mode
    card_base = {
        "session_id": "S-1",
        "seq": seq,
        "type": "CARD_TXN",
        "ts": TS_BASE,
        "received_at": TS_RECV,
        "customer": make_customer(),
        "account_id": "A-101",
        "amount": 500,
        "card_id": "CARD-1",
        "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
        "entry_mode": "ONLINE",
    }
    for mode in sorted(ENTRY_MODES):
        assert client.post("/decide", json={**card_base, "seq": seq, "entry_mode": mode}).status_code == 200
        seq += 1
    for bad_mode in ("ATM", "online", "", True, []):
        resp = client.post("/decide", json={**card_base, "seq": seq, "entry_mode": bad_mode})
        assert resp.status_code == 400
        assert resp.json() == {"error": "INVALID_FIELD"}

    # verdict
    verdict_base = {
        "session_id": "S-1",
        "seq": seq,
        "type": "ANALYST_VERDICT",
        "ts": TS_BASE,
        "received_at": TS_RECV,
        "ref_seq": 1,
        "verdict": "FRAUD",
    }
    for v in sorted(VERDICTS):
        assert client.post("/decide", json={**verdict_base, "seq": seq, "verdict": v}).status_code == 200
        seq += 1
    for bad_v in ("CLEAN", "fraud", "", 1, {}):
        resp = client.post("/decide", json={**verdict_base, "seq": seq, "verdict": bad_v})
        assert resp.status_code == 400
        assert resp.json() == {"error": "INVALID_FIELD"}

    # customer.segment
    for seg in sorted(CUSTOMER_SEGMENTS):
        assert client.post("/decide", json=make_transfer(seq=seq, customer=make_customer(segment=seg))).status_code == 200
        seq += 1
    for bad_seg in ("VIP", "salaried", "", 1, []):
        resp = client.post("/decide", json=make_transfer(seq=seq, customer=make_customer(segment=bad_seg)))
        assert resp.status_code == 400
        assert resp.json() == {"error": "INVALID_FIELD"}

    # customer.age_band
    for band in sorted(CUSTOMER_AGE_BANDS):
        assert client.post("/decide", json=make_transfer(seq=seq, customer=make_customer(age_band=band))).status_code == 200
        seq += 1
    for bad_band in ("60-70", "18-24", "60", 25, []):
        resp = client.post("/decide", json=make_transfer(seq=seq, customer=make_customer(age_band=bad_band)))
        assert resp.status_code == 400
        assert resp.json() == {"error": "INVALID_FIELD"}


def test_login_success_strict_bool(client: TestClient) -> None:
    start_default_session(client)
    login_base = {
        "session_id": "S-1",
        "seq": 2,
        "type": "LOGIN",
        "ts": TS_BASE,
        "received_at": TS_RECV,
        "customer": make_customer(),
        "device_id": "D-01",
        "geo": "Dhaka",
        "success": True,
    }
    assert client.post("/decide", json={**login_base, "seq": 2, "success": True}).status_code == 200
    assert client.post("/decide", json={**login_base, "seq": 3, "success": False}).status_code == 200

    for bad_success in (1, 0, "true", "false", []):
        resp = client.post("/decide", json={**login_base, "seq": 4, "success": bad_success})
        assert resp.status_code == 400
        assert resp.json() == {"error": "INVALID_FIELD"}


# ---------------------------------------------------------------------------
# 5. UNKNOWN_SESSION & No State Mutation on 400
# ---------------------------------------------------------------------------


def test_unknown_session_and_no_mutation_on_400(client: TestClient) -> None:
    evt = {
        "session_id": "S-NEVER-STARTED",
        "seq": 2,
        "type": "SESSION_END",
        "ts": TS_BASE,
        "received_at": TS_RECV,
    }
    resp = client.post("/decide", json=evt)
    assert resp.status_code == 400
    assert resp.json() == {"error": "UNKNOWN_SESSION"}

    # An invalid SESSION_START must NOT register the session
    bad_start = make_session_start(session_id="S-BAD")
    bad_start["config"]["gap_timeout_ms"] = -1
    resp_bad = client.post("/decide", json=bad_start)
    assert resp_bad.status_code == 400
    assert resp_bad.json() == {"error": "INVALID_FIELD"}
    assert "S-BAD" not in session_store

    # Follow-up event for S-BAD must still fail with UNKNOWN_SESSION
    follow_up = {
        "session_id": "S-BAD",
        "seq": 2,
        "type": "SESSION_END",
        "ts": TS_BASE,
        "received_at": TS_RECV,
    }
    resp_follow = client.post("/decide", json=follow_up)
    assert resp_follow.status_code == 400
    assert resp_follow.json() == {"error": "UNKNOWN_SESSION"}


# ---------------------------------------------------------------------------
# 6. UNKNOWN_ACCOUNT & Session Isolation
# ---------------------------------------------------------------------------


def test_unknown_account_on_all_money_events_and_internal_counterparty(client: TestClient) -> None:
    start_default_session(client, session_id="S-1")
    start_default_session(client, session_id="S-2")
    # S-2 has a completely separate account list
    reset_sessions()
    assert client.post("/decide", json=make_session_start(session_id="S-1")).status_code == 200
    assert (
        client.post(
            "/decide",
            json=make_session_start(
                session_id="S-2",
                accounts=[{"account_id": "A-999", "customer_id": "C-999", "balance": 1000}],
            ),
        ).status_code
        == 200
    )

    # Account belonging to S-2 used in S-1 -> UNKNOWN_ACCOUNT
    money_events: list[dict[str, Any]] = [
        make_transfer(session_id="S-1", account_id="A-999"),
        {
            "session_id": "S-1",
            "seq": 2,
            "type": "MFS_CASHOUT",
            "ts": TS_BASE,
            "received_at": TS_RECV,
            "customer": make_customer(),
            "account_id": "A-999",
            "amount": 500,
            "agent_id": "AG-1",
            "geo": "Dhaka",
        },
        {
            "session_id": "S-1",
            "seq": 2,
            "type": "CARD_TXN",
            "ts": TS_BASE,
            "received_at": TS_RECV,
            "customer": make_customer(),
            "account_id": "A-999",
            "amount": 500,
            "card_id": "CARD-1",
            "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
            "entry_mode": "POS",
        },
        {
            "session_id": "S-1",
            "seq": 2,
            "type": "BILL_PAY",
            "ts": TS_BASE,
            "received_at": TS_RECV,
            "customer": make_customer(),
            "account_id": "A-999",
            "amount": 500,
            "biller_category": "ELECTRICITY",
        },
        {
            "session_id": "S-1",
            "seq": 2,
            "type": "SALARY_CREDIT",
            "ts": TS_BASE,
            "received_at": TS_RECV,
            "customer": make_customer(),
            "account_id": "A-999",
            "amount": 50000,
            "source": "ACME Corp",
        },
        {
            "session_id": "S-1",
            "seq": 2,
            "type": "REMITTANCE_IN",
            "ts": TS_BASE,
            "received_at": TS_RECV,
            "customer": make_customer(),
            "account_id": "A-999",
            "amount": 20000,
            "source_country": "UAE",
        },
    ]
    for evt in money_events:
        resp = client.post("/decide", json=evt)
        assert resp.status_code == 400, f"Expected 400 for {evt['type']}"
        assert resp.json() == {"error": "UNKNOWN_ACCOUNT"}

    # INTERNAL transfer with unknown counterparty.account_id -> UNKNOWN_ACCOUNT
    internal_bad = make_transfer(session_id="S-1", rail="INTERNAL")
    internal_bad["counterparty"]["account_id"] = "X-777"
    resp = client.post("/decide", json=internal_bad)
    assert resp.status_code == 400
    assert resp.json() == {"error": "UNKNOWN_ACCOUNT"}

    # INTERNAL transfer with known counterparty.account_id -> 200
    internal_ok = make_transfer(session_id="S-1", seq=2, rail="INTERNAL")
    internal_ok["counterparty"]["account_id"] = "A-102"
    assert client.post("/decide", json=internal_ok).status_code == 200

    # Non-INTERNAL transfer with external X- account -> 200
    ext_ok = make_transfer(session_id="S-1", seq=3, rail="NPSB")
    ext_ok["counterparty"]["account_id"] = "X-EXTERNAL-999"
    assert client.post("/decide", json=ext_ok).status_code == 200


# ---------------------------------------------------------------------------
# 7. Critical Rules: Ignore Extra Fields, Don't Validate Inside `rules`, All 15 Types
# ---------------------------------------------------------------------------


def test_extra_unknown_fields_ignored_everywhere(client: TestClient) -> None:
    ss = make_session_start(session_id="S-EXTRA")
    ss["extra_top"] = {"nested": [1, 2, 3]}
    ss["config"]["extra_config"] = "ignored"
    ss["config"]["accounts"][0]["extra_account"] = True
    assert client.post("/decide", json=ss).status_code == 200

    tr = make_transfer(session_id="S-EXTRA")
    tr["unknown_top"] = "hello"
    tr["customer"]["unknown_cust"] = 999
    tr["counterparty"]["unknown_cp"] = False
    assert client.post("/decide", json=tr).status_code == 200


def test_rules_object_not_internally_validated(client: TestClient) -> None:
    # Arbitrary dict content inside config.rules and RULES_UPDATE.rules must be accepted
    ss = make_session_start(session_id="S-RULES", rules={"arbitrary": 123, "weird": None})
    assert client.post("/decide", json=ss).status_code == 200

    ru = {
        "session_id": "S-RULES",
        "seq": 2,
        "type": "RULES_UPDATE",
        "ts": TS_BASE,
        "received_at": TS_RECV,
        "rules": {},
    }
    assert client.post("/decide", json=ru).status_code == 200


def test_all_15_valid_event_types_pass(client: TestClient) -> None:
    events: list[dict[str, Any]] = [
        make_session_start(session_id="S-ALL", seq=1),
        {
            "session_id": "S-ALL",
            "seq": 2,
            "type": "LOGIN",
            "ts": TS_BASE,
            "received_at": TS_RECV,
            "customer": make_customer(),
            "device_id": "D-1",
            "geo": "Dhaka",
            "success": True,
        },
        {
            "session_id": "S-ALL",
            "seq": 3,
            "type": "SIM_SWAP",
            "ts": TS_BASE,
            "received_at": TS_RECV,
            "customer": make_customer(),
        },
        {
            "session_id": "S-ALL",
            "seq": 4,
            "type": "DEVICE_CHANGE",
            "ts": TS_BASE,
            "received_at": TS_RECV,
            "customer": make_customer(),
            "old_device_id": "D-1",
            "new_device_id": "D-2",
        },
        {
            "session_id": "S-ALL",
            "seq": 5,
            "type": "PASSWORD_RESET",
            "ts": TS_BASE,
            "received_at": TS_RECV,
            "customer": make_customer(),
            "device_id": "D-2",
            "method": "SMS_OTP",
        },
        {
            "session_id": "S-ALL",
            "seq": 6,
            "type": "BENEFICIARY_ADD",
            "ts": TS_BASE,
            "received_at": TS_RECV,
            "customer": make_customer(),
            "beneficiary": {"account_id": "X-1", "bank": "Bank B", "name": "Alice"},
        },
        {
            "session_id": "S-ALL",
            "seq": 7,
            "type": "SALARY_CREDIT",
            "ts": TS_BASE,
            "received_at": TS_RECV,
            "customer": make_customer(),
            "account_id": "A-101",
            "amount": 80000,
            "source": "Employer Ltd",
        },
        {
            "session_id": "S-ALL",
            "seq": 8,
            "type": "REMITTANCE_IN",
            "ts": TS_BASE,
            "received_at": TS_RECV,
            "customer": make_customer(),
            "account_id": "A-101",
            "amount": 25000,
            "source_country": "UK",
        },
        make_transfer(session_id="S-ALL", seq=9),
        {
            "session_id": "S-ALL",
            "seq": 10,
            "type": "MFS_CASHOUT",
            "ts": TS_BASE,
            "received_at": TS_RECV,
            "customer": make_customer(),
            "account_id": "A-101",
            "amount": 2000,
            "agent_id": "AG-1",
            "geo": "Dhaka",
        },
        {
            "session_id": "S-ALL",
            "seq": 11,
            "type": "CARD_TXN",
            "ts": TS_BASE,
            "received_at": TS_RECV,
            "customer": make_customer(),
            "account_id": "A-101",
            "amount": 1500,
            "card_id": "CARD-9",
            "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
            "entry_mode": "POS",
        },
        {
            "session_id": "S-ALL",
            "seq": 12,
            "type": "BILL_PAY",
            "ts": TS_BASE,
            "received_at": TS_RECV,
            "customer": make_customer(),
            "account_id": "A-101",
            "amount": 1200,
            "biller_category": "ELECTRICITY",
        },
        {
            "session_id": "S-ALL",
            "seq": 13,
            "type": "ANALYST_VERDICT",
            "ts": TS_BASE,
            "received_at": TS_RECV,
            "ref_seq": 9,
            "verdict": "LEGIT",
        },
        {
            "session_id": "S-ALL",
            "seq": 14,
            "type": "RULES_UPDATE",
            "ts": TS_BASE,
            "received_at": TS_RECV,
            "rules": {"version": "R-2", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
        },
        {
            "session_id": "S-ALL",
            "seq": 15,
            "type": "SESSION_END",
            "ts": TS_BASE,
            "received_at": TS_RECV,
        },
    ]

    for evt in events:
        resp = client.post("/decide", json=evt)
        assert resp.status_code == 200, f"Event {evt['type']} failed: {resp.text}"


def test_night_0_fixture_all_events_pass_validation(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import src.pipeline as pipeline

    async def noop_compiler(raw_rules: dict[str, Any]) -> dict[str, Any]:
        return {
            "version": raw_rules.get("version", ""),
            "default": raw_rules.get("default", {"decision": "APPROVE", "reason": "NONE"}),
            "rules": [],
        }

    monkeypatch.setattr(pipeline, "compile_ruleset", noop_compiler)
    fixture = json.loads(FIXTURE_NIGHT_0.read_text(encoding="utf-8"))
    for delivery in fixture["deliveries"]:
        resp = client.post("/decide", json=delivery["event"])
        assert resp.status_code == 200, (
            f"Night 0 seq={delivery['event']['seq']} ({delivery['event']['type']}) "
            f"failed validation: {resp.status_code} {resp.text}"
        )
