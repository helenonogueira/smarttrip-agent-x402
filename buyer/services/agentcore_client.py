"""Invoke the deployed SmartTrip AgentCore runtime."""

import json
from dataclasses import dataclass
from typing import Any

import boto3
from botocore.config import Config

from buyer.services.task_models import Task, TaskStatus
from buyer.services.x402_client import UnresolvedPaymentError


@dataclass(frozen=True, slots=True)
class AgentCoreSettings:
    """Configuration for the remote AgentCore runtime."""

    runtime_arn: str
    region_name: str = "us-east-1"


class AgentCoreClient:
    """Execute a remote agent without automatic retries."""

    def __init__(
        self,
        *,
        settings: AgentCoreSettings,
    ) -> None:
        if not settings.runtime_arn.strip():
            raise ValueError("AgentCore runtime ARN is required.")

        self._settings = settings

    def __call__(self, task: Task) -> str:
        """Invoke the runtime for an authorized running task."""

        if task.status is not TaskStatus.RUNNING:
            raise ValueError("AgentCore requires a running task.")

        client = boto3.client(
            "bedrock-agentcore",
            region_name=self._settings.region_name,
            config=Config(
                connect_timeout=10,
                read_timeout=780,
                retries={"total_max_attempts": 1},
            ),
        )

        try:
            response = client.invoke_agent_runtime(
                agentRuntimeArn=self._settings.runtime_arn,
                qualifier="DEFAULT",
                runtimeSessionId=f"smarttrip-{task.task_id}",
                contentType="application/json",
                accept="application/json",
                payload=json.dumps(
                    {
                        "task_id": task.task_id,
                        "user_id": task.user_id,
                    }
                ).encode("utf-8"),
            )

            stream = response["response"]

            try:
                raw = stream.read(1_048_577)
            finally:
                stream.close()

            if response.get("statusCode") != 200:
                raise ValueError("Unexpected runtime status.")

            if len(raw) > 1_048_576:
                raise ValueError("Runtime response exceeds size limit.")

            content_type = response.get("contentType", "")

            if content_type.split(";")[0].strip() != "application/json":
                raise ValueError("Unexpected runtime content type.")

            result: Any = json.loads(raw)

            if not isinstance(result, dict):
                raise ValueError("Invalid runtime response.")

            if result.get("status") != "ok":
                raise ValueError("Runtime execution was not confirmed.")

            if set(result) != {"status", "recommendation"}:
                raise ValueError("Unexpected runtime response fields.")

            recommendation = result["recommendation"]

            if not isinstance(recommendation, str):
                raise ValueError("Invalid recommendation.")

            if not recommendation.strip():
                raise ValueError("Empty recommendation.")

            return recommendation.strip()

        except Exception as exc:
            raise UnresolvedPaymentError(
                "Remote execution requires verification."
            ) from exc

        finally:
            client.close()
