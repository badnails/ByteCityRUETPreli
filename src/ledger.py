"""Per-session bank ledger state and mutations for Night Watch."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

HoldStatus = Literal["OPEN", "FRAUD", "LEGIT"]


@dataclass
class AccountState:
    """Mutable ledger state for a single Byte City Bank account within a session."""

    account_id: str
    customer_id: str
    available_balance: int
    frozen: bool = False


@dataclass
class HoldRecord:
    """Reservation record for a money-out event that received a HOLD decision."""

    account_id: str
    amount: int
    is_internal: bool = False
    receiver_account_id: str | None = None
    status: HoldStatus = "OPEN"


def dhaka_hour_key(ts: str) -> str:
    """Extract the Dhaka clock hour key (`YYYY-MM-DDTHH`) from a `+06:00` timestamp."""
    return ts[:13]


def init_accounts(raw_accounts: list[dict[str, Any]]) -> dict[str, AccountState]:
    """Initialize account states from `SESSION_START` `config.accounts`."""
    return {
        acct["account_id"]: AccountState(
            account_id=acct["account_id"],
            customer_id=acct["customer_id"],
            available_balance=acct["balance"],
            frozen=False,
        )
        for acct in raw_accounts
    }


def credit_account(accounts: dict[str, AccountState], account_id: str, amount: int) -> int:
    """Credit incoming funds to an account (succeeds even if the account is frozen)."""
    account = accounts[account_id]
    account.available_balance += amount
    return account.available_balance


def freeze_account(accounts: dict[str, AccountState], account_id: str) -> None:
    """Permanently freeze an account for the rest of the night."""
    accounts[account_id].frozen = True


def try_consume_hold_capacity(
    hold_counts_by_hour: dict[str, int],
    ts: str,
    capacity_per_hour: int,
) -> bool:
    """Attempt to reserve one analyst hold slot for the event's Dhaka clock hour.

    Returns True and increments the counter if capacity remains; otherwise returns False
    without modifying the counter.
    """
    hour_key = dhaka_hour_key(ts)
    current = hold_counts_by_hour.get(hour_key, 0)
    if current >= capacity_per_hour:
        return False
    hold_counts_by_hour[hour_key] = current + 1
    return True


def apply_approved_money_out(
    accounts: dict[str, AccountState],
    event: dict[str, Any],
) -> int:
    """Debit sender and immediately credit receiver if this is an INTERNAL transfer."""
    account_id: str = event["account_id"]
    amount: int = event["amount"]
    accounts[account_id].available_balance -= amount

    if event["type"] == "TRANSFER" and event["rail"] == "INTERNAL":
        receiver_id: str = event["counterparty"]["account_id"]
        accounts[receiver_id].available_balance += amount

    return accounts[account_id].available_balance


def apply_held_money_out(
    accounts: dict[str, AccountState],
    holds: dict[int, HoldRecord],
    event: dict[str, Any],
) -> int:
    """Reserve funds from sender and record an OPEN hold keyed by event `seq`."""
    seq: int = event["seq"]
    account_id: str = event["account_id"]
    amount: int = event["amount"]
    is_internal = event["type"] == "TRANSFER" and event["rail"] == "INTERNAL"
    receiver_id: str | None = event["counterparty"]["account_id"] if is_internal else None

    accounts[account_id].available_balance -= amount
    holds[seq] = HoldRecord(
        account_id=account_id,
        amount=amount,
        is_internal=is_internal,
        receiver_account_id=receiver_id,
        status="OPEN",
    )
    return accounts[account_id].available_balance


def apply_analyst_verdict(
    accounts: dict[str, AccountState],
    holds: dict[int, HoldRecord],
    confirmed_fraud_payees: set[str],
    events_by_seq: dict[int, dict[str, Any]],
    ref_seq: int,
    verdict: str,
) -> None:
    """Apply an ANALYST_VERDICT to any open hold and confirmed-fraud payee registry."""
    ref_event = events_by_seq.get(ref_seq)
    if ref_event is None:
        return

    hold = holds.get(ref_seq)
    if hold is not None and hold.status == "OPEN":
        if verdict == "FRAUD":
            accounts[hold.account_id].available_balance += hold.amount
            hold.status = "FRAUD"
        elif verdict == "LEGIT":
            hold.status = "LEGIT"
            if hold.is_internal and hold.receiver_account_id is not None:
                accounts[hold.receiver_account_id].available_balance += hold.amount

    if verdict == "FRAUD" and ref_event["type"] == "TRANSFER":
        confirmed_fraud_payees.add(ref_event["counterparty"]["account_id"])
