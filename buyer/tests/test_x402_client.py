"""Tests for controlled x402 HTTP payments."""

import base64
import json
import sqlite3
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import Mock

import httpx
import pytest
from buyer.services.payment_payload_validator import (
    PaymentPayloadValidationError,
)
from buyer.services.payment_trace import PaymentTraceStore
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
    UnresolvedPaymentError,
    X402HttpClient,
    decode_raw_header,
    read_json_response,
)
from buyer.services.x402_signer import KMSX402Signer
from x402.http.utils import (
    decode_payment_signature_header,
    encode_payment_signature_header,
)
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
def trace_store(tmp_path: Path) -> PaymentTraceStore:
    return PaymentTraceStore(tmp_path / "payment_traces.sqlite3")


@pytest.fixture
def make_client(
    signer: Mock,
    budget: TaskBudget,
    trace_store: PaymentTraceStore,
) -> Callable[
    [Callable[[httpx.Request], httpx.Response]],
    X402HttpClient,
]:
    def factory(
        handler: Callable[[httpx.Request], httpx.Response],
    ) -> X402HttpClient:
        return X402HttpClient(
            policy=PaymentPolicy(
                SELLER_URL,
                SELLER_ADDRESS,
            ),
            signer=signer,
            budget=budget,
            trace_store=trace_store,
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
    trace_store: PaymentTraceStore,
) -> None:
    budget = TaskBudget(0)

    client = X402HttpClient(
        policy=PaymentPolicy(
            SELLER_URL,
            SELLER_ADDRESS,
        ),
        signer=signer,
        budget=budget,
        trace_store=trace_store,
        transport=httpx.MockTransport(
            lambda _: payment_required_response(requirements())
        ),
    )

    try:
        with pytest.raises(InsufficientBudgetError):
            client.get(AGENDA_URL)

        signer.sign_typed_data.assert_not_called()

        assert budget.pending_units == 0
        assert trace_store.list_unresolved() == []

    finally:
        client.close()


def test_sequential_budget_enforcement(
    signer: Mock,
    trace_store: PaymentTraceStore,
) -> None:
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
        trace_store=trace_store,
        transport=httpx.MockTransport(handler),
    )

    client = X402HttpClient(
        policy=PaymentPolicy(
            SELLER_URL,
            SELLER_ADDRESS,
        ),
        signer=signer,
        budget=budget,
        trace_store=trace_store,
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


@pytest.mark.parametrize(
    "raw",
    [
        '{"x402Version":2,"x402Version":1}',
        '{"amount":"10000","amount":"30000"}',
        '{"value":NaN}',
        '{"value":Infinity}',
        '{"value":1e9999}',
        '{"accepts":[{"amount":"10000","amount":"30000"}]}',
    ],
)
def test_ambiguous_payment_headers_are_rejected(
    raw: str,
) -> None:
    header = base64.b64encode(raw.encode("utf-8")).decode("ascii")

    with pytest.raises(PaymentProtocolError):
        decode_raw_header(header)


@pytest.mark.parametrize(
    "raw",
    [
        '{"data":[],"data":[{"id":"unexpected"}]}',
        '{"data":{"value":NaN}}',
        '{"data":{"value":Infinity}}',
        '{"data":{"value":1e9999}}',
    ],
)
def test_ambiguous_response_json_is_rejected(
    raw: str,
) -> None:
    response = httpx.Response(
        200,
        content=raw.encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )

    with pytest.raises(PaymentProtocolError):
        read_json_response(response)


def test_duplicate_payment_requirements_never_sign(
    make_client: Any,
    signer: Mock,
    budget: TaskBudget,
) -> None:
    requests: list[httpx.Request] = []

    raw = json.dumps(requirements())

    raw = raw.replace(
        '"amount": "10000"',
        '"amount": "30000", "amount": "10000"',
        1,
    )

    header = base64.b64encode(raw.encode("utf-8")).decode("ascii")

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)

        assert "PAYMENT-SIGNATURE" not in request.headers

        return httpx.Response(
            402,
            headers={"PAYMENT-REQUIRED": header},
        )

    client = make_client(handler)

    try:
        with pytest.raises(PaymentProtocolError):
            client.get(AGENDA_URL)

        signer.sign_typed_data.assert_not_called()

        assert len(requests) == 1
        assert budget.pending_units == 0
        assert budget.confirmed_units == 0
        assert budget.available_units == 50_000

    finally:
        client.close()


