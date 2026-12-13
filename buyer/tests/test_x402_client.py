"""Tests for controlled x402 HTTP payments."""

import base64
import json
from collections.abc import Callable
from typing import Any
from unittest.mock import Mock

import httpx
import pytest
from buyer.services.payment_validator import (
    USDC_ADDRESS,
    InsufficientBudgetError,
    PaymentPolicy,
    PaymentValidationError,
)
from buyer.services.x402_client import (
    PaymentPendingError,
    PaymentProtocolError,
    TaskBudget,
    X402HttpClient,
    decode_raw_header,
    read_json_response,
)
from buyer.services.x402_signer import KMSX402Signer
from x402.http.utils import decode_payment_signature_header
from x402.schemas.payments import PaymentPayload

SELLER_URL = "http://localhost:3001"
SELLER_ADDRESS = "0x2222222222222222222222222222222222222222"
BUYER_ADDRESS = "0x1111111111111111111111111111111111111111"
TRANSACTION = "0x" + "ab" * 32

AGENDA_URL = (
    f"{SELLER_URL}/agenda/cotacoes"
    "?attractionId=passeio-de-barco"
    "&startDate=2026-12-20"
    "&endDate=2026-12-21"
)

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


def encode_header(data: Any) -> str:
    return base64.b64encode(json.dumps(data).encode("utf-8")).decode("ascii")


