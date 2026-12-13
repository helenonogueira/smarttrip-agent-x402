"""Validate serialized x402 payloads against signed authorizations."""

import time
from typing import Any

from buyer.services.payment_validator import (
    X402_VERSION,
    PaymentValidationError,
)
from buyer.services.signing_policy import (
    SignedAuthorization,
    normalize_address,
)


class PaymentPayloadValidationError(PaymentValidationError):
    """Raised when a payload differs from the approved authorization."""


def _validate_address(
    value: Any,
    expected: str,
) -> None:
    if normalize_address(value) != normalize_address(expected):
        raise PaymentPayloadValidationError("Payload authorization address mismatch.")


def _validate_hex(
    value: Any,
    expected: bytes,
) -> None:
    if not isinstance(value, str):
        raise PaymentPayloadValidationError("Invalid payload hexadecimal field.")

    expected_hex = "0x" + expected.hex()

    if value.lower() != expected_hex:
        raise PaymentPayloadValidationError("Payload hexadecimal field mismatch.")


def _validate_decimal(
    value: Any,
    expected: int,
) -> None:
    if not isinstance(value, str) or value != str(expected):
        raise PaymentPayloadValidationError("Payload numeric field mismatch.")


def validate_payment_payload(
    raw: dict[str, Any],
    *,
    expected_resource: dict[str, Any],
    expected_requirements: dict[str, Any],
    signed: SignedAuthorization,
) -> None:
    """Reject any payload that differs from the approved payment."""

    required_fields = {
        "x402Version",
        "resource",
        "accepted",
        "payload",
    }

    allowed_fields = required_fields | {"extensions"}

    if not required_fields <= set(raw) <= allowed_fields:
        raise PaymentPayloadValidationError("Unexpected payment payload fields.")

    if type(raw.get("x402Version")) is not int or raw["x402Version"] != X402_VERSION:
        raise PaymentPayloadValidationError("Unsupported payment payload version.")

    if raw.get("resource") != expected_resource:
        raise PaymentPayloadValidationError("Payment payload resource mismatch.")

    accepted = raw.get("accepted")

    if not isinstance(accepted, dict):
        raise PaymentPayloadValidationError("Missing accepted payment requirements.")

    if type(accepted.get("maxTimeoutSeconds")) is not int:
        raise PaymentPayloadValidationError("Invalid accepted payment timeout.")

    if accepted != expected_requirements:
        raise PaymentPayloadValidationError("Accepted payment requirements mismatch.")

    if raw.get("extensions") not in (None, {}):
        raise PaymentPayloadValidationError("Unauthorized payment extensions.")

    payload = raw.get("payload")

    if not isinstance(payload, dict):
        raise PaymentPayloadValidationError("Invalid inner payment payload.")

    if set(payload) != {"authorization", "signature"}:
        raise PaymentPayloadValidationError("Unexpected inner payment payload fields.")

    authorization = payload.get("authorization")

    if not isinstance(authorization, dict):
        raise PaymentPayloadValidationError("Missing payment authorization.")

    expected_fields = {
        "from",
        "to",
        "value",
        "validAfter",
        "validBefore",
        "nonce",
    }

    if set(authorization) != expected_fields:
        raise PaymentPayloadValidationError("Unexpected payment authorization fields.")

    _validate_address(
        authorization["from"],
        signed.sender,
    )

    _validate_address(
        authorization["to"],
        signed.recipient,
    )

    _validate_decimal(
        authorization["value"],
        signed.amount_units,
    )

    _validate_decimal(
        authorization["validAfter"],
        signed.valid_after,
    )

    _validate_decimal(
        authorization["validBefore"],
        signed.valid_before,
    )

    _validate_hex(
        authorization["nonce"],
        signed.nonce,
    )

    _validate_hex(
        payload["signature"],
        signed.signature,
    )

    if int(time.time()) >= signed.valid_before:
        raise PaymentPayloadValidationError("Signed payment authorization has expired.")
