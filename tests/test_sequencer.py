"""Tests for Milestone 2: Per-session OOO sequencer, concurrency, gap timeout, and idempotency."""

from __future__ import annotations

import asyncio
import copy
import json
import random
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
    gap_timeout_ms: int = 1500,
    accounts: list[dict[str, Any]] | None = None,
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
            "accounts": accounts
            if accounts is not None
            else [{"account_id": "A-101", "customer_id": "C-101", "balance": 50000}],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }


def make_login(
    session_id: str = "S-1",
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


def make_sim_swap(session_id: str = "S-1", seq: int = 3) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "SIM_SWAP",
        "ts": TS_BASE,
        "received_at": TS_RECV,
        "customer": make_customer(),
    }


def make_session_end(session_id: str = "S-1", seq: int = 5) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "SESSION_END",
        "ts": TS_BASE,
        "received_at": TS_RECV,
    }


def make_async_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    )


def test_in_order_sequence() -> None:
    executed: list[int] = []

    def handler(session: Session, event: dict[str, Any]) -> EventResponse:
        executed.append(event["seq"])
        return (
            200,
            {
                "decision": "ACK",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
                "processed_seq": event["seq"],
            },
        )

    set_event_handler(handler)

    async def scenario() -> None:
        async with make_async_client() as client:
            events = [
                make_session_start("S-ORD", seq=1),
                make_login("S-ORD", seq=2),
                make_sim_swap("S-ORD", seq=3),
                make_session_end("S-ORD", seq=4),
            ]
            for evt in events:
                resp = await client.post("/decide", json=evt)
                assert resp.status_code == 200
                assert resp.json()["processed_seq"] == evt["seq"]

    asyncio.run(scenario())

    assert executed == [1, 2, 3, 4]
    sess = session_store.get("S-ORD")
    assert sess is not None
    assert sess.next_seq == 5
    assert sorted(sess.processed) == [1, 2, 3, 4]


def test_ooo_wave_4_then_3_completes_fast_and_in_order() -> None:
    executed: list[int] = []

    def handler(session: Session, event: dict[str, Any]) -> EventResponse:
        executed.append(event["seq"])
        return (
            200,
            {
                "decision": "ACK",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
            },
        )

    set_event_handler(handler)

    async def scenario() -> None:
        async with make_async_client() as client:
            assert (await client.post("/decide", json=make_session_start("S-OOO", seq=1))).status_code == 200
            assert (await client.post("/decide", json=make_login("S-OOO", seq=2))).status_code == 200

            async def send_delayed(payload: dict[str, Any], delay_s: float) -> httpx.Response:
                if delay_s > 0:
                    await asyncio.sleep(delay_s)
                return await client.post("/decide", json=payload)

            start = time.perf_counter()
            resp4, resp3 = await asyncio.gather(
                send_delayed(make_sim_swap("S-OOO", seq=4), 0.0),
                send_delayed(make_login("S-OOO", seq=3, device_id="D-03"), 0.05),
            )
            elapsed_ms = (time.perf_counter() - start) * 1000.0

            assert resp3.status_code == 200
            assert resp4.status_code == 200
            assert elapsed_ms < 300.0, f"OOO wave took {elapsed_ms:.1f} ms (expected < 300 ms)"

    asyncio.run(scenario())
    assert executed == [1, 2, 3, 4]


