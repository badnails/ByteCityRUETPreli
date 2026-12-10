"""End-to-end stress, concurrency, compiler hardening, and memory eviction tests (Milestone 7)."""

from __future__ import annotations

import asyncio
import copy
import json
import time
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

import src.compiler as compiler
from src.compiler import (
    CompilationError,
    clear_rule_cache,
    compile_ruleset,
    get_rule_cache,
    sanitize_condition,
)
from src.main import app, reset_sessions, session_store
from src.rule_engine import eval_condition, eval_operator
from src.session_store import Session, SessionStore

BASE_TS = "2026-12-10T22:00:00+06:00"


def _ts(hour: int, minute: int, second: int = 0) -> str:
    return f"2026-12-10T{hour:02d}:{minute:02d}:{second:02d}+06:00"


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
        res = self._handler(model=model, contents=contents, config=config)
        if asyncio.iscoroutine(res):
            return await res
        return res


class FakeGenAIClient:
    def __init__(self, handler: Any) -> None:
        self.models = FakeAsyncModels(handler)
        self.aio = SimpleNamespace(models=self.models)


def _extract_batch(contents: str) -> list[dict[str, str]]:
    return json.loads(contents[contents.index("[") :])


def make_customer(
    customer_id: str = "C-1",
    *,
    segment: str = "SALARIED",
    home_geo: str = "Dhaka",
    avg_monthly_out: int = 20000,
) -> dict[str, Any]:
    return {
        "id": customer_id,
        "segment": segment,
        "age_band": "26-35",
        "account_age_days": 400,
        "last_active_days": 1,
        "avg_monthly_out": avg_monthly_out,
        "home_geo": home_geo,
    }


def make_session_start(
    session_id: str,
    *,
    accounts: list[dict[str, Any]] | None = None,
    rules: dict[str, Any] | None = None,
    hold_capacity_per_hour: int = 5,
    gap_timeout_ms: int = 100,
    ts: str = BASE_TS,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": ts,
        "received_at": ts,
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": hold_capacity_per_hour,
            "gap_timeout_ms": gap_timeout_ms,
            "accounts": accounts
            if accounts is not None
            else [{"account_id": "A-1", "customer_id": "C-1", "balance": 200000}],
            "rules": rules
            if rules is not None
            else {
                "version": "R-0",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }


def make_transfer(
    session_id: str,
    seq: int,
    *,
    ts: str,
    account_id: str = "A-1",
    customer_id: str = "C-1",
    amount: int = 1000,
    rail: str = "NPSB",
    counterparty_id: str = "X-100",
    first_seen: str | None = None,
    memo: str | None = "ok",
    geo: str = "Dhaka",
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": ts,
        "customer": make_customer(customer_id),
        "account_id": account_id,
        "amount": amount,
        "rail": rail,
        "device_id": "D-1",
        "geo": geo,
        "counterparty": {
            "account_id": counterparty_id,
            "bank": "Byte City Bank" if rail == "INTERNAL" else "Other Bank",
            "name": f"Payee {counterparty_id}",
            "first_seen": first_seen,
        },
        "memo": memo,
    }


def make_login(
    session_id: str,
    seq: int,
    *,
    ts: str,
    customer_id: str = "C-1",
    success: bool = False,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "LOGIN",
        "ts": ts,
        "received_at": ts,
        "customer": make_customer(customer_id),
        "device_id": "D-1",
        "geo": "Dhaka",
        "success": success,
    }


def make_verdict(
    session_id: str,
    seq: int,
    *,
    ts: str,
    ref_seq: int,
    verdict: str,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "ANALYST_VERDICT",
        "ts": ts,
        "received_at": ts,
        "ref_seq": ref_seq,
        "verdict": verdict,
    }


def make_salary_credit(
    session_id: str,
    seq: int,
    *,
    ts: str,
    account_id: str = "A-1",
    customer_id: str = "C-1",
    amount: int = 50000,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "SALARY_CREDIT",
        "ts": ts,
        "received_at": ts,
        "customer": make_customer(customer_id),
        "account_id": account_id,
        "amount": amount,
        "source": "Employer Ltd",
    }


def make_rules_update(
    session_id: str,
    seq: int,
    *,
    ts: str,
    rules: dict[str, Any],
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "RULES_UPDATE",
        "ts": ts,
        "received_at": ts,
        "rules": rules,
    }


def make_session_end(session_id: str, seq: int, *, ts: str) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "SESSION_END",
        "ts": ts,
        "received_at": ts,
    }


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch: pytest.MonkeyPatch) -> None:
    reset_sessions()
    clear_rule_cache()
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODELS", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)


# ---------------------------------------------------------------------------
# 1. `is_missing` without `"value"` key + empty all/any/in/not_in/contains_any
# ---------------------------------------------------------------------------


