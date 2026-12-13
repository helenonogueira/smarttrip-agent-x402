"""Unit tests for the SmartTrip x402 payment security policy."""

from typing import Any

import pytest
from buyer.services.payment_validator import (
    USDC_ADDRESS,
    InsufficientBudgetError,
    PaymentPolicy,
    PaymentValidationError,
    validate_payment_requirements,
)
from x402.schemas.payments import PaymentRequired

SELLER_ADDRESS = "0x2222222222222222222222222222222222222222"
OTHER_ADDRESS = "0x3333333333333333333333333333333333333333"
SELLER_URL = "http://localhost:3001"

AGENDA_URL = (
    f"{SELLER_URL}/agenda/cotacoes"
    "?attractionId=passeio-de-barco"
    "&startDate=2026-12-20"
    "&endDate=2026-12-21"
)


@pytest.fixture
def policy() -> PaymentPolicy:
    return PaymentPolicy(
        seller_base_url=SELLER_URL,
        seller_address=SELLER_ADDRESS,
    )


@pytest.fixture
def payment_required() -> dict[str, Any]:
    return {
        "x402Version": 2,
        "resource": {
            "url": AGENDA_URL,
            "description": "Agenda consultation",
            "mimeType": "application/json",
        },
        "accepts": [
            {
                "scheme": "exact",
                "network": "eip155:84532",
                "asset": USDC_ADDRESS,
                "amount": "10000",
                "payTo": SELLER_ADDRESS,
                "maxTimeoutSeconds": 300,
                "extra": {
                    "name": "USDC",
                    "version": "2",
                },
            }
        ],
    }


def validate(
    raw: dict[str, Any],
    policy: PaymentPolicy,
    budget: int = 50_000,
    url: str = AGENDA_URL,
) -> PaymentRequired:
    return validate_payment_requirements(
        raw,
        policy=policy,
        requested_url=url,
        available_budget_units=budget,
    )


def test_accepts_valid_payment(
    payment_required: dict[str, Any],
    policy: PaymentPolicy,
) -> None:
    result = validate(payment_required, policy)

    assert isinstance(result, PaymentRequired)
    assert result.x402_version == 2
    assert len(result.accepts) == 1
    assert result.accepts[0].amount == "10000"
    assert result.accepts[0].pay_to == SELLER_ADDRESS
    assert result.accepts[0].network == "eip155:84532"
    assert result.accepts[0].extra["assetTransferMethod"] == "eip3009"


@pytest.mark.parametrize(
    ("path", "amount"),
    [
        ("/agenda/cotacoes", "10000"),
        ("/bilheteria/cotacoes", "30000"),
        ("/mobilidade/tempo-de-trajeto", "20000"),
    ],
)
def test_approved_service_prices(
    payment_required: dict[str, Any],
    policy: PaymentPolicy,
    path: str,
    amount: str,
) -> None:
    url = f"{SELLER_URL}{path}"
    payment_required["resource"]["url"] = url
    payment_required["accepts"][0]["amount"] = amount

    result = validate(payment_required, policy, url=url)

    assert result.accepts[0].amount == amount


@pytest.mark.parametrize("version", [1, 3, "2", True, None])
def test_rejects_invalid_version(
    payment_required: dict[str, Any],
    policy: PaymentPolicy,
    version: Any,
) -> None:
    payment_required["x402Version"] = version

    with pytest.raises(PaymentValidationError, match="version"):
        validate(payment_required, policy)


