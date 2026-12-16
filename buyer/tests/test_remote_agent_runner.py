"""Tests for isolated remote agent execution."""

from dataclasses import replace
from unittest.mock import MagicMock

import pytest
from buyer.agent.remote_agent_runner import (
    RemoteAgentSettings,
    create_remote_agent_runner,
)
from buyer.services.task_models import Task, TaskStatus
from buyer.services.x402_client import UnresolvedPaymentError


@pytest.fixture
def running_task() -> Task:
    return replace(
        Task.create(
            user_id="test-user",
            prompt="Plan a trip to Salvador.",
            budget_limit_units=50000,
        ),
        status=TaskStatus.RUNNING,
    )


@pytest.fixture
def settings() -> RemoteAgentSettings:
    return RemoteAgentSettings(
        payment_function_name="smarttrip-payment-service",
        seller_base_url="https://seller.example.com",
    )


@pytest.fixture
def dependencies(
    monkeypatch: pytest.MonkeyPatch,
    running_task: Task,
) -> dict[str, MagicMock]:
    repository = MagicMock()
    repository.get.return_value = running_task

    lambda_client = MagicMock()
    boto_factory = MagicMock(return_value=lambda_client)

    consultation_client = MagicMock()
    consultation_client.blocked = False

    consultation_factory = MagicMock(
        return_value=consultation_client,
    )

    model_factory = MagicMock()

    result = MagicMock()
    result.stop_reason = "end_turn"
    result.configure_mock(**{"__str__.return_value": "Recommended itinerary."})

    agent = MagicMock(return_value=result)
    agent_factory = MagicMock(return_value=agent)

    module = "buyer.agent.remote_agent_runner"

    monkeypatch.setattr(
        f"{module}.boto3.client",
        boto_factory,
    )

    monkeypatch.setattr(
        f"{module}.LambdaConsultationClient",
        consultation_factory,
    )

    monkeypatch.setattr(
        f"{module}.create_bedrock_model",
        model_factory,
    )

    monkeypatch.setattr(
        f"{module}.create_travel_agent",
        agent_factory,
    )

    return {
        "repository": repository,
        "lambda_client": lambda_client,
        "boto_factory": boto_factory,
        "consultation_client": consultation_client,
        "consultation_factory": consultation_factory,
        "model_factory": model_factory,
        "agent_factory": agent_factory,
        "agent": agent,
        "result": result,
    }


def test_successful_remote_agent_execution(
    running_task: Task,
    settings: RemoteAgentSettings,
    dependencies: dict[str, MagicMock],
) -> None:
    runner = create_remote_agent_runner(
        repository=dependencies["repository"],
        settings=settings,
    )

    assert runner(running_task) == "Recommended itinerary."

    dependencies["repository"].get.assert_called_once_with(
        task_id=running_task.task_id,
        user_id=running_task.user_id,
    )

    dependencies["consultation_factory"].assert_called_once_with(
        client=dependencies["lambda_client"],
        function_name=settings.payment_function_name,
        task_id=running_task.task_id,
        user_id=running_task.user_id,
    )

    dependencies["model_factory"].assert_called_once_with(
        region_name="us-east-1",
        profile_name=None,
    )

    dependencies["agent"].assert_called_once_with(
        running_task.prompt,
    )

    dependencies["lambda_client"].close.assert_called_once()


@pytest.mark.parametrize(
    ("function_name", "seller_url", "message"),
    [
        ("", "https://seller.example.com", "Payment function"),
        ("  ", "https://seller.example.com", "Payment function"),
        ("payment", "http://seller.example.com", "HTTPS"),
    ],
)
def test_invalid_remote_configuration(
    function_name: str,
    seller_url: str,
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        create_remote_agent_runner(
            repository=MagicMock(),
            settings=RemoteAgentSettings(
                payment_function_name=function_name,
                seller_base_url=seller_url,
            ),
        )


def test_rejects_non_running_task(
    running_task: Task,
    settings: RemoteAgentSettings,
    dependencies: dict[str, MagicMock],
) -> None:
    dependencies["repository"].get.return_value = replace(
        running_task,
        status=TaskStatus.CREATED,
    )

    runner = create_remote_agent_runner(
        repository=dependencies["repository"],
        settings=settings,
    )

    with pytest.raises(ValueError, match="running task"):
        runner(running_task)

    dependencies["boto_factory"].assert_not_called()
    dependencies["agent"].assert_not_called()


def test_blocks_unresolved_financial_execution(
    running_task: Task,
    settings: RemoteAgentSettings,
    dependencies: dict[str, MagicMock],
) -> None:
    dependencies["consultation_client"].blocked = True

    runner = create_remote_agent_runner(
        repository=dependencies["repository"],
        settings=settings,
    )

    with pytest.raises(UnresolvedPaymentError):
        runner(running_task)

    dependencies["agent"].assert_called_once()
    dependencies["lambda_client"].close.assert_called_once()


def test_rejects_incomplete_agent_execution(
    running_task: Task,
    settings: RemoteAgentSettings,
    dependencies: dict[str, MagicMock],
) -> None:
    dependencies["result"].stop_reason = "max_tokens"

    runner = create_remote_agent_runner(
        repository=dependencies["repository"],
        settings=settings,
    )

    with pytest.raises(RuntimeError, match="finish normally"):
        runner(running_task)

    dependencies["lambda_client"].close.assert_called_once()


def test_rejects_empty_recommendation(
    running_task: Task,
    settings: RemoteAgentSettings,
    dependencies: dict[str, MagicMock],
) -> None:
    dependencies["result"].configure_mock(**{"__str__.return_value": "   "})

    runner = create_remote_agent_runner(
        repository=dependencies["repository"],
        settings=settings,
    )

    with pytest.raises(RuntimeError, match="empty recommendation"):
        runner(running_task)

    dependencies["lambda_client"].close.assert_called_once()


def test_agent_failure_closes_lambda_client(
    running_task: Task,
    settings: RemoteAgentSettings,
    dependencies: dict[str, MagicMock],
) -> None:
    dependencies["agent"].side_effect = RuntimeError(
        "Model unavailable.",
    )

    runner = create_remote_agent_runner(
        repository=dependencies["repository"],
        settings=settings,
    )

    with pytest.raises(RuntimeError, match="Model unavailable"):
        runner(running_task)

    dependencies["agent"].assert_called_once()
    dependencies["lambda_client"].close.assert_called_once()
