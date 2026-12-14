"""Tests for the SmartTrip Buyer REST API."""

import asyncio
from pathlib import Path
from time import time
from typing import Any

import httpx
import pytest
from buyer.api.dependencies import get_current_user
from buyer.api.main import create_app
from buyer.services.operational_repository import OperationalRepository
from buyer.services.signing_policy import SignedAuthorization
from buyer.services.task_models import Task, TaskStatus
from fastapi import FastAPI

USER_ID = "local-development-user"
OTHER_USER_ID = "another-user"

BUYER_ADDRESS = "0x" + "11" * 20
SELLER_ADDRESS = "0x" + "22" * 20
TRANSACTION_HASH = "0x" + "ab" * 32

RESOURCE_URL = (
    "http://localhost:3001/bilheteria/cotacoes"
    "?attractionId=passeio-de-barco"
    "&date=2026-12-20"
    "&groupSize=4"
)


def request(
    application: FastAPI,
    method: str,
    path: str,
    *,
    json: Any = None,
    client_host: str = "127.0.0.1",
) -> httpx.Response:
    """Execute an HTTP request against the local ASGI application."""

    async def execute() -> httpx.Response:
        transport = httpx.ASGITransport(
            app=application,
            client=(client_host, 12345),
        )

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            return await client.request(
                method,
                path,
                json=json,
            )

    return asyncio.run(execute())


@pytest.fixture
def database_path(tmp_path: Path) -> Path:
    return tmp_path / "operational.sqlite3"


@pytest.fixture
def application(database_path: Path) -> FastAPI:
    return create_app(
        database_path=database_path,
        development_mode=True,
    )


@pytest.fixture
def repository(
    database_path: Path,
) -> OperationalRepository:
    return OperationalRepository(database_path)


def create_task(
    application: FastAPI,
    budget_units: int = 50_000,
) -> dict[str, Any]:
    response = request(
        application,
        "POST",
        "/tasks",
        json={
            "prompt": "Plan a boat trip in Salvador.",
            "budget_limit_units": budget_units,
        },
    )

    assert response.status_code == 201

    result: dict[str, Any] = response.json()
    return result


def test_health_returns_success() -> None:
    response = request(
        create_app(),
        "GET",
        "/health",
    )

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "smarttrip-buyer",
        "version": "0.1.0",
    }


def test_openapi_schema_is_available() -> None:
    response = request(
        create_app(),
        "GET",
        "/openapi.json",
    )

    assert response.status_code == 200

    schema = response.json()

    assert schema["info"]["title"] == "SmartTrip Buyer API"

    assert {
        "/health",
        "/tasks",
        "/tasks/{task_id}",
        "/tasks/{task_id}/payments",
    }.issubset(schema["paths"])


def test_unknown_route_returns_not_found() -> None:
    response = request(
        create_app(),
        "GET",
        "/unknown",
    )

    assert response.status_code == 404


def test_health_rejects_unsupported_method() -> None:
    response = request(
        create_app(),
        "POST",
        "/health",
    )

    assert response.status_code == 405


def test_application_factory_creates_independent_instances() -> None:
    first = create_app()
    second = create_app()

    assert first is not second


@pytest.mark.parametrize(
    "budget_units",
    [0, 30_000, 50_000],
)
def test_create_task_with_authorized_budget(
    application: FastAPI,
    budget_units: int,
) -> None:
    task = create_task(application, budget_units)

    assert task["task_id"]
    assert task["status"] == "CREATED"
    assert task["budget_limit_units"] == budget_units
    assert task["available_units"] == budget_units
    assert task["confirmed_units"] == 0
    assert task["pending_units"] == 0
    assert task["created_at"] > 0
    assert task["updated_at"] >= task["created_at"]


def test_create_task_uses_default_budget(
    application: FastAPI,
) -> None:
    response = request(
        application,
        "POST",
        "/tasks",
        json={"prompt": "Plan a trip."},
    )

    assert response.status_code == 201
    assert response.json()["budget_limit_units"] == 50_000


