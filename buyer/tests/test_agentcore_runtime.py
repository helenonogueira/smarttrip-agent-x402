"""Tests for the AgentCore HTTP runtime."""

from dataclasses import replace
from unittest.mock import MagicMock

import pytest
from buyer.agent.runtime import app
from buyer.services.task_models import Task, TaskStatus
from buyer.services.x402_client import UnresolvedPaymentError
from fastapi.testclient import TestClient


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
def runtime_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AWS_PROFILE", raising=False)

    monkeypatch.delenv(
        "SMARTTRIP_DEVELOPMENT_MODE",
        raising=False,
    )

    monkeypatch.setenv("AWS_REGION", "us-east-1")

    monkeypatch.setenv(
        "PAYMENT_FUNCTION_NAME",
        "smarttrip-payment-service",
    )

    monkeypatch.setenv(
        "SELLER_BASE_URL",
        "https://seller.example.com",
    )

    monkeypatch.setenv(
        "OPERATIONAL_TABLE",
        "smarttrip-operational",
    )


@pytest.fixture
def dependencies(
    monkeypatch: pytest.MonkeyPatch,
    running_task: Task,
) -> dict[str, MagicMock]:
    dynamodb = MagicMock()
    boto_factory = MagicMock(return_value=dynamodb)

    repository = MagicMock()
    repository.get.return_value = running_task

    repository_factory = MagicMock(
        return_value=repository,
    )

    runner = MagicMock(
        return_value="Recommended itinerary.",
    )

    runner_factory = MagicMock(return_value=runner)

    module = "buyer.agent.runtime"

    monkeypatch.setattr(
        f"{module}.boto3.client",
        boto_factory,
    )

    monkeypatch.setattr(
        f"{module}.DynamoDBOperationalRepository",
        repository_factory,
    )

    monkeypatch.setattr(
        f"{module}.create_remote_agent_runner",
        runner_factory,
    )

    return {
        "dynamodb": dynamodb,
        "boto_factory": boto_factory,
        "repository": repository,
        "repository_factory": repository_factory,
        "runner": runner,
        "runner_factory": runner_factory,
    }


def invocation_payload(task: Task) -> dict[str, str]:
    return {
        "task_id": task.task_id,
        "user_id": task.user_id,
    }


def test_runtime_health_check() -> None:
    with TestClient(app) as client:
        response = client.get("/ping")

    assert response.status_code == 200
    assert response.json() == {"status": "Healthy"}


def test_successful_runtime_invocation(
    runtime_environment: None,
    running_task: Task,
    dependencies: dict[str, MagicMock],
) -> None:
    with TestClient(app) as client:
        response = client.post(
            "/invocations",
            json=invocation_payload(running_task),
        )

    assert response.status_code == 200

    assert response.json() == {
        "status": "ok",
        "recommendation": "Recommended itinerary.",
    }

    dependencies["repository"].get.assert_called_once_with(
        task_id=running_task.task_id,
        user_id=running_task.user_id,
    )

    dependencies["repository"].claim_agent_invocation.assert_called_once_with(
        task_id=running_task.task_id,
        user_id=running_task.user_id,
    )

    dependencies["runner"].assert_called_once_with(
        running_task,
    )

    dependencies["dynamodb"].close.assert_called_once()


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"task_id": "", "user_id": "user"},
        {"task_id": "task", "user_id": ""},
        {"task_id": 123, "user_id": "user"},
        {
            "task_id": "task",
            "user_id": "user",
            "budget_limit_units": 999999,
        },
    ],
)
def test_rejects_invalid_invocation_payload(
    payload: dict[str, object],
    dependencies: dict[str, MagicMock],
) -> None:
    with TestClient(app) as client:
        response = client.post(
            "/invocations",
            json=payload,
        )

    assert response.status_code == 422

    dependencies["boto_factory"].assert_not_called()
    dependencies["runner"].assert_not_called()


@pytest.mark.parametrize(
    "variable",
    [
        "PAYMENT_FUNCTION_NAME",
        "SELLER_BASE_URL",
        "OPERATIONAL_TABLE",
    ],
)
@pytest.mark.parametrize(
    "value",
    ["", "REPLACE_ME"],
)
def test_rejects_invalid_runtime_configuration(
    runtime_environment: None,
    running_task: Task,
    dependencies: dict[str, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
    variable: str,
    value: str,
) -> None:
    monkeypatch.setenv(variable, value)

    with TestClient(app) as client, pytest.raises(RuntimeError, match=variable):
        client.post(
            "/invocations",
            json=invocation_payload(running_task),
        )

    dependencies["boto_factory"].assert_not_called()


@pytest.mark.parametrize(
    ("variable", "value", "message"),
    [
        (
            "SMARTTRIP_DEVELOPMENT_MODE",
            "1",
            "Development mode is forbidden",
        ),
        (
            "AWS_PROFILE",
            "local-profile",
            "IAM execution role",
        ),
    ],
)
def test_rejects_local_execution_configuration(
    runtime_environment: None,
    running_task: Task,
    dependencies: dict[str, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
    variable: str,
    value: str,
    message: str,
) -> None:
    monkeypatch.setenv(variable, value)

    with TestClient(app) as client, pytest.raises(RuntimeError, match=message):
        client.post(
            "/invocations",
            json=invocation_payload(running_task),
        )

    dependencies["boto_factory"].assert_not_called()


def test_rejects_non_running_task(
    runtime_environment: None,
    running_task: Task,
    dependencies: dict[str, MagicMock],
) -> None:
    dependencies["repository"].get.return_value = replace(
        running_task,
        status=TaskStatus.CREATED,
    )

    with TestClient(app) as client:
        response = client.post(
            "/invocations",
            json=invocation_payload(running_task),
        )

    assert response.json() == {
        "status": "error",
        "code": "TASK_UNAVAILABLE",
    }

    dependencies["repository"].claim_agent_invocation.assert_not_called()

    dependencies["runner_factory"].assert_not_called()
    dependencies["dynamodb"].close.assert_called_once()


def test_duplicate_invocation_does_not_start_agent(
    runtime_environment: None,
    running_task: Task,
    dependencies: dict[str, MagicMock],
) -> None:
    dependencies["repository"].claim_agent_invocation.side_effect = RuntimeError(
        "Invocation already claimed.",
    )

    with TestClient(app) as client:
        response = client.post(
            "/invocations",
            json=invocation_payload(running_task),
        )

    assert response.json() == {
        "status": "error",
        "code": "EXECUTION_UNRESOLVED",
    }

    dependencies["runner_factory"].assert_not_called()
    dependencies["runner"].assert_not_called()
    dependencies["dynamodb"].close.assert_called_once()


@pytest.mark.parametrize(
    ("error", "expected_code"),
    [
        (
            UnresolvedPaymentError("Payment unresolved."),
            "PAYMENT_UNRESOLVED",
        ),
        (
            RuntimeError("Model unavailable."),
            "EXECUTION_UNRESOLVED",
        ),
    ],
)
def test_runtime_execution_failure(
    runtime_environment: None,
    running_task: Task,
    dependencies: dict[str, MagicMock],
    error: Exception,
    expected_code: str,
) -> None:
    dependencies["runner"].side_effect = error

    with TestClient(app) as client:
        response = client.post(
            "/invocations",
            json=invocation_payload(running_task),
        )

    assert response.json() == {
        "status": "error",
        "code": expected_code,
    }

    dependencies["runner"].assert_called_once()
    dependencies["dynamodb"].close.assert_called_once()
