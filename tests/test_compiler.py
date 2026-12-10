"""Unit and integration tests for Milestone 6: English-to-AST Rule Compiler."""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

import src.compiler as compiler
import src.pipeline as pipeline
from src.compiler import (
    CompilationError,
    build_system_instruction,
    clear_rule_cache,
    compile_ruleset,
    get_configured_models,
    get_rule_cache,
    sanitize_compiled_rule,
    sanitize_condition,
)
from src.main import app, reset_sessions, session_store

FIXTURE_NIGHT_0 = Path(__file__).resolve().parent / "fixtures" / "Night_Watch_Night_0.json"

TS_1 = "2026-12-10T22:30:00+06:00"
TS_2 = "2026-12-10T23:10:00+06:00"
TS_3 = "2026-12-10T23:20:00+06:00"


class FakeRateLimitError(Exception):
    def __init__(self, message: str = "429 RESOURCE_EXHAUSTED", code: int = 429) -> None:
        super().__init__(message)
        self.code = code
        self.status = "RESOURCE_EXHAUSTED"


class FakeAsyncModels:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

    async def generate_content(
        self,
        *,
        model: str,
        contents: Any,
        config: Any = None,
    ) -> Any:
        self.calls.append({"model": model, "contents": contents, "config": config})
        result = self._handler(model=model, contents=contents, config=config)
        if asyncio.iscoroutine(result):
            return await result
        return result


class FakeGenAIClient:
    def __init__(self, handler: Any) -> None:
        self.models = FakeAsyncModels(handler)
        self.aio = SimpleNamespace(models=self.models)


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch: pytest.MonkeyPatch) -> None:
    reset_sessions()
    clear_rule_cache()
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODELS", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)


@pytest.fixture()
def client() -> TestClient:
    return TestClient(app)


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
    session_id: str = "S-COMP",
    seq: int = 1,
    rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "SESSION_START",
        "ts": TS_1,
        "received_at": TS_1,
        "config": {
            "night_start": "2026-12-10T22:30:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [
                {"account_id": "A-101", "customer_id": "C-101", "balance": 100000},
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
    session_id: str = "S-COMP",
    seq: int = 2,
    amount: int = 20000,
    ts: str = TS_2,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": ts,
        "customer": make_customer("C-101"),
        "account_id": "A-101",
        "amount": amount,
        "rail": "NPSB",
        "device_id": "D-01",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": "X-999",
            "bank": "Eastern Bank",
            "name": "Payee",
            "first_seen": None,
        },
        "memo": "test",
    }


# ---------------------------------------------------------------------------
# 1. System prompt & configuration
# ---------------------------------------------------------------------------


def test_system_instruction_embeds_full_spec_documents() -> None:
    prompt = build_system_instruction()
    assert "R-ATO-02" in prompt
    assert "R-ATO-03" in prompt
    assert "f.mins_since_sim_swap" in prompt
    assert "f.out_sum_30m_inc" in prompt
    assert "f.senders_to_cp_60m" in prompt
    assert "f.small_card_10m" in prompt
    assert "NEVER SUBSTITUTE APPROXIMATE KEYWORDS" in prompt
    assert "PRESERVE EXACT JSON TYPES" in prompt


def test_get_configured_models_default_and_override(monkeypatch: pytest.MonkeyPatch) -> None:
    assert get_configured_models() == [
        "gemini-3.5-flash-lite",
        "gemini-3.8-flash",
        "gemini-3.1-flash-lite",
    ]
    monkeypatch.setenv("GEMINI_MODELS", " model-a , model-b , , model-c ")
    assert get_configured_models() == ["model-a", "model-b", "model-c"]


# ---------------------------------------------------------------------------
# 2. Rule-text caching across sessions & partial RULES_UPDATE batching
# ---------------------------------------------------------------------------


