"""Read-only on-chain verification of expired x402 authorizations."""

import re
from collections.abc import Callable
from dataclasses import dataclass

from eth_utils.crypto import keccak

from buyer.services.payment_trace import PaymentTrace
from buyer.services.payment_validator import (
    ALLOWED_NETWORK,
    USDC_ADDRESS,
)

CHAIN_ID = 84532

AUTHORIZATION_STATE_SELECTOR = keccak(text="authorizationState(address,bytes32)")[
    :4
].hex()

RpcCall = Callable[[str, list[object]], object]


class PaymentReconciliationError(RuntimeError):
    """Raised when expiration cannot be safely established."""


@dataclass(frozen=True)
class ExpirationEvidence:
    """Evidence obtained from a finalized blockchain state."""

    payment_id: str
    network: str
    asset: str
    payer: str
    nonce: str
    block_number: int
    block_hash: str
    block_timestamp: int
    authorization_valid_before: int
    authorization_used: bool


def _parse_quantity(value: object) -> int:
    """Decode a canonical JSON-RPC hexadecimal quantity."""

    if (
        not isinstance(value, str)
        or re.fullmatch(
            r"0x(?:0|[1-9a-fA-F][0-9a-fA-F]*)",
            value,
        )
        is None
    ):
        raise PaymentReconciliationError("Invalid blockchain quantity.")

    return int(value, 16)


def _validate_trace(trace: PaymentTrace) -> None:
    """Reject unsupported or inconsistent payment traces."""

    if trace.status not in ("PENDING", "SUBMITTED"):
        raise PaymentReconciliationError("Payment is not eligible for reconciliation.")

    if trace.network != ALLOWED_NETWORK:
        raise PaymentReconciliationError("Unexpected payment network.")

    if trace.asset.lower() != USDC_ADDRESS.lower():
        raise PaymentReconciliationError("Unexpected payment asset.")

    if (
        re.fullmatch(r"0x[0-9a-fA-F]{40}", trace.payer) is None
        or int(trace.payer, 16) == 0
    ):
        raise PaymentReconciliationError("Invalid payment payer.")

    if (
        re.fullmatch(r"0x[0-9a-fA-F]{64}", trace.nonce) is None
        or int(trace.nonce, 16) == 0
    ):
        raise PaymentReconciliationError("Invalid authorization nonce.")

    if (
        type(trace.valid_before) is not int
        or trace.valid_before <= trace.valid_after
        or trace.valid_before <= 0
    ):
        raise PaymentReconciliationError("Invalid authorization expiration.")

    if trace.transaction_hash is not None or trace.reported_amount_units is not None:
        raise PaymentReconciliationError(
            "Payment already contains settlement metadata."
        )


def verify_expired_authorization(
    *,
    trace: PaymentTrace,
    rpc_call: RpcCall,
) -> ExpirationEvidence:
    """Verify an unused authorization at a finalized block."""

    _validate_trace(trace)

    chain_id = _parse_quantity(rpc_call("eth_chainId", []))

    if chain_id != CHAIN_ID:
        raise PaymentReconciliationError("Unexpected blockchain chain ID.")

    block = rpc_call(
        "eth_getBlockByNumber",
        ["finalized", False],
    )

    if not isinstance(block, dict):
        raise PaymentReconciliationError("Finalized block unavailable.")

    block_number = _parse_quantity(block.get("number"))
    block_timestamp = _parse_quantity(block.get("timestamp"))
    block_hash = block.get("hash")

    if block_number <= 0:
        raise PaymentReconciliationError("Invalid finalized block number.")

    if (
        not isinstance(block_hash, str)
        or re.fullmatch(
            r"0x[0-9a-fA-F]{64}",
            block_hash,
        )
        is None
        or int(block_hash, 16) == 0
    ):
        raise PaymentReconciliationError("Invalid finalized block hash.")

    if block_timestamp <= trace.valid_before:
        raise PaymentReconciliationError(
            "Authorization has not expired at the finalized block."
        )

    payer = trace.payer.removeprefix("0x").zfill(64)
    nonce = trace.nonce.removeprefix("0x")

    call_data = "0x" + AUTHORIZATION_STATE_SELECTOR + payer + nonce

    result = rpc_call(
        "eth_call",
        [
            {
                "to": USDC_ADDRESS,
                "data": call_data,
            },
            {
                "blockHash": block_hash,
                "requireCanonical": True,
            },
        ],
    )

    if (
        not isinstance(result, str)
        or re.fullmatch(
            r"0x[0-9a-fA-F]{64}",
            result,
        )
        is None
    ):
        raise PaymentReconciliationError("Invalid authorization state response.")

    authorization_state = int(result, 16)

    if authorization_state not in (0, 1):
        raise PaymentReconciliationError("Invalid authorization state value.")

    if authorization_state != 0:
        raise PaymentReconciliationError(
            "Authorization has already been used or cancelled."
        )

    return ExpirationEvidence(
        payment_id=trace.payment_id,
        network=trace.network,
        asset=trace.asset.lower(),
        payer=trace.payer.lower(),
        nonce=trace.nonce.lower(),
        block_number=block_number,
        block_hash=block_hash.lower(),
        block_timestamp=block_timestamp,
        authorization_valid_before=trace.valid_before,
        authorization_used=False,
    )