def requirements(
    url: str = AGENDA_URL,
    amount: str = "10000",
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


def settlement(amount: str = "10000") -> dict[str, Any]:
    return {
        "success": True,
        "network": "eip155:84532",
        "payer": BUYER_ADDRESS,
        "transaction": TRANSACTION,
        "amount": amount,
    }


def payment_required_response(
    raw: dict[str, Any],
) -> httpx.Response:
    return httpx.Response(
        402,
        headers={"PAYMENT-REQUIRED": encode_header(raw)},
    )


def paid_response(
    raw: dict[str, Any] | None = None,
    status: int = 200,
) -> httpx.Response:
    return httpx.Response(
        status,
        headers={
            "PAYMENT-RESPONSE": encode_header(settlement() if raw is None else raw)
        },
        json={"data": [{"id": "agenda-001"}]},
    )


@pytest.fixture
def signer() -> Mock:
    mock = Mock(spec=KMSX402Signer)
    mock.address = BUYER_ADDRESS
    mock.sign_typed_data.return_value = b"\x11" * 64 + b"\x1b"
    return mock


@pytest.fixture
def budget() -> TaskBudget:
    return TaskBudget(50_000)


@pytest.fixture
def make_client(
    signer: Mock,
    budget: TaskBudget,
) -> Callable[[Callable[[httpx.Request], httpx.Response]], X402HttpClient]:
    def factory(
        handler: Callable[[httpx.Request], httpx.Response],
    ) -> X402HttpClient:
        return X402HttpClient(
            policy=PaymentPolicy(SELLER_URL, SELLER_ADDRESS),
            signer=signer,
            budget=budget,
            transport=httpx.MockTransport(handler),
        )

    return factory


def test_budget_lifecycle() -> None:
    budget = TaskBudget(50_000)

    budget.reserve(30_000)

    assert budget.pending_units == 30_000
    assert budget.available_units == 20_000

    budget.confirm(30_000)

    assert budget.confirmed_units == 30_000
    assert budget.pending_units == 0

    budget.reserve(20_000)
    budget.release(20_000)

    assert budget.available_units == 20_000


@pytest.mark.parametrize("limit", [-1, True, 0.05, None])
def test_rejects_invalid_budget(limit: Any) -> None:
    with pytest.raises(ValueError):
        TaskBudget(limit)


@pytest.mark.parametrize("amount", [0, -1, True, 0.01])
def test_rejects_invalid_reservation(amount: Any) -> None:
    budget = TaskBudget(50_000)

    with pytest.raises(ValueError):
        budget.reserve(amount)


def test_budget_rejects_overreservation() -> None:
    budget = TaskBudget(50_000)
    budget.reserve(30_000)

    with pytest.raises(InsufficientBudgetError):
        budget.reserve(30_000)

    assert budget.pending_units == 30_000


@pytest.mark.parametrize("amount", [0, -1, True, 20_000])
def test_rejects_invalid_release(amount: Any) -> None:
    budget = TaskBudget(50_000)
    budget.reserve(10_000)

    with pytest.raises(ValueError):
        budget.release(amount)


@pytest.mark.parametrize("amount", [0, -1, True, 20_000])
def test_rejects_invalid_confirmation(amount: Any) -> None:
    budget = TaskBudget(50_000)
    budget.reserve(10_000)

    with pytest.raises(ValueError):
        budget.confirm(amount)


def test_free_consultation(
    make_client: Any,
    signer: Mock,
    budget: TaskBudget,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "PAYMENT-SIGNATURE" not in request.headers
        return httpx.Response(200, json={"data": []})

    client = make_client(handler)

    try:
        result = client.get(f"{SELLER_URL}/atracoes")

        assert result.paid_units == 0
        assert result.transaction is None
        assert budget.available_units == 50_000
        signer.sign_typed_data.assert_not_called()
    finally:
        client.close()


def test_successful_payment(
    make_client: Any,
    signer: Mock,
    budget: TaskBudget,
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)

        if len(requests) == 1:
            assert "PAYMENT-SIGNATURE" not in request.headers
            return payment_required_response(requirements())

        assert budget.pending_units == 10_000

        payload = decode_payment_signature_header(request.headers["PAYMENT-SIGNATURE"])

        assert isinstance(payload, PaymentPayload)
        assert payload.x402_version == 2
        assert payload.accepted.amount == "10000"
        assert payload.accepted.pay_to == SELLER_ADDRESS
        assert payload.accepted.network == "eip155:84532"

        authorization = payload.payload["authorization"]

        assert authorization["from"].lower() == BUYER_ADDRESS.lower()
        assert authorization["to"].lower() == SELLER_ADDRESS.lower()
        assert int(authorization["value"]) == 10_000

        return paid_response()

    client = make_client(handler)

    try:
        result = client.get(AGENDA_URL)

        assert result.paid_units == 10_000
        assert result.transaction == TRANSACTION
        assert result.data["data"][0]["id"] == "agenda-001"
        assert budget.confirmed_units == 10_000
        assert budget.pending_units == 0
        assert budget.available_units == 40_000
        assert len(requests) == 2

        signer.sign_typed_data.assert_called_once()
    finally:
        client.close()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("network", "eip155:8453"),
        ("asset", "0x" + "33" * 20),
        ("payTo", "0x" + "44" * 20),
        ("amount", "20000"),
        ("scheme", "upto"),
        ("maxTimeoutSeconds", 3600),
        (
            "extra",
            {
                "name": "USDC",
                "version": "2",
                "assetTransferMethod": "permit2",
            },
        ),
    ],
)
def test_invalid_requirements_never_sign(
    make_client: Any,
    signer: Mock,
    budget: TaskBudget,
    field: str,
    value: Any,
) -> None:
    raw = requirements()
    raw["accepts"][0][field] = value
    handler = Mock(return_value=payment_required_response(raw))
    client = make_client(handler)

    try:
        with pytest.raises(PaymentValidationError):
            client.get(AGENDA_URL)

        signer.sign_typed_data.assert_not_called()
        handler.assert_called_once()
        assert budget.pending_units == 0
        assert budget.confirmed_units == 0
    finally:
        client.close()


def test_zero_budget_never_signs(
    signer: Mock,
) -> None:
    budget = TaskBudget(0)

    client = X402HttpClient(
        policy=PaymentPolicy(SELLER_URL, SELLER_ADDRESS),
        signer=signer,
        budget=budget,
        transport=httpx.MockTransport(
            lambda _: payment_required_response(requirements())
        ),
    )

    try:
        with pytest.raises(InsufficientBudgetError):
            client.get(AGENDA_URL)

        signer.sign_typed_data.assert_not_called()
        assert budget.pending_units == 0
    finally:
        client.close()


