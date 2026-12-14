"""Integration tests for persistent x402 payment execution."""

import base64
import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import httpx
import pytest
from buyer.services.operational_repository import OperationalRepository
from buyer.services.operational_x402_client import OperationalX402HttpClient
from buyer.services.payment_validator import (
    USDC_ADDRESS,
    InsufficientBudgetError,
    PaymentPolicy,
    PaymentValidationError,
)
from buyer.services.reservation_models import ReservationStatus
from buyer.services.task_models import Task, TaskStatus
from buyer.services.task_repository import TaskNotFoundError
from buyer.services.x402_client import (
    PaymentPendingError,
    PaymentProtocolError,
    UnresolvedPaymentError,
)
from buyer.services.x402_signer import KMSX402Signer

SELLER_URL = "http://localhost:3001"
SELLER_ADDRESS = "0x" + "22" * 20
BUYER_ADDRESS = "0x" + "11" * 20

USER_ID = "user-001"

TICKET_URL = (
    f"{SELLER_URL}/bilheteria/cotacoes"
    "?attractionId=passeio-de-barco"
    "&date=2026-12-20"
    "&groupSize=4"
)

MOBILITY_URL = (
    f"{SELLER_URL}/mobilidade/tempo-de-trajeto"
    "?originId=mercado-modelo"
    "&destinationId=passeio-de-barco"
    "&departureTime=14:00"
    "&transportMode=car"
)

FREE_URL = f"{SELLER_URL}/atracoes"

TICKET_TRANSACTION = "0x" + "ab" * 32
MOBILITY_TRANSACTION = "0x" + "cd" * 32


def encode_header(data: Any) -> str:
    return base64.b64encode(json.dumps(data).encode("utf-8")).decode("ascii")


def requirements(
    url: str = TICKET_URL,
    amount: str = "30000",
) -> dict[str, Any]:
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
    amount: str = "30000",
    transaction: str = TICKET_TRANSACTION,
) -> dict[str, Any]:
    return {
        "success": True,
        "network": "eip155:84532",
        "payer": BUYER_ADDRESS,
        "transaction": transaction,
        "amount": amount,
    }


def required_response(
    raw: dict[str, Any],
) -> httpx.Response:
    return httpx.Response(
        402,
        headers={
            "PAYMENT-REQUIRED": encode_header(raw),
        },
    )


def paid_response(
    raw: dict[str, Any] | None = None,
    status: int = 200,
) -> httpx.Response:
    return httpx.Response(
        status,
        headers={
            "PAYMENT-RESPONSE": encode_header(settlement() if raw is None else raw),
        },
        json={"data": [{"id": "ticket-001"}]},
    )


@pytest.fixture
def database_path(tmp_path: Path) -> Path:
    return tmp_path / "operational.sqlite3"


@pytest.fixture
def repository(
    database_path: Path,
) -> OperationalRepository:
    return OperationalRepository(database_path)


@pytest.fixture
def signer() -> Mock:
    mock = Mock(spec=KMSX402Signer)
    mock.address = BUYER_ADDRESS
    mock.sign_typed_data.return_value = b"\x11" * 64 + b"\x1b"
    return mock


def create_running_task(
    repository: OperationalRepository,
    budget_units: int = 50_000,
    user_id: str = USER_ID,
) -> Task:
    task = repository.create(
        Task.create(
            user_id=user_id,
            prompt="Plan a boat trip in Salvador.",
            budget_limit_units=budget_units,
        )
    )

    return repository.transition(
        task_id=task.task_id,
        user_id=user_id,
        target=TaskStatus.RUNNING,
    )


def make_client(
    repository: OperationalRepository,
    task: Task,
    signer: Mock,
    handler: Callable[[httpx.Request], httpx.Response],
    user_id: str = USER_ID,
) -> OperationalX402HttpClient:
    return OperationalX402HttpClient(
        policy=PaymentPolicy(
            SELLER_URL,
            SELLER_ADDRESS,
        ),
        signer=signer,
        repository=repository,
        task_id=task.task_id,
        user_id=user_id,
        transport=httpx.MockTransport(handler),
    )


def read_rows(
    database_path: Path,
    query: str,
) -> list[dict[str, Any]]:
    with sqlite3.connect(database_path) as connection:
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute(query)]


