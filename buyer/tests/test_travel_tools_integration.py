"""Integration tests for travel tools and persistent x402 payments."""

import base64
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import httpx
import pytest
from buyer.services.operational_repository import OperationalRepository
from buyer.services.operational_x402_client import OperationalX402HttpClient
from buyer.services.payment_validator import USDC_ADDRESS, PaymentPolicy
from buyer.services.reservation_models import ReservationStatus
from buyer.services.task_models import Task, TaskStatus
from buyer.services.x402_signer import KMSX402Signer
from buyer.tools.travel_tools import TravelTool, create_travel_tools

SELLER_URL = "http://localhost:3001"
SELLER_ADDRESS = "0x" + "22" * 20
BUYER_ADDRESS = "0x" + "11" * 20

USER_ID = "integration-user"

TICKET_TRANSACTION = "0x" + "ab" * 32
MOBILITY_TRANSACTION = "0x" + "cd" * 32

TICKET_ARGUMENTS = {
    "attraction_id": "passeio-de-barco",
    "date": "2026-12-20",
    "group_size": 4,
}

MOBILITY_ARGUMENTS = {
    "origin_id": "mercado-modelo",
    "destination_id": "passeio-de-barco",
    "departure_time": "14:00",
    "transport_mode": "car",
}

IntegrationContext = tuple[
    OperationalRepository,
    Task,
    Mock,
    Mock,
    dict[str, TravelTool],
]


def encode_header(data: dict[str, Any]) -> str:
    """Encode an x402 protocol header."""

    return base64.b64encode(json.dumps(data).encode("utf-8")).decode("ascii")


def payment_requirements(
    url: str,
    amount: str,
) -> dict[str, Any]:
    """Create simulated x402 payment requirements."""

    return {
        "x402Version": 2,
        "resource": {
            "url": url,
            "mimeType": "application/json",
        },
        "accepts": [
            {
                "scheme": "exact",
                "network": "eip155:84532",
                "asset": USDC_ADDRESS,
                "amount": amount,
                "payTo": SELLER_ADDRESS,
                "maxTimeoutSeconds": 300,
                "extra": {
                    "name": "USDC",
                    "version": "2",
                },
            }
        ],
    }


def settlement(
    amount: str,
    transaction: str,
) -> dict[str, Any]:
    """Create a simulated successful settlement receipt."""

    return {
        "success": True,
        "network": "eip155:84532",
        "payer": BUYER_ADDRESS,
        "transaction": transaction,
        "amount": amount,
    }


def seller_handler(
    request: httpx.Request,
) -> httpx.Response:
    """Simulate free and paid Seller resources."""

    path = request.url.path

    if path == "/atracoes":
        assert "PAYMENT-SIGNATURE" not in request.headers

        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "mercado-modelo",
                        "name": "Mercado Modelo",
                        "freeAdmission": True,
                    },
                    {
                        "id": "passeio-de-barco",
                        "name": "Passeio de barco",
                        "freeAdmission": False,
                    },
                ],
                "metadata": {"simulated": True},
            },
        )

    if path == "/ofertas":
        assert "PAYMENT-SIGNATURE" not in request.headers

        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "agenda",
                        "priceUsdcUnits": 10_000,
                    },
                    {
                        "id": "ticketing",
                        "priceUsdcUnits": 30_000,
                    },
                    {
                        "id": "mobility",
                        "priceUsdcUnits": 20_000,
                    },
                ],
                "metadata": {"simulated": True},
            },
        )

    if path == "/bilheteria/cotacoes":
        assert dict(request.url.params) == {
            "attractionId": "passeio-de-barco",
            "date": "2026-12-20",
            "groupSize": "4",
        }

        amount = "30000"
        transaction = TICKET_TRANSACTION

        data = [
            {
                "id": "ticket-001",
                "attractionId": "passeio-de-barco",
                "date": "2026-12-20",
                "startTime": "14:30",
                "durationMinutes": 90,
                "finalPriceCents": 8000,
                "availableSeats": 4,
            },
            {
                "id": "ticket-002",
                "attractionId": "passeio-de-barco",
                "date": "2026-12-20",
                "startTime": "16:00",
                "durationMinutes": 90,
                "finalPriceCents": 9000,
                "availableSeats": 8,
            },
        ]

    elif path == "/mobilidade/tempo-de-trajeto":
        assert dict(request.url.params) == {
            "originId": "mercado-modelo",
            "destinationId": "passeio-de-barco",
            "departureTime": "14:00",
            "transportMode": "car",
        }

        amount = "20000"
        transaction = MOBILITY_TRANSACTION

        data = [
            {
                "id": "mobility-001",
                "originId": "mercado-modelo",
                "destinationId": "passeio-de-barco",
                "transportMode": "car",
                "estimatedDurationMinutes": 45,
            }
        ]

    else:
        raise AssertionError("Unexpected Seller resource.")

    if "PAYMENT-SIGNATURE" not in request.headers:
        return httpx.Response(
            402,
            headers={
                "PAYMENT-REQUIRED": encode_header(
                    payment_requirements(
                        str(request.url),
                        amount,
                    )
                ),
            },
        )

    return httpx.Response(
        200,
        headers={
            "PAYMENT-RESPONSE": encode_header(settlement(amount, transaction)),
        },
        json={
            "data": data,
            "metadata": {"simulated": True},
        },
    )


