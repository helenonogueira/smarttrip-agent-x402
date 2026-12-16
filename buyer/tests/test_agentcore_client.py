"""Tests for remote AgentCore execution."""

import json
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from buyer.services.agent_execution import AgentExecutionService
from buyer.services.agentcore_client import (
    AgentCoreClient,
    AgentCoreSettings,
)
from buyer.services.operational_repository import OperationalRepository
from buyer.services.task_models import Task, TaskStatus
from buyer.services.x402_client import UnresolvedPaymentError

RUNTIME_ARN = (
    "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/smarttrip_agent-Test123"
)


@pytest.fixture
def aws_client(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    client = MagicMock()

    monkeypatch.setattr(
        "buyer.services.agentcore_client.boto3.client",
        MagicMock(return_value=client),
    )

    return client


@pytest.fixture
def runner() -> AgentCoreClient:
    return AgentCoreClient(
        settings=AgentCoreSettings(
            runtime_arn=RUNTIME_ARN,
        ),
    )


@pytest.fixture
def running_task() -> Task:
    from dataclasses import replace

    return replace(
        Task.create(
            user_id="agentcore-test-user",
            prompt="Planeje uma viagem para Salvador.",
            budget_limit_units=50_000,
        ),
        status=TaskStatus.RUNNING,
    )


def test_successful_remote_execution(
    aws_client: MagicMock,
    runner: AgentCoreClient,
    running_task: Task,
) -> None:
    stream = BytesIO(
        json.dumps(
            {
                "status": "ok",
                "recommendation": "Visite o Pelourinho.",
            },
        ).encode(),
    )

    aws_client.invoke_agent_runtime.return_value = {
        "statusCode": 200,
        "contentType": "application/json",
        "response": stream,
    }

    assert runner(running_task) == "Visite o Pelourinho."

    aws_client.invoke_agent_runtime.assert_called_once()

    arguments = aws_client.invoke_agent_runtime.call_args.kwargs

    assert arguments["agentRuntimeArn"] == RUNTIME_ARN
    assert arguments["qualifier"] == "DEFAULT"

    assert arguments["runtimeSessionId"] == (f"smarttrip-{running_task.task_id}")

    assert json.loads(arguments["payload"]) == {
        "task_id": running_task.task_id,
        "user_id": running_task.user_id,
    }

    assert stream.closed
    aws_client.close.assert_called_once()


def test_timeout_is_not_retried(
    aws_client: MagicMock,
    runner: AgentCoreClient,
    running_task: Task,
) -> None:
    aws_client.invoke_agent_runtime.side_effect = TimeoutError("Runtime timeout")

    with pytest.raises(UnresolvedPaymentError):
        runner(running_task)

    aws_client.invoke_agent_runtime.assert_called_once()
    aws_client.close.assert_called_once()


@pytest.mark.parametrize(
    "payload",
    [
        b"invalid-json",
        b"[]",
        b'{"status":"error","code":"PAYMENT_UNRESOLVED"}',
        b'{"status":"error","code":"EXECUTION_UNRESOLVED"}',
        b'{"status":"ok","recommendation":""}',
        b'{"status":"ok","recommendation":123}',
        b'{"status":"ok"}',
    ],
)
def test_invalid_runtime_response_is_blocked(
    aws_client: MagicMock,
    runner: AgentCoreClient,
    running_task: Task,
    payload: bytes,
) -> None:
    aws_client.invoke_agent_runtime.return_value = {
        "statusCode": 200,
        "contentType": "application/json",
        "response": BytesIO(payload),
    }

    with pytest.raises(UnresolvedPaymentError):
        runner(running_task)

    aws_client.invoke_agent_runtime.assert_called_once()


def test_remote_failure_blocks_persisted_task(
    aws_client: MagicMock,
    runner: AgentCoreClient,
    tmp_path: Path,
) -> None:
    repository = OperationalRepository(
        tmp_path / "agentcore.sqlite3",
    )

    task = repository.create(
        Task.create(
            user_id="agentcore-test-user",
            prompt="Planeje uma viagem.",
            budget_limit_units=50_000,
        ),
    )

    aws_client.invoke_agent_runtime.side_effect = TimeoutError(
        "Remote execution unresolved"
    )

    service = AgentExecutionService(
        repository=repository,
        runner=runner,
    )

    result = service.execute(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert result.task.status is TaskStatus.BLOCKED
    assert result.recommendation is None
    assert result.task.confirmed_units == 0
    assert result.task.pending_units == 0

    aws_client.invoke_agent_runtime.assert_called_once()
