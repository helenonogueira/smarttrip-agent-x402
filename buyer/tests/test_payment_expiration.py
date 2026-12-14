"""Tests for persistent payment expiration reconciliation."""

import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest
from buyer.services.payment_reconciliation import (
    PaymentReconciliationError,
    RpcCall,
)
from buyer.services.payment_trace import (
    PaymentTrace,
    PaymentTraceError,
    PaymentTraceStore,
)
from buyer.services.signing_policy import SignedAuthorization

PAYER = "0x" + "11" * 20
RECIPIENT = "0x" + "22" * 20
BLOCK_HASH = "0x" + "33" * 32
BLOCK_NUMBER = 1000


@pytest.fixture
def database_path(tmp_path: Path) -> Path:
    return tmp_path / "payments.sqlite3"


@pytest.fixture
def store(database_path: Path) -> PaymentTraceStore:
    return PaymentTraceStore(database_path)


def create_pending(
    store: PaymentTraceStore,
) -> PaymentTrace:
    signed = SignedAuthorization(
        sender=PAYER,
        recipient=RECIPIENT,
        amount_units=10_000,
        valid_after=0,
        valid_before=int(time.time()) + 300,
        nonce=b"\x01" * 32,
        signature=b"\x01" * 65,
    )

    trace = store.create_signed(
        resource_url=("http://localhost:3001/agenda/cotacoes"),
        signed=signed,
    )

    store.mark_submitted(trace.payment_id)

    return store.mark_pending(trace.payment_id)


def reconciliation_count(database_path: Path) -> int:
    with closing(sqlite3.connect(database_path)) as connection:
        return int(
            connection.execute(
                "SELECT COUNT(*) FROM payment_reconciliations"
            ).fetchone()[0]
        )


def make_rpc(
    trace: PaymentTrace,
    *,
    used: bool = False,
    expired: bool = True,
) -> RpcCall:
    timestamp = trace.valid_before + 1 if expired else trace.valid_before

    def rpc_call(
        method: str,
        params: list[object],
    ) -> object:
        if method == "eth_chainId":
            return hex(84532)

        if method == "eth_getBlockByNumber":
            assert params == ["finalized", False]

            return {
                "number": hex(BLOCK_NUMBER),
                "hash": BLOCK_HASH,
                "timestamp": hex(timestamp),
            }

        if method == "eth_call":
            assert params[1] == {
                "blockHash": BLOCK_HASH,
                "requireCanonical": True,
            }

            return "0x" + format(int(used), "064x")

        raise AssertionError(f"Unexpected RPC method: {method}")

    return rpc_call


def test_reconcile_expired_success(
    store: PaymentTraceStore,
    database_path: Path,
) -> None:
    original = create_pending(store)

    result = store.reconcile_expired(
        original.payment_id,
        rpc_call=make_rpc(original),
    )

    assert result.status == "EXPIRED"
    assert result.payment_id == original.payment_id
    assert result.amount_units == original.amount_units
    assert result.nonce == original.nonce
    assert result.payer == original.payer
    assert result.recipient == original.recipient
    assert result.transaction_hash is None
    assert result.reported_amount_units is None
    assert store.list_unresolved() == []
    assert not store.payments_blocked()
    assert reconciliation_count(database_path) == 1

    with closing(sqlite3.connect(database_path)) as connection:
        connection.row_factory = sqlite3.Row

        evidence = connection.execute(
            "SELECT * FROM payment_reconciliations"
        ).fetchone()

        assert evidence["payment_id"] == original.payment_id
        assert evidence["network"] == original.network
        assert evidence["asset"] == original.asset
        assert evidence["payer"] == original.payer
        assert evidence["nonce"] == original.nonce
        assert evidence["block_number"] == BLOCK_NUMBER
        assert evidence["block_hash"] == BLOCK_HASH
        assert evidence["authorization_used"] == 0
        assert evidence["authorization_valid_before"] == original.valid_before
        assert evidence["block_timestamp"] > original.valid_before


def test_reject_unexpired_authorization(
    store: PaymentTraceStore,
    database_path: Path,
) -> None:
    original = create_pending(store)

    with pytest.raises(PaymentReconciliationError):
        store.reconcile_expired(
            original.payment_id,
            rpc_call=make_rpc(original, expired=False),
        )

    assert store.get(original.payment_id) == original
    assert reconciliation_count(database_path) == 0


