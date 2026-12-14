"""Domain models for persistent payment reservations."""

from dataclasses import dataclass
from enum import StrEnum


class ReservationStatus(StrEnum):
    """Supported financial reservation states."""

    RESERVED = "RESERVED"
    CONFIRMED = "CONFIRMED"
    RELEASED = "RELEASED"


class ReservationError(RuntimeError):
    """Raised when a financial reservation operation is invalid."""


class FinancialExecutionBlockedError(ReservationError):
    """Raised when financial execution is not currently safe."""


@dataclass(frozen=True, slots=True)
class PaymentReservation:
    """Immutable snapshot of a persistent financial reservation."""

    reservation_id: str
    task_id: str
    payment_id: str | None
    amount_units: int
    status: ReservationStatus
    created_at: int
    updated_at: int
    signing_started: bool = False
