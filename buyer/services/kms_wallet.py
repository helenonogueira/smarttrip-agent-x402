"""Derive an Ethereum wallet address from an AWS KMS public key."""

from typing import Any

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
    load_der_public_key,
)
from eth_utils.address import to_checksum_address
from eth_utils.crypto import keccak


def derive_ethereum_address(public_key_der: bytes) -> str:
    """Derive a checksummed Ethereum address from a DER public key."""
    public_key = load_der_public_key(public_key_der)

    if not isinstance(public_key, ec.EllipticCurvePublicKey):
        raise ValueError("Expected an elliptic curve public key.")

    if not isinstance(public_key.curve, ec.SECP256K1):
        raise ValueError("Expected a secp256k1 public key.")

    public_key_bytes = public_key.public_bytes(
        encoding=Encoding.X962,
        format=PublicFormat.UncompressedPoint,
    )

    if len(public_key_bytes) != 65 or public_key_bytes[0] != 0x04:
        raise ValueError("Invalid uncompressed public key.")

    public_key_coordinates = public_key_bytes[1:]

    address_bytes = keccak(public_key_coordinates)[-20:]

    return to_checksum_address(address_bytes)


class KMSWallet:
    """Represent an Ethereum wallet backed by AWS KMS."""

    def __init__(self, kms_client: Any, key_id: str) -> None:
        if not key_id.strip():
            raise ValueError("KMS key ID is required.")

        self._kms_client = kms_client
        self._key_id = key_id

    def get_address(self) -> str:
        """Retrieve the public key and derive the wallet address."""
        response = self._kms_client.get_public_key(
            KeyId=self._key_id,
        )

        if response.get("KeySpec") != "ECC_SECG_P256K1":
            raise ValueError("Unsupported KMS key specification.")

        if response.get("KeyUsage") != "SIGN_VERIFY":
            raise ValueError("Invalid KMS key usage.")

        if "ECDSA_SHA_256" not in response.get("SigningAlgorithms", []):
            raise ValueError("Required signing algorithm unavailable.")

        public_key_der = response.get("PublicKey")

        if not isinstance(public_key_der, bytes):
            raise ValueError("Invalid KMS public key response.")

        return derive_ethereum_address(public_key_der)
