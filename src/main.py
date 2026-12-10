from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from src.validator import ValidationError, validate_request

app = FastAPI(title="Night Watch Fraud Engine")

# Minimal in-memory session registry: session_id -> set of known account_ids
SESSION_ACCOUNTS: dict[str, set[str]] = {}


def reset_sessions() -> None:
    """Clear in-memory session state (useful for test isolation)."""
    SESSION_ACCOUNTS.clear()


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request) -> JSONResponse:
    raw_body = await request.body()
    try:
        payload = validate_request(raw_body, SESSION_ACCOUNTS)
    except ValidationError as exc:
        return JSONResponse(status_code=400, content={"error": exc.code})

    if payload["type"] == "SESSION_START":
        session_id = payload["session_id"]
        if session_id not in SESSION_ACCOUNTS:
            SESSION_ACCOUNTS[session_id] = {
                account["account_id"] for account in payload["config"]["accounts"]
            }

    return JSONResponse(
        status_code=200,
        content={
            "decision": "ACK",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
        },
    )