@pytest.mark.parametrize(
    "budget_units",
    [-1, 50_001, 0.05, "50000", True, None],
)
def test_create_task_rejects_invalid_budget(
    application: FastAPI,
    budget_units: Any,
) -> None:
    response = request(
        application,
        "POST",
        "/tasks",
        json={
            "prompt": "Plan a trip.",
            "budget_limit_units": budget_units,
        },
    )

    assert response.status_code == 422


@pytest.mark.parametrize(
    "prompt",
    ["", "   ", "a" * 10_001],
)
def test_create_task_rejects_invalid_prompt(
    application: FastAPI,
    prompt: str,
) -> None:
    response = request(
        application,
        "POST",
        "/tasks",
        json={"prompt": prompt},
    )

    assert response.status_code == 422


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("user_id", OTHER_USER_ID),
        ("status", "RUNNING"),
        ("confirmed_units", 30_000),
        ("pending_units", 20_000),
        ("available_units", 100_000),
    ],
)
def test_create_task_rejects_unauthorized_fields(
    application: FastAPI,
    field: str,
    value: Any,
) -> None:
    response = request(
        application,
        "POST",
        "/tasks",
        json={
            "prompt": "Plan a trip.",
            field: value,
        },
    )

    assert response.status_code == 422


def test_get_created_task(
    application: FastAPI,
) -> None:
    task = create_task(application)

    response = request(
        application,
        "GET",
        f"/tasks/{task['task_id']}",
    )

    assert response.status_code == 200
    assert response.json() == task


def test_list_tasks_returns_owned_tasks(
    application: FastAPI,
    repository: OperationalRepository,
) -> None:
    first = create_task(application, 30_000)
    second = create_task(application, 50_000)

    repository.create(
        Task.create(
            user_id=OTHER_USER_ID,
            prompt="Private task.",
        )
    )

    response = request(
        application,
        "GET",
        "/tasks",
    )

    assert response.status_code == 200

    assert {task["task_id"] for task in response.json()} == {
        first["task_id"],
        second["task_id"],
    }


@pytest.mark.parametrize(
    "suffix",
    ["", "/payments"],
)
def test_unknown_task_returns_not_found(
    application: FastAPI,
    suffix: str,
) -> None:
    response = request(
        application,
        "GET",
        f"/tasks/nonexistent{suffix}",
    )

    assert response.status_code == 404


@pytest.mark.parametrize(
    "suffix",
    ["", "/payments"],
)
def test_other_user_cannot_access_task(
    application: FastAPI,
    suffix: str,
) -> None:
    task = create_task(application)

    application.dependency_overrides[get_current_user] = lambda: OTHER_USER_ID

    response = request(
        application,
        "GET",
        f"/tasks/{task['task_id']}{suffix}",
    )

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/tasks"),
        ("GET", "/tasks"),
        ("GET", "/tasks/example"),
        ("GET", "/tasks/example/payments"),
    ],
)
def test_default_mode_requires_authentication(
    database_path: Path,
    method: str,
    path: str,
) -> None:
    application = create_app(
        database_path=database_path,
    )

    response = request(
        application,
        method,
        path,
        json={"prompt": "Plan a trip."} if method == "POST" else None,
    )

    assert response.status_code == 401


def test_development_mode_rejects_remote_client(
    application: FastAPI,
) -> None:
    response = request(
        application,
        "GET",
        "/tasks",
        client_host="192.0.2.10",
    )

    assert response.status_code == 401


def test_missing_repository_returns_unavailable() -> None:
    application = create_app(
        development_mode=True,
    )

    response = request(
        application,
        "GET",
        "/tasks",
    )

    assert response.status_code == 503


def test_task_budget_cannot_be_modified(
    application: FastAPI,
) -> None:
    task = create_task(application, 30_000)

    response = request(
        application,
        "PATCH",
        f"/tasks/{task['task_id']}",
        json={"budget_limit_units": 50_000},
    )

    assert response.status_code == 405

    current = request(
        application,
        "GET",
        f"/tasks/{task['task_id']}",
    )

    assert current.json()["budget_limit_units"] == 30_000


