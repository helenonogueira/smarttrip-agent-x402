"""Tests for task-scoped SmartTrip travel tools."""

from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from buyer.services.operational_repository import OperationalRepository
from buyer.services.operational_x402_client import OperationalX402HttpClient
from buyer.services.payment_validator import InsufficientBudgetError
from buyer.services.task_models import Task, TaskStatus
from buyer.services.x402_client import (
    ConsultationResult,
    PaymentPendingError,
    UnresolvedPaymentError,
)
from buyer.tools.travel_tools import (
    TravelTool,
    create_travel_tools,
    format_usdc,
)

SELLER_BASE_URL = "http://localhost:3001"
USER_ID = "test-user"


@pytest.fixture
def tool_context(
    tmp_path: Path,
) -> tuple[Mock, OperationalRepository, Task, dict[str, TravelTool]]:
    """Create an isolated task and a mocked consultation client."""

    repository = OperationalRepository(tmp_path / "operational.sqlite3")

    task = Task.create(
        user_id=USER_ID,
        prompt="Planeje uma viagem para Salvador.",
        budget_limit_units=50_000,
    )

    repository.create(task)

    task = repository.transition(
        task_id=task.task_id,
        user_id=USER_ID,
        target=TaskStatus.RUNNING,
    )

    client = Mock(spec=OperationalX402HttpClient)

    client.get.return_value = ConsultationResult(
        data={
            "data": [],
            "metadata": {
                "simulated": True,
            },
        },
        paid_units=0,
    )

    tools = create_travel_tools(
        client=client,
        repository=repository,
        seller_base_url=SELLER_BASE_URL,
        task_id=task.task_id,
        user_id=USER_ID,
    )

    return (
        client,
        repository,
        task,
        {item.__name__: item for item in tools},
    )


@pytest.mark.parametrize(
    ("units", "expected"),
    [
        (0, "0.000000"),
        (1, "0.000001"),
        (10_000, "0.010000"),
        (30_000, "0.030000"),
        (50_000, "0.050000"),
        (1_250_000, "1.250000"),
    ],
)
def test_format_usdc(units: int, expected: str) -> None:
    assert format_usdc(units) == expected


def test_available_tools(tool_context: Any) -> None:
    _, _, _, tools = tool_context

    assert set(tools) == {
        "listar_atracoes",
        "listar_ofertas",
        "calcular_viabilidade_horario",
        "consultar_orcamento",
        "consultar_agenda",
        "consultar_bilheteria",
        "consultar_mobilidade",
    }


def test_list_attractions(tool_context: Any) -> None:
    client, _, _, tools = tool_context

    result = tools["listar_atracoes"]()

    client.get.assert_called_once_with(f"{SELLER_BASE_URL}/atracoes")

    assert result["status"] == "success"
    assert result["consultation_cost_usdc"] == "0.000000"
    assert result["transaction_hash"] is None
    assert result["result"]["metadata"]["simulated"] is True


def test_list_attractions_with_category(
    tool_context: Any,
) -> None:
    client, _, _, tools = tool_context

    tools["listar_atracoes"](category="museum")

    client.get.assert_called_once_with(f"{SELLER_BASE_URL}/atracoes?category=museum")