def test_is_missing_omitted_value_and_empty_collections_end_to_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Direct sanitizer tests
    assert sanitize_condition({"fact": "event.memo", "op": "is_missing"}) == {
        "fact": "event.memo",
        "op": "is_missing",
        "value": None,
    }
    assert sanitize_condition({"fact": "event.memo", "op": "is_missing", "value": None}) == {
        "fact": "event.memo",
        "op": "is_missing",
        "value": None,
    }
    assert sanitize_condition({"all": []}) == {"all": []}
    assert sanitize_condition({"any": []}) == {"any": []}
    assert sanitize_condition({"fact": "event.rail", "op": "in", "value": []}) == {
        "fact": "event.rail",
        "op": "in",
        "value": [],
    }
    assert sanitize_condition({"fact": "event.rail", "op": "not_in", "value": []}) == {
        "fact": "event.rail",
        "op": "not_in",
        "value": [],
    }
    assert sanitize_condition({"fact": "event.memo", "op": "contains_any", "value": []}) == {
        "fact": "event.memo",
        "op": "contains_any",
        "value": [],
    }

    # Direct eval_operator tests (both omitted value and explicit None)
    assert eval_operator("is_missing", None) is True
    assert eval_operator("is_missing", "present") is False
    assert eval_operator("is_missing", "") is False
    assert eval_operator("is_missing", None, None) is True
    assert eval_operator("in", "NPSB", []) is False
    assert eval_operator("in", None, []) is False
    assert eval_operator("not_in", "NPSB", []) is True
    assert eval_operator("not_in", None, []) is False
    assert eval_operator("contains_any", "hello", []) is False
    assert eval_operator("contains_any", None, []) is False

    # Direct eval_condition with omitted "value" key on is_missing
    session = Session.from_start_event(make_session_start("S-UNIT"))
    tx_no_memo = make_transfer("S-UNIT", 2, ts=_ts(22, 5), memo=None)
    tx_with_memo = make_transfer("S-UNIT", 3, ts=_ts(22, 6), memo="rent")
    assert eval_condition({"fact": "event.memo", "op": "is_missing"}, session, tx_no_memo) is True
    assert eval_condition({"fact": "event.memo", "op": "is_missing"}, session, tx_with_memo) is False
    assert eval_condition({"all": []}, session, tx_no_memo) is True
    assert eval_condition({"any": []}, session, tx_no_memo) is False

    # End-to-end HTTP test via POST /decide with mocked compiler emitting omitted-value is_missing & empties
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    rule_asts = {
        "R-MISS-OMIT": {
            "when": {"fact": "event.memo", "op": "is_missing"},
            "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
            "stop": False,
        },
        "R-EMPTY-ALL": {
            "when": {"all": []},
            "then": {"decision": "HOLD", "reason": "CARD_TESTING", "freeze": False},
            "stop": False,
        },
        "R-EMPTY-ANY": {
            "when": {"any": []},
            "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
            "stop": True,
        },
        "R-EMPTY-IN": {
            "when": {"fact": "event.rail", "op": "in", "value": []},
            "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
            "stop": True,
        },
        "R-EMPTY-NOT-IN": {
            "when": {"fact": "event.rail", "op": "not_in", "value": []},
            "then": {"decision": "HOLD", "reason": "DORMANT_REACTIVATION", "freeze": False},
            "stop": False,
        },
        "R-EMPTY-CONTAINS": {
            "when": {"fact": "event.memo", "op": "contains_any", "value": []},
            "then": {"decision": "DECLINE", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": False},
            "stop": True,
        },
    }

    def fake_handler(model: str, contents: str, config: Any) -> Any:
        batch = _extract_batch(contents)
        return SimpleNamespace(text=json.dumps([{"id": item["id"], **rule_asts[item["id"]]} for item in batch]))

    monkeypatch.setattr(compiler, "_create_client", lambda api_key: FakeGenAIClient(fake_handler))

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            start = make_session_start(
                "S-EDGE",
                rules={
                    "version": "R-EDGE",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [
                        {"id": rid, "priority": idx * 10, "enabled": True, "text": f"Rule text for {rid}"}
                        for idx, rid in enumerate(rule_asts, start=1)
                    ],
                },
            )
            r0 = await client.post("/decide", json=start)
            assert r0.status_code == 200

            # memo=None -> matches R-MISS-OMIT, R-EMPTY-ALL, R-EMPTY-NOT-IN; skips R-EMPTY-ANY/IN/CONTAINS
            r1 = await client.post(
                "/decide", json=make_transfer("S-EDGE", 2, ts=_ts(22, 1), memo=None)
            )
            assert r1.status_code == 200
            b1 = r1.json()
            assert b1["decision"] == "HOLD"
            assert b1["matched_rules"] == ["R-MISS-OMIT", "R-EMPTY-ALL", "R-EMPTY-NOT-IN"]
            assert b1["reason_codes"] == ["MULE_ACTIVITY", "CARD_TESTING", "DORMANT_REACTIVATION"]

            # memo="rent" -> R-MISS-OMIT does NOT match; R-EMPTY-ALL and R-EMPTY-NOT-IN still match
            r2 = await client.post(
                "/decide", json=make_transfer("S-EDGE", 3, ts=_ts(22, 2), memo="rent")
            )
            assert r2.status_code == 200
            b2 = r2.json()
            assert b2["decision"] == "HOLD"
            assert b2["matched_rules"] == ["R-EMPTY-ALL", "R-EMPTY-NOT-IN"]
            assert b2["reason_codes"] == ["CARD_TESTING", "DORMANT_REACTIVATION"]

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 2. In-flight rule coalescing across 10 concurrent sessions + error recovery
# ---------------------------------------------------------------------------


def test_in_flight_rule_coalescing_10_concurrent_sessions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    text_1 = "If the amount is 25000 Taka or more, decline it as an account takeover, and don't check any further rules."
    text_2 = "If the customer is elderly, hold it for the analysts as a social engineering scam, and keep checking the rest."

    asts_by_text = {
        text_1: {
            "when": {"fact": "event.amount", "op": "gte", "value": 25000},
            "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
            "stop": True,
        },
        text_2: {
            "when": {"fact": "event.customer.segment", "op": "eq", "value": "ELDERLY"},
            "then": {"decision": "HOLD", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": False},
            "stop": False,
        },
    }

    async def slow_once_handler(model: str, contents: str, config: Any) -> Any:
        await asyncio.sleep(0.15)
        batch = _extract_batch(contents)
        return SimpleNamespace(
            text=json.dumps([{"id": item["id"], **asts_by_text[item["text"]]} for item in batch])
        )

    fake_client = FakeGenAIClient(slow_once_handler)
    monkeypatch.setattr(compiler, "_create_client", lambda api_key: fake_client)

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            starts = [
                make_session_start(
                    f"S-COAL-{i}",
                    rules={
                        "version": f"R-{i}",
                        "default": {"decision": "APPROVE", "reason": "NONE"},
                        "rules": [
                            {"id": f"R-A-{i}", "priority": 10, "enabled": True, "text": text_1},
                            {"id": f"R-B-{i}", "priority": 20, "enabled": True, "text": text_2},
                        ],
                    },
                )
                for i in range(10)
            ]

            responses = await asyncio.gather(*(client.post("/decide", json=s) for s in starts))
            assert all(r.status_code == 200 for r in responses)
            assert all(r.json()["decision"] == "ACK" for r in responses)

            # Exactly ONE backend LLM call across all 10 simultaneous sessions!
            assert len(fake_client.models.calls) == 1

            # Verify each session retained its own rule IDs and evaluates properly
            tx_resps = await asyncio.gather(
                *(
                    client.post(
                        "/decide",
                        json=make_transfer(f"S-COAL-{i}", 2, ts=_ts(22, 5), amount=30000),
                    )
                    for i in range(10)
                )
            )
            for i, resp in enumerate(tx_resps):
                assert resp.status_code == 200
                body = resp.json()
                assert body["decision"] == "DECLINE"
                assert body["matched_rules"] == [f"R-A-{i}"]

    asyncio.run(scenario())


def test_in_flight_coalescing_error_propagation_and_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    rule_text = "If the amount is more than 5000 Taka, hold it for the analysts as mule activity, and keep checking the rest."
    should_fail = True

    async def flaky_handler(model: str, contents: str, config: Any) -> Any:
        await asyncio.sleep(0.08)
        if should_fail:
            raise RuntimeError("transient 500 error")
        batch = _extract_batch(contents)
        return SimpleNamespace(
            text=json.dumps(
                [
                    {
                        "id": item["id"],
                        "when": {"fact": "event.amount", "op": "gt", "value": 5000},
                        "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
                        "stop": False,
                    }
                    for item in batch
                ]
            )
        )

    fake_client = FakeGenAIClient(flaky_handler)
    monkeypatch.setattr(compiler, "_create_client", lambda api_key: fake_client)

    async def scenario() -> None:
        nonlocal should_fail
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            starts = [
                make_session_start(
                    f"S-FAIL-{i}",
                    rules={
                        "version": "R-1",
                        "default": {"decision": "APPROVE", "reason": "NONE"},
                        "rules": [
                            {"id": "R-1", "priority": 10, "enabled": True, "text": rule_text}
                        ],
                    },
                )
                for i in range(5)
            ]
            resps = await asyncio.gather(*(client.post("/decide", json=s) for s in starts))
            assert all(r.status_code == 422 for r in resps)
            assert all(r.json() == {"error": "COMPILATION_FAILED"} for r in resps)
            assert len(fake_client.models.calls) == 1

            # Subsequent retry via RULES_UPDATE succeeds (in-flight map was cleaned up!)
            should_fail = False
            upd = make_rules_update(
                "S-FAIL-0",
                2,
                ts=_ts(22, 1),
                rules={
                    "version": "R-2",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [{"id": "R-1", "priority": 10, "enabled": True, "text": rule_text}],
                },
            )
            r_ok = await client.post("/decide", json=upd)
            assert r_ok.status_code == 200
            assert len(fake_client.models.calls) == 2

    asyncio.run(scenario())


def test_in_flight_waiter_timeout_does_not_cancel_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    rule_text = "Shared slow rule text."

    async def slow_handler(model: str, contents: str, config: Any) -> Any:
        await asyncio.sleep(0.18)
        batch = _extract_batch(contents)
        return SimpleNamespace(
            text=json.dumps(
                [
                    {
                        "id": item["id"],
                        "when": {"fact": "event.amount", "op": "gte", "value": 5000},
                        "then": {"decision": "HOLD", "reason": "NONE", "freeze": False},
                        "stop": False,
                    }
                    for item in batch
                ]
            )
        )

    fake_client = FakeGenAIClient(slow_handler)
    rs = {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R-1", "priority": 10, "enabled": True, "text": rule_text}],
    }

    async def scenario() -> None:
        owner_task = asyncio.create_task(
            compile_ruleset(rs, timeout_seconds=1.0, client=fake_client)
        )
        await asyncio.sleep(0.01)  # Let owner register in-flight future

        # Waiter times out at 0.04s without cancelling the shared owner future
        with pytest.raises(CompilationError, match="timed out"):
            await compile_ruleset(rs, timeout_seconds=0.04, client=fake_client)

        # Owner still succeeds and caches the rule; only 1 LLM call was made
        compiled = await owner_task
        assert compiled["rules"][0]["id"] == "R-1"
        assert rule_text in get_rule_cache()
        assert len(fake_client.models.calls) == 1

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 3. Parallel chunking (> 4 unique uncached rules) & Zero-API-call fast path
# ---------------------------------------------------------------------------


def test_parallel_chunking_12_uncached_rules_runs_concurrently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    batch_sizes: list[int] = []
    active_calls = 0
    max_concurrent = 0

    async def chunk_handler(model: str, contents: str, config: Any) -> Any:
        nonlocal active_calls, max_concurrent
        active_calls += 1
        max_concurrent = max(max_concurrent, active_calls)
        batch = _extract_batch(contents)
        batch_sizes.append(len(batch))
        try:
            await asyncio.sleep(0.15)
        finally:
            active_calls -= 1
        out = [
            {
                "id": item["id"],
                "when": {"fact": "event.amount", "op": "gte", "value": 1000},
                "then": {"decision": "HOLD", "reason": "NONE", "freeze": False},
                "stop": False,
            }
            for item in batch
        ]
        return SimpleNamespace(text=json.dumps(out))

    fake_client = FakeGenAIClient(chunk_handler)

    rs = {
        "version": "R-BIG-12",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": f"R-{i:02d}",
                "priority": i * 10,
                "enabled": True,
                "text": f"Unique rule #{i}: if amount is at least {i * 1000}, hold it.",
            }
            for i in range(1, 13)
        ],
    }

    async def scenario() -> None:
        t0 = time.monotonic()
        compiled = await compile_ruleset(rs, timeout_seconds=6.5, client=fake_client)
        elapsed = time.monotonic() - t0

        assert len(compiled["rules"]) == 12
        assert [r["id"] for r in compiled["rules"]] == [f"R-{i:02d}" for i in range(1, 13)]
        assert sorted(batch_sizes) == [4, 4, 4]
        assert len(fake_client.models.calls) == 3
        assert max_concurrent == 3
        # 3 concurrent 0.15s calls must complete far faster than sequential 0.45s
        assert elapsed < 0.35

        # Second call hits cache -> 0 additional LLM calls
        compiled2 = await compile_ruleset(rs, timeout_seconds=6.5, client=fake_client)
        assert len(compiled2["rules"]) == 12
        assert len(fake_client.models.calls) == 3

    asyncio.run(scenario())