def test_rule_cache_reuses_templates_across_sessions_and_batches_uncached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    seen_batches: list[list[dict[str, str]]] = []

    text_a = "If the amount is 50000 Taka or more, decline it as an account takeover, freeze the account, and don't check any further rules."
    text_b = "If the customer is elderly, hold it for the analysts as a social engineering scam, and keep checking the rest."

    ast_by_text = {
        text_a: {
            "when": {"fact": "event.amount", "op": "gte", "value": 50000},
            "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
            "stop": True,
        },
        text_b: {
            "when": {"fact": "event.customer.segment", "op": "eq", "value": "ELDERLY"},
            "then": {"decision": "HOLD", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": False},
            "stop": False,
        },
    }

    def fake_handler(model: str, contents: str, config: Any) -> Any:
        # Extract JSON array from user prompt
        json_start = contents.index("[")
        batch = json.loads(contents[json_start:])
        seen_batches.append(batch)
        out = [{"id": item["id"], **ast_by_text[item["text"]]} for item in batch]
        return SimpleNamespace(text=json.dumps(out))

    fake_client = FakeGenAIClient(fake_handler)

    async def scenario() -> None:
        # Session 1 compiles text_a (1 uncached rule)
        rs1 = {
            "version": "R-1",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{"id": "R-01", "priority": 10, "enabled": True, "text": text_a}],
        }
        compiled1 = await compile_ruleset(rs1, client=fake_client)
        assert len(fake_client.models.calls) == 1
        assert len(seen_batches[0]) == 1
        assert compiled1["rules"][0]["id"] == "R-01"
        assert compiled1["rules"][0]["priority"] == 10
        assert compiled1["rules"][0]["enabled"] is True
        assert compiled1["rules"][0]["then"]["freeze"] is True

        # Session 2 reuses text_a with DIFFERENT id/priority/enabled + adds new text_b
        rs2 = {
            "version": "R-2",
            "default": {"decision": "HOLD", "reason": "NONE"},
            "rules": [
                {"id": "R-99", "priority": 5, "enabled": False, "text": text_a},
                {"id": "R-100", "priority": 20, "enabled": True, "text": text_b},
            ],
        }
        compiled2 = await compile_ruleset(rs2, client=fake_client)
        # Only text_b should have been sent to Gemini!
        assert len(fake_client.models.calls) == 2
        assert len(seen_batches[1]) == 1
        assert seen_batches[1][0]["id"] == "R-100"
        assert seen_batches[1][0]["text"] == text_b

        assert compiled2["rules"][0]["id"] == "R-99"
        assert compiled2["rules"][0]["priority"] == 5
        assert compiled2["rules"][0]["enabled"] is False
        assert compiled2["rules"][0]["when"] == ast_by_text[text_a]["when"]
        assert compiled2["rules"][1]["id"] == "R-100"
        assert compiled2["rules"][1]["priority"] == 20
        assert compiled2["rules"][1]["enabled"] is True
        assert compiled2["rules"][1]["when"] == ast_by_text[text_b]["when"]

        # Session 3 has both text_a and text_b -> ZERO Gemini calls!
        rs3 = {
            "version": "R-3",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {"id": "X-1", "priority": 1, "enabled": True, "text": text_b},
                {"id": "X-2", "priority": 2, "enabled": True, "text": text_a},
            ],
        }
        compiled3 = await compile_ruleset(rs3, client=fake_client)
        assert len(fake_client.models.calls) == 2
        assert [r["id"] for r in compiled3["rules"]] == ["X-1", "X-2"]
        assert text_a in get_rule_cache() and text_b in get_rule_cache()

    asyncio.run(scenario())


def test_empty_ruleset_skips_gemini_even_without_api_key() -> None:
    async def scenario() -> None:
        rs = {
            "version": "R-EMPTY",
            "default": {"decision": "HOLD", "reason": "NONE"},
            "rules": [],
        }
        compiled = await compile_ruleset(rs)
        assert compiled == rs

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 3. 429 Model Fallback, Non-429 Errors, Timeout, Missing API Key
# ---------------------------------------------------------------------------


