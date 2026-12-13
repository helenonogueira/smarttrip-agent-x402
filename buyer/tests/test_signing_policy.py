"""Security tests for payment-specific signing authorization."""

import time
from typing import Any
from unittest.mock import Mock

import pytest
from buyer.services.payment_validator import USDC_ADDRESS
from buyer.services.signing_policy import (
    GuardedPaymentSigner,
    SigningPolicyError,
)
from buyer.services.x402_signer import KMSX402Signer
from x402.mechanisms.evm.types import TypedDataDomain, TypedDataField

BUYER_ADDRESS = "0x1111111111111111111111111111111111111111"
SELLER_ADDRESS = "0x2222222222222222222222222222222222222222"
OTHER_ADDRESS = "0x3333333333333333333333333333333333333333"

PRIMARY_TYPE = "TransferWithAuthorization"
AMOUNT = 10_000
TIMEOUT = 300
SIGNATURE = b"\x11" * 64 + b"\x1b"


@pytest.fixture
def signer() -> Mock:
    mock = Mock(spec=KMSX402Signer)
    mock.address = BUYER_ADDRESS
    mock.sign_typed_data.return_value = SIGNATURE
    return mock


@pytest.fixture
def guard(signer: Mock) -> GuardedPaymentSigner:
    return GuardedPaymentSigner(
        signer,
        recipient=SELLER_ADDRESS,
        amount_units=AMOUNT,
        timeout_seconds=TIMEOUT,
    )


@pytest.fixture
def domain() -> TypedDataDomain:
    return TypedDataDomain(
        name="USDC",
        version="2",
        chain_id=84532,
        verifying_contract=USDC_ADDRESS,
    )


@pytest.fixture
def types() -> dict[str, list[TypedDataField]]:
    return {
        PRIMARY_TYPE: [
            TypedDataField(name="from", type="address"),
            TypedDataField(name="to", type="address"),
            TypedDataField(name="value", type="uint256"),
            TypedDataField(name="validAfter", type="uint256"),
            TypedDataField(name="validBefore", type="uint256"),
            TypedDataField(name="nonce", type="bytes32"),
        ]
    }


@pytest.fixture
def message() -> dict[str, Any]:
    return {
        "from": BUYER_ADDRESS,
        "to": SELLER_ADDRESS,
        "value": AMOUNT,
        "validAfter": 0,
        "validBefore": int(time.time()) + 240,
        "nonce": b"\x22" * 32,
    }


def test_valid_authorization(
    guard: GuardedPaymentSigner,
    signer: Mock,
    domain: TypedDataDomain,
    types: dict[str, list[TypedDataField]],
    message: dict[str, Any],
) -> None:
    assert guard.address == BUYER_ADDRESS
    assert not guard.used

    signature = guard.sign_typed_data(domain, types, PRIMARY_TYPE, message)

    assert signature == SIGNATURE
    assert guard.used

    signer.sign_typed_data.assert_called_once_with(domain, types, PRIMARY_TYPE, message)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", "Fake USDC"),
        ("version", "1"),
        ("chain_id", 8453),
        ("chain_id", 1),
        ("chain_id", "84532"),
        ("chain_id", True),
        ("verifying_contract", OTHER_ADDRESS),
        ("verifying_contract", "invalid"),
    ],
)
def test_invalid_domain_never_signs(
    guard: GuardedPaymentSigner,
    signer: Mock,
    types: dict[str, list[TypedDataField]],
    message: dict[str, Any],
    field: str,
    value: Any,
) -> None:
    domain_data: dict[str, Any] = {
        "name": "USDC",
        "version": "2",
        "chain_id": 84532,
        "verifying_contract": USDC_ADDRESS,
    }

    domain_data[field] = value
    invalid_domain = TypedDataDomain(**domain_data)

    with pytest.raises(SigningPolicyError):
        guard.sign_typed_data(invalid_domain, types, PRIMARY_TYPE, message)

    signer.sign_typed_data.assert_not_called()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("from", OTHER_ADDRESS),
        ("from", "invalid"),
        ("from", None),
        ("to", OTHER_ADDRESS),
        ("to", "0x" + "0" * 40),
        ("to", None),
        ("value", 0),
        ("value", -1),
        ("value", 20_000),
        ("value", 30_000),
        ("value", 10_001),
        ("value", "10000"),
        ("value", 10_000.0),
        ("value", True),
        ("validAfter", 1),
        ("validAfter", -1),
        ("validAfter", "0"),
        ("validAfter", False),
        ("validBefore", 0),
        ("validBefore", "9999999999"),
        ("validBefore", True),
        ("nonce", b"\x22" * 31),
        ("nonce", b"\x22" * 33),
        ("nonce", bytes(32)),
        ("nonce", "0x" + "22" * 32),
        ("nonce", None),
    ],
)
def test_tampered_message_never_signs(
    guard: GuardedPaymentSigner,
    signer: Mock,
    domain: TypedDataDomain,
    types: dict[str, list[TypedDataField]],
    message: dict[str, Any],
    field: str,
    value: Any,
) -> None:
    message[field] = value

    with pytest.raises(SigningPolicyError):
        guard.sign_typed_data(domain, types, PRIMARY_TYPE, message)

    signer.sign_typed_data.assert_not_called()


