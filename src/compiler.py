"""Async English-to-AST Rule Compiler using the Google GenAI SDK (§1.1–§1.8, §2)."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import re
import time
import weakref
from pathlib import Path
from typing import Any

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from openai import AsyncOpenAI

logger = logging.getLogger(__name__)

DEFAULT_GEMINI_MODELS = "gemini-3.5-flash-lite,gemini-3.8-flash,gemini-3.1-flash-lite"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
DEFAULT_OPENAI_TIMEOUT_SECONDS = 4.5
DEFAULT_TIMEOUT_SECONDS = 6.5
MAX_RULES_PER_CHUNK = 4

VALID_OPERATORS: frozenset[str] = frozenset(
    {
        "eq",
        "neq",
        "gt",
        "gte",
        "lt",
        "lte",
        "in",
        "not_in",
        "contains_any",
        "is_missing",
    }
)
VALID_DECISIONS: frozenset[str] = frozenset({"APPROVE", "HOLD", "DECLINE"})
VALID_REASONS: frozenset[str] = frozenset(
    {
        "ACCOUNT_TAKEOVER",
        "MULE_ACTIVITY",
        "SOCIAL_ENGINEERING_SCAM",
        "CARD_TESTING",
        "DORMANT_REACTIVATION",
        "NONE",
    }
)

_MAX_AST_DEPTH = 20
_SPEC_DIR = Path(__file__).resolve().parent.parent / "docs" / "spec"
_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL)

# Global in-memory rule cache shared across all sessions:
# maps exact `rule["text"]` -> {"when": ..., "then": ..., "stop": ...}
_RULE_CACHE: dict[str, dict[str, Any]] = {}

# Per-event-loop in-flight rule compilation registry:
# maps loop -> {exact `rule["text"]` -> asyncio.Future[template]}
_IN_FLIGHT_BY_LOOP: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[str, asyncio.Future[dict[str, Any]]]
] = weakref.WeakKeyDictionary()

# Per-event-loop GenAI client cache keyed by api_key for connection reuse without cross-loop leaks
_CLIENT_CACHE: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, Any]] = (
    weakref.WeakKeyDictionary()
)

# Per-event-loop AsyncOpenAI client cache keyed by api_key for connection reuse without cross-loop leaks
_OPENAI_CLIENT_CACHE: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, Any]] = (
    weakref.WeakKeyDictionary()
)

_SYSTEM_INSTRUCTION_CACHE: str | None = None


class CompilationError(Exception):
    """Raised when a ruleset cannot be compiled into a valid AST."""


def clear_rule_cache() -> None:
    """Clear the global in-memory rule compilation cache and in-flight registry."""
    _RULE_CACHE.clear()
    _IN_FLIGHT_BY_LOOP.clear()


def get_rule_cache() -> dict[str, dict[str, Any]]:
    """Return the global in-memory rule compilation cache."""
    return _RULE_CACHE


def _get_in_flight(loop: asyncio.AbstractEventLoop) -> dict[str, asyncio.Future[dict[str, Any]]]:
    """Return the per-event-loop in-flight compilation map keyed by exact rule text."""
    in_flight = _IN_FLIGHT_BY_LOOP.get(loop)
    if in_flight is None:
        in_flight = {}
        _IN_FLIGHT_BY_LOOP[loop] = in_flight
    return in_flight


def get_configured_models() -> list[str]:
    """Read comma-separated Gemini model fallback order from `GEMINI_MODELS`."""
    raw = os.environ.get("GEMINI_MODELS", DEFAULT_GEMINI_MODELS)
    models = [m.strip() for m in raw.split(",") if m.strip()]
    if not models:
        models = [m.strip() for m in DEFAULT_GEMINI_MODELS.split(",") if m.strip()]
    return models


def get_configured_openai_model() -> str:
    """Read the primary OpenAI model name from `OPENAI_MODEL` (default `gpt-4o-mini`)."""
    return os.environ.get("OPENAI_MODEL", "").strip() or DEFAULT_OPENAI_MODEL


def build_system_instruction() -> str:
    """Load the full Rule Language (§1) and Keyword Table (§2) specs into the compiler system prompt."""
    global _SYSTEM_INSTRUCTION_CACHE
    if _SYSTEM_INSTRUCTION_CACHE is not None:
        return _SYSTEM_INSTRUCTION_CACHE

    rule_language_md = (_SPEC_DIR / "03_rule_language.md").read_text(encoding="utf-8")
    keyword_table_md = (_SPEC_DIR / "04_keyword_table.md").read_text(encoding="utf-8")

    _SYSTEM_INSTRUCTION_CACHE = f"""You are the Night Watch deterministic English-to-AST rule compiler.