def test_sequential_budget_enforcement(signer: Mock) -> None:
    budget = TaskBudget(30_000)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)

        if str(request.url) == TICKET_URL:
            if "PAYMENT-SIGNATURE" in request.headers:
                return paid_response(settlement("30000"))

            return payment_required_response(requirements(TICKET_URL, "30000"))

        return payment_required_response(requirements(MOBILITY_URL, "20000"))

    client = X402HttpClient(
        policy=PaymentPolicy(SELLER_URL, SELLER_ADDRESS),
        signer=signer,
        budget=budget,
        transport=httpx.MockTransport(handler),
    )

    try:
        result = client.get(TICKET_URL)

        assert result.paid_units == 30_000
        assert budget.available_units == 0

        with pytest.raises(InsufficientBudgetError):
            client.get(MOBILITY_URL)

        assert budget.confirmed_units == 30_000
        assert budget.pending_units == 0
        assert len(requests) == 3
        signer.sign_typed_data.assert_called_once()
    finally:
        client.close()


def test_signer_failure_releases_reservation(
    make_client: Any,
    signer: Mock,
    budget: TaskBudget,
) -> None:
    signer.sign_typed_data.side_effect = RuntimeError("KMS unavailable")

    handler = Mock(return_value=payment_required_response(requirements()))
    client = make_client(handler)

    try:
        with pytest.raises(RuntimeError):
            client.get(AGENDA_URL)

        assert budget.pending_units == 0
        assert budget.available_units == 50_000
        handler.assert_called_once()
    finally:
        client.close()


def test_timeout_after_signature_keeps_reservation(
    make_client: Any,
    signer: Mock,
    budget: TaskBudget,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "PAYMENT-SIGNATURE" in request.headers:
            raise httpx.ReadTimeout("Settlement response timed out")

        return payment_required_response(requirements())

    mock_handler = Mock(side_effect=handler)
    client = make_client(mock_handler)

    try:
        with pytest.raises(PaymentPendingError):
            client.get(AGENDA_URL)

        assert budget.pending_units == 10_000
        assert budget.confirmed_units == 0
        assert budget.available_units == 40_000
        assert mock_handler.call_count == 2
        signer.sign_typed_data.assert_called_once()
    finally:
        client.close()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("success", False),
        ("success", "true"),
        ("network", "eip155:8453"),
        ("payer", None),
        ("payer", SELLER_ADDRESS),
        ("amount", "20000"),
        ("amount", 10000),
        ("transaction", "invalid"),
    ],
)
def test_invalid_settlement_remains_pending(
    make_client: Any,
    budget: TaskBudget,
    field: str,
    value: Any,
) -> None:
    raw = settlement()
    raw[field] = value

    def handler(request: httpx.Request) -> httpx.Response:
        if "PAYMENT-SIGNATURE" in request.headers:
            return paid_response(raw)

        return payment_required_response(requirements())

    client = make_client(handler)

    try:
        with pytest.raises(PaymentPendingError):
            client.get(AGENDA_URL)

        assert budget.pending_units == 10_000
        assert budget.confirmed_units == 0
    finally:
        client.close()


def test_optional_settlement_amount(
    make_client: Any,
    budget: TaskBudget,
) -> None:
    raw = settlement()
    del raw["amount"]

    def handler(request: httpx.Request) -> httpx.Response:
        if "PAYMENT-SIGNATURE" in request.headers:
            return paid_response(raw)

        return payment_required_response(requirements())

    client = make_client(handler)

    try:
        result = client.get(AGENDA_URL)

        assert result.paid_units == 10_000
        assert budget.confirmed_units == 10_000
    finally:
        client.close()


