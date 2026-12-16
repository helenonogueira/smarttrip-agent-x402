"""Tests for AWS Buyer application initialization."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from buyer.api.main import create_app, create_aws_app
from buyer.services.dynamodb_operational_repository import (
    DynamoDBOperationalRepository,
)
from fastapi.testclient import TestClient


@pytest.fixture
def aws_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv(
        "SMARTTRIP_DEVELOPMENT_MODE",
        raising=False,
    )

    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv(
        "COGNITO_USER_POOL_ID",
        "us-east-1_TestPool",
    )
    monkeypatch.setenv(
        "COGNITO_CLIENT_ID",
        "testclientid",
    )
    monkeypatch.setenv(
        "OPERATIONAL_TABLE",
        "smarttrip-operational",
    )
    monkeypatch.setenv(
        "FRONTEND_URL",
        "https://smarttrip.example.com",
    )

    monkeypatch.setenv(
        "AGENT_RUNTIME_ARN",
        "arn:aws:bedrock-agentcore:us-east-1:"
        "123456789012:runtime/smarttrip_agent-Test123",
    )


def test_aws_application_initialization(
    aws_environment: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dynamodb_client = MagicMock()
    client_factory = MagicMock(
        return_value=dynamodb_client,
    )

    monkeypatch.setattr(
        "buyer.api.main.boto3.client",
        client_factory,
    )

    application = create_aws_app()

    assert isinstance(
        application.state.repository,
        DynamoDBOperationalRepository,
    )
    assert application.state.development_mode is False
    assert application.state.authenticator is not None
    assert application.state.execution_service is not None

    client_factory.assert_called_once_with(
        "dynamodb",
        region_name="us-east-1",
    )

    with TestClient(application) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


@pytest.mark.parametrize(
    "variable",
    [
        "COGNITO_USER_POOL_ID",
        "COGNITO_CLIENT_ID",
        "OPERATIONAL_TABLE",
        "FRONTEND_URL",
        "AGENT_RUNTIME_ARN",
    ],
)
@pytest.mark.parametrize(
    "value",
    ["", "REPLACE_ME"],
)
def test_aws_rejects_invalid_configuration(
    aws_environment: None,
    monkeypatch: pytest.MonkeyPatch,
    variable: str,
    value: str,
) -> None:
    monkeypatch.setenv(variable, value)

    with pytest.raises(RuntimeError, match=variable):
        create_aws_app()


def test_aws_rejects_development_mode(
    aws_environment: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "SMARTTRIP_DEVELOPMENT_MODE",
        "1",
    )

    with pytest.raises(
        RuntimeError,
        match="Development mode is forbidden",
    ):
        create_aws_app()


def test_aws_rejects_local_profile(
    aws_environment: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AWS_PROFILE", "local-profile")

    with pytest.raises(
        RuntimeError,
        match="IAM execution role",
    ):
        create_aws_app()


def test_aws_rejects_empty_region(
    aws_environment: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AWS_REGION", "")

    with pytest.raises(
        RuntimeError,
        match="AWS region is required",
    ):
        create_aws_app()


def test_application_accepts_injected_repository() -> None:
    repository = DynamoDBOperationalRepository(
        client=MagicMock(),
        table_name="smarttrip-test",
    )

    application = create_app(repository=repository)

    assert application.state.repository is repository


def test_application_rejects_multiple_repositories(
    tmp_path: Path,
) -> None:
    repository = DynamoDBOperationalRepository(
        client=MagicMock(),
        table_name="smarttrip-test",
    )

    with pytest.raises(
        ValueError,
        match="Configure either SQLite",
    ):
        create_app(
            database_path=tmp_path / "test.sqlite3",
            repository=repository,
        )


def test_aws_unauthenticated_request_has_no_side_effects(
    aws_environment: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dynamodb_client = MagicMock()

    monkeypatch.setattr(
        "buyer.api.main.boto3.client",
        MagicMock(return_value=dynamodb_client),
    )

    application = create_aws_app()

    with TestClient(application) as client:
        response = client.post(
            "/tasks",
            json={
                "prompt": "Plan a trip to Salvador.",
                "budget_limit_units": 50000,
            },
        )

    assert response.status_code == 401
    assert dynamodb_client.mock_calls == []
