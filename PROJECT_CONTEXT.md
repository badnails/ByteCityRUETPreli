# Night Watch — Project Context

Real-time fraud rule engine for **Byte City AI Hackathon (RUET CSE Fest 2K27 — Mission 01)**.

## Spec Reference Docs

- [`docs/spec/01_api_and_schemas.md`](docs/spec/01_api_and_schemas.md) — API contract, timing, request/response schemas, error codes (Problem Statement §5–§8)
- [`docs/spec/02_bank_mechanics.md`](docs/spec/02_bank_mechanics.md) — 7-step decision pipeline, balances, holds & capacity, verdicts, freeze, scoring (Problem Statement §10–§11)
- [`docs/spec/03_rule_language.md`](docs/spec/03_rule_language.md) — AST structure, operators, strict typing, missing-fact semantics, how the desk speaks, `422` handling (Rule Language §1.1–§1.8)
- [`docs/spec/04_keyword_table.md`](docs/spec/04_keyword_table.md) — Complete verbatim keyword table: event types, event fields, built-in facts, all 39 `f.*` feature rows (49 concrete features), outcome words (Rule Language §2)
- [`tests/fixtures/Night_Watch_Night_0.json`](tests/fixtures/Night_Watch_Night_0.json) — Practice night (`P-03`) with exact expected responses
- Raw PDFs archived in `docs/raw/`

---

## Core Architecture

- **Single-process async HTTP server** exposing two endpoints only:
  - `GET /health` → `200 {"status":"ok"}` (readiness window: up to 90 s).
  - `POST /decide` → synchronous JSON decision for every event type (`type` dispatches behavior).
- **In-memory per-`session_id` state (no DB)**:
  - Complete isolation between sessions (multiple concurrent nights).
  - Each session holds: config & opening accounts, live balances, frozen accounts, open holds, per-Dhaka-hour hold capacity counters, confirmed-fraud counterparties, compiled live ruleset, full processed event history (for mid-night `RULES_UPDATE` feature lookback), and stored `(payload, response)` map by `seq`.
- **1500 ms Out-of-Order (OOO) Sequencer**:
  - Serializes per-session execution strictly in `seq = 1 ... N` order (`SESSION_START` is `seq = 1`, `SESSION_END` is `seq = N`).
  - Buffers ahead-of-turn events (`seq > next_seq`) and waits up to `config.gap_timeout_ms` (`1500 ms`) for missing slots before advancing past a permanently dropped `seq`.
  - Duplicate `seq` with identical payload replays the exact stored first response (even after `RULES_UPDATE`); different payload → `409 PAYLOAD_MISMATCH`; arrival after slot given up → `409 STALE_SEQ`.
- **Deterministic Rule Evaluator**:
  - Runs the 7-step decision pipeline for money events (`SALARY_CREDIT`/`REMITTANCE_IN` → frozen check → funds check → rule engine → hold capacity → freeze → apply & store).
  - Evaluates enabled rules sorted by `(priority ASC, id ASC code-point order)` with `stop` short-circuiting, strict JSON typing, and exact missing-fact semantics.
  - Emits `facts` containing only built-in facts and `f.*` features referenced by enabled rules of the live ruleset (`null` when missing; never `event.*` or disabled rules' facts).
- **English-to-AST Rule Compiler**:
  - Compiles natural-English `rule.text` on `SESSION_START` and `RULES_UPDATE` into the exact AST (`when`, `then`, `stop`) using the desk conventions (§1.7) and verbatim keyword table (§2).
  - Compilation happens within the 8 s per-request timeout; if compilation fails, returns `422 {"error":"COMPILATION_FAILED"}` without corrupting session/previous ruleset state.

---

## Non-Negotiable Invariants

1. **8-second hard timeout**: Every `POST /decide` request — including OOO-buffered events and rule compilation — MUST respond within 8 s.
2. **Strict JSON typing**: JSON has strings, numbers (arbitrary-precision integers, may exceed 32-bit), and booleans; booleans are **never** numbers (`true != 1`). Type mismatches and missing/`null` facts always evaluate leaf operators to `false` (including `neq` and `not_in`), except `is_missing` which returns `true`.
3. **`400` does NOT consume `seq`**: Any invalid request (`MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`) mutates no state, is not stored, and leaves its `seq` slot open.
4. **`422` DOES consume `seq`**: `COMPILATION_FAILED` (only on `SESSION_START` / `RULES_UPDATE`) takes its `seq` turn and is replayed on duplicate delivery. After a failed `SESSION_START`, the session exists with config/accounts and empty rules (falling back to `default`); after a failed `RULES_UPDATE`, the previous ruleset stays active.
5. **Ignore unknown request fields**: Extra fields not listed in the schema may appear on any event and must be silently ignored (never rejected).
6. **Ignore `received_at`**: Never use `received_at` for ordering, time windows, or any rule/pipeline logic — always use `ts` (whole seconds, `+06:00` Dhaka time) and `seq`.
7. **Never add custom fraud heuristics**: Enforce the compiled rule text *literally*, even when a rule looks counterintuitive or misses fraud. Adding extra fraud checks makes answers wrong.
8. **History & feature fidelity**: History records every valid, non-duplicate processed event in `seq` order regardless of decision (even declined/held). Only compute features defined in the keyword table; anything undefined is a missing fact.

---

## Milestones Checklist

- [ ] **Milestone 0 — Skeleton & Night 0 Harness**: Minimal async HTTP server (`GET /health`, `POST /decide`), project packaging, and automated replay harness for `tests/fixtures/Night_Watch_Night_0.json`.
- [ ] **Milestone 1 — Validation**: Strict request envelope, event-type, field, block, and account validation covering all `400` error codes without consuming `seq`.
- [ ] **Milestone 2 — Sequencer & Idempotency**: Per-session `seq` ordering, `1500 ms` gap-timeout advancement, duplicate exact replay, `409 PAYLOAD_MISMATCH`, and `409 STALE_SEQ`.
- [ ] **Milestone 3 — Ledger & Pipeline**: All 7 pipeline steps, available balances, `INTERNAL` transfers, per-Dhaka-hour hold capacity, `ANALYST_VERDICT` (`FRAUD`/`LEGIT` + `confirmed_fraud`), and permanent `FREEZE`.
- [ ] **Milestone 4 — Facts & Feature Store**: All 8 built-in facts and all 39 `f.*` feature definitions (49 concrete windows) over full night history, plus exact `facts` response echoing.
- [ ] **Milestone 5 — AST Evaluator**: Complete rule AST evaluator (`all`/`any`/`not`, all 10 operators, strict typing, Unicode NFC + case-folding `contains_any`, priority/id sorting, `stop`, multi-rule aggregation).
- [ ] **Milestone 6 — English Rule Compiler**: Accurate, fast English-to-AST compiler covering all §1.7 wording conventions, §2 keywords, unknown-keyword missing-fact handling, and `422` fallback semantics.
- [ ] **Milestone 7 — Stress Tests & Deploy**: Concurrency/rush-hour tests (~30 concurrent bursts, multi-session isolation, OOO + drops + late copies), latency profiling (<8 s), and public HTTPS deployment for the 48-hour evaluation window.