def test_rejects_missing_version(
    payment_required: dict[str, Any],
    policy: PaymentPolicy,
) -> None:
    del payment_required["x402Version"]

    with pytest.raises(PaymentValidationError, match="version"):
        validate(payment_required, policy)


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("scheme", "upto", "scheme"),
        ("scheme", "batch-settlement", "scheme"),
        ("network", "eip155:8453", "network"),
        ("network", "eip155:1", "network"),
        ("asset", OTHER_ADDRESS, "asset"),
        ("asset", "USDC", "asset"),
        ("asset", None, "asset"),
        ("payTo", OTHER_ADDRESS, "recipient"),
        ("payTo", "invalid", "recipient"),
        ("payTo", None, "recipient"),
        ("amount", "20000", "service price"),
        ("amount", "1", "service price"),
        ("amount", "0", "amount"),
        ("amount", "-10000", "amount"),
        ("amount", "0.01", "amount"),
        ("amount", "010000", "amount"),
        ("amount", "+10000", "amount"),
        ("amount", " 10000", "amount"),
        ("amount", "1e4", "amount"),
        ("amount", 10000, "amount"),
        ("amount", "9" * 79, "amount"),
        ("maxTimeoutSeconds", 0, "timeout"),
        ("maxTimeoutSeconds", -1, "timeout"),
        ("maxTimeoutSeconds", 301, "timeout"),
        ("maxTimeoutSeconds", 3600, "timeout"),
        ("maxTimeoutSeconds", "300", "timeout"),
        ("maxTimeoutSeconds", True, "timeout"),
    ],
)
def test_rejects_invalid_requirement(
    payment_required: dict[str, Any],
    policy: PaymentPolicy,
    field: str,
    value: Any,
    error: str,
) -> None:
    payment_required["accepts"][0][field] = value

    with pytest.raises(PaymentValidationError, match=error):
        validate(payment_required, policy)


@pytest.mark.parametrize(
    "extra",
    [
        None,
        [],
        {},
        {"name": "FakeUSDC", "version": "2"},
        {"name": "USDC", "version": "1"},
        {"name": "USDC", "version": 2},
        {
            "name": "USDC",
            "version": "2",
            "assetTransferMethod": "permit2",
        },
        {
            "name": "USDC",
            "version": "2",
            "assetTransferMethod": "unknown",
        },
        {
            "name": "USDC",
            "version": "2",
            "unexpected": True,
        },
    ],
)
def test_rejects_invalid_metadata(
    payment_required: dict[str, Any],
    policy: PaymentPolicy,
    extra: Any,
) -> None:
    payment_required["accepts"][0]["extra"] = extra

    with pytest.raises(PaymentValidationError):
        validate(payment_required, policy)


def test_accepts_explicit_eip3009(
    payment_required: dict[str, Any],
    policy: PaymentPolicy,
) -> None:
    payment_required["accepts"][0]["extra"]["assetTransferMethod"] = "eip3009"

    result = validate(payment_required, policy)

    assert result.accepts[0].extra["assetTransferMethod"] == "eip3009"


@pytest.mark.parametrize("accepts", [None, [], {}, ["invalid"]])
def test_rejects_invalid_accepts(
    payment_required: dict[str, Any],
    policy: PaymentPolicy,
    accepts: Any,
) -> None:
    payment_required["accepts"] = accepts

    with pytest.raises(PaymentValidationError):
        validate(payment_required, policy)


def test_rejects_multiple_requirements(
    payment_required: dict[str, Any],
    policy: PaymentPolicy,
) -> None:
    payment_required["accepts"].append(payment_required["accepts"][0].copy())

    with pytest.raises(PaymentValidationError, match="Exactly one"):
        validate(payment_required, policy)


@pytest.mark.parametrize("resource", [None, [], "invalid"])
def test_rejects_missing_resource(
    payment_required: dict[str, Any],
    policy: PaymentPolicy,
    resource: Any,
) -> None:
    payment_required["resource"] = resource

    with pytest.raises(PaymentValidationError, match="resource"):
        validate(payment_required, policy)


def test_rejects_resource_url_mismatch(
    payment_required: dict[str, Any],
    policy: PaymentPolicy,
) -> None:
    payment_required["resource"]["url"] = AGENDA_URL + "&unexpected=true"

    with pytest.raises(PaymentValidationError, match="does not match"):
        validate(payment_required, policy)


def test_rejects_invalid_mime_type(
    payment_required: dict[str, Any],
    policy: PaymentPolicy,
) -> None:
    payment_required["resource"]["mimeType"] = "text/html"

    with pytest.raises(PaymentValidationError, match="MIME"):
        validate(payment_required, policy)