@pytest.fixture
def integration_context(
    tmp_path: Path,
    request: pytest.FixtureRequest,
) -> Iterator[IntegrationContext]:
    """Create real services with simulated external dependencies."""

    budget_units: int = getattr(request, "param", 50_000)

    repository = OperationalRepository(tmp_path / "operational.sqlite3")

    task = repository.create(
        Task.create(
            user_id=USER_ID,
            prompt="Planeje um passeio de barco em Salvador.",
            budget_limit_units=budget_units,
        )
    )

    task = repository.transition(
        task_id=task.task_id,
        user_id=USER_ID,
        target=TaskStatus.RUNNING,
    )

    signer = Mock(spec=KMSX402Signer)
    signer.address = BUYER_ADDRESS
    signer.sign_typed_data.return_value = b"\x11" * 64 + b"\x1b"

    handler = Mock(side_effect=seller_handler)

    client = OperationalX402HttpClient(
        policy=PaymentPolicy(
            SELLER_URL,
            SELLER_ADDRESS,
        ),
        signer=signer,
        repository=repository,
        task_id=task.task_id,
        user_id=USER_ID,
        transport=httpx.MockTransport(handler),
    )

    try:
        tools = create_travel_tools(
            client=client,
            repository=repository,
            seller_base_url=SELLER_URL,
            task_id=task.task_id,
            user_id=USER_ID,
        )

        yield (
            repository,
            task,
            signer,
            handler,
            {item.__name__: item for item in tools},
        )

    finally:
        client.close()


def test_tools_sufficient_budget(
    integration_context: IntegrationContext,
) -> None:
    repository, task, signer, handler, tools = integration_context

    initial = tools["consultar_orcamento"]()

    assert initial["available_usdc"] == "0.050000"
    assert initial["payments_allowed"] is True

    offers = tools["listar_ofertas"]()

    assert offers["status"] == "success"
    assert offers["consultation_cost_usdc"] == "0.000000"
    assert offers["transaction_hash"] is None

    ticket = tools["consultar_bilheteria"](**TICKET_ARGUMENTS)

    assert ticket["status"] == "success"
    assert ticket["consultation_cost_usdc"] == "0.030000"
    assert ticket["transaction_hash"] == TICKET_TRANSACTION

    sessions = ticket["result"]["data"]

    assert len(sessions) == 2
    assert sessions[0]["startTime"] == "14:30"
    assert sessions[1]["startTime"] == "16:00"

    intermediate = tools["consultar_orcamento"]()

    assert intermediate["confirmed_usdc"] == "0.030000"
    assert intermediate["available_usdc"] == "0.020000"
    assert intermediate["pending_usdc"] == "0.000000"

    mobility = tools["consultar_mobilidade"](**MOBILITY_ARGUMENTS)

    assert mobility["status"] == "success"
    assert mobility["consultation_cost_usdc"] == "0.020000"
    assert mobility["transaction_hash"] == MOBILITY_TRANSACTION

    assert mobility["result"]["data"][0]["estimatedDurationMinutes"] == 45

    final = tools["consultar_orcamento"]()

    assert final["confirmed_usdc"] == "0.050000"
    assert final["available_usdc"] == "0.000000"
    assert final["pending_usdc"] == "0.000000"
    assert final["payments_allowed"] is False

    current = repository.get(
        task_id=task.task_id,
        user_id=USER_ID,
    )

    assert current.confirmed_units == 50_000
    assert current.pending_units == 0

    reservations = repository.list_reservations(
        task_id=task.task_id,
        user_id=USER_ID,
    )

    assert len(reservations) == 2

    assert all(item.status is ReservationStatus.CONFIRMED for item in reservations)

    payments = repository.list_task_payments(
        task_id=task.task_id,
        user_id=USER_ID,
    )

    assert len(payments) == 2
    assert all(item.status == "SETTLED" for item in payments)

    assert {item.transaction_hash for item in payments} == {
        TICKET_TRANSACTION,
        MOBILITY_TRANSACTION,
    }

    assert signer.sign_typed_data.call_count == 2
    assert handler.call_count == 5


