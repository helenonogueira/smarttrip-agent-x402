"""Tests for SmartTrip agent execution orchestration."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from buyer.services.agent_execution import AgentExecutionService
from buyer.services.operational_repository import OperationalRepository
from buyer.services.task_models import Task, TaskStateError, TaskStatus
from buyer.services.task_repository import TaskNotFoundError

USER_ID = "execution-test-user"
OTHER_USER_ID = "another-user"

RECOMMENDATION = "Recomendacao turistica de teste."


@pytest.fixture
def repository(tmp_path: Path) -> OperationalRepository:
    return OperationalRepository(tmp_path / "operational.sqlite3")


@pytest.fixture
def task(repository: OperationalRepository) -> Task:
    return repository.create(
        Task.create(
            user_id=USER_ID,
            prompt="Planeje um passeio em Salvador.",
            budget_limit_units=50_000,
        )
    )


def test_successful_execution(
    repository: OperationalRepository,
    task: Task,
) -> None:
    runner = Mock(return_value=RECOMMENDATION)

    service = AgentExecutionService(
        repository=repository,
        runner=runner,
    )

    result = service.execute(
        task_id=task.task_id,
        user_id=USER_ID,
    )

    assert result.task.status is TaskStatus.COMPLETED
    assert result.recommendation == RECOMMENDATION
    assert result.payments == []

    persisted = repository.get(
        task_id=task.task_id,
        user_id=USER_ID,
    )

    assert persisted.status is TaskStatus.COMPLETED
    runner.assert_called_once()


def test_task_is_running_during_execution(
    repository: OperationalRepository,
    task: Task,
) -> None:
    def runner(current: Task) -> str:
        assert current.status is TaskStatus.RUNNING

        persisted = repository.get(
            task_id=current.task_id,
            user_id=USER_ID,
        )

        assert persisted.status is TaskStatus.RUNNING
        assert current.prompt == task.prompt

        return RECOMMENDATION

    service = AgentExecutionService(
        repository=repository,
        runner=runner,
    )

    result = service.execute(
        task_id=task.task_id,
        user_id=USER_ID,
    )

    assert result.task.status is TaskStatus.COMPLETED


def test_agent_failure(
    repository: OperationalRepository,
    task: Task,
) -> None:
    runner = Mock(side_effect=RuntimeError("Simulated agent failure."))

    service = AgentExecutionService(
        repository=repository,
        runner=runner,
    )

    result = service.execute(
        task_id=task.task_id,
        user_id=USER_ID,
    )

    assert result.task.status is TaskStatus.FAILED
    assert result.recommendation is None
    assert result.payments == []


@pytest.mark.parametrize(
    "response",
    ["", "   ", None],
)
def test_invalid_agent_response(
    repository: OperationalRepository,
    task: Task,
    response: str | None,
) -> None:
    service = AgentExecutionService(
        repository=repository,
        runner=Mock(return_value=response),
    )

    result = service.execute(
        task_id=task.task_id,
        user_id=USER_ID,
    )

    assert result.task.status is TaskStatus.FAILED
    assert result.recommendation is None


def test_duplicate_execution_is_rejected(
    repository: OperationalRepository,
    task: Task,
) -> None:
    runner = Mock(return_value=RECOMMENDATION)

    service = AgentExecutionService(
        repository=repository,
        runner=runner,
    )

    service.execute(
        task_id=task.task_id,
        user_id=USER_ID,
    )

    with pytest.raises(TaskStateError):
        service.execute(
            task_id=task.task_id,
            user_id=USER_ID,
        )

    runner.assert_called_once()


def test_unknown_task_is_rejected(
    repository: OperationalRepository,
) -> None:
    runner = Mock()

    service = AgentExecutionService(
        repository=repository,
        runner=runner,
    )

    with pytest.raises(TaskNotFoundError):
        service.execute(
            task_id="nonexistent-task",
            user_id=USER_ID,
        )

    runner.assert_not_called()


def test_other_user_task_is_rejected(
    repository: OperationalRepository,
    task: Task,
) -> None:
    runner = Mock()

    service = AgentExecutionService(
        repository=repository,
        runner=runner,
    )

    with pytest.raises(TaskNotFoundError):
        service.execute(
            task_id=task.task_id,
            user_id=OTHER_USER_ID,
        )

    runner.assert_not_called()

    persisted = repository.get(
        task_id=task.task_id,
        user_id=USER_ID,
    )

    assert persisted.status is TaskStatus.CREATED


def test_blocked_task_remains_blocked(
    repository: OperationalRepository,
    task: Task,
) -> None:
    def runner(current: Task) -> str:
        repository.transition(
            task_id=current.task_id,
            user_id=USER_ID,
            target=TaskStatus.BLOCKED,
        )

        return "Execucao interrompida por seguranca."

    service = AgentExecutionService(
        repository=repository,
        runner=runner,
    )

    result = service.execute(
        task_id=task.task_id,
        user_id=USER_ID,
    )

    assert result.task.status is TaskStatus.BLOCKED


def test_failure_after_block_preserves_status(
    repository: OperationalRepository,
    task: Task,
) -> None:
    def runner(current: Task) -> str:
        repository.transition(
            task_id=current.task_id,
            user_id=USER_ID,
            target=TaskStatus.BLOCKED,
        )

        raise RuntimeError("Simulated blocked execution.")

    service = AgentExecutionService(
        repository=repository,
        runner=runner,
    )

    result = service.execute(
        task_id=task.task_id,
        user_id=USER_ID,
    )

    assert result.task.status is TaskStatus.BLOCKED
    assert result.recommendation is None


def test_authorized_budget_is_preserved(
    repository: OperationalRepository,
    task: Task,
) -> None:
    service = AgentExecutionService(
        repository=repository,
        runner=Mock(return_value=RECOMMENDATION),
    )

    result = service.execute(
        task_id=task.task_id,
        user_id=USER_ID,
    )

    assert result.task.budget_limit_units == 50_000
    assert result.task.confirmed_units == 0
    assert result.task.pending_units == 0
    assert result.task.available_units == 50_000


def test_zero_budget_allows_free_execution(
    repository: OperationalRepository,
) -> None:
    task = repository.create(
        Task.create(
            user_id=USER_ID,
            prompt="Liste atracoes gratuitas.",
            budget_limit_units=0,
        )
    )

    service = AgentExecutionService(
        repository=repository,
        runner=Mock(return_value=RECOMMENDATION),
    )

    result = service.execute(
        task_id=task.task_id,
        user_id=USER_ID,
    )

    assert result.task.status is TaskStatus.COMPLETED
    assert result.task.budget_limit_units == 0
    assert result.task.confirmed_units == 0
    assert result.task.pending_units == 0
    assert result.task.available_units == 0
    assert result.payments == []


def test_pending_reservation_blocks_completion(
    repository: OperationalRepository,
    task: Task,
) -> None:
    def runner(current: Task) -> str:
        repository.reserve(
            task_id=current.task_id,
            user_id=USER_ID,
            amount_units=30_000,
        )

        return RECOMMENDATION

    service = AgentExecutionService(
        repository=repository,
        runner=runner,
    )

    result = service.execute(
        task_id=task.task_id,
        user_id=USER_ID,
    )

    assert result.task.status is TaskStatus.BLOCKED
    assert result.task.budget_limit_units == 50_000
    assert result.task.confirmed_units == 0
    assert result.task.pending_units == 30_000
    assert result.task.available_units == 20_000


def test_blocked_task_cannot_be_executed_again(
    repository: OperationalRepository,
    task: Task,
) -> None:
    repository.transition(
        task_id=task.task_id,
        user_id=USER_ID,
        target=TaskStatus.RUNNING,
    )

    repository.transition(
        task_id=task.task_id,
        user_id=USER_ID,
        target=TaskStatus.BLOCKED,
    )

    runner = Mock()

    service = AgentExecutionService(
        repository=repository,
        runner=runner,
    )

    with pytest.raises(TaskStateError):
        service.execute(
            task_id=task.task_id,
            user_id=USER_ID,
        )

    runner.assert_not_called()
