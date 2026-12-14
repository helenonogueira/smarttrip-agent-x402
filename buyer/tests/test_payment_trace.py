"""Tests for persistent x402 payment trace storage."""

import sqlite3
import time
from dataclasses import replace
from pathlib import Path

import pytest
from buyer.services.payment_receipt_validator import PaymentReceipt
from buyer.services.payment_trace import (
    PaymentTrace,
    PaymentTraceError,
    PaymentTraceStore,
)
from buyer.services.payment_validator import (
    ALLOWED_NETWORK,
    USDC_ADDRESS,
)
from buyer.services.signing_policy import SignedAuthorization

BUYER = "0x" + "11" * 20
SELLER = "0x" + "22" * 20
OTHER = "0x" + "33" * 20
TRANSACTION = "0x" + "ab" * 32
RESOURCE = "http://localhost:3001/agenda/cotacoes"
AMOUNT = 10_000


@pytest.fixture
def database_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "payments.sqlite3"


@pytest.fixture
def store(database_path: Path) -> PaymentTraceStore:
    return PaymentTraceStore(database_path)


@pytest.fixture
def signed() -> SignedAuthorization:
    return SignedAuthorization(
        sender=BUYER,
        recipient=SELLER,
        amount_units=AMOUNT,
        valid_after=0,
        valid_before=int(time.time()) + 240,
        nonce=b"\x22" * 32,
        signature=b"\x11" * 64 + b"\x1b",
    )


@pytest.fixture
def receipt() -> PaymentReceipt:
    return PaymentReceipt(
        network=ALLOWED_NETWORK,
        payer=BUYER,
        transaction=TRANSACTION,
        reported_amount_units=AMOUNT,
    )


@pytest.fixture
def trace(
    store: PaymentTraceStore,
    signed: SignedAuthorization,
) -> PaymentTrace:
    return store.create_signed(
        resource_url=RESOURCE,
        signed=signed,
    )


def test_database_created(
    store: PaymentTraceStore,
    database_path: Path,
) -> None:
    assert database_path.is_file()
    assert store.list_unresolved() == []


def test_create_signed_trace(
    trace: PaymentTrace,
    signed: SignedAuthorization,
) -> None:
    assert len(trace.payment_id) == 32
    assert trace.resource_url == RESOURCE
    assert trace.network == ALLOWED_NETWORK
    assert trace.asset == USDC_ADDRESS.lower()
    assert trace.payer == BUYER
    assert trace.recipient == SELLER
    assert trace.amount_units == AMOUNT
    assert trace.nonce == "0x" + signed.nonce.hex()
    assert trace.valid_after == signed.valid_after
    assert trace.valid_before == signed.valid_before
    assert trace.status == "SIGNED"
    assert trace.transaction_hash is None
    assert trace.reported_amount_units is None
    assert trace.created_at == trace.updated_at


def test_trace_persists_after_reopening(
    database_path: Path,
    trace: PaymentTrace,
) -> None:
    reopened = PaymentTraceStore(database_path)

    assert reopened.get(trace.payment_id) == trace


def test_signature_is_not_persisted(
    database_path: Path,
    trace: PaymentTrace,
    signed: SignedAuthorization,
) -> None:
    with sqlite3.connect(database_path) as connection:
        columns = connection.execute("PRAGMA table_info(payment_traces)").fetchall()

    column_names = {column[1] for column in columns}

    assert "signature" not in column_names
    assert not hasattr(trace, "signature")
    assert signed.signature not in database_path.read_bytes()
    assert signed.signature.hex() not in repr(trace)


def test_duplicate_nonce_rejected(
    store: PaymentTraceStore,
    trace: PaymentTrace,
    signed: SignedAuthorization,
) -> None:
    with pytest.raises(
        PaymentTraceError,
        match="Duplicate",
    ):
        store.create_signed(
            resource_url=RESOURCE,
            signed=signed,
        )

    assert store.list_unresolved() == [trace]


def test_duplicate_nonce_with_address_case_change(
    store: PaymentTraceStore,
    trace: PaymentTrace,
    signed: SignedAuthorization,
) -> None:
    first = replace(
        signed,
        sender="0x" + "ab" * 20,
        nonce=b"\x44" * 32,
    )

    store.create_signed(
        resource_url=RESOURCE,
        signed=first,
    )

    second = replace(
        first,
        sender="0x" + "AB" * 20,
    )

    with pytest.raises(PaymentTraceError):
        store.create_signed(
            resource_url=RESOURCE,
            signed=second,
        )

    assert store.get(trace.payment_id) == trace


