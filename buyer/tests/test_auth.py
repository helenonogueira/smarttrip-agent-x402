"""Essential Cognito authentication tests."""

import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import jwt
import pytest
from buyer.api.auth import CognitoSettings
from buyer.api.main import create_app
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

SETTINGS = CognitoSettings(
    region="us-east-1",
    user_pool_id="us-east-1_TestPool",
    client_id="smarttrip-test-client",
)

PRIVATE_KEY = rsa.generate_private_key(
    public_exponent=65537,
    key_size=2048,
)


def create_token(
    subject: str = "user-one",
    **overrides: Any,
) -> str:
    now = int(time.time())

    claims = {
        "sub": subject,
        "iss": SETTINGS.issuer,
        "client_id": SETTINGS.client_id,
        "token_use": "access",
        "iat": now,
        "exp": now + 3600,
    }

    claims.update(overrides)

    return jwt.encode(
        claims,
        PRIVATE_KEY,
        algorithm="RS256",
        headers={"kid": "test-key"},
    )


def authorization(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    application = create_app(
        database_path=tmp_path / "operational.sqlite3",
        cognito_settings=SETTINGS,
    )

    return TestClient(application)


@pytest.fixture(autouse=True)
def mock_jwks() -> Any:
    with patch("buyer.api.auth.PyJWKClient.get_signing_key_from_jwt") as mocked:
        mocked.return_value.key = PRIVATE_KEY.public_key()
        yield mocked


def test_valid_access_token(client: TestClient) -> None:
    response = client.get(
        "/tasks",
        headers=authorization(create_token()),
    )

    assert response.status_code == 200


def test_missing_token(client: TestClient) -> None:
    response = client.get("/tasks")

    assert response.status_code == 401


@pytest.mark.parametrize(
    "overrides",
    [
        {"exp": 1},
        {"iss": "https://invalid-issuer.example"},
        {"client_id": "invalid-client"},
        {"token_use": "id"},
    ],
    ids=[
        "expired-token",
        "invalid-issuer",
        "invalid-client",
        "invalid-token-type",
    ],
)
def test_invalid_token_claims(
    client: TestClient,
    overrides: dict[str, Any],
) -> None:
    response = client.get(
        "/tasks",
        headers=authorization(create_token(**overrides)),
    )

    assert response.status_code == 401


def test_invalid_signature(client: TestClient) -> None:
    other_key = rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,
    )

    claims = jwt.decode(
        create_token(),
        options={"verify_signature": False},
    )

    token = jwt.encode(
        claims,
        other_key,
        algorithm="RS256",
        headers={"kid": "test-key"},
    )

    response = client.get(
        "/tasks",
        headers=authorization(token),
    )

    assert response.status_code == 401


def test_authenticated_users_are_isolated(
    client: TestClient,
) -> None:
    owner_headers = authorization(create_token("user-one"))
    other_headers = authorization(create_token("user-two"))

    created = client.post(
        "/tasks",
        headers=owner_headers,
        json={
            "prompt": "Plan a trip to Salvador.",
            "budget_limit_units": 50000,
        },
    )

    assert created.status_code == 201

    task_id = created.json()["task_id"]

    owner_response = client.get(
        f"/tasks/{task_id}",
        headers=owner_headers,
    )

    assert owner_response.status_code == 200

    for suffix in ("", "/payments"):
        response = client.get(
            f"/tasks/{task_id}{suffix}",
            headers=other_headers,
        )

        assert response.status_code == 404

    execution = client.post(
        f"/tasks/{task_id}/execute",
        headers=other_headers,
    )

    assert execution.status_code in (404, 503)
