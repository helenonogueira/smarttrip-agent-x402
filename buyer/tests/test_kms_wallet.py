"""Unit tests for Ethereum wallet derivation."""

from unittest.mock import Mock

import pytest
from buyer.services.kms_wallet import (
    KMSWallet,
    derive_ethereum_address,
)
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
)
from eth_utils.address import is_checksum_address


def create_public_key_der(
    curve: ec.EllipticCurve,
) -> bytes:
    """Generate an ephemeral public key for offline tests."""
    public_key = ec.generate_private_key(curve).public_key()

    return public_key.public_bytes(
        Encoding.DER,
        PublicFormat.SubjectPublicKeyInfo,
    )


@pytest.fixture
def public_key_der() -> bytes:
    return create_public_key_der(ec.SECP256K1())


@pytest.fixture
def kms_client(public_key_der: bytes) -> Mock:
    client = Mock()

    client.get_public_key.return_value = {
        "KeySpec": "ECC_SECG_P256K1",
        "KeyUsage": "SIGN_VERIFY",
        "SigningAlgorithms": ["ECDSA_SHA_256"],
        "PublicKey": public_key_der,
    }

    return client


def test_derive_valid_address(public_key_der: bytes) -> None:
    address = derive_ethereum_address(public_key_der)

    assert address.startswith("0x")
    assert len(address) == 42
    assert is_checksum_address(address)


def test_address_derivation_is_deterministic(
    public_key_der: bytes,
) -> None:
    assert derive_ethereum_address(public_key_der) == derive_ethereum_address(
        public_key_der
    )


def test_known_ethereum_address() -> None:
    # Public generator point of secp256k1.
    public_numbers = ec.EllipticCurvePublicNumbers(
        x=int(
            "79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798",
            16,
        ),
        y=int(
            "483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8",
            16,
        ),
        curve=ec.SECP256K1(),
    )

    public_key_der = public_numbers.public_key().public_bytes(
        Encoding.DER,
        PublicFormat.SubjectPublicKeyInfo,
    )

    assert derive_ethereum_address(public_key_der) == (
        "0x7E5F4552091A69125d5DfCb7b8C2659029395Bdf"
    )


def test_reject_invalid_der() -> None:
    with pytest.raises(ValueError):
        derive_ethereum_address(b"invalid-der")


def test_reject_unsupported_curve() -> None:
    public_key_der = create_public_key_der(ec.SECP256R1())

    with pytest.raises(ValueError, match="secp256k1"):
        derive_ethereum_address(public_key_der)


def test_reject_rsa_public_key() -> None:
    public_key = rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,
    ).public_key()

    public_key_der = public_key.public_bytes(
        Encoding.DER,
        PublicFormat.SubjectPublicKeyInfo,
    )

    with pytest.raises(ValueError, match="elliptic curve"):
        derive_ethereum_address(public_key_der)


def test_wallet_retrieves_public_key(
    kms_client: Mock,
    public_key_der: bytes,
) -> None:
    wallet = KMSWallet(kms_client, "test-key-id")

    assert wallet.get_address() == derive_ethereum_address(public_key_der)

    kms_client.get_public_key.assert_called_once_with(KeyId="test-key-id")


@pytest.mark.parametrize("key_id", ["", " ", "   "])
def test_reject_empty_key_id(
    kms_client: Mock,
    key_id: str,
) -> None:
    with pytest.raises(ValueError, match="key ID"):
        KMSWallet(kms_client, key_id)


def test_reject_invalid_key_spec(kms_client: Mock) -> None:
    kms_client.get_public_key.return_value["KeySpec"] = "ECC_NIST_P256"

    wallet = KMSWallet(kms_client, "test-key-id")

    with pytest.raises(ValueError, match="specification"):
        wallet.get_address()


def test_reject_invalid_key_usage(kms_client: Mock) -> None:
    kms_client.get_public_key.return_value["KeyUsage"] = "ENCRYPT_DECRYPT"

    wallet = KMSWallet(kms_client, "test-key-id")

    with pytest.raises(ValueError, match="key usage"):
        wallet.get_address()


def test_reject_missing_signing_algorithm(
    kms_client: Mock,
) -> None:
    kms_client.get_public_key.return_value["SigningAlgorithms"] = []

    wallet = KMSWallet(kms_client, "test-key-id")

    with pytest.raises(ValueError, match="algorithm"):
        wallet.get_address()


def test_reject_invalid_public_key_response(
    kms_client: Mock,
) -> None:
    kms_client.get_public_key.return_value["PublicKey"] = None

    wallet = KMSWallet(kms_client, "test-key-id")

    with pytest.raises(ValueError, match="public key response"):
        wallet.get_address()


def test_reject_missing_public_key(kms_client: Mock) -> None:
    del kms_client.get_public_key.return_value["PublicKey"]

    wallet = KMSWallet(kms_client, "test-key-id")

    with pytest.raises(ValueError, match="public key response"):
        wallet.get_address()