Your ONLY job is to translate each input English fraud rule into its exact JSON AST representation according to the Night Watch Rule Language specification (§1.1–§1.7) and Keyword Table (§2) included verbatim below.

OUTPUT FORMAT:
Return ONLY a compact, minified valid JSON array (no indentation, no extra whitespace) with one compiled rule object per input rule, in the exact same order and with the exact same `id`:
[
  {{
    "id": "<exact input rule id>",
    "when": <condition>,
    "then": {{
      "decision": "APPROVE" | "HOLD" | "DECLINE",
      "reason": "ACCOUNT_TAKEOVER" | "MULE_ACTIVITY" | "SOCIAL_ENGINEERING_SCAM" | "CARD_TESTING" | "DORMANT_REACTIVATION" | "NONE",
      "freeze": true | false
    }},
    "stop": true | false
  }}
]

CRITICAL COMPILATION RULES (FOLLOW LITERALLY):
1. NEVER SUBSTITUTE APPROXIMATE KEYWORDS:
   - Every fact keyword MUST match the exact meaning, event types, key (account vs customer vs device vs card vs payee), time window, filter, and current-event inclusion/exclusion defined in the Keyword Table (§2).
   - If a rule mentions ANY concept, field, or feature window NOT defined in the Keyword Table (for example an undefined window such as "failed logins in the 10 minutes before this event" when only 20, 25, 30, 45, 60 exist, or a "risk score", or an unlisted feature), NEVER substitute a nearby keyword! Emit a descriptive unlisted keyword name (such as `f.failed_logins_10m` or `risk_score`) so the rule engine treats it as missing (`null`) per §1.4 and §1.6(5).
   - Pay close attention to pairs of similar features in §2 that differ by window, key, event types, or whether the current event counts:
     * `f.out_sum_30m` (current event does NOT count) vs `f.out_sum_30m_inc` (current event ALSO counts).
     * `f.payers_60m` (current event does NOT count) vs `f.senders_to_cp_60m` (current event ALSO counts).
     * `f.card_max_30m` (current event does NOT count) vs `f.card_max_120m` (current event ALSO counts).
     * `f.failed_25m` vs `f.failed_logins_20m`/`30m`/`45m`/`60m` (same customer) vs `f.dev_fail_30m` (same device).
     * `f.out_cnt_60m` vs `f.out_count_10m`/`15m`/`20m`/`25m`/`30m`.
     * `f.cashouts_10m` (same account) vs `f.cash_count_60m` (same customer).
     * `f.last_memo` (transfers only) vs `f.last_out_memo` (transfers or MFS cash-outs).
     * `f.card_cnt_5m`, `f.card_count_10m`, `f.card_txn_15m`, `f.card_30m`.

2. PRESERVE EXACT JSON TYPES:
   - Types are strict: JSON strings, integers, and booleans are completely distinct (`true != 1`, `"7000" != 7000`).
   - Whenever the rule text explicitly names a type (e.g. "the number 1" -> integer `1`, "the string \\"7000\\"" -> string `"7000"`, `true`/`false` -> boolean `true`/`false`), emit that EXACT JSON type in `"value"` without coercing it.
   - Keep exact casing, spacing, and Bangla/Unicode characters inside quoted string literals.

3. EXACT OPERATORS & BOUNDARY MAPPING (§1.4, §1.7):
   - "X or more", "at least X" -> `"gte"`
   - "X or less", "no more than X" -> `"lte"`
   - "more than X" -> `"gt"`
   - "less than X" -> `"lt"`
   - "is", "equals" -> `"eq"`
   - "is not equal to", "is something other than" -> `"neq"` (NEVER use `not_in` for "is not equal to")
   - "is one of" -> `"in"` with a JSON array `"value"` (even for 1 element or an empty array `[]`)
   - "is none of" -> `"not_in"` with a JSON array `"value"` (even for 1 element or an empty array `[]`)
   - "contains any of these, ignoring case" -> `"contains_any"` with a JSON array of strings `"value"`
   - "is missing or null" -> `"is_missing"` (set `"value": null`)
   - "it is not the case that ..." -> `{{"not": <condition>}}`
   - Empty condition groups: `{{"all": []}}` (always true) and `{{"any": []}}` (always false).

