"""Tests for persistent task storage."""

import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest
from buyer.services.task_models import Task, TaskStatus
from buyer.services.task_repository import (
    SCHEMA_VERSION,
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


def make_task(
    user_id: str = "user-001",
    budget: int = 50_000,
) -> Task:
    return Task.create(
        user_id=user_id,
        prompt="Plan a boat trip in Salvador.",
        budget_limit_units=budget,
    )


def test_repository_creates_database(
    database_path: Path,
    repository: TaskRepository,
) -> None:
    assert database_path.is_file()


def test_create_and_retrieve_task(
    repository: TaskRepository,
) -> None:
    task = make_task()

    assert repository.create(task) == task

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored == task
    assert stored.status is TaskStatus.CREATED
    assert stored.available_units == 50_000


def test_task_survives_repository_reinitialization(
    database_path: Path,
) -> None:
    first = TaskRepository(database_path)
    task = first.create(make_task())

    second = TaskRepository(database_path)

    assert (
        second.get(
            task_id=task.task_id,
            user_id=task.user_id,
        )
        == task
    )


def test_zero_budget_is_persisted(
    repository: TaskRepository,
) -> None:
    task = repository.create(make_task(budget=0))

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.budget_limit_units == 0
    assert stored.available_units == 0


def test_custom_budget_is_persisted(
    repository: TaskRepository,
) -> None:
    task = repository.create(make_task(budget=30_000))

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.budget_limit_units == 30_000


def test_duplicate_task_is_rejected(
    repository: TaskRepository,
) -> None:
    task = repository.create(make_task())

    with pytest.raises(TaskRepositoryError):
        repository.create(task)

    assert (
        repository.get(
            task_id=task.task_id,
            user_id=task.user_id,
        )
        == task
    )


def test_existing_budget_cannot_be_overwritten(
    repository: TaskRepository,
) -> None:
    task = repository.create(make_task())

    modified = replace(
        task,
        budget_limit_units=100_000,
    )

    with pytest.raises(TaskRepositoryError):
        repository.create(modified)

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.budget_limit_units == 50_000


def test_non_created_task_is_rejected(
    repository: TaskRepository,
) -> None:
    task = make_task().transition(TaskStatus.RUNNING)

    with pytest.raises(TaskRepositoryError):
        repository.create(task)


def test_unknown_task_is_rejected(
    repository: TaskRepository,
) -> None:
    with pytest.raises(TaskNotFoundError):
        repository.get(
            task_id="unknown-task",
            user_id="user-001",
        )


def test_other_user_cannot_retrieve_task(
    repository: TaskRepository,
) -> None:
    task = repository.create(make_task())

    with pytest.raises(TaskNotFoundError):
        repository.get(
            task_id=task.task_id,
            user_id="user-002",
        )


def test_list_returns_only_user_tasks(
    repository: TaskRepository,
) -> None:
    first = repository.create(make_task())
    second = repository.create(make_task())
    repository.create(make_task(user_id="user-002"))

    tasks = repository.list_for_user(user_id="user-001")

    assert len(tasks) == 2
    assert {task.task_id for task in tasks} == {
        first.task_id,
        second.task_id,
    }


def test_user_without_tasks_receives_empty_list(
    repository: TaskRepository,
) -> None:
    assert repository.list_for_user(user_id="unknown-user") == []


def test_sql_injection_does_not_bypass_user_filter(
    repository: TaskRepository,
) -> None:
    task = repository.create(make_task())

    with pytest.raises(TaskNotFoundError):
        repository.get(
            task_id=task.task_id,
            user_id="' OR 1=1 --",
        )

    assert repository.list_for_user(user_id="' OR 1=1 --") == []


def test_database_schema_version(
    database_path: Path,
    repository: TaskRepository,
) -> None:
    connection = sqlite3.connect(database_path)

    try:
        version = connection.execute("PRAGMA user_version").fetchone()[0]

        assert version == SCHEMA_VERSION

    finally:
        connection.close()


def test_unsupported_schema_version_is_rejected(
    database_path: Path,
) -> None:
    connection = sqlite3.connect(database_path)

    try:
        connection.execute("PRAGMA user_version = 999")
    finally:
        connection.close()

    with pytest.raises(
        TaskRepositoryError,
        match="Unsupported task database version",
    ):
        TaskRepository(database_path)


def test_unexpected_existing_database_is_rejected(
    database_path: Path,
) -> None:
    connection = sqlite3.connect(database_path)

    try:
        connection.execute("CREATE TABLE unrelated (id INTEGER)")
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(
        TaskRepositoryError,
        match="Unexpected existing database schema",
    ):
        TaskRepository(database_path)


def test_invalid_current_schema_is_rejected(
    database_path: Path,
) -> None:
    connection = sqlite3.connect(database_path)

    try:
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    finally:
        connection.close()

    with pytest.raises(
        TaskRepositoryError,
        match="Invalid task database schema",
    ):
        TaskRepository(database_path)


@pytest.mark.parametrize(
    "column,value",
    [
        ("budget_limit_units", -1),
        ("confirmed_units", -1),
        ("pending_units", -1),
        ("confirmed_units", 60_000),
        ("pending_units", 60_000),
        ("status", "INVALID"),
        ("created_at", 0),
        ("updated_at", 0),
        ("budget_limit_units", 0.5),
    ],
)
def test_database_rejects_invalid_values(
    database_path: Path,
    repository: TaskRepository,
    column: str,
    value: object,
) -> None:
    task = repository.create(make_task())
    connection = sqlite3.connect(database_path)

    try:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                f"UPDATE tasks SET {column} = ? WHERE task_id = ?",
                (value, task.task_id),
            )

        connection.rollback()

    finally:
        connection.close()

    assert (
        repository.get(
            task_id=task.task_id,
            user_id=task.user_id,
        )
        == task
    )


def test_database_integrity(
    database_path: Path,
    repository: TaskRepository,
) -> None:
    repository.create(make_task())

    connection = sqlite3.connect(database_path)

    try:
        result = connection.execute("PRAGMA integrity_check").fetchone()[0]

        assert result == "ok"

    finally:
        connection.close()
