"""Security tests for serialized x402 payment payloads."""

import time
from typing import Any

import pytest
from buyer.services.payment_payload_validator import (
    PaymentPayloadValidationError,
    validate_payment_payload,
)
from buyer.services.payment_validator import (
    USDC_ADDRESS,
    PaymentValidationError,
)
from buyer.services.signing_policy import SignedAuthorization

BUYER = "0x" + "11" * 20
SELLER = "0x" + "22" * 20
OTHER = "0x" + "33" * 20

RESOURCE = {
    "url": "http://localhost:3001/agenda/cotacoes",
    "mimeType": "application/json",
}

REQUIREMENTS: dict[str, Any] = {
    "scheme": "exact",
    "network": "eip155:84532",
    "asset": USDC_ADDRESS,
    "amount": "10000",
    "payTo": SELLER,
    "maxTimeoutSeconds": 300,
    "extra": {
        "name": "USDC",
        "version": "2",
    },
}


@pytest.fixture
def signed() -> SignedAuthorization:
    return SignedAuthorization(
        sender=BUYER,
        recipient=SELLER,
        amount_units=10_000,
        valid_after=0,
        valid_before=int(time.time()) + 240,
        nonce=b"\x22" * 32,
        signature=b"\x11" * 64 + b"\x1b",
    )


@pytest.fixture
def raw(signed: SignedAuthorization) -> dict[str, Any]:
    return {
        "x402Version": 2,
        "resource": dict(RESOURCE),
        "accepted": {
            **REQUIREMENTS,
            "extra": dict(REQUIREMENTS["extra"]),
        },
        "payload": {
            "authorization": {
                "from": signed.sender,
                "to": signed.recipient,
                "value": str(signed.amount_units),
                "validAfter": str(signed.valid_after),
                "validBefore": str(signed.valid_before),
                "nonce": "0x" + signed.nonce.hex(),
            },
            "signature": "0x" + signed.signature.hex(),
        },
    }


def validate(
    raw: dict[str, Any],
    signed: SignedAuthorization,
) -> None:
    validate_payment_payload(
        raw,
        expected_resource=RESOURCE,
        expected_requirements=REQUIREMENTS,
        signed=signed,
    )


def test_valid_payload(
    raw: dict[str, Any],
    signed: SignedAuthorization,
) -> None:
    validate(raw, signed)


@pytest.mark.parametrize("extensions", [None, {}])
def test_empty_extensions(
    raw: dict[str, Any],
    signed: SignedAuthorization,
    extensions: Any,
) -> None:
    raw["extensions"] = extensions
    validate(raw, signed)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("x402Version", 1),
        ("x402Version", "2"),
        ("x402Version", 2.0),
        ("x402Version", True),
        ("resource", None),
        ("resource", {}),
        ("resource", {"url": "https://untrusted.example"}),
        ("accepted", None),
        ("accepted", []),
        ("payload", None),
        ("payload", []),
        ("extensions", {"unknown": {}}),
        ("extensions", []),
        ("extensions", False),
        ("unexpected", True),
    ],
)
def test_invalid_top_level_fields(
    raw: dict[str, Any],
    signed: SignedAuthorization,
    field: str,
    value: Any,
) -> None:
    raw[field] = value

    with pytest.raises(PaymentPayloadValidationError):
        validate(raw, signed)


@pytest.mark.parametrize(
    "field",
    ["x402Version", "resource", "accepted", "payload"],
)
def test_missing_top_level_fields(
    raw: dict[str, Any],
    signed: SignedAuthorization,
    field: str,
) -> None:
    del raw[field]

    with pytest.raises(PaymentPayloadValidationError):
        validate(raw, signed)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("scheme", "upto"),
        ("network", "eip155:8453"),
        ("asset", OTHER),
        ("amount", "30000"),
        ("amount", 10000),
        ("payTo", OTHER),
        ("maxTimeoutSeconds", 3600),
        ("maxTimeoutSeconds", 300.0),
        ("maxTimeoutSeconds", "300"),
        ("extra", {"name": "Fake USDC"}),
        ("extra", {"assetTransferMethod": "permit2"}),
        ("unexpected", True),
    ],
)
def test_tampered_accepted_requirements(
    raw: dict[str, Any],
    signed: SignedAuthorization,
    field: str,
    value: Any,
) -> None:
    raw["accepted"][field] = value

    with pytest.raises(PaymentPayloadValidationError):
        validate(raw, signed)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("from", OTHER),
        ("from", None),
        ("from", "invalid"),
        ("to", OTHER),
        ("to", "0x" + "00" * 20),
        ("to", None),
        ("value", "30000"),
        ("value", "010000"),
        ("value", 10000),
        ("value", True),
        ("validAfter", "1"),
        ("validAfter", 0),
        ("validBefore", "9999999999"),
        ("validBefore", None),
        ("nonce", "0x" + "33" * 32),
        ("nonce", "0x" + "22" * 31),
        ("nonce", None),
        ("unexpected", True),
    ],
)
def test_tampered_authorization(
    raw: dict[str, Any],
    signed: SignedAuthorization,
    field: str,
    value: Any,
) -> None:
    raw["payload"]["authorization"][field] = value

    with pytest.raises(PaymentValidationError):
        validate(raw, signed)


@pytest.mark.parametrize(
    "field",
    ["from", "to", "value", "validAfter", "validBefore", "nonce"],
)
def test_missing_authorization_fields(
    raw: dict[str, Any],
    signed: SignedAuthorization,
    field: str,
) -> None:
    del raw["payload"]["authorization"][field]

    with pytest.raises(PaymentPayloadValidationError):
        validate(raw, signed)


@pytest.mark.parametrize(
    "signature",
    [
        None,
        "",
        "invalid",
        "0x" + "22" * 65,
        "0x" + "11" * 64 + "1c",
    ],
)
def test_tampered_signature(
    raw: dict[str, Any],
    signed: SignedAuthorization,
    signature: Any,
) -> None:
    raw["payload"]["signature"] = signature

    with pytest.raises(PaymentPayloadValidationError):
        validate(raw, signed)


@pytest.mark.parametrize(
    "mutation",
    ["missing_signature", "extra_field", "invalid_authorization"],
)
def test_invalid_inner_payload(
    raw: dict[str, Any],
    signed: SignedAuthorization,
    mutation: str,
) -> None:
    if mutation == "missing_signature":
        del raw["payload"]["signature"]
    elif mutation == "extra_field":
        raw["payload"]["permit2Authorization"] = {}
    else:
        raw["payload"]["authorization"] = []

    with pytest.raises(PaymentPayloadValidationError):
        validate(raw, signed)


def test_expired_signed_authorization(
    raw: dict[str, Any],
    signed: SignedAuthorization,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "buyer.services.payment_payload_validator.time.time",
        lambda: float(signed.valid_before),
    )

    with pytest.raises(
        PaymentPayloadValidationError,
        match="expired",
    ):
        validate(raw, signed)