4. NOTHING EXTRA & IMPLICIT BUILT-IN FACTS (§1.7):
   - Translate ONLY what the rule says. Do NOT add extra conditions or custom fraud heuristics.
   - Notice from Night 0 (R-1 / R-2): "it's a transfer to a payee they have never paid before" maps directly to `{{"fact": "counterparty.is_new", "op": "eq", "value": true}}` (do NOT add an extra `event.type == "TRANSFER"` leaf unless the text separately states the event type).

5. EXACT OUTCOME FIELDS (§1.7):
   - `then.decision`: `"APPROVE"` ("approve it"), `"HOLD"` ("hold it"), `"DECLINE"` ("decline it").
   - `then.reason`: `"ACCOUNT_TAKEOVER"`, `"MULE_ACTIVITY"`, `"SOCIAL_ENGINEERING_SCAM"`, `"CARD_TESTING"`, `"DORMANT_REACTIVATION"`, or `"NONE"` ("with no fraud reason").
   - `then.freeze`: `true` ONLY when `decision == "DECLINE"` AND the text explicitly says `"freeze the account"`; otherwise `false`.
   - `stop`: `true` when the text says `"don't check any further rules"`, `false` when it says `"keep checking the rest"`.

================================================================================
SPECIFICATION DOCUMENT 1: RULE LANGUAGE (§1.1–§1.8)
================================================================================
{rule_language_md}