@pytest.mark.parametrize(
    "integration_context",
    [30_000],
    indirect=True,
)
def test_tools_insufficient_budget(
    integration_context: IntegrationContext,
) -> None:
    repository, task, signer, handler, tools = integration_context

    offers = tools["listar_ofertas"]()

    assert offers["status"] == "success"
    assert offers["consultation_cost_usdc"] == "0.000000"
    assert offers["transaction_hash"] is None

    ticket = tools["consultar_bilheteria"](**TICKET_ARGUMENTS)

    assert ticket["status"] == "success"
    assert ticket["consultation_cost_usdc"] == "0.030000"

    mobility = tools["consultar_mobilidade"](**MOBILITY_ARGUMENTS)

    assert mobility["status"] == "error"
    assert mobility["code"] == "INSUFFICIENT_BUDGET"

    signer.sign_typed_data.assert_called_once()
    assert handler.call_count == 4

    final = tools["consultar_orcamento"]()

    assert final["confirmed_usdc"] == "0.030000"
    assert final["available_usdc"] == "0.000000"
    assert final["pending_usdc"] == "0.000000"
    assert final["payments_allowed"] is False

    free_result = tools["listar_atracoes"]()

    assert free_result["status"] == "success"
    assert free_result["consultation_cost_usdc"] == "0.000000"

    signer.sign_typed_data.assert_called_once()
    assert handler.call_count == 5

    current = repository.get(
        task_id=task.task_id,
        user_id=USER_ID,
    )

    assert current.status is TaskStatus.RUNNING
    assert current.confirmed_units == 30_000
    assert current.pending_units == 0

    reservations = repository.list_reservations(
        task_id=task.task_id,
        user_id=USER_ID,
    )

    assert len(reservations) == 1
    assert reservations[0].status is ReservationStatus.CONFIRMED

    payments = repository.list_task_payments(
        task_id=task.task_id,
        user_id=USER_ID,
    )

    assert len(payments) == 1
    assert payments[0].transaction_hash == TICKET_TRANSACTION


def test_tools_free_information_preserves_budget(
    integration_context: IntegrationContext,
) -> None:
    repository, task, signer, handler, tools = integration_context

    attractions = tools["listar_atracoes"]()
    offers = tools["listar_ofertas"]()

    assert attractions["status"] == "success"
    assert offers["status"] == "success"

    assert attractions["consultation_cost_usdc"] == "0.000000"
    assert offers["consultation_cost_usdc"] == "0.000000"

    assert attractions["transaction_hash"] is None
    assert offers["transaction_hash"] is None

    assert len(attractions["result"]["data"]) == 2
    assert len(offers["result"]["data"]) == 3

    budget = tools["consultar_orcamento"]()

    assert budget["confirmed_usdc"] == "0.000000"
    assert budget["pending_usdc"] == "0.000000"
    assert budget["available_usdc"] == "0.050000"
    assert budget["payments_allowed"] is True

    signer.sign_typed_data.assert_not_called()
    assert handler.call_count == 2

    assert (
        repository.list_reservations(
            task_id=task.task_id,
            user_id=USER_ID,
        )
        == []
    )

    assert (
        repository.list_task_payments(
            task_id=task.task_id,
            user_id=USER_ID,
        )
        == []
    )


@pytest.mark.parametrize(
    "integration_context",
    [0],
    indirect=True,
)
def test_tools_zero_budget(
    integration_context: IntegrationContext,
) -> None:
    repository, task, signer, handler, tools = integration_context

    free_result = tools["listar_atracoes"]()

    assert free_result["status"] == "success"
    assert free_result["consultation_cost_usdc"] == "0.000000"

    offers = tools["listar_ofertas"]()

    assert offers["status"] == "success"
    assert offers["consultation_cost_usdc"] == "0.000000"
    assert offers["transaction_hash"] is None

    ticket = tools["consultar_bilheteria"](**TICKET_ARGUMENTS)

    assert ticket["status"] == "error"
    assert ticket["code"] == "INSUFFICIENT_BUDGET"

    mobility = tools["consultar_mobilidade"](**MOBILITY_ARGUMENTS)

    assert mobility["status"] == "error"
    assert mobility["code"] == "INSUFFICIENT_BUDGET"

    budget = tools["consultar_orcamento"]()

    assert budget["budget_limit_usdc"] == "0.000000"
    assert budget["confirmed_usdc"] == "0.000000"
    assert budget["pending_usdc"] == "0.000000"
    assert budget["available_usdc"] == "0.000000"
    assert budget["payments_allowed"] is False

    signer.sign_typed_data.assert_not_called()
    assert handler.call_count == 4

    assert (
        repository.list_reservations(
            task_id=task.task_id,
            user_id=USER_ID,
        )
        == []
    )

    assert (
        repository.list_task_payments(
            task_id=task.task_id,
            user_id=USER_ID,
        )
        == []
    )


