"""Ethereum-compatible digest signing using AWS KMS."""

from typing import Any

from cryptography.hazmat.primitives.asymmetric.utils import (
    decode_dss_signature,
)
from eth_keys.datatypes import Signature
from eth_keys.exceptions import BadSignature
from eth_utils.address import is_address, to_checksum_address

SECP256K1_ORDER = int(
    "FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141",
    16,
)


class KMSSigner:
    """Sign Ethereum digests without exporting private keys."""

    def __init__(
        self,
        kms_client: Any,
        key_id: str,
        address: str,
    ) -> None:
        if not key_id.strip():
            raise ValueError("KMS key ID is required.")

        if not is_address(address):
            raise ValueError("Invalid Ethereum wallet address.")

        self._kms_client = kms_client
        self._key_id = key_id
        self._address = to_checksum_address(address)

    @property
    def address(self) -> str:
        """Return the expected Ethereum signer address."""
        return self._address

    def sign_digest(self, digest: bytes) -> bytes:
        """Sign a 32-byte Ethereum digest using AWS KMS."""

        if not isinstance(digest, bytes) or len(digest) != 32:
            raise ValueError("Ethereum digest must contain exactly 32 bytes.")

        response = self._kms_client.sign(
            KeyId=self._key_id,
            Message=digest,
            MessageType="DIGEST",
            SigningAlgorithm="ECDSA_SHA_256",
        )

        signature_der = response.get("Signature")

        if not isinstance(signature_der, bytes):
            raise ValueError("Invalid KMS signature response.")

        r, s = decode_dss_signature(signature_der)

        if not (0 < r < SECP256K1_ORDER and 0 < s < SECP256K1_ORDER):
            raise ValueError("Invalid ECDSA signature components.")

        # Normalize the signature to Ethereum's low-S form.
        if s > SECP256K1_ORDER // 2:
            s = SECP256K1_ORDER - s

        # Recover the public address to determine the recovery ID.
        for recovery_id in (0, 1):
            try:
                signature = Signature(vrs=(recovery_id, r, s))

                recovered_public_key = signature.recover_public_key_from_msg_hash(
                    digest
                )

                recovered_address = recovered_public_key.to_checksum_address()

            except BadSignature:
                continue

            if recovered_address == self._address:
                ethereum_v = recovery_id + 27

                return (
                    r.to_bytes(32, "big") + s.to_bytes(32, "big") + bytes([ethereum_v])
                )

        raise ValueError("KMS signature does not match the expected wallet.")