def test_dropped_seq_waits_gap_timeout_and_late_arrival_is_stale() -> None:
    executed: list[int] = []

    def handler(session: Session, event: dict[str, Any]) -> EventResponse:
        executed.append(event["seq"])
        return (
            200,
            {
                "decision": "ACK",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
            },
        )

    set_event_handler(handler)

    async def scenario() -> None:
        async with make_async_client() as client:
            assert (
                await client.post("/decide", json=make_session_start("S-GAP", seq=1, gap_timeout_ms=1500))
            ).status_code == 200
            assert (await client.post("/decide", json=make_login("S-GAP", seq=2))).status_code == 200

            # seq=3 is dropped; seq=4 arrives and must wait ~1500 ms
            start = time.perf_counter()
            resp4 = await client.post("/decide", json=make_sim_swap("S-GAP", seq=4))
            elapsed_ms = (time.perf_counter() - start) * 1000.0

            assert resp4.status_code == 200
            assert 1400.0 <= elapsed_ms <= 2200.0, f"Expected ~1500 ms wait, got {elapsed_ms:.1f} ms"

            # Late copy of dropped seq=3 returns 409 STALE_SEQ immediately
            late_start = time.perf_counter()
            resp3 = await client.post("/decide", json=make_login("S-GAP", seq=3))
            late_ms = (time.perf_counter() - late_start) * 1000.0
            assert resp3.status_code == 409
            assert resp3.json() == {"error": "STALE_SEQ"}
            assert late_ms < 200.0

            # Second late copy of seq=3 also returns 409 STALE_SEQ
            resp3_again = await client.post("/decide", json=make_login("S-GAP", seq=3))
            assert resp3_again.status_code == 409
            assert resp3_again.json() == {"error": "STALE_SEQ"}

            # Subsequent seq=5 processes immediately
            resp5 = await client.post("/decide", json=make_session_end("S-GAP", seq=5))
            assert resp5.status_code == 200

    asyncio.run(scenario())
    assert executed == [1, 2, 4, 5]
    sess = session_store.get("S-GAP")
    assert sess is not None
    assert 3 not in sess.processed and 3 < sess.next_seq
    assert sess.next_seq == 6


def test_multiple_waiters_and_multi_slot_gap_advancement() -> None:
    executed: list[int] = []

    def handler(session: Session, event: dict[str, Any]) -> EventResponse:
        executed.append(event["seq"])
        return (200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []})

    set_event_handler(handler)

    async def scenario() -> None:
        async with make_async_client() as client:
            # Use shorter gap_timeout_ms=150 for fast multi-gap verification
            assert (
                await client.post("/decide", json=make_session_start("S-MULTI", seq=1, gap_timeout_ms=150))
            ).status_code == 200

            # Drop seq=2 and seq=3; seq=5 arrives at t=0, seq=4 arrives at t=40ms.
            # After one ~150ms timeout, 2 and 3 are skipped, then 4 executes before 5.
            async def send_delayed(payload: dict[str, Any], delay_s: float) -> httpx.Response:
                if delay_s > 0:
                    await asyncio.sleep(delay_s)
                return await client.post("/decide", json=payload)

            start = time.perf_counter()
            r5, r4 = await asyncio.gather(
                send_delayed(make_session_end("S-MULTI", seq=5), 0.0),
                send_delayed(make_sim_swap("S-MULTI", seq=4), 0.04),
            )
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            assert r4.status_code == 200
            assert r5.status_code == 200
            assert elapsed_ms < 400.0

            # Both skipped seqs return 409 STALE_SEQ
            assert (await client.post("/decide", json=make_login("S-MULTI", seq=2))).json() == {
                "error": "STALE_SEQ"
            }
            assert (await client.post("/decide", json=make_login("S-MULTI", seq=3))).json() == {
                "error": "STALE_SEQ"
            }

    asyncio.run(scenario())
    assert executed == [1, 4, 5]


