"""Tests for deterministic itinerary time validation."""

from collections.abc import Callable
from typing import Any
from unittest.mock import Mock

import pytest
from buyer.services.operational_repository import OperationalRepository
from buyer.services.operational_x402_client import OperationalX402HttpClient
from buyer.tools.travel_tools import create_travel_tools


@pytest.fixture
def temporal_tool() -> Callable[..., dict[str, Any]]:
    """Create the local calculation tool without external services."""

    client = Mock(spec=OperationalX402HttpClient)
    repository = Mock(spec=OperationalRepository)

    tools = create_travel_tools(
        client=client,
        repository=repository,
        seller_base_url="http://localhost:3001",
        task_id="temporal-test-task",
        user_id="temporal-test-user",
    )

    tool_map = {item.__name__: item for item in tools}

    calculate = tool_map["calcular_viabilidade_horario"]

    def execute(**kwargs: Any) -> dict[str, Any]:
        result = calculate(**kwargs)

        client.get.assert_not_called()
        repository.get.assert_not_called()

        return result

    return execute


@pytest.mark.parametrize(
    (
        "departure",
        "duration",
        "activity",
        "arrival",
        "day_offset",
        "margin",
        "feasible",
    ),
    [
        ("14:00", 45, "14:30", "14:45", 0, -15, False),
        ("14:00", 45, "16:00", "14:45", 0, 75, True),
        ("14:00", 45, "14:45", "14:45", 0, 0, True),
        ("09:00", 0, "09:30", "09:00", 0, 30, True),
        ("23:30", 60, "23:59", "00:30", 1, -31, False),
        ("23:30", 30, "23:59", "00:00", 1, -1, False),
        ("08:00", 1440, "09:00", "08:00", 1, -1380, False),
        ("00:00", 0, "00:00", "00:00", 0, 0, True),
    ],
)
def test_temporal_calculation(
    temporal_tool: Callable[..., dict[str, Any]],
    departure: str,
    duration: int,
    activity: str,
    arrival: str,
    day_offset: int,
    margin: int,
    feasible: bool,
) -> None:
    result = temporal_tool(
        departure_time=departure,
        duration_minutes=duration,
        activity_start_time=activity,
    )

    assert result == {
        "status": "success",
        "departure_time": departure,
        "estimated_arrival_time": arrival,
        "arrival_day_offset": day_offset,
        "activity_start_time": activity,
        "margin_minutes": margin,
        "feasible": feasible,
    }


@pytest.mark.parametrize(
    "invalid_time",
    [
        "24:00",
        "14:60",
        "9:00",
        "",
        "invalid",
        "14:00:00",
    ],
)
def test_invalid_departure_time(
    temporal_tool: Callable[..., dict[str, Any]],
    invalid_time: str,
) -> None:
    result = temporal_tool(
        departure_time=invalid_time,
        duration_minutes=45,
        activity_start_time="16:00",
    )

    assert result["status"] == "error"
    assert result["code"] == "INVALID_TIME"


@pytest.mark.parametrize(
    "invalid_time",
    [
        "24:00",
        "16:60",
        "invalid",
    ],
)
def test_invalid_activity_time(
    temporal_tool: Callable[..., dict[str, Any]],
    invalid_time: str,
) -> None:
    result = temporal_tool(
        departure_time="14:00",
        duration_minutes=45,
        activity_start_time=invalid_time,
    )

    assert result["status"] == "error"
    assert result["code"] == "INVALID_TIME"


@pytest.mark.parametrize(
    "invalid_duration",
    [
        -1,
        -45,
        45.5,
        "45",
        True,
        None,
    ],
)
def test_invalid_duration(
    temporal_tool: Callable[..., dict[str, Any]],
    invalid_duration: Any,
) -> None:
    result = temporal_tool(
        departure_time="14:00",
        duration_minutes=invalid_duration,
        activity_start_time="16:00",
    )

    assert result["status"] == "error"
    assert result["code"] == "INVALID_DURATION"