def test_empty_payment_history(
    application: FastAPI,
) -> None:
    task = create_task(application)

    response = request(
        application,
        "GET",
        f"/tasks/{task['task_id']}/payments",
    )

    assert response.status_code == 200
    assert response.json() == []


def test_confirmed_payment_history(
    application: FastAPI,
    repository: OperationalRepository,
) -> None:
    task = create_task(application)
    task_id = task["task_id"]

    repository.transition(
        task_id=task_id,
        user_id=USER_ID,
        target=TaskStatus.RUNNING,
    )

    reservation = repository.reserve(
        task_id=task_id,
        user_id=USER_ID,
        amount_units=30_000,
    )

    repository.begin_signing(
        reservation_id=reservation.reservation_id,
        user_id=USER_ID,
    )

    signed = SignedAuthorization(
        sender=BUYER_ADDRESS,
        recipient=SELLER_ADDRESS,
        amount_units=30_000,
        valid_after=0,
        valid_before=int(time()) + 300,
        nonce=b"\x01" * 32,
        signature=b"\x01" * 64 + b"\x1b",
    )

    payment = repository.attach_signed_payment(
        reservation_id=reservation.reservation_id,
        user_id=USER_ID,
        resource_url=RESOURCE_URL,
        signed=signed,
    )

    repository.submit_reserved_payment(
        reservation_id=reservation.reservation_id,
        user_id=USER_ID,
    )

    repository.confirm_reserved_payment(
        reservation_id=reservation.reservation_id,
        user_id=USER_ID,
        raw_receipt={
            "success": True,
            "network": "eip155:84532",
            "payer": BUYER_ADDRESS,
            "transaction": TRANSACTION_HASH,
            "amount": "30000",
        },
    )

    repository.complete_payment_delivery(
        reservation_id=reservation.reservation_id,
        user_id=USER_ID,
    )

    response = request(
        application,
        "GET",
        f"/tasks/{task_id}/payments",
    )

    assert response.status_code == 200

    history = response.json()

    assert len(history) == 1

    entry = history[0]

    assert entry["payment_id"] == payment.payment_id
    assert entry["service"] == "/bilheteria/cotacoes"
    assert entry["amount_units"] == 30_000
    assert entry["status"] == "SETTLED"
    assert entry["network"] == "eip155:84532"
    assert entry["transaction_hash"] == TRANSACTION_HASH

    assert set(entry) == {
        "payment_id",
        "service",
        "amount_units",
        "status",
        "network",
        "transaction_hash",
        "created_at",
        "updated_at",
    }

    current = request(
        application,
        "GET",
        f"/tasks/{task_id}",
    )

    assert current.status_code == 200
    assert current.json()["confirmed_units"] == 30_000
    assert current.json()["pending_units"] == 0
    assert current.json()["available_units"] == 20_000

    application.dependency_overrides[get_current_user] = lambda: OTHER_USER_ID

    unauthorized = request(
        application,
        "GET",
        f"/tasks/{task_id}/payments",
    )

    assert unauthorized.status_code == 404


def test_execute_task_success_and_prevent_reexecution(
    database_path: Path,
) -> None:
    calls: list[str] = []

    def runner(task: Task) -> str:
        calls.append(task.task_id)
        return "Roteiro turistico de teste."

    application = create_app(
        database_path=database_path,
        development_mode=True,
        agent_runner=runner,
    )

    task = create_task(application)
    task_id = task["task_id"]

    response = request(
        application,
        "POST",
        f"/tasks/{task_id}/execute",
    )

    assert response.status_code == 200

    result = response.json()

    assert result["task"]["task_id"] == task_id
    assert result["task"]["status"] == "COMPLETED"
    assert result["task"]["confirmed_units"] == 0
    assert result["task"]["pending_units"] == 0
    assert result["task"]["available_units"] == 50_000
    assert result["recommendation"] == "Roteiro turistico de teste."
    assert result["payments"] == []
    assert calls == [task_id]

    repeated = request(
        application,
        "POST",
        f"/tasks/{task_id}/execute",
    )

    assert repeated.status_code == 409
    assert calls == [task_id]
