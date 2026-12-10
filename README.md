# Night Watch — Real-Time Fraud Rule Engine

Real-time fraud rule engine built for **Byte City AI Hackathon (RUET CSE Fest 2K27 — Mission 01)**.

## Endpoints

- `GET /health` — returns `200 {"status": "ok"}`.
- `POST /decide` — validates, sequences, compiles/evaluates, and returns a deterministic JSON decision for every event type (`SESSION_START`, `RULES_UPDATE`, money-in/money-out events, `ANALYST_VERDICT`, non-money events, and `SESSION_END`).

## Architecture

- **Strict Request Validator (`src/validator.py`)**
  Validates envelope fields, Bangladesh `+06:00` whole-second timestamps, enums, customer/counterparty/beneficiary/merchant blocks, and known session/account membership while silently ignoring extra fields. All `400` errors mutate no state and never consume `seq`.
- **Per-Session OOO Sequencer & Idempotency (`src/sequencer.py`, `src/session_store.py`)**
  Serializes each `session_id` strictly in `seq = 1..N` order using an `asyncio.Condition` wait queue. Buffers out-of-order arrivals up to `config.gap_timeout_ms` (`1500 ms`), skips permanently dropped slots, returns `409 STALE_SEQ` on late arrivals, replays exact stored responses on duplicate deliveries (even across `RULES_UPDATE`), and returns `409 PAYLOAD_MISMATCH` on conflicting payloads. `SessionStore` lazily evicts ended sessions (>10 min after `SESSION_END`) and idle sessions (>30 min idle) while never evicting active/busy sessions, keeping memory bounded across the 48-hour evaluation window.
- **7-Step Bank Pipeline & Ledger (`src/pipeline.py`, `src/ledger.py`)**
  Implements exact available balances, money-in credits (even on frozen accounts), permanent `FREEZE`, per-Dhaka-hour non-refundable hold capacity (`HOLD_CAPACITY_EXCEEDED`), `INTERNAL` transfer holds/credits, and `ANALYST_VERDICT` (`LEGIT`/`FRAUD` + `counterparty.confirmed_fraud`).
- **Deterministic Feature Store & AST Evaluator (`src/features.py`, `src/rule_engine.py`)**
  Computes all 8 built-in facts and all 39 `f.*` feature definitions (49 concrete windows) over full processed night history (including retroactive features after mid-night `RULES_UPDATE`). Evaluates compiled ASTs sorted by `(priority ASC, id ASC)` with `stop` short-circuiting, strict JSON typing (`true != 1`), exact missing-fact semantics (`is_missing` with omitted or `null` value), Unicode NFC + case-folded `contains_any`, and exact `facts` echoing for enabled rules only.
- **Cached, Coalesced Gemini Rule Compiler (`src/compiler.py`)**
  Translates English desk rules into sanitized ASTs on `SESSION_START` and `RULES_UPDATE` using the Google GenAI SDK with multi-model `429`/`503` fallback under a 6.5 s deadline:
  - **Zero-API-call fast path** when a ruleset has no enabled rules or all enabled rules are already cached.
  - **Global rule-text cache** (`_RULE_CACHE`) reused across sessions regardless of rule `id`/`priority`/`enabled`.
  - **Per-rule in-flight coalescing** (`dict[str, asyncio.Future]`) so concurrent nights sending the same uncached rule trigger only 1 Gemini API call.
  - **Concurrent chunking** of >4 unique uncached rules into parallel chunks of at most 4 under the shared deadline.
  - Safe `422 COMPILATION_FAILED` handling that consumes `seq`, replays `422` on duplicates, and preserves fallback/prior ruleset state.

## Running Locally

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
export GEMINI_API_KEY="your-key"
.venv/bin/uvicorn src.main:app --host 0.0.0.0 --port 8000
```

## Running Tests

```bash
.venv/bin/pytest -v
```

## Deployment

Configured for single-process async deployment via `Procfile`:

```text
web: uvicorn src.main:app --host 0.0.0.0 --port ${PORT:-8000}
```

Set `GEMINI_API_KEY` (and optionally `GEMINI_MODELS`) as environment variables on your hosting provider.
