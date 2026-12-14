"""Essential tests for on-chain payment reconciliation."""


from dataclasses import replace
from typing import TypedDict
from unittest.mock import Mock

import pytest
from buyer.services.payment_reconciliation import (
    AUTHORIZATION_STATE_SELECTOR,
    PaymentReconciliationError,
    verify_expired_authorization,
)
from buyer.services.payment_trace import PaymentTrace
from buyer.services.payment_validator import (
    ALLOWED_NETWORK,
    USDC_ADDRESS,
)


class PaymentTraceChanges(TypedDict, total=False):
    network: str
    asset: str
    payer: str
    nonce: str
    valid_before: int
    transaction_hash: str | None
    reported_amount_units: int | None


PAYER = "0x" + "11" * 20
RECIPIENT = "0x" + "22" * 20
NONCE = "0x" + "33" * 32
BLOCK_HASH = "0x" + "44" * 32

UNUSED_AUTHORIZATION = "0x" + "00" * 32
USED_AUTHORIZATION = "0x" + "00" * 31 + "01"

FINALIZED_BLOCK = {
    "number": hex(100),
    "timestamp": hex(1400),
    "hash": BLOCK_HASH,
}


@pytest.fixture
def trace() -> PaymentTrace:
    return PaymentTrace(
        payment_id="ab" * 16,
        resource_url="http://localhost:3001/agenda/cotacoes",
        network=ALLOWED_NETWORK,
        asset=USDC_ADDRESS.lower(),
        payer=PAYER,
        recipient=RECIPIENT,
        amount_units=10_000,
        nonce=NONCE,
        valid_after=0,
        valid_before=1300,
        status="PENDING",
        transaction_hash=None,
        reported_amount_units=None,
        created_at=1000,
        updated_at=1001,
    )


def make_rpc(
    *,
    chain_id: object = hex(84532),
    block: object = FINALIZED_BLOCK,
    authorization: object = UNUSED_AUTHORIZATION,
) -> Mock:
    return Mock(
        side_effect=[
            chain_id,
            block,
            authorization,
        ]
    )


def test_verifies_expired_unused_authorization(
    trace: PaymentTrace,
) -> None:
    rpc = make_rpc()

    evidence = verify_expired_authorization(
        trace=trace,
        rpc_call=rpc,
    )

    assert evidence.payment_id == trace.payment_id
    assert evidence.network == ALLOWED_NETWORK
    assert evidence.asset == USDC_ADDRESS.lower()
    assert evidence.payer == PAYER
    assert evidence.nonce == NONCE
    assert evidence.block_number == 100
    assert evidence.block_hash == BLOCK_HASH
    assert evidence.block_timestamp == 1400
    assert evidence.authorization_valid_before == 1300
    assert evidence.authorization_used is False

    assert rpc.call_count == 3

    assert rpc.call_args_list[0].args == (
        "eth_chainId",
        [],
    )

    assert rpc.call_args_list[1].args == (
        "eth_getBlockByNumber",
        ["finalized", False],
    )

    expected_data = (
        "0x"
        + AUTHORIZATION_STATE_SELECTOR
        + PAYER.removeprefix("0x").zfill(64)
        + NONCE.removeprefix("0x")
    )

    rpc.assert_called_with(
        "eth_call",
        [
            {
                "to": USDC_ADDRESS,
                "data": expected_data,
            },
            {
                "blockHash": BLOCK_HASH,
                "requireCanonical": True,
            },
        ],
    )


def test_accepts_submitted_authorization(
    trace: PaymentTrace,
) -> None:
    evidence = verify_expired_authorization(
        trace=replace(trace, status="SUBMITTED"),
        rpc_call=make_rpc(),
    )

    assert evidence.authorization_used is False


@pytest.mark.parametrize(
    "status",
    ["SIGNED", "SETTLED", "CANCELLED", "EXPIRED"],
)
def test_rejects_ineligible_status(
    trace: PaymentTrace,
    status: str,
) -> None:
    rpc = make_rpc()

    with pytest.raises(PaymentReconciliationError):
        verify_expired_authorization(
            trace=replace(trace, status=status),
            rpc_call=rpc,
        )

    rpc.assert_not_called()


