"""SmartTrip agent construction and model configuration."""

import boto3
from strands import Agent
from strands.models import BedrockModel

from buyer.agent.prompts import SYSTEM_PROMPT
from buyer.services.operational_repository import OperationalRepository
from buyer.services.operational_x402_client import OperationalX402HttpClient
from buyer.services.task_models import TaskStatus
from buyer.tools.travel_tools import create_travel_tools

DEFAULT_MODEL_ID = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
DEFAULT_REGION = "us-east-1"

MODEL_TEMPERATURE = 0.0
MODEL_MAX_TOKENS = 4096


def create_bedrock_model(
    *,
    region_name: str = DEFAULT_REGION,
    profile_name: str | None = None,
) -> BedrockModel:
    """Create the Bedrock model using AWS-managed credentials."""

    session = boto3.Session(
        profile_name=profile_name,
        region_name=region_name,
    )

    return BedrockModel(
        model_id=DEFAULT_MODEL_ID,
        boto_session=session,
        temperature=MODEL_TEMPERATURE,
        max_tokens=MODEL_MAX_TOKENS,
    )


def create_travel_agent(
    *,
    model: BedrockModel,
    client: OperationalX402HttpClient,
    repository: OperationalRepository,
    seller_base_url: str,
    task_id: str,
    user_id: str,
) -> Agent:
    """Create an isolated agent bound to an authenticated task."""

    task = repository.get(
        task_id=task_id,
        user_id=user_id,
    )

    if task.status is not TaskStatus.RUNNING:
        raise ValueError("The agent requires a running task.")

    tools = create_travel_tools(
        client=client,
        repository=repository,
        seller_base_url=seller_base_url,
        task_id=task_id,
        user_id=user_id,
    )

    return Agent(
        model=model,
        system_prompt=SYSTEM_PROMPT,
        tools=list(tools),
        callback_handler=None,
    )
