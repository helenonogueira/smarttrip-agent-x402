"""Unit tests for the x402 AWS KMS signer adapter."""

from dataclasses import replace
from typing import Any
from unittest.mock import Mock

import pytest
from buyer.services.kms_signer import KMSSigner
from buyer.services.x402_signer import KMSX402Signer
from eth_account import Account
from eth_account.messages import encode_typed_data
from eth_utils.crypto import keccak
from x402.mechanisms.evm.signer import ClientEvmSigner
from x402.mechanisms.evm.types import TypedDataDomain, TypedDataField

BUYER_ADDRESS = "0x1111111111111111111111111111111111111111"
SELLER_ADDRESS = "0x2222222222222222222222222222222222222222"
OTHER_ADDRESS = "0x3333333333333333333333333333333333333333"
USDC_ADDRESS = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"

PRIMARY_TYPE = "TransferWithAuthorization"


@pytest.fixture
def domain() -> TypedDataDomain:
    """Return the Base Sepolia USDC EIP-712 domain."""
    return TypedDataDomain(
        name="USDC",
        version="2",
        chain_id=84532,
        verifying_contract=USDC_ADDRESS,
    )


@pytest.fixture
def types() -> dict[str, list[TypedDataField]]:
    """Return the EIP-3009 authorization type definitions."""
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
    """Return a simulated 0.01 USDC payment authorization."""
    return {
        "from": BUYER_ADDRESS,
        "to": SELLER_ADDRESS,
        "value": 10_000,
        "validAfter": 1_800_000_000,
        "validBefore": 1_800_000_300,
        "nonce": bytes.fromhex("ab" * 32),
    }


@pytest.fixture
def mock_signer() -> Mock:
    """Return a mocked KMS signer without AWS calls."""
    signer = Mock(spec=KMSSigner)
    signer.address = BUYER_ADDRESS
    signer.sign_digest.return_value = b"\x11" * 64 + b"\x1b"
    return signer


@pytest.fixture
def adapter(mock_signer: Mock) -> KMSX402Signer:
    """Return the adapter backed by a mocked signer."""
    return KMSX402Signer(mock_signer)


def test_address(
    adapter: KMSX402Signer,
) -> None:
    assert adapter.address == BUYER_ADDRESS


def test_sdk_protocol_compatibility(
    adapter: KMSX402Signer,
) -> None:
    signer: ClientEvmSigner = adapter

    assert signer.address == BUYER_ADDRESS


def test_sign_typed_data_returns_signature(
    adapter: KMSX402Signer,
    mock_signer: Mock,
    domain: TypedDataDomain,
    types: dict[str, list[TypedDataField]],
    message: dict[str, Any],
) -> None:
    signature = adapter.sign_typed_data(
        domain,
        types,
        PRIMARY_TYPE,
        message,
    )

    assert isinstance(signature, bytes)
    assert len(signature) == 65
    assert signature == mock_signer.sign_digest.return_value
    mock_signer.sign_digest.assert_called_once()


def test_digest_matches_eip712_encoding(
    adapter: KMSX402Signer,
    mock_signer: Mock,
    domain: TypedDataDomain,
    types: dict[str, list[TypedDataField]],
    message: dict[str, Any],
) -> None:
    expected_message = encode_typed_data(
        domain_data={
            "name": "USDC",
            "version": "2",
            "chainId": 84532,
            "verifyingContract": USDC_ADDRESS,
        },
        message_types={
            PRIMARY_TYPE: [
                {"name": "from", "type": "address"},
                {"name": "to", "type": "address"},
                {"name": "value", "type": "uint256"},
                {"name": "validAfter", "type": "uint256"},
                {"name": "validBefore", "type": "uint256"},
                {"name": "nonce", "type": "bytes32"},
            ]
        },
        message_data=message,
    )

    expected_digest = keccak(
        b"\x19\x01" + expected_message.header + expected_message.body
    )

    adapter.sign_typed_data(domain, types, PRIMARY_TYPE, message)

    mock_signer.sign_digest.assert_called_once_with(expected_digest)
    assert len(expected_digest) == 32


def test_signature_recovers_expected_address(
    mock_signer: Mock,
    domain: TypedDataDomain,
    types: dict[str, list[TypedDataField]],
    message: dict[str, Any],
) -> None:
    # Ephemeral test account: never used for real payments.
    account = Account.create()
    mock_signer.address = account.address

    message["from"] = account.address

    signable_message = encode_typed_data(
        domain_data={
            "name": domain.name,
            "version": domain.version,
            "chainId": domain.chain_id,
            "verifyingContract": domain.verifying_contract,
        },
        message_types={
            name: [{"name": field.name, "type": field.type} for field in fields]
            for name, fields in types.items()
        },
        message_data=message,
    )

    signed_message = account.sign_message(signable_message)

    mock_signer.sign_digest.return_value = bytes(signed_message.signature)

    adapter = KMSX402Signer(mock_signer)

    signature = adapter.sign_typed_data(
        domain,
        types,
        PRIMARY_TYPE,
        message,
    )

    recovered_address = Account.recover_message(
        signable_message,
        signature=signature,
    )

    assert recovered_address == adapter.address
    mock_signer.sign_digest.assert_called_once_with(bytes(signed_message.message_hash))


