"""Adversarial QA audit regression tests exposing concrete bugs in src/."""

from __future__ import annotations

import asyncio
import copy
import time
from typing import Any

import httpx
import pytest

from src.main import app, reset_sessions, session_store, set_event_handler
from src.sequencer import EventResponse
from src.session_store import Session

TS_BASE = "2026-12-10T22:30:00+06:00"
TS_RECV = "2026-12-10T22:30:02+06:00"


@pytest.fixture(autouse=True)
def _clean_state() -> None:
    reset_sessions()


def make_customer(customer_id: str = "C-101") -> dict[str, Any]:
    return {
        "id": customer_id,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 365,
        "last_active_days": 2,
        "avg_monthly_out": 25000,
        "home_geo": "Dhaka",
    }


def make_session_start(
    session_id: str = "S-AUDIT",
    seq: int = 1,
    gap_timeout_ms: int = 1500,
    rules: dict[str, Any] | None = None,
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
            "gap_timeout_ms": gap_timeout_ms,
            "accounts": [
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


def make_login(
    session_id: str = "S-AUDIT",
    seq: int = 2,
    device_id: str = "D-01",
    success: bool = True,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "LOGIN",
        "ts": TS_BASE,
        "received_at": TS_RECV,
        "customer": make_customer(),
        "device_id": device_id,
        "geo": "Dhaka",
        "success": success,
    }


def make_sim_swap(session_id: str = "S-AUDIT", seq: int = 3) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "SIM_SWAP",
        "ts": TS_BASE,
        "received_at": TS_RECV,
        "customer": make_customer(),
    }


def make_async_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    )


# ---------------------------------------------------------------------------
# Bug 1: Buffered next_seq prematurely skipped as 409 STALE_SEQ
#        (src/sequencer.py:80-101)
# ---------------------------------------------------------------------------


def test_bug1a_buffered_next_seq_not_skipped_when_in_flight_completes() -> None:
    """When seq=2 finishes while seq=4 and seq=3 are already buffered (with seq=4 queued
    ahead of seq=3 on session.condition), seq=4 must NOT treat buffered seq=3 as missing
    and skip it as 409 STALE_SEQ."""
    executed: list[int] = []
    seq2_started = asyncio.Event()
    release_seq2 = asyncio.Event()

    async def handler(session: Session, event: dict[str, Any]) -> EventResponse:
        seq = event["seq"]
        if seq == 2:
            seq2_started.set()
            await release_seq2.wait()
        executed.append(seq)
        return (200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []})

    set_event_handler(handler)

    async def scenario() -> None:
        async with make_async_client() as client:
            # gap_timeout_ms=0 is explicitly valid per validator.py:204
            start_resp = await client.post(
                "/decide", json=make_session_start("S-BUG1A", seq=1, gap_timeout_ms=0)
            )
            assert start_resp.status_code == 200

            task2 = asyncio.create_task(client.post("/decide", json=make_login("S-BUG1A", seq=2)))
            await seq2_started.wait()

            # seq=4 enters condition.wait() BEFORE seq=3, so FIFO wakeup wakes seq=4 first
            task4 = asyncio.create_task(client.post("/decide", json=make_sim_swap("S-BUG1A", seq=4)))
            session = session_store.get("S-BUG1A")
            assert session is not None
            while 4 not in session.waiting:
                await asyncio.sleep(0.005)

            task3 = asyncio.create_task(client.post("/decide", json=make_login("S-BUG1A", seq=3)))
            while 3 not in session.waiting:
                await asyncio.sleep(0.005)

            release_seq2.set()
            r2, r3, r4 = await asyncio.gather(task2, task3, task4)

            assert r2.status_code == 200
            assert r3.status_code == 200, f"Buffered seq=3 was wrongly skipped: {r3.status_code} {r3.text}"
            assert r4.status_code == 200

    asyncio.run(scenario())
    assert executed == [1, 2, 3, 4]