def test_duplicate_settlement_keeps_payment_pending(
    make_client: Any,
    signer: Mock,
    budget: TaskBudget,
) -> None:
    requests: list[httpx.Request] = []

    raw = json.dumps(settlement())

    raw = raw.replace(
        '"success": true',
        '"success": false, "success": true',
        1,
    )

    header = base64.b64encode(raw.encode("utf-8")).decode("ascii")

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)

        if len(requests) == 1:
            return payment_required_response(requirements())

        assert "PAYMENT-SIGNATURE" in request.headers

        return httpx.Response(
            200,
            headers={"PAYMENT-RESPONSE": header},
            json={"data": []},
        )

    client = make_client(handler)

    try:
        with pytest.raises(PaymentPendingError):
            client.get(AGENDA_URL)

        signer.sign_typed_data.assert_called_once()

        assert len(requests) == 2
        assert budget.pending_units == 10_000
        assert budget.confirmed_units == 0
        assert budget.available_units == 40_000

    finally:
        client.close()


@pytest.mark.parametrize(
    "mutation",
    [
        "amount",
        "recipient",
        "sender",
        "nonce",
        "expiration",
        "signature",
        "network",
        "asset",
        "resource",
        "extension",
        "version",
    ],
)
def test_tampered_signed_payload_never_transmitted(
    make_client: Any,
    signer: Mock,
    budget: TaskBudget,
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
) -> None:
    handler = Mock(return_value=payment_required_response(requirements()))

    def tampered_encoder(payload: PaymentPayload) -> str:
        original = encode_payment_signature_header(payload)
        raw = decode_raw_header(original)

        authorization = raw["payload"]["authorization"]

        if mutation == "amount":
            authorization["value"] = "30000"

        elif mutation == "recipient":
            authorization["to"] = "0x" + "33" * 20

        elif mutation == "sender":
            authorization["from"] = "0x" + "33" * 20

        elif mutation == "nonce":
            authorization["nonce"] = "0x" + "ff" * 32

        elif mutation == "expiration":
            authorization["validBefore"] = "9999999999"

        elif mutation == "signature":
            raw["payload"]["signature"] = "0x" + "ff" * 65

        elif mutation == "network":
            raw["accepted"]["network"] = "eip155:8453"

        elif mutation == "asset":
            raw["accepted"]["asset"] = "0x" + "33" * 20

        elif mutation == "resource":
            raw["resource"]["url"] = "https://untrusted.example"

        elif mutation == "extension":
            raw["extensions"] = {"unexpected": {}}

        else:
            raw["x402Version"] = 1

        return encode_header(raw)

    monkeypatch.setattr(
        "buyer.services.x402_client.encode_payment_signature_header",
        tampered_encoder,
    )

    client = make_client(handler)

    try:
        with pytest.raises(PaymentPayloadValidationError):
            client.get(AGENDA_URL)

        signer.sign_typed_data.assert_called_once()

        handler.assert_called_once()

        assert budget.confirmed_units == 0
        assert budget.pending_units == 0
        assert budget.available_units == 50_000

    finally:
        client.close()


def test_trace_is_persisted_before_transmission(
    make_client: Any,
    trace_store: PaymentTraceStore,
    budget: TaskBudget,
) -> None:
    payment_ids: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "PAYMENT-SIGNATURE" not in request.headers:
            return payment_required_response(requirements())

        unresolved = trace_store.list_unresolved()

        assert len(unresolved) == 1

        trace = unresolved[0]

        assert trace.status == "SUBMITTED"
        assert trace.amount_units == 10_000
        assert trace.payer == BUYER_ADDRESS.lower()
        assert trace.recipient == SELLER_ADDRESS.lower()
        assert trace.resource_url == AGENDA_URL
        assert trace.transaction_hash is None
        assert budget.pending_units == 10_000

        raw = decode_raw_header(request.headers["PAYMENT-SIGNATURE"])

        authorization = raw["payload"]["authorization"]

        assert trace.nonce == authorization["nonce"].lower()
        assert trace.valid_before == int(authorization["validBefore"])

        payment_ids.append(trace.payment_id)

        return paid_response()

    client = make_client(handler)

    try:
        result = client.get(AGENDA_URL)

        assert len(payment_ids) == 1

        trace = trace_store.get(payment_ids[0])

        assert trace.status == "SETTLED"
        assert trace.transaction_hash == TRANSACTION
        assert trace.reported_amount_units == 10_000
        assert result.transaction == TRANSACTION
        assert budget.confirmed_units == 10_000
        assert budget.pending_units == 0
        assert trace_store.list_unresolved() == []

    finally:
        client.close()


