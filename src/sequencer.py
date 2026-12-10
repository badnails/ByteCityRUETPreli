"""Per-session out-of-order (OOO) sequencer, gap timeout, and idempotency."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import inspect
import json
import time
from typing import Any

from src.session_store import Session

ERR_PAYLOAD_MISMATCH = "PAYLOAD_MISMATCH"
ERR_STALE_SEQ = "STALE_SEQ"

EventResponse = tuple[int, dict[str, Any]]
EventHandler = Callable[[Session, dict[str, Any]], EventResponse | Awaitable[EventResponse]]


def canonicalize_payload(payload: dict[str, Any]) -> str:
    """Serialize a JSON payload canonically for exact equality comparison, ignoring `received_at`."""
    filtered = {k: v for k, v in payload.items() if k != "received_at"}
    return json.dumps(filtered, sort_keys=True, separators=(",", ":"))


async def sequence_event(
    session: Session,
    event: dict[str, Any],
    process_event: EventHandler,
) -> EventResponse:
    """Order event execution per session by `seq` with OOO buffering, gap timeout, and idempotency."""
    seq: int = event["seq"]
    canonical = canonicalize_payload(event)

    async with session.condition:
        is_waiting = False
        try:
            while True:
                # 1. Already processed: exact replay or 409 PAYLOAD_MISMATCH
                if seq in session.processed:
                    stored_canonical, status, body = session.processed[seq]
                    if stored_canonical == canonical:
                        return status, body
                    return 409, {"error": ERR_PAYLOAD_MISMATCH}

                # 2. Permanently skipped (behind next_seq without having been processed)
                if seq < session.next_seq:
                    return 409, {"error": ERR_STALE_SEQ}

                # 3. Duplicate/conflict arriving while this exact seq is currently executing
                if session.in_flight_seq == seq:
                    if session.in_flight_payload != canonical:
                        return 409, {"error": ERR_PAYLOAD_MISMATCH}
                    await session.condition.wait()
                    continue

                # 3b. Conflict or duplicate arriving when an earlier waiter already owns `seq`
                if not is_waiting and seq in session.waiting:
                    if session.waiting[seq] != canonical:
                        return 409, {"error": ERR_PAYLOAD_MISMATCH}
                    if seq == session.next_seq:
                        await session.condition.wait()
                        continue

                # 4. It is our turn and no other seq is executing in this session
                if seq == session.next_seq and session.in_flight_seq is None:
                    session.in_flight_seq = seq
                    session.in_flight_payload = canonical
                    session.waiting.pop(seq, None)
                    session.waiting_counts.pop(seq, None)
                    is_waiting = False
                    session.gap_target_seq = None
                    session.gap_deadline = None
                    break

                # 5. Ahead of turn (seq > next_seq): check/register in the OOO waiting buffer
                if not is_waiting:
                    if seq in session.waiting:
                        if session.waiting[seq] != canonical:
                            return 409, {"error": ERR_PAYLOAD_MISMATCH}
                        session.waiting_counts[seq] += 1
                    else:
                        session.waiting[seq] = canonical
                        session.waiting_counts[seq] = 1
                    is_waiting = True

                # 6. If next_seq is currently executing or already buffered in waiting,
                #    wait for it without starting a gap timer
                if session.in_flight_seq is not None or session.next_seq in session.waiting:
                    if session.next_seq in session.waiting:
                        session.gap_target_seq = None
                        session.gap_deadline = None
                    await session.condition.wait()
                    continue

                # 7. next_seq is missing: start or share the session's gap deadline
                now = time.monotonic()
                if session.gap_target_seq != session.next_seq or session.gap_deadline is None:
                    session.gap_target_seq = session.next_seq
                    session.gap_deadline = now + (session.gap_timeout_ms / 1000.0)

                remaining = session.gap_deadline - now
                if remaining <= 0:
                    future_waiting = [s for s in session.waiting if s > session.next_seq]
                    if future_waiting:
                        session.next_seq = min(future_waiting)
                        session.gap_target_seq = None
                        session.gap_deadline = None
                        session.condition.notify_all()
                    continue

                try:
                    async with asyncio.timeout(remaining):
                        await session.condition.wait()
                except TimeoutError:
                    pass
        finally:
            if is_waiting and seq in session.waiting_counts:
                session.waiting_counts[seq] -= 1
                if session.waiting_counts[seq] <= 0:
                    session.waiting_counts.pop(seq, None)
                    session.waiting.pop(seq, None)
                    if not session.waiting:
                        session.gap_target_seq = None
                        session.gap_deadline = None
                    session.condition.notify_all()

    # Execute handler outside the condition lock (strictly serialized by in_flight_seq)
    try:
        result = process_event(session, event)
        if inspect.isawaitable(result):
            status, body = await result
        else:
            status, body = result
    except BaseException:
        async with session.condition:
            session.in_flight_seq = None
            session.in_flight_payload = None
            session.condition.notify_all()
        raise

    async with session.condition:
        session.processed[seq] = (canonical, status, body)
        session.next_seq = seq + 1
        session.in_flight_seq = None
        session.in_flight_payload = None
        session.gap_target_seq = None
        session.gap_deadline = None
        if event.get("type") == "SESSION_END" and status == 200:
            session.mark_ended()
        else:
            session.touch()
        session.condition.notify_all()

    return status, body
