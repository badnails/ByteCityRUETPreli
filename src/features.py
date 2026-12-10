"""Built-in facts and historical `f.*` feature store for Night Watch.

Implements all 8 built-in facts (§1.5 / §2) and all 39 feature definitions
(49 concrete `f.*` keywords) from `docs/spec/04_keyword_table.md`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from typing import Any, Literal

from src.session_store import Session
from src.validator import MONEY_OUT_TYPES

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_DHAKA_TZ = timezone(timedelta(hours=6))

MONEY_OUT_GEO_TYPES: frozenset[str] = frozenset({"TRANSFER", "MFS_CASHOUT"})

AggKind = Literal["count", "sum", "max", "distinct_count", "last_value", "mins_since"]


@dataclass(frozen=True)
class FeatureSpec:
    """Declarative specification for a single `f.*` keyword table feature."""

    name: str
    agg: AggKind
    event_types: frozenset[str]
    join_key: tuple[str, ...]
    target_field: tuple[str, ...] | None = None
    window_minutes: int | None = None
    include_current: bool = False
    predicate: Callable[[dict[str, Any]], bool] | None = None


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _strict_eq(a: Any, b: Any) -> bool:
    return type(a) is type(b) and a == b


def _extract_path(obj: dict[str, Any], path: tuple[str, ...]) -> Any:
    """Walk a dotted field path on an event dict; returns None if missing or null."""
    cur: Any = obj
    for part in path:
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
        if cur is None:
            return None
    return cur


@lru_cache(maxsize=4096)
def parse_ts_seconds(ts: str) -> int:
    """Parse an ISO-8601 timestamp string into exact integer UTC epoch seconds."""
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_DHAKA_TZ)
    delta = dt - _EPOCH
    return delta.days * 86400 + delta.seconds


@lru_cache(maxsize=4096)
def _dhaka_datetime(ts: str) -> datetime:
    """Parse an ISO-8601 timestamp string and convert to Dhaka local time (+06:00)."""
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=_DHAKA_TZ)
    return dt.astimezone(_DHAKA_TZ)


# ---------------------------------------------------------------------------
# Feature predicates
# ---------------------------------------------------------------------------

def _pred_amount_gte_10000(ev: dict[str, Any]) -> bool:
    amt = ev.get("amount")
    return _is_strict_int(amt) and amt >= 10000


def _pred_amount_lte_100(ev: dict[str, Any]) -> bool:
    amt = ev.get("amount")
    return _is_strict_int(amt) and amt <= 100


def _pred_login_failed(ev: dict[str, Any]) -> bool:
    return ev.get("success") is False


def _pred_login_succeeded(ev: dict[str, Any]) -> bool:
    return ev.get("success") is True


def _pred_cp_first_seen_missing(ev: dict[str, Any]) -> bool:
    return _extract_path(ev, ("counterparty", "first_seen")) is None


# ---------------------------------------------------------------------------
# All 49 concrete `f.*` features from docs/spec/04_keyword_table.md (§2)
# ---------------------------------------------------------------------------

_TRANSFER = frozenset({"TRANSFER"})
_MFS_CASHOUT = frozenset({"MFS_CASHOUT"})
_CARD_TXN = frozenset({"CARD_TXN"})
_BILL_PAY = frozenset({"BILL_PAY"})
_LOGIN = frozenset({"LOGIN"})
_DEVICE_CHANGE = frozenset({"DEVICE_CHANGE"})
_PASSWORD_RESET = frozenset({"PASSWORD_RESET"})
_SIM_SWAP = frozenset({"SIM_SWAP"})
_TRANSFER_OR_LOGIN = frozenset({"TRANSFER", "LOGIN"})
_TRANSFER_OR_MFS = frozenset({"TRANSFER", "MFS_CASHOUT"})

_KEY_ACCOUNT = ("account_id",)
_KEY_CUSTOMER = ("customer", "id")
_KEY_CARD = ("card_id",)
_KEY_DEVICE = ("device_id",)
_KEY_CP_ACCOUNT = ("counterparty", "account_id")

_FIELD_AMOUNT = ("amount",)
_FIELD_AGENT = ("agent_id",)
_FIELD_ACCOUNT = ("account_id",)
_FIELD_CUSTOMER = ("customer", "id")
_FIELD_DEVICE = ("device_id",)
_FIELD_MEMO = ("memo",)
_FIELD_METHOD = ("method",)
_FIELD_NEW_DEVICE = ("new_device_id",)


def _build_feature_specs() -> dict[str, FeatureSpec]:
    specs: list[FeatureSpec] = [
        # Row 1: f.agents_90m (current-event-inclusive)
        FeatureSpec(
            name="f.agents_90m",
            agg="distinct_count",
            event_types=_MFS_CASHOUT,
            join_key=_KEY_ACCOUNT,
            target_field=_FIELD_AGENT,
            window_minutes=90,
            include_current=True,
        ),
        # Row 2: f.bills_20m
        FeatureSpec(
            name="f.bills_20m",
            agg="count",
            event_types=_BILL_PAY,
            join_key=_KEY_ACCOUNT,
            window_minutes=20,
        ),
        # Row 3: f.card_30m
        FeatureSpec(
            name="f.card_30m",
            agg="count",
            event_types=_CARD_TXN,
            join_key=_KEY_CARD,
            window_minutes=30,
        ),
        # Row 4: f.card_cnt_5m
        FeatureSpec(
            name="f.card_cnt_5m",
            agg="count",
            event_types=_CARD_TXN,
            join_key=_KEY_CARD,
            window_minutes=5,
        ),
        # Row 5: f.card_count_10m
        FeatureSpec(
            name="f.card_count_10m",
            agg="count",
            event_types=_CARD_TXN,
            join_key=_KEY_CARD,
            window_minutes=10,
        ),
        # Row 6: f.card_max_120m (current-event-inclusive)
        FeatureSpec(
            name="f.card_max_120m",
            agg="max",
            event_types=_CARD_TXN,
            join_key=_KEY_CARD,
            target_field=_FIELD_AMOUNT,
            window_minutes=120,
            include_current=True,
        ),
        # Row 7: f.card_max_30m
        FeatureSpec(
            name="f.card_max_30m",
            agg="max",
            event_types=_CARD_TXN,
            join_key=_KEY_CARD,
            target_field=_FIELD_AMOUNT,
            window_minutes=30,
        ),
        # Row 8: f.card_txn_15m
        FeatureSpec(
            name="f.card_txn_15m",
            agg="count",
            event_types=_CARD_TXN,
            join_key=_KEY_CARD,
            window_minutes=15,
        ),
        # Row 9: f.cash_count_60m
        FeatureSpec(
            name="f.cash_count_60m",
            agg="count",
            event_types=_MFS_CASHOUT,
            join_key=_KEY_CUSTOMER,
            window_minutes=60,
        ),
        # Row 10: f.cash_max_45m
        FeatureSpec(
            name="f.cash_max_45m",
            agg="max",
            event_types=_MFS_CASHOUT,
            join_key=_KEY_ACCOUNT,
            target_field=_FIELD_AMOUNT,
            window_minutes=45,
        ),
        # Row 11: f.cashouts_10m
        FeatureSpec(
            name="f.cashouts_10m",
            agg="count",
            event_types=_MFS_CASHOUT,
            join_key=_KEY_ACCOUNT,
            window_minutes=10,
        ),
        # Row 12: f.cp_senders_30m (current-event-inclusive)
        FeatureSpec(
            name="f.cp_senders_30m",
            agg="distinct_count",
            event_types=_TRANSFER,
            join_key=_KEY_CP_ACCOUNT,
            target_field=_FIELD_ACCOUNT,
            window_minutes=30,
            include_current=True,
        ),
        # Row 13: f.cust_amt_60m
        FeatureSpec(
            name="f.cust_amt_60m",
            agg="sum",
            event_types=_TRANSFER_OR_LOGIN,
            join_key=_KEY_CUSTOMER,
            target_field=_FIELD_AMOUNT,
            window_minutes=60,
        ),
        # Row 14: f.dev_big_60m
        FeatureSpec(
            name="f.dev_big_60m",
            agg="count",
            event_types=_TRANSFER_OR_MFS,
            join_key=_KEY_DEVICE,
            window_minutes=60,
            predicate=_pred_amount_gte_10000,
        ),
        # Row 15: f.dev_fail_30m
        FeatureSpec(
            name="f.dev_fail_30m",
            agg="count",
            event_types=_LOGIN,
            join_key=_KEY_DEVICE,
            window_minutes=30,
            predicate=_pred_login_failed,
        ),
        # Row 16: f.dev_people_60m
        FeatureSpec(
            name="f.dev_people_60m",
            agg="distinct_count",
            event_types=_TRANSFER_OR_LOGIN,
            join_key=_KEY_DEVICE,
            target_field=_FIELD_CUSTOMER,
            window_minutes=60,
        ),
        # Row 17: f.devices_60m
        FeatureSpec(
            name="f.devices_60m",
            agg="distinct_count",
            event_types=_LOGIN,
            join_key=_KEY_CUSTOMER,
            target_field=_FIELD_DEVICE,
            window_minutes=60,
        ),
        # Row 18: f.failed_25m
        FeatureSpec(
            name="f.failed_25m",
            agg="count",
            event_types=_LOGIN,
            join_key=_KEY_CUSTOMER,
            window_minutes=25,
            predicate=_pred_login_failed,
        ),
        # Row 19: f.failed_logins_{N}m for N in {20, 30, 45, 60}
        *(
            FeatureSpec(
                name=f"f.failed_logins_{n}m",
                agg="count",
                event_types=_LOGIN,
                join_key=_KEY_CUSTOMER,
                window_minutes=n,
                predicate=_pred_login_failed,
            )
            for n in (20, 30, 45, 60)
        ),
        # Row 20: f.last_memo
        FeatureSpec(
            name="f.last_memo",
            agg="last_value",
            event_types=_TRANSFER,
            join_key=_KEY_ACCOUNT,
            target_field=_FIELD_MEMO,
        ),
        # Row 21: f.last_out_memo
        FeatureSpec(
            name="f.last_out_memo",
            agg="last_value",
            event_types=_TRANSFER_OR_MFS,
            join_key=_KEY_ACCOUNT,
            target_field=_FIELD_MEMO,
        ),
        # Row 22: f.last_reset_method
        FeatureSpec(
            name="f.last_reset_method",
            agg="last_value",
            event_types=_PASSWORD_RESET,
            join_key=_KEY_CUSTOMER,
            target_field=_FIELD_METHOD,
        ),
        # Row 23: f.mins_since_device_change
        FeatureSpec(
            name="f.mins_since_device_change",
            agg="mins_since",
            event_types=_DEVICE_CHANGE,
            join_key=_KEY_CUSTOMER,
        ),
        # Row 24: f.mins_since_fail
        FeatureSpec(
            name="f.mins_since_fail",
            agg="mins_since",
            event_types=_LOGIN,
            join_key=_KEY_CUSTOMER,
            predicate=_pred_login_failed,
        ),
        # Row 25: f.mins_since_login
        FeatureSpec(
            name="f.mins_since_login",
            agg="mins_since",
            event_types=_LOGIN,
            join_key=_KEY_CUSTOMER,
            predicate=_pred_login_succeeded,
        ),
        # Row 26: f.mins_since_out
        FeatureSpec(
            name="f.mins_since_out",
            agg="mins_since",
            event_types=MONEY_OUT_TYPES,
            join_key=_KEY_ACCOUNT,
        ),
        # Row 27: f.mins_since_reset
        FeatureSpec(
            name="f.mins_since_reset",
            agg="mins_since",
            event_types=_PASSWORD_RESET,
            join_key=_KEY_CUSTOMER,
        ),
        # Row 28: f.mins_since_sim_swap
        FeatureSpec(
            name="f.mins_since_sim_swap",
            agg="mins_since",
            event_types=_SIM_SWAP,
            join_key=_KEY_CUSTOMER,
        ),
        # Row 29: f.new_device
        FeatureSpec(
            name="f.new_device",
            agg="last_value",
            event_types=_DEVICE_CHANGE,
            join_key=_KEY_CUSTOMER,
            target_field=_FIELD_NEW_DEVICE,
        ),
        # Row 30: f.out_cnt_60m
        FeatureSpec(
            name="f.out_cnt_60m",
            agg="count",
            event_types=MONEY_OUT_TYPES,
            join_key=_KEY_ACCOUNT,
            window_minutes=60,
        ),
        # Row 31: f.out_count_{N}m for N in {10, 15, 20, 25, 30}
        *(
            FeatureSpec(
                name=f"f.out_count_{n}m",
                agg="count",
                event_types=MONEY_OUT_TYPES,
                join_key=_KEY_ACCOUNT,
                window_minutes=n,
            )
            for n in (10, 15, 20, 25, 30)
        ),
        # Row 32: f.out_new_sum_90m
        FeatureSpec(
            name="f.out_new_sum_90m",
            agg="sum",
            event_types=_TRANSFER,
            join_key=_KEY_ACCOUNT,
            target_field=_FIELD_AMOUNT,
            window_minutes=90,
            predicate=_pred_cp_first_seen_missing,
        ),
        # Row 33: f.out_sum_30m_inc (current-event-inclusive)
        FeatureSpec(
            name="f.out_sum_30m_inc",
            agg="sum",
            event_types=MONEY_OUT_TYPES,
            join_key=_KEY_ACCOUNT,
            target_field=_FIELD_AMOUNT,
            window_minutes=30,
            include_current=True,
        ),
        # Row 34: f.out_sum_{N}m for N in {15, 30, 60, 90}
        *(
            FeatureSpec(
                name=f"f.out_sum_{n}m",
                agg="sum",
                event_types=MONEY_OUT_TYPES,
                join_key=_KEY_ACCOUNT,
                target_field=_FIELD_AMOUNT,
                window_minutes=n,
            )
            for n in (15, 30, 60, 90)
        ),
        # Row 35: f.payers_60m
        FeatureSpec(
            name="f.payers_60m",
            agg="distinct_count",
            event_types=_TRANSFER,
            join_key=_KEY_CP_ACCOUNT,
            target_field=_FIELD_ACCOUNT,
            window_minutes=60,
        ),
        # Row 36: f.senders_15m (current-event-inclusive)
        FeatureSpec(
            name="f.senders_15m",
            agg="distinct_count",
            event_types=_TRANSFER,
            join_key=_KEY_CP_ACCOUNT,
            target_field=_FIELD_ACCOUNT,
            window_minutes=15,
            include_current=True,
        ),
        # Row 37: f.senders_to_cp_60m (current-event-inclusive)
        FeatureSpec(
            name="f.senders_to_cp_60m",
            agg="distinct_count",
            event_types=_TRANSFER,
            join_key=_KEY_CP_ACCOUNT,
            target_field=_FIELD_ACCOUNT,
            window_minutes=60,
            include_current=True,
        ),
        # Row 38: f.small_card_10m
        FeatureSpec(
            name="f.small_card_10m",
            agg="count",
            event_types=_CARD_TXN,
            join_key=_KEY_CARD,
            window_minutes=10,
            predicate=_pred_amount_lte_100,
        ),
        # Row 39: f.tr_max_60m
        FeatureSpec(
            name="f.tr_max_60m",
            agg="max",
            event_types=_TRANSFER,
            join_key=_KEY_ACCOUNT,
            target_field=_FIELD_AMOUNT,
            window_minutes=60,
        ),
    ]
    return {spec.name: spec for spec in specs}


FEATURE_SPECS: dict[str, FeatureSpec] = _build_feature_specs()
FEATURE_NAMES: frozenset[str] = frozenset(FEATURE_SPECS.keys())


# ---------------------------------------------------------------------------
# All 8 built-in facts (§1.5 / §2)
# ---------------------------------------------------------------------------

def _fact_account_balance(session: Session, event: dict[str, Any]) -> int | None:
    if event.get("type") not in MONEY_OUT_TYPES:
        return None
    account_id = event.get("account_id")
    if not isinstance(account_id, str):
        return None
    account = session.accounts.get(account_id)
    return account.available_balance if account is not None else None


def _fact_txn_hour(session: Session, event: dict[str, Any]) -> int | None:
    if event.get("type") not in MONEY_OUT_TYPES:
        return None
    ts = event.get("ts")
    if not isinstance(ts, str):
        return None
    return _dhaka_datetime(ts).hour


def _fact_txn_geo_is_home(session: Session, event: dict[str, Any]) -> bool | None:
    if event.get("type") not in MONEY_OUT_GEO_TYPES:
        return None
    geo = event.get("geo")
    home_geo = _extract_path(event, ("customer", "home_geo"))
    if geo is None or home_geo is None:
        return None
    return _strict_eq(geo, home_geo)


def _fact_txn_amount_pct_of_monthly_avg(session: Session, event: dict[str, Any]) -> int | None:
    if event.get("type") not in MONEY_OUT_TYPES:
        return None
    amount = event.get("amount")
    avg_monthly_out = _extract_path(event, ("customer", "avg_monthly_out"))
    if not _is_strict_int(amount) or not _is_strict_int(avg_monthly_out):
        return None
    return (amount * 100) // max(1, avg_monthly_out)


def _fact_counterparty_is_new(session: Session, event: dict[str, Any]) -> bool | None:
    if event.get("type") != "TRANSFER":
        return None
    counterparty = event.get("counterparty")
    if not isinstance(counterparty, dict):
        return None
    return counterparty.get("first_seen") is None


def _fact_counterparty_first_seen_days(session: Session, event: dict[str, Any]) -> int | None:
    if event.get("type") != "TRANSFER":
        return None
    first_seen = _extract_path(event, ("counterparty", "first_seen"))
    if not isinstance(first_seen, str):
        return None
    ts = event.get("ts")
    if not isinstance(ts, str):
        return None
    event_date = _dhaka_datetime(ts).date()
    seen_date = date.fromisoformat(first_seen)
    return (event_date - seen_date).days


def _fact_counterparty_confirmed_fraud(session: Session, event: dict[str, Any]) -> bool | None:
    if event.get("type") != "TRANSFER":
        return None
    payee_id = _extract_path(event, ("counterparty", "account_id"))
    if not isinstance(payee_id, str):
        return None
    return payee_id in session.confirmed_fraud_payees


def _fact_counterparty_mins_since_beneficiary_add(
    session: Session,
    event: dict[str, Any],
) -> int | None:
    if event.get("type") != "TRANSFER":
        return None
    cust_id = _extract_path(event, ("customer", "id"))
    payee_id = _extract_path(event, ("counterparty", "account_id"))
    ts = event.get("ts")
    if cust_id is None or payee_id is None or not isinstance(ts, str):
        return None

    for prev in reversed(session.history):
        if prev.get("type") != "BENEFICIARY_ADD":
            continue
        prev_cust = _extract_path(prev, ("customer", "id"))
        prev_ben = _extract_path(prev, ("beneficiary", "account_id"))
        if prev_cust is None or prev_ben is None:
            continue
        if _strict_eq(prev_cust, cust_id) and _strict_eq(prev_ben, payee_id):
            prev_ts = prev.get("ts")
            if not isinstance(prev_ts, str):
                continue
            return (parse_ts_seconds(ts) - parse_ts_seconds(prev_ts)) // 60
    return None


_BUILTIN_FACT_FUNCS: dict[str, Callable[[Session, dict[str, Any]], Any]] = {
    "account.balance": _fact_account_balance,
    "txn.hour": _fact_txn_hour,
    "txn.geo_is_home": _fact_txn_geo_is_home,
    "txn.amount_pct_of_monthly_avg": _fact_txn_amount_pct_of_monthly_avg,
    "counterparty.is_new": _fact_counterparty_is_new,
    "counterparty.first_seen_days": _fact_counterparty_first_seen_days,
    "counterparty.confirmed_fraud": _fact_counterparty_confirmed_fraud,
    "counterparty.mins_since_beneficiary_add": _fact_counterparty_mins_since_beneficiary_add,
}

BUILTIN_FACT_NAMES: frozenset[str] = frozenset(_BUILTIN_FACT_FUNCS.keys())
KNOWN_FACT_NAMES: frozenset[str] = BUILTIN_FACT_NAMES | FEATURE_NAMES


# ---------------------------------------------------------------------------
# Feature computation engine
# ---------------------------------------------------------------------------

def _event_matches_spec(ev: dict[str, Any], spec: FeatureSpec, curr_key: Any) -> bool:
    if ev.get("type") not in spec.event_types:
        return False
    ev_key = _extract_path(ev, spec.join_key)
    if ev_key is None or not _strict_eq(ev_key, curr_key):
        return False
    if spec.predicate is not None and not spec.predicate(ev):
        return False
    return True


def _compute_feature(session: Session, event: dict[str, Any], spec: FeatureSpec) -> Any:
    curr_key = _extract_path(event, spec.join_key)
    if curr_key is None:
        return None

    curr_ts = event.get("ts")
    if not isinstance(curr_ts, str):
        return None

    if spec.agg == "last_value":
        assert spec.target_field is not None
        for prev in reversed(session.history):
            if _event_matches_spec(prev, spec, curr_key):
                return _extract_path(prev, spec.target_field)
        return None

    t_curr = parse_ts_seconds(curr_ts)

    if spec.agg == "mins_since":
        for prev in reversed(session.history):
            if _event_matches_spec(prev, spec, curr_key):
                prev_ts = prev.get("ts")
                if not isinstance(prev_ts, str):
                    continue
                return (t_curr - parse_ts_seconds(prev_ts)) // 60
        return None

    # Windowed aggregations: closed interval [t_curr - W * 60, t_curr]
    assert spec.window_minutes is not None
    window_start = t_curr - spec.window_minutes * 60

    matching: list[dict[str, Any]] = []
    for prev in session.history:
        if not _event_matches_spec(prev, spec, curr_key):
            continue
        prev_ts = prev.get("ts")
        if not isinstance(prev_ts, str):
            continue
        t_prev = parse_ts_seconds(prev_ts)
        if window_start <= t_prev <= t_curr:
            matching.append(prev)

    if spec.include_current and _event_matches_spec(event, spec, curr_key):
        matching.append(event)

    if spec.agg == "count":
        return len(matching)

    if spec.agg == "sum":
        assert spec.target_field is not None
        total = 0
        for ev in matching:
            val = _extract_path(ev, spec.target_field)
            if _is_strict_int(val):
                total += val
        return total

    if spec.agg == "max":
        assert spec.target_field is not None
        best: int | None = None
        for ev in matching:
            val = _extract_path(ev, spec.target_field)
            if _is_strict_int(val) and (best is None or val > best):
                best = val
        return best

    if spec.agg == "distinct_count":
        assert spec.target_field is not None
        seen: set[tuple[type, Any]] = set()
        for ev in matching:
            val = _extract_path(ev, spec.target_field)
            if val is not None:
                seen.add((type(val), val))
        return len(seen)

    return None


def compute_fact(session: Session, event: dict[str, Any], fact_name: str) -> Any:
    """Compute a single built-in fact or `f.*` feature for `event` against `session`.

    Returns `None` for any missing, inapplicable, or undefined fact/feature.
    """
    builtin_fn = _BUILTIN_FACT_FUNCS.get(fact_name)
    if builtin_fn is not None:
        return builtin_fn(session, event)

    spec = FEATURE_SPECS.get(fact_name)
    if spec is not None:
        return _compute_feature(session, event, spec)

    return None


def compute_facts(
    session: Session,
    event: dict[str, Any],
    fact_names: Iterable[str],
) -> dict[str, Any]:
    """Compute a mapping of `fact_name -> value` for all requested built-in/feature names."""
    return {name: compute_fact(session, event, name) for name in fact_names}