def test_bug1b_buffered_next_seq_not_skipped_after_prior_gap_advances() -> None:
    """When seq=3 is dropped while seq=5 and seq=4 are both buffered (waiting behind in-flight seq=2),
    skipping seq=3 must advance to seq=4 and let buffered seq=4 execute rather than skipping seq=4 too."""
    executed: list[int] = []
    seq2_started = asyncio.Event()
    release_seq2 = asyncio.Event()

    async def handler(session: Session, event: dict[str, Any]) -> EventResponse:
        seq = event["seq"]
        if seq == 2:
            seq2_started.set()
            await release_seq2.wait()
        executed.append(seq)
        return (200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []})

    set_event_handler(handler)

    async def scenario() -> None:
        async with make_async_client() as client:
            start_resp = await client.post(
                "/decide", json=make_session_start("S-BUG1B", seq=1, gap_timeout_ms=0)
            )
            assert start_resp.status_code == 200

            task2 = asyncio.create_task(client.post("/decide", json=make_login("S-BUG1B", seq=2)))
            await seq2_started.wait()

            # seq=3 is dropped; seq=5 arrives before seq=4 while seq=2 is in-flight
            task5 = asyncio.create_task(client.post("/decide", json=make_sim_swap("S-BUG1B", seq=5)))
            session = session_store.get("S-BUG1B")
            assert session is not None
            while 5 not in session.waiting:
                await asyncio.sleep(0.005)

            task4 = asyncio.create_task(client.post("/decide", json=make_login("S-BUG1B", seq=4)))
            while 4 not in session.waiting:
                await asyncio.sleep(0.005)

            release_seq2.set()
            r2, r4, r5 = await asyncio.gather(task2, task4, task5)

            assert r2.status_code == 200
            assert r4.status_code == 200, f"Buffered seq=4 was wrongly skipped: {r4.status_code} {r4.text}"
            assert r5.status_code == 200

    asyncio.run(scenario())
    assert executed == [1, 2, 4, 5]


# ---------------------------------------------------------------------------
# Bug 2: Conflicting late payload hijacks seq == next_seq from buffered waiter
#        (src/sequencer.py:58-66)
# ---------------------------------------------------------------------------


def test_bug2_conflicting_late_payload_cannot_hijack_buffered_next_seq() -> None:
    """When original seq=3 (D-ORIGINAL) is already buffered waiting for seq=2, if seq=2 and a
    conflicting late seq=3 (D-CONFLICT) arrive in the same event-loop turn, seq=2 completes
    synchronously and queues task3_orig behind task3_conflict. task3_conflict must get
    409 PAYLOAD_MISMATCH rather than hijacking seq=3 and causing the original request to fail."""
    executed_devices: list[str] = []

    def sync_handler(sess: Session, evt: dict[str, Any]) -> EventResponse:
        executed_devices.append(evt.get("device_id", ""))
        return (
            200,
            {
                "decision": "ACK",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
                "device_seen": evt.get("device_id"),
            },
        )

    set_event_handler(sync_handler)

    async def scenario() -> None:
        async with make_async_client() as client:
            assert (await client.post("/decide", json=make_session_start("S-BUG2", seq=1))).status_code == 200

            evt2 = make_login("S-BUG2", seq=2, device_id="D-2")
            evt3_orig = make_login("S-BUG2", seq=3, device_id="D-ORIGINAL")
            evt3_conflict = make_login("S-BUG2", seq=3, device_id="D-CONFLICT")

            # Original seq=3 arrives first and enters the OOO waiting buffer (waiting for seq=2)
            task3_orig = asyncio.create_task(client.post("/decide", json=evt3_orig))
            session = session_store.get("S-BUG2")
            assert session is not None
            while 3 not in session.waiting:
                await asyncio.sleep(0.005)

            # Now seq=2 and a conflicting seq=3 arrive concurrently in the same turn
            r2, r3_conflict = await asyncio.gather(
                client.post("/decide", json=evt2),
                client.post("/decide", json=evt3_conflict),
            )
            r3_orig = await task3_orig

            assert r2.status_code == 200
            assert r3_orig.status_code == 200, (
                f"Original buffered seq=3 was hijacked and failed: {r3_orig.status_code} {r3_orig.text}"
            )
            assert r3_orig.json()["device_seen"] == "D-ORIGINAL"
            assert r3_conflict.status_code == 409, (
                f"Conflicting late seq=3 should be 409, got: {r3_conflict.status_code} {r3_conflict.text}"
            )
            assert r3_conflict.json() == {"error": "PAYLOAD_MISMATCH"}

    asyncio.run(scenario())
    assert executed_devices == ["", "D-2", "D-ORIGINAL"]