def test_distinct_nonces_allowed(
    store: PaymentTraceStore,
    trace: PaymentTrace,
    signed: SignedAuthorization,
) -> None:
    second = store.create_signed(
        resource_url=RESOURCE,
        signed=replace(
            signed,
            nonce=b"\x33" * 32,
        ),
    )

    assert second.payment_id != trace.payment_id
    assert second.nonce != trace.nonce
    assert len(store.list_unresolved()) == 2


@pytest.mark.parametrize(
    "amount",
    [0, -1, True, 50_000],
)
def test_invalid_trace_amount(
    store: PaymentTraceStore,
    signed: SignedAuthorization,
    amount: int,
) -> None:
    with pytest.raises(PaymentTraceError):
        store.create_signed(
            resource_url=RESOURCE,
            signed=replace(
                signed,
                amount_units=amount,
            ),
        )


@pytest.mark.parametrize(
    "nonce",
    [
        b"",
        b"\x00" * 32,
        b"\x11" * 31,
        b"\x11" * 33,
    ],
)
def test_invalid_trace_nonce(
    store: PaymentTraceStore,
    signed: SignedAuthorization,
    nonce: bytes,
) -> None:
    with pytest.raises(PaymentTraceError):
        store.create_signed(
            resource_url=RESOURCE,
            signed=replace(
                signed,
                nonce=nonce,
            ),
        )


def test_expired_authorization_rejected(
    store: PaymentTraceStore,
    signed: SignedAuthorization,
) -> None:
    with pytest.raises(
        PaymentTraceError,
        match="expired",
    ):
        store.create_signed(
            resource_url=RESOURCE,
            signed=replace(
                signed,
                valid_before=int(time.time()) - 1,
            ),
        )


def test_unknown_payment_id(
    store: PaymentTraceStore,
) -> None:
    with pytest.raises(
        PaymentTraceError,
        match="not found",
    ):
        store.get("unknown")


def test_mark_submitted(
    store: PaymentTraceStore,
    trace: PaymentTrace,
) -> None:
    submitted = store.mark_submitted(trace.payment_id)

    assert submitted.status == "SUBMITTED"
    assert submitted.nonce == trace.nonce


def test_submission_after_expiration_rejected(
    store: PaymentTraceStore,
    trace: PaymentTrace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "buyer.services.payment_trace.time.time",
        lambda: float(trace.valid_before),
    )

    with pytest.raises(
        PaymentTraceError,
        match="expired",
    ):
        store.mark_submitted(trace.payment_id)

    assert store.get(trace.payment_id).status == "SIGNED"


def test_mark_pending(
    store: PaymentTraceStore,
    trace: PaymentTrace,
) -> None:
    store.mark_submitted(trace.payment_id)

    pending = store.mark_pending(trace.payment_id)

    assert pending.status == "PENDING"
    assert pending.transaction_hash is None
    assert pending.amount_units == AMOUNT


def test_pending_survives_process_restart(
    store: PaymentTraceStore,
    trace: PaymentTrace,
    database_path: Path,
) -> None:
    store.mark_submitted(trace.payment_id)
    store.mark_pending(trace.payment_id)

    reopened = PaymentTraceStore(database_path)

    pending = reopened.get(trace.payment_id)

    assert pending.status == "PENDING"
    assert pending.nonce == trace.nonce
    assert reopened.list_unresolved() == [pending]


def test_mark_cancelled(
    store: PaymentTraceStore,
    trace: PaymentTrace,
) -> None:
    cancelled = store.mark_cancelled(trace.payment_id)

    assert cancelled.status == "CANCELLED"
    assert store.list_unresolved() == []


def test_mark_settled(
    store: PaymentTraceStore,
    trace: PaymentTrace,
    receipt: PaymentReceipt,
) -> None:
    store.mark_submitted(trace.payment_id)

    settled = store.mark_settled(
        trace.payment_id,
        receipt,
    )

    assert settled.status == "SETTLED"
    assert settled.transaction_hash == TRANSACTION
    assert settled.reported_amount_units == AMOUNT
    assert store.list_unresolved() == []


def test_settlement_without_reported_amount(
    store: PaymentTraceStore,
    trace: PaymentTrace,
    receipt: PaymentReceipt,
) -> None:
    store.mark_submitted(trace.payment_id)

    settled = store.mark_settled(
        trace.payment_id,
        replace(
            receipt,
            reported_amount_units=None,
        ),
    )

    assert settled.status == "SETTLED"
    assert settled.reported_amount_units is None
    assert settled.amount_units == AMOUNT