def test_429_rate_limit_fallback_tries_models_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("GEMINI_MODELS", "m-first,m-second,m-third")

    attempted_models: list[str] = []

    def fake_handler(model: str, contents: str, config: Any) -> Any:
        attempted_models.append(model)
        if model in ("m-first", "m-second"):
            raise FakeRateLimitError(f"429 RESOURCE_EXHAUSTED on {model}")
        return SimpleNamespace(
            text=json.dumps(
                [
                    {
                        "id": "R-1",
                        "when": {"fact": "event.amount", "op": "gt", "value": 1000},
                        "then": {"decision": "HOLD", "reason": "NONE", "freeze": False},
                        "stop": False,
                    }
                ]
            )
        )

    fake_client = FakeGenAIClient(fake_handler)
    rs = {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R-1", "priority": 10, "enabled": True, "text": "Amount > 1000"}],
    }
    compiled = asyncio.run(compile_ruleset(rs, client=fake_client))
    assert attempted_models == ["m-first", "m-second", "m-third"]
    assert compiled["rules"][0]["when"] == {"fact": "event.amount", "op": "gt", "value": 1000}


def test_429_all_models_exhausted_raises_compilation_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("GEMINI_MODELS", "m1,m2")

    def always_429(model: str, contents: str, config: Any) -> Any:
        raise FakeRateLimitError("429 RESOURCE_EXHAUSTED")

    fake_client = FakeGenAIClient(always_429)
    rs = {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R-1", "priority": 10, "enabled": True, "text": "Some rule"}],
    }
    with pytest.raises(CompilationError, match="rate limits"):
        asyncio.run(compile_ruleset(rs, client=fake_client))
    assert [c["model"] for c in fake_client.models.calls] == ["m1", "m2"]


def test_non_429_error_fails_immediately_without_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("GEMINI_MODELS", "m1,m2")

    def boom(model: str, contents: str, config: Any) -> Any:
        raise RuntimeError("500 INTERNAL")

    fake_client = FakeGenAIClient(boom)
    rs = {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R-1", "priority": 10, "enabled": True, "text": "Some rule"}],
    }
    with pytest.raises(CompilationError, match="Gemini API error"):
        asyncio.run(compile_ruleset(rs, client=fake_client))
    assert len(fake_client.models.calls) == 1


def test_timeout_raises_compilation_error_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")

    async def slow_handler(model: str, contents: str, config: Any) -> Any:
        await asyncio.sleep(1.0)
        return SimpleNamespace(text="[]")

    fake_client = FakeGenAIClient(slow_handler)
    rs = {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R-1", "priority": 10, "enabled": True, "text": "Slow rule"}],
    }
    with pytest.raises(CompilationError, match="timed out"):
        asyncio.run(compile_ruleset(rs, timeout_seconds=0.05, client=fake_client))


def test_missing_api_key_raises_compilation_error() -> None:
    rs = {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R-1", "priority": 10, "enabled": True, "text": "Needs key"}],
    }
    with pytest.raises(CompilationError, match="GEMINI_API_KEY"):
        asyncio.run(compile_ruleset(rs))


# ---------------------------------------------------------------------------
# 4. Post-Compilation AST Sanitizer
# ---------------------------------------------------------------------------


def test_sanitizer_forces_freeze_false_unless_decline() -> None:
    hold_rule = sanitize_compiled_rule(
        {
            "id": "R-HOLD",
            "when": {"fact": "event.amount", "op": "gte", "value": 1000},
            "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
            "stop": False,
        }
    )
    assert hold_rule["then"]["freeze"] is False

    approve_rule = sanitize_compiled_rule(
        {
            "id": "R-APP",
            "when": {"all": []},
            "then": {"decision": "APPROVE", "reason": "NONE", "freeze": True},
            "stop": True,
        }
    )
    assert approve_rule["then"]["freeze"] is False

    decline_rule = sanitize_compiled_rule(
        {
            "id": "R-DEC",
            "when": {"not": {"fact": "event.memo", "op": "is_missing"}},
            "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": True},
            "stop": True,
        }
    )
    assert decline_rule["then"]["freeze"] is True
    assert decline_rule["when"] == {"not": {"fact": "event.memo", "op": "is_missing", "value": None}}

    # Omitted freeze defaults to False
    omitted_freeze = sanitize_compiled_rule(
        {
            "id": "R-OMIT",
            "when": {"any": []},
            "then": {"decision": "HOLD", "reason": "CARD_TESTING"},
            "stop": False,
        }
    )
    assert omitted_freeze["then"]["freeze"] is False


