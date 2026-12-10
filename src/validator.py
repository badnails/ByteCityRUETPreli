"""Strict request schema validation for Night Watch POST /decide."""

from __future__ import annotations

from collections.abc import Mapping, Set as AbstractSet
from datetime import date, datetime
import json
import re
from typing import Any

# Error codes (Problem Statement §8.4)
ERR_MALFORMED_JSON = "MALFORMED_JSON"
ERR_MISSING_FIELD = "MISSING_FIELD"
ERR_INVALID_FIELD = "INVALID_FIELD"
ERR_UNKNOWN_TYPE = "UNKNOWN_TYPE"
ERR_UNKNOWN_SESSION = "UNKNOWN_SESSION"
ERR_UNKNOWN_ACCOUNT = "UNKNOWN_ACCOUNT"

# Event types (Problem Statement §7.3)
EVENT_TYPES: frozenset[str] = frozenset(
    {
        "ANALYST_VERDICT",
        "BENEFICIARY_ADD",
        "BILL_PAY",
        "CARD_TXN",
        "DEVICE_CHANGE",
        "LOGIN",
        "MFS_CASHOUT",
        "PASSWORD_RESET",
        "REMITTANCE_IN",
        "RULES_UPDATE",
        "SALARY_CREDIT",
        "SESSION_END",
        "SESSION_START",
        "SIM_SWAP",
        "TRANSFER",
    }
)

MONEY_IN_TYPES: frozenset[str] = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT_TYPES: frozenset[str] = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
MONEY_EVENT_TYPES: frozenset[str] = MONEY_IN_TYPES | MONEY_OUT_TYPES

