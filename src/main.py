"""FastAPI entrypoint for the Night Watch real-time fraud rule engine."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from src.sequencer import EventHandler, EventResponse, sequence_event
from src.session_store import Session, SessionStore
from src.validator import ValidationError, validate_request

app = FastAPI(title="Night Watch Fraud Engine")

session_store = SessionStore()


def default_process_event(session: Session, event: dict[str, Any]) -> EventResponse:
    """Placeholder event handler returning ACK until Milestones 3–6 are wired in."""
    return (
        200,
        {
            "decision": "ACK",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
        },
    )


_event_handler: EventHandler = default_process_event


def set_event_handler(handler: EventHandler | None) -> None:
    """Override the active event handler (pass None to restore the default handler)."""
    global _event_handler
    _event_handler = default_process_event if handler is None else handler


def reset_sessions() -> None:
    """Clear in-memory session state and restore default handler (useful for test isolation)."""
    session_store.clear()
    set_event_handler(None)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request) -> JSONResponse:
    raw_body = await request.body()
    try:
        payload = validate_request(raw_body, session_store.session_accounts)
    except ValidationError as exc:
        return JSONResponse(status_code=400, content={"error": exc.code})

    if payload["type"] == "SESSION_START":
        session = session_store.get_or_create_for_start(payload)
    else:
        session = session_store.get(payload["session_id"])
        assert session is not None  # Guaranteed by validate_request UNKNOWN_SESSION check

    status, body = await sequence_event(session, payload, _event_handler)
    return JSONResponse(status_code=status, content=body)