def test_duplicate_exact_replay_and_payload_mismatch() -> None:
    call_count: dict[int, int] = {}
    handler_version = {"v": 1}

    def handler(session: Session, event: dict[str, Any]) -> EventResponse:
        seq = event["seq"]
        call_count[seq] = call_count.get(seq, 0) + 1
        if event["type"] == "RULES_UPDATE":
            return (422, {"error": "COMPILATION_FAILED"})
        return (
            200,
            {
                "decision": "ACK",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
                "version_seen": handler_version["v"],
            },
        )

    set_event_handler(handler)

    async def scenario() -> None:
        async with make_async_client() as client:
            start_evt = make_session_start("S-DUP", seq=1)
            assert (await client.post("/decide", json=start_evt)).status_code == 200

            # Duplicate SESSION_START with same payload -> replays cached response
            dup_start = await client.post("/decide", json=copy.deepcopy(start_evt))
            assert dup_start.status_code == 200
            assert dup_start.json()["version_seen"] == 1
            assert call_count[1] == 1

            # Conflicting SESSION_START on seq=1 -> 409 PAYLOAD_MISMATCH
            bad_start = copy.deepcopy(start_evt)
            bad_start["config"]["hold_capacity_per_hour"] = 99
            mismatch_start = await client.post("/decide", json=bad_start)
            assert mismatch_start.status_code == 409
            assert mismatch_start.json() == {"error": "PAYLOAD_MISMATCH"}

            # Process seq=2 under version 1
            login_evt = make_login("S-DUP", seq=2, device_id="D-10")
            r2 = await client.post("/decide", json=login_evt)
            assert r2.status_code == 200
            assert r2.json()["version_seen"] == 1

            # Simulate rules/handler changing later
            handler_version["v"] = 2

            # Duplicate seq=2 with keys reordered in JSON text -> exact cached version 1 response
            reordered_raw = json.dumps(dict(reversed(list(login_evt.items()))))
            r2_dup = await client.post(
                "/decide",
                content=reordered_raw,
                headers={"content-type": "application/json"},
            )
            assert r2_dup.status_code == 200
            assert r2_dup.json() == r2.json()
            assert call_count[2] == 1

            # Conflicting payload on seq=2 -> 409 PAYLOAD_MISMATCH
            r2_diff = await client.post("/decide", json=make_login("S-DUP", seq=2, device_id="D-OTHER"))
            assert r2_diff.status_code == 409
            assert r2_diff.json() == {"error": "PAYLOAD_MISMATCH"}

            # 422 response consumes seq=3 and replays 422 on duplicate delivery
            rules_upd = {
                "session_id": "S-DUP",
                "seq": 3,
                "type": "RULES_UPDATE",
                "ts": TS_BASE,
                "received_at": TS_RECV,
                "rules": {"version": "R-2", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
            }
            r3 = await client.post("/decide", json=rules_upd)
            assert r3.status_code == 422
            assert r3.json() == {"error": "COMPILATION_FAILED"}

            r3_dup = await client.post("/decide", json=copy.deepcopy(rules_upd))
            assert r3_dup.status_code == 422
            assert r3_dup.json() == {"error": "COMPILATION_FAILED"}
            assert call_count[3] == 1

    asyncio.run(scenario())


def test_duplicate_and_mismatch_while_waiting_in_ooo_buffer() -> None:
    call_count: dict[int, int] = {}

    def handler(session: Session, event: dict[str, Any]) -> EventResponse:
        seq = event["seq"]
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

    set_event_handler(handler)

    async def scenario() -> None:
        async with make_async_client() as client:
            assert (await client.post("/decide", json=make_session_start("S-BUF", seq=1))).status_code == 200
            assert (await client.post("/decide", json=make_login("S-BUF", seq=2))).status_code == 200

            evt4 = make_login("S-BUF", seq=4, device_id="D-ORIGINAL")
            evt4_conflict = make_login("S-BUF", seq=4, device_id="D-CONFLICT")
            evt3 = make_sim_swap("S-BUF", seq=3)

            async def send_delayed(payload: dict[str, Any], delay_s: float) -> tuple[httpx.Response, float]:
                if delay_s > 0:
                    await asyncio.sleep(delay_s)
                t0 = time.perf_counter()
                resp = await client.post("/decide", json=payload)
                return resp, (time.perf_counter() - t0) * 1000.0

            # t=0ms: original seq=4 enters OOO buffer (waiting for seq=3)
            # t=20ms: conflicting seq=4 arrives -> must immediately return 409 PAYLOAD_MISMATCH
            # t=30ms: identical duplicate seq=4 arrives -> must wait and share seq=4's single execution
            # t=70ms: seq=3 arrives -> unblocks both copies of seq=4
            (r4_orig, _), (r4_conflict, conflict_ms), (r4_dup, _), (r3, _) = await asyncio.gather(
                send_delayed(evt4, 0.0),
                send_delayed(evt4_conflict, 0.02),
                send_delayed(copy.deepcopy(evt4), 0.03),
                send_delayed(evt3, 0.07),
            )

            assert r4_conflict.status_code == 409
            assert r4_conflict.json() == {"error": "PAYLOAD_MISMATCH"}
            assert conflict_ms < 100.0

            assert r3.status_code == 200
            assert r4_orig.status_code == 200
            assert r4_dup.status_code == 200
            assert r4_orig.json() == r4_dup.json()
            assert call_count[4] == 1

    asyncio.run(scenario())


def test_in_flight_slow_event_not_skipped_and_handles_concurrent_duplicates() -> None:
    executed: list[int] = []
    call_count: dict[int, int] = {}

    async def slow_handler(session: Session, event: dict[str, Any]) -> EventResponse:
        seq = event["seq"]
        call_count[seq] = call_count.get(seq, 0) + 1
        if seq == 2:
            # Slower than gap_timeout_ms (100ms) to prove in-flight seq is never falsely skipped
            await asyncio.sleep(0.25)
        executed.append(seq)
        return (200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []})

    set_event_handler(slow_handler)

    async def scenario() -> None:
        async with make_async_client() as client:
            assert (
                await client.post("/decide", json=make_session_start("S-INFLIGHT", seq=1, gap_timeout_ms=100))
            ).status_code == 200

            evt2 = make_login("S-INFLIGHT", seq=2, device_id="D-2")
            evt2_bad = make_login("S-INFLIGHT", seq=2, device_id="D-BAD")
            evt3 = make_sim_swap("S-INFLIGHT", seq=3)

            async def send_delayed(payload: dict[str, Any], delay_s: float) -> httpx.Response:
                if delay_s > 0:
                    await asyncio.sleep(delay_s)
                return await client.post("/decide", json=payload)

            r2, r2_bad, r2_dup, r3 = await asyncio.gather(
                send_delayed(evt2, 0.0),
                send_delayed(evt2_bad, 0.03),
                send_delayed(copy.deepcopy(evt2), 0.04),
                send_delayed(evt3, 0.05),
            )

            assert r2.status_code == 200
            assert r2_bad.status_code == 409
            assert r2_bad.json() == {"error": "PAYLOAD_MISMATCH"}
            assert r2_dup.status_code == 200
            assert r2_dup.json() == r2.json()
            assert r3.status_code == 200

    asyncio.run(scenario())
    assert executed == [1, 2, 3]
    assert call_count[2] == 1