def test_zero_api_call_fast_path_disabled_and_cached_rules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No GEMINI_API_KEY set AND trap _create_client so any accidental API call fails immediately
    def trap_client(api_key: str) -> Any:
        raise AssertionError("Gemini client must NOT be called on zero-API-call fast path")

    monkeypatch.setattr(compiler, "_create_client", trap_client)

    cached_text = "Pre-cached rule text."
    get_rule_cache()[cached_text] = {
        "when": {"fact": "event.amount", "op": "gte", "value": 9999},
        "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
        "stop": True,
    }

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Empty ruleset -> 0 API calls
            r_empty = await client.post("/decide", json=make_session_start("S-FAST-EMPTY"))
            assert r_empty.status_code == 200
            assert r_empty.json()["decision"] == "ACK"

            # 2. Only disabled rules (even with uncached texts) -> 0 API calls
            t0 = time.monotonic()
            r_dis = await client.post(
                "/decide",
                json=make_session_start(
                    "S-FAST-DIS",
                    rules={
                        "version": "R-DIS",
                        "default": {"decision": "APPROVE", "reason": "NONE"},
                        "rules": [
                            {
                                "id": "R-OFF-1",
                                "priority": 10,
                                "enabled": False,
                                "text": "Uncached disabled rule 1",
                            },
                            {
                                "id": "R-OFF-2",
                                "priority": 20,
                                "enabled": False,
                                "text": "Uncached disabled rule 2",
                            },
                        ],
                    },
                ),
            )
            assert r_dis.status_code == 200
            assert r_dis.json()["decision"] == "ACK"
            assert (time.monotonic() - t0) < 0.5

            # 3. All enabled rules cached (+ an uncached disabled rule) -> 0 API calls
            r_cached = await client.post(
                "/decide",
                json=make_session_start(
                    "S-FAST-CACHE",
                    rules={
                        "version": "R-CACHED",
                        "default": {"decision": "APPROVE", "reason": "NONE"},
                        "rules": [
                            {
                                "id": "R-ON",
                                "priority": 10,
                                "enabled": True,
                                "text": cached_text,
                            },
                            {
                                "id": "R-OFF",
                                "priority": 20,
                                "enabled": False,
                                "text": "Another uncached disabled rule",
                            },
                        ],
                    },
                ),
            )
            assert r_cached.status_code == 200
            assert r_cached.json()["decision"] == "ACK"

            # Verify cached enabled rule works and disabled rule is skipped
            r_tx = await client.post(
                "/decide", json=make_transfer("S-FAST-CACHE", 2, ts=_ts(22, 1), amount=10000)
            )
            assert r_tx.status_code == 200
            assert r_tx.json()["decision"] == "HOLD"
            assert r_tx.json()["matched_rules"] == ["R-ON"]

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 4. 48-hour uptime lazy session eviction
# ---------------------------------------------------------------------------


