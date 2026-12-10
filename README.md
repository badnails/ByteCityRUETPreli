# Night Watch

Real-time fraud rule engine for **Byte City AI Hackathon (RUET CSE Fest 2K27 — Mission 01)**. Night Watch compiles natural-English fraud desk policies into sanitized ASTs on the fly and enforces deterministic bank ledger mechanics, historical feature windows, and out-of-order event sequencing within an 8-second per-request SLA.

**Python 3.12 · FastAPI · 220/220 Pytest Passing · Night 0: 7/7 PASS**

---

## End-to-End Architecture

```mermaid
flowchart LR
    REQ["POST /decide"]
    VAL["Validation Gate<br/>400 fast-reject, no seq"]
    SEQ["Per-Session OOO Sequencer<br/>Idempotency & 409 Cache"]
    RTR["Event Router"]
    CMP["Async Rule Compiler<br/>Global Cache + Coalescing"]
    LLM["OpenAI Primary / Gemini Fallback<br/>+ AST Sanitizer"]
    PIPE["7-Step Bank Ledger Pipeline<br/>Money-In & Money-Out"]
    ENG["Feature Store (57 Facts)<br/>AST Engine (DECLINE > HOLD > APPROVE)"]
    ACK["Ledger Hold Settlement<br/>& ACK Response"]

    REQ --> VAL
    VAL --> SEQ
    SEQ --> RTR
    RTR -->|"SESSION_START / RULES_UPDATE"| CMP
    CMP --> LLM
    RTR -->|"Money Events"| PIPE
    PIPE --> ENG
    RTR -->|"ANALYST_VERDICT / Other"| ACK
```

---

## 7-Step Money Decision Waterfall

```mermaid
flowchart TD
    S1["Step 1: Money-In Credit<br/>Credit balance even if frozen"]
    M1["APPROVE + Append History"]
    S2["Step 2: Frozen Account Check<br/>ACCOUNT_FROZEN if frozen"]
    S3["Step 3: Available Balance Check<br/>INSUFFICIENT_FUNDS if short"]
    D0["Early DECLINE + Append History"]
    S4["Step 4: AST Rule Engine<br/>Strictest decision + winning reasons"]
    S5["Step 5: Dhaka-Hour Hold Capacity<br/>Full cap: HOLD → APPROVE, keep matched_rules"]
    S6["Step 6: Permanent FREEZE Action<br/>DECLINE + freeze=true locks account"]
    S7["Step 7: Ledger Commit & History<br/>Debit/hold/INTERNAL credit + append"]

    S1 -->|"Money-In"| M1
    S1 -->|"Money-Out"| S2
    S2 -->|"Frozen"| D0
    S2 -->|"Active"| S3
    S3 -->|"Insufficient"| D0
    S3 -->|"Sufficient"| S4
    S4 --> S5
    S5 --> S6
    S6 --> S7
```

---

## Module Map

| Module | Responsibility | Key Invariants |
| --- | --- | --- |
| `src/main.py` | FastAPI ASGI entrypoint (`GET /health`, `POST /decide`) | Triggers lazy eviction, runs validation before session lookup, returns exact HTTP status/JSON. |
| `src/validator.py` | Strict schema, enum, `+06:00` timestamp, and account validation | Rejects invalid payloads with `400` without mutating state or consuming `seq`; ignores extra fields. |
| `src/session_store.py` | Per-`session_id` isolated state registry & lifecycle TTL eviction | Isolates concurrent nights; lazily evicts non-busy sessions (10m ended / 30m idle) for 48h stability. |
| `src/sequencer.py` | Per-session `seq = 1..N` OOO buffer, gap timeout, and idempotency | Serializes via `asyncio.Condition`, waits up to `1500 ms` per gap, returns `409 STALE_SEQ` / `PAYLOAD_MISMATCH`. |
| `src/ledger.py` | Account balances, `OPEN`/`FRAUD`/`LEGIT` holds, freezes, verdicts | Exact integer Taka math, non-refundable Dhaka-hour hold slots, `INTERNAL` settlement, permanent `FREEZE`. |
| `src/pipeline.py` | Event router and 7-step money decision waterfall | Executes exact pipeline order, preserves `matched_rules` on hold overflow, keeps prior/fallback rules on `422`. |
| `src/features.py` | 8 built-in facts + 49 concrete `f.*` windowed features (57 total) | Computes over full processed history in `seq` order (retroactive after `RULES_UPDATE`); unknown keywords → `None`. |
| `src/rule_engine.py` | Deterministic AST evaluator (`all`/`any`/`not`, 10 operators) | Strict JSON typing (`true != 1`), NFC + lowercase `contains_any`, `(priority, id)` sort, `stop` short-circuit, enabled-only `facts`. |
| `src/compiler.py` | Async English-to-AST compiler with cache, coalescing, and sanitizer | Global rule-text cache, per-loop in-flight dedup, ≤4-rule parallel chunks, OpenAI primary → Gemini fallback in 7.2 s. |

