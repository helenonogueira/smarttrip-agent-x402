"""Tests for SmartTrip agent construction."""

from collections.abc import Callable
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from buyer.agent.prompts import SYSTEM_PROMPT
from buyer.agent.travel_agent import (
    DEFAULT_MODEL_ID,
    DEFAULT_REGION,
    MODEL_MAX_TOKENS,
    MODEL_TEMPERATURE,
    create_bedrock_model,
    create_travel_agent,
)
from buyer.services.operational_repository import OperationalRepository
from buyer.services.operational_x402_client import OperationalX402HttpClient
from buyer.services.task_models import Task, TaskStatus
from buyer.services.task_repository import TaskNotFoundError
from strands.models import BedrockModel

USER_ID = "agent-test-user"
SELLER_URL = "http://localhost:3001"

AgentContext = tuple[
    OperationalRepository,
    Task,
    Mock,
    Mock,
]


@pytest.fixture
def agent_context(tmp_path: Path) -> AgentContext:
    """Create isolated dependencies for agent construction."""

    repository = OperationalRepository(tmp_path / "operational.sqlite3")

    task = repository.create(
        Task.create(
            user_id=USER_ID,
            prompt="Planeje uma viagem para Salvador.",
            budget_limit_units=50_000,
        )
    )

    task = repository.transition(
        task_id=task.task_id,
        user_id=USER_ID,
        target=TaskStatus.RUNNING,
    )

    client = Mock(spec=OperationalX402HttpClient)
    model = Mock(spec=BedrockModel)

    return repository, task, client, model


def test_create_bedrock_model_with_profile() -> None:
    with (
        patch("buyer.agent.travel_agent.boto3.Session") as session_factory,
        patch("buyer.agent.travel_agent.BedrockModel") as model_factory,
    ):
        result = create_bedrock_model(
            profile_name="heleno",
        )

        session_factory.assert_called_once_with(
            profile_name="heleno",
            region_name=DEFAULT_REGION,
        )

        model_factory.assert_called_once_with(
            model_id=DEFAULT_MODEL_ID,
            boto_session=session_factory.return_value,
            temperature=MODEL_TEMPERATURE,
            max_tokens=MODEL_MAX_TOKENS,
        )

        assert result is model_factory.return_value


def test_create_bedrock_model_without_profile() -> None:
    with (
        patch("buyer.agent.travel_agent.boto3.Session") as session_factory,
        patch("buyer.agent.travel_agent.BedrockModel") as model_factory,
    ):
        result = create_bedrock_model()

        session_factory.assert_called_once_with(
            profile_name=None,
            region_name=DEFAULT_REGION,
        )

        model_factory.assert_called_once()

        assert result is model_factory.return_value


def test_create_travel_agent(
    agent_context: AgentContext,
) -> None:
    repository, task, client, model = agent_context

    with patch("buyer.agent.travel_agent.Agent") as agent_factory:
        result = create_travel_agent(
            model=model,
            client=client,
            repository=repository,
            seller_base_url=SELLER_URL,
            task_id=task.task_id,
            user_id=USER_ID,
        )

        agent_factory.assert_called_once()

        arguments = agent_factory.call_args.kwargs

        assert arguments["model"] is model
        assert arguments["system_prompt"] == SYSTEM_PROMPT
        assert arguments["callback_handler"] is None

        tools: list[Callable[..., object]] = arguments["tools"]

        assert len(tools) == 7

        assert {item.__name__ for item in tools} == {
            "listar_atracoes",
            "listar_ofertas",
            "consultar_orcamento",
            "consultar_agenda",
            "consultar_bilheteria",
            "consultar_mobilidade",
            "calcular_viabilidade_horario",
        }

        assert result is agent_factory.return_value

        client.get.assert_not_called()


@pytest.mark.parametrize(
    "status",
    [
        TaskStatus.COMPLETED,
        TaskStatus.FAILED,
        TaskStatus.BLOCKED,
    ],
)
def test_terminal_task_cannot_create_agent(
    agent_context: AgentContext,
    status: TaskStatus,
) -> None:
    repository, task, client, model = agent_context

    repository.transition(
        task_id=task.task_id,
        user_id=USER_ID,
        target=status,
    )

    with (
        patch("buyer.agent.travel_agent.Agent") as agent_factory,
        pytest.raises(
            ValueError,
            match="running task",
        ),
    ):
        create_travel_agent(
            model=model,
            client=client,
            repository=repository,
            seller_base_url=SELLER_URL,
            task_id=task.task_id,
            user_id=USER_ID,
        )

    agent_factory.assert_not_called()
    client.get.assert_not_called()


def test_created_task_cannot_create_agent(
    agent_context: AgentContext,
) -> None:
    repository, _, client, model = agent_context

    task = repository.create(
        Task.create(
            user_id=USER_ID,
            prompt="Planeje uma viagem.",
            budget_limit_units=50_000,
        )
    )

    with (
        patch("buyer.agent.travel_agent.Agent") as agent_factory,
        pytest.raises(
            ValueError,
            match="running task",
        ),
    ):
        create_travel_agent(
            model=model,
            client=client,
            repository=repository,
            seller_base_url=SELLER_URL,
            task_id=task.task_id,
            user_id=USER_ID,
        )

    agent_factory.assert_not_called()
    client.get.assert_not_called()


def test_other_user_cannot_create_agent(
    agent_context: AgentContext,
) -> None:
    repository, task, client, model = agent_context

    with (
        patch("buyer.agent.travel_agent.Agent") as agent_factory,
        pytest.raises(TaskNotFoundError),
    ):
        create_travel_agent(
            model=model,
            client=client,
            repository=repository,
            seller_base_url=SELLER_URL,
            task_id=task.task_id,
            user_id="another-user",
        )

    agent_factory.assert_not_called()
    client.get.assert_not_called()


def test_agent_instances_are_isolated(
    agent_context: AgentContext,
) -> None:
    repository, task, client, model = agent_context

    with patch("buyer.agent.travel_agent.Agent") as agent_factory:
        agent_factory.side_effect = [
            Mock(),
            Mock(),
        ]

        first = create_travel_agent(
            model=model,
            client=client,
            repository=repository,
            seller_base_url=SELLER_URL,
            task_id=task.task_id,
            user_id=USER_ID,
        )

        second = create_travel_agent(
            model=model,
            client=client,
            repository=repository,
            seller_base_url=SELLER_URL,
            task_id=task.task_id,
            user_id=USER_ID,
        )

        assert first is not second

        first_tools = agent_factory.call_args_list[0].kwargs["tools"]

        second_tools = agent_factory.call_args_list[1].kwargs["tools"]

        assert first_tools is not second_tools

        assert all(
            first_tool is not second_tool
            for first_tool, second_tool in zip(
                first_tools,
                second_tools,
                strict=True,
            )
        )

        assert agent_factory.call_count == 2

        client.get.assert_not_called()
