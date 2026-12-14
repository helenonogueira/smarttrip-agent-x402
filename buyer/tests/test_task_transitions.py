"""Tests for atomic and persistent task state transitions."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from buyer.services.task_models import (
    Task,
    TaskStateError,
    TaskStatus,
)
from buyer.services.task_repository import (
    TaskNotFoundError,
    TaskRepository,
    TaskRepositoryError,
)


@pytest.fixture
def database_path(tmp_path: Path) -> Path:
    return tmp_path / "tasks.sqlite3"


@pytest.fixture
def repository(database_path: Path) -> TaskRepository:
    return TaskRepository(database_path)


@pytest.fixture
def task(repository: TaskRepository) -> Task:
    return repository.create(
        Task.create(
            user_id="user-001",
            prompt="Plan a boat trip in Salvador.",
            budget_limit_units=50_000,
        )
    )


def test_start_task(
    repository: TaskRepository,
    task: Task,
) -> None:
    updated = repository.transition(
        task_id=task.task_id,
        user_id=task.user_id,
        target=TaskStatus.RUNNING,
    )

    assert updated.status is TaskStatus.RUNNING

    assert (
        repository.get(
            task_id=task.task_id,
            user_id=task.user_id,
        )
        == updated
    )


@pytest.mark.parametrize(
    "target",
    [
        TaskStatus.COMPLETED,
        TaskStatus.FAILED,
        TaskStatus.BLOCKED,
    ],
)
def test_running_task_can_finish(
    repository: TaskRepository,
    task: Task,
    target: TaskStatus,
) -> None:
    repository.transition(
        task_id=task.task_id,
        user_id=task.user_id,
        target=TaskStatus.RUNNING,
    )

    updated = repository.transition(
        task_id=task.task_id,
        user_id=task.user_id,
        target=target,
    )

    assert updated.status is target

    assert (
        repository.get(
            task_id=task.task_id,
            user_id=task.user_id,
        )
        == updated
    )


def test_transition_survives_reinitialization(
    database_path: Path,
    repository: TaskRepository,
    task: Task,
) -> None:
    updated = repository.transition(
        task_id=task.task_id,
        user_id=task.user_id,
        target=TaskStatus.RUNNING,
    )

    reopened = TaskRepository(database_path)

    assert (
        reopened.get(
            task_id=task.task_id,
            user_id=task.user_id,
        )
        == updated
    )


def test_transition_preserves_task_metadata(
    repository: TaskRepository,
    task: Task,
) -> None:
    updated = repository.transition(
        task_id=task.task_id,
        user_id=task.user_id,
        target=TaskStatus.RUNNING,
    )

    assert updated.task_id == task.task_id
    assert updated.user_id == task.user_id
    assert updated.prompt == task.prompt
    assert updated.created_at == task.created_at
    assert updated.updated_at >= task.updated_at
    assert updated.budget_limit_units == task.budget_limit_units
    assert updated.confirmed_units == task.confirmed_units
    assert updated.pending_units == task.pending_units
    assert updated.available_units == task.available_units


@pytest.mark.parametrize(
    "target",
    [
        TaskStatus.CREATED,
        TaskStatus.COMPLETED,
        TaskStatus.FAILED,
        TaskStatus.BLOCKED,
    ],
)
def test_invalid_initial_transition_preserves_task(
    repository: TaskRepository,
    task: Task,
    target: TaskStatus,
) -> None:
    with pytest.raises(TaskStateError):
        repository.transition(
            task_id=task.task_id,
            user_id=task.user_id,
            target=target,
        )

    assert (
        repository.get(
            task_id=task.task_id,
            user_id=task.user_id,
        )
        == task
    )


def test_task_cannot_start_twice(
    repository: TaskRepository,
    task: Task,
) -> None:
    running = repository.transition(
        task_id=task.task_id,
        user_id=task.user_id,
        target=TaskStatus.RUNNING,
    )

    with pytest.raises(TaskStateError):
        repository.transition(
            task_id=task.task_id,
            user_id=task.user_id,
            target=TaskStatus.RUNNING,
        )

    assert (
        repository.get(
            task_id=task.task_id,
            user_id=task.user_id,
        )
        == running
    )


@pytest.mark.parametrize(
    "status",
    [
        TaskStatus.COMPLETED,
        TaskStatus.FAILED,
        TaskStatus.BLOCKED,
    ],
)
def test_terminal_task_cannot_restart(
    repository: TaskRepository,
    task: Task,
    status: TaskStatus,
) -> None:
    repository.transition(
        task_id=task.task_id,
        user_id=task.user_id,
        target=TaskStatus.RUNNING,
    )

    finished = repository.transition(
        task_id=task.task_id,
        user_id=task.user_id,
        target=status,
    )

    with pytest.raises(TaskStateError):
        repository.transition(
            task_id=task.task_id,
            user_id=task.user_id,
            target=TaskStatus.RUNNING,
        )

    assert (
        repository.get(
            task_id=task.task_id,
            user_id=task.user_id,
        )
        == finished
    )


def test_unknown_task_cannot_transition(
    repository: TaskRepository,
) -> None:
    with pytest.raises(TaskNotFoundError):
        repository.transition(
            task_id="unknown-task",
            user_id="user-001",
            target=TaskStatus.RUNNING,
        )


def test_other_user_cannot_transition_task(
    repository: TaskRepository,
    task: Task,
) -> None:
    with pytest.raises(TaskNotFoundError):
        repository.transition(
            task_id=task.task_id,
            user_id="user-002",
            target=TaskStatus.RUNNING,
        )

    assert (
        repository.get(
            task_id=task.task_id,
            user_id=task.user_id,
        )
        == task
    )


def test_concurrent_start_allows_only_one_execution(
    database_path: Path,
    repository: TaskRepository,
    task: Task,
) -> None:
    barrier = Barrier(2)

    def start_task() -> str:
        worker_repository = TaskRepository(database_path)

        barrier.wait(timeout=10)

        try:
            worker_repository.transition(
                task_id=task.task_id,
                user_id=task.user_id,
                target=TaskStatus.RUNNING,
            )
        except TaskStateError:
            return "rejected"

        return "started"

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(start_task)
        second = executor.submit(start_task)

        results = [
            first.result(timeout=20),
            second.result(timeout=20),
        ]

    assert sorted(results) == ["rejected", "started"]

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.status is TaskStatus.RUNNING
    assert stored.budget_limit_units == 50_000
    assert stored.confirmed_units == 0
    assert stored.pending_units == 0


def test_failed_update_rolls_back_transition(
    database_path: Path,
    repository: TaskRepository,
    task: Task,
) -> None:
    connection = sqlite3.connect(database_path)

    try:
        connection.execute(
            """
            CREATE TRIGGER reject_task_update
            BEFORE UPDATE ON tasks
            BEGIN
                SELECT RAISE(ABORT, 'Simulated failure');
            END
            """
        )

        connection.commit()

    finally:
        connection.close()

    with pytest.raises(sqlite3.IntegrityError):
        repository.transition(
            task_id=task.task_id,
            user_id=task.user_id,
            target=TaskStatus.RUNNING,
        )

    assert (
        repository.get(
            task_id=task.task_id,
            user_id=task.user_id,
        )
        == task
    )


def test_ignored_update_is_rejected(
    database_path: Path,
    repository: TaskRepository,
    task: Task,
) -> None:
    connection = sqlite3.connect(database_path)

    try:
        connection.execute(
            """
            CREATE TRIGGER ignore_task_update
            BEFORE UPDATE ON tasks
            BEGIN
                SELECT RAISE(IGNORE);
            END
            """
        )

        connection.commit()

    finally:
        connection.close()

    with pytest.raises(
        TaskRepositoryError,
        match="Unable to transition task",
    ):
        repository.transition(
            task_id=task.task_id,
            user_id=task.user_id,
            target=TaskStatus.RUNNING,
        )

    assert (
        repository.get(
            task_id=task.task_id,
            user_id=task.user_id,
        )
        == task
    )