def test_trace_creation_failure_prevents_transmission(
    make_client: Any,
    signer: Mock,
    budget: TaskBudget,
    trace_store: PaymentTraceStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler = Mock(return_value=payment_required_response(requirements()))

    monkeypatch.setattr(
        trace_store,
        "create_signed",
        Mock(side_effect=sqlite3.OperationalError("Database unavailable")),
    )

    client = make_client(handler)

    try:
        with pytest.raises(sqlite3.OperationalError):
            client.get(AGENDA_URL)

        handler.assert_called_once()
        signer.sign_typed_data.assert_called_once()

        assert budget.pending_units == 0
        assert budget.confirmed_units == 0
        assert budget.available_units == 50_000
        assert trace_store.list_unresolved() == []

    finally:
        client.close()


def test_submission_persistence_failure_prevents_transmission(
    make_client: Any,
    signer: Mock,
    budget: TaskBudget,
    trace_store: PaymentTraceStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler = Mock(return_value=payment_required_response(requirements()))

    monkeypatch.setattr(
        trace_store,
        "mark_submitted",
        Mock(side_effect=sqlite3.OperationalError("Database unavailable")),
    )

    cancel_spy = Mock(wraps=trace_store.mark_cancelled)

    monkeypatch.setattr(
        trace_store,
        "mark_cancelled",
        cancel_spy,
    )

    client = make_client(handler)

    try:
        with pytest.raises(sqlite3.OperationalError):
            client.get(AGENDA_URL)

        handler.assert_called_once()
        signer.sign_typed_data.assert_called_once()
        cancel_spy.assert_called_once()

        payment_id = cancel_spy.call_args.args[0]

        assert trace_store.get(payment_id).status == "CANCELLED"
        assert trace_store.list_unresolved() == []
        assert budget.pending_units == 0
        assert budget.confirmed_units == 0

        with pytest.raises(UnresolvedPaymentError):
            client.get(AGENDA_URL)

        signer.sign_typed_data.assert_called_once()

    finally:
        client.close()


def test_submission_commit_then_error_never_transmits(
    make_client: Any,
    signer: Mock,
    budget: TaskBudget,
    trace_store: PaymentTraceStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = trace_store.mark_submitted

    def commit_then_fail(payment_id: str) -> None:
        original(payment_id)

        raise sqlite3.OperationalError("Failure after submission commit")

    monkeypatch.setattr(
        trace_store,
        "mark_submitted",
        commit_then_fail,
    )

    handler = Mock(return_value=payment_required_response(requirements()))

    client = make_client(handler)

    try:
        with pytest.raises(sqlite3.OperationalError):
            client.get(AGENDA_URL)

        handler.assert_called_once()
        signer.sign_typed_data.assert_called_once()

        unresolved = trace_store.list_unresolved()

        assert len(unresolved) == 1
        assert unresolved[0].status == "SUBMITTED"

        # The HTTP request was never transmitted.
        assert budget.pending_units == 0
        assert budget.confirmed_units == 0

        with pytest.raises(UnresolvedPaymentError):
            client.get(AGENDA_URL)

        signer.sign_typed_data.assert_called_once()

    finally:
        client.close()


def test_timeout_persists_pending_trace(
    make_client: Any,
    trace_store: PaymentTraceStore,
    budget: TaskBudget,
    signer: Mock,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "PAYMENT-SIGNATURE" in request.headers:
            raise httpx.ReadTimeout("Settlement timed out")

        return payment_required_response(requirements())

    client = make_client(handler)

    try:
        with pytest.raises(PaymentPendingError):
            client.get(AGENDA_URL)

        unresolved = trace_store.list_unresolved()

        assert len(unresolved) == 1
        assert unresolved[0].status == "PENDING"
        assert unresolved[0].amount_units == 10_000
        assert unresolved[0].transaction_hash is None

        assert budget.pending_units == 10_000
        assert budget.confirmed_units == 0
        assert budget.available_units == 40_000

        with pytest.raises(UnresolvedPaymentError):
            client.get(AGENDA_URL)

        signer.sign_typed_data.assert_called_once()

    finally:
        client.close()


def test_pending_persistence_failure_preserves_submitted(
    make_client: Any,
    trace_store: PaymentTraceStore,
    budget: TaskBudget,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        trace_store,
        "mark_pending",
        Mock(side_effect=sqlite3.OperationalError("Database unavailable")),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if "PAYMENT-SIGNATURE" in request.headers:
            raise httpx.ReadTimeout("Settlement timed out")

        return payment_required_response(requirements())

    client = make_client(handler)

    try:
        with pytest.raises(PaymentPendingError):
            client.get(AGENDA_URL)

        unresolved = trace_store.list_unresolved()

        assert len(unresolved) == 1
        assert unresolved[0].status == "SUBMITTED"

        assert budget.pending_units == 10_000
        assert budget.confirmed_units == 0

    finally:
        client.close()


def test_settlement_persistence_failure_preserves_reservation(
    make_client: Any,
    trace_store: PaymentTraceStore,
    budget: TaskBudget,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        trace_store,
        "mark_settled",
        Mock(side_effect=sqlite3.OperationalError("Database unavailable")),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if "PAYMENT-SIGNATURE" in request.headers:
            return paid_response()

        return payment_required_response(requirements())

    client = make_client(handler)

    try:
        with pytest.raises(PaymentPendingError):
            client.get(AGENDA_URL)

        unresolved = trace_store.list_unresolved()

        assert len(unresolved) == 1
        assert unresolved[0].status == "PENDING"
        assert budget.pending_units == 10_000
        assert budget.confirmed_units == 0

    finally:
        client.close()


def test_unresolved_payment_blocks_restarted_client(
    tmp_path: Path,
    signer: Mock,
) -> None:
    database_path = tmp_path / "restart.sqlite3"

    def timeout_handler(
        request: httpx.Request,
    ) -> httpx.Response:
        if "PAYMENT-SIGNATURE" in request.headers:
            raise httpx.ReadTimeout("Settlement timed out")

        return payment_required_response(requirements())

    first_client = X402HttpClient(
        policy=PaymentPolicy(SELLER_URL, SELLER_ADDRESS),
        signer=signer,
        budget=TaskBudget(50_000),
        trace_store=PaymentTraceStore(database_path),
        transport=httpx.MockTransport(timeout_handler),
    )

    try:
        with pytest.raises(PaymentPendingError):
            first_client.get(AGENDA_URL)

    finally:
        first_client.close()

    signer.reset_mock()

    reopened_store = PaymentTraceStore(database_path)

    new_budget = TaskBudget(50_000)

    handler = Mock(return_value=payment_required_response(requirements()))

    restarted_client = X402HttpClient(
        policy=PaymentPolicy(SELLER_URL, SELLER_ADDRESS),
        signer=signer,
        budget=new_budget,
        trace_store=reopened_store,
        transport=httpx.MockTransport(handler),
    )

    try:
        with pytest.raises(UnresolvedPaymentError):
            restarted_client.get(AGENDA_URL)

        handler.assert_called_once()
        signer.sign_typed_data.assert_not_called()

        assert new_budget.pending_units == 0
        assert new_budget.confirmed_units == 0

        unresolved = reopened_store.list_unresolved()

        assert len(unresolved) == 1
        assert unresolved[0].status == "PENDING"

    finally:
        restarted_client.close()


def test_free_services_remain_available_with_pending_payment(
    make_client: Any,
    signer: Mock,
    trace_store: PaymentTraceStore,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/atracoes":
            return httpx.Response(
                200,
                json={"data": []},
            )

        if "PAYMENT-SIGNATURE" in request.headers:
            raise httpx.ReadTimeout("Settlement timed out")

        return payment_required_response(requirements())

    client = make_client(handler)

    try:
        with pytest.raises(PaymentPendingError):
            client.get(AGENDA_URL)

        result = client.get(f"{SELLER_URL}/atracoes")

        assert result.paid_units == 0
        assert result.transaction is None
        assert result.data == {"data": []}
        assert len(trace_store.list_unresolved()) == 1

        signer.sign_typed_data.assert_called_once()

    finally:
        client.close()


def test_duplicate_settlement_transaction_is_not_confirmed(
    make_client: Any,
    budget: TaskBudget,
    trace_store: PaymentTraceStore,
    signer: Mock,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "PAYMENT-SIGNATURE" in request.headers:
            return paid_response()

        return payment_required_response(requirements())

    client = make_client(handler)

    try:
        first_result = client.get(AGENDA_URL)

        assert first_result.transaction == TRANSACTION
        assert budget.confirmed_units == 10_000

        with pytest.raises(PaymentPendingError):
            client.get(AGENDA_URL)

        assert budget.confirmed_units == 10_000
        assert budget.pending_units == 10_000

        unresolved = trace_store.list_unresolved()

        assert len(unresolved) == 1
        assert unresolved[0].status == "PENDING"

        assert signer.sign_typed_data.call_count == 2

    finally:
        client.close()


def test_budget_confirmation_failure_blocks_client(
    make_client: Any,
    budget: TaskBudget,
    trace_store: PaymentTraceStore,
    signer: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payment_ids: list[str] = []

    monkeypatch.setattr(
        budget,
        "confirm",
        Mock(side_effect=RuntimeError("Budget confirmation failed")),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if "PAYMENT-SIGNATURE" in request.headers:
            unresolved = trace_store.list_unresolved()

            assert len(unresolved) == 1

            payment_ids.append(unresolved[0].payment_id)

            return paid_response()

        return payment_required_response(requirements())

    client = make_client(handler)

    try:
        with pytest.raises(PaymentPendingError):
            client.get(AGENDA_URL)

        assert len(payment_ids) == 1

        trace = trace_store.get(payment_ids[0])

        assert trace.status == "SETTLED"
        assert trace.transaction_hash == TRANSACTION
        assert budget.pending_units == 10_000
        assert budget.confirmed_units == 0

        with pytest.raises(UnresolvedPaymentError):
            client.get(AGENDA_URL)

        signer.sign_typed_data.assert_called_once()

    finally:
        client.close()


def test_concurrent_clients_block_second_payment_after_timeout(
    signer: Mock,
    trace_store: PaymentTraceStore,
) -> None:
    first_submitted = Event()
    second_requested = Event()
    release_first = Event()

    first_budget = TaskBudget(50_000)
    second_budget = TaskBudget(50_000)

    def first_handler(
        request: httpx.Request,
    ) -> httpx.Response:
        if "PAYMENT-SIGNATURE" in request.headers:
            first_submitted.set()

            if not release_first.wait(timeout=10):
                raise RuntimeError("Test synchronization failed")

            raise httpx.ReadTimeout("Settlement timed out")

        return payment_required_response(requirements())

    def second_handler(
        request: httpx.Request,
    ) -> httpx.Response:
        assert "PAYMENT-SIGNATURE" not in request.headers

        second_requested.set()

        return payment_required_response(requirements())

    first_client = X402HttpClient(
        policy=PaymentPolicy(SELLER_URL, SELLER_ADDRESS),
        signer=signer,
        budget=first_budget,
        trace_store=trace_store,
        transport=httpx.MockTransport(first_handler),
    )

    second_client = X402HttpClient(
        policy=PaymentPolicy(SELLER_URL, SELLER_ADDRESS),
        signer=signer,
        budget=second_budget,
        trace_store=trace_store,
        transport=httpx.MockTransport(second_handler),
    )

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            first_future = executor.submit(
                first_client.get,
                AGENDA_URL,
            )

            try:
                assert first_submitted.wait(timeout=10)

                second_future = executor.submit(
                    second_client.get,
                    AGENDA_URL,
                )

                assert second_requested.wait(timeout=10)

                assert signer.sign_typed_data.call_count == 1

            finally:
                release_first.set()

            with pytest.raises(PaymentPendingError):
                first_future.result(timeout=10)

            with pytest.raises(UnresolvedPaymentError):
                second_future.result(timeout=10)

        signer.sign_typed_data.assert_called_once()

        assert first_budget.pending_units == 10_000
        assert second_budget.pending_units == 0
        assert second_budget.confirmed_units == 0

        unresolved = trace_store.list_unresolved()

        assert len(unresolved) == 1
        assert unresolved[0].status == "PENDING"

    finally:
        first_client.close()
        second_client.close()


def test_financial_guard_released_after_success(
    make_client: Any,
    trace_store: PaymentTraceStore,
    budget: TaskBudget,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "PAYMENT-SIGNATURE" in request.headers:
            return paid_response()

        return payment_required_response(requirements())

    client = make_client(handler)

    try:
        assert trace_store.payments_blocked() is False

        result = client.get(AGENDA_URL)

        assert result.transaction == TRANSACTION
        assert result.paid_units == 10_000
        assert budget.confirmed_units == 10_000
        assert budget.pending_units == 0

        assert trace_store.payments_blocked() is False
        assert trace_store.list_unresolved() == []

    finally:
        client.close()


def test_signed_commit_then_error_never_transmits(
    make_client: Any,
    signer: Mock,
    budget: TaskBudget,
    trace_store: PaymentTraceStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = trace_store.create_signed

    def commit_then_fail(**kwargs: Any) -> None:
        original(**kwargs)

        raise sqlite3.OperationalError("Failure after signed commit")

    monkeypatch.setattr(
        trace_store,
        "create_signed",
        commit_then_fail,
    )

    handler = Mock(return_value=payment_required_response(requirements()))

    client = make_client(handler)

    try:
        with pytest.raises(sqlite3.OperationalError):
            client.get(AGENDA_URL)

        handler.assert_called_once()
        signer.sign_typed_data.assert_called_once()

        unresolved = trace_store.list_unresolved()

        assert len(unresolved) == 1
        assert unresolved[0].status == "SIGNED"

        assert budget.confirmed_units == 0
        assert budget.pending_units == 0
        assert budget.available_units == 50_000

        with pytest.raises(UnresolvedPaymentError):
            client.get(AGENDA_URL)

        signer.sign_typed_data.assert_called_once()

    finally:
        client.close()


def test_settlement_commit_then_error_preserves_guard(
    make_client: Any,
    signer: Mock,
    budget: TaskBudget,
    trace_store: PaymentTraceStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = trace_store.mark_settled
    payment_ids: list[str] = []

    def commit_then_fail(
        payment_id: str,
        receipt: Any,
    ) -> None:
        original(payment_id, receipt)

        payment_ids.append(payment_id)

        raise sqlite3.OperationalError("Failure after settlement commit")

    monkeypatch.setattr(
        trace_store,
        "mark_settled",
        commit_then_fail,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if "PAYMENT-SIGNATURE" in request.headers:
            return paid_response()

        return payment_required_response(requirements())

    client = make_client(handler)

    try:
        with pytest.raises(PaymentPendingError):
            client.get(AGENDA_URL)

        assert len(payment_ids) == 1

        trace = trace_store.get(payment_ids[0])

        assert trace.status == "SETTLED"
        assert trace.transaction_hash == TRANSACTION

        assert trace_store.list_unresolved() == []
        assert trace_store.payments_blocked() is True

        assert budget.pending_units == 10_000
        assert budget.confirmed_units == 0

        with pytest.raises(UnresolvedPaymentError):
            client.get(AGENDA_URL)

        signer.sign_typed_data.assert_called_once()

    finally:
        client.close()


@pytest.mark.parametrize(
    "failure",
    [
        "budget_confirmation",
        "service_delivery",
        "invalid_json",
        "guard_release",
    ],
)
def test_financial_guard_blocks_reopened_client(
    tmp_path: Path,
    signer: Mock,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    database_path = tmp_path / "financial_guard.sqlite3"

    store = PaymentTraceStore(database_path)
    budget = TaskBudget(50_000)

    if failure == "budget_confirmation":
        monkeypatch.setattr(
            budget,
            "confirm",
            Mock(side_effect=RuntimeError("Budget confirmation failed")),
        )

    if failure == "guard_release":
        monkeypatch.setattr(
            store,
            "unblock_payments",
            Mock(side_effect=sqlite3.OperationalError("Guard release failed")),
        )

    def handler(request: httpx.Request) -> httpx.Response:
        if "PAYMENT-SIGNATURE" not in request.headers:
            return payment_required_response(requirements())

        if failure == "service_delivery":
            return paid_response(status=500)

        if failure == "invalid_json":
            return httpx.Response(
                200,
                headers={
                    "Content-Type": "application/json",
                    "PAYMENT-RESPONSE": encode_header(settlement()),
                },
                content=b"invalid JSON",
            )

        return paid_response()

    first_client = X402HttpClient(
        policy=PaymentPolicy(SELLER_URL, SELLER_ADDRESS),
        signer=signer,
        budget=budget,
        trace_store=store,
        transport=httpx.MockTransport(handler),
    )

    try:
        with pytest.raises((PaymentPendingError, PaymentProtocolError)):
            first_client.get(AGENDA_URL)

        assert store.payments_blocked() is True
        assert store.list_unresolved() == []

        signer.sign_typed_data.assert_called_once()

        if failure == "budget_confirmation":
            assert budget.pending_units == 10_000
            assert budget.confirmed_units == 0
        else:
            assert budget.pending_units == 0
            assert budget.confirmed_units == 10_000

    finally:
        first_client.close()

    signer.reset_mock()

    reopened_store = PaymentTraceStore(database_path)
    new_budget = TaskBudget(50_000)

    assert reopened_store.payments_blocked() is True

    def reopened_handler(
        request: httpx.Request,
    ) -> httpx.Response:
        assert "PAYMENT-SIGNATURE" not in request.headers

        if request.url.path == "/atracoes":
            return httpx.Response(
                200,
                json={"data": []},
            )

        return payment_required_response(requirements())

    second_client = X402HttpClient(
        policy=PaymentPolicy(SELLER_URL, SELLER_ADDRESS),
        signer=signer,
        budget=new_budget,
        trace_store=reopened_store,
        transport=httpx.MockTransport(reopened_handler),
    )

    try:
        with pytest.raises(UnresolvedPaymentError):
            second_client.get(AGENDA_URL)

        signer.sign_typed_data.assert_not_called()

        assert new_budget.confirmed_units == 0
        assert new_budget.pending_units == 0

        free_result = second_client.get(f"{SELLER_URL}/atracoes")

        assert free_result.paid_units == 0
        assert free_result.transaction is None
        assert free_result.data == {"data": []}

        signer.sign_typed_data.assert_not_called()

    finally:
        second_client.close()


def test_concurrent_clients_respect_shared_budget(
    signer: Mock,
    trace_store: PaymentTraceStore,
) -> None:
    shared_budget = TaskBudget(10_000)

    def handler(request: httpx.Request) -> httpx.Response:
        if "PAYMENT-SIGNATURE" in request.headers:
            return paid_response()

        return payment_required_response(requirements())

    first_client = X402HttpClient(
        policy=PaymentPolicy(SELLER_URL, SELLER_ADDRESS),
        signer=signer,
        budget=shared_budget,
        trace_store=trace_store,
        transport=httpx.MockTransport(handler),
    )

    second_client = X402HttpClient(
        policy=PaymentPolicy(SELLER_URL, SELLER_ADDRESS),
        signer=signer,
        budget=shared_budget,
        trace_store=trace_store,
        transport=httpx.MockTransport(handler),
    )

    def execute(client: X402HttpClient) -> str:
        try:
            result = client.get(AGENDA_URL)

            assert result.paid_units == 10_000

            return "paid"

        except InsufficientBudgetError:
            return "blocked"

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(execute, first_client)
            second = executor.submit(execute, second_client)

            results = [
                first.result(timeout=10),
                second.result(timeout=10),
            ]

        assert sorted(results) == ["blocked", "paid"]

        signer.sign_typed_data.assert_called_once()

        assert shared_budget.confirmed_units == 10_000
        assert shared_budget.pending_units == 0
        assert shared_budget.available_units == 0

        assert trace_store.payments_blocked() is False
        assert trace_store.list_unresolved() == []

    finally:
        first_client.close()
        second_client.close()


def test_guard_release_commit_then_error_blocks_client(
    make_client: Any,
    signer: Mock,
    budget: TaskBudget,
    trace_store: PaymentTraceStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = trace_store.unblock_payments
    payment_ids: list[str] = []

    def commit_then_fail(payment_id: str) -> None:
        original(payment_id)

        payment_ids.append(payment_id)

        raise sqlite3.OperationalError("Failure after financial guard release")

    monkeypatch.setattr(
        trace_store,
        "unblock_payments",
        commit_then_fail,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if "PAYMENT-SIGNATURE" in request.headers:
            return paid_response()

        return payment_required_response(requirements())

    mock_handler = Mock(side_effect=handler)
    client = make_client(mock_handler)

    try:
        with pytest.raises(
            PaymentPendingError,
            match="financial guard release",
        ):
            client.get(AGENDA_URL)

        assert len(payment_ids) == 1

        trace = trace_store.get(payment_ids[0])

        assert trace.status == "SETTLED"
        assert trace.transaction_hash == TRANSACTION

        assert trace_store.payments_blocked() is False
        assert trace_store.list_unresolved() == []

        assert budget.confirmed_units == 10_000
        assert budget.pending_units == 0
        assert budget.available_units == 40_000

        assert mock_handler.call_count == 2
        signer.sign_typed_data.assert_called_once()

        with pytest.raises(UnresolvedPaymentError):
            client.get(AGENDA_URL)

        assert mock_handler.call_count == 3
        signer.sign_typed_data.assert_called_once()

        assert budget.confirmed_units == 10_000
        assert budget.pending_units == 0

    finally:
        client.close()


def test_concurrent_successful_payments_share_budget(
    signer: Mock,
    trace_store: PaymentTraceStore,
) -> None:
    shared_budget = TaskBudget(20_000)

    first_transaction = "0x" + "ab" * 32
    second_transaction = "0x" + "cd" * 32

    payment_ids: list[str] = []

    def first_handler(
        request: httpx.Request,
    ) -> httpx.Response:
        if "PAYMENT-SIGNATURE" in request.headers:
            unresolved = trace_store.list_unresolved()

            assert len(unresolved) == 1

            payment_ids.append(unresolved[0].payment_id)

            raw = settlement()
            raw["transaction"] = first_transaction

            return paid_response(raw)

        return payment_required_response(requirements())

    def second_handler(
        request: httpx.Request,
    ) -> httpx.Response:
        if "PAYMENT-SIGNATURE" in request.headers:
            unresolved = trace_store.list_unresolved()

            assert len(unresolved) == 1

            payment_ids.append(unresolved[0].payment_id)

            raw = settlement()
            raw["transaction"] = second_transaction

            return paid_response(raw)

        return payment_required_response(requirements())

    first_client = X402HttpClient(
        policy=PaymentPolicy(SELLER_URL, SELLER_ADDRESS),
        signer=signer,
        budget=shared_budget,
        trace_store=trace_store,
        transport=httpx.MockTransport(first_handler),
    )

    second_client = X402HttpClient(
        policy=PaymentPolicy(SELLER_URL, SELLER_ADDRESS),
        signer=signer,
        budget=shared_budget,
        trace_store=trace_store,
        transport=httpx.MockTransport(second_handler),
    )

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(
                first_client.get,
                AGENDA_URL,
            )

            second = executor.submit(
                second_client.get,
                AGENDA_URL,
            )

            first_result = first.result(timeout=10)
            second_result = second.result(timeout=10)

        assert first_result.paid_units == 10_000
        assert second_result.paid_units == 10_000

        assert first_result.transaction == first_transaction
        assert second_result.transaction == second_transaction

        assert signer.sign_typed_data.call_count == 2

        assert shared_budget.confirmed_units == 20_000
        assert shared_budget.pending_units == 0
        assert shared_budget.available_units == 0

        assert len(payment_ids) == 2
        assert len(set(payment_ids)) == 2

        traces = [trace_store.get(payment_id) for payment_id in payment_ids]

        assert all(trace.status == "SETTLED" for trace in traces)

        assert len({trace.nonce for trace in traces}) == 2

        assert {trace.transaction_hash for trace in traces} == {
            first_transaction,
            second_transaction,
        }

        assert trace_store.payments_blocked() is False
        assert trace_store.list_unresolved() == []

    finally:
        first_client.close()
        second_client.close()