def test_reject_used_authorization(
    store: PaymentTraceStore,
    database_path: Path,
) -> None:
    original = create_pending(store)

    with pytest.raises(PaymentReconciliationError):
        store.reconcile_expired(
            original.payment_id,
            rpc_call=make_rpc(original, used=True),
        )

    assert store.get(original.payment_id) == original
    assert reconciliation_count(database_path) == 0


def test_rpc_failure_preserves_payment(
    store: PaymentTraceStore,
    database_path: Path,
) -> None:
    original = create_pending(store)

    def failing_rpc(
        method: str,
        params: list[object],
    ) -> object:
        raise TimeoutError("Simulated RPC timeout.")

    with pytest.raises(TimeoutError):
        store.reconcile_expired(
            original.payment_id,
            rpc_call=failing_rpc,
        )

    assert store.get(original.payment_id) == original
    assert reconciliation_count(database_path) == 0


def test_reject_active_financial_guard(
    store: PaymentTraceStore,
    database_path: Path,
) -> None:
    original = create_pending(store)

    with closing(sqlite3.connect(database_path)) as connection, connection:
        connection.execute(
            """
                INSERT INTO payment_execution_guard (
                    id, payment_id, created_at
                )
                VALUES (1, ?, ?)
                """,
            (
                original.payment_id,
                int(time.time()),
            ),
        )

    with pytest.raises(PaymentTraceError):
        store.reconcile_expired(
            original.payment_id,
            rpc_call=make_rpc(original),
        )

    assert store.get(original.payment_id) == original
    assert store.payments_blocked()
    assert reconciliation_count(database_path) == 0


def test_reject_concurrent_payment_change(
    store: PaymentTraceStore,
    database_path: Path,
) -> None:
    original = create_pending(store)
    normal_rpc = make_rpc(original)

    def changing_rpc(
        method: str,
        params: list[object],
    ) -> object:
        if method == "eth_call":
            with closing(sqlite3.connect(database_path)) as connection, connection:
                connection.execute(
                    """
                        UPDATE payment_traces
                        SET updated_at = updated_at + 1
                        WHERE payment_id = ?
                        """,
                    (original.payment_id,),
                )

        return normal_rpc(method, params)

    with pytest.raises(
        PaymentTraceError,
        match="Payment changed during reconciliation",
    ):
        store.reconcile_expired(
            original.payment_id,
            rpc_call=changing_rpc,
        )

    assert store.get(original.payment_id).status == "PENDING"
    assert reconciliation_count(database_path) == 0


def test_reject_repeated_reconciliation(
    store: PaymentTraceStore,
    database_path: Path,
) -> None:
    original = create_pending(store)

    first_result = store.reconcile_expired(
        original.payment_id,
        rpc_call=make_rpc(original),
    )

    with pytest.raises(PaymentReconciliationError):
        store.reconcile_expired(
            original.payment_id,
            rpc_call=make_rpc(original),
        )

    assert store.get(original.payment_id) == first_result
    assert reconciliation_count(database_path) == 1


def test_atomic_rollback_on_update_failure(
    store: PaymentTraceStore,
    database_path: Path,
) -> None:
    original = create_pending(store)

    with closing(sqlite3.connect(database_path)) as connection, connection:
        connection.execute(
            """
                CREATE TRIGGER reject_expiration
                BEFORE UPDATE OF status ON payment_traces
                WHEN NEW.status = 'EXPIRED'
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'Simulated update failure'
                    );
                END
                """
        )

    with pytest.raises(PaymentTraceError):
        store.reconcile_expired(
            original.payment_id,
            rpc_call=make_rpc(original),
        )

    assert store.get(original.payment_id) == original
    assert reconciliation_count(database_path) == 0
    assert len(store.list_unresolved()) == 1


def test_reconciliation_survives_reopening(
    store: PaymentTraceStore,
    database_path: Path,
) -> None:
    original = create_pending(store)

    store.reconcile_expired(
        original.payment_id,
        rpc_call=make_rpc(original),
    )

    reopened = PaymentTraceStore(database_path)

    assert reopened.get(original.payment_id).status == "EXPIRED"
    assert reopened.list_unresolved() == []
    assert not reopened.payments_blocked()
    assert reconciliation_count(database_path) == 1