================================================================================
SPECIFICATION DOCUMENT 2: KEYWORD TABLE (§2)
================================================================================
{keyword_table_md}
"""
    return _SYSTEM_INSTRUCTION_CACHE


def _create_client(api_key: str) -> Any:
    """Create a `google.genai.Client` instance (isolated for test monkeypatching)."""
    return genai.Client(api_key=api_key)


def _get_client(api_key: str) -> Any:
    """Return a cached GenAI client for the current running event loop and API key."""
    loop = asyncio.get_running_loop()
    loop_clients = _CLIENT_CACHE.get(loop)
    if loop_clients is None:
        loop_clients = {}
        _CLIENT_CACHE[loop] = loop_clients
    client = loop_clients.get(api_key)
    if client is None:
        client = _create_client(api_key)
        loop_clients[api_key] = client
    return client


def _create_openai_client(api_key: str) -> Any:
    """Create an `openai.AsyncOpenAI` instance (isolated for test monkeypatching)."""
    return AsyncOpenAI(api_key=api_key, max_retries=0)


def _get_openai_client(api_key: str) -> Any:
    """Return a cached AsyncOpenAI client for the current running event loop and API key."""
    loop = asyncio.get_running_loop()
    loop_clients = _OPENAI_CLIENT_CACHE.get(loop)
    if loop_clients is None:
        loop_clients = {}
        _OPENAI_CLIENT_CACHE[loop] = loop_clients
    client = loop_clients.get(api_key)
    if client is None:
        client = _create_openai_client(api_key)
        loop_clients[api_key] = client
    return client


def _is_rate_limit_error(exc: Exception) -> bool:
    """Return True if `exc` indicates a 429 / RESOURCE_EXHAUSTED or 503 / UNAVAILABLE fallback error."""
    if isinstance(exc, genai_errors.APIError):
        if exc.code in (429, 503):
            return True
        if isinstance(exc.status, str) and exc.status.upper() in (
            "RESOURCE_EXHAUSTED",
            "UNAVAILABLE",
        ):
            return True

    if getattr(exc, "code", None) in (429, 503) or getattr(exc, "status_code", None) in (429, 503):
        return True
    status = getattr(exc, "status", None)
    if isinstance(status, str) and status.upper() in ("RESOURCE_EXHAUSTED", "UNAVAILABLE"):
        return True

    msg = str(exc).upper()
    return (
        "429" in msg
        or "RESOURCE_EXHAUSTED" in msg
        or "503" in msg
        or "UNAVAILABLE" in msg
    )


def _thinking_config_for_model(model_name: str) -> genai_types.ThinkingConfig | None:
    """Select minimal low-latency thinking configuration compatible with the target model."""
    lower = model_name.lower()
    if "flash-lite" in lower:
        return genai_types.ThinkingConfig(thinking_level=genai_types.ThinkingLevel.MINIMAL)
    if "gemini-3" in lower:
        return genai_types.ThinkingConfig(thinking_level=genai_types.ThinkingLevel.LOW)
    return None


def _is_valid_scalar(value: Any) -> bool:
    """Return True iff `value` is a strict JSON scalar (bool, int, str, or None; never float)."""
    return value is None or isinstance(value, (bool, int, str))


def sanitize_condition(node: Any, *, _depth: int = 0) -> dict[str, Any]:
    """Validate and normalize an AST condition node (`all`, `any`, `not`, or leaf)."""
    if _depth > _MAX_AST_DEPTH:
        raise CompilationError("AST condition nesting exceeds maximum allowed depth")
    if not isinstance(node, dict):
        raise CompilationError(f"Condition node must be an object, got {type(node).__name__}")

    keys = set(node.keys())

    if "all" in keys:
        if keys != {"all"}:
            raise CompilationError(f"'all' node has unexpected keys: {sorted(keys)}")
        children = node["all"]
        if not isinstance(children, list):
            raise CompilationError("'all' value must be a list")
        return {"all": [sanitize_condition(child, _depth=_depth + 1) for child in children]}

    if "any" in keys:
        if keys != {"any"}:
            raise CompilationError(f"'any' node has unexpected keys: {sorted(keys)}")
        children = node["any"]
        if not isinstance(children, list):
            raise CompilationError("'any' value must be a list")
        return {"any": [sanitize_condition(child, _depth=_depth + 1) for child in children]}

    if "not" in keys:
        if keys != {"not"}:
            raise CompilationError(f"'not' node has unexpected keys: {sorted(keys)}")
        return {"not": sanitize_condition(node["not"], _depth=_depth + 1)}

    if "fact" in keys and "op" in keys:
        unexpected = keys - {"fact", "op", "value"}
        if unexpected:
            raise CompilationError(f"Leaf condition has unexpected keys: {sorted(unexpected)}")
        fact = node["fact"]
        op = node["op"]
        if not isinstance(fact, str) or not fact.strip():
            raise CompilationError("Leaf 'fact' must be a non-empty string")
        if not isinstance(op, str) or op not in VALID_OPERATORS:
            raise CompilationError(f"Invalid leaf operator: {op!r}")

        if op == "is_missing":
            return {"fact": fact, "op": "is_missing", "value": None}

        if "value" not in node:
            raise CompilationError(f"Leaf operator {op!r} requires a 'value' field")

        val = node["value"]
        if op in ("in", "not_in"):
            if not isinstance(val, list):
                raise CompilationError(f"Operator {op!r} requires a list value")
            for elem in val:
                if not _is_valid_scalar(elem):
                    raise CompilationError(
                        f"Operator {op!r} list elements must be JSON scalars, got {type(elem).__name__}"
                    )
            return {"fact": fact, "op": op, "value": copy.deepcopy(val)}

        if op == "contains_any":
            if not isinstance(val, list) or not all(isinstance(elem, str) for elem in val):
                raise CompilationError("Operator 'contains_any' requires a list of strings")
            return {"fact": fact, "op": op, "value": list(val)}

        # eq, neq, gt, gte, lt, lte
        if not _is_valid_scalar(val):
            raise CompilationError(
                f"Operator {op!r} requires a JSON scalar value, got {type(val).__name__}"
            )
        return {"fact": fact, "op": op, "value": val}

    raise CompilationError(f"Malformed condition node keys: {sorted(keys)}")


def sanitize_compiled_rule(raw: Any) -> dict[str, Any]:
    """Validate and normalize a single compiled rule returned by the LLM."""
    if not isinstance(raw, dict):
        raise CompilationError(f"Compiled rule must be an object, got {type(raw).__name__}")

    rule_id = raw.get("id")
    if not isinstance(rule_id, str) or not rule_id:
        raise CompilationError("Compiled rule 'id' must be a non-empty string")

    when = sanitize_condition(raw.get("when"))

    then = raw.get("then")
    if not isinstance(then, dict):
        raise CompilationError("Compiled rule 'then' must be an object")

    decision = then.get("decision")
    if not isinstance(decision, str) or decision not in VALID_DECISIONS:
        raise CompilationError(f"Invalid then.decision: {decision!r}")

    reason = then.get("reason")
    if not isinstance(reason, str) or reason not in VALID_REASONS:
        raise CompilationError(f"Invalid then.reason: {reason!r}")

    raw_freeze = then.get("freeze", False)
    if not isinstance(raw_freeze, bool):
        raise CompilationError(f"then.freeze must be a boolean, got {type(raw_freeze).__name__}")
    freeze = raw_freeze if decision == "DECLINE" else False

    stop = raw.get("stop")
    if not isinstance(stop, bool):
        raise CompilationError(f"Compiled rule 'stop' must be a boolean, got {type(stop).__name__}")

    return {
        "id": rule_id,
        "when": when,
        "then": {
            "decision": decision,
            "reason": reason,
            "freeze": freeze,
        },
        "stop": stop,
    }


def _parse_response_json(raw_text: str | None) -> Any:
    """Parse JSON text from the Gemini response, stripping optional markdown code fences."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise CompilationError("Empty response from rule compiler")

    cleaned = raw_text.strip()
    match = _FENCE_RE.match(cleaned)
    if match:
        cleaned = match.group(1).strip()

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise CompilationError(f"Compiler returned invalid JSON: {exc}") from exc