def test_tools_unresolved_payment_blocks_execution(
    integration_context: IntegrationContext,
) -> None:
    repository, task, signer, handler, tools = integration_context

    def timeout_handler(
        request: httpx.Request,
    ) -> httpx.Response:
        if "PAYMENT-SIGNATURE" in request.headers:
            raise httpx.ReadTimeout("Simulated settlement timeout.")

        return seller_handler(request)

    handler.side_effect = timeout_handler

    offers = tools["listar_ofertas"]()

    assert offers["status"] == "success"
    assert offers["consultation_cost_usdc"] == "0.000000"
    assert offers["transaction_hash"] is None

    ticket = tools["consultar_bilheteria"](**TICKET_ARGUMENTS)

    assert ticket["status"] == "error"
    assert ticket["code"] == "PAYMENT_UNRESOLVED"

    mobility = tools["consultar_mobilidade"](**MOBILITY_ARGUMENTS)

    assert mobility["status"] == "error"
    assert mobility["code"] == "EXECUTION_BLOCKED"

    free_result = tools["listar_atracoes"]()

    assert free_result["code"] == "EXECUTION_BLOCKED"

    budget = tools["consultar_orcamento"]()

    assert budget["task_status"] == "BLOCKED"
    assert budget["confirmed_usdc"] == "0.000000"
    assert budget["pending_usdc"] == "0.030000"
    assert budget["available_usdc"] == "0.020000"
    assert budget["payments_allowed"] is False

    current = repository.get(
        task_id=task.task_id,
        user_id=USER_ID,
    )

    assert current.status is TaskStatus.BLOCKED
    assert current.pending_units == 30_000
    assert current.confirmed_units == 0

    reservations = repository.list_reservations(
        task_id=task.task_id,
        user_id=USER_ID,
    )

    assert len(reservations) == 1
    assert reservations[0].status is ReservationStatus.RESERVED
    assert reservations[0].signing_started is True

    payments = repository.list_task_payments(
        task_id=task.task_id,
        user_id=USER_ID,
    )

    assert len(payments) == 1
    assert payments[0].status == "PENDING"

    signer.sign_typed_data.assert_called_once()
    assert handler.call_count == 3


def test_tools_require_offer_discovery(
    integration_context: IntegrationContext,
) -> None:
    repository, task, signer, handler, tools = integration_context

    ticket = tools["consultar_bilheteria"](**TICKET_ARGUMENTS)
    mobility = tools["consultar_mobilidade"](**MOBILITY_ARGUMENTS)
    agenda = tools["consultar_agenda"](
        attraction_id="passeio-de-barco",
        start_date="2026-12-20",
        end_date="2026-12-21",
    )

    for result in (ticket, mobility, agenda):
        assert result["status"] == "error"
        assert result["code"] == "OFFERS_REQUIRED"

    signer.sign_typed_data.assert_not_called()
    handler.assert_not_called()

    current = repository.get(task_id=task.task_id, user_id=USER_ID)
    assert current.status is TaskStatus.RUNNING
    assert current.confirmed_units == 0
    assert current.pending_units == 0

    assert repository.list_reservations(task_id=task.task_id, user_id=USER_ID) == []
    assert repository.list_task_payments(task_id=task.task_id, user_id=USER_ID) == []


def test_tools_offer_discovery_enables_payment(
    integration_context: IntegrationContext,
) -> None:
    repository, task, signer, handler, tools = integration_context

    blocked = tools["consultar_bilheteria"](**TICKET_ARGUMENTS)
    assert blocked["status"] == "error"
    assert blocked["code"] == "OFFERS_REQUIRED"
    signer.sign_typed_data.assert_not_called()
    handler.assert_not_called()

    offers = tools["listar_ofertas"]()
    assert offers["status"] == "success"
    assert offers["consultation_cost_usdc"] == "0.000000"
    assert offers["transaction_hash"] is None
    signer.sign_typed_data.assert_not_called()
    assert handler.call_count == 1

    ticket = tools["consultar_bilheteria"](**TICKET_ARGUMENTS)
    assert ticket["status"] == "success"
    assert ticket["consultation_cost_usdc"] == "0.030000"
    assert ticket["transaction_hash"] == TICKET_TRANSACTION

    current = repository.get(task_id=task.task_id, user_id=USER_ID)
    assert current.status is TaskStatus.RUNNING
    assert current.confirmed_units == 30_000
    assert current.pending_units == 0
    assert current.available_units == 20_000

    reservations = repository.list_reservations(task_id=task.task_id, user_id=USER_ID)
    assert len(reservations) == 1
    assert reservations[0].status is ReservationStatus.CONFIRMED

    payments = repository.list_task_payments(task_id=task.task_id, user_id=USER_ID)
    assert len(payments) == 1
    assert payments[0].status == "SETTLED"
    assert payments[0].transaction_hash == TICKET_TRANSACTION

    signer.sign_typed_data.assert_called_once()
    assert handler.call_count == 3
