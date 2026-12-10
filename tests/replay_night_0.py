#!/usr/bin/env python3
"""Replay Night 0 fixture against a running Night Watch server."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

DEFAULT_BASE_URL = "http://127.0.0.1:8000"
DEFAULT_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "Night_Watch_Night_0.json"
GRADED_FIELDS = ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts", "error")


@dataclass
class DeliveryResult:
    index: int
    seq: int
    event_type: str
    wave: str
    expected_status: int
    actual_status: int | None
    elapsed_ms: float
    diffs: list[str] = field(default_factory=list)
    error: str | None = None

    @property
    def passed(self) -> bool:
        return self.error is None and not self.diffs


def strict_equal(expected: Any, actual: Any) -> bool:
    """Compare JSON values with strict typing (bool is never equal to int)."""
    if type(expected) is not type(actual):
        return False
    if isinstance(expected, dict):
        if expected.keys() != actual.keys():
            return False
        return all(strict_equal(expected[k], actual[k]) for k in expected)
    if isinstance(expected, list):
        if len(expected) != len(actual):
            return False
        return all(strict_equal(e, a) for e, a in zip(expected, actual))
    return expected == actual


def diff_response(
    expected_status: int,
    expected_body: dict[str, Any],
    actual_status: int,
    actual_body: Any,
) -> list[str]:
    """Return field-by-field diffs between expected and actual response, ignoring explanation."""
    diffs: list[str] = []

    if actual_status != expected_status:
        diffs.append(f"status: expected {expected_status}, got {actual_status}")

    if not isinstance(actual_body, dict):
        diffs.append(f"body: expected JSON object, got {actual_body!r}")
        return diffs

    for key, exp_val in expected_body.items():
        if key == "explanation":
            continue
        if key not in actual_body:
            diffs.append(f"{key}: expected {exp_val!r}, got <missing>")
            continue
        act_val = actual_body[key]
        if key == "facts" and isinstance(exp_val, dict) and isinstance(act_val, dict):
            all_fact_keys = list(dict.fromkeys([*exp_val.keys(), *act_val.keys()]))
            for fk in all_fact_keys:
                if fk not in act_val:
                    diffs.append(f"facts.{fk}: expected {exp_val[fk]!r}, got <missing>")
                elif fk not in exp_val:
                    diffs.append(f"facts.{fk}: unexpected extra fact {act_val[fk]!r}")
                elif not strict_equal(exp_val[fk], act_val[fk]):
                    diffs.append(f"facts.{fk}: expected {exp_val[fk]!r}, got {act_val[fk]!r}")
        elif not strict_equal(exp_val, act_val):
            diffs.append(f"{key}: expected {exp_val!r}, got {act_val!r}")

    for key in GRADED_FIELDS:
        if key in expected_body or key not in actual_body:
            continue
        act_val = actual_body[key]
        if key == "balance_after" and act_val is None:
            continue
        if key == "facts" and (act_val is None or act_val == {}):
            continue
        diffs.append(f"{key}: unexpected field {act_val!r}")

    return diffs


async def send_delivery(
    client: httpx.AsyncClient,
    url: str,
    index: int,
    delivery: dict[str, Any],
    delay_s: float = 0.0,
) -> DeliveryResult:
    if delay_s > 0:
        await asyncio.sleep(delay_s)

    event = delivery["event"]
    seq = event["seq"]
    event_type = event.get("type", "UNKNOWN")
    wave = delivery.get("wave", "seq")
    expected_status = delivery["status"]
    expected_body = delivery["body"]

    start = time.perf_counter()
    try:
        resp = await client.post(url, json=event)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
    except httpx.HTTPError as exc:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        return DeliveryResult(
            index=index,
            seq=seq,
            event_type=event_type,
            wave=wave,
            expected_status=expected_status,
            actual_status=None,
            elapsed_ms=elapsed_ms,
            error=f"HTTP error: {exc}",
        )

    try:
        actual_body = resp.json()
    except ValueError:
        actual_body = resp.text

    diffs = diff_response(expected_status, expected_body, resp.status_code, actual_body)
    return DeliveryResult(
        index=index,
        seq=seq,
        event_type=event_type,
        wave=wave,
        expected_status=expected_status,
        actual_status=resp.status_code,
        elapsed_ms=elapsed_ms,
        diffs=diffs,
    )


def build_wave_plan(fixture: dict[str, Any]) -> list[tuple[str, list[tuple[int, dict[str, Any]]]]]:
    """Group deliveries into sequential steps and OOO concurrent wave blocks."""
    deliveries: list[dict[str, Any]] = fixture["deliveries"]
    waves_meta: list[dict[str, Any]] = fixture.get("waves", [])

    plan: list[tuple[str, list[tuple[int, dict[str, Any]]]]] = []
    dispatched_blocks: set[int] = set()

    for idx, delivery in enumerate(deliveries):
        wave_kind = delivery.get("wave", "seq")
        if wave_kind == "seq":
            plan.append(("seq", [(idx, delivery)]))
            continue

        block_id = delivery.get("block")
        if block_id is None:
            plan.append(("seq", [(idx, delivery)]))
            continue

        if block_id in dispatched_blocks:
            continue
        dispatched_blocks.add(block_id)

        block_items = [
            (i, d)
            for i, d in enumerate(deliveries)
            if d.get("wave") == "ooo" and d.get("block") == block_id
        ]

        if 0 <= block_id < len(waves_meta) and "order" in waves_meta[block_id]:
            order: list[int] = waves_meta[block_id]["order"]
            remaining = list(block_items)
            ordered_items: list[tuple[int, dict[str, Any]]] = []
            for target_seq in order:
                for pos, item in enumerate(remaining):
                    if item[1]["event"]["seq"] == target_seq:
                        ordered_items.append(remaining.pop(pos))
                        break
            ordered_items.extend(remaining)
            block_items = ordered_items

        plan.append(("ooo", block_items))

    return plan


async def replay_fixture(
    base_url: str,
    fixture_path: Path,
    stagger_ms: float = 50.0,
    timeout_s: float = 8.0,
) -> list[DeliveryResult]:
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    plan = build_wave_plan(fixture)
    decide_url = f"{base_url.rstrip('/')}/decide"

    results: list[DeliveryResult] = []
    async with httpx.AsyncClient(timeout=timeout_s) as client:
        for kind, items in plan:
            if kind == "seq":
                for idx, delivery in items:
                    res = await send_delivery(client, decide_url, idx, delivery)
                    results.append(res)
            else:
                tasks = [
                    asyncio.create_task(
                        send_delivery(
                            client,
                            decide_url,
                            idx,
                            delivery,
                            delay_s=(order_pos * stagger_ms) / 1000.0,
                        )
                    )
                    for order_pos, (idx, delivery) in enumerate(items)
                ]
                wave_results = await asyncio.gather(*tasks)
                results.extend(wave_results)

    results.sort(key=lambda r: r.index)
    return results


def print_report(base_url: str, fixture_path: Path, results: list[DeliveryResult]) -> int:
    print(f"Replaying {fixture_path.name} against {base_url}")
    print("-" * 72)

    passed_count = 0
    for r in results:
        status_label = "PASS" if r.passed else "FAIL"
        if r.passed:
            passed_count += 1
        http_str = str(r.actual_status) if r.actual_status is not None else "ERR"
        print(
            f"[{status_label}] seq={r.seq:<2} type={r.event_type:<15} "
            f"wave={r.wave:<3} http={http_str} ({r.elapsed_ms:.1f} ms)"
        )
        if r.error:
            print(f"       error: {r.error}")
        for diff in r.diffs:
            print(f"       - {diff}")

    total = len(results)
    failed = total - passed_count
    print("-" * 72)
    print(f"Summary: {passed_count}/{total} passed, {failed} failed")
    return 0 if failed == 0 else 1


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Replay Night_Watch_Night_0.json against a Night Watch server."
    )
    parser.add_argument(
        "base_url",
        nargs="?",
        default=DEFAULT_BASE_URL,
        help=f"Base URL of the server (default: {DEFAULT_BASE_URL})",
    )
    parser.add_argument(
        "--fixture",
        type=Path,
        default=DEFAULT_FIXTURE,
        help=f"Path to fixture JSON (default: {DEFAULT_FIXTURE})",
    )
    parser.add_argument(
        "--stagger-ms",
        type=float,
        default=50.0,
        help="Stagger delay in milliseconds between concurrent OOO wave requests (default: 50)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=8.0,
        help="Per-request HTTP timeout in seconds (default: 8.0)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    results = asyncio.run(
        replay_fixture(
            base_url=args.base_url,
            fixture_path=args.fixture,
            stagger_ms=args.stagger_ms,
            timeout_s=args.timeout,
        )
    )
    return print_report(args.base_url, args.fixture, results)


if __name__ == "__main__":
    raise SystemExit(main())
