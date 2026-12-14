"""Tests for task domain models and state transitions."""

from dataclasses import FrozenInstanceError, replace

import pytest
from buyer.services.task_models import (
    DEFAULT_BUDGET_UNITS,
    MAX_BUDGET_UNITS,
    Task,
    TaskStateError,
    TaskStatus,
)


def make_task(budget: int = DEFAULT_BUDGET_UNITS) -> Task:
    return Task.create(
        user_id="test-user",
        prompt="Plan a boat trip in Salvador.",
        budget_limit_units=budget,
    )


def test_create_task_with_default_budget() -> None:
    task = Task.create(
        user_id="test-user",
        prompt="Plan a trip.",
    )

    assert task.task_id
    assert task.user_id == "test-user"
    assert task.status is TaskStatus.CREATED
    assert task.budget_limit_units == 50_000
    assert task.confirmed_units == 0
    assert task.pending_units == 0
    assert task.available_units == 50_000
    assert task.created_at == task.updated_at


def test_task_identifiers_are_unique() -> None:
    assert make_task().task_id != make_task().task_id


def test_zero_budget_is_allowed() -> None:
    task = make_task(0)

    assert task.available_units == 0
    assert task.budget_limit_units == 0


def test_custom_budget_is_allowed() -> None:
    task = make_task(30_000)

    assert task.available_units == 30_000


@pytest.mark.parametrize(
    "budget",
    [-1, True, False, 0.05, "50000", None, MAX_BUDGET_UNITS + 1],
)
def test_invalid_budget_is_rejected(budget: object) -> None:
    with pytest.raises(ValueError, match="Invalid task budget"):
        make_task(budget)  # type: ignore[arg-type]


@pytest.mark.parametrize("user_id", ["", "   ", "x" * 129])
def test_invalid_user_id_is_rejected(user_id: str) -> None:
    with pytest.raises(ValueError, match="Invalid user identifier"):
        Task.create(
            user_id=user_id,
            prompt="Plan a trip.",
        )


@pytest.mark.parametrize("prompt", ["", "   ", "x" * 10_001])
def test_invalid_prompt_is_rejected(prompt: str) -> None:
    with pytest.raises(ValueError, match="Invalid task prompt"):
        Task.create(
            user_id="test-user",
            prompt=prompt,
        )


def test_budget_cannot_be_modified_directly() -> None:
    task = make_task()

    with pytest.raises(FrozenInstanceError):
        task.budget_limit_units = 100_000  # type: ignore[misc]


def test_created_task_can_start() -> None:
    task = make_task()
    running = task.transition(TaskStatus.RUNNING)

    assert task.status is TaskStatus.CREATED
    assert running.status is TaskStatus.RUNNING
    assert running.task_id == task.task_id
    assert running.budget_limit_units == task.budget_limit_units
    assert running.created_at == task.created_at
    assert running.updated_at >= task.updated_at


@pytest.mark.parametrize(
    "target",
    [
        TaskStatus.COMPLETED,
        TaskStatus.FAILED,
        TaskStatus.BLOCKED,
    ],
)
def test_running_task_can_finish(target: TaskStatus) -> None:
    task = make_task().transition(TaskStatus.RUNNING)

    assert task.transition(target).status is target


@pytest.mark.parametrize(
    "target",
    [
        TaskStatus.CREATED,
        TaskStatus.COMPLETED,
        TaskStatus.FAILED,
        TaskStatus.BLOCKED,
    ],
)
def test_created_task_rejects_invalid_transition(
    target: TaskStatus,
) -> None:
    with pytest.raises(TaskStateError):
        make_task().transition(target)


@pytest.mark.parametrize(
    "status",
    [
        TaskStatus.COMPLETED,
        TaskStatus.FAILED,
        TaskStatus.BLOCKED,
    ],
)
def test_terminal_task_cannot_restart(status: TaskStatus) -> None:
    task = make_task().transition(TaskStatus.RUNNING).transition(status)

    with pytest.raises(TaskStateError):
        task.transition(TaskStatus.RUNNING)


def test_running_task_cannot_start_twice() -> None:
    task = make_task().transition(TaskStatus.RUNNING)

    with pytest.raises(TaskStateError):
        task.transition(TaskStatus.RUNNING)


def test_available_budget_accounts_for_pending_spending() -> None:
    task = make_task().transition(TaskStatus.RUNNING)

    snapshot = replace(
        task,
        confirmed_units=10_000,
        pending_units=30_000,
    )

    assert snapshot.available_units == 10_000


def test_spending_cannot_exceed_budget() -> None:
    task = make_task().transition(TaskStatus.RUNNING)

    with pytest.raises(ValueError, match="Task budget exceeded"):
        replace(
            task,
            confirmed_units=30_000,
            pending_units=30_000,
        )


@pytest.mark.parametrize(
    "amount",
    [-1, True, 1.5, "10000"],
)
def test_invalid_financial_amount_is_rejected(amount: object) -> None:
    task = make_task().transition(TaskStatus.RUNNING)

    with pytest.raises(ValueError, match="Invalid financial amount"):
        replace(task, pending_units=amount)  # type: ignore[arg-type]


def test_unstarted_task_cannot_have_spending() -> None:
    with pytest.raises(ValueError, match="Unstarted task"):
        replace(make_task(), confirmed_units=10_000)


@pytest.mark.parametrize(
    "target",
    [TaskStatus.COMPLETED, TaskStatus.FAILED],
)
def test_pending_spending_prevents_task_completion(
    target: TaskStatus,
) -> None:
    task = replace(
        make_task().transition(TaskStatus.RUNNING),
        pending_units=10_000,
    )

    with pytest.raises(TaskStateError, match="unresolved spending"):
        task.transition(target)


def test_pending_spending_allows_financial_block() -> None:
    task = replace(
        make_task().transition(TaskStatus.RUNNING),
        pending_units=10_000,
    )

    blocked = task.transition(TaskStatus.BLOCKED)

    assert blocked.status is TaskStatus.BLOCKED
    assert blocked.pending_units == 10_000
    assert blocked.available_units == 40_000


def test_failed_task_preserves_confirmed_spending() -> None:
    task = replace(
        make_task().transition(TaskStatus.RUNNING),
        confirmed_units=10_000,
    )

    failed = task.transition(TaskStatus.FAILED)

    assert failed.confirmed_units == 10_000
    assert failed.available_units == 40_000


def test_zero_budget_task_can_complete() -> None:
    task = make_task(0).transition(TaskStatus.RUNNING).transition(TaskStatus.COMPLETED)

    assert task.status is TaskStatus.COMPLETED
    assert task.confirmed_units == 0
    assert task.available_units == 0
