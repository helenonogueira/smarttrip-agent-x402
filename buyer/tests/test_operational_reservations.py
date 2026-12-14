"""Tests for persistent and atomic financial reservations."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from buyer.services.operational_repository import (
    OperationalRepository,
)
from buyer.services.payment_validator import (
    InsufficientBudgetError,
)
from buyer.services.reservation_models import (
    FinancialExecutionBlockedError,
    ReservationError,
    ReservationStatus,
)
from buyer.services.task_models import (
    Task,
    TaskStateError,
    TaskStatus,
)
from buyer.services.task_repository import TaskNotFoundError


@pytest.fixture
def database_path(tmp_path: Path) -> Path:
    return tmp_path / "smarttrip.sqlite3"


@pytest.fixture
def repository(
    database_path: Path,
) -> OperationalRepository:
    return OperationalRepository(database_path)


def create_task(
    repository: OperationalRepository,
    *,
    user_id: str = "user-001",
    budget: int = 50_000,
    start: bool = True,
) -> Task:
    task = repository.create(
        Task.create(
            user_id=user_id,
            prompt="Plan a boat trip in Salvador.",
            budget_limit_units=budget,
        )
    )

    if not start:
        return task

    return repository.transition(
        task_id=task.task_id,
        user_id=task.user_id,
        target=TaskStatus.RUNNING,
    )


def test_reservation_updates_pending_budget(
    repository: OperationalRepository,
) -> None:
    task = create_task(repository)

    reservation = repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=30_000,
    )

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert reservation.task_id == task.task_id
    assert reservation.payment_id is None
    assert reservation.status is ReservationStatus.RESERVED
    assert reservation.amount_units == 30_000

    assert stored.budget_limit_units == 50_000
    assert stored.confirmed_units == 0
    assert stored.pending_units == 30_000
    assert stored.available_units == 20_000


def test_reservation_survives_reinitialization(
    database_path: Path,
    repository: OperationalRepository,
) -> None:
    task = create_task(repository)

    reservation = repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=10_000,
    )

    reopened = OperationalRepository(database_path)

    assert (
        reopened.get_reservation(
            reservation_id=reservation.reservation_id,
            user_id=task.user_id,
        )
        == reservation
    )

    stored = reopened.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.pending_units == 10_000
    assert stored.available_units == 40_000


@pytest.mark.parametrize(
    "amount",
    [10_000, 20_000, 30_000],
)
def test_approved_service_prices_are_allowed(
    repository: OperationalRepository,
    amount: int,
) -> None:
    task = create_task(repository)

    reservation = repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=amount,
    )

    assert reservation.amount_units == amount


@pytest.mark.parametrize(
    "amount",
    [0, -1, True, 1.5, "10000", 15_000, 50_000],
)
def test_invalid_reservation_amount_is_rejected(
    repository: OperationalRepository,
    amount: object,
) -> None:
    task = create_task(repository)

    with pytest.raises(ReservationError):
        repository.reserve(
            task_id=task.task_id,
            user_id=task.user_id,
            amount_units=amount,  # type: ignore[arg-type]
        )

    assert (
        repository.get(
            task_id=task.task_id,
            user_id=task.user_id,
        )
        == task
    )


@pytest.mark.parametrize("budget", [0, 5_000, 20_000])
def test_insufficient_budget_is_rejected(
    repository: OperationalRepository,
    budget: int,
) -> None:
    task = create_task(repository, budget=budget)

    with pytest.raises(InsufficientBudgetError):
        repository.reserve(
            task_id=task.task_id,
            user_id=task.user_id,
            amount_units=30_000,
        )

    assert (
        repository.get(
            task_id=task.task_id,
            user_id=task.user_id,
        )
        == task
    )

    assert (
        repository.list_reservations(
            task_id=task.task_id,
            user_id=task.user_id,
        )
        == []
    )


def test_exact_budget_can_be_reserved(
    repository: OperationalRepository,
) -> None:
    task = create_task(repository, budget=30_000)

    repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=30_000,
    )

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.available_units == 0


def test_unstarted_task_cannot_reserve(
    repository: OperationalRepository,
) -> None:
    task = create_task(repository, start=False)

    with pytest.raises(ReservationError):
        repository.reserve(
            task_id=task.task_id,
            user_id=task.user_id,
            amount_units=10_000,
        )


@pytest.mark.parametrize(
    "status",
    [
        TaskStatus.COMPLETED,
        TaskStatus.FAILED,
        TaskStatus.BLOCKED,
    ],
)
def test_terminal_task_cannot_reserve(
    repository: OperationalRepository,
    status: TaskStatus,
) -> None:
    task = create_task(repository)

    repository.transition(
        task_id=task.task_id,
        user_id=task.user_id,
        target=status,
    )

    with pytest.raises(ReservationError):
        repository.reserve(
            task_id=task.task_id,
            user_id=task.user_id,
            amount_units=10_000,
        )


def test_other_user_cannot_reserve(
    repository: OperationalRepository,
) -> None:
    task = create_task(repository)

    with pytest.raises(TaskNotFoundError):
        repository.reserve(
            task_id=task.task_id,
            user_id="user-002",
            amount_units=10_000,
        )


def test_unknown_task_cannot_reserve(
    repository: OperationalRepository,
) -> None:
    with pytest.raises(TaskNotFoundError):
        repository.reserve(
            task_id="unknown-task",
            user_id="user-001",
            amount_units=10_000,
        )


def test_second_active_reservation_is_rejected(
    repository: OperationalRepository,
) -> None:
    task = create_task(repository)

    repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=10_000,
    )

    with pytest.raises(FinancialExecutionBlockedError):
        repository.reserve(
            task_id=task.task_id,
            user_id=task.user_id,
            amount_units=10_000,
        )


def test_active_reservation_blocks_other_tasks(
    repository: OperationalRepository,
) -> None:
    first = create_task(repository)
    second = create_task(
        repository,
        user_id="user-002",
    )

    repository.reserve(
        task_id=first.task_id,
        user_id=first.user_id,
        amount_units=10_000,
    )

    with pytest.raises(FinancialExecutionBlockedError):
        repository.reserve(
            task_id=second.task_id,
            user_id=second.user_id,
            amount_units=10_000,
        )

    assert (
        repository.get(
            task_id=second.task_id,
            user_id=second.user_id,
        )
        == second
    )


def test_active_reservation_blocks_after_restart(
    database_path: Path,
    repository: OperationalRepository,
) -> None:
    task = create_task(repository)

    repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=10_000,
    )

    reopened = OperationalRepository(database_path)

    with pytest.raises(FinancialExecutionBlockedError):
        reopened.reserve(
            task_id=task.task_id,
            user_id=task.user_id,
            amount_units=10_000,
        )


def test_other_user_cannot_read_reservation(
    repository: OperationalRepository,
) -> None:
    task = create_task(repository)

    reservation = repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=10_000,
    )

    with pytest.raises(ReservationError):
        repository.get_reservation(
            reservation_id=reservation.reservation_id,
            user_id="user-002",
        )


def test_other_user_cannot_list_reservations(
    repository: OperationalRepository,
) -> None:
    task = create_task(repository)

    with pytest.raises(TaskNotFoundError):
        repository.list_reservations(
            task_id=task.task_id,
            user_id="user-002",
        )


def test_list_reservations_returns_owned_records(
    repository: OperationalRepository,
) -> None:
    task = create_task(repository)

    reservation = repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=10_000,
    )

    assert repository.list_reservations(
        task_id=task.task_id,
        user_id=task.user_id,
    ) == [reservation]


@pytest.mark.parametrize(
    "target",
    [TaskStatus.COMPLETED, TaskStatus.FAILED],
)
def test_pending_reservation_prevents_completion(
    repository: OperationalRepository,
    target: TaskStatus,
) -> None:
    task = create_task(repository)

    repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=10_000,
    )

    with pytest.raises(TaskStateError):
        repository.transition(
            task_id=task.task_id,
            user_id=task.user_id,
            target=target,
        )


def test_blocked_task_preserves_reservation(
    repository: OperationalRepository,
) -> None:
    task = create_task(repository)

    repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=10_000,
    )

    blocked = repository.transition(
        task_id=task.task_id,
        user_id=task.user_id,
        target=TaskStatus.BLOCKED,
    )

    assert blocked.pending_units == 10_000
    assert blocked.available_units == 40_000


def test_concurrent_reservations_allow_only_one(
    database_path: Path,
    repository: OperationalRepository,
) -> None:
    first = create_task(repository)
    second = create_task(repository)

    barrier = Barrier(2)

    def reserve(task: Task) -> str:
        worker = OperationalRepository(database_path)

        barrier.wait(timeout=10)

        try:
            worker.reserve(
                task_id=task.task_id,
                user_id=task.user_id,
                amount_units=30_000,
            )
        except FinancialExecutionBlockedError:
            return "blocked"

        return "reserved"

    with ThreadPoolExecutor(max_workers=2) as executor:
        first_result = executor.submit(reserve, first)
        second_result = executor.submit(reserve, second)

        results = [
            first_result.result(timeout=20),
            second_result.result(timeout=20),
        ]

    assert sorted(results) == ["blocked", "reserved"]

    tasks = repository.list_for_user(user_id="user-001")

    assert sum(task.pending_units for task in tasks) == 30_000


def test_failed_budget_update_rolls_back_reservation(
    database_path: Path,
    repository: OperationalRepository,
) -> None:
    task = create_task(repository)

    connection = sqlite3.connect(database_path)

    try:
        connection.execute(
            """
            CREATE TRIGGER reject_budget_update
            BEFORE UPDATE OF pending_units ON tasks
            BEGIN
                SELECT RAISE(ABORT, 'Simulated failure');
            END
            """
        )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(ReservationError):
        repository.reserve(
            task_id=task.task_id,
            user_id=task.user_id,
            amount_units=10_000,
        )

    assert (
        repository.get(
            task_id=task.task_id,
            user_id=task.user_id,
        )
        == task
    )

    assert (
        repository.list_reservations(
            task_id=task.task_id,
            user_id=task.user_id,
        )
        == []
    )


def test_active_financial_guard_blocks_reservation(
    database_path: Path,
    repository: OperationalRepository,
) -> None:
    task = create_task(repository)

    connection = sqlite3.connect(database_path)

    try:
        connection.execute(
            """
            INSERT INTO payment_execution_guard (
                id,
                payment_id,
                created_at
            )
            VALUES (1, 'previous-payment', 1)
            """
        )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(
        FinancialExecutionBlockedError,
        match="guard is active",
    ):
        repository.reserve(
            task_id=task.task_id,
            user_id=task.user_id,
            amount_units=10_000,
        )


def test_untracked_pending_budget_blocks_reservation(
    database_path: Path,
    repository: OperationalRepository,
) -> None:
    first = create_task(repository)
    second = create_task(repository)

    connection = sqlite3.connect(database_path)

    try:
        connection.execute(
            """
            UPDATE tasks
            SET pending_units = 10000
            WHERE task_id = ?
            """,
            (first.task_id,),
        )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(
        FinancialExecutionBlockedError,
        match="Unresolved task spending",
    ):
        repository.reserve(
            task_id=second.task_id,
            user_id=second.user_id,
            amount_units=10_000,
        )


def test_signing_intent_is_persisted(
    repository: OperationalRepository,
) -> None:
    task = create_task(repository)

    reservation = repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=30_000,
    )

    assert reservation.signing_started is False

    updated = repository.begin_signing(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
    )

    assert updated.signing_started is True
    assert updated.status is ReservationStatus.RESERVED
    assert updated.payment_id is None
    assert updated.amount_units == 30_000

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.pending_units == 30_000
    assert stored.confirmed_units == 0
    assert stored.available_units == 20_000


def test_signing_intent_survives_restart(
    database_path: Path,
    repository: OperationalRepository,
) -> None:
    task = create_task(repository)

    reservation = repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=10_000,
    )

    updated = repository.begin_signing(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
    )

    reopened = OperationalRepository(database_path)

    assert (
        reopened.get_reservation(
            reservation_id=reservation.reservation_id,
            user_id=task.user_id,
        )
        == updated
    )

    with pytest.raises(FinancialExecutionBlockedError):
        reopened.begin_signing(
            reservation_id=reservation.reservation_id,
            user_id=task.user_id,
        )


def test_signing_cannot_begin_twice(
    repository: OperationalRepository,
) -> None:
    task = create_task(repository)

    reservation = repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=10_000,
    )

    repository.begin_signing(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
    )

    with pytest.raises(
        FinancialExecutionBlockedError,
        match="already been initiated",
    ):
        repository.begin_signing(
            reservation_id=reservation.reservation_id,
            user_id=task.user_id,
        )


def test_other_user_cannot_begin_signing(
    repository: OperationalRepository,
) -> None:
    task = create_task(repository)

    reservation = repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=10_000,
    )

    with pytest.raises(ReservationError):
        repository.begin_signing(
            reservation_id=reservation.reservation_id,
            user_id="user-002",
        )

    assert (
        repository.get_reservation(
            reservation_id=reservation.reservation_id,
            user_id=task.user_id,
        )
        == reservation
    )


def test_unknown_reservation_cannot_begin_signing(
    repository: OperationalRepository,
) -> None:
    with pytest.raises(ReservationError):
        repository.begin_signing(
            reservation_id="unknown-reservation",
            user_id="user-001",
        )


def test_blocked_task_cannot_begin_signing(
    repository: OperationalRepository,
) -> None:
    task = create_task(repository)

    reservation = repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=10_000,
    )

    repository.transition(
        task_id=task.task_id,
        user_id=task.user_id,
        target=TaskStatus.BLOCKED,
    )

    with pytest.raises(ReservationError):
        repository.begin_signing(
            reservation_id=reservation.reservation_id,
            user_id=task.user_id,
        )


def test_concurrent_signing_allows_only_one(
    database_path: Path,
    repository: OperationalRepository,
) -> None:
    task = create_task(repository)

    reservation = repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=10_000,
    )

    barrier = Barrier(2)

    def begin() -> str:
        worker = OperationalRepository(database_path)

        barrier.wait(timeout=10)

        try:
            worker.begin_signing(
                reservation_id=reservation.reservation_id,
                user_id=task.user_id,
            )
        except FinancialExecutionBlockedError:
            return "blocked"

        return "started"

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(begin)
        second = executor.submit(begin)

        results = [
            first.result(timeout=20),
            second.result(timeout=20),
        ]

    assert sorted(results) == ["blocked", "started"]


def test_signing_rejects_inconsistent_budget(
    database_path: Path,
    repository: OperationalRepository,
) -> None:
    task = create_task(repository)

    reservation = repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=10_000,
    )

    connection = sqlite3.connect(database_path)

    try:
        connection.execute(
            """
            UPDATE tasks
            SET pending_units = 20000
            WHERE task_id = ?
            """,
            (task.task_id,),
        )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(
        FinancialExecutionBlockedError,
        match="Inconsistent reserved task budget",
    ):
        repository.begin_signing(
            reservation_id=reservation.reservation_id,
            user_id=task.user_id,
        )


def test_signing_failure_preserves_reservation(
    database_path: Path,
    repository: OperationalRepository,
) -> None:
    task = create_task(repository)

    reservation = repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=10_000,
    )

    connection = sqlite3.connect(database_path)

    try:
        connection.execute(
            """
            CREATE TRIGGER reject_signing
            BEFORE UPDATE OF signing_started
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
        repository.begin_signing(
            reservation_id=reservation.reservation_id,
            user_id=task.user_id,
        )

    assert (
        repository.get_reservation(
            reservation_id=reservation.reservation_id,
            user_id=task.user_id,
        )
        == reservation
    )

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.pending_units == 10_000
    assert stored.confirmed_units == 0


def test_signing_rejects_active_guard(
    database_path: Path,
    repository: OperationalRepository,
) -> None:
    task = create_task(repository)

    reservation = repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=10_000,
    )

    connection = sqlite3.connect(database_path)

    try:
        connection.execute(
            """
            INSERT INTO payment_execution_guard (
                id,
                payment_id,
                created_at
            )
            VALUES (1, 'previous-payment', 1)
            """
        )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(FinancialExecutionBlockedError):
        repository.begin_signing(
            reservation_id=reservation.reservation_id,
            user_id=task.user_id,
        )

    assert (
        repository.get_reservation(
            reservation_id=reservation.reservation_id,
            user_id=task.user_id,
        )
        == reservation
    )
