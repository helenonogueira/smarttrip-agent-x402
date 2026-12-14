"""Tests for SmartTrip agent runtime integration."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from buyer.agent.agent_runner import (
    AgentRunnerSettings,
    create_agent_runner,
)
from buyer.services.operational_repository import OperationalRepository
from buyer.services.task_models import Task, TaskStatus

USER_ID = "runner-test-user"
SELLER_URL = "http://localhost:3001"
SELLER_ADDRESS = "0x" + "22" * 20
BUYER_ADDRESS = "0x" + "11" * 20

MODULE = "buyer.agent.agent_runner"

RECOMMENDATION = "Roteiro turistico de teste."


@pytest.fixture
def repository(tmp_path: Path) -> OperationalRepository:
    return OperationalRepository(tmp_path / "operational.sqlite3")


@pytest.fixture
def task(repository: OperationalRepository) -> Task:
    created = repository.create(
        Task.create(
            user_id=USER_ID,
            prompt="Planeje um passeio em Salvador.",
            budget_limit_units=50_000,
        )
    )

    return repository.transition(
        task_id=created.task_id,
        user_id=USER_ID,
        target=TaskStatus.RUNNING,
    )


@pytest.fixture
def settings() -> AgentRunnerSettings:
    return AgentRunnerSettings(
        kms_key_id="test-kms-key",
        seller_base_url=SELLER_URL,
        seller_address=SELLER_ADDRESS,
        region_name="us-east-1",
        profile_name="test-profile",
    )


@pytest.fixture
def configured_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "BUYER_KMS_KEY_ID",
        "test-kms-key",
    )

    monkeypatch.setenv(
        "SELLER_BASE_URL",
        SELLER_URL + "/",
    )

    monkeypatch.setenv(
        "SELLER_WALLET_ADDRESS",
        SELLER_ADDRESS,
    )

    monkeypatch.setenv(
        "AWS_REGION",
        "us-east-1",
    )

    monkeypatch.setenv(
        "AWS_PROFILE",
        "test-profile",
    )


@pytest.fixture
def runtime() -> Iterator[dict[str, Any]]:
    with (
        patch(f"{MODULE}.boto3.Session") as session,
        patch(f"{MODULE}.KMSWallet") as wallet,
        patch(f"{MODULE}.KMSSigner") as kms_signer,
        patch(f"{MODULE}.KMSX402Signer") as signer,
        patch(f"{MODULE}.create_bedrock_model") as model,
        patch(f"{MODULE}.OperationalX402HttpClient") as client,
        patch(f"{MODULE}.create_travel_agent") as agent,
    ):
        wallet.return_value.get_address.return_value = BUYER_ADDRESS

        result = MagicMock(**{"__str__.return_value": RECOMMENDATION})
        result.stop_reason = "end_turn"

        agent.return_value.return_value = result

        yield {
            "session": session,
            "kms_client": session.return_value.client.return_value,
            "wallet": wallet,
            "kms_signer": kms_signer,
            "signer": signer,
            "model": model,
            "client": client,
            "agent": agent,
            "result": result,
        }


def test_load_environment(
    configured_environment: None,
) -> None:
    settings = AgentRunnerSettings.from_environment()

    assert settings.kms_key_id == "test-kms-key"
    assert settings.seller_base_url == SELLER_URL
    assert settings.seller_address == SELLER_ADDRESS
    assert settings.region_name == "us-east-1"
    assert settings.profile_name == "test-profile"


@pytest.mark.parametrize(
    "name",
    [
        "BUYER_KMS_KEY_ID",
        "SELLER_BASE_URL",
        "SELLER_WALLET_ADDRESS",
    ],
)
def test_missing_required_environment(
    configured_environment: None,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    monkeypatch.delenv(name, raising=False)

    with pytest.raises(RuntimeError, match=name):
        AgentRunnerSettings.from_environment()


@pytest.mark.parametrize(
    "value",
    ["", "   ", "REPLACE_KMS_KEY"],
)
def test_invalid_environment(
    configured_environment: None,
    monkeypatch: pytest.MonkeyPatch,
    value: str,
) -> None:
    monkeypatch.setenv("BUYER_KMS_KEY_ID", value)

    with pytest.raises(
        RuntimeError,
        match="BUYER_KMS_KEY_ID",
    ):
        AgentRunnerSettings.from_environment()


def test_optional_aws_configuration(
    configured_environment: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_REGION", raising=False)

    settings = AgentRunnerSettings.from_environment()

    assert settings.profile_name is None
    assert settings.region_name == "us-east-1"


def test_runner_creation_does_not_call_aws(
    repository: OperationalRepository,
    settings: AgentRunnerSettings,
    runtime: dict[str, Any],
) -> None:
    runner = create_agent_runner(
        repository=repository,
        settings=settings,
    )

    assert callable(runner)

    runtime["session"].assert_not_called()
    runtime["model"].assert_not_called()
    runtime["client"].assert_not_called()


def test_successful_agent_execution(
    repository: OperationalRepository,
    settings: AgentRunnerSettings,
    task: Task,
    runtime: dict[str, Any],
) -> None:
    runner = create_agent_runner(
        repository=repository,
        settings=settings,
    )

    response = runner(task)

    assert response == RECOMMENDATION

    runtime["session"].assert_called_once_with(
        profile_name="test-profile",
        region_name="us-east-1",
    )

    runtime["wallet"].assert_called_once_with(
        runtime["kms_client"],
        settings.kms_key_id,
    )

    runtime["kms_signer"].assert_called_once_with(
        runtime["kms_client"],
        settings.kms_key_id,
        BUYER_ADDRESS,
    )

    runtime["signer"].assert_called_once_with(
        runtime["kms_signer"].return_value,
    )

    runtime["model"].assert_called_once_with(
        region_name="us-east-1",
        profile_name="test-profile",
    )

    client_arguments = runtime["client"].call_args.kwargs

    assert client_arguments["repository"] is repository
    assert client_arguments["task_id"] == task.task_id
    assert client_arguments["user_id"] == USER_ID

    runtime["agent"].return_value.assert_called_once_with(
        task.prompt,
    )

    runtime["client"].return_value.close.assert_called_once()
    runtime["kms_client"].close.assert_called_once()

    runtime["kms_client"].sign.assert_not_called()


def test_kms_retries_are_disabled(
    repository: OperationalRepository,
    settings: AgentRunnerSettings,
    task: Task,
    runtime: dict[str, Any],
) -> None:
    runner = create_agent_runner(
        repository=repository,
        settings=settings,
    )

    runner(task)

    call = runtime["session"].return_value.client.call_args

    assert call.args == ("kms",)
    assert call.kwargs["config"].retries["total_max_attempts"] == 1


def test_non_running_task_is_rejected(
    repository: OperationalRepository,
    settings: AgentRunnerSettings,
    runtime: dict[str, Any],
) -> None:
    created = repository.create(
        Task.create(
            user_id=USER_ID,
            prompt="Liste atracoes gratuitas.",
        )
    )

    runner = create_agent_runner(
        repository=repository,
        settings=settings,
    )

    with pytest.raises(
        ValueError,
        match="running task",
    ):
        runner(created)

    runtime["session"].assert_not_called()


@pytest.mark.parametrize(
    "stop_reason",
    ["max_tokens", "guardrail_intervened", "tool_use"],
)
def test_abnormal_stop_reason(
    repository: OperationalRepository,
    settings: AgentRunnerSettings,
    task: Task,
    runtime: dict[str, Any],
    stop_reason: str,
) -> None:
    runtime["result"].stop_reason = stop_reason

    runner = create_agent_runner(
        repository=repository,
        settings=settings,
    )

    with pytest.raises(
        RuntimeError,
        match="did not finish normally",
    ):
        runner(task)

    runtime["client"].return_value.close.assert_called_once()
    runtime["kms_client"].close.assert_called_once()


def test_empty_recommendation(
    repository: OperationalRepository,
    settings: AgentRunnerSettings,
    task: Task,
    runtime: dict[str, Any],
) -> None:
    runtime["result"].__str__.return_value = "   "

    runner = create_agent_runner(
        repository=repository,
        settings=settings,
    )

    with pytest.raises(
        RuntimeError,
        match="empty recommendation",
    ):
        runner(task)

    runtime["client"].return_value.close.assert_called_once()
    runtime["kms_client"].close.assert_called_once()


def test_agent_exception_closes_clients(
    repository: OperationalRepository,
    settings: AgentRunnerSettings,
    task: Task,
    runtime: dict[str, Any],
) -> None:
    runtime["agent"].return_value.side_effect = RuntimeError("Simulated agent failure.")

    runner = create_agent_runner(
        repository=repository,
        settings=settings,
    )

    with pytest.raises(
        RuntimeError,
        match="Simulated agent failure",
    ):
        runner(task)

    runtime["client"].return_value.close.assert_called_once()
    runtime["kms_client"].close.assert_called_once()


def test_wallet_failure_closes_kms_client(
    repository: OperationalRepository,
    settings: AgentRunnerSettings,
    task: Task,
    runtime: dict[str, Any],
) -> None:
    runtime["wallet"].return_value.get_address.side_effect = RuntimeError(
        "Simulated KMS failure."
    )

    runner = create_agent_runner(
        repository=repository,
        settings=settings,
    )

    with pytest.raises(
        RuntimeError,
        match="Simulated KMS failure",
    ):
        runner(task)

    runtime["kms_client"].close.assert_called_once()
    runtime["client"].assert_not_called()
    runtime["model"].assert_not_called()