def seller_handler(
    request: httpx.Request,
) -> httpx.Response:
    url = str(request.url)

    if url == FREE_URL:
        assert "PAYMENT-SIGNATURE" not in request.headers
        return httpx.Response(
            200,
            json={"data": []},
        )

    if url == TICKET_URL:
        amount = "30000"
        transaction = TICKET_TRANSACTION

    elif url == MOBILITY_URL:
        amount = "20000"
        transaction = MOBILITY_TRANSACTION

    else:
        raise AssertionError("Unexpected Seller URL")

    if "PAYMENT-SIGNATURE" not in request.headers:
        return required_response(requirements(url, amount))

    return paid_response(settlement(amount, transaction))


def test_free_consultation_with_zero_budget(
    repository: OperationalRepository,
    signer: Mock,
) -> None:
    task = create_running_task(repository, 0)

    client = make_client(
        repository,
        task,
        signer,
        seller_handler,
    )

    try:
        result = client.get(FREE_URL)

        assert result.paid_units == 0
        assert result.transaction is None
        assert result.data == {"data": []}

        current = repository.get(
            task_id=task.task_id,
            user_id=USER_ID,
        )

        assert current.confirmed_units == 0
        assert current.pending_units == 0

        signer.sign_typed_data.assert_not_called()

        assert (
            repository.list_reservations(
                task_id=task.task_id,
                user_id=USER_ID,
            )
            == []
        )

    finally:
        client.close()


def test_zero_budget_blocks_paid_consultation(
    repository: OperationalRepository,
    signer: Mock,
) -> None:
    task = create_running_task(repository, 0)

    handler = Mock(side_effect=seller_handler)

    client = make_client(
        repository,
        task,
        signer,
        handler,
    )

    try:
        with pytest.raises(InsufficientBudgetError):
            client.get(TICKET_URL)

        handler.assert_called_once()
        signer.sign_typed_data.assert_not_called()

        assert (
            repository.list_reservations(
                task_id=task.task_id,
                user_id=USER_ID,
            )
            == []
        )

    finally:
        client.close()


def test_sufficient_budget_allows_two_payments(
    repository: OperationalRepository,
    database_path: Path,
    signer: Mock,
) -> None:
    task = create_running_task(repository, 50_000)

    handler = Mock(side_effect=seller_handler)

    client = make_client(
        repository,
        task,
        signer,
        handler,
    )

    try:
        ticket = client.get(TICKET_URL)

        assert ticket.paid_units == 30_000
        assert ticket.transaction == TICKET_TRANSACTION

        intermediate = repository.get(
            task_id=task.task_id,
            user_id=USER_ID,
        )

        assert intermediate.confirmed_units == 30_000
        assert intermediate.available_units == 20_000
        assert intermediate.pending_units == 0

        mobility = client.get(MOBILITY_URL)

        assert mobility.paid_units == 20_000
        assert mobility.transaction == MOBILITY_TRANSACTION

        current = repository.get(
            task_id=task.task_id,
            user_id=USER_ID,
        )

        assert current.confirmed_units == 50_000
        assert current.pending_units == 0
        assert current.available_units == 0

        assert signer.sign_typed_data.call_count == 2
        assert handler.call_count == 4

        reservations = repository.list_reservations(
            task_id=task.task_id,
            user_id=USER_ID,
        )

        assert len(reservations) == 2

        assert all(
            reservation.status is ReservationStatus.CONFIRMED
            for reservation in reservations
        )

        traces = read_rows(
            database_path,
            "SELECT * FROM payment_traces",
        )

        assert len(traces) == 2
        assert all(trace["status"] == "SETTLED" for trace in traces)

        assert (
            read_rows(
                database_path,
                "SELECT * FROM payment_execution_guard",
            )
            == []
        )

    finally:
        client.close()


def test_insufficient_budget_blocks_second_payment(
    repository: OperationalRepository,
    signer: Mock,
) -> None:
    task = create_running_task(repository, 30_000)

    handler = Mock(side_effect=seller_handler)

    client = make_client(
        repository,
        task,
        signer,
        handler,
    )

    try:
        result = client.get(TICKET_URL)

        assert result.paid_units == 30_000

        with pytest.raises(InsufficientBudgetError):
            client.get(MOBILITY_URL)

        current = repository.get(
            task_id=task.task_id,
            user_id=USER_ID,
        )

        assert current.confirmed_units == 30_000
        assert current.pending_units == 0
        assert current.available_units == 0
        assert current.status is TaskStatus.RUNNING

        signer.sign_typed_data.assert_called_once()
        assert handler.call_count == 3

        reservations = repository.list_reservations(
            task_id=task.task_id,
            user_id=USER_ID,
        )

        assert len(reservations) == 1

        free_result = client.get(FREE_URL)

        assert free_result.paid_units == 0
        signer.sign_typed_data.assert_called_once()

    finally:
        client.close()