def test_sanitizer_preserves_unlisted_keywords_and_strict_types() -> None:
    cond = sanitize_condition(
        {
            "all": [
                {"fact": "f.failed_logins_10m", "op": "gte", "value": 2},
                {"fact": "counterparty.is_new", "op": "eq", "value": 1},
                {"fact": "event.amount", "op": "eq", "value": "7000"},
                {"fact": "event.memo", "op": "contains_any", "value": ["টাকা", "urgent"]},
                {"fact": "event.merchant.country", "op": "not_in", "value": ["BD"]},
            ]
        }
    )
    assert cond["all"][0]["fact"] == "f.failed_logins_10m"
    assert cond["all"][1]["value"] == 1 and type(cond["all"][1]["value"]) is int
    assert cond["all"][2]["value"] == "7000" and type(cond["all"][2]["value"]) is str


@pytest.mark.parametrize(
    "bad_rule",
    [
        # Invalid operator
        {
            "id": "R-1",
            "when": {"fact": "event.amount", "op": "between", "value": 10},
            "then": {"decision": "HOLD", "reason": "NONE", "freeze": False},
            "stop": False,
        },
        # Invalid decision
        {
            "id": "R-1",
            "when": {"all": []},
            "then": {"decision": "BLOCK", "reason": "NONE", "freeze": False},
            "stop": False,
        },
        # Invalid reason (system code not allowed in rules)
        {
            "id": "R-1",
            "when": {"all": []},
            "then": {"decision": "DECLINE", "reason": "ACCOUNT_FROZEN", "freeze": False},
            "stop": False,
        },
        # Non-bool stop
        {
            "id": "R-1",
            "when": {"all": []},
            "then": {"decision": "HOLD", "reason": "NONE", "freeze": False},
            "stop": "yes",
        },
        # contains_any with non-string element
        {
            "id": "R-1",
            "when": {"fact": "event.memo", "op": "contains_any", "value": [123]},
            "then": {"decision": "HOLD", "reason": "NONE", "freeze": False},
            "stop": False,
        },
        # in with non-list value
        {
            "id": "R-1",
            "when": {"fact": "event.rail", "op": "in", "value": "NPSB"},
            "then": {"decision": "HOLD", "reason": "NONE", "freeze": False},
            "stop": False,
        },
        # Ambiguous condition node
        {
            "id": "R-1",
            "when": {"all": [], "any": []},
            "then": {"decision": "HOLD", "reason": "NONE", "freeze": False},
            "stop": False,
        },
        # Float value rejected (all numbers must be integers)
        {
            "id": "R-1",
            "when": {"fact": "event.amount", "op": "gte", "value": 100.5},
            "then": {"decision": "HOLD", "reason": "NONE", "freeze": False},
            "stop": False,
        },
    ],
)
def test_sanitizer_rejects_malformed_ast(bad_rule: dict[str, Any]) -> None:
    with pytest.raises(CompilationError):
        sanitize_compiled_rule(bad_rule)


def test_markdown_fenced_json_response_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    payload = [
        {
            "id": "R-FENCE",
            "when": {"fact": "event.amount", "op": "gte", "value": 100},
            "then": {"decision": "HOLD", "reason": "NONE", "freeze": False},
            "stop": False,
        }
    ]
    fake_client = FakeGenAIClient(
        lambda model, contents, config: SimpleNamespace(
            text=f"```json\n{json.dumps(payload)}\n```"
        )
    )
    rs = {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R-FENCE", "priority": 1, "enabled": True, "text": "Fenced rule"}],
    }
    compiled = asyncio.run(compile_ruleset(rs, client=fake_client))
    assert compiled["rules"][0]["id"] == "R-FENCE"


# ---------------------------------------------------------------------------
# 5. HTTP 422 COMPILATION_FAILED semantics (§1.8) + Sequencer Idempotency
# ---------------------------------------------------------------------------


