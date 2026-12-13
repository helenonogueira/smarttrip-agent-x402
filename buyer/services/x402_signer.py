"""Bridge x402 EIP-712 payment authorizations to AWS KMS."""

from typing import Any

from eth_account.messages import encode_typed_data
from eth_utils.crypto import keccak
from x402.mechanisms.evm.types import TypedDataDomain, TypedDataField

from buyer.services.kms_signer import KMSSigner


class KMSX402Signer:
    """Implement the x402 client signer interface using AWS KMS."""

    def __init__(self, signer: KMSSigner) -> None:
        self._signer = signer

    @property
    def address(self) -> str:
        """Return the checksummed Ethereum wallet address."""
        return self._signer.address

    def sign_typed_data(
        self,
        domain: TypedDataDomain,
        types: dict[str, list[TypedDataField]],
        primary_type: str,
        message: dict[str, Any],
    ) -> bytes:
        """Encode EIP-712 data and sign its digest using AWS KMS."""
        if not isinstance(domain, TypedDataDomain):
            raise ValueError("Unsupported EIP-712 domain format.")

        if primary_type != "TransferWithAuthorization":
            raise ValueError("Only EIP-3009 transfer authorizations are supported.")

        if primary_type not in types:
            raise ValueError("Primary type is missing from type definitions.")

        domain_data = {
            "name": domain.name,
            "version": domain.version,
            "chainId": domain.chain_id,
            "verifyingContract": domain.verifying_contract,
        }

        message_types = {
            type_name: [{"name": field.name, "type": field.type} for field in fields]
            for type_name, fields in types.items()
        }

        full_message = {
            "types": message_types,
            "primaryType": primary_type,
            "domain": domain_data,
            "message": message,
        }

        signable_message = encode_typed_data(
            full_message=full_message,
        )

        digest = keccak(
            b"\x19"
            + signable_message.version
            + signable_message.header
            + signable_message.body
        )

        return self._signer.sign_digest(digest)