@pytest.mark.parametrize(
    "field",
    ["network", "payer", "amount"],
)
def test_mismatched_receipt_rejected(
    store: PaymentTraceStore,
    trace: PaymentTrace,
    receipt: PaymentReceipt,
    field: str,
) -> None:
    store.mark_submitted(trace.payment_id)

    if field == "network":
        invalid = replace(
            receipt,
            network="eip155:8453",
        )
    elif field == "payer":
        invalid = replace(
            receipt,
            payer=OTHER,
        )
    else:
        invalid = replace(
            receipt,
            reported_amount_units=30_000,
        )

    with pytest.raises(PaymentTraceError):
        store.mark_settled(
            trace.payment_id,
            invalid,
        )

    assert store.get(trace.payment_id).status == "SUBMITTED"


@pytest.mark.parametrize(
    "transaction",
    ["invalid", "0x" + "00" * 32],
)
def test_invalid_transaction_rejected(
    store: PaymentTraceStore,
    trace: PaymentTrace,
    receipt: PaymentReceipt,
    transaction: str,
) -> None:
    store.mark_submitted(trace.payment_id)

    with pytest.raises(PaymentTraceError):
        store.mark_settled(
            trace.payment_id,
            replace(
                receipt,
                transaction=transaction,
            ),
        )


def test_duplicate_transaction_rejected(
    store: PaymentTraceStore,
    trace: PaymentTrace,
    signed: SignedAuthorization,
    receipt: PaymentReceipt,
) -> None:
    store.mark_submitted(trace.payment_id)
    store.mark_settled(
        trace.payment_id,
        receipt,
    )

    second = store.create_signed(
        resource_url=RESOURCE,
        signed=replace(
            signed,
            nonce=b"\x33" * 32,
        ),
    )

    store.mark_submitted(second.payment_id)

    with pytest.raises(
        PaymentTraceError,
        match="already recorded",
    ):
        store.mark_settled(
            second.payment_id,
            receipt,
        )

    assert store.get(second.payment_id).status == "SUBMITTED"


@pytest.mark.parametrize(
    ("initial", "operation"),
    [
        ("SIGNED", "pending"),
        ("SIGNED", "settled"),
        ("SUBMITTED", "submitted"),
        ("SUBMITTED", "cancelled"),
        ("PENDING", "submitted"),
        ("PENDING", "cancelled"),
        ("PENDING", "pending"),
        ("PENDING", "settled"),
        ("CANCELLED", "submitted"),
        ("CANCELLED", "pending"),
        ("CANCELLED", "settled"),
        ("SETTLED", "submitted"),
        ("SETTLED", "pending"),
        ("SETTLED", "cancelled"),
        ("SETTLED", "settled"),
    ],
)
def test_invalid_state_transitions(
    store: PaymentTraceStore,
    trace: PaymentTrace,
    receipt: PaymentReceipt,
    initial: str,
    operation: str,
) -> None:
    payment_id = trace.payment_id

    if initial == "CANCELLED":
        store.mark_cancelled(payment_id)

    elif initial in (
        "SUBMITTED",
        "PENDING",
        "SETTLED",
    ):
        store.mark_submitted(payment_id)

        if initial == "PENDING":
            store.mark_pending(payment_id)

        elif initial == "SETTLED":
            store.mark_settled(
                payment_id,
                receipt,
            )

    with pytest.raises(PaymentTraceError):
        if operation == "submitted":
            store.mark_submitted(payment_id)

        elif operation == "pending":
            store.mark_pending(payment_id)

        elif operation == "cancelled":
            store.mark_cancelled(payment_id)

        else:
            store.mark_settled(
                payment_id,
                receipt,
            )

    assert store.get(payment_id).status == initial


def test_list_unresolved_excludes_terminal_states(
    store: PaymentTraceStore,
    signed: SignedAuthorization,
    receipt: PaymentReceipt,
) -> None:
    traces: list[PaymentTrace] = []

    for index in range(1, 6):
        traces.append(
            store.create_signed(
                resource_url=RESOURCE,
                signed=replace(
                    signed,
                    nonce=bytes([index]) * 32,
                ),
            )
        )

    store.mark_submitted(traces[1].payment_id)

    store.mark_submitted(traces[2].payment_id)
    store.mark_pending(traces[2].payment_id)

    store.mark_cancelled(traces[3].payment_id)

    store.mark_submitted(traces[4].payment_id)
    store.mark_settled(
        traces[4].payment_id,
        receipt,
    )

    unresolved = store.list_unresolved()

    assert {item.status for item in unresolved} == {
        "SIGNED",
        "SUBMITTED",
        "PENDING",
    }

    assert {item.payment_id for item in unresolved} == {
        item.payment_id for item in traces[:3]
    }