def test_session_store_lazy_eviction_ended_idle_and_busy_guards() -> None:
    now = [1000.0]
    store = SessionStore(
        ended_ttl_seconds=600.0,
        idle_ttl_seconds=1800.0,
        evict_interval_seconds=60.0,
        clock=lambda: now[0],
    )

    s_ended = store.get_or_create_for_start(make_session_start("S-ENDED"))
    s_idle = store.get_or_create_for_start(make_session_start("S-IDLE"))
    s_active = store.get_or_create_for_start(make_session_start("S-ACTIVE"))
    s_busy = store.get_or_create_for_start(make_session_start("S-BUSY"))

    s_ended.mark_ended()
    s_busy.in_flight_seq = 2  # actively processing

    # 9m 50s later: ended session is STILL within the 10-minute grace window
    now[0] = 1590.0
    assert store.evict_expired() == 0
    assert "S-ENDED" in store
    assert "S-ENDED" in store.session_accounts

    # Touch S-ACTIVE at t=1590
    assert store.get("S-ACTIVE") is s_active

    # 10m 10s after SESSION_END: next SESSION_START lazily evicts S-ENDED
    now[0] = 1610.0
    store.get_or_create_for_start(make_session_start("S-NEW"))
    assert "S-ENDED" not in store
    assert "S-ENDED" not in store.session_accounts
    assert "S-IDLE" in store
    assert "S-ACTIVE" in store
    assert "S-BUSY" in store
    assert "S-NEW" in store

    # 31m 40s after initial creation (t=2900):
    # - S-IDLE idle for 1900s (> 1800s) -> evicted
    # - S-ACTIVE idle for 1310s (<= 1800s) -> kept
    # - S-BUSY idle for 1900s BUT is_busy() -> NEVER evicted
    now[0] = 2900.0
    evicted = store.maybe_evict()
    assert evicted == 1
    assert "S-IDLE" not in store
    assert "S-ACTIVE" in store
    assert "S-BUSY" in store

    # Once S-BUSY finishes, it becomes eligible for eviction
    s_busy.in_flight_seq = None
    assert store.evict_expired() == 1
    assert "S-BUSY" not in store
    assert s_idle is not None


# ---------------------------------------------------------------------------
# 5. Full 10-Concurrent-Nights End-to-End Stress Suite
# ---------------------------------------------------------------------------