def test_422_on_session_start_consumes_seq_replays_422_and_uses_default_only(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    compile_calls = 0

    async def failing_compile(raw_rules: dict[str, Any]) -> dict[str, Any]:
        nonlocal compile_calls
        compile_calls += 1
        raise CompilationError("LLM failure")

    monkeypatch.setattr(pipeline, "compile_ruleset", failing_compile)

    start_evt = make_session_start(
        "S-422-START",
        seq=1,
        rules={
            "version": "R-FAIL",
            "default": {"decision": "HOLD", "reason": "NONE"},
            "rules": [
                {"id": "R-BAD", "priority": 10, "enabled": True, "text": "Bad rule"},
            ],
        },
    )

    resp1 = client.post("/decide", json=start_evt)
    assert resp1.status_code == 422
    assert resp1.json() == {"error": "COMPILATION_FAILED"}
    assert compile_calls == 1

    # Sequencer recorded 422 in session.processed[1] and advanced next_seq to 2
    session = session_store.get("S-422-START")
    assert session is not None
    assert 1 in session.processed
    assert session.processed[1][1] == 422
    assert session.processed[1][2] == {"error": "COMPILATION_FAILED"}
    assert session.next_seq == 2
    assert session.active_rules == {
        "version": "R-FAIL",
        "default": {"decision": "HOLD", "reason": "NONE"},
        "rules": [],
    }

    # Exact duplicate replays 422 WITHOUT invoking compiler again
    resp_dup = client.post("/decide", json=copy.deepcopy(start_evt))
    assert resp_dup.status_code == 422
    assert resp_dup.json() == {"error": "COMPILATION_FAILED"}
    assert compile_calls == 1

    # Different payload at seq=1 gets 409 PAYLOAD_MISMATCH
    conflict = copy.deepcopy(start_evt)
    conflict["config"]["hold_capacity_per_hour"] = 99
    resp_conflict = client.post("/decide", json=conflict)
    assert resp_conflict.status_code == 409
    assert resp_conflict.json() == {"error": "PAYLOAD_MISMATCH"}

    # Subsequent event (seq=2) proceeds and gets default decision (HOLD, NONE) with zero rules
    tx_resp = client.post("/decide", json=make_transfer("S-422-START", seq=2, amount=10000))
    assert tx_resp.status_code == 200
    body = tx_resp.json()
    assert body["decision"] == "HOLD"
    assert body["reason_codes"] == ["NONE"]
    assert body["matched_rules"] == []
    assert body["facts"] == {}
    assert body["balance_after"] == 90000


def test_422_on_rules_update_consumes_seq_replays_422_and_preserves_prior_ruleset(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    compile_calls = 0

    initial_compiled = {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-INIT",
                "priority": 10,
                "enabled": True,
                "when": {"fact": "event.amount", "op": "gte", "value": 15000},
                "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
                "stop": True,
            }
        ],
    }

    async def compile_first_fail_second(raw_rules: dict[str, Any]) -> dict[str, Any]:
        nonlocal compile_calls
        compile_calls += 1
        if raw_rules.get("version") == "R-1":
            return copy.deepcopy(initial_compiled)
        raise CompilationError("R-2 compilation failed")

    monkeypatch.setattr(pipeline, "compile_ruleset", compile_first_fail_second)

    start_evt = make_session_start(
        "S-422-UPD",
        seq=1,
        rules={
            "version": "R-1",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{"id": "R-INIT", "priority": 10, "enabled": True, "text": "Amount >= 15000"}],
        },
    )
    assert client.post("/decide", json=start_evt).status_code == 200
    assert compile_calls == 1

    # seq=2 RULES_UPDATE fails compilation -> 422
    upd_evt = {
        "session_id": "S-422-UPD",
        "seq": 2,
        "type": "RULES_UPDATE",
        "ts": TS_2,
        "received_at": TS_2,
        "rules": {
            "version": "R-2",
            "default": {"decision": "HOLD", "reason": "NONE"},
            "rules": [{"id": "R-NEW", "priority": 5, "enabled": True, "text": "Uncompilable"}],
        },
    }
    resp_upd = client.post("/decide", json=upd_evt)
    assert resp_upd.status_code == 422
    assert resp_upd.json() == {"error": "COMPILATION_FAILED"}
    assert compile_calls == 2

    # Sequencer consumed seq=2 and recorded 422; duplicate replays 422 without recompiling
    session = session_store.get("S-422-UPD")
    assert session is not None
    assert session.next_seq == 3
    assert session.processed[2][1] == 422
    assert session.active_rules == initial_compiled

    resp_upd_dup = client.post("/decide", json=copy.deepcopy(upd_evt))
    assert resp_upd_dup.status_code == 422
    assert resp_upd_dup.json() == {"error": "COMPILATION_FAILED"}
    assert compile_calls == 2

    # seq=3 transfer still evaluates R-1 (R-INIT declines >= 15000)
    tx_resp = client.post("/decide", json=make_transfer("S-422-UPD", seq=3, amount=20000, ts=TS_3))
    assert tx_resp.status_code == 200
    body = tx_resp.json()
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["ACCOUNT_TAKEOVER"]
    assert body["matched_rules"] == ["R-INIT"]
    assert body["balance_after"] == 100000


