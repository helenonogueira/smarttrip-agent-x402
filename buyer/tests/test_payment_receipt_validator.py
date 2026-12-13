"""Security tests for strict x402 settlement receipt validation."""

from typing import Any

import pytest
from buyer.services.payment_receipt_validator import (
    PaymentReceiptValidationError,
    validate_payment_receipt,
)
from buyer.services.payment_validator import ALLOWED_NETWORK

BUYER = "0x" + "ab" * 20
OTHER = "0x" + "22" * 20
TRANSACTION = "0x" + "cd" * 32
AMOUNT = 10_000


@pytest.fixture
def raw() -> dict[str, Any]:
    return {
        "success": True,
        "network": ALLOWED_NETWORK,
        "payer": BUYER,
        "transaction": TRANSACTION,
        "amount": str(AMOUNT),
    }


def test_valid_receipt(raw: dict[str, Any]) -> None:
    receipt = validate_payment_receipt(
        raw,
        expected_payer=BUYER,
        expected_amount_units=AMOUNT,
    )

    assert receipt.network == ALLOWED_NETWORK
    assert receipt.payer == BUYER
    assert receipt.transaction == TRANSACTION
    assert receipt.reported_amount_units == AMOUNT


def test_optional_amount(raw: dict[str, Any]) -> None:
    del raw["amount"]

    receipt = validate_payment_receipt(
        raw,
        expected_payer=BUYER,
        expected_amount_units=AMOUNT,
    )

    assert receipt.reported_amount_units is None


def test_case_insensitive_hexadecimal(
    raw: dict[str, Any],
) -> None:
    raw["payer"] = "0x" + "AB" * 20
    raw["transaction"] = "0x" + "CD" * 32

    receipt = validate_payment_receipt(
        raw,
        expected_payer=BUYER,
        expected_amount_units=AMOUNT,
    )

    assert receipt.payer == BUYER
    assert receipt.transaction == TRANSACTION


@pytest.mark.parametrize("amount", [10_000, 20_000, 30_000])
def test_all_approved_amounts(
    raw: dict[str, Any],
    amount: int,
) -> None:
    raw["amount"] = str(amount)

    receipt = validate_payment_receipt(
        raw,
        expected_payer=BUYER,
        expected_amount_units=amount,
    )

    assert receipt.reported_amount_units == amount


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("success", False),
        ("success", "true"),
        ("success", 1),
        ("success", None),
        ("network", "eip155:8453"),
        ("network", "eip155:1"),
        ("network", 84532),
        ("network", None),
        ("payer", OTHER),
        ("payer", None),
        ("payer", "invalid"),
        ("payer", "0x" + "00" * 20),
        ("payer", 123),
        ("transaction", None),
        ("transaction", ""),
        ("transaction", "invalid"),
        ("transaction", "0x" + "ab" * 31),
        ("transaction", "0x" + "ab" * 33),
        ("transaction", "0x" + "gg" * 32),
        ("transaction", "0x" + "00" * 32),
        ("transaction", 123),
        ("amount", None),
        ("amount", 10000),
        ("amount", 10000.0),
        ("amount", True),
        ("amount", "30000"),
        ("amount", "010000"),
        ("amount", "0.01"),
        ("amount", "1e4"),
        ("amount", ""),
        ("amount", "-10000"),
        ("errorReason", "settlement_failed"),
        ("errorMessage", "Unexpected error"),
        ("errorReason", False),
        ("extensions", {"unknown": {}}),
        ("extensions", []),
        ("extensionResponses", {"unknown": {}}),
        ("extensionResponses", True),
    ],
)
def test_invalid_receipt(
    raw: dict[str, Any],
    field: str,
    value: Any,
) -> None:
    raw[field] = value

    with pytest.raises(PaymentReceiptValidationError):
        validate_payment_receipt(
            raw,
            expected_payer=BUYER,
            expected_amount_units=AMOUNT,
        )


@pytest.mark.parametrize(
    "field",
    ["success", "network", "payer", "transaction"],
)
def test_missing_required_fields(
    raw: dict[str, Any],
    field: str,
) -> None:
    del raw[field]

    with pytest.raises(PaymentReceiptValidationError):
        validate_payment_receipt(
            raw,
            expected_payer=BUYER,
            expected_amount_units=AMOUNT,
        )


@pytest.mark.parametrize(
    "amount",
    [0, -1, True, "10000", 10000.0, 50_000],
)
def test_invalid_expected_amount(
    raw: dict[str, Any],
    amount: Any,
) -> None:
    with pytest.raises(PaymentReceiptValidationError):
        validate_payment_receipt(
            raw,
            expected_payer=BUYER,
            expected_amount_units=amount,
        )


@pytest.mark.parametrize(
    "payer",
    ["invalid", None, "0x" + "00" * 20],
)
def test_invalid_expected_payer(
    raw: dict[str, Any],
    payer: Any,
) -> None:
    with pytest.raises(PaymentReceiptValidationError):
        validate_payment_receipt(
            raw,
            expected_payer=payer,
            expected_amount_units=AMOUNT,
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("errorReason", None),
        ("errorReason", ""),
        ("errorMessage", None),
        ("errorMessage", ""),
        ("extensions", None),
        ("extensions", {}),
        ("extensionResponses", None),
        ("extensionResponses", {}),
    ],
)
def test_empty_optional_fields(
    raw: dict[str, Any],
    field: str,
    value: Any,
) -> None:
    raw[field] = value

    receipt = validate_payment_receipt(
        raw,
        expected_payer=BUYER,
        expected_amount_units=AMOUNT,
    )

    assert receipt.transaction == TRANSACTION
