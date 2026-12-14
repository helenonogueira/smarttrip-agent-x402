"""Tests for atomic association of payment authorizations."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier
from time import time
from typing import Any

import pytest
from buyer.services.operational_repository import (
    OperationalRepository,
)
from buyer.services.payment_receipt_validator import (
    PaymentReceiptValidationError,
)
from buyer.services.payment_reconciliation import (
    PaymentReconciliationError,
    RpcCall,
)
from buyer.services.payment_trace import (
    PaymentTrace,
    PaymentTraceError,
)
from buyer.services.reservation_models import (
    FinancialExecutionBlockedError,
    PaymentReservation,
    ReservationError,
    ReservationStatus,
)
from buyer.services.signing_policy import SignedAuthorization
from buyer.services.task_models import Task, TaskStatus

RESOURCE_URL = "http://localhost:3001/bilheteria/cotacoes"


@pytest.fixture
def database_path(tmp_path: Path) -> Path:
    return tmp_path / "smarttrip.sqlite3"


@pytest.fixture
def repository(
    database_path: Path,
) -> OperationalRepository:
    return OperationalRepository(database_path)


@pytest.fixture
def task(repository: OperationalRepository) -> Task:
    created = repository.create(
        Task.create(
            user_id="user-001",
            prompt="Plan a boat trip in Salvador.",
            budget_limit_units=50_000,
        )
    )

    return repository.transition(
        task_id=created.task_id,
        user_id=created.user_id,
        target=TaskStatus.RUNNING,
    )


@pytest.fixture
def reservation(
    repository: OperationalRepository,
    task: Task,
) -> PaymentReservation:
    return repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=30_000,
    )


@pytest.fixture
def started(
    repository: OperationalRepository,
    task: Task,
    reservation: PaymentReservation,
) -> PaymentReservation:
    return repository.begin_signing(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
    )


@pytest.fixture
def signed() -> SignedAuthorization:
    return SignedAuthorization(
        sender="0x" + "11" * 20,
        recipient="0x" + "22" * 20,
        amount_units=30_000,
        valid_after=0,
        valid_before=int(time()) + 300,
        nonce=b"\x01" * 32,
        signature=b"\x01" * 64 + b"\x1b",
    )


def count_traces(database_path: Path) -> int:
    connection = sqlite3.connect(database_path)

    try:
        return int(
            connection.execute("SELECT COUNT(*) FROM payment_traces").fetchone()[0]
        )
    finally:
        connection.close()


def test_attach_signed_payment(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    signed: SignedAuthorization,
) -> None:
    trace = repository.attach_signed_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        resource_url=RESOURCE_URL,
        signed=signed,
    )

    stored = repository.get_reservation(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    assert trace.status == "SIGNED"
    assert trace.amount_units == 30_000
    assert stored.payment_id == trace.payment_id
    assert stored.signing_started is True
    assert stored.status is ReservationStatus.RESERVED

    budget = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert budget.confirmed_units == 0
    assert budget.pending_units == 30_000
    assert budget.available_units == 20_000


def test_attach_requires_signing_intent(
    repository: OperationalRepository,
    task: Task,
    reservation: PaymentReservation,
    signed: SignedAuthorization,
) -> None:
    with pytest.raises(
        ReservationError,
        match="Signing has not been initiated",
    ):
        repository.attach_signed_payment(
            reservation_id=reservation.reservation_id,
            user_id=task.user_id,
            resource_url=RESOURCE_URL,
            signed=signed,
        )


def test_attach_rejects_amount_mismatch(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    signed: SignedAuthorization,
    database_path: Path,
) -> None:
    with pytest.raises(
        ReservationError,
        match="amount differs",
    ):
        repository.attach_signed_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
            resource_url=RESOURCE_URL,
            signed=replace(
                signed,
                amount_units=20_000,
            ),
        )

    assert count_traces(database_path) == 0

    assert (
        repository.get_reservation(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
        )
        == started
    )


def test_other_user_cannot_attach_payment(
    repository: OperationalRepository,
    started: PaymentReservation,
    signed: SignedAuthorization,
) -> None:
    with pytest.raises(ReservationError):
        repository.attach_signed_payment(
            reservation_id=started.reservation_id,
            user_id="user-002",
            resource_url=RESOURCE_URL,
            signed=signed,
        )


def test_payment_cannot_be_attached_twice(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    signed: SignedAuthorization,
    database_path: Path,
) -> None:
    repository.attach_signed_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        resource_url=RESOURCE_URL,
        signed=signed,
    )

    with pytest.raises(FinancialExecutionBlockedError):
        repository.attach_signed_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
            resource_url=RESOURCE_URL,
            signed=replace(
                signed,
                nonce=b"\x02" * 32,
            ),
        )

    assert count_traces(database_path) == 1


def test_attachment_survives_restart(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    signed: SignedAuthorization,
    database_path: Path,
) -> None:
    trace = repository.attach_signed_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        resource_url=RESOURCE_URL,
        signed=signed,
    )

    reopened = OperationalRepository(database_path)

    stored = reopened.get_reservation(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    assert stored.payment_id == trace.payment_id
    assert stored.signing_started is True


def test_failed_attachment_rolls_back_trace(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    signed: SignedAuthorization,
    database_path: Path,
) -> None:
    connection = sqlite3.connect(database_path)

    try:
        connection.execute(
            """
            CREATE TRIGGER reject_attachment
            BEFORE UPDATE OF payment_id
            ON payment_reservations
            BEGIN
                SELECT RAISE(ABORT, 'Simulated failure');
            END
            """
        )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(sqlite3.IntegrityError):
        repository.attach_signed_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
            resource_url=RESOURCE_URL,
            signed=signed,
        )

    assert count_traces(database_path) == 0

    assert (
        repository.get_reservation(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
        )
        == started
    )

    budget = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert budget.pending_units == 30_000


def test_submit_reserved_payment(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    signed: SignedAuthorization,
) -> None:
    trace = repository.attach_signed_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        resource_url=RESOURCE_URL,
        signed=signed,
    )

    submitted = repository.submit_reserved_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    assert submitted.payment_id == trace.payment_id
    assert submitted.status == "SUBMITTED"

    budget = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert budget.pending_units == 30_000
    assert budget.confirmed_units == 0


def test_submission_requires_attached_payment(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
) -> None:
    with pytest.raises(ReservationError):
        repository.submit_reserved_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
        )


def test_payment_cannot_be_submitted_twice(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    signed: SignedAuthorization,
) -> None:
    repository.attach_signed_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        resource_url=RESOURCE_URL,
        signed=signed,
    )

    repository.submit_reserved_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    with pytest.raises(ReservationError):
        repository.submit_reserved_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
        )


def test_other_user_cannot_submit_payment(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    signed: SignedAuthorization,
) -> None:
    repository.attach_signed_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        resource_url=RESOURCE_URL,
        signed=signed,
    )

    with pytest.raises(ReservationError):
        repository.submit_reserved_payment(
            reservation_id=started.reservation_id,
            user_id="user-002",
        )


def test_expired_authorization_cannot_be_submitted(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    signed: SignedAuthorization,
    database_path: Path,
) -> None:
    trace = repository.attach_signed_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        resource_url=RESOURCE_URL,
        signed=signed,
    )

    connection = sqlite3.connect(database_path)

    try:
        connection.execute(
            """
            UPDATE payment_traces
            SET valid_before = ?
            WHERE payment_id = ?
            """,
            (int(time()) - 1, trace.payment_id),
        )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(ReservationError):
        repository.submit_reserved_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
        )

    budget = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert budget.pending_units == 30_000
    assert budget.confirmed_units == 0


@pytest.fixture
def submitted(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    signed: SignedAuthorization,
) -> PaymentTrace:
    repository.attach_signed_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        resource_url=RESOURCE_URL,
        signed=signed,
    )

    return repository.submit_reserved_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )


@pytest.fixture
def raw_receipt(
    submitted: PaymentTrace,
) -> dict[str, Any]:
    return {
        "success": True,
        "network": submitted.network,
        "payer": submitted.payer,
        "transaction": "0x" + "ab" * 32,
        "amount": str(submitted.amount_units),
    }


def financial_snapshot(
    database_path: Path,
) -> tuple[list[tuple[Any, ...]], ...]:
    connection = sqlite3.connect(database_path)

    try:
        return (
            connection.execute("SELECT * FROM tasks ORDER BY task_id").fetchall(),
            connection.execute(
                """
                SELECT *
                FROM payment_reservations
                ORDER BY reservation_id
                """
            ).fetchall(),
            connection.execute(
                """
                SELECT *
                FROM payment_traces
                ORDER BY payment_id
                """
            ).fetchall(),
            connection.execute(
                """
                SELECT *
                FROM payment_execution_guard
                ORDER BY id
                """
            ).fetchall(),
        )
    finally:
        connection.close()


def test_confirm_reserved_payment(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    submitted: PaymentTrace,
    raw_receipt: dict[str, Any],
    database_path: Path,
) -> None:
    settled = repository.confirm_reserved_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        raw_receipt=raw_receipt,
    )

    assert settled.payment_id == submitted.payment_id
    assert settled.status == "SETTLED"
    assert settled.transaction_hash == raw_receipt["transaction"]
    assert settled.reported_amount_units == 30_000

    reservation = repository.get_reservation(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    assert reservation.status is ReservationStatus.CONFIRMED

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.budget_limit_units == 50_000
    assert stored.confirmed_units == 30_000
    assert stored.pending_units == 0
    assert stored.available_units == 20_000

    snapshot = financial_snapshot(database_path)

    assert len(snapshot[3]) == 1
    assert snapshot[3][0][1] == submitted.payment_id


def test_confirmation_cannot_be_repeated(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    raw_receipt: dict[str, Any],
    database_path: Path,
) -> None:
    repository.confirm_reserved_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        raw_receipt=raw_receipt,
    )

    before = financial_snapshot(database_path)

    with pytest.raises(ReservationError):
        repository.confirm_reserved_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
            raw_receipt=raw_receipt,
        )

    assert financial_snapshot(database_path) == before


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("success", False),
        ("success", 1),
        ("network", "eip155:1"),
        ("payer", "0x" + "99" * 20),
        ("transaction", "invalid"),
        ("transaction", "0x" + "00" * 32),
        ("amount", "20000"),
        ("amount", 30_000),
        ("errorReason", "settlement_failed"),
    ],
)
def test_invalid_receipt_preserves_financial_state(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    raw_receipt: dict[str, Any],
    database_path: Path,
    field: str,
    value: object,
) -> None:
    raw_receipt[field] = value

    before = financial_snapshot(database_path)

    with pytest.raises(PaymentReceiptValidationError):
        repository.confirm_reserved_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
            raw_receipt=raw_receipt,
        )

    assert financial_snapshot(database_path) == before


def test_receipt_without_optional_amount(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    raw_receipt: dict[str, Any],
) -> None:
    del raw_receipt["amount"]

    settled = repository.confirm_reserved_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        raw_receipt=raw_receipt,
    )

    assert settled.reported_amount_units is None

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.confirmed_units == 30_000
    assert stored.pending_units == 0


def test_other_user_cannot_confirm_payment(
    repository: OperationalRepository,
    started: PaymentReservation,
    raw_receipt: dict[str, Any],
    database_path: Path,
) -> None:
    before = financial_snapshot(database_path)

    with pytest.raises(ReservationError):
        repository.confirm_reserved_payment(
            reservation_id=started.reservation_id,
            user_id="user-002",
            raw_receipt=raw_receipt,
        )

    assert financial_snapshot(database_path) == before


def test_confirmation_survives_restart(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    raw_receipt: dict[str, Any],
    database_path: Path,
) -> None:
    repository.confirm_reserved_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        raw_receipt=raw_receipt,
    )

    reopened = OperationalRepository(database_path)

    stored = reopened.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    reservation = reopened.get_reservation(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    assert stored.confirmed_units == 30_000
    assert stored.pending_units == 0
    assert reservation.status is ReservationStatus.CONFIRMED

    with pytest.raises(FinancialExecutionBlockedError):
        reopened.reserve(
            task_id=task.task_id,
            user_id=task.user_id,
            amount_units=20_000,
        )


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("payment_traces", "status"),
        ("payment_reservations", "status"),
        ("tasks", "confirmed_units"),
    ],
)
def test_confirmation_rolls_back_all_changes(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    raw_receipt: dict[str, Any],
    database_path: Path,
    table: str,
    column: str,
) -> None:
    connection = sqlite3.connect(database_path)

    try:
        connection.execute(
            f"""
            CREATE TRIGGER reject_confirmation
            BEFORE UPDATE OF {column} ON {table}
            BEGIN
                SELECT RAISE(ABORT, 'Simulated failure');
            END
            """
        )
        connection.commit()
    finally:
        connection.close()

    before = financial_snapshot(database_path)

    with pytest.raises((sqlite3.IntegrityError, PaymentTraceError)):
        repository.confirm_reserved_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
            raw_receipt=raw_receipt,
        )

    assert financial_snapshot(database_path) == before


def test_signed_payment_cannot_be_confirmed(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    signed: SignedAuthorization,
    database_path: Path,
) -> None:
    trace = repository.attach_signed_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        resource_url=RESOURCE_URL,
        signed=signed,
    )

    before = financial_snapshot(database_path)

    with pytest.raises(
        ReservationError,
        match="not awaiting settlement",
    ):
        repository.confirm_reserved_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
            raw_receipt={
                "success": True,
                "network": trace.network,
                "payer": trace.payer,
                "transaction": "0x" + "ab" * 32,
                "amount": "30000",
            },
        )

    assert financial_snapshot(database_path) == before


def test_blocked_task_can_record_settlement(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    raw_receipt: dict[str, Any],
) -> None:
    repository.transition(
        task_id=task.task_id,
        user_id=task.user_id,
        target=TaskStatus.BLOCKED,
    )

    repository.confirm_reserved_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        raw_receipt=raw_receipt,
    )

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.status is TaskStatus.BLOCKED
    assert stored.confirmed_units == 30_000
    assert stored.pending_units == 0


def test_confirmation_rejects_payment_amount_mismatch(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    submitted: PaymentTrace,
    raw_receipt: dict[str, Any],
    database_path: Path,
) -> None:
    connection = sqlite3.connect(database_path)

    try:
        connection.execute(
            """
            UPDATE payment_traces
            SET amount_units = 20000
            WHERE payment_id = ?
            """,
            (submitted.payment_id,),
        )
        connection.commit()
    finally:
        connection.close()

    before = financial_snapshot(database_path)

    with pytest.raises(
        ReservationError,
        match="amount differs",
    ):
        repository.confirm_reserved_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
            raw_receipt=raw_receipt,
        )

    assert financial_snapshot(database_path) == before


def test_confirmation_rejects_pending_payment(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    submitted: PaymentTrace,
    raw_receipt: dict[str, Any],
    database_path: Path,
) -> None:
    connection = sqlite3.connect(database_path)

    try:
        connection.execute(
            """
            UPDATE payment_traces
            SET status = 'PENDING'
            WHERE payment_id = ?
            """,
            (submitted.payment_id,),
        )
        connection.commit()
    finally:
        connection.close()

    before = financial_snapshot(database_path)

    with pytest.raises(ReservationError):
        repository.confirm_reserved_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
            raw_receipt=raw_receipt,
        )

    assert financial_snapshot(database_path) == before


def test_release_unsigned_reservation(
    repository: OperationalRepository,
    task: Task,
    reservation: PaymentReservation,
    database_path: Path,
) -> None:
    released = repository.release_reserved_payment(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
    )

    assert released.status is ReservationStatus.RELEASED
    assert released.payment_id is None
    assert released.signing_started is False

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.confirmed_units == 0
    assert stored.pending_units == 0
    assert stored.available_units == 50_000
    assert count_traces(database_path) == 0


def test_release_signed_payment(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    signed: SignedAuthorization,
    database_path: Path,
) -> None:
    trace = repository.attach_signed_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        resource_url=RESOURCE_URL,
        signed=signed,
    )

    released = repository.release_reserved_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    assert released.status is ReservationStatus.RELEASED
    assert released.payment_id == trace.payment_id

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.confirmed_units == 0
    assert stored.pending_units == 0
    assert stored.available_units == 50_000

    connection = sqlite3.connect(database_path)

    try:
        status = connection.execute(
            """
            SELECT status
            FROM payment_traces
            WHERE payment_id = ?
            """,
            (trace.payment_id,),
        ).fetchone()[0]
    finally:
        connection.close()

    assert status == "CANCELLED"


def test_release_cannot_be_repeated(
    repository: OperationalRepository,
    task: Task,
    reservation: PaymentReservation,
    database_path: Path,
) -> None:
    repository.release_reserved_payment(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
    )

    before = financial_snapshot(database_path)

    with pytest.raises(ReservationError):
        repository.release_reserved_payment(
            reservation_id=reservation.reservation_id,
            user_id=task.user_id,
        )

    assert financial_snapshot(database_path) == before


def test_other_user_cannot_release_reservation(
    repository: OperationalRepository,
    reservation: PaymentReservation,
    database_path: Path,
) -> None:
    before = financial_snapshot(database_path)

    with pytest.raises(ReservationError):
        repository.release_reserved_payment(
            reservation_id=reservation.reservation_id,
            user_id="user-002",
        )

    assert financial_snapshot(database_path) == before


def test_unknown_reservation_cannot_be_released(
    repository: OperationalRepository,
) -> None:
    with pytest.raises(ReservationError):
        repository.release_reserved_payment(
            reservation_id="unknown-reservation",
            user_id="user-001",
        )


def test_uncertain_signing_cannot_be_released(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    database_path: Path,
) -> None:
    before = financial_snapshot(database_path)

    with pytest.raises(
        FinancialExecutionBlockedError,
        match="Signing outcome requires investigation",
    ):
        repository.release_reserved_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
        )

    assert financial_snapshot(database_path) == before


@pytest.mark.parametrize(
    "status",
    [
        "SUBMITTED",
        "PENDING",
        "SETTLED",
        "EXPIRED",
        "CANCELLED",
    ],
)
def test_unsafe_payment_state_cannot_be_released(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    submitted: PaymentTrace,
    database_path: Path,
    status: str,
) -> None:
    connection = sqlite3.connect(database_path)

    try:
        connection.execute(
            """
            UPDATE payment_traces
            SET status = ?
            WHERE payment_id = ?
            """,
            (status, submitted.payment_id),
        )
        connection.commit()
    finally:
        connection.close()

    before = financial_snapshot(database_path)

    with pytest.raises(FinancialExecutionBlockedError):
        repository.release_reserved_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
        )

    assert financial_snapshot(database_path) == before


def test_confirmed_reservation_cannot_be_released(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    raw_receipt: dict[str, Any],
    database_path: Path,
) -> None:
    repository.confirm_reserved_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        raw_receipt=raw_receipt,
    )

    before = financial_snapshot(database_path)

    with pytest.raises(ReservationError):
        repository.release_reserved_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
        )

    assert financial_snapshot(database_path) == before


def test_release_survives_restart(
    repository: OperationalRepository,
    task: Task,
    reservation: PaymentReservation,
    database_path: Path,
) -> None:
    released = repository.release_reserved_payment(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
    )

    reopened = OperationalRepository(database_path)

    assert (
        reopened.get_reservation(
            reservation_id=reservation.reservation_id,
            user_id=task.user_id,
        )
        == released
    )

    stored = reopened.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.pending_units == 0
    assert stored.available_units == 50_000


def test_released_budget_can_be_reserved_again(
    repository: OperationalRepository,
    task: Task,
    reservation: PaymentReservation,
) -> None:
    repository.release_reserved_payment(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
    )

    new_reservation = repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=20_000,
    )

    assert new_reservation.reservation_id != (reservation.reservation_id)

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.confirmed_units == 0
    assert stored.pending_units == 20_000
    assert stored.available_units == 30_000


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("payment_traces", "status"),
        ("payment_reservations", "status"),
        ("tasks", "pending_units"),
    ],
)
def test_release_rolls_back_all_changes(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    signed: SignedAuthorization,
    database_path: Path,
    table: str,
    column: str,
) -> None:
    repository.attach_signed_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        resource_url=RESOURCE_URL,
        signed=signed,
    )

    connection = sqlite3.connect(database_path)

    try:
        connection.execute(
            f"""
            CREATE TRIGGER reject_release
            BEFORE UPDATE OF {column} ON {table}
            BEGIN
                SELECT RAISE(ABORT, 'Simulated failure');
            END
            """
        )
        connection.commit()
    finally:
        connection.close()

    before = financial_snapshot(database_path)

    with pytest.raises(sqlite3.IntegrityError):
        repository.release_reserved_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
        )

    assert financial_snapshot(database_path) == before


def test_blocked_task_can_release_unsigned_reservation(
    repository: OperationalRepository,
    task: Task,
    reservation: PaymentReservation,
) -> None:
    repository.transition(
        task_id=task.task_id,
        user_id=task.user_id,
        target=TaskStatus.BLOCKED,
    )

    repository.release_reserved_payment(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
    )

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.status is TaskStatus.BLOCKED
    assert stored.pending_units == 0
    assert stored.available_units == 50_000


def test_concurrent_submission_and_release(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    signed: SignedAuthorization,
    database_path: Path,
) -> None:
    trace = repository.attach_signed_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        resource_url=RESOURCE_URL,
        signed=signed,
    )

    barrier = Barrier(2)

    def submit() -> str:
        worker = OperationalRepository(database_path)

        barrier.wait(timeout=10)

        try:
            worker.submit_reserved_payment(
                reservation_id=started.reservation_id,
                user_id=task.user_id,
            )
        except ReservationError:
            return "submit-blocked"

        return "submitted"

    def release() -> str:
        worker = OperationalRepository(database_path)

        barrier.wait(timeout=10)

        try:
            worker.release_reserved_payment(
                reservation_id=started.reservation_id,
                user_id=task.user_id,
            )
        except ReservationError:
            return "release-blocked"

        return "released"

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(submit)
        second = executor.submit(release)

        results = {
            first.result(timeout=20),
            second.result(timeout=20),
        }

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    current = repository.get_reservation(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    connection = sqlite3.connect(database_path)

    try:
        payment_status = connection.execute(
            """
            SELECT status
            FROM payment_traces
            WHERE payment_id = ?
            """,
            (trace.payment_id,),
        ).fetchone()[0]
    finally:
        connection.close()

    if results == {"submitted", "release-blocked"}:
        assert stored.pending_units == 30_000
        assert current.status is ReservationStatus.RESERVED
        assert payment_status == "SUBMITTED"

    else:
        assert results == {"submit-blocked", "released"}
        assert stored.pending_units == 0
        assert current.status is ReservationStatus.RELEASED
        assert payment_status == "CANCELLED"

    assert stored.confirmed_units == 0


def test_pending_payment_blocks_task(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    submitted: PaymentTrace,
) -> None:
    pending = repository.mark_reserved_payment_pending(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    assert pending.payment_id == submitted.payment_id
    assert pending.status == "PENDING"

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.status is TaskStatus.BLOCKED
    assert stored.pending_units == 30_000
    assert stored.confirmed_units == 0
    assert stored.available_units == 20_000

    reservation = repository.get_reservation(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    assert reservation.status is ReservationStatus.RESERVED


def test_pending_registration_can_be_repeated(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    submitted: PaymentTrace,
) -> None:
    first = repository.mark_reserved_payment_pending(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    second = repository.mark_reserved_payment_pending(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    assert first.payment_id == second.payment_id
    assert second.status == "PENDING"

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.pending_units == 30_000
    assert stored.confirmed_units == 0


def test_pending_payment_blocks_other_tasks_after_restart(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    submitted: PaymentTrace,
    database_path: Path,
) -> None:
    repository.mark_reserved_payment_pending(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    reopened = OperationalRepository(database_path)

    other = reopened.create(
        Task.create(
            user_id="user-002",
            prompt="Plan another trip.",
        )
    )

    reopened.transition(
        task_id=other.task_id,
        user_id=other.user_id,
        target=TaskStatus.RUNNING,
    )

    with pytest.raises(FinancialExecutionBlockedError):
        reopened.reserve(
            task_id=other.task_id,
            user_id=other.user_id,
            amount_units=10_000,
        )


def test_other_user_cannot_mark_payment_pending(
    repository: OperationalRepository,
    started: PaymentReservation,
    submitted: PaymentTrace,
    database_path: Path,
) -> None:
    before = financial_snapshot(database_path)

    with pytest.raises(ReservationError):
        repository.mark_reserved_payment_pending(
            reservation_id=started.reservation_id,
            user_id="user-002",
        )

    assert financial_snapshot(database_path) == before


def test_signed_payment_cannot_be_marked_pending(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    signed: SignedAuthorization,
) -> None:
    repository.attach_signed_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        resource_url=RESOURCE_URL,
        signed=signed,
    )

    with pytest.raises(ReservationError):
        repository.mark_reserved_payment_pending(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
        )


def test_pending_registration_rolls_back_on_task_failure(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    submitted: PaymentTrace,
    database_path: Path,
) -> None:
    connection = sqlite3.connect(database_path)

    try:
        connection.execute(
            """
            CREATE TRIGGER reject_task_block
            BEFORE UPDATE OF status ON tasks
            BEGIN
                SELECT RAISE(ABORT, 'Simulated failure');
            END
            """
        )
        connection.commit()
    finally:
        connection.close()

    before = financial_snapshot(database_path)

    with pytest.raises(sqlite3.IntegrityError):
        repository.mark_reserved_payment_pending(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
        )

    assert financial_snapshot(database_path) == before


@pytest.fixture
def settled(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    raw_receipt: dict[str, Any],
) -> PaymentTrace:
    return repository.confirm_reserved_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        raw_receipt=raw_receipt,
    )


def test_successful_delivery_releases_guard(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    settled: PaymentTrace,
    database_path: Path,
) -> None:
    repository.complete_payment_delivery(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    assert financial_snapshot(database_path)[3] == []

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.confirmed_units == 30_000
    assert stored.pending_units == 0
    assert stored.available_units == 20_000
    assert stored.status is TaskStatus.RUNNING


def test_next_payment_can_use_remaining_budget(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    settled: PaymentTrace,
) -> None:
    repository.complete_payment_delivery(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    next_reservation = repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=20_000,
    )

    assert next_reservation.amount_units == 20_000

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.confirmed_units == 30_000
    assert stored.pending_units == 20_000
    assert stored.available_units == 0


def test_delivery_cannot_be_completed_twice(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    settled: PaymentTrace,
) -> None:
    repository.complete_payment_delivery(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    with pytest.raises(ReservationError):
        repository.complete_payment_delivery(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
        )


def test_unsettled_payment_cannot_complete_delivery(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    submitted: PaymentTrace,
) -> None:
    with pytest.raises(ReservationError):
        repository.complete_payment_delivery(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
        )


def test_other_user_cannot_complete_delivery(
    repository: OperationalRepository,
    started: PaymentReservation,
    settled: PaymentTrace,
    database_path: Path,
) -> None:
    before = financial_snapshot(database_path)

    with pytest.raises(ReservationError):
        repository.complete_payment_delivery(
            reservation_id=started.reservation_id,
            user_id="user-002",
        )

    assert financial_snapshot(database_path) == before


def test_failed_delivery_preserves_confirmed_spending(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    settled: PaymentTrace,
    database_path: Path,
) -> None:
    blocked = repository.block_failed_delivery(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    assert blocked.status is TaskStatus.BLOCKED
    assert blocked.confirmed_units == 30_000
    assert blocked.pending_units == 0
    assert blocked.available_units == 20_000

    snapshot = financial_snapshot(database_path)

    assert len(snapshot[3]) == 1
    assert snapshot[3][0][1] == settled.payment_id

    with pytest.raises(ReservationError):
        repository.complete_payment_delivery(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
        )


def test_failed_delivery_blocks_other_tasks(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    settled: PaymentTrace,
    database_path: Path,
) -> None:
    repository.block_failed_delivery(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    reopened = OperationalRepository(database_path)

    other = reopened.create(
        Task.create(
            user_id="user-002",
            prompt="Plan another trip.",
        )
    )

    reopened.transition(
        task_id=other.task_id,
        user_id=other.user_id,
        target=TaskStatus.RUNNING,
    )

    with pytest.raises(FinancialExecutionBlockedError):
        reopened.reserve(
            task_id=other.task_id,
            user_id=other.user_id,
            amount_units=10_000,
        )


def test_failed_delivery_registration_can_be_repeated(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    settled: PaymentTrace,
) -> None:
    first = repository.block_failed_delivery(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    second = repository.block_failed_delivery(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    assert first == second


def test_other_user_cannot_block_failed_delivery(
    repository: OperationalRepository,
    started: PaymentReservation,
    settled: PaymentTrace,
    database_path: Path,
) -> None:
    before = financial_snapshot(database_path)

    with pytest.raises(ReservationError):
        repository.block_failed_delivery(
            reservation_id=started.reservation_id,
            user_id="user-002",
        )

    assert financial_snapshot(database_path) == before


def test_completed_delivery_cannot_be_blocked(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    settled: PaymentTrace,
) -> None:
    repository.complete_payment_delivery(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    with pytest.raises(ReservationError):
        repository.block_failed_delivery(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
        )


def test_guard_release_rolls_back_on_failure(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    settled: PaymentTrace,
    database_path: Path,
) -> None:
    connection = sqlite3.connect(database_path)

    try:
        connection.execute(
            """
            CREATE TRIGGER reject_guard_release
            BEFORE DELETE ON payment_execution_guard
            BEGIN
                SELECT RAISE(ABORT, 'Simulated failure');
            END
            """
        )
        connection.commit()
    finally:
        connection.close()

    before = financial_snapshot(database_path)

    with pytest.raises(sqlite3.IntegrityError):
        repository.complete_payment_delivery(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
        )

    assert financial_snapshot(database_path) == before


def make_reconciliation_rpc(
    payment: PaymentTrace,
    *,
    used: bool = False,
    expired: bool = True,
    chain_id: int = 84532,
) -> RpcCall:
    """Simulate a finalized blockchain authorization state."""

    timestamp = payment.valid_before + 60 if expired else payment.valid_before

    block_hash = "0x" + "cd" * 32

    def rpc_call(
        method: str,
        params: list[object],
    ) -> object:
        if method == "eth_chainId":
            assert params == []
            return hex(chain_id)

        if method == "eth_getBlockByNumber":
            assert params == ["finalized", False]

            return {
                "number": hex(1_000_000),
                "timestamp": hex(timestamp),
                "hash": block_hash,
            }

        if method == "eth_call":
            assert params[1] == {
                "blockHash": block_hash,
                "requireCanonical": True,
            }

            return "0x" + format(int(used), "064x")

        raise AssertionError(f"Unexpected RPC method: {method}")

    return rpc_call


def reconciliation_snapshot(
    database_path: Path,
) -> tuple[list[tuple[Any, ...]], ...]:
    connection = sqlite3.connect(database_path)

    try:
        evidence = connection.execute(
            """
            SELECT *
            FROM payment_reconciliations
            ORDER BY payment_id
            """
        ).fetchall()
    finally:
        connection.close()

    return (*financial_snapshot(database_path), evidence)


@pytest.mark.parametrize("mark_pending", [False, True])
def test_reconcile_expired_reserved_payment(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    submitted: PaymentTrace,
    database_path: Path,
    mark_pending: bool,
) -> None:
    if mark_pending:
        repository.mark_reserved_payment_pending(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
        )

    reconciled = repository.reconcile_reserved_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        rpc_call=make_reconciliation_rpc(submitted),
    )

    assert reconciled.payment_id == submitted.payment_id
    assert reconciled.status == "EXPIRED"
    assert reconciled.transaction_hash is None
    assert reconciled.reported_amount_units is None

    reservation = repository.get_reservation(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    assert reservation.status is ReservationStatus.RELEASED
    assert reservation.payment_id == submitted.payment_id

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.status is TaskStatus.BLOCKED
    assert stored.budget_limit_units == 50_000
    assert stored.confirmed_units == 0
    assert stored.pending_units == 0
    assert stored.available_units == 50_000

    connection = sqlite3.connect(database_path)
    connection.row_factory = sqlite3.Row

    try:
        evidence = connection.execute(
            """
            SELECT *
            FROM payment_reconciliations
            WHERE payment_id = ?
            """,
            (submitted.payment_id,),
        ).fetchone()
    finally:
        connection.close()

    assert evidence is not None
    assert evidence["authorization_used"] == 0
    assert evidence["block_number"] == 1_000_000
    assert evidence["nonce"] == submitted.nonce
    assert evidence["block_timestamp"] > submitted.valid_before
    assert evidence["authorization_valid_before"] == submitted.valid_before


@pytest.mark.parametrize(
    ("used", "expired", "chain_id"),
    [
        (True, True, 84532),
        (False, False, 84532),
        (False, True, 1),
    ],
)
def test_invalid_reconciliation_preserves_financial_state(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    submitted: PaymentTrace,
    database_path: Path,
    used: bool,
    expired: bool,
    chain_id: int,
) -> None:
    before = reconciliation_snapshot(database_path)

    with pytest.raises(PaymentReconciliationError):
        repository.reconcile_reserved_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
            rpc_call=make_reconciliation_rpc(
                submitted,
                used=used,
                expired=expired,
                chain_id=chain_id,
            ),
        )

    assert reconciliation_snapshot(database_path) == before


def test_reconciliation_rpc_failure_preserves_state(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    submitted: PaymentTrace,
    database_path: Path,
) -> None:
    def failing_rpc(
        method: str,
        params: list[object],
    ) -> object:
        raise TimeoutError("Simulated RPC timeout")

    before = reconciliation_snapshot(database_path)

    with pytest.raises(TimeoutError):
        repository.reconcile_reserved_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
            rpc_call=failing_rpc,
        )

    assert reconciliation_snapshot(database_path) == before


def test_other_user_cannot_reconcile_payment(
    repository: OperationalRepository,
    started: PaymentReservation,
    submitted: PaymentTrace,
    database_path: Path,
) -> None:
    def forbidden_rpc(
        method: str,
        params: list[object],
    ) -> object:
        raise AssertionError("RPC must not be called.")

    before = reconciliation_snapshot(database_path)

    with pytest.raises(ReservationError):
        repository.reconcile_reserved_payment(
            reservation_id=started.reservation_id,
            user_id="user-002",
            rpc_call=forbidden_rpc,
        )

    assert reconciliation_snapshot(database_path) == before


def test_reconciliation_cannot_be_repeated(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    submitted: PaymentTrace,
    database_path: Path,
) -> None:
    rpc = make_reconciliation_rpc(submitted)

    repository.reconcile_reserved_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        rpc_call=rpc,
    )

    before = reconciliation_snapshot(database_path)

    with pytest.raises(ReservationError):
        repository.reconcile_reserved_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
            rpc_call=rpc,
        )

    assert reconciliation_snapshot(database_path) == before


def test_reconciliation_survives_restart(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    submitted: PaymentTrace,
    database_path: Path,
) -> None:
    repository.reconcile_reserved_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        rpc_call=make_reconciliation_rpc(submitted),
    )

    reopened = OperationalRepository(database_path)

    stored = reopened.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    reservation = reopened.get_reservation(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    assert stored.status is TaskStatus.BLOCKED
    assert stored.pending_units == 0
    assert stored.available_units == 50_000
    assert reservation.status is ReservationStatus.RELEASED

    assert len(reconciliation_snapshot(database_path)[4]) == 1


def test_reconciliation_unblocks_other_tasks(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    submitted: PaymentTrace,
) -> None:
    repository.reconcile_reserved_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        rpc_call=make_reconciliation_rpc(submitted),
    )

    other = repository.create(
        Task.create(
            user_id="user-002",
            prompt="Plan another trip.",
        )
    )

    repository.transition(
        task_id=other.task_id,
        user_id=other.user_id,
        target=TaskStatus.RUNNING,
    )

    reservation = repository.reserve(
        task_id=other.task_id,
        user_id=other.user_id,
        amount_units=10_000,
    )

    assert reservation.status is ReservationStatus.RESERVED
    assert reservation.amount_units == 10_000


def test_signed_payment_cannot_be_reconciled(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    signed: SignedAuthorization,
    database_path: Path,
) -> None:
    trace = repository.attach_signed_payment(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
        resource_url=RESOURCE_URL,
        signed=signed,
    )

    before = reconciliation_snapshot(database_path)

    with pytest.raises(ReservationError):
        repository.reconcile_reserved_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
            rpc_call=make_reconciliation_rpc(trace),
        )

    assert reconciliation_snapshot(database_path) == before


def test_active_guard_blocks_reconciliation(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    submitted: PaymentTrace,
    database_path: Path,
) -> None:
    connection = sqlite3.connect(database_path)

    try:
        connection.execute(
            """
            INSERT INTO payment_execution_guard (
                id,
                payment_id,
                created_at
            )
            VALUES (1, ?, ?)
            """,
            (submitted.payment_id, submitted.created_at),
        )
        connection.commit()
    finally:
        connection.close()

    before = reconciliation_snapshot(database_path)

    with pytest.raises(FinancialExecutionBlockedError):
        repository.reconcile_reserved_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
            rpc_call=make_reconciliation_rpc(submitted),
        )

    assert reconciliation_snapshot(database_path) == before


@pytest.mark.parametrize(
    ("table", "operation"),
    [
        ("payment_reconciliations", "INSERT"),
        ("payment_traces", "UPDATE"),
        ("payment_reservations", "UPDATE"),
        ("tasks", "UPDATE"),
    ],
)
def test_reconciliation_rolls_back_all_changes(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    submitted: PaymentTrace,
    database_path: Path,
    table: str,
    operation: str,
) -> None:
    connection = sqlite3.connect(database_path)

    try:
        connection.execute(
            f"""
            CREATE TRIGGER reject_reconciliation
            BEFORE {operation} ON {table}
            BEGIN
                SELECT RAISE(ABORT, 'Simulated failure');
            END
            """
        )
        connection.commit()
    finally:
        connection.close()

    before = reconciliation_snapshot(database_path)

    with pytest.raises(ReservationError):
        repository.reconcile_reserved_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
            rpc_call=make_reconciliation_rpc(submitted),
        )

    assert reconciliation_snapshot(database_path) == before


def test_reconciliation_rejects_concurrent_state_change(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    submitted: PaymentTrace,
    database_path: Path,
) -> None:
    original_rpc = make_reconciliation_rpc(submitted)

    def concurrent_rpc(
        method: str,
        params: list[object],
    ) -> object:
        if method == "eth_call":
            worker = OperationalRepository(database_path)

            worker.mark_reserved_payment_pending(
                reservation_id=started.reservation_id,
                user_id=task.user_id,
            )

        return original_rpc(method, params)

    with pytest.raises(
        FinancialExecutionBlockedError,
        match="changed during reconciliation",
    ):
        repository.reconcile_reserved_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
            rpc_call=concurrent_rpc,
        )

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    reservation = repository.get_reservation(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    assert stored.status is TaskStatus.BLOCKED
    assert stored.pending_units == 30_000
    assert stored.confirmed_units == 0
    assert reservation.status is ReservationStatus.RESERVED

    assert reconciliation_snapshot(database_path)[4] == []


def test_concurrent_reconciliations_allow_only_one(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    submitted: PaymentTrace,
    database_path: Path,
) -> None:
    barrier = Barrier(2)

    def reconcile() -> str:
        worker = OperationalRepository(database_path)
        original_rpc = make_reconciliation_rpc(submitted)

        def synchronized_rpc(
            method: str,
            params: list[object],
        ) -> object:
            if method == "eth_call":
                barrier.wait(timeout=10)

            return original_rpc(method, params)

        try:
            worker.reconcile_reserved_payment(
                reservation_id=started.reservation_id,
                user_id=task.user_id,
                rpc_call=synchronized_rpc,
            )
        except ReservationError:
            return "blocked"

        return "reconciled"

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(reconcile)
        second = executor.submit(reconcile)

        results = {
            first.result(timeout=20),
            second.result(timeout=20),
        }

    assert results == {"reconciled", "blocked"}

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.pending_units == 0
    assert stored.confirmed_units == 0
    assert stored.available_units == 50_000
    assert stored.status is TaskStatus.BLOCKED

    assert len(reconciliation_snapshot(database_path)[4]) == 1


@pytest.mark.parametrize(
    "target",
    [TaskStatus.COMPLETED, TaskStatus.FAILED],
)
def test_active_guard_prevents_task_finalization(
    repository: OperationalRepository,
    task: Task,
    settled: PaymentTrace,
    database_path: Path,
    target: TaskStatus,
) -> None:
    before = financial_snapshot(database_path)

    with pytest.raises(
        FinancialExecutionBlockedError,
        match="awaiting payment delivery",
    ):
        repository.transition(
            task_id=task.task_id,
            user_id=task.user_id,
            target=target,
        )

    assert financial_snapshot(database_path) == before


@pytest.mark.parametrize(
    "target",
    [TaskStatus.COMPLETED, TaskStatus.FAILED],
)
def test_task_can_finalize_after_delivery(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    settled: PaymentTrace,
    target: TaskStatus,
) -> None:
    repository.complete_payment_delivery(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    updated = repository.transition(
        task_id=task.task_id,
        user_id=task.user_id,
        target=target,
    )

    assert updated.status is target
    assert updated.confirmed_units == 30_000
    assert updated.pending_units == 0
    assert updated.available_units == 20_000


def test_active_guard_allows_task_blocking(
    repository: OperationalRepository,
    task: Task,
    settled: PaymentTrace,
    database_path: Path,
) -> None:
    updated = repository.transition(
        task_id=task.task_id,
        user_id=task.user_id,
        target=TaskStatus.BLOCKED,
    )

    assert updated.status is TaskStatus.BLOCKED
    assert updated.confirmed_units == 30_000
    assert updated.pending_units == 0

    guards = financial_snapshot(database_path)[3]

    assert len(guards) == 1
    assert guards[0][1] == settled.payment_id


def test_guard_does_not_prevent_unrelated_task_finalization(
    repository: OperationalRepository,
    settled: PaymentTrace,
) -> None:
    other = repository.create(
        Task.create(
            user_id="user-002",
            prompt="Plan a trip using free information.",
        )
    )

    repository.transition(
        task_id=other.task_id,
        user_id=other.user_id,
        target=TaskStatus.RUNNING,
    )

    completed = repository.transition(
        task_id=other.task_id,
        user_id=other.user_id,
        target=TaskStatus.COMPLETED,
    )

    assert completed.status is TaskStatus.COMPLETED
    assert completed.confirmed_units == 0
    assert completed.pending_units == 0


def test_untracked_active_reservation_prevents_finalization(
    repository: OperationalRepository,
    task: Task,
    reservation: PaymentReservation,
    database_path: Path,
) -> None:
    connection = sqlite3.connect(database_path)

    try:
        connection.execute(
            """
            UPDATE tasks
            SET pending_units = 0
            WHERE task_id = ?
            """,
            (task.task_id,),
        )
        connection.commit()
    finally:
        connection.close()

    before = financial_snapshot(database_path)

    with pytest.raises(
        FinancialExecutionBlockedError,
        match="active financial reservation",
    ):
        repository.transition(
            task_id=task.task_id,
            user_id=task.user_id,
            target=TaskStatus.COMPLETED,
        )

    assert financial_snapshot(database_path) == before


def test_concurrent_confirmations_allow_only_one(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    raw_receipt: dict[str, Any],
    database_path: Path,
) -> None:
    barrier = Barrier(2)

    def confirm() -> str:
        worker = OperationalRepository(database_path)

        barrier.wait(timeout=10)

        try:
            worker.confirm_reserved_payment(
                reservation_id=started.reservation_id,
                user_id=task.user_id,
                raw_receipt=raw_receipt.copy(),
            )
        except ReservationError:
            return "blocked"

        return "confirmed"

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(confirm)
        second = executor.submit(confirm)

        results = {
            first.result(timeout=20),
            second.result(timeout=20),
        }

    assert results == {"confirmed", "blocked"}

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    reservation = repository.get_reservation(
        reservation_id=started.reservation_id,
        user_id=task.user_id,
    )

    assert stored.confirmed_units == 30_000
    assert stored.pending_units == 0
    assert stored.available_units == 20_000
    assert reservation.status is ReservationStatus.CONFIRMED

    snapshot = financial_snapshot(database_path)

    assert len(snapshot[2]) == 1
    assert len(snapshot[3]) == 1


def test_concurrent_delivery_and_finalization(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    settled: PaymentTrace,
    database_path: Path,
) -> None:
    barrier = Barrier(2)

    def deliver() -> str:
        worker = OperationalRepository(database_path)

        barrier.wait(timeout=10)

        worker.complete_payment_delivery(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
        )

        return "delivered"

    def finalize() -> str:
        worker = OperationalRepository(database_path)

        barrier.wait(timeout=10)

        try:
            worker.transition(
                task_id=task.task_id,
                user_id=task.user_id,
                target=TaskStatus.COMPLETED,
            )
        except FinancialExecutionBlockedError:
            return "finalization-blocked"

        return "completed"

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(deliver)
        second = executor.submit(finalize)

        results = {
            first.result(timeout=20),
            second.result(timeout=20),
        }

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    if results == {"delivered", "completed"}:
        assert stored.status is TaskStatus.COMPLETED
    else:
        assert results == {
            "delivered",
            "finalization-blocked",
        }
        assert stored.status is TaskStatus.RUNNING

    assert stored.confirmed_units == 30_000
    assert stored.pending_units == 0
    assert financial_snapshot(database_path)[3] == []


def test_ignored_guard_insert_prevents_confirmation(
    repository: OperationalRepository,
    task: Task,
    started: PaymentReservation,
    raw_receipt: dict[str, Any],
    database_path: Path,
) -> None:
    connection = sqlite3.connect(database_path)

    try:
        connection.execute(
            """
            CREATE TRIGGER ignore_guard_insert
            BEFORE INSERT ON payment_execution_guard
            BEGIN
                SELECT RAISE(IGNORE);
            END
            """
        )
        connection.commit()
    finally:
        connection.close()

    before = financial_snapshot(database_path)

    with pytest.raises(
        FinancialExecutionBlockedError,
        match="persist payment execution guard",
    ):
        repository.confirm_reserved_payment(
            reservation_id=started.reservation_id,
            user_id=task.user_id,
            raw_receipt=raw_receipt,
        )

    assert financial_snapshot(database_path) == before


def test_ignored_reservation_insert_preserves_budget(
    repository: OperationalRepository,
    task: Task,
    database_path: Path,
) -> None:
    connection = sqlite3.connect(database_path)

    try:
        connection.execute(
            """
            CREATE TRIGGER ignore_reservation_insert
            BEFORE INSERT ON payment_reservations
            BEGIN
                SELECT RAISE(IGNORE);
            END
            """
        )
        connection.commit()
    finally:
        connection.close()

    before = financial_snapshot(database_path)

    with pytest.raises(
        ReservationError,
        match="persist financial reservation",
    ):
        repository.reserve(
            task_id=task.task_id,
            user_id=task.user_id,
            amount_units=30_000,
        )

    assert financial_snapshot(database_path) == before