def test_budget_survives_client_restart(
    repository: OperationalRepository,
    database_path: Path,
    signer: Mock,
) -> None:
    task = create_running_task(repository, 30_000)

    first_client = make_client(
        repository,
        task,
        signer,
        seller_handler,
    )

    try:
        result = first_client.get(TICKET_URL)
        assert result.paid_units == 30_000

    finally:
        first_client.close()

    signer.reset_mock()

    reopened = OperationalRepository(database_path)

    second_client = make_client(
        reopened,
        task,
        signer,
        seller_handler,
    )

    try:
        with pytest.raises(InsufficientBudgetError):
            second_client.get(MOBILITY_URL)

        signer.sign_typed_data.assert_not_called()

        current = reopened.get(
            task_id=task.task_id,
            user_id=USER_ID,
        )

        assert current.confirmed_units == 30_000
        assert current.available_units == 0
        assert current.pending_units == 0

    finally:
        second_client.close()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("network", "eip155:8453"),
        ("asset", "0x" + "33" * 20),
        ("payTo", "0x" + "44" * 20),
        ("amount", "40000"),
        ("scheme", "upto"),
        ("maxTimeoutSeconds", 3600),
    ],
)
def test_invalid_requirements_never_reserve_or_sign(
    repository: OperationalRepository,
    signer: Mock,
    field: str,
    value: Any,
) -> None:
    task = create_running_task(repository)

    raw = requirements()
    raw["accepts"][0][field] = value

    handler = Mock(return_value=required_response(raw))

    client = make_client(
        repository,
        task,
        signer,
        handler,
    )

    try:
        with pytest.raises(PaymentValidationError):
            client.get(TICKET_URL)

        signer.sign_typed_data.assert_not_called()
        handler.assert_called_once()

        assert (
            repository.list_reservations(
                task_id=task.task_id,
                user_id=USER_ID,
            )
            == []
        )

        current = repository.get(
            task_id=task.task_id,
            user_id=USER_ID,
        )

        assert current.pending_units == 0
        assert current.confirmed_units == 0

    finally:
        client.close()


def test_submission_is_persisted_before_transmission(
    repository: OperationalRepository,
    database_path: Path,
    signer: Mock,
) -> None:
    task = create_running_task(repository)

    def handler(
        request: httpx.Request,
    ) -> httpx.Response:
        if "PAYMENT-SIGNATURE" not in request.headers:
            return required_response(requirements())

        current = repository.get(
            task_id=task.task_id,
            user_id=USER_ID,
        )

        assert current.pending_units == 30_000
        assert current.confirmed_units == 0

        reservations = repository.list_reservations(
            task_id=task.task_id,
            user_id=USER_ID,
        )

        assert len(reservations) == 1
        assert reservations[0].signing_started is True
        assert reservations[0].payment_id is not None

        traces = read_rows(
            database_path,
            "SELECT * FROM payment_traces",
        )

        assert len(traces) == 1
        assert traces[0]["status"] == "SUBMITTED"
        assert traces[0]["amount_units"] == 30_000

        assert traces[0]["payment_id"] == reservations[0].payment_id

        return paid_response()

    client = make_client(
        repository,
        task,
        signer,
        handler,
    )

    try:
        result = client.get(TICKET_URL)

        assert result.paid_units == 30_000
        signer.sign_typed_data.assert_called_once()

    finally:
        client.close()


def test_timeout_preserves_pending_budget(
    repository: OperationalRepository,
    database_path: Path,
    signer: Mock,
) -> None:
    task = create_running_task(repository)

    def handler(
        request: httpx.Request,
    ) -> httpx.Response:
        if "PAYMENT-SIGNATURE" in request.headers:
            raise httpx.ReadTimeout("Settlement timed out")

        return required_response(requirements())

    mock_handler = Mock(side_effect=handler)

    client = make_client(
        repository,
        task,
        signer,
        mock_handler,
    )

    try:
        with pytest.raises(PaymentPendingError):
            client.get(TICKET_URL)

        current = repository.get(
            task_id=task.task_id,
            user_id=USER_ID,
        )

        assert current.status is TaskStatus.BLOCKED
        assert current.pending_units == 30_000
        assert current.confirmed_units == 0
        assert current.available_units == 20_000

        traces = read_rows(
            database_path,
            "SELECT * FROM payment_traces",
        )

        assert len(traces) == 1
        assert traces[0]["status"] == "PENDING"

        with pytest.raises(UnresolvedPaymentError):
            client.get(TICKET_URL)

        assert mock_handler.call_count == 2
        signer.sign_typed_data.assert_called_once()

    finally:
        client.close()