@pytest.mark.parametrize("offset", [-60, 0, 301, 3600])
def test_invalid_expiration_never_signs(
    guard: GuardedPaymentSigner,
    signer: Mock,
    domain: TypedDataDomain,
    types: dict[str, list[TypedDataField]],
    message: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    offset: int,
) -> None:
    now = 1_800_000_000

    monkeypatch.setattr(
        "buyer.services.signing_policy.time.time",
        lambda: float(now),
    )

    message["validBefore"] = now + offset

    with pytest.raises(SigningPolicyError):
        guard.sign_typed_data(domain, types, PRIMARY_TYPE, message)

    signer.sign_typed_data.assert_not_called()


@pytest.mark.parametrize(
    "primary_type",
    ["Permit", "ReceiveWithAuthorization", "Unknown"],
)
def test_invalid_primary_type_never_signs(
    guard: GuardedPaymentSigner,
    signer: Mock,
    domain: TypedDataDomain,
    types: dict[str, list[TypedDataField]],
    message: dict[str, Any],
    primary_type: str,
) -> None:
    with pytest.raises(SigningPolicyError):
        guard.sign_typed_data(domain, types, primary_type, message)

    signer.sign_typed_data.assert_not_called()


@pytest.mark.parametrize(
    "mutation",
    ["missing", "extra", "reordered", "wrong_type", "extra_type"],
)
def test_invalid_structure_never_signs(
    guard: GuardedPaymentSigner,
    signer: Mock,
    domain: TypedDataDomain,
    types: dict[str, list[TypedDataField]],
    message: dict[str, Any],
    mutation: str,
) -> None:
    fields = types[PRIMARY_TYPE]

    if mutation == "missing":
        fields.pop()
    elif mutation == "extra":
        fields.append(TypedDataField(name="fee", type="uint256"))
    elif mutation == "reordered":
        fields.reverse()
    elif mutation == "wrong_type":
        fields[2] = TypedDataField(name="value", type="uint128")
    else:
        types["Unexpected"] = []

    with pytest.raises(SigningPolicyError):
        guard.sign_typed_data(domain, types, PRIMARY_TYPE, message)

    signer.sign_typed_data.assert_not_called()


@pytest.mark.parametrize("mutation", ["missing", "extra"])
def test_unexpected_message_fields_never_sign(
    guard: GuardedPaymentSigner,
    signer: Mock,
    domain: TypedDataDomain,
    types: dict[str, list[TypedDataField]],
    message: dict[str, Any],
    mutation: str,
) -> None:
    if mutation == "missing":
        del message["nonce"]
    else:
        message["fee"] = 100

    with pytest.raises(SigningPolicyError):
        guard.sign_typed_data(domain, types, PRIMARY_TYPE, message)

    signer.sign_typed_data.assert_not_called()


def test_authorization_cannot_be_reused(
    guard: GuardedPaymentSigner,
    signer: Mock,
    domain: TypedDataDomain,
    types: dict[str, list[TypedDataField]],
    message: dict[str, Any],
) -> None:
    guard.sign_typed_data(domain, types, PRIMARY_TYPE, message)

    with pytest.raises(SigningPolicyError):
        guard.sign_typed_data(domain, types, PRIMARY_TYPE, message)

    signer.sign_typed_data.assert_called_once()


def test_rejected_authorization_cannot_be_reused(
    guard: GuardedPaymentSigner,
    signer: Mock,
    domain: TypedDataDomain,
    types: dict[str, list[TypedDataField]],
    message: dict[str, Any],
) -> None:
    message["value"] = 20_000

    with pytest.raises(SigningPolicyError):
        guard.sign_typed_data(domain, types, PRIMARY_TYPE, message)

    message["value"] = AMOUNT

    with pytest.raises(SigningPolicyError):
        guard.sign_typed_data(domain, types, PRIMARY_TYPE, message)

    signer.sign_typed_data.assert_not_called()