def test_400_error_does_not_consume_seq() -> None:
    executed: list[int] = []

    def handler(session: Session, event: dict[str, Any]) -> EventResponse:
        executed.append(event["seq"])
        return (200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []})

    set_event_handler(handler)

    async def scenario() -> None:
        async with make_async_client() as client:
            # Invalid SESSION_START on seq=1 -> 400, does NOT create session or consume seq=1
            bad_start = make_session_start("S-400", seq=1)
            bad_start["config"]["gap_timeout_ms"] = -10
            assert (await client.post("/decide", json=bad_start)).status_code == 400
            assert "S-400" not in session_store

            # Valid SESSION_START on seq=1 succeeds
            assert (await client.post("/decide", json=make_session_start("S-400", seq=1))).status_code == 200

            # Invalid event on seq=2 (missing required field / bad type / bad account) -> 400
            bad_seq2 = make_login("S-400", seq=2)
            bad_seq2["success"] = "yes"  # type: ignore[assignment]
            resp_bad = await client.post("/decide", json=bad_seq2)
            assert resp_bad.status_code == 400
            assert resp_bad.json() == {"error": "INVALID_FIELD"}

            # Subsequent valid seq=2 succeeds immediately (not treated as duplicate or mismatch)
            resp_ok = await client.post("/decide", json=make_login("S-400", seq=2))
            assert resp_ok.status_code == 200

            # Valid seq=3 proceeds cleanly
            resp_3 = await client.post("/decide", json=make_session_end("S-400", seq=3))
            assert resp_3.status_code == 200

    asyncio.run(scenario())
    assert executed == [1, 2, 3]