def test_invalid_receipt_preserves_pending_budget(
    repository: OperationalRepository,
    signer: Mock,
) -> None:
    task = create_running_task(repository)

    raw = settlement()
    raw["amount"] = "10000"

    def handler(
        request: httpx.Request,
    ) -> httpx.Response:
        if "PAYMENT-SIGNATURE" in request.headers:
            return paid_response(raw)

        return required_response(requirements())

    client = make_client(
        repository,
        task,
        signer,
        handler,
    )

    try:
        with pytest.raises(PaymentPendingError):
            client.get(TICKET_URL)

        current = repository.get(
            task_id=task.task_id,
            user_id=USER_ID,
        )

        assert current.status is TaskStatus.BLOCKED
        assert current.pending_units == 30_000
        assert current.confirmed_units == 0

    finally:
        client.close()


def test_delivery_failure_preserves_confirmed_spending(
    repository: OperationalRepository,
    database_path: Path,
    signer: Mock,
) -> None:
    task = create_running_task(repository)

    def handler(
        request: httpx.Request,
    ) -> httpx.Response:
        if "PAYMENT-SIGNATURE" in request.headers:
            return paid_response(status=500)

        return required_response(requirements())

    client = make_client(
        repository,
        task,
        signer,
        handler,
    )

    try:
        with pytest.raises(
            PaymentProtocolError,
            match="delivery",
        ):
            client.get(TICKET_URL)

        current = repository.get(
            task_id=task.task_id,
            user_id=USER_ID,
        )

        assert current.status is TaskStatus.BLOCKED
        assert current.confirmed_units == 30_000
        assert current.pending_units == 0

        guard = read_rows(
            database_path,
            "SELECT * FROM payment_execution_guard",
        )

        assert len(guard) == 1

        traces = read_rows(
            database_path,
            "SELECT * FROM payment_traces",
        )

        assert len(traces) == 1
        assert traces[0]["status"] == "SETTLED"

    finally:
        client.close()


def test_other_user_cannot_execute_task(
    repository: OperationalRepository,
    signer: Mock,
) -> None:
    task = create_running_task(repository)

    handler = Mock()

    client = make_client(
        repository,
        task,
        signer,
        handler,
        user_id="user-002",
    )

    try:
        with pytest.raises(TaskNotFoundError):
            client.get(TICKET_URL)

        handler.assert_not_called()
        signer.sign_typed_data.assert_not_called()

    finally:
        client.close()


def test_signing_failure_preserves_uncertain_reservation(
    repository: OperationalRepository,
    signer: Mock,
) -> None:
    task = create_running_task(repository)

    signer.sign_typed_data.side_effect = RuntimeError("Simulated KMS failure")

    handler = Mock(side_effect=seller_handler)

    client = make_client(
        repository,
        task,
        signer,
        handler,
    )

    try:
        with pytest.raises(RuntimeError):
            client.get(TICKET_URL)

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
        assert reservations[0].signing_started is True
        assert reservations[0].payment_id is None

        handler.assert_called_once()
        signer.sign_typed_data.assert_called_once()

    finally:
        client.close()


def test_submission_failure_never_transmits(
    repository: OperationalRepository,
    signer: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = create_running_task(repository)

    monkeypatch.setattr(
        repository,
        "submit_reserved_payment",
        Mock(side_effect=sqlite3.OperationalError("Simulated persistence failure")),
    )

    handler = Mock(side_effect=seller_handler)

    client = make_client(
        repository,
        task,
        signer,
        handler,
    )

    try:
        with pytest.raises(PaymentPendingError):
            client.get(TICKET_URL)

        handler.assert_called_once()
        signer.sign_typed_data.assert_called_once()

        current = repository.get(
            task_id=task.task_id,
            user_id=USER_ID,
        )

        assert current.status is TaskStatus.BLOCKED
        assert current.pending_units == 30_000
        assert current.confirmed_units == 0

    finally:
        client.close()