def test_night_0_end_to_end_with_mocked_gemini_client(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify full POST /decide pipeline with mocked Gemini responses matches Night 0 7/7."""
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    fixture = json.loads(FIXTURE_NIGHT_0.read_text(encoding="utf-8"))

    r_ato_02_ast = {
        "when": {
            "all": [
                {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                {"fact": "counterparty.is_new", "op": "eq", "value": True},
                {
                    "any": [
                        {"fact": "event.amount", "op": "gte", "value": 50000},
                        {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                    ]
                },
            ]
        },
        "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
        "stop": True,
    }
    r_ato_03_ast = {
        "when": {
            "all": [
                {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
                {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
            ]
        },
        "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
        "stop": False,
    }

    def fake_handler(model: str, contents: str, config: Any) -> Any:
        batch = json.loads(contents[contents.index("[") :])
        out = []
        for item in batch:
            if item["id"] == "R-ATO-02":
                out.append({"id": item["id"], **r_ato_02_ast})
            elif item["id"] == "R-ATO-03":
                out.append({"id": item["id"], **r_ato_03_ast})
            else:
                raise AssertionError(f"Unexpected rule id: {item['id']}")
        return SimpleNamespace(text=json.dumps(out))

    fake_client = FakeGenAIClient(fake_handler)
    monkeypatch.setattr(compiler, "_create_client", lambda api_key: fake_client)

    for delivery in fixture["deliveries"]:
        resp = client.post("/decide", json=delivery["event"])
        assert resp.status_code == delivery["status"]
        actual = resp.json()
        expected = delivery["body"]
        for key, exp_val in expected.items():
            if key == "explanation":
                assert isinstance(actual["explanation"], str) and actual["explanation"]
                continue
            assert actual[key] == exp_val, f"seq={delivery['event']['seq']} field={key}"


# ---------------------------------------------------------------------------
# 6. OpenAI Primary + Gemini Fallback
# ---------------------------------------------------------------------------


class FakeOpenAICompletions:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

    async def create(
        self,
        *,
        model: str,
        temperature: float,
        response_format: dict[str, Any],
        messages: list[dict[str, str]],
    ) -> Any:
        self.calls.append(
            {
                "model": model,
                "temperature": temperature,
                "response_format": response_format,
                "messages": messages,
            }
        )
        res = self._handler(
            model=model,
            temperature=temperature,
            response_format=response_format,
            messages=messages,
        )
        if asyncio.iscoroutine(res):
            return await res
        return res


class FakeAsyncOpenAIClient:
    def __init__(self, handler: Any) -> None:
        self.completions = FakeOpenAICompletions(handler)
        self.chat = SimpleNamespace(completions=self.completions)


def test_openai_primary_compiles_without_calling_gemini(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-openai")
    monkeypatch.setenv("OPENAI_MODEL", "gpt-4o-mini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")

    def openai_handler(
        model: str,
        temperature: float,
        response_format: dict[str, Any],
        messages: list[dict[str, str]],
    ) -> Any:
        assert model == "gpt-4o-mini"
        assert temperature == 0
        assert response_format == {"type": "json_object"}
        user_msg = messages[-1]["content"]
        batch = json.loads(user_msg.split("\n\n", 1)[1])
        payload = {
            "rules": [
                {
                    "id": item["id"],
                    "when": {"fact": "event.amount", "op": "gte", "value": 50000},
                    "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
                    "stop": True,
                }
                for item in batch
            ]
        }
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload)))]
        )

    fake_openai = FakeAsyncOpenAIClient(openai_handler)
    monkeypatch.setattr(compiler, "_create_openai_client", lambda api_key: fake_openai)

    def trap_gemini(model: str, contents: str, config: Any) -> Any:
        raise AssertionError("Gemini must NOT be called when OpenAI primary succeeds")

    fake_gemini = FakeGenAIClient(trap_gemini)

    rs = {
        "version": "R-OAI",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-OAI-1",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is 50000 Taka or more, decline it as an account takeover, freeze the account, and don't check any further rules.",
            }
        ],
    }

    compiled = asyncio.run(compile_ruleset(rs, client=fake_gemini))
    assert len(fake_openai.completions.calls) == 1
    assert len(fake_gemini.models.calls) == 0
    assert compiled["rules"][0]["id"] == "R-OAI-1"
    assert compiled["rules"][0]["when"] == {"fact": "event.amount", "op": "gte", "value": 50000}
    assert compiled["rules"][0]["then"]["freeze"] is True


def test_openai_error_and_timeout_fall_back_to_gemini(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-openai")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")

    mode = "error"

    async def flaky_openai(
        model: str,
        temperature: float,
        response_format: dict[str, Any],
        messages: list[dict[str, str]],
    ) -> Any:
        if mode == "error":
            raise RuntimeError("OpenAI 503 overloaded")
        if mode == "timeout":
            await asyncio.sleep(5.0)
        # mode == "bad_ast"
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=json.dumps(
                            {
                                "rules": [
                                    {
                                        "id": "R-BAD-AST",
                                        "when": {"fact": "event.amount", "op": "invalid_op", "value": 1},
                                        "then": {"decision": "HOLD", "reason": "NONE", "freeze": False},
                                        "stop": False,
                                    }
                                ]
                            }
                        )
                    )
                )
            ]
        )

    fake_openai = FakeAsyncOpenAIClient(flaky_openai)
    monkeypatch.setattr(compiler, "_create_openai_client", lambda api_key: fake_openai)

    def gemini_fallback(model: str, contents: str, config: Any) -> Any:
        batch = json.loads(contents[contents.index("[") :])
        return SimpleNamespace(
            text=json.dumps(
                [
                    {
                        "id": item["id"],
                        "when": {"fact": "event.amount", "op": "gt", "value": 1000},
                        "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
                        "stop": False,
                    }
                    for item in batch
                ]
            )
        )

    fake_gemini = FakeGenAIClient(gemini_fallback)

    # (a) OpenAI exception falls back to Gemini
    rs_err = {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R-ERR", "priority": 10, "enabled": True, "text": "Fallback on error"}],
    }
    compiled_err = asyncio.run(compile_ruleset(rs_err, client=fake_gemini))
    assert compiled_err["rules"][0]["id"] == "R-ERR"
    assert compiled_err["rules"][0]["then"]["decision"] == "HOLD"
    assert len(fake_openai.completions.calls) == 1
    assert len(fake_gemini.models.calls) == 1

    # (b) OpenAI AST sanitization failure falls back to Gemini
    mode = "bad_ast"
    rs_ast = {
        "version": "R-2",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R-BAD-AST", "priority": 10, "enabled": True, "text": "Fallback on bad AST"}],
    }
    compiled_ast = asyncio.run(compile_ruleset(rs_ast, client=fake_gemini))
    assert compiled_ast["rules"][0]["id"] == "R-BAD-AST"
    assert len(fake_openai.completions.calls) == 2
    assert len(fake_gemini.models.calls) == 2

    # (c) OpenAI timeout falls back to Gemini within remaining deadline
    mode = "timeout"
    monkeypatch.setattr(compiler, "DEFAULT_OPENAI_TIMEOUT_SECONDS", 0.05)
    rs_to = {
        "version": "R-3",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R-TO", "priority": 10, "enabled": True, "text": "Fallback on timeout"}],
    }
    compiled_to = asyncio.run(compile_ruleset(rs_to, timeout_seconds=1.0, client=fake_gemini))
    assert compiled_to["rules"][0]["id"] == "R-TO"
    assert len(fake_openai.completions.calls) == 3
    assert len(fake_gemini.models.calls) == 3