@pytest.mark.parametrize(
    "changes",
    [
        {"network": "eip155:1"},
        {"asset": "0x" + "55" * 20},
        {"payer": "invalid-address"},
        {"payer": "0x" + "00" * 20},
        {"nonce": "invalid-nonce"},
        {"nonce": "0x" + "00" * 32},
        {"valid_before": 0},
        {"transaction_hash": "0x" + "66" * 32},
        {"reported_amount_units": 10_000},
    ],
)
def test_rejects_invalid_trace(
    trace: PaymentTrace,
    changes: PaymentTraceChanges,
) -> None:
    rpc = make_rpc()

    with pytest.raises(PaymentReconciliationError):
        verify_expired_authorization(
            trace=replace(trace, **changes),
            rpc_call=rpc,
        )

    rpc.assert_not_called()

    with pytest.raises(PaymentReconciliationError):
        verify_expired_authorization(
            trace=replace(trace, **changes),
            rpc_call=rpc,
        )

    rpc.assert_not_called()


@pytest.mark.parametrize(
    "chain_id",
    ["0x1", "invalid", None, 84532],
)
def test_rejects_invalid_chain(
    trace: PaymentTrace,
    chain_id: object,
) -> None:
    rpc = make_rpc(chain_id=chain_id)

    with pytest.raises(PaymentReconciliationError):
        verify_expired_authorization(
            trace=trace,
            rpc_call=rpc,
        )

    assert rpc.call_count == 1


@pytest.mark.parametrize(
    "timestamp",
    [1299, 1300],
)
def test_rejects_nonexpired_authorization(
    trace: PaymentTrace,
    timestamp: int,
) -> None:
    rpc = make_rpc(
        block={
            **FINALIZED_BLOCK,
            "timestamp": hex(timestamp),
        }
    )

    with pytest.raises(
        PaymentReconciliationError,
        match="has not expired",
    ):
        verify_expired_authorization(
            trace=trace,
            rpc_call=rpc,
        )

    assert rpc.call_count == 2


@pytest.mark.parametrize(
    "block",
    [
        None,
        {},
        {**FINALIZED_BLOCK, "number": "0x0"},
        {**FINALIZED_BLOCK, "hash": "invalid"},
        {**FINALIZED_BLOCK, "hash": "0x" + "00" * 32},
        {**FINALIZED_BLOCK, "timestamp": "invalid"},
    ],
)
def test_rejects_invalid_finalized_block(
    trace: PaymentTrace,
    block: object,
) -> None:
    rpc = make_rpc(block=block)

    with pytest.raises(PaymentReconciliationError):
        verify_expired_authorization(
            trace=trace,
            rpc_call=rpc,
        )

    assert rpc.call_count == 2


def test_rejects_used_authorization(
    trace: PaymentTrace,
) -> None:
    rpc = make_rpc(
        authorization=USED_AUTHORIZATION,
    )

    with pytest.raises(
        PaymentReconciliationError,
        match="used or cancelled",
    ):
        verify_expired_authorization(
            trace=trace,
            rpc_call=rpc,
        )


@pytest.mark.parametrize(
    "authorization",
    [
        None,
        "0x0",
        "invalid",
        "0x" + "00" * 31 + "02",
    ],
)
def test_rejects_invalid_authorization_response(
    trace: PaymentTrace,
    authorization: object,
) -> None:
    with pytest.raises(PaymentReconciliationError):
        verify_expired_authorization(
            trace=trace,
            rpc_call=make_rpc(
                authorization=authorization,
            ),
        )


def test_rpc_failure_prevents_reconciliation(
    trace: PaymentTrace,
) -> None:
    rpc = Mock(side_effect=TimeoutError("RPC unavailable."))

    with pytest.raises(TimeoutError):
        verify_expired_authorization(
            trace=trace,
            rpc_call=rpc,
        )

    assert rpc.call_count == 1