def test_ten_concurrent_nights_end_to_end_stress_suite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run 10 concurrent nights simultaneously exercising all core Night Watch mechanics."""
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")

    rule_catalog: dict[str, dict[str, Any]] = {
        "TEXT_HOLD_10K": {
            "when": {"fact": "event.amount", "op": "gte", "value": 10000},
            "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
            "stop": False,
        },
        "TEXT_HOLD_INTERNAL": {
            "when": {"fact": "event.rail", "op": "eq", "value": "INTERNAL"},
            "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
            "stop": False,
        },
        "TEXT_DECLINE_CONFIRMED_FRAUD": {
            "when": {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True},
            "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
            "stop": True,
        },
        "TEXT_FREEZE_50K": {
            "when": {"fact": "event.amount", "op": "gte", "value": 50000},
            "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
            "stop": True,
        },
        "TEXT_RETRO_LOGIN_FAIL": {
            "when": {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
            "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
            "stop": False,
        },
        "TEXT_DECLINE_15K": {
            "when": {"fact": "event.amount", "op": "gte", "value": 15000},
            "then": {"decision": "DECLINE", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": False},
            "stop": True,
        },
    }

    async def fast_mock_compiler(model: str, contents: str, config: Any) -> Any:
        await asyncio.sleep(0.005)
        batch = _extract_batch(contents)
        out = []
        for item in batch:
            text = item["text"]
            if text.startswith("FAIL_COMPILE"):
                raise RuntimeError("simulated compilation failure")
            out.append({"id": item["id"], **rule_catalog[text]})
        return SimpleNamespace(text=json.dumps(out))

    fake_client = FakeGenAIClient(fast_mock_compiler)
    monkeypatch.setattr(compiler, "_create_client", lambda api_key: fake_client)

    async def run_all_ten_nights() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:

            # Night 0 & Night 1: Rush-hour bursts (30 concurrent OOO requests per night)
            async def night_rush_hour(night_idx: int) -> None:
                sid = f"S-RUSH-{night_idx}"
                opening = 100000 + night_idx * 10000
                r0 = await client.post(
                    "/decide",
                    json=make_session_start(
                        sid,
                        accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": opening}],
                        rules={
                            "version": "R-RUSH",
                            "default": {"decision": "APPROVE", "reason": "NONE"},
                            "rules": [
                                {
                                    "id": "R-HOLD-10K",
                                    "priority": 10,
                                    "enabled": True,
                                    "text": "TEXT_HOLD_10K",
                                }
                            ],
                        },
                        hold_capacity_per_hour=100,
                    ),
                )
                assert r0.status_code == 200

                # Fire 30 transfers (seq 2..31) in reversed/shuffled OOO wave with tiny staggers
                seqs = list(range(2, 32))
                order = list(reversed(seqs))

                async def send_one(idx: int, s: int) -> tuple[int, httpx.Response]:
                    await asyncio.sleep((idx % 5) * 0.002)
                    amt = 1000 if s % 2 == 0 else 1500
                    resp = await client.post(
                        "/decide",
                        json=make_transfer(sid, s, ts=_ts(22, 0, s), amount=amt),
                    )
                    return s, resp

                pairs = await asyncio.gather(*(send_one(i, s) for i, s in enumerate(order)))
                by_seq = dict(pairs)
                expected_bal = opening
                for s in seqs:
                    amt = 1000 if s % 2 == 0 else 1500
                    expected_bal -= amt
                    resp = by_seq[s]
                    assert resp.status_code == 200
                    body = resp.json()
                    assert body["decision"] == "APPROVE"
                    assert body["balance_after"] == expected_bal

                r_end = await client.post("/decide", json=make_session_end(sid, 32, ts=_ts(22, 5)))
                assert r_end.status_code == 200

            # Night 2: Dropped seq + STALE_SEQ + PAYLOAD_MISMATCH + duplicate replay
            async def night_dropped_and_conflicts() -> None:
                sid = "S-DROP"
                assert (
                    await client.post("/decide", json=make_session_start(sid, gap_timeout_ms=80))
                ).status_code == 200

                ev2 = make_transfer(sid, 2, ts=_ts(22, 1), amount=5000)
                r2 = await client.post("/decide", json=ev2)
                assert r2.status_code == 200
                first_body = r2.json()
                assert first_body["balance_after"] == 195000

                # Duplicate seq=2 -> exact replay
                r2_dup = await client.post("/decide", json=copy.deepcopy(ev2))
                assert r2_dup.status_code == 200
                assert r2_dup.json() == first_body

                # Conflicting seq=2 -> 409 PAYLOAD_MISMATCH
                ev2_bad = copy.deepcopy(ev2)
                ev2_bad["amount"] = 9999
                r2_bad = await client.post("/decide", json=ev2_bad)
                assert r2_bad.status_code == 409
                assert r2_bad.json() == {"error": "PAYLOAD_MISMATCH"}

                # Drop seq=3; send seq=4 -> waits gap_timeout_ms=80ms then advances past seq=3
                r4 = await client.post(
                    "/decide", json=make_transfer(sid, 4, ts=_ts(22, 3), amount=3000)
                )
                assert r4.status_code == 200
                assert r4.json()["balance_after"] == 192000

                # Late arrival of dropped seq=3 -> 409 STALE_SEQ
                r3_late = await client.post(
                    "/decide", json=make_transfer(sid, 3, ts=_ts(22, 2), amount=1000)
                )
                assert r3_late.status_code == 409
                assert r3_late.json() == {"error": "STALE_SEQ"}

                assert (
                    await client.post("/decide", json=make_session_end(sid, 5, ts=_ts(22, 4)))
                ).status_code == 200

            # Night 3: HOLD_CAPACITY_EXCEEDED + non-refundable capacity + next hour reset
            async def night_hold_capacity() -> None:
                sid = "S-HCAP"
                assert (
                    await client.post(
                        "/decide",
                        json=make_session_start(
                            sid,
                            hold_capacity_per_hour=2,
                            rules={
                                "version": "R-HCAP",
                                "default": {"decision": "APPROVE", "reason": "NONE"},
                                "rules": [
                                    {
                                        "id": "R-H10",
                                        "priority": 10,
                                        "enabled": True,
                                        "text": "TEXT_HOLD_10K",
                                    }
                                ],
                            },
                        ),
                    )
                ).status_code == 200

                # Two holds in hour 22 consume all capacity
                h1 = await client.post(
                    "/decide", json=make_transfer(sid, 2, ts=_ts(22, 5), amount=10000)
                )
                h2 = await client.post(
                    "/decide", json=make_transfer(sid, 3, ts=_ts(22, 10), amount=10000)
                )
                assert h1.json()["decision"] == "HOLD"
                assert h2.json()["decision"] == "HOLD"

                # Resolve hold 1 (FRAUD releases funds, but does NOT restore hour-22 hold capacity!)
                v1 = await client.post(
                    "/decide", json=make_verdict(sid, 4, ts=_ts(22, 12), ref_seq=2, verdict="FRAUD")
                )
                assert v1.status_code == 200

                # 3rd hold in hour 22 overflows -> APPROVE + HOLD_CAPACITY_EXCEEDED + matched_rules kept
                h3 = await client.post(
                    "/decide", json=make_transfer(sid, 5, ts=_ts(22, 20), amount=12000)
                )
                b3 = h3.json()
                assert b3["decision"] == "APPROVE"
                assert b3["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
                assert b3["matched_rules"] == ["R-H10"]
                # Balance: 200000 - 10000(h1) - 10000(h2) + 10000(v1 FRAUD release) - 12000(h3) = 178000
                assert b3["balance_after"] == 178000

                # Next Dhaka hour (23) has fresh capacity -> HOLD succeeds again
                h4 = await client.post(
                    "/decide", json=make_transfer(sid, 6, ts=_ts(23, 1), amount=10000)
                )
                assert h4.json()["decision"] == "HOLD"
                assert h4.json()["balance_after"] == 168000

                assert (
                    await client.post("/decide", json=make_session_end(sid, 7, ts=_ts(23, 5)))
                ).status_code == 200

            # Night 4: INTERNAL transfer holds + ANALYST_VERDICT (LEGIT & FRAUD + confirmed_fraud)
            async def night_internal_holds_and_verdicts() -> None:
                sid = "S-INT"
                assert (
                    await client.post(
                        "/decide",
                        json=make_session_start(
                            sid,
                            accounts=[
                                {"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
                                {"account_id": "A-2", "customer_id": "C-2", "balance": 5000},
                                {"account_id": "A-3", "customer_id": "C-3", "balance": 1000},
                            ],
                            rules={
                                "version": "R-INT",
                                "default": {"decision": "APPROVE", "reason": "NONE"},
                                "rules": [
                                    {
                                        "id": "R-CF",
                                        "priority": 5,
                                        "enabled": True,
                                        "text": "TEXT_DECLINE_CONFIRMED_FRAUD",
                                    },
                                    {
                                        "id": "R-INT-HOLD",
                                        "priority": 10,
                                        "enabled": True,
                                        "text": "TEXT_HOLD_INTERNAL",
                                    },
                                ],
                            },
                        ),
                    )
                ).status_code == 200

                # seq=2: INTERNAL A-1 -> A-2 (20000) is HELD; A-2 does NOT get credited yet
                r2 = await client.post(
                    "/decide",
                    json=make_transfer(
                        sid, 2, ts=_ts(22, 1), account_id="A-1", customer_id="C-1",
                        amount=20000, rail="INTERNAL", counterparty_id="A-2",
                    ),
                )
                assert r2.json()["decision"] == "HOLD"
                assert r2.json()["balance_after"] == 80000

                # seq=3: A-2 tries to spend 15000 -> INSUFFICIENT_FUNDS (still only 5000!)
                r3 = await client.post(
                    "/decide",
                    json=make_transfer(
                        sid, 3, ts=_ts(22, 2), account_id="A-2", customer_id="C-2",
                        amount=15000, rail="NPSB", counterparty_id="X-1",
                    ),
                )
                assert r3.json()["decision"] == "DECLINE"
                assert r3.json()["reason_codes"] == ["INSUFFICIENT_FUNDS"]
                assert r3.json()["balance_after"] == 5000

                # seq=4: ANALYST_VERDICT LEGIT on seq=2 -> captures A-1 debit and credits A-2 (+20000 = 25000)
                r4 = await client.post(
                    "/decide", json=make_verdict(sid, 4, ts=_ts(22, 3), ref_seq=2, verdict="LEGIT")
                )
                assert r4.status_code == 200

                # seq=5: A-2 now spends 15000 -> APPROVE, balance_after = 10000
                r5 = await client.post(
                    "/decide",
                    json=make_transfer(
                        sid, 5, ts=_ts(22, 4), account_id="A-2", customer_id="C-2",
                        amount=15000, rail="NPSB", counterparty_id="X-1",
                    ),
                )
                assert r5.json()["decision"] == "APPROVE"
                assert r5.json()["balance_after"] == 10000

                # seq=6: INTERNAL A-1 -> A-3 (10000) is HELD (A-1 available 70000)
                r6 = await client.post(
                    "/decide",
                    json=make_transfer(
                        sid, 6, ts=_ts(22, 5), account_id="A-1", customer_id="C-1",
                        amount=10000, rail="INTERNAL", counterparty_id="A-3",
                    ),
                )
                assert r6.json()["decision"] == "HOLD"
                assert r6.json()["balance_after"] == 70000

                # seq=7: ANALYST_VERDICT FRAUD on seq=6 -> releases A-1 to 80000 & confirms A-3 as fraud payee
                r7 = await client.post(
                    "/decide", json=make_verdict(sid, 7, ts=_ts(22, 6), ref_seq=6, verdict="FRAUD")
                )
                assert r7.status_code == 200

                # seq=8: A-1 transfers to A-3 again -> R-CF declines with confirmed_fraud=True, balance_after=80000
                r8 = await client.post(
                    "/decide",
                    json=make_transfer(
                        sid, 8, ts=_ts(22, 7), account_id="A-1", customer_id="C-1",
                        amount=5000, rail="INTERNAL", counterparty_id="A-3",
                    ),
                )
                b8 = r8.json()
                assert b8["decision"] == "DECLINE"
                assert b8["matched_rules"] == ["R-CF"]
                assert b8["facts"]["counterparty.confirmed_fraud"] is True
                assert b8["balance_after"] == 80000

                assert (
                    await client.post("/decide", json=make_session_end(sid, 9, ts=_ts(22, 8)))
                ).status_code == 200

            # Night 5: FREEZE + money-in credit while frozen
            async def night_freeze_and_money_in() -> None:
                sid = "S-FRZ"
                assert (
                    await client.post(
                        "/decide",
                        json=make_session_start(
                            sid,
                            rules={
                                "version": "R-FRZ",
                                "default": {"decision": "APPROVE", "reason": "NONE"},
                                "rules": [
                                    {
                                        "id": "R-FREEZE",
                                        "priority": 10,
                                        "enabled": True,
                                        "text": "TEXT_FREEZE_50K",
                                    }
                                ],
                            },
                        ),
                    )
                ).status_code == 200

                # seq=2: 60000 triggers DECLINE + FREEZE
                r2 = await client.post(
                    "/decide", json=make_transfer(sid, 2, ts=_ts(22, 1), amount=60000)
                )
                b2 = r2.json()
                assert b2["decision"] == "DECLINE"
                assert b2["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
                assert b2["balance_after"] == 200000

                # seq=3: Money-out on frozen account -> DECLINE ACCOUNT_FROZEN at Step 2
                r3 = await client.post(
                    "/decide", json=make_transfer(sid, 3, ts=_ts(22, 2), amount=500)
                )
                b3 = r3.json()
                assert b3["decision"] == "DECLINE"
                assert b3["reason_codes"] == ["ACCOUNT_FROZEN"]
                assert b3["matched_rules"] == []
                assert b3["balance_after"] == 200000

                # seq=4: SALARY_CREDIT still credits frozen account!
                r4 = await client.post(
                    "/decide", json=make_salary_credit(sid, 4, ts=_ts(22, 3), amount=50000)
                )
                b4 = r4.json()
                assert b4["decision"] == "APPROVE"
                assert b4["balance_after"] == 250000

                # seq=5: Money-out still frozen, reflecting credited balance_after=250000
                r5 = await client.post(
                    "/decide", json=make_transfer(sid, 5, ts=_ts(22, 4), amount=500)
                )
                assert r5.json()["decision"] == "DECLINE"
                assert r5.json()["reason_codes"] == ["ACCOUNT_FROZEN"]
                assert r5.json()["balance_after"] == 250000

                assert (
                    await client.post("/decide", json=make_session_end(sid, 6, ts=_ts(22, 5)))
                ).status_code == 200

            # Night 6: RULES_UPDATE mid-night retroactive features + pre-update duplicate replay
            async def night_rules_update_retroactive() -> None:
                sid = "S-RETRO"
                assert (
                    await client.post("/decide", json=make_session_start(sid))
                ).status_code == 200

                # Two failed logins before RULES_UPDATE
                assert (
                    await client.post("/decide", json=make_login(sid, 2, ts=_ts(22, 1), success=False))
                ).status_code == 200
                assert (
                    await client.post("/decide", json=make_login(sid, 3, ts=_ts(22, 2), success=False))
                ).status_code == 200

                # seq=4 transfer under empty R-0 -> APPROVE, facts={}
                ev4 = make_transfer(sid, 4, ts=_ts(22, 3), amount=2000)
                r4 = await client.post("/decide", json=ev4)
                b4 = r4.json()
                assert b4["decision"] == "APPROVE"
                assert b4["facts"] == {}

                # seq=5 RULES_UPDATE introduces f.failed_logins_45m >= 2
                r5 = await client.post(
                    "/decide",
                    json=make_rules_update(
                        sid,
                        5,
                        ts=_ts(22, 4),
                        rules={
                            "version": "R-2",
                            "default": {"decision": "APPROVE", "reason": "NONE"},
                            "rules": [
                                {
                                    "id": "R-LOGIN",
                                    "priority": 10,
                                    "enabled": True,
                                    "text": "TEXT_RETRO_LOGIN_FAIL",
                                }
                            ],
                        },
                    ),
                )
                assert r5.status_code == 200

                # seq=6 transfer sees retroactive failed logins (2) -> HOLD
                r6 = await client.post(
                    "/decide", json=make_transfer(sid, 6, ts=_ts(22, 5), amount=3000)
                )
                b6 = r6.json()
                assert b6["decision"] == "HOLD"
                assert b6["matched_rules"] == ["R-LOGIN"]
                assert b6["facts"] == {"f.failed_logins_45m": 2}

                # Duplicate of pre-update seq=4 MUST still replay its original R-0 APPROVE response!
                r4_dup = await client.post("/decide", json=copy.deepcopy(ev4))
                assert r4_dup.status_code == 200
                assert r4_dup.json() == b4

                assert (
                    await client.post("/decide", json=make_session_end(sid, 7, ts=_ts(22, 6)))
                ).status_code == 200

            # Night 7: 422 COMPILATION_FAILED on SESSION_START + recovery via RULES_UPDATE
            async def night_422_start_recovery() -> None:
                sid = "S-422-S"
                start = make_session_start(
                    sid,
                    rules={
                        "version": "R-BAD",
                        "default": {"decision": "HOLD", "reason": "NONE"},
                        "rules": [
                            {
                                "id": "R-BAD",
                                "priority": 10,
                                "enabled": True,
                                "text": "FAIL_COMPILE_START",
                            }
                        ],
                    },
                )
                r1 = await client.post("/decide", json=start)
                assert r1.status_code == 422
                assert r1.json() == {"error": "COMPILATION_FAILED"}

                # Duplicate replays 422
                r1_dup = await client.post("/decide", json=copy.deepcopy(start))
                assert r1_dup.status_code == 422

                # seq=2 uses default (HOLD) with empty facts
                r2 = await client.post(
                    "/decide", json=make_transfer(sid, 2, ts=_ts(22, 1), amount=1000)
                )
                assert r2.status_code == 200
                assert r2.json()["decision"] == "HOLD"
                assert r2.json()["facts"] == {}

                # seq=3 RULES_UPDATE recovers with valid rule
                r3 = await client.post(
                    "/decide",
                    json=make_rules_update(
                        sid,
                        3,
                        ts=_ts(22, 2),
                        rules={
                            "version": "R-OK",
                            "default": {"decision": "APPROVE", "reason": "NONE"},
                            "rules": [
                                {
                                    "id": "R-DEC15",
                                    "priority": 10,
                                    "enabled": True,
                                    "text": "TEXT_DECLINE_15K",
                                }
                            ],
                        },
                    ),
                )
                assert r3.status_code == 200

                r4 = await client.post(
                    "/decide", json=make_transfer(sid, 4, ts=_ts(22, 3), amount=20000)
                )
                assert r4.json()["decision"] == "DECLINE"
                assert r4.json()["matched_rules"] == ["R-DEC15"]

                assert (
                    await client.post("/decide", json=make_session_end(sid, 5, ts=_ts(22, 4)))
                ).status_code == 200

            # Night 8: 422 COMPILATION_FAILED on RULES_UPDATE preserves previous ruleset
            async def night_422_update_recovery() -> None:
                sid = "S-422-U"
                assert (
                    await client.post(
                        "/decide",
                        json=make_session_start(
                            sid,
                            rules={
                                "version": "R-1",
                                "default": {"decision": "APPROVE", "reason": "NONE"},
                                "rules": [
                                    {
                                        "id": "R-DEC15",
                                        "priority": 10,
                                        "enabled": True,
                                        "text": "TEXT_DECLINE_15K",
                                    }
                                ],
                            },
                        ),
                    )
                ).status_code == 200

                bad_upd = make_rules_update(
                    sid,
                    2,
                    ts=_ts(22, 1),
                    rules={
                        "version": "R-2-BAD",
                        "default": {"decision": "HOLD", "reason": "NONE"},
                        "rules": [
                            {
                                "id": "R-BROKEN",
                                "priority": 1,
                                "enabled": True,
                                "text": "FAIL_COMPILE_UPD",
                            }
                        ],
                    },
                )
                r2 = await client.post("/decide", json=bad_upd)
                assert r2.status_code == 422
                assert (await client.post("/decide", json=copy.deepcopy(bad_upd))).status_code == 422

                # seq=3 still uses R-1 (R-DEC15 declines 20000)
                r3 = await client.post(
                    "/decide", json=make_transfer(sid, 3, ts=_ts(22, 2), amount=20000)
                )
                assert r3.json()["decision"] == "DECLINE"
                assert r3.json()["matched_rules"] == ["R-DEC15"]

                assert (
                    await client.post("/decide", json=make_session_end(sid, 4, ts=_ts(22, 3)))
                ).status_code == 200

            # Night 9: 400 non-consuming seq + OOO wave + duplicate burst + SESSION_END timestamp check
            async def night_validation_and_ooo() -> None:
                sid = "S-VAL-OOO"
                assert (
                    await client.post("/decide", json=make_session_start(sid))
                ).status_code == 200

                # Invalid 400 at seq=2 (non-positive amount) must NOT consume seq=2
                bad_tx = make_transfer(sid, 2, ts=_ts(22, 1), amount=-100)
                r_bad = await client.post("/decide", json=bad_tx)
                assert r_bad.status_code == 400
                assert r_bad.json() == {"error": "INVALID_FIELD"}

                # Send seq=4, seq=3, seq=2 (plus duplicate of seq=3) concurrently
                ev2 = make_transfer(sid, 2, ts=_ts(22, 1), amount=1000)
                ev3 = make_transfer(sid, 3, ts=_ts(22, 2), amount=2000)
                ev4 = make_transfer(sid, 4, ts=_ts(22, 3), amount=3000)

                async def delayed(delay: float, ev: dict[str, Any]) -> httpx.Response:
                    await asyncio.sleep(delay)
                    return await client.post("/decide", json=ev)

                r4, r3a, r3b, r2 = await asyncio.gather(
                    delayed(0.0, ev4),
                    delayed(0.005, ev3),
                    delayed(0.010, copy.deepcopy(ev3)),
                    delayed(0.015, ev2),
                )
                assert r2.json()["balance_after"] == 199000
                assert r3a.json()["balance_after"] == 197000
                assert r3b.json() == r3a.json()
                assert r4.json()["balance_after"] == 194000

                r_end = await client.post("/decide", json=make_session_end(sid, 5, ts=_ts(22, 4)))
                assert r_end.status_code == 200
                sess = session_store.get(sid)
                assert sess is not None and sess.ended_at is not None

            # Launch all 10 nights concurrently!
            t0 = time.monotonic()
            await asyncio.gather(
                night_rush_hour(0),
                night_rush_hour(1),
                night_dropped_and_conflicts(),
                night_hold_capacity(),
                night_internal_holds_and_verdicts(),
                night_freeze_and_money_in(),
                night_rules_update_retroactive(),
                night_422_start_recovery(),
                night_422_update_recovery(),
                night_validation_and_ooo(),
            )
            elapsed = time.monotonic() - t0
            assert elapsed < 5.0
            assert len(session_store) == 10

    asyncio.run(run_all_ten_nights())
