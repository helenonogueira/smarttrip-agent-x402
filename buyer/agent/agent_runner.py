"""Connect SmartTrip task execution to Bedrock and secure x402 payments."""

import os
from dataclasses import dataclass

import boto3
from botocore.config import Config

from buyer.agent.travel_agent import (
    DEFAULT_REGION,
    create_bedrock_model,
    create_travel_agent,
)
from buyer.services.agent_execution import AgentRunner
from buyer.services.kms_signer import KMSSigner
from buyer.services.kms_wallet import KMSWallet
from buyer.services.operational_x402_client import OperationalX402HttpClient
from buyer.services.payment_validator import PaymentPolicy
from buyer.services.repository_protocol import OperationalRepositoryProtocol
from buyer.services.task_models import Task, TaskStatus
from buyer.services.x402_signer import KMSX402Signer


def required_environment(name: str) -> str:
    """Read a required deployment configuration value."""

    value = os.getenv(name, "").strip()

    if not value or value.startswith("REPLACE_"):
        raise RuntimeError(f"Missing or invalid configuration: {name}.")

    return value


@dataclass(frozen=True, slots=True)
class AgentRunnerSettings:
    """Trusted configuration for the SmartTrip agent runtime."""

    kms_key_id: str
    seller_base_url: str
    seller_address: str
    region_name: str = DEFAULT_REGION
    profile_name: str | None = None

    @classmethod
    def from_environment(cls) -> "AgentRunnerSettings":
        """Load runtime configuration from the environment."""

        return cls(
            kms_key_id=required_environment("BUYER_KMS_KEY_ID"),
            seller_base_url=required_environment("SELLER_BASE_URL").rstrip("/"),
            seller_address=required_environment("SELLER_WALLET_ADDRESS"),
            region_name=(
                os.getenv("AWS_REGION", DEFAULT_REGION).strip() or DEFAULT_REGION
            ),
            profile_name=(os.getenv("AWS_PROFILE", "").strip() or None),
        )


def create_agent_runner(
    *,
    repository: OperationalRepositoryProtocol,
    settings: AgentRunnerSettings,
) -> AgentRunner:
    """Create a task-scoped runner using trusted runtime settings."""

    policy = PaymentPolicy(
        seller_base_url=settings.seller_base_url,
        seller_address=settings.seller_address,
    )

    if not settings.kms_key_id.strip():
        raise ValueError("KMS key ID is required.")

    def run(task: Task) -> str:
        """Execute the travel agent for one authorized task."""

        current = repository.get(
            task_id=task.task_id,
            user_id=task.user_id,
        )

        if current.status is not TaskStatus.RUNNING:
            raise ValueError("Agent runner requires a running task.")

        session = boto3.Session(
            profile_name=settings.profile_name,
            region_name=settings.region_name,
        )

        kms_client = session.client(
            "kms",
            config=Config(
                retries={"total_max_attempts": 1},
            ),
        )

        try:
            wallet = KMSWallet(
                kms_client,
                settings.kms_key_id,
            )

            buyer_address = wallet.get_address()

            kms_signer = KMSSigner(
                kms_client,
                settings.kms_key_id,
                buyer_address,
            )

            signer = KMSX402Signer(kms_signer)

            model = create_bedrock_model(
                region_name=settings.region_name,
                profile_name=settings.profile_name,
            )

            client = OperationalX402HttpClient(
                policy=policy,
                signer=signer,
                repository=repository,
                task_id=current.task_id,
                user_id=current.user_id,
            )

            try:
                agent = create_travel_agent(
                    model=model,
                    client=client,
                    repository=repository,
                    seller_base_url=settings.seller_base_url,
                    task_id=current.task_id,
                    user_id=current.user_id,
                )

                result = agent(current.prompt)

                if result.stop_reason != "end_turn":
                    raise RuntimeError("Agent execution did not finish normally.")

                recommendation = str(result).strip()

                if not recommendation:
                    raise RuntimeError("Agent returned an empty recommendation.")

                return recommendation

            finally:
                client.close()

        finally:
            kms_client.close()

    return run