---

## Key Engineering Decisions

- **Concurrency & OOO Ordering:** Per-session `asyncio.Condition` serializes `seq = 1..N` with a `1500 ms` gap timer, `received_at`-agnostic canonical replay, `O(1)` `seq < next_seq` stale rejection, and lazy TTL eviction for 48-hour retention.
- **Deterministic Evaluation:** Exact arbitrary-precision integer arithmetic, Dhaka (`+06:00`) clock hours, all 8 built-in facts + 49 `f.*` features over full night history, strict JSON typing (`true != 1`), and unlisted keywords resolving cleanly to missing (`null`).
- **Low-Latency Resilient Compiler:** Compact lossless §1/§2 system prompt paired with a global rule-text cache, in-flight `asyncio.Future` coalescing, parallel ≤4-rule chunking, and `gpt-4o-mini` primary + Gemini fallback inside a `7.2 s` deadline.
- **Strict Failure Isolation:** `400` validation errors never touch session state or consume `seq`; `422 COMPILATION_FAILED` consumes `seq`, replays deterministically, and preserves either the fallback empty ruleset or the prior active ruleset.

---

## Verification & Benchmark Snapshot

| Check | Result | Observed Latency / Coverage |
| --- | --- | --- |
| Full Pytest Suite (`tests/`) | **220 / 220 PASS** | `5.39 s` total (validator 114 · compiler 25 · features 24 · rule engine 17 · ledger/pipeline 13 · sequencer 11 · audit 8 · stress E2E 8) |
| Live Night 0 (`P-03`) — Cold Compile | **7 / 7 PASS** | `SESSION_START`: `3885.8 ms` · `RULES_UPDATE`: `2781.1 ms` · money/other events: `0.3–1.0 ms` (`6.67 s` full night; all < `8.0 s` SLA) |
| Live Night 0 (`P-03`) — Warm Rule Cache | **7 / 7 PASS** | `3.1 ms` total across a fresh session (`0.3–0.7 ms/event`, zero LLM calls) |
| Live Night 0 (`P-03`) — Idempotent Replay | **7 / 7 PASS** | `2.0 ms` total (`0.2–0.3 ms/event`, exact stored response replay) |

---

## Quickstart & Configuration

```bash
# Install dependencies
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# Run the server (single-process async, matches Procfile)
.venv/bin/uvicorn src.main:app --host 0.0.0.0 --port 8000

# Run unit, audit, and stress test suite
.venv/bin/pytest -q

# Replay Night 0 against a running server
.venv/bin/python tests/replay_night_0.py http://127.0.0.1:8000
```

| Variable | Default | Description |
| --- | --- | --- |
| `OPENAI_API_KEY` | *(unset)* | Primary OpenAI API key for rule compilation (falls straight through to Gemini if unset). |
| `OPENAI_MODEL` | `gpt-4o-mini` | Primary OpenAI model used for English-to-AST compilation. |
| `GEMINI_API_KEY` | *(unset)* | Google GenAI API key used as automatic fallback (or primary when OpenAI is unset). |
| `GEMINI_MODELS` | `gemini-3.5-flash-lite,gemini-3.8-flash,gemini-3.1-flash-lite` | Comma-separated Gemini fallback model chain on `429`/`503`/transient errors. |
| `PORT` | `8000` | HTTP listen port used by `Procfile` (`uvicorn src.main:app --host 0.0.0.0 --port ${PORT:-8000}`). |