# Exact enums (Problem Statement §7.4–§7.5)
RAILS: frozenset[str] = frozenset({"NPSB", "BEFTN", "RTGS", "INTERNAL"})
ENTRY_MODES: frozenset[str] = frozenset({"ONLINE", "POS"})
VERDICTS: frozenset[str] = frozenset({"FRAUD", "LEGIT"})
CUSTOMER_SEGMENTS: frozenset[str] = frozenset(
    {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
)
CUSTOMER_AGE_BANDS: frozenset[str] = frozenset({"18-25", "26-35", "36-45", "46-59", "60+"})

_TIMESTAMP_RE = re.compile(
    r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\+06:00\Z"
)
_DATE_RE = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")


class ValidationError(Exception):
    """Raised when a /decide request violates the HTTP 400 validation rules."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _reject_json_constant(constant: str) -> Any:
    raise ValueError(f"Non-standard JSON constant: {constant}")


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_strict_bool(value: Any) -> bool:
    return isinstance(value, bool)


def _is_valid_timestamp(value: Any) -> bool:
    if not isinstance(value, str) or not _TIMESTAMP_RE.match(value):
        return False
    try:
        datetime(
            int(value[0:4]),
            int(value[5:7]),
            int(value[8:10]),
            int(value[11:13]),
            int(value[14:16]),
            int(value[17:19]),
        )
    except ValueError:
        return False
    return True


def _is_valid_date(value: Any) -> bool:
    if not isinstance(value, str) or not _DATE_RE.match(value):
        return False
    try:
        date(int(value[0:4]), int(value[5:7]), int(value[8:10]))
    except ValueError:
        return False
    return True


def _require_field(obj: dict[str, Any], key: str) -> Any:
    if key not in obj or obj[key] is None:
        raise ValidationError(ERR_MISSING_FIELD)
    return obj[key]


def _require_str(obj: dict[str, Any], key: str) -> str:
    value = _require_field(obj, key)
    if not isinstance(value, str):
        raise ValidationError(ERR_INVALID_FIELD)
    return value


def _require_enum(obj: dict[str, Any], key: str, allowed: frozenset[str]) -> str:
    value = _require_str(obj, key)
    if value not in allowed:
        raise ValidationError(ERR_INVALID_FIELD)
    return value


def _require_int_min(obj: dict[str, Any], key: str, minimum: int) -> int:
    value = _require_field(obj, key)
    if not _is_strict_int(value) or value < minimum:
        raise ValidationError(ERR_INVALID_FIELD)
    return value


def _require_bool(obj: dict[str, Any], key: str) -> bool:
    value = _require_field(obj, key)
    if not _is_strict_bool(value):
        raise ValidationError(ERR_INVALID_FIELD)
    return value


def _require_timestamp(obj: dict[str, Any], key: str) -> str:
    value = _require_field(obj, key)
    if not _is_valid_timestamp(value):
        raise ValidationError(ERR_INVALID_FIELD)
    return value


def _require_dict(obj: dict[str, Any], key: str) -> dict[str, Any]:
    value = _require_field(obj, key)
    if not isinstance(value, dict):
        raise ValidationError(ERR_INVALID_FIELD)
    return value


def _validate_optional_memo(obj: dict[str, Any]) -> None:
    if "memo" not in obj or obj["memo"] is None:
        return
    if not isinstance(obj["memo"], str):
        raise ValidationError(ERR_INVALID_FIELD)


def _validate_customer(obj: dict[str, Any]) -> None:
    customer = _require_dict(obj, "customer")
    _require_str(customer, "id")
    _require_enum(customer, "segment", CUSTOMER_SEGMENTS)
    _require_enum(customer, "age_band", CUSTOMER_AGE_BANDS)
    _require_int_min(customer, "account_age_days", 0)
    _require_int_min(customer, "last_active_days", 0)
    _require_int_min(customer, "avg_monthly_out", 0)
    _require_str(customer, "home_geo")


def _validate_counterparty(obj: dict[str, Any]) -> dict[str, Any]:
    counterparty = _require_dict(obj, "counterparty")
    _require_str(counterparty, "account_id")
    _require_str(counterparty, "bank")
    _require_str(counterparty, "name")
    if "first_seen" not in counterparty:
        raise ValidationError(ERR_MISSING_FIELD)
    first_seen = counterparty["first_seen"]
    if first_seen is not None and not _is_valid_date(first_seen):
        raise ValidationError(ERR_INVALID_FIELD)
    return counterparty


def _validate_beneficiary(obj: dict[str, Any]) -> None:
    beneficiary = _require_dict(obj, "beneficiary")
    _require_str(beneficiary, "account_id")
    _require_str(beneficiary, "bank")
    _require_str(beneficiary, "name")


def _validate_merchant(obj: dict[str, Any]) -> None:
    merchant = _require_dict(obj, "merchant")
    _require_str(merchant, "id")
    _require_str(merchant, "category")
    _require_str(merchant, "country")


def _validate_config(obj: dict[str, Any]) -> None:
    config = _require_dict(obj, "config")
    _require_timestamp(config, "night_start")
    _require_timestamp(config, "night_end")
    _require_int_min(config, "hold_capacity_per_hour", 0)
    _require_int_min(config, "gap_timeout_ms", 0)

    accounts = _require_field(config, "accounts")
    if not isinstance(accounts, list):
        raise ValidationError(ERR_INVALID_FIELD)
    for account in accounts:
        if not isinstance(account, dict):
            raise ValidationError(ERR_INVALID_FIELD)
        _require_str(account, "account_id")
        _require_str(account, "customer_id")
        _require_int_min(account, "balance", 0)

    # Rulesets are guaranteed well-formed; only verify the field is present and a JSON object.
    _require_dict(config, "rules")


def parse_json_body(raw_body: bytes | str) -> dict[str, Any]:
    """Parse raw request body as a strict JSON object."""
    try:
        payload: Any = json.loads(raw_body, parse_constant=_reject_json_constant)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValidationError(ERR_MALFORMED_JSON) from exc

    if not isinstance(payload, dict):
        raise ValidationError(ERR_MALFORMED_JSON)
    return payload


def validate_event(
    payload: Any,
    session_accounts: Mapping[str, AbstractSet[str]],
) -> dict[str, Any]:
    """Validate a parsed event dict against §7 schemas and session/account state."""
    if not isinstance(payload, dict):
        raise ValidationError(ERR_MALFORMED_JSON)

    # Envelope validation (§7.2)
    session_id = _require_str(payload, "session_id")
    _require_int_min(payload, "seq", 1)
    event_type = _require_str(payload, "type")
    _require_timestamp(payload, "ts")
    _require_timestamp(payload, "received_at")

    if event_type not in EVENT_TYPES:
        raise ValidationError(ERR_UNKNOWN_TYPE)

    # Event-specific validation (§7.3–§7.7)
    if event_type == "SESSION_START":
        if payload["seq"] != 1:
            raise ValidationError(ERR_INVALID_FIELD)
        _validate_config(payload)
    elif event_type == "SESSION_END":
        pass
    elif event_type == "RULES_UPDATE":
        # Rulesets are guaranteed well-formed; do not validate inside `rules`.
        _require_dict(payload, "rules")
    elif event_type == "ANALYST_VERDICT":
        _require_int_min(payload, "ref_seq", 1)
        _require_enum(payload, "verdict", VERDICTS)
    elif event_type == "BENEFICIARY_ADD":
        _validate_customer(payload)
        _validate_beneficiary(payload)
    elif event_type == "SIM_SWAP":
        _validate_customer(payload)
    elif event_type == "LOGIN":
        _validate_customer(payload)
        _require_str(payload, "device_id")
        _require_str(payload, "geo")
        _require_bool(payload, "success")
    elif event_type == "DEVICE_CHANGE":
        _validate_customer(payload)
        _require_str(payload, "old_device_id")
        _require_str(payload, "new_device_id")
    elif event_type == "PASSWORD_RESET":
        _validate_customer(payload)
        _require_str(payload, "device_id")
        _require_str(payload, "method")
    elif event_type == "BILL_PAY":
        _validate_customer(payload)
        _require_str(payload, "account_id")
        _require_int_min(payload, "amount", 1)
        _require_str(payload, "biller_category")
    elif event_type == "CARD_TXN":
        _validate_customer(payload)
        _require_str(payload, "account_id")
        _require_int_min(payload, "amount", 1)
        _require_str(payload, "card_id")
        _validate_merchant(payload)
        _require_enum(payload, "entry_mode", ENTRY_MODES)
    elif event_type == "MFS_CASHOUT":
        _validate_customer(payload)
        _require_str(payload, "account_id")
        _require_int_min(payload, "amount", 1)
        _require_str(payload, "agent_id")
        _require_str(payload, "geo")
        _validate_optional_memo(payload)
    elif event_type == "REMITTANCE_IN":
        _validate_customer(payload)
        _require_str(payload, "account_id")
        _require_int_min(payload, "amount", 1)
        _require_str(payload, "source_country")
    elif event_type == "SALARY_CREDIT":
        _validate_customer(payload)
        _require_str(payload, "account_id")
        _require_int_min(payload, "amount", 1)
        _require_str(payload, "source")
    elif event_type == "TRANSFER":
        _validate_customer(payload)
        _require_str(payload, "account_id")
        _require_int_min(payload, "amount", 1)
        _require_enum(payload, "rail", RAILS)
        _require_str(payload, "device_id")
        _require_str(payload, "geo")
        _validate_counterparty(payload)
        _validate_optional_memo(payload)

    # Session & account validation (§8.4)
    if event_type != "SESSION_START":
        if session_id not in session_accounts:
            raise ValidationError(ERR_UNKNOWN_SESSION)

        if event_type in MONEY_EVENT_TYPES:
            known_accounts = session_accounts[session_id]
            if payload["account_id"] not in known_accounts:
                raise ValidationError(ERR_UNKNOWN_ACCOUNT)
            if event_type == "TRANSFER" and payload["rail"] == "INTERNAL":
                if payload["counterparty"]["account_id"] not in known_accounts:
                    raise ValidationError(ERR_UNKNOWN_ACCOUNT)

    return payload


def validate_request(
    raw_body: bytes | str,
    session_accounts: Mapping[str, AbstractSet[str]],
) -> dict[str, Any]:
    """Parse and validate a raw /decide request body."""
    payload = parse_json_body(raw_body)
    return validate_event(payload, session_accounts)
