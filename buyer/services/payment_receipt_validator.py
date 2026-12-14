"""Strict validation of x402 settlement receipts."""

import re
from dataclasses import dataclass
from typing import Any

from buyer.services.payment_validator import (
    ALLOWED_NETWORK,
    SERVICE_PRICES,
    PaymentValidationError,
)
from buyer.services.signing_policy import normalize_address


class PaymentReceiptValidationError(PaymentValidationError):
    """Raised when a settlement receipt cannot be trusted."""


@dataclass(frozen=True)
class PaymentReceipt:
    """Validated settlement reported by the payment provider."""

    network: str
    payer: str
    transaction: str
    reported_amount_units: int | None


def validate_payment_receipt(
    raw: dict[str, Any],
    *,
    expected_payer: str,
    expected_amount_units: int,
) -> PaymentReceipt:
    """Validate raw settlement fields without implicit coercion."""

    if (
        type(expected_amount_units) is not int
        or expected_amount_units not in SERVICE_PRICES.values()
    ):
        raise PaymentReceiptValidationError("Invalid expected payment amount.")

    if raw.get("success") is not True:
        raise PaymentReceiptValidationError("Settlement not confirmed.")

    network = raw.get("network")

    if not isinstance(network, str) or network != ALLOWED_NETWORK:
        raise PaymentReceiptValidationError("Unexpected settlement network.")

    try:
        payer = normalize_address(raw.get("payer"))
        approved_payer = normalize_address(expected_payer)
    except PaymentValidationError as exc:
        raise PaymentReceiptValidationError("Invalid settlement payer.") from exc

    if payer != approved_payer:
        raise PaymentReceiptValidationError("Unexpected settlement payer.")

    transaction = raw.get("transaction")

    if (
        not isinstance(transaction, str)
        or re.fullmatch(
            r"0x[0-9a-fA-F]{64}",
            transaction,
        )
        is None
    ):
        raise PaymentReceiptValidationError("Invalid settlement transaction hash.")

    if int(transaction, 16) == 0:
        raise PaymentReceiptValidationError("Zero settlement transaction hash.")

    reported_amount_units: int | None = None

    if "amount" in raw:
        amount = raw["amount"]

        if not isinstance(amount, str) or amount != str(expected_amount_units):
            raise PaymentReceiptValidationError("Unexpected settlement amount.")

        reported_amount_units = expected_amount_units

    for field in ("errorReason", "errorMessage"):
        if raw.get(field) not in (None, ""):
            raise PaymentReceiptValidationError("Successful receipt contains an error.")

    for field in ("extensions", "extensionResponses"):
        if raw.get(field) not in (None, {}):
            raise PaymentReceiptValidationError("Unauthorized settlement extensions.")

    return PaymentReceipt(
        network=network,
        payer=payer,
        transaction=transaction.lower(),
        reported_amount_units=reported_amount_units,
    )