def test_financial_guard_lifecycle(
    store: PaymentTraceStore,
    trace: PaymentTrace,
    receipt: PaymentReceipt,
    database_path: Path,
) -> None:
    assert store.payments_blocked() is False

    store.mark_submitted(trace.payment_id)
    store.block_payments(trace.payment_id)

    assert store.payments_blocked() is True

    reopened = PaymentTraceStore(database_path)

    assert reopened.payments_blocked() is True

    store.mark_settled(trace.payment_id, receipt)

    assert store.payments_blocked() is True

    store.unblock_payments(trace.payment_id)

    assert store.payments_blocked() is False
    assert reopened.payments_blocked() is False
    assert store.list_unresolved() == []


def test_financial_guard_rejects_unknown_payment(
    store: PaymentTraceStore,
) -> None:
    with pytest.raises(
        PaymentTraceError,
        match="Invalid payment",
    ):
        store.block_payments("unknown")

    assert store.payments_blocked() is False


@pytest.mark.parametrize(
    "status",
    ["SIGNED", "PENDING", "SETTLED", "CANCELLED"],
)
def test_financial_guard_rejects_invalid_state(
    store: PaymentTraceStore,
    trace: PaymentTrace,
    receipt: PaymentReceipt,
    status: str,
) -> None:
    payment_id = trace.payment_id

    if status == "CANCELLED":
        store.mark_cancelled(payment_id)

    elif status in ("PENDING", "SETTLED"):
        store.mark_submitted(payment_id)

        if status == "PENDING":
            store.mark_pending(payment_id)

        else:
            store.mark_settled(payment_id, receipt)

    with pytest.raises(
        PaymentTraceError,
        match="Invalid payment",
    ):
        store.block_payments(payment_id)

    assert store.payments_blocked() is False
    assert store.get(payment_id).status == status


def test_financial_guard_rejects_duplicate(
    store: PaymentTraceStore,
    trace: PaymentTrace,
    signed: SignedAuthorization,
    receipt: PaymentReceipt,
) -> None:
    store.mark_submitted(trace.payment_id)
    store.block_payments(trace.payment_id)

    second = store.create_signed(
        resource_url=RESOURCE,
        signed=replace(
            signed,
            nonce=b"\x33" * 32,
        ),
    )

    store.mark_submitted(second.payment_id)

    with pytest.raises(
        PaymentTraceError,
        match="already active",
    ):
        store.block_payments(second.payment_id)

    assert store.payments_blocked() is True

    store.mark_settled(trace.payment_id, receipt)
    store.unblock_payments(trace.payment_id)

    assert store.payments_blocked() is False


@pytest.mark.parametrize(
    "status",
    ["SUBMITTED", "PENDING"],
)
def test_financial_guard_rejects_premature_release(
    store: PaymentTraceStore,
    trace: PaymentTrace,
    status: str,
) -> None:
    store.mark_submitted(trace.payment_id)
    store.block_payments(trace.payment_id)

    if status == "PENDING":
        store.mark_pending(trace.payment_id)

    with pytest.raises(
        PaymentTraceError,
        match="Invalid financial execution guard release",
    ):
        store.unblock_payments(trace.payment_id)

    assert store.payments_blocked() is True
    assert store.get(trace.payment_id).status == status


def test_financial_guard_rejects_wrong_payment_release(
    store: PaymentTraceStore,
    trace: PaymentTrace,
    signed: SignedAuthorization,
    receipt: PaymentReceipt,
) -> None:
    store.mark_submitted(trace.payment_id)
    store.block_payments(trace.payment_id)

    second = store.create_signed(
        resource_url=RESOURCE,
        signed=replace(
            signed,
            nonce=b"\x33" * 32,
        ),
    )

    store.mark_submitted(second.payment_id)

    store.mark_settled(
        second.payment_id,
        replace(
            receipt,
            transaction="0x" + "cd" * 32,
        ),
    )

    with pytest.raises(
        PaymentTraceError,
        match="Invalid financial execution guard release",
    ):
        store.unblock_payments(second.payment_id)

    assert store.payments_blocked() is True

    store.mark_settled(trace.payment_id, receipt)
    store.unblock_payments(trace.payment_id)

    assert store.payments_blocked() is False


def test_financial_guard_rejects_missing_guard_release(
    store: PaymentTraceStore,
    trace: PaymentTrace,
    receipt: PaymentReceipt,
) -> None:
    store.mark_submitted(trace.payment_id)
    store.mark_settled(trace.payment_id, receipt)

    assert store.payments_blocked() is False

    with pytest.raises(
        PaymentTraceError,
        match="Invalid financial execution guard release",
    ):
        store.unblock_payments(trace.payment_id)

    assert store.payments_blocked() is False
