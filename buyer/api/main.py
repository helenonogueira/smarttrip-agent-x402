"""FastAPI application for the SmartTrip Buyer."""

import os
from pathlib import Path

import boto3
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from buyer.agent.agent_runner import (
    AgentRunnerSettings,
    create_agent_runner,
)
from buyer.api.auth import CognitoAuthenticator, CognitoSettings
from buyer.api.tasks import router as tasks_router
from buyer.services.agent_execution import (
    AgentExecutionService,
    AgentRunner,
)
from buyer.services.agentcore_client import (
    AgentCoreClient,
    AgentCoreSettings,
)
from buyer.services.dynamodb_operational_repository import (
    DynamoDBOperationalRepository,
)
from buyer.services.operational_repository import OperationalRepository
from buyer.services.repository_protocol import (
    OperationalRepositoryProtocol,
)


class HealthResponse(BaseModel):
    """Public health check response."""

    status: str
    service: str
    version: str


def create_app(
    *,
    database_path: Path | None = None,
    repository: OperationalRepositoryProtocol | None = None,
    development_mode: bool = False,
    agent_runner: AgentRunner | None = None,
    agent_settings: AgentRunnerSettings | None = None,
    cognito_settings: CognitoSettings | None = None,
    frontend_url: str | None = None,
) -> FastAPI:
    """Create the SmartTrip Buyer API."""

    if agent_runner is not None and agent_settings is not None:
        raise ValueError("Configure either an agent runner or agent settings.")

    application = FastAPI(
        title="SmartTrip Buyer API",
        description=(
            "Task management and secure financial orchestration for SmartTrip."
        ),
        version="0.1.0",
    )

    if frontend_url:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=[frontend_url.rstrip("/")],
            allow_credentials=False,
            allow_methods=["GET", "POST"],
            allow_headers=["Authorization", "Content-Type"],
        )

    application.state.development_mode = development_mode

    application.state.authenticator = (
        CognitoAuthenticator(cognito_settings) if cognito_settings is not None else None
    )

    if database_path is not None and repository is not None:
        raise ValueError("Configure either SQLite or an operational repository.")

    if database_path is not None:
        repository = OperationalRepository(database_path)

    application.state.repository = repository
    application.state.execution_service = None

    if agent_runner is not None or agent_settings is not None:
        if repository is None:
            raise ValueError("Agent execution requires operational storage.")

        if agent_settings is not None:
            agent_runner = create_agent_runner(
                repository=repository,
                settings=agent_settings,
            )

        if agent_runner is not None:
            application.state.execution_service = AgentExecutionService(
                repository=repository,
                runner=agent_runner,
            )

    @application.get(
        "/health",
        response_model=HealthResponse,
        tags=["Health"],
    )
    def health() -> HealthResponse:
        """Return the application health status."""

        return HealthResponse(
            status="ok",
            service="smarttrip-buyer",
            version=application.version,
        )

    application.include_router(tasks_router)

    return application


def create_local_app() -> FastAPI:
    """Create an explicitly enabled local development application."""

    if os.getenv("SMARTTRIP_DEVELOPMENT_MODE") != "1":
        raise RuntimeError("Local development mode must be explicitly enabled.")

    root_dir = Path(__file__).resolve().parents[2]

    load_dotenv(
        root_dir / ".env",
        override=False,
    )

    user_pool_id = os.getenv("COGNITO_USER_POOL_ID", "").strip()
    client_id = os.getenv("COGNITO_CLIENT_ID", "").strip()

    if bool(user_pool_id) != bool(client_id):
        raise RuntimeError("Incomplete Cognito configuration")

    cognito_settings = (
        CognitoSettings(
            region=os.getenv("AWS_REGION", "us-east-1"),
            user_pool_id=user_pool_id,
            client_id=client_id,
        )
        if user_pool_id and client_id
        else None
    )

    database_path = root_dir / "buyer" / "data" / "operational.sqlite3"

    agent_settings = None

    if os.getenv("SMARTTRIP_AGENT_ENABLED") == "1":
        agent_settings = AgentRunnerSettings.from_environment()

    return create_app(
        database_path=database_path,
        development_mode=True,
        agent_settings=agent_settings,
        cognito_settings=cognito_settings,
        frontend_url=os.getenv(
            "FRONTEND_URL",
            "http://localhost:5173",
        ),
    )


def create_aws_app() -> FastAPI:
    """Create the production Buyer API using AWS operational storage."""

    if os.getenv("SMARTTRIP_DEVELOPMENT_MODE") == "1":
        raise RuntimeError("Development mode is forbidden in AWS.")

    if os.getenv("AWS_PROFILE", "").strip():
        raise RuntimeError("AWS deployment must use an IAM execution role.")

    required = (
        "COGNITO_USER_POOL_ID",
        "COGNITO_CLIENT_ID",
        "OPERATIONAL_TABLE",
        "FRONTEND_URL",
        "AGENT_RUNTIME_ARN",
    )

    configuration: dict[str, str] = {}

    for name in required:
        value = os.getenv(name, "").strip()

        if not value or value.startswith("REPLACE_"):
            raise RuntimeError(f"Missing or invalid configuration: {name}.")

        configuration[name] = value

    region = os.getenv("AWS_REGION", "us-east-1").strip()

    if not region:
        raise RuntimeError("AWS region is required.")

    cognito_settings = CognitoSettings(
        region=region,
        user_pool_id=configuration["COGNITO_USER_POOL_ID"],
        client_id=configuration["COGNITO_CLIENT_ID"],
    )

    client = boto3.client(
        "dynamodb",
        region_name=region,
    )

    repository = DynamoDBOperationalRepository(
        client=client,
        table_name=configuration["OPERATIONAL_TABLE"],
    )

    agent_runner = AgentCoreClient(
        settings=AgentCoreSettings(
            runtime_arn=configuration["AGENT_RUNTIME_ARN"],
            region_name=region,
        ),
    )

    return create_app(
        repository=repository,
        development_mode=False,
        agent_runner=agent_runner,
        cognito_settings=cognito_settings,
        frontend_url=configuration["FRONTEND_URL"],
    )


app = create_app()
