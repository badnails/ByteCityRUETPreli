"""In-memory per-session state store for Night Watch."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Mapping, Set as AbstractSet
from dataclasses import dataclass, field
from typing import Any

from src.ledger import AccountState, HoldRecord, init_accounts

DEFAULT_GAP_TIMEOUT_MS = 1500

ProcessedEntry = tuple[str, int, dict[str, Any]]  # (canonical_payload, status_code, response_body)


@dataclass
class Session:
    """Isolated runtime state for a single Night Watch session."""

    session_id: str
    config: dict[str, Any]
    gap_timeout_ms: int = DEFAULT_GAP_TIMEOUT_MS
    accounts: dict[str, AccountState] = field(default_factory=dict)
    account_ids: frozenset[str] = field(default_factory=frozenset)

    # Ledger, active ruleset, and processed event history
    holds: dict[int, HoldRecord] = field(default_factory=dict)
    hold_counts_by_hour: dict[str, int] = field(default_factory=dict)
    confirmed_fraud_payees: set[str] = field(default_factory=set)
    history: list[dict[str, Any]] = field(default_factory=list)
    events_by_seq: dict[int, dict[str, Any]] = field(default_factory=dict)
    active_rules: dict[str, Any] = field(default_factory=dict)

    # Sequencer & idempotency state
    next_seq: int = 1
    processed: dict[int, ProcessedEntry] = field(default_factory=dict)
    condition: asyncio.Condition = field(default_factory=asyncio.Condition)

    # Internal OOO buffer & gap-timer coordination (guarded by `condition`)
    in_flight_seq: int | None = None
    in_flight_payload: str | None = None
    waiting: dict[int, str] = field(default_factory=dict)
    waiting_counts: dict[int, int] = field(default_factory=dict)
    gap_target_seq: int | None = None
    gap_deadline: float | None = None

    @classmethod
    def from_start_event(cls, payload: dict[str, Any]) -> Session:
        """Create a new Session initialized from a validated SESSION_START payload."""
        config = payload["config"]
        gap_timeout_ms = config.get("gap_timeout_ms", DEFAULT_GAP_TIMEOUT_MS)
        accounts = init_accounts(config["accounts"])
        raw_rules = config["rules"]
        default_rule = (
            raw_rules["default"]
            if isinstance(raw_rules, dict) and "default" in raw_rules
            else {"decision": "APPROVE", "reason": "NONE"}
        )
        initial_rules: dict[str, Any] = {
            "version": raw_rules.get("version", "") if isinstance(raw_rules, dict) else "",
            "default": default_rule,
            "rules": [],
        }
        return cls(
            session_id=payload["session_id"],
            config=config,
            gap_timeout_ms=gap_timeout_ms,
            accounts=accounts,
            account_ids=frozenset(accounts.keys()),
            active_rules=initial_rules,
        )


class _SessionAccountsView(Mapping[str, AbstractSet[str]]):
    """Read-only Mapping[session_id, AbstractSet[account_id]] view backed by SessionStore."""

    def __init__(self, sessions: dict[str, Session]) -> None:
        self._sessions = sessions

    def __getitem__(self, session_id: str) -> AbstractSet[str]:
        return self._sessions[session_id].account_ids

    def __iter__(self) -> Iterator[str]:
        return iter(self._sessions)

    def __len__(self) -> int:
        return len(self._sessions)

    def __contains__(self, session_id: object) -> bool:
        return session_id in self._sessions


class SessionStore:
    """In-memory per-session state registry keyed by session_id."""

    def __init__(self) -> None:
        self._sessions: dict[str, Session] = {}
        self._accounts_view = _SessionAccountsView(self._sessions)

    @property
    def session_accounts(self) -> Mapping[str, AbstractSet[str]]:
        """Read-only session_id -> account_ids view for request validation."""
        return self._accounts_view

    def get(self, session_id: str) -> Session | None:
        return self._sessions.get(session_id)

    def get_or_create_for_start(self, start_payload: dict[str, Any]) -> Session:
        """Return existing session or create a new one from a validated SESSION_START event."""
        session_id: str = start_payload["session_id"]
        session = self._sessions.get(session_id)
        if session is None:
            session = Session.from_start_event(start_payload)
            self._sessions[session_id] = session
        return session

    def clear(self) -> None:
        self._sessions.clear()

    def __contains__(self, session_id: object) -> bool:
        return session_id in self._sessions

    def __len__(self) -> int:
        return len(self._sessions)