@pytest.fixture
def discovered_tool_context(
    tool_context: Any,
) -> Any:
    """Create a tool context with valid offers already discovered."""

    client, _, _, tools = tool_context

    original_result = client.get.return_value

    client.get.return_value = ConsultationResult(
        data={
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
        paid_units=0,
    )

    result = tools["listar_ofertas"]()

    assert result["status"] == "success"

    client.get.reset_mock()
    client.get.return_value = original_result

    return tool_context


@pytest.mark.parametrize(
    ("free_admission", "expected"),
    [
        (True, "true"),
        (False, "false"),
    ],
)
def test_list_attractions_with_free_filter(
    tool_context: Any,
    free_admission: bool,
    expected: str,
) -> None:
    client, _, _, tools = tool_context

    tools["listar_atracoes"](
        free_admission=free_admission,
    )

    client.get.assert_called_once_with(
        f"{SELLER_BASE_URL}/atracoes?freeAdmission={expected}"
    )


def test_list_attractions_with_combined_filters(
    tool_context: Any,
) -> None:
    client, _, _, tools = tool_context

    tools["listar_atracoes"](
        category="culture",
        free_admission=True,
    )

    client.get.assert_called_once_with(
        f"{SELLER_BASE_URL}/atracoes?category=culture&freeAdmission=true"
    )


@pytest.mark.parametrize(
    "category",
    [
        "invalid",
        "../ofertas",
        "museum&freeAdmission=true",
    ],
)
def test_invalid_category(
    tool_context: Any,
    category: str,
) -> None:
    client, _, _, tools = tool_context

    result = tools["listar_atracoes"](category=category)

    assert result["status"] == "error"
    assert result["code"] == "INVALID_CATEGORY"

    client.get.assert_not_called()


def test_list_offers(tool_context: Any) -> None:
    client, _, _, tools = tool_context

    client.get.return_value = ConsultationResult(
        data={
            "data": [
                {
                    "id": "agenda",
                    "priceUsdcUnits": 10_000,
                },
            ],
            "metadata": {"simulated": True},
        },
        paid_units=0,
    )

    result = tools["listar_ofertas"]()

    client.get.assert_called_once_with(f"{SELLER_BASE_URL}/ofertas")

    assert result["status"] == "success"
    assert result["consultation_cost_usdc"] == "0.000000"
    assert result["transaction_hash"] is None


def test_consult_budget(tool_context: Any) -> None:
    client, _, _, tools = tool_context

    result = tools["consultar_orcamento"]()

    assert result == {
        "status": "success",
        "task_status": "RUNNING",
        "budget_limit_usdc": "0.050000",
        "confirmed_usdc": "0.000000",
        "pending_usdc": "0.000000",
        "available_usdc": "0.050000",
        "payments_allowed": True,
    }

    client.get.assert_not_called()


def test_budget_reflects_persistent_reservation(
    tool_context: Any,
) -> None:
    client, repository, task, tools = tool_context

    repository.reserve(
        task_id=task.task_id,
        user_id=USER_ID,
        amount_units=30_000,
    )

    result = tools["consultar_orcamento"]()

    assert result["budget_limit_usdc"] == "0.050000"
    assert result["confirmed_usdc"] == "0.000000"
    assert result["pending_usdc"] == "0.030000"
    assert result["available_usdc"] == "0.020000"

    client.get.assert_not_called()


def test_blocked_task_budget(tool_context: Any) -> None:
    client, repository, task, tools = tool_context

    repository.transition(
        task_id=task.task_id,
        user_id=USER_ID,
        target=TaskStatus.BLOCKED,
    )

    result = tools["consultar_orcamento"]()

    assert result["task_status"] == "BLOCKED"
    assert result["payments_allowed"] is False

    client.get.assert_not_called()


TRANSACTION_HASH = "0x" + "ab" * 32


@pytest.mark.parametrize(
    ("tool_name", "arguments", "path", "amount", "expected"),
    [
        (
            "consultar_agenda",
            {
                "attraction_id": "passeio-de-barco",
                "start_date": "2026-12-20",
                "end_date": "2026-12-21",
            },
            "/agenda/cotacoes"
            "?attractionId=passeio-de-barco"
            "&startDate=2026-12-20"
            "&endDate=2026-12-21",
            10_000,
            "0.010000",
        ),
        (
            "consultar_bilheteria",
            {
                "attraction_id": "passeio-de-barco",
                "date": "2026-12-20",
                "group_size": 4,
            },
            "/bilheteria/cotacoes"
            "?attractionId=passeio-de-barco"
            "&date=2026-12-20"
            "&groupSize=4",
            30_000,
            "0.030000",
        ),
        (
            "consultar_mobilidade",
            {
                "origin_id": "mercado-modelo",
                "destination_id": "passeio-de-barco",
                "departure_time": "14:00",
                "transport_mode": "car",
            },
            "/mobilidade/tempo-de-trajeto"
            "?originId=mercado-modelo"
            "&destinationId=passeio-de-barco"
            "&departureTime=14%3A00"
            "&transportMode=car",
            20_000,
            "0.020000",
        ),
    ],
)
def test_paid_consultation(
    discovered_tool_context: Any,
    tool_name: str,
    arguments: dict[str, Any],
    path: str,
    amount: int,
    expected: str,
) -> None:
    client, _, _, tools = discovered_tool_context

    client.get.return_value = ConsultationResult(
        data={
            "data": [],
            "metadata": {"simulated": True},
        },
        paid_units=amount,
        transaction=TRANSACTION_HASH,
    )

    result = tools[tool_name](**arguments)

    client.get.assert_called_once_with(f"{SELLER_BASE_URL}{path}")

    assert result["status"] == "success"
    assert result["consultation_cost_usdc"] == expected
    assert result["transaction_hash"] == TRANSACTION_HASH


@pytest.mark.parametrize(
    "attraction_id",
    [
        "",
        "../ofertas",
        "invalid?price=0",
        "invalid&groupSize=1",
        "A" * 101,
    ],
)
def test_invalid_paid_attraction(
    tool_context: Any,
    attraction_id: str,
) -> None:
    client, _, _, tools = tool_context

    result = tools["consultar_bilheteria"](
        attraction_id=attraction_id,
        date="2026-12-20",
        group_size=4,
    )

    assert result["code"] == "INVALID_ATTRACTION"
    client.get.assert_not_called()


@pytest.mark.parametrize(
    "invalid_date",
    [
        "2026-02-30",
        "20/12/2026",
        "2026-13-01",
        "20261220",
        "",
    ],
)
def test_invalid_ticketing_date(
    tool_context: Any,
    invalid_date: str,
) -> None:
    client, _, _, tools = tool_context

    result = tools["consultar_bilheteria"](
        attraction_id="passeio-de-barco",
        date=invalid_date,
        group_size=4,
    )

    assert result["code"] == "INVALID_DATE"
    client.get.assert_not_called()


def test_invalid_agenda_range(
    tool_context: Any,
) -> None:
    client, _, _, tools = tool_context

    result = tools["consultar_agenda"](
        attraction_id="passeio-de-barco",
        start_date="2026-12-21",
        end_date="2026-12-20",
    )

    assert result["code"] == "INVALID_DATE_RANGE"
    client.get.assert_not_called()


@pytest.mark.parametrize(
    "group_size",
    [0, -1, 101, True, 1.5],
)
def test_invalid_group_size(
    tool_context: Any,
    group_size: Any,
) -> None:
    client, _, _, tools = tool_context

    result = tools["consultar_bilheteria"](
        attraction_id="passeio-de-barco",
        date="2026-12-20",
        group_size=group_size,
    )

    assert result["code"] == "INVALID_GROUP_SIZE"
    client.get.assert_not_called()


@pytest.mark.parametrize(
    "departure_time",
    ["24:00", "14:60", "2:00", "invalid"],
)
def test_invalid_departure_time(
    tool_context: Any,
    departure_time: str,
) -> None:
    client, _, _, tools = tool_context

    result = tools["consultar_mobilidade"](
        origin_id="mercado-modelo",
        destination_id="passeio-de-barco",
        departure_time=departure_time,
        transport_mode="car",
    )

    assert result["code"] == "INVALID_TIME"
    client.get.assert_not_called()


def test_same_origin_and_destination(
    tool_context: Any,
) -> None:
    client, _, _, tools = tool_context

    result = tools["consultar_mobilidade"](
        origin_id="mercado-modelo",
        destination_id="mercado-modelo",
        departure_time="14:00",
        transport_mode="car",
    )

    assert result["code"] == "INVALID_ROUTE"
    client.get.assert_not_called()


def test_invalid_transport_mode(
    tool_context: Any,
) -> None:
    client, _, _, tools = tool_context

    result = tools["consultar_mobilidade"](
        origin_id="mercado-modelo",
        destination_id="passeio-de-barco",
        departure_time="14:00",
        transport_mode="invalid",
    )

    assert result["code"] == "INVALID_TRANSPORT_MODE"
    client.get.assert_not_called()


def test_insufficient_budget_allows_free_consultation(
    discovered_tool_context: Any,
) -> None:
    client, _, _, tools = discovered_tool_context

    client.get.side_effect = [
        InsufficientBudgetError("Insufficient budget."),
        ConsultationResult(
            data={"data": []},
            paid_units=0,
        ),
    ]

    paid_result = tools["consultar_bilheteria"](
        attraction_id="passeio-de-barco",
        date="2026-12-20",
        group_size=4,
    )

    assert paid_result["code"] == "INSUFFICIENT_BUDGET"

    free_result = tools["listar_atracoes"]()

    assert free_result["status"] == "success"
    assert client.get.call_count == 2


@pytest.mark.parametrize(
    "error_type",
    [
        PaymentPendingError,
        UnresolvedPaymentError,
    ],
)
def test_unresolved_payment_blocks_new_consultations(
    discovered_tool_context: Any,
    error_type: type[Exception],
) -> None:
    client, _, _, tools = discovered_tool_context

    client.get.side_effect = error_type("Internal payment details.")

    result = tools["consultar_bilheteria"](
        attraction_id="passeio-de-barco",
        date="2026-12-20",
        group_size=4,
    )

    assert result["code"] == "PAYMENT_UNRESOLVED"
    assert "Internal payment details" not in str(result)

    second_result = tools["consultar_agenda"](
        attraction_id="passeio-de-barco",
        start_date="2026-12-20",
        end_date="2026-12-21",
    )

    assert second_result["code"] == "EXECUTION_BLOCKED"

    free_result = tools["listar_ofertas"]()

    assert free_result["code"] == "EXECUTION_BLOCKED"

    budget = tools["consultar_orcamento"]()

    assert budget["payments_allowed"] is False

    client.get.assert_called_once()


def test_unexpected_failure_blocks_execution(
    tool_context: Any,
) -> None:
    client, _, _, tools = tool_context

    client.get.side_effect = RuntimeError("Sensitive internal error details.")

    result = tools["listar_atracoes"]()

    assert result["code"] == "CONSULTATION_FAILED"
    assert "Sensitive internal error" not in str(result)

    second_result = tools["listar_ofertas"]()

    assert second_result["code"] == "EXECUTION_BLOCKED"

    client.get.assert_called_once()


def test_pending_budget_disables_payment_indicator(
    tool_context: Any,
) -> None:
    client, repository, task, tools = tool_context

    repository.reserve(
        task_id=task.task_id,
        user_id=USER_ID,
        amount_units=30_000,
    )

    result = tools["consultar_orcamento"]()

    assert result["pending_usdc"] == "0.030000"
    assert result["available_usdc"] == "0.020000"
    assert result["payments_allowed"] is False

    client.get.assert_not_called()


@pytest.mark.parametrize(
    ("tool_name", "arguments"),
    [
        (
            "consultar_agenda",
            {
                "attraction_id": "passeio-de-barco",
                "start_date": "2026-12-20",
                "end_date": "2026-12-21",
            },
        ),
        (
            "consultar_bilheteria",
            {
                "attraction_id": "passeio-de-barco",
                "date": "2026-12-20",
                "group_size": 4,
            },
        ),
        (
            "consultar_mobilidade",
            {
                "origin_id": "mercado-modelo",
                "destination_id": "passeio-de-barco",
                "departure_time": "14:00",
                "transport_mode": "car",
            },
        ),
    ],
)
def test_paid_tools_require_offer_discovery(
    tool_context: Any,
    tool_name: str,
    arguments: dict[str, Any],
) -> None:
    client, _, _, tools = tool_context

    result = tools[tool_name](**arguments)

    assert result["status"] == "error"
    assert result["code"] == "OFFERS_REQUIRED"

    client.get.assert_not_called()


@pytest.mark.parametrize(
    ("data", "paid_units"),
    [
        ({"data": []}, 0),
        ({"data": None}, 0),
        ({"data": "invalid"}, 0),
        ({"data": {}}, 0),
        ({}, 0),
        (
            {
                "data": [
                    {
                        "id": "ticketing",
                        "priceUsdcUnits": 30_000,
                    },
                ],
            },
            10_000,
        ),
    ],
)
def test_invalid_offers_do_not_enable_paid_tools(
    tool_context: Any,
    data: dict[str, Any],
    paid_units: int,
) -> None:
    client, _, _, tools = tool_context

    client.get.return_value = ConsultationResult(
        data=data,
        paid_units=paid_units,
    )

    offers = tools["listar_ofertas"]()

    assert offers["status"] == "error"
    assert offers["code"] == "INVALID_OFFERS"

    ticket = tools["consultar_bilheteria"](
        attraction_id="passeio-de-barco",
        date="2026-12-20",
        group_size=4,
    )

    assert ticket["status"] == "error"
    assert ticket["code"] == "OFFERS_REQUIRED"

    client.get.assert_called_once_with(f"{SELLER_BASE_URL}/ofertas")


def test_valid_offers_after_invalid_discovery(
    tool_context: Any,
) -> None:
    client, _, _, tools = tool_context

    client.get.side_effect = [
        ConsultationResult(
            data={"data": []},
            paid_units=0,
        ),
        ConsultationResult(
            data={
                "data": [
                    {
                        "id": "ticketing",
                        "priceUsdcUnits": 30_000,
                    },
                ],
            },
            paid_units=0,
        ),
        ConsultationResult(
            data={"data": []},
            paid_units=30_000,
            transaction=TRANSACTION_HASH,
        ),
    ]

    invalid = tools["listar_ofertas"]()

    assert invalid["code"] == "INVALID_OFFERS"

    blocked = tools["consultar_bilheteria"](
        attraction_id="passeio-de-barco",
        date="2026-12-20",
        group_size=4,
    )

    assert blocked["code"] == "OFFERS_REQUIRED"

    valid = tools["listar_ofertas"]()

    assert valid["status"] == "success"

    ticket = tools["consultar_bilheteria"](
        attraction_id="passeio-de-barco",
        date="2026-12-20",
        group_size=4,
    )

    assert ticket["status"] == "success"
    assert ticket["consultation_cost_usdc"] == "0.030000"
    assert ticket["transaction_hash"] == TRANSACTION_HASH

    assert client.get.call_count == 3


def test_invalid_offer_refresh_revokes_discovery(
    discovered_tool_context: Any,
) -> None:
    client, _, _, tools = discovered_tool_context

    client.get.return_value = ConsultationResult(
        data={"data": []},
        paid_units=0,
    )

    offers = tools["listar_ofertas"]()

    assert offers["code"] == "INVALID_OFFERS"

    ticket = tools["consultar_bilheteria"](
        attraction_id="passeio-de-barco",
        date="2026-12-20",
        group_size=4,
    )

    assert ticket["code"] == "OFFERS_REQUIRED"

    client.get.assert_called_once_with(f"{SELLER_BASE_URL}/ofertas")