def test_bug2b_duplicate_late_payload_does_not_steal_buffered_next_seq() -> None:
    """When original seq=3 is already buffered waiting for seq=2, an identical duplicate seq=3
    arriving in the same turn as seq=2 must wait and replay the cached response rather than
    stealing ownership or running the handler twice."""
    call_count: dict[int, int] = {}

    def sync_handler(sess: Session, evt: dict[str, Any]) -> EventResponse:
        seq = evt["seq"]
        call_count[seq] = call_count.get(seq, 0) + 1
        return (
            200,
            {
                "decision": "ACK",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
                "calls": call_count[seq],
            },
        )

    set_event_handler(sync_handler)

    async def scenario() -> None:
        async with make_async_client() as client:
            assert (await client.post("/decide", json=make_session_start("S-BUG2B", seq=1))).status_code == 200

            evt2 = make_login("S-BUG2B", seq=2, device_id="D-2")
            evt3 = make_login("S-BUG2B", seq=3, device_id="D-ORIG")

            task3_orig = asyncio.create_task(client.post("/decide", json=evt3))
            session = session_store.get("S-BUG2B")
            assert session is not None
            while 3 not in session.waiting:
                await asyncio.sleep(0.005)

            r2, r3_dup = await asyncio.gather(
                client.post("/decide", json=evt2),
                client.post("/decide", json=copy.deepcopy(evt3)),
            )
            r3_orig = await task3_orig

            assert r2.status_code == 200
            assert r3_orig.status_code == 200
            assert r3_dup.status_code == 200
            assert r3_orig.json() == r3_dup.json()
            assert call_count[3] == 1

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Bug 3: SESSION_START with seq != 1 accepted instead of 400 INVALID_FIELD
#        (src/validator.py:251-252, src/main.py:45-46)
# ---------------------------------------------------------------------------


def test_bug3a_session_start_with_seq_not_1_rejected_on_new_session() -> None:
    """Spec §6: seq=1 is always SESSION_START; a SESSION_START with seq != 1 must return
    400 INVALID_FIELD immediately and must NOT register a phantom session."""

    async def scenario() -> None:
        async with make_async_client() as client:
            bad_start = make_session_start("S-BAD-START", seq=2, gap_timeout_ms=100)
            resp = await client.post("/decide", json=bad_start)
            assert resp.status_code == 400, (
                f"Expected 400 INVALID_FIELD for SESSION_START seq=2, got {resp.status_code} {resp.text}"
            )
            assert resp.json() == {"error": "INVALID_FIELD"}
            assert "S-BAD-START" not in session_store

    asyncio.run(scenario())


def test_bug3b_session_start_with_seq_not_1_rejected_on_existing_session() -> None:
    """A mid-night SESSION_START at seq=2 on an already-started session must return
    400 INVALID_FIELD and must NOT consume seq=2 or pollute session.history."""

    async def scenario() -> None:
        async with make_async_client() as client:
            assert (await client.post("/decide", json=make_session_start("S-MID-START", seq=1))).status_code == 200

            bad_mid_start = make_session_start("S-MID-START", seq=2)
            resp = await client.post("/decide", json=bad_mid_start)
            assert resp.status_code == 400, (
                f"Expected 400 INVALID_FIELD for mid-session SESSION_START seq=2, got {resp.status_code} {resp.text}"
            )
            assert resp.json() == {"error": "INVALID_FIELD"}

            # seq=2 must still be available for a valid event
            login_resp = await client.post("/decide", json=make_login("S-MID-START", seq=2))
            assert login_resp.status_code == 200

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Bug 4: Failed 422 SESSION_START leaves uncompiled rules in session.active_rules
#        (src/session_store.py:61, src/pipeline.py:77-99)
# ---------------------------------------------------------------------------


