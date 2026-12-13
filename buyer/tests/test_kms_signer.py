"""Unit tests for Ethereum-compatible KMS signatures."""

from unittest.mock import Mock

import pytest
from buyer.services.kms_signer import (
    SECP256K1_ORDER,
    KMSSigner,
)
from cryptography.hazmat.primitives.asymmetric.utils import (
    encode_dss_signature,
)
from eth_keys.datatypes import PrivateKey, Signature
from eth_utils.crypto import keccak


@pytest.fixture
def signing_key() -> PrivateKey:
    """Create an ephemeral key exclusively for offline tests."""
    from secrets import token_bytes

    return PrivateKey(token_bytes(32))


@pytest.fixture
def digest() -> bytes:
    return keccak(b"SmartTrip offline signature test")


@pytest.fixture
def kms_client(
    signing_key: PrivateKey,
    digest: bytes,
) -> Mock:
    client = Mock()

    signature = signing_key.sign_msg_hash(digest)

    client.sign.return_value = {
        "Signature": encode_dss_signature(
            signature.r,
            signature.s,
        ),
    }

    return client


@pytest.fixture
def signer(
    kms_client: Mock,
    signing_key: PrivateKey,
) -> KMSSigner:
    return KMSSigner(
        kms_client=kms_client,
        key_id="test-key-id",
        address=signing_key.public_key.to_checksum_address(),
    )


def recover_address(
    signature: bytes,
    digest: bytes,
) -> str:
    r = int.from_bytes(signature[:32], "big")
    s = int.from_bytes(signature[32:64], "big")
    v = signature[64] - 27

    return (
        Signature(vrs=(v, r, s))
        .recover_public_key_from_msg_hash(digest)
        .to_checksum_address()
    )


def test_signer_address(
    signer: KMSSigner,
    signing_key: PrivateKey,
) -> None:
    assert signer.address == (signing_key.public_key.to_checksum_address())


def test_valid_signature(
    signer: KMSSigner,
    digest: bytes,
) -> None:
    signature = signer.sign_digest(digest)

    assert len(signature) == 65
    assert signature[64] in (27, 28)
    assert recover_address(signature, digest) == signer.address


def test_kms_sign_parameters(
    signer: KMSSigner,
    kms_client: Mock,
    digest: bytes,
) -> None:
    signer.sign_digest(digest)

    kms_client.sign.assert_called_once_with(
        KeyId="test-key-id",
        Message=digest,
        MessageType="DIGEST",
        SigningAlgorithm="ECDSA_SHA_256",
    )


def test_signature_is_low_s(
    signer: KMSSigner,
    digest: bytes,
) -> None:
    signature = signer.sign_digest(digest)

    s = int.from_bytes(signature[32:64], "big")

    assert 0 < s <= SECP256K1_ORDER // 2


def test_normalizes_high_s(
    signer: KMSSigner,
    kms_client: Mock,
    signing_key: PrivateKey,
    digest: bytes,
) -> None:
    original = signing_key.sign_msg_hash(digest)

    high_s = SECP256K1_ORDER - original.s

    kms_client.sign.return_value = {
        "Signature": encode_dss_signature(
            original.r,
            high_s,
        ),
    }

    signature = signer.sign_digest(digest)

    s = int.from_bytes(signature[32:64], "big")

    assert s <= SECP256K1_ORDER // 2
    assert recover_address(signature, digest) == signer.address


@pytest.mark.parametrize(
    "invalid_digest",
    [
        b"",
        b"a" * 31,
        b"a" * 33,
        b"a" * 64,
        "not-bytes",
        None,
    ],
)
def test_reject_invalid_digest(
    signer: KMSSigner,
    kms_client: Mock,
    invalid_digest: bytes,
) -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        signer.sign_digest(invalid_digest)

    kms_client.sign.assert_not_called()


@pytest.mark.parametrize("key_id", ["", " ", "   "])
def test_reject_empty_key_id(
    kms_client: Mock,
    signing_key: PrivateKey,
    key_id: str,
) -> None:
    with pytest.raises(ValueError, match="key ID"):
        KMSSigner(
            kms_client,
            key_id,
            signing_key.public_key.to_checksum_address(),
        )


def test_reject_invalid_address(kms_client: Mock) -> None:
    with pytest.raises(ValueError, match="wallet address"):
        KMSSigner(
            kms_client,
            "test-key-id",
            "invalid-address",
        )


def test_reject_invalid_signature_response(
    signer: KMSSigner,
    kms_client: Mock,
    digest: bytes,
) -> None:
    kms_client.sign.return_value = {"Signature": None}

    with pytest.raises(ValueError, match="signature response"):
        signer.sign_digest(digest)


def test_reject_missing_signature(
    signer: KMSSigner,
    kms_client: Mock,
    digest: bytes,
) -> None:
    kms_client.sign.return_value = {}

    with pytest.raises(ValueError, match="signature response"):
        signer.sign_digest(digest)


def test_reject_invalid_der_signature(
    signer: KMSSigner,
    kms_client: Mock,
    digest: bytes,
) -> None:
    kms_client.sign.return_value = {
        "Signature": b"invalid-der",
    }

    with pytest.raises(ValueError):
        signer.sign_digest(digest)


@pytest.mark.parametrize(
    ("r", "s"),
    [
        (0, 1),
        (1, 0),
        (SECP256K1_ORDER, 1),
        (1, SECP256K1_ORDER),
    ],
)
def test_reject_invalid_signature_components(
    signer: KMSSigner,
    kms_client: Mock,
    digest: bytes,
    r: int,
    s: int,
) -> None:
    kms_client.sign.return_value = {
        "Signature": encode_dss_signature(r, s),
    }

    with pytest.raises(ValueError, match="components"):
        signer.sign_digest(digest)


def test_reject_signature_from_another_wallet(
    signer: KMSSigner,
    kms_client: Mock,
    digest: bytes,
) -> None:
    from secrets import token_bytes

    another_key = PrivateKey(token_bytes(32))

    signature = another_key.sign_msg_hash(digest)

    kms_client.sign.return_value = {
        "Signature": encode_dss_signature(
            signature.r,
            signature.s,
        ),
    }

    with pytest.raises(ValueError, match="expected wallet"):
        signer.sign_digest(digest)


def test_propagates_kms_error(
    signer: KMSSigner,
    kms_client: Mock,
    digest: bytes,
) -> None:
    kms_client.sign.side_effect = RuntimeError("KMS unavailable")

    with pytest.raises(RuntimeError, match="KMS unavailable"):
        signer.sign_digest(digest)