@pytest.mark.parametrize(
    "url",
    [
        "https://untrusted.example/agenda/cotacoes",
        "http://localhost:3002/agenda/cotacoes",
        "http://localhost:3001/agenda/cotacoes#fragment",
        "http://user@localhost:3001/agenda/cotacoes",
    ],
)
def test_rejects_untrusted_origin(
    payment_required: dict[str, Any],
    policy: PaymentPolicy,
    url: str,
) -> None:
    payment_required["resource"]["url"] = url

    with pytest.raises(PaymentValidationError, match="origin"):
        validate(payment_required, policy, url=url)


@pytest.mark.parametrize(
    "path",
    ["/health", "/atracoes", "/ofertas", "/unknown", "/agenda/cotacoes/"],
)
def test_rejects_unapproved_paid_resource(
    payment_required: dict[str, Any],
    policy: PaymentPolicy,
    path: str,
) -> None:
    url = SELLER_URL + path
    payment_required["resource"]["url"] = url

    with pytest.raises(PaymentValidationError, match="approved paid service"):
        validate(payment_required, policy, url=url)


def test_rejects_extensions(
    payment_required: dict[str, Any],
    policy: PaymentPolicy,
) -> None:
    payment_required["extensions"] = {"gas-sponsoring": {}}

    with pytest.raises(PaymentValidationError, match="extensions"):
        validate(payment_required, policy)


@pytest.mark.parametrize("budget", [0, 1, 9_999])
def test_rejects_insufficient_budget(
    payment_required: dict[str, Any],
    policy: PaymentPolicy,
    budget: int,
) -> None:
    with pytest.raises(InsufficientBudgetError, match="Insufficient"):
        validate(payment_required, policy, budget=budget)


def test_accepts_exact_budget(
    payment_required: dict[str, Any],
    policy: PaymentPolicy,
) -> None:
    result = validate(payment_required, policy, budget=10_000)

    assert result.accepts[0].amount == "10000"


@pytest.mark.parametrize("budget", [-1, True, 0.05, "50000", None])
def test_rejects_invalid_budget(
    payment_required: dict[str, Any],
    policy: PaymentPolicy,
    budget: Any,
) -> None:
    with pytest.raises(PaymentValidationError, match="Invalid available budget"):
        validate(payment_required, policy, budget=budget)


@pytest.mark.parametrize(
    "address",
    [
        "",
        "invalid",
        "0x0000000000000000000000000000000000000000",
    ],
)
def test_rejects_invalid_policy_address(address: str) -> None:
    with pytest.raises(PaymentValidationError, match="Seller address"):
        PaymentPolicy(SELLER_URL, address)


@pytest.mark.parametrize(
    "url",
    [
        "",
        "ftp://localhost",
        "http://",
        "https://user:password@example.com",
        "https://example.com/path",
        "https://example.com?query=1",
        "https://example.com#fragment",
    ],
)
def test_rejects_invalid_policy_url(url: str) -> None:
    with pytest.raises(PaymentValidationError, match="Seller URL"):
        PaymentPolicy(url, SELLER_ADDRESS)


def test_requires_https_outside_localhost() -> None:
    with pytest.raises(PaymentValidationError, match="HTTPS"):
        PaymentPolicy("http://seller.example.com", SELLER_ADDRESS)


def test_accepts_https_policy() -> None:
    policy = PaymentPolicy("https://seller.example.com", SELLER_ADDRESS)

    assert policy.seller_base_url == "https://seller.example.com"


def test_accepts_case_insensitive_addresses(
    payment_required: dict[str, Any],
    policy: PaymentPolicy,
) -> None:
    payment_required["accepts"][0]["asset"] = USDC_ADDRESS.lower()

    result = validate(payment_required, policy)

    assert result.accepts[0].asset == USDC_ADDRESS


def test_removes_untrusted_fields(
    payment_required: dict[str, Any],
    policy: PaymentPolicy,
) -> None:
    payment_required["unexpected"] = "untrusted"
    payment_required["accepts"][0]["unexpected"] = "untrusted"
    payment_required["resource"]["description"] = "Untrusted instructions"

    result = validate(payment_required, policy)

    assert "unexpected" not in result.model_dump()
    assert "unexpected" not in result.accepts[0].model_dump()
    assert result.resource is not None
    assert result.resource.description is None