def test_bug4_failed_422_session_start_must_not_leave_rules_active() -> None:
    """Rule Language §1.8: After a failed (422) SESSION_START, the session exists with its
    config and accounts but NO rules (active_rules['rules'] must be empty, falling back to default)."""

    def failing_compiler_handler(session: Session, event: dict[str, Any]) -> EventResponse:
        if event["type"] == "SESSION_START":
            return (422, {"error": "COMPILATION_FAILED"})
        return (200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []})

    set_event_handler(failing_compiler_handler)

    async def scenario() -> None:
        async with make_async_client() as client:
            start_evt = make_session_start(
                "S-422-START",
                seq=1,
                rules={
                    "version": "R-BAD",
                    "default": {"decision": "HOLD", "reason": "NONE"},
                    "rules": [
                        {
                            "id": "R-UNCOMPILABLE",
                            "priority": 10,
                            "enabled": True,
                            "text": "Unparseable rule text.",
                        }
                    ],
                },
            )
            resp = await client.post("/decide", json=start_evt)
            assert resp.status_code == 422
            assert resp.json() == {"error": "COMPILATION_FAILED"}

            # Duplicate must replay 422
            dup = await client.post("/decide", json=copy.deepcopy(start_evt))
            assert dup.status_code == 422

            session = session_store.get("S-422-START")
            assert session is not None
            assert session.active_rules.get("rules") == [], (
                f"Failed 422 SESSION_START left uncompiled rules active: {session.active_rules!r}"
            )

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Bug 5: Unbounded skipped_seqs range loop causes event-loop stall / memory blowup
#        (src/sequencer.py:94-97)
# ---------------------------------------------------------------------------


def test_bug5_large_seq_gap_does_not_materialize_millions_or_stall_event_loop() -> None:
    """Skipping a large seq gap in Session A must not run an O(gap) synchronous loop that
    allocates millions of integers in skipped_seqs and stalls concurrent Session B."""

    async def scenario() -> None:
        async with make_async_client() as client:
            assert (
                await client.post("/decide", json=make_session_start("S-GAP-HUGE", seq=1, gap_timeout_ms=50))
            ).status_code == 200
            assert (
                await client.post("/decide", json=make_session_start("S-OTHER", seq=1, gap_timeout_ms=50))
            ).status_code == 200

            # Measure Session B responsiveness while Session A skips a 5,000,000-slot gap
            huge_gap_task = asyncio.create_task(
                client.post("/decide", json=make_sim_swap("S-GAP-HUGE", seq=5_000_000))
            )

            max_b_latency_ms = 0.0
            b_seq = 2
            while not huge_gap_task.done():
                t0 = time.perf_counter()
                rb = await client.post("/decide", json=make_login("S-OTHER", seq=b_seq))
                dt_ms = (time.perf_counter() - t0) * 1000.0
                assert rb.status_code == 200
                max_b_latency_ms = max(max_b_latency_ms, dt_ms)
                b_seq += 1
                await asyncio.sleep(0.005)

            r_huge = await huge_gap_task
            assert r_huge.status_code == 200

            # Late arrivals anywhere in the skipped range must still return 409 STALE_SEQ
            r_stale_low = await client.post("/decide", json=make_login("S-GAP-HUGE", seq=2))
            r_stale_high = await client.post("/decide", json=make_login("S-GAP-HUGE", seq=4_999_999))
            assert r_stale_low.status_code == 409 and r_stale_low.json() == {"error": "STALE_SEQ"}
            assert r_stale_high.status_code == 409 and r_stale_high.json() == {"error": "STALE_SEQ"}

            session_a = session_store.get("S-GAP-HUGE")
            assert session_a is not None
            assert not hasattr(session_a, "skipped_seqs")
            assert session_a.next_seq == 5_000_001
            assert 2 not in session_a.processed
            assert 4_999_999 not in session_a.processed
            assert max_b_latency_ms < 100.0, (
                f"Session A gap skip stalled Session B for {max_b_latency_ms:.1f} ms!"
            )

    asyncio.run(scenario())
