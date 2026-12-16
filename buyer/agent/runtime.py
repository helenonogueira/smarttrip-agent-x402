"""SmartTrip AgentCore HTTP runtime."""

import os
from logging import getLogger

import boto3
from botocore.config import Config
from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, Field

from buyer.agent.remote_agent_runner import (
    RemoteAgentSettings,
    create_remote_agent_runner,
)
from buyer.services.dynamodb_operational_repository import (
    DynamoDBOperationalRepository,
)
from buyer.services.task_models import TaskStatus
from buyer.services.x402_client import UnresolvedPaymentError

logger = getLogger(__name__)

app = FastAPI(
    title="SmartTrip AgentCore Runtime",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


class InvocationRequest(BaseModel):
    """Trusted invocation from the Buyer API."""

    model_config = ConfigDict(
        extra="forbid",
        strict=True,
    )

    task_id: str = Field(
        min_length=1,
        max_length=128,
    )

    user_id: str = Field(
        min_length=1,
        max_length=128,
    )


def required_environment(name: str) -> str:
    value = os.getenv(name, "").strip()

    if not value or value.startswith("REPLACE_"):
        raise RuntimeError(f"Missing runtime configuration: {name}.")

    return value


@app.get("/ping")
def ping() -> dict[str, str]:
    """AgentCore health check."""

    return {"status": "Healthy"}


@app.post("/invocations")
def invoke(
    request: InvocationRequest,
) -> dict[str, str]:
    """Execute a persisted and authorized travel task."""

    if os.getenv("SMARTTRIP_DEVELOPMENT_MODE") == "1":
        raise RuntimeError("Development mode is forbidden.")

    if os.getenv("AWS_PROFILE", "").strip():
        raise RuntimeError("An IAM execution role is required.")

    region = os.getenv("AWS_REGION", "us-east-1")

    settings = RemoteAgentSettings(
        payment_function_name=required_environment("PAYMENT_FUNCTION_NAME"),
        seller_base_url=required_environment("SELLER_BASE_URL"),
        region_name=region,
    )

    table_name = required_environment("OPERATIONAL_TABLE")

    dynamodb = boto3.client(
        "dynamodb",
        region_name=region,
        config=Config(
            retries={"total_max_attempts": 1},
        ),
    )

    try:
        repository = DynamoDBOperationalRepository(
            client=dynamodb,
            table_name=table_name,
        )

        task = repository.get(
            task_id=request.task_id,
            user_id=request.user_id,
        )

        if task.status is not TaskStatus.RUNNING:
            return {
                "status": "error",
                "code": "TASK_UNAVAILABLE",
            }

        repository.claim_agent_invocation(
            task_id=task.task_id,
            user_id=task.user_id,
        )

        runner = create_remote_agent_runner(
            repository=repository,
            settings=settings,
        )

        recommendation = runner(task)

        return {
            "status": "ok",
            "recommendation": recommendation,
        }

    except UnresolvedPaymentError:
        return {
            "status": "error",
            "code": "PAYMENT_UNRESOLVED",
        }

    except Exception:
        logger.warning(
            "Runtime execution failed for task %s.",
            request.task_id,
        )

        return {
            "status": "error",
            "code": "EXECUTION_UNRESOLVED",
        }

    finally:
        dynamodb.close()