def test_signer_failure_cannot_be_retried(
    guard: GuardedPaymentSigner,
    signer: Mock,
    domain: TypedDataDomain,
    types: dict[str, list[TypedDataField]],
    message: dict[str, Any],
) -> None:
    signer.sign_typed_data.side_effect = RuntimeError("Signing unavailable.")

    with pytest.raises(RuntimeError):
        guard.sign_typed_data(domain, types, PRIMARY_TYPE, message)

    with pytest.raises(SigningPolicyError):
        guard.sign_typed_data(domain, types, PRIMARY_TYPE, message)

    signer.sign_typed_data.assert_called_once()


@pytest.mark.parametrize(
    "amount",
    [0, -1, True, 10_001, 50_000, "10000", 10_000.0],
)
def test_invalid_approved_amount(
    signer: Mock,
    amount: Any,
) -> None:
    with pytest.raises(SigningPolicyError):
        GuardedPaymentSigner(
            signer,
            recipient=SELLER_ADDRESS,
            amount_units=amount,
            timeout_seconds=TIMEOUT,
        )


@pytest.mark.parametrize(
    "timeout",
    [0, -1, 301, 3600, True, "300"],
)
def test_invalid_approved_timeout(
    signer: Mock,
    timeout: Any,
) -> None:
    with pytest.raises(SigningPolicyError):
        GuardedPaymentSigner(
            signer,
            recipient=SELLER_ADDRESS,
            amount_units=AMOUNT,
            timeout_seconds=timeout,
        )


@pytest.mark.parametrize(
    "recipient",
    ["invalid", "0x" + "0" * 40, None],
)
def test_invalid_approved_recipient(
    signer: Mock,
    recipient: Any,
) -> None:
    with pytest.raises(SigningPolicyError):
        GuardedPaymentSigner(
            signer,
            recipient=recipient,
            amount_units=AMOUNT,
            timeout_seconds=TIMEOUT,
        )


@pytest.mark.parametrize("amount", [10_000, 20_000, 30_000])
def test_all_service_prices_are_supported(
    signer: Mock,
    domain: TypedDataDomain,
    types: dict[str, list[TypedDataField]],
    message: dict[str, Any],
    amount: int,
) -> None:
    guard = GuardedPaymentSigner(
        signer,
        recipient=SELLER_ADDRESS,
        amount_units=amount,
        timeout_seconds=TIMEOUT,
    )

    message["value"] = amount

    assert guard.sign_typed_data(domain, types, PRIMARY_TYPE, message) == SIGNATURE

    signer.sign_typed_data.assert_called_once()


def test_successful_signature_retains_snapshot(
    guard: GuardedPaymentSigner,
    domain: TypedDataDomain,
    types: dict[str, list[TypedDataField]],
    message: dict[str, Any],
) -> None:
    assert guard.signed_authorization is None

    guard.sign_typed_data(
        domain,
        types,
        PRIMARY_TYPE,
        message,
    )

    signed = guard.signed_authorization

    assert signed is not None
    assert signed.sender == BUYER_ADDRESS.lower()
    assert signed.recipient == SELLER_ADDRESS.lower()
    assert signed.amount_units == AMOUNT
    assert signed.valid_after == message["validAfter"]
    assert signed.valid_before == message["validBefore"]
    assert signed.nonce == message["nonce"]
    assert signed.signature == SIGNATURE

    message["value"] = 30_000
    message["nonce"] = b"\x33" * 32

    assert signed.amount_units == AMOUNT
    assert signed.nonce == b"\x22" * 32


@pytest.mark.parametrize(
    "invalid_signature",
    [
        None,
        "invalid",
        b"",
        b"\x11" * 64,
        b"\x11" * 66,
        b"\x11" * 64 + b"\x00",
        b"\x11" * 64 + b"\x1d",
    ],
)
def test_invalid_signature_never_creates_snapshot(
    guard: GuardedPaymentSigner,
    signer: Mock,
    domain: TypedDataDomain,
    types: dict[str, list[TypedDataField]],
    message: dict[str, Any],
    invalid_signature: Any,
) -> None:
    signer.sign_typed_data.return_value = invalid_signature

    with pytest.raises(SigningPolicyError):
        guard.sign_typed_data(
            domain,
            types,
            PRIMARY_TYPE,
            message,
        )

    assert guard.used
    assert guard.signed_authorization is None

    signer.sign_typed_data.assert_called_once()


def test_signer_failure_never_creates_snapshot(
    guard: GuardedPaymentSigner,
    signer: Mock,
    domain: TypedDataDomain,
    types: dict[str, list[TypedDataField]],
    message: dict[str, Any],
) -> None:
    signer.sign_typed_data.side_effect = RuntimeError("Signing unavailable")

    with pytest.raises(RuntimeError):
        guard.sign_typed_data(
            domain,
            types,
            PRIMARY_TYPE,
            message,
        )

    assert guard.used
    assert guard.signed_authorization is None