@pytest.mark.parametrize("status", [402, 500, 302])
def test_missing_receipt_never_retries(
    make_client: Any,
    signer: Mock,
    budget: TaskBudget,
    status: int,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "PAYMENT-SIGNATURE" in request.headers:
            return httpx.Response(
                status,
                headers={"Location": "https://untrusted.example"},
            )

        return payment_required_response(requirements())

    mock_handler = Mock(side_effect=handler)
    client = make_client(mock_handler)

    try:
        with pytest.raises(PaymentPendingError):
            client.get(AGENDA_URL)

        assert budget.pending_units == 10_000
        assert mock_handler.call_count == 2
        signer.sign_typed_data.assert_called_once()
    finally:
        client.close()


def test_settled_but_delivery_failed(
    make_client: Any,
    budget: TaskBudget,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "PAYMENT-SIGNATURE" in request.headers:
            return paid_response(status=500)

        return payment_required_response(requirements())

    client = make_client(handler)

    try:
        with pytest.raises(PaymentProtocolError, match="delivery"):
            client.get(AGENDA_URL)

        assert budget.confirmed_units == 10_000
        assert budget.pending_units == 0
    finally:
        client.close()


@pytest.mark.parametrize(
    "url",
    [
        "https://untrusted.example/agenda/cotacoes",
        "http://localhost:3002/agenda/cotacoes",
        f"{SELLER_URL}/unknown",
        AGENDA_URL + "#fragment",
    ],
)
def test_untrusted_url_never_contacts_seller(
    make_client: Any,
    signer: Mock,
    url: str,
) -> None:
    handler = Mock()
    client = make_client(handler)

    try:
        with pytest.raises(PaymentValidationError):
            client.get(url)

        handler.assert_not_called()
        signer.sign_typed_data.assert_not_called()
    finally:
        client.close()


@pytest.mark.parametrize("status", [301, 302, 400, 404, 500])
def test_unexpected_initial_status(
    make_client: Any,
    signer: Mock,
    status: int,
) -> None:
    handler = Mock(
        return_value=httpx.Response(
            status,
            headers={"Location": "https://untrusted.example"},
        )
    )

    client = make_client(handler)

    try:
        with pytest.raises(PaymentProtocolError):
            client.get(AGENDA_URL)

        handler.assert_called_once()
        signer.sign_typed_data.assert_not_called()
    finally:
        client.close()


def test_missing_payment_required_header(
    make_client: Any,
    signer: Mock,
) -> None:
    client = make_client(lambda _: httpx.Response(402))

    try:
        with pytest.raises(PaymentProtocolError, match="PAYMENT-REQUIRED"):
            client.get(AGENDA_URL)

        signer.sign_typed_data.assert_not_called()
    finally:
        client.close()


def test_paid_endpoint_unexpected_free_response(
    make_client: Any,
    signer: Mock,
) -> None:
    client = make_client(lambda _: httpx.Response(200, json={"data": []}))

    try:
        with pytest.raises(PaymentProtocolError):
            client.get(AGENDA_URL)

        signer.sign_typed_data.assert_not_called()
    finally:
        client.close()


def test_free_endpoint_unexpected_payment(
    make_client: Any,
    signer: Mock,
) -> None:
    client = make_client(lambda _: payment_required_response(requirements()))

    try:
        with pytest.raises(PaymentProtocolError):
            client.get(f"{SELLER_URL}/atracoes")

        signer.sign_typed_data.assert_not_called()
    finally:
        client.close()


@pytest.mark.parametrize(
    "header",
    [
        "",
        "!" * 10,
        "A" * 65_537,
        encode_header([]),
        encode_header("invalid"),
        base64.b64encode(b"not-json").decode("ascii"),
        base64.b64encode(b"\xff").decode("ascii"),
    ],
)
def test_invalid_raw_headers(header: str) -> None:
    with pytest.raises(PaymentProtocolError):
        decode_raw_header(header)


def test_valid_raw_header() -> None:
    raw = requirements()

    assert decode_raw_header(encode_header(raw)) == raw


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="not JSON"),
        httpx.Response(
            200,
            headers={"Content-Type": "application/json"},
            content=b"invalid",
        ),
        httpx.Response(200, json=[]),
    ],
)
def test_invalid_json_response(response: httpx.Response) -> None:
    with pytest.raises(PaymentProtocolError):
        read_json_response(response)