def test_rush_hour_30_concurrent_requests_serialize_in_seq_order() -> None:
    executed: list[int] = []

    def handler(session: Session, event: dict[str, Any]) -> EventResponse:
        executed.append(event["seq"])
        return (200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []})

    set_event_handler(handler)

    async def scenario() -> None:
        async with make_async_client() as client:
            assert (await client.post("/decide", json=make_session_start("S-RUSH", seq=1))).status_code == 200

            seqs = list(range(2, 32))  # 30 concurrent events
            rng = random.Random(42)
            rng.shuffle(seqs)

            start = time.perf_counter()
            responses = await asyncio.gather(
                *[client.post("/decide", json=make_login("S-RUSH", seq=s, device_id=f"D-{s}")) for s in seqs]
            )
            elapsed_ms = (time.perf_counter() - start) * 1000.0

            assert all(r.status_code == 200 for r in responses)
            assert elapsed_ms < 1000.0, f"Rush hour took {elapsed_ms:.1f} ms"

    asyncio.run(scenario())
    assert executed == list(range(1, 32))


def test_cross_session_isolation_gap_in_a_never_delays_b() -> None:
    async def scenario() -> None:
        async with make_async_client() as client:
            assert (
                await client.post("/decide", json=make_session_start("S-A", seq=1, gap_timeout_ms=1500))
            ).status_code == 200
            assert (
                await client.post("/decide", json=make_session_start("S-B", seq=1, gap_timeout_ms=1500))
            ).status_code == 200

            # Launch Session A waiting on missing seq=2 (seq=3 arrives, will block ~1500ms)
            a_start = time.perf_counter()
            task_a = asyncio.create_task(client.post("/decide", json=make_sim_swap("S-A", seq=3)))

            # Give Session A a moment to enter the gap wait
            await asyncio.sleep(0.05)

            # While Session A is blocked on its 1500ms gap, Session B runs multiple events fast
            b_start = time.perf_counter()
            for seq in (2, 3, 4):
                resp_b = await client.post("/decide", json=make_login("S-B", seq=seq, device_id=f"DB-{seq}"))
                assert resp_b.status_code == 200
            b_elapsed_ms = (time.perf_counter() - b_start) * 1000.0

            assert b_elapsed_ms < 250.0, f"Session B was delayed ({b_elapsed_ms:.1f} ms) by Session A's gap!"
            assert not task_a.done(), "Session A should still be waiting on its 1500ms gap"

            resp_a = await task_a
            a_elapsed_ms = (time.perf_counter() - a_start) * 1000.0
            assert resp_a.status_code == 200
            assert a_elapsed_ms >= 1400.0

    asyncio.run(scenario())


def test_duplicate_with_different_received_at_replays_cached_response() -> None:
    call_count: dict[int, int] = {}

    def handler(session: Session, event: dict[str, Any]) -> EventResponse:
        seq = event["seq"]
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

    set_event_handler(handler)

    async def scenario() -> None:
        async with make_async_client() as client:
            start_evt = make_session_start("S-RECV", seq=1)
            assert (await client.post("/decide", json=start_evt)).status_code == 200

            login_evt = make_login("S-RECV", seq=2, device_id="D-99")
            r1 = await client.post("/decide", json=login_evt)
            assert r1.status_code == 200
            assert r1.json()["calls"] == 1

            # Identical payload except different received_at -> 200 cached replay (not 409)
            dup_diff_recv = copy.deepcopy(login_evt)
            dup_diff_recv["received_at"] = "2026-12-10T22:35:00+06:00"
            r2 = await client.post("/decide", json=dup_diff_recv)
            assert r2.status_code == 200
            assert r2.json() == r1.json()
            assert call_count[2] == 1

    asyncio.run(scenario())