async def _call_gemini_with_fallback(
    batch_items: list[dict[str, str]],
    *,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    client: Any | None = None,
) -> list[dict[str, Any]]:
    """Send a single batched compilation prompt to Gemini with 429 model fallback and timeout."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if client is None and not api_key:
        raise CompilationError("GEMINI_API_KEY is not configured")

    active_client = client if client is not None else _get_client(api_key)
    models = get_configured_models()
    system_instruction = build_system_instruction()

    user_prompt = (
        "Compile each English rule below into the exact Night Watch JSON AST array.\n"
        "Return ONLY a compact minified JSON array (no indentation) in the same order, "
        "preserving each rule's exact `id`.\n\n"
        + json.dumps(batch_items, ensure_ascii=False, separators=(",", ":"))
    )

    deadline = time.monotonic() + timeout_seconds
    last_error: Exception | None = None

    for idx, model_name in enumerate(models):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CompilationError(
                f"Rule compilation timed out after {timeout_seconds:.1f}s"
            ) from last_error

        config = genai_types.GenerateContentConfig(
            system_instruction=system_instruction,
            response_mime_type="application/json",
            temperature=0.0,
            thinking_config=_thinking_config_for_model(model_name),
        )

        try:
            response = await asyncio.wait_for(
                active_client.aio.models.generate_content(
                    model=model_name,
                    contents=user_prompt,
                    config=config,
                ),
                timeout=remaining,
            )
        except TimeoutError as exc:
            raise CompilationError(
                f"Rule compilation timed out after {timeout_seconds:.1f}s on model {model_name}"
            ) from exc
        except Exception as exc:
            last_error = exc
            if _is_rate_limit_error(exc):
                logger.warning(
                    "Rate limit (429/RESOURCE_EXHAUSTED) on model %s (%d/%d): %s",
                    model_name,
                    idx + 1,
                    len(models),
                    exc,
                )
                continue
            raise CompilationError(f"Gemini API error on model {model_name}: {exc}") from exc

        parsed = _parse_response_json(getattr(response, "text", None))
        if not isinstance(parsed, list):
            raise CompilationError(
                f"Compiler response must be a JSON array, got {type(parsed).__name__}"
            )
        return [sanitize_compiled_rule(item) for item in parsed]

    raise CompilationError(
        f"All configured Gemini models exhausted by rate limits ({', '.join(models)})"
    ) from last_error


async def _call_openai(
    batch_items: list[dict[str, str]],
    *,
    api_key: str,
    timeout_seconds: float,
) -> list[dict[str, Any]]:
    """Compile a single chunk via OpenAI JSON mode (`{"rules": [...]}`)."""
    active_client = _get_openai_client(api_key)
    model_name = get_configured_openai_model()
    system_instruction = build_system_instruction()

    user_prompt = (
        "Compile each English rule below into the exact Night Watch JSON AST format.\n"
        'Return ONLY a compact minified JSON object of the form {"rules":[...]} '
        'wrapping the JSON array of compiled rule objects under the top-level "rules" key, '
        "in the exact same order and preserving each rule's exact `id`.\n\n"
        + json.dumps(batch_items, ensure_ascii=False, separators=(",", ":"))
    )

    try:
        response = await asyncio.wait_for(
            active_client.chat.completions.create(
                model=model_name,
                temperature=0,
                response_format={"type": "json_object"},
                messages=[
                    {"role": "system", "content": system_instruction},
                    {"role": "user", "content": user_prompt},
                ],
            ),
            timeout=timeout_seconds,
        )
    except TimeoutError as exc:
        raise CompilationError(
            f"OpenAI rule compilation timed out after {timeout_seconds:.1f}s on model {model_name}"
        ) from exc
    except Exception as exc:
        raise CompilationError(f"OpenAI API error on model {model_name}: {exc}") from exc

    choices = getattr(response, "choices", None) or []
    if not choices:
        raise CompilationError("OpenAI compiler returned no choices")
    message = getattr(choices[0], "message", None)
    content = getattr(message, "content", None)

    parsed = _parse_response_json(content)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("rules"), list):
        raise CompilationError(
            "OpenAI compiler response must be a JSON object with a 'rules' array"
        )
    return [sanitize_compiled_rule(item) for item in parsed["rules"]]


def _index_validated_batch(
    compiled_batch: list[dict[str, Any]],
    batch_items: list[dict[str, str]],
    by_id: dict[str, tuple[str, asyncio.Future[dict[str, Any]]]],
) -> dict[str, dict[str, Any]]:
    """Verify compiled batch cardinality and rule IDs match the requested chunk exactly."""
    if len(compiled_batch) != len(batch_items):
        raise CompilationError(
            f"Expected {len(batch_items)} compiled rules, got {len(compiled_batch)}"
        )

    compiled_by_id: dict[str, dict[str, Any]] = {}
    for item in compiled_batch:
        item_id = item["id"]
        if item_id in compiled_by_id:
            raise CompilationError(f"Duplicate compiled rule id in response: {item_id!r}")
        if item_id not in by_id:
            raise CompilationError(f"Unexpected compiled rule id in response: {item_id!r}")
        compiled_by_id[item_id] = item

    if set(compiled_by_id.keys()) != set(by_id.keys()):
        missing = sorted(set(by_id.keys()) - set(compiled_by_id.keys()))
        raise CompilationError(f"Missing compiled rules for ids: {missing}")

    return compiled_by_id


async def _compile_chunk(
    chunk_items: list[tuple[str, str, asyncio.Future[dict[str, Any]]]],
    in_flight: dict[str, asyncio.Future[dict[str, Any]]],
    *,
    deadline: float,
    timeout_seconds: float,
    client: Any | None = None,
) -> None:
    """Compile one chunk of up to `MAX_RULES_PER_CHUNK` rules and resolve their in-flight futures."""
    batch_items = [{"id": batch_id, "text": text} for batch_id, text, _ in chunk_items]
    by_id = {batch_id: (text, fut) for batch_id, text, fut in chunk_items}

    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CompilationError(
                f"Rule compilation timed out after {timeout_seconds:.1f}s"
            )

        compiled_by_id: dict[str, dict[str, Any]] | None = None
        openai_api_key = os.environ.get("OPENAI_API_KEY", "").strip()

        if openai_api_key:
            openai_timeout = min(DEFAULT_OPENAI_TIMEOUT_SECONDS, remaining)
            try:
                openai_batch = await _call_openai(
                    batch_items,
                    api_key=openai_api_key,
                    timeout_seconds=openai_timeout,
                )
                compiled_by_id = _index_validated_batch(openai_batch, batch_items, by_id)
            except Exception as exc:
                logger.warning(
                    "OpenAI primary compiler failed (model=%s); falling back to Gemini: %s",
                    get_configured_openai_model(),
                    exc,
                )

        if compiled_by_id is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CompilationError(
                    f"Rule compilation timed out after {timeout_seconds:.1f}s"
                )
            gemini_batch = await _call_gemini_with_fallback(
                batch_items,
                timeout_seconds=remaining,
                client=client,
            )
            compiled_by_id = _index_validated_batch(gemini_batch, batch_items, by_id)

        for batch_id, (text, fut) in by_id.items():
            item = compiled_by_id[batch_id]
            template = {
                "when": copy.deepcopy(item["when"]),
                "then": copy.deepcopy(item["then"]),
                "stop": item["stop"],
            }
            _RULE_CACHE[text] = template
            if in_flight.get(text) is fut:
                in_flight.pop(text, None)
            if not fut.done():
                fut.set_result(template)
    except BaseException as exc:
        err_msg = (
            str(exc)
            if isinstance(exc, CompilationError)
            else "In-flight rule compilation was cancelled"
            if isinstance(exc, asyncio.CancelledError)
            else f"Rule compilation failed: {exc}"
        )
        for _, text, fut in chunk_items:
            if in_flight.get(text) is fut:
                in_flight.pop(text, None)
            if not fut.done():
                fut.set_exception(CompilationError(err_msg))
                # Mark exception as retrieved to avoid unretrieved-future warnings when no waiters exist.
                fut.exception()
        raise


async def _await_in_flight_future(
    fut: asyncio.Future[dict[str, Any]],
    *,
    deadline: float,
    timeout_seconds: float,
) -> dict[str, Any]:
    """Await a shared in-flight rule compilation future without cancelling it on waiter timeout."""
    if fut.done():
        return fut.result()
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise CompilationError(
            f"Rule compilation timed out after {timeout_seconds:.1f}s waiting for in-flight rule"
        )
    try:
        return await asyncio.wait_for(asyncio.shield(fut), timeout=remaining)
    except TimeoutError as exc:
        raise CompilationError(
            f"Rule compilation timed out after {timeout_seconds:.1f}s waiting for in-flight rule"
        ) from exc


async def compile_ruleset(
    ruleset: Any,
    *,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    client: Any | None = None,
) -> dict[str, Any]:
    """Compile an English Night Watch ruleset into an executable AST ruleset.

    - Zero-API-call fast path when there are no enabled rules or all enabled rules are cached.
    - Uses the global `_RULE_CACHE` keyed by exact `rule["text"]` across all sessions.
    - Coalesces concurrent compilations of the same uncached `rule["text"]` via per-rule futures.
    - Splits > 4 unique uncached rules into concurrent chunks of at most 4 under the shared deadline.
    - Reassembles each rule with its original `id`, `priority`, and `enabled`.
    - Raises `CompilationError` on missing API key, timeout, API failure, or malformed AST.
    """
    if not isinstance(ruleset, dict):
        return {
            "version": "",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [],
        }

    version = ruleset.get("version", "")
    default_cfg = ruleset.get("default", {"decision": "APPROVE", "reason": "NONE"})
    raw_rules = ruleset.get("rules")

    if not isinstance(raw_rules, list) or not raw_rules:
        return {
            "version": version,
            "default": copy.deepcopy(default_cfg),
            "rules": [],
        }

    # Pass 1: Validate rule entries and identify unique enabled English texts needing compilation.
    # Disabled rules (`enabled is False`) are skipped from compilation so rulesets with no
    # enabled rules hit the zero-API-call fast path.
    uncached_candidates: list[tuple[int, dict[str, Any], str]] = []
    seen_texts: set[str] = set()

    for idx, rule in enumerate(raw_rules):
        if not isinstance(rule, dict):
            raise CompilationError(f"Rule entry at index {idx} must be an object")
        if rule.get("enabled", True) is False:
            continue
        if "text" not in rule:
            # Pre-compiled AST rule (used in deterministic engine unit tests)
            if "when" not in rule or "then" not in rule:
                raise CompilationError(f"Rule at index {idx} missing 'text' and AST fields")
            continue

        text = rule["text"]
        if not isinstance(text, str) or not text.strip():
            raise CompilationError(f"Rule {rule.get('id')!r} has invalid 'text'")

        if text not in _RULE_CACHE and text not in seen_texts:
            seen_texts.add(text)
            uncached_candidates.append((idx, rule, text))

    resolved_templates: dict[str, dict[str, Any]] = {}

    if uncached_candidates:
        loop = asyncio.get_running_loop()
        in_flight = _get_in_flight(loop)

        owned_items: list[tuple[str, str, asyncio.Future[dict[str, Any]]]] = []
        awaited_items: list[tuple[str, asyncio.Future[dict[str, Any]]]] = []
        used_batch_ids: set[str] = set()

        # Pass 2 (synchronous, no await): atomically claim uncached texts or attach to in-flight futures.
        for idx, rule, text in uncached_candidates:
            cached = _RULE_CACHE.get(text)
            if cached is not None:
                resolved_templates[text] = cached
                continue
            existing_fut = in_flight.get(text)
            if existing_fut is not None:
                awaited_items.append((text, existing_fut))
            else:
                batch_id = rule.get("id")
                if not isinstance(batch_id, str) or not batch_id or batch_id in used_batch_ids:
                    batch_id = f"__rule_{idx}"
                used_batch_ids.add(batch_id)
                fut: asyncio.Future[dict[str, Any]] = loop.create_future()
                in_flight[text] = fut
                owned_items.append((batch_id, text, fut))

        if owned_items or awaited_items:
            deadline = time.monotonic() + timeout_seconds
            tasks: list[Any] = []

            for start in range(0, len(owned_items), MAX_RULES_PER_CHUNK):
                chunk = owned_items[start : start + MAX_RULES_PER_CHUNK]
                tasks.append(
                    _compile_chunk(
                        chunk,
                        in_flight,
                        deadline=deadline,
                        timeout_seconds=timeout_seconds,
                        client=client,
                    )
                )

            for _, fut in awaited_items:
                tasks.append(
                    _await_in_flight_future(
                        fut,
                        deadline=deadline,
                        timeout_seconds=timeout_seconds,
                    )
                )

            results = await asyncio.gather(*tasks, return_exceptions=True)

            first_error: BaseException | None = None
            for res in results:
                if isinstance(res, BaseException):
                    if first_error is None:
                        first_error = res
                    elif isinstance(res, asyncio.CancelledError) and not isinstance(
                        first_error, asyncio.CancelledError
                    ):
                        first_error = res

            if first_error is not None:
                if isinstance(first_error, CompilationError):
                    raise first_error
                if isinstance(first_error, Exception):
                    raise CompilationError(f"Rule compilation failed: {first_error}") from first_error
                raise first_error

            for _, text, fut in owned_items:
                resolved_templates[text] = fut.result()
            for text, fut in awaited_items:
                resolved_templates[text] = fut.result()

    # Reassemble full compiled ruleset with each rule's `id`, `priority`, and `enabled`
    compiled_rules: list[dict[str, Any]] = []
    for rule in raw_rules:
        if "text" in rule:
            text = rule["text"]
            if rule.get("enabled", True) is False:
                cached = _RULE_CACHE.get(text) if isinstance(text, str) else None
                if cached is not None:
                    template = copy.deepcopy(cached)
                    compiled_rules.append(
                        {
                            "id": rule["id"],
                            "priority": rule["priority"],
                            "enabled": False,
                            "when": template["when"],
                            "then": template["then"],
                            "stop": template["stop"],
                        }
                    )
                else:
                    compiled_rules.append(
                        {
                            "id": rule["id"],
                            "priority": rule["priority"],
                            "enabled": False,
                        }
                    )
            else:
                src_template = resolved_templates.get(text) or _RULE_CACHE[text]
                template = copy.deepcopy(src_template)
                compiled_rules.append(
                    {
                        "id": rule["id"],
                        "priority": rule["priority"],
                        "enabled": rule["enabled"],
                        "when": template["when"],
                        "then": template["then"],
                        "stop": template["stop"],
                    }
                )
        else:
            compiled_rules.append(copy.deepcopy(rule))

    return {
        "version": version,
        "default": copy.deepcopy(default_cfg),
        "rules": compiled_rules,
    }