@pytest.mark.parametrize(
    ("field", "new_value"),
    [
        ("value", 20_000),
        ("to", OTHER_ADDRESS),
        ("from", OTHER_ADDRESS),
        ("validAfter", 1_800_000_001),
        ("validBefore", 1_800_000_301),
        ("nonce", bytes.fromhex("cd" * 32)),
    ],
)
def test_message_changes_digest(
    adapter: KMSX402Signer,
    mock_signer: Mock,
    domain: TypedDataDomain,
    types: dict[str, list[TypedDataField]],
    message: dict[str, Any],
    field: str,
    new_value: Any,
) -> None:
    adapter.sign_typed_data(domain, types, PRIMARY_TYPE, message)
    original_digest = mock_signer.sign_digest.call_args.args[0]

    modified_message = {**message, field: new_value}

    adapter.sign_typed_data(
        domain,
        types,
        PRIMARY_TYPE,
        modified_message,
    )

    modified_digest = mock_signer.sign_digest.call_args.args[0]

    assert original_digest != modified_digest


@pytest.mark.parametrize(
    ("field", "new_value"),
    [
        ("chain_id", 8453),
        ("name", "OtherToken"),
        ("version", "1"),
        ("verifying_contract", OTHER_ADDRESS),
    ],
)
def test_domain_changes_digest(
    adapter: KMSX402Signer,
    mock_signer: Mock,
    domain: TypedDataDomain,
    types: dict[str, list[TypedDataField]],
    message: dict[str, Any],
    field: str,
    new_value: Any,
) -> None:
    adapter.sign_typed_data(domain, types, PRIMARY_TYPE, message)
    original_digest = mock_signer.sign_digest.call_args.args[0]

    modified_domain = replace(domain, **{field: new_value})

    adapter.sign_typed_data(
        modified_domain,
        types,
        PRIMARY_TYPE,
        message,
    )

    modified_digest = mock_signer.sign_digest.call_args.args[0]

    assert original_digest != modified_digest


def test_rejects_unsupported_domain(
    adapter: KMSX402Signer,
    mock_signer: Mock,
    types: dict[str, list[TypedDataField]],
    message: dict[str, Any],
) -> None:
    invalid_domain: Any = {"name": "Permit2"}

    with pytest.raises(
        ValueError,
        match="Unsupported EIP-712 domain format",
    ):
        adapter.sign_typed_data(
            invalid_domain,
            types,
            PRIMARY_TYPE,
            message,
        )

    mock_signer.sign_digest.assert_not_called()


@pytest.mark.parametrize(
    "primary_type",
    [
        "Permit",
        "PermitWitnessTransferFrom",
        "ReceiveWithAuthorization",
        "",
    ],
)
def test_rejects_unsupported_primary_type(
    adapter: KMSX402Signer,
    mock_signer: Mock,
    domain: TypedDataDomain,
    types: dict[str, list[TypedDataField]],
    message: dict[str, Any],
    primary_type: str,
) -> None:
    with pytest.raises(
        ValueError,
        match="Only EIP-3009 transfer authorizations",
    ):
        adapter.sign_typed_data(
            domain,
            types,
            primary_type,
            message,
        )

    mock_signer.sign_digest.assert_not_called()


def test_rejects_missing_primary_type(
    adapter: KMSX402Signer,
    mock_signer: Mock,
    domain: TypedDataDomain,
    message: dict[str, Any],
) -> None:
    with pytest.raises(
        ValueError,
        match="Primary type is missing",
    ):
        adapter.sign_typed_data(
            domain,
            {},
            PRIMARY_TYPE,
            message,
        )

    mock_signer.sign_digest.assert_not_called()


def test_rejects_invalid_message(
    adapter: KMSX402Signer,
    mock_signer: Mock,
    domain: TypedDataDomain,
    types: dict[str, list[TypedDataField]],
    message: dict[str, Any],
) -> None:
    message.pop("value")

    with pytest.raises(ValueError):
        adapter.sign_typed_data(
            domain,
            types,
            PRIMARY_TYPE,
            message,
        )

    mock_signer.sign_digest.assert_not_called()


def test_propagates_signer_failure(
    adapter: KMSX402Signer,
    mock_signer: Mock,
    domain: TypedDataDomain,
    types: dict[str, list[TypedDataField]],
    message: dict[str, Any],
) -> None:
    mock_signer.sign_digest.side_effect = RuntimeError("KMS signing failed")

    with pytest.raises(
        RuntimeError,
        match="KMS signing failed",
    ):
        adapter.sign_typed_data(
            domain,
            types,
            PRIMARY_TYPE,
            message,
        )

    mock_signer.sign_digest.assert_called_once()
