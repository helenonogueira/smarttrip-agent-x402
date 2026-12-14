"""Enforce payment-specific authorization rules before signing."""

import re
import time
from dataclasses import dataclass, field
from threading import Lock
from typing import Any

from x402.mechanisms.evm.signer import ClientEvmSigner
from x402.mechanisms.evm.types import TypedDataDomain, TypedDataField

from buyer.services.payment_validator import (
    MAX_TIMEOUT_SECONDS,
    SERVICE_PRICES,
    USDC_ADDRESS,
    PaymentValidationError,
)

CHAIN_ID = 84532
PRIMARY_TYPE = "TransferWithAuthorization"

EXPECTED_FIELDS = (
    ("from", "address"),
    ("to", "address"),
    ("value", "uint256"),
    ("validAfter", "uint256"),
    ("validBefore", "uint256"),
    ("nonce", "bytes32"),
)


class SigningPolicyError(PaymentValidationError):
    """Raised when an authorization violates the signing policy."""


def normalize_address(value: Any) -> str:
    """Require a valid hexadecimal Ethereum address."""
    if not isinstance(value, str):
        raise SigningPolicyError("Invalid Ethereum address.")

    if re.fullmatch(r"0x[0-9a-fA-F]{40}", value) is None:
        raise SigningPolicyError("Invalid Ethereum address.")

    if int(value, 16) == 0:
        raise SigningPolicyError("Zero address is not allowed.")

    return value.lower()


@dataclass(frozen=True)
class SignedAuthorization:
    """Immutable snapshot of a successfully signed authorization."""

    sender: str
    recipient: str
    amount_units: int
    valid_after: int
    valid_before: int
    nonce: bytes
    signature: bytes = field(repr=False)


class GuardedPaymentSigner:
    """Allow only one signature for a previously approved payment."""

    def __init__(
        self,
        signer: ClientEvmSigner,
        *,
        recipient: str,
        amount_units: int,
        timeout_seconds: int,
    ) -> None:
        if type(amount_units) is not int or amount_units not in SERVICE_PRICES.values():
            raise SigningPolicyError("Invalid approved payment amount.")

        if (
            type(timeout_seconds) is not int
            or not 1 <= timeout_seconds <= MAX_TIMEOUT_SECONDS
        ):
            raise SigningPolicyError("Invalid approved payment timeout.")

        self._signer = signer
        self._address = signer.address
        self._sender = normalize_address(self._address)
        self._recipient = normalize_address(recipient)
        self._amount_units = amount_units
        self._timeout_seconds = timeout_seconds
        self._used = False
        self._signed_authorization: SignedAuthorization | None = None
        self._lock = Lock()

    @property
    def address(self) -> str:
        """Return the approved Buyer wallet address."""
        return self._address

    @property
    def used(self) -> bool:
        """Indicate whether the signing attempt was consumed."""
        with self._lock:
            return self._used

    @property
    def signed_authorization(self) -> SignedAuthorization | None:
        """Return the successfully signed authorization, if available."""
        with self._lock:
            return self._signed_authorization

    def sign_typed_data(
        self,
        domain: TypedDataDomain,
        types: dict[str, list[TypedDataField]],
        primary_type: str,
        message: dict[str, Any],
    ) -> bytes:
        """Validate, sign and retain the approved authorization."""
        with self._lock:
            if self._used:
                raise SigningPolicyError(
                    "Payment signing authorization already consumed."
                )

            self._used = True

            approved_message = dict(message)

            self._validate_domain(domain)
            self._validate_types(types, primary_type)
            self._validate_message(approved_message)

            sender = normalize_address(approved_message["from"])
            recipient = normalize_address(approved_message["to"])
            amount_units = int(approved_message["value"])
            valid_after = int(approved_message["validAfter"])
            valid_before = int(approved_message["validBefore"])
            nonce = bytes(approved_message["nonce"])

            signature = self._signer.sign_typed_data(
                domain,
                types,
                primary_type,
                approved_message,
            )

            if not isinstance(signature, bytes) or len(signature) != 65:
                raise SigningPolicyError("Invalid payment signature format.")

            if signature[64] not in (27, 28):
                raise SigningPolicyError("Invalid signature recovery identifier.")

            self._signed_authorization = SignedAuthorization(
                sender=sender,
                recipient=recipient,
                amount_units=amount_units,
                valid_after=valid_after,
                valid_before=valid_before,
                nonce=nonce,
                signature=signature,
            )

            return signature

    def _validate_domain(self, domain: TypedDataDomain) -> None:
        if not isinstance(domain, TypedDataDomain):
            raise SigningPolicyError("Invalid EIP-712 domain.")

        if domain.name != "USDC" or domain.version != "2":
            raise SigningPolicyError("Untrusted EIP-712 domain.")

        if type(domain.chain_id) is not int or domain.chain_id != CHAIN_ID:
            raise SigningPolicyError("Untrusted signing network.")

        if normalize_address(domain.verifying_contract) != USDC_ADDRESS.lower():
            raise SigningPolicyError("Untrusted token contract.")

    def _validate_types(
        self,
        types: dict[str, list[TypedDataField]],
        primary_type: str,
    ) -> None:
        if primary_type != PRIMARY_TYPE:
            raise SigningPolicyError("Unsupported authorization type.")

        if set(types) != {PRIMARY_TYPE}:
            raise SigningPolicyError("Unexpected EIP-712 type definitions.")

        fields = types[PRIMARY_TYPE]

        if not isinstance(fields, list):
            raise SigningPolicyError("Invalid authorization fields.")

        if not all(isinstance(field, TypedDataField) for field in fields):
            raise SigningPolicyError("Invalid authorization field format.")

        actual_fields = tuple((field.name, field.type) for field in fields)

        if actual_fields != EXPECTED_FIELDS:
            raise SigningPolicyError("Unexpected authorization structure.")

    def _validate_message(self, message: dict[str, Any]) -> None:
        expected_keys = {name for name, _ in EXPECTED_FIELDS}

        if set(message) != expected_keys:
            raise SigningPolicyError("Unexpected authorization fields.")

        if normalize_address(message["from"]) != self._sender:
            raise SigningPolicyError("Untrusted payment sender.")

        if normalize_address(message["to"]) != self._recipient:
            raise SigningPolicyError("Untrusted payment recipient.")

        value = message["value"]

        if type(value) is not int or value != self._amount_units:
            raise SigningPolicyError("Unauthorized payment amount.")

        valid_after = message["validAfter"]
        valid_before = message["validBefore"]

        if type(valid_after) is not int or valid_after != 0:
            raise SigningPolicyError("Invalid authorization start time.")

        if type(valid_before) is not int:
            raise SigningPolicyError("Invalid authorization expiration.")

        now = int(time.time())

        if not now < valid_before <= now + self._timeout_seconds:
            raise SigningPolicyError("Unauthorized expiration window.")

        nonce = message["nonce"]

        if not isinstance(nonce, bytes) or len(nonce) != 32:
            raise SigningPolicyError("Invalid authorization nonce.")

        if nonce == bytes(32):
            raise SigningPolicyError("Zero authorization nonce.")
