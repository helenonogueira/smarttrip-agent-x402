"""Agent runtime using the isolated AWS payment service."""

from collections.abc import Callable
from dataclasses import dataclass

import boto3
from botocore.config import Config

from buyer.agent.travel_agent import (
    create_bedrock_model,
    create_travel_agent,
)
from buyer.services.lambda_consultation_client import (
    LambdaConsultationClient,
)
from buyer.services.repository_protocol import (
    OperationalRepositoryProtocol,
)
from buyer.services.task_models import Task, TaskStatus
from buyer.services.x402_client import UnresolvedPaymentError


@dataclass(frozen=True, slots=True)
class RemoteAgentSettings:
    """Trusted AgentCore runtime configuration."""

    payment_function_name: str
    seller_base_url: str
    region_name: str = "us-east-1"


def create_remote_agent_runner(
    *,
    repository: OperationalRepositoryProtocol,
    settings: RemoteAgentSettings,
) -> Callable[[Task], str]:
    """Create an agent runner without direct KMS access."""

    if not settings.payment_function_name.strip():
        raise ValueError("Payment function is required.")

    if not settings.seller_base_url.startswith("https://"):
        raise ValueError("Production Seller must use HTTPS.")

    def run(task: Task) -> str:
        current = repository.get(
            task_id=task.task_id,
            user_id=task.user_id,
        )

        if current.status is not TaskStatus.RUNNING:
            raise ValueError("Agent runner requires a running task.")

        lambda_client = boto3.client(
            "lambda",
            region_name=settings.region_name,
            config=Config(
                connect_timeout=10,
                read_timeout=330,
                retries={"total_max_attempts": 1},
            ),
        )

        try:
            client = LambdaConsultationClient(
                client=lambda_client,
                function_name=settings.payment_function_name,
                task_id=current.task_id,
                user_id=current.user_id,
            )

            model = create_bedrock_model(
                region_name=settings.region_name,
                profile_name=None,
            )

            agent = create_travel_agent(
                model=model,
                client=client,
                repository=repository,
                seller_base_url=settings.seller_base_url,
                task_id=current.task_id,
                user_id=current.user_id,
            )

            try:
                result = agent(current.prompt)

            finally:
                if client.blocked:
                    raise UnresolvedPaymentError(
                        "Remote financial execution requires verification."
                    )

            if result.stop_reason != "end_turn":
                raise RuntimeError("Agent execution did not finish normally.")

            recommendation = str(result).strip()

            if not recommendation:
                raise RuntimeError("Agent returned an empty recommendation.")

            return recommendation

        finally:
            lambda_client.close()

    return run
