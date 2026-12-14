"""Tests for versioned payment database migrations."""

import sqlite3
from collections.abc import Iterator

import pytest
from buyer.services import payment_schema
from buyer.services.payment_schema import (
    PaymentSchemaError,
    initialize_payment_schema,
)

LEGACY_PAYMENT_TABLE = """
CREATE TABLE payment_traces (
    payment_id TEXT PRIMARY KEY,
    resource_url TEXT NOT NULL,
    network TEXT NOT NULL,
    asset TEXT NOT NULL,
    payer TEXT NOT NULL,
    recipient TEXT NOT NULL,
    amount_units INTEGER NOT NULL CHECK (amount_units > 0),
    nonce TEXT NOT NULL,
    valid_after INTEGER NOT NULL,
    valid_before INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN (
            'SIGNED',
            'SUBMITTED',
            'PENDING',
            'SETTLED',
            'CANCELLED'
        )
    ),
    transaction_hash TEXT UNIQUE,
    reported_amount_units INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    UNIQUE (network, asset, payer, nonce)
)
"""

LEGACY_GUARD_TABLE = """
CREATE TABLE payment_execution_guard (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    payment_id TEXT NOT NULL,
    created_at INTEGER NOT NULL
)
"""

PAYMENT_ID = "ab" * 16
NETWORK = "eip155:84532"
ASSET = "0x" + "11" * 20
PAYER = "0x" + "22" * 20
RECIPIENT = "0x" + "33" * 20
NONCE = "0x" + "44" * 32
BLOCK_HASH = "0x" + "55" * 32


@pytest.fixture
def connection() -> Iterator[sqlite3.Connection]:
    database = sqlite3.connect(":memory:")

    try:
        yield database
    finally:
        database.close()


def schema_version(connection: sqlite3.Connection) -> int:
    return int(connection.execute("PRAGMA user_version").fetchone()[0])


def table_names(
    connection: sqlite3.Connection,
) -> set[str]:
    return {
        row[0]
        for row in connection.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type = 'table'
              AND name NOT LIKE 'sqlite_%'
            """
        )
    }


def insert_payment(
    connection: sqlite3.Connection,
    *,
    payment_id: str = PAYMENT_ID,
    nonce: str = NONCE,
    status: str = "PENDING",
    amount: int = 10_000,
    transaction: str | None = None,
) -> None:
    connection.execute(
        """
        INSERT INTO payment_traces (
            payment_id,
            resource_url,
            network,
            asset,
            payer,
            recipient,
            amount_units,
            nonce,
            valid_after,
            valid_before,
            status,
            transaction_hash,
            reported_amount_units,
            created_at,
            updated_at
        )
        VALUES (
            ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
        )
        """,
        (
            payment_id,
            "http://localhost:3001/agenda/cotacoes",
            NETWORK,
            ASSET,
            PAYER,
            RECIPIENT,
            amount,
            nonce,
            0,
            1_300,
            status,
            transaction,
            None,
            1_000,
            1_001,
        ),
    )


def create_legacy_database(
    connection: sqlite3.Connection,
) -> None:
    connection.execute(LEGACY_PAYMENT_TABLE)
    connection.execute(LEGACY_GUARD_TABLE)

    insert_payment(connection)

    connection.commit()


def insert_reconciliation(
    connection: sqlite3.Connection,
    *,
    payment_id: str = PAYMENT_ID,
    block_timestamp: int = 1_400,
    authorization_used: int = 0,
    block_number: int = 100,
) -> None:
    connection.execute(
        """
        INSERT INTO payment_reconciliations (
            payment_id,
            network,
            asset,
            payer,
            nonce,
            block_number,
            block_hash,
            block_timestamp,
            authorization_valid_before,
            authorization_used,
            reconciled_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            payment_id,
            NETWORK,
            ASSET,
            PAYER,
            NONCE,
            block_number,
            BLOCK_HASH,
            block_timestamp,
            1_300,
            authorization_used,
            1_500,
        ),
    )


def test_initializes_new_database(
    connection: sqlite3.Connection,
) -> None:
    initialize_payment_schema(connection)

    assert schema_version(connection) == 1

    assert table_names(connection) == {
        "payment_traces",
        "payment_execution_guard",
        "payment_reconciliations",
    }

    assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_migrates_legacy_database(
    connection: sqlite3.Connection,
) -> None:
    create_legacy_database(connection)

    before = connection.execute("SELECT * FROM payment_traces").fetchall()

    initialize_payment_schema(connection)

    after = connection.execute("SELECT * FROM payment_traces").fetchall()

    assert schema_version(connection) == 1
    assert before == after
    assert "payment_traces_v0" not in table_names(connection)


def test_preserves_all_legacy_states(
    connection: sqlite3.Connection,
) -> None:
    create_legacy_database(connection)

    for index, status in enumerate(
        ["SIGNED", "SUBMITTED", "SETTLED", "CANCELLED"],
        start=1,
    ):
        insert_payment(
            connection,
            payment_id=f"{index:032x}",
            nonce=f"0x{index:064x}",
            status=status,
        )

    connection.commit()

    before = connection.execute(
        "SELECT * FROM payment_traces ORDER BY payment_id"
    ).fetchall()

    initialize_payment_schema(connection)

    after = connection.execute(
        "SELECT * FROM payment_traces ORDER BY payment_id"
    ).fetchall()

    assert before == after
    assert len(after) == 5


def test_preserves_active_financial_guard(
    connection: sqlite3.Connection,
) -> None:
    create_legacy_database(connection)

    connection.execute(
        """
        INSERT INTO payment_execution_guard
        VALUES (1, ?, 1000)
        """,
        (PAYMENT_ID,),
    )

    connection.commit()

    initialize_payment_schema(connection)

    assert connection.execute("SELECT * FROM payment_execution_guard").fetchall() == [
        (1, PAYMENT_ID, 1000)
    ]


def test_initialization_is_idempotent(
    connection: sqlite3.Connection,
) -> None:
    initialize_payment_schema(connection)

    insert_payment(connection)
    insert_reconciliation(connection)
    connection.commit()

    before = connection.execute("SELECT * FROM payment_reconciliations").fetchall()

    initialize_payment_schema(connection)

    assert schema_version(connection) == 1

    assert (
        connection.execute("SELECT * FROM payment_reconciliations").fetchall() == before
    )


def test_supports_expired_state(
    connection: sqlite3.Connection,
) -> None:
    initialize_payment_schema(connection)

    insert_payment(connection, status="EXPIRED")

    assert (
        connection.execute("SELECT status FROM payment_traces").fetchone()[0]
        == "EXPIRED"
    )


def test_rejects_unknown_status(
    connection: sqlite3.Connection,
) -> None:
    initialize_payment_schema(connection)

    with pytest.raises(sqlite3.IntegrityError):
        insert_payment(connection, status="UNKNOWN")


def test_preserves_nonce_uniqueness(
    connection: sqlite3.Connection,
) -> None:
    create_legacy_database(connection)

    initialize_payment_schema(connection)

    with pytest.raises(sqlite3.IntegrityError):
        insert_payment(
            connection,
            payment_id="cd" * 16,
        )


def test_preserves_transaction_uniqueness(
    connection: sqlite3.Connection,
) -> None:
    initialize_payment_schema(connection)

    transaction = "0x" + "66" * 32

    insert_payment(
        connection,
        transaction=transaction,
    )

    with pytest.raises(sqlite3.IntegrityError):
        insert_payment(
            connection,
            payment_id="cd" * 16,
            nonce="0x" + "77" * 32,
            transaction=transaction,
        )


def test_preserves_positive_amount_constraint(
    connection: sqlite3.Connection,
) -> None:
    initialize_payment_schema(connection)

    with pytest.raises(sqlite3.IntegrityError):
        insert_payment(connection, amount=0)


def test_accepts_valid_reconciliation(
    connection: sqlite3.Connection,
) -> None:
    initialize_payment_schema(connection)

    insert_payment(connection)
    insert_reconciliation(connection)

    assert (
        connection.execute("SELECT COUNT(*) FROM payment_reconciliations").fetchone()[0]
        == 1
    )


@pytest.mark.parametrize(
    "timestamp",
    [1_299, 1_300],
)
def test_rejects_nonexpired_authorization(
    connection: sqlite3.Connection,
    timestamp: int,
) -> None:
    initialize_payment_schema(connection)

    insert_payment(connection)

    with pytest.raises(sqlite3.IntegrityError):
        insert_reconciliation(
            connection,
            block_timestamp=timestamp,
        )


def test_rejects_used_authorization(
    connection: sqlite3.Connection,
) -> None:
    initialize_payment_schema(connection)

    insert_payment(connection)

    with pytest.raises(sqlite3.IntegrityError):
        insert_reconciliation(
            connection,
            authorization_used=1,
        )


def test_rejects_invalid_block_number(
    connection: sqlite3.Connection,
) -> None:
    initialize_payment_schema(connection)

    insert_payment(connection)

    with pytest.raises(sqlite3.IntegrityError):
        insert_reconciliation(
            connection,
            block_number=0,
        )


def test_rejects_orphan_reconciliation(
    connection: sqlite3.Connection,
) -> None:
    initialize_payment_schema(connection)

    with pytest.raises(sqlite3.IntegrityError):
        insert_reconciliation(connection)


def test_rejects_duplicate_reconciliation(
    connection: sqlite3.Connection,
) -> None:
    initialize_payment_schema(connection)

    insert_payment(connection)
    insert_reconciliation(connection)

    with pytest.raises(sqlite3.IntegrityError):
        insert_reconciliation(connection)


def test_prevents_deletion_of_reconciled_payment(
    connection: sqlite3.Connection,
) -> None:
    initialize_payment_schema(connection)

    insert_payment(connection)
    insert_reconciliation(connection)

    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "DELETE FROM payment_traces WHERE payment_id = ?",
            (PAYMENT_ID,),
        )


def test_rejects_unsupported_schema_version(
    connection: sqlite3.Connection,
) -> None:
    connection.execute("PRAGMA user_version = 99")

    with pytest.raises(
        PaymentSchemaError,
        match="Unsupported",
    ):
        initialize_payment_schema(connection)

    assert schema_version(connection) == 99
    assert table_names(connection) == set()


def test_rejects_incomplete_legacy_schema(
    connection: sqlite3.Connection,
) -> None:
    connection.execute(LEGACY_PAYMENT_TABLE)

    with pytest.raises(
        PaymentSchemaError,
        match="Unexpected legacy",
    ):
        initialize_payment_schema(connection)

    assert schema_version(connection) == 0
    assert table_names(connection) == {"payment_traces"}


def test_rejects_incomplete_current_schema(
    connection: sqlite3.Connection,
) -> None:
    connection.execute("PRAGMA user_version = 1")

    with pytest.raises(
        PaymentSchemaError,
        match="Incomplete",
    ):
        initialize_payment_schema(connection)


def test_rejects_active_transaction(
    connection: sqlite3.Connection,
) -> None:
    connection.execute("BEGIN")

    with pytest.raises(
        PaymentSchemaError,
        match="idle connection",
    ):
        initialize_payment_schema(connection)

    assert connection.in_transaction

    connection.rollback()


def test_rejects_unexpected_table_dependencies(
    connection: sqlite3.Connection,
) -> None:
    create_legacy_database(connection)

    connection.execute(
        """
        CREATE INDEX custom_payment_index
        ON payment_traces (status)
        """
    )

    with pytest.raises(
        PaymentSchemaError,
        match="dependencies",
    ):
        initialize_payment_schema(connection)

    assert schema_version(connection) == 0
    assert "payment_traces_v0" not in table_names(connection)


def test_rolls_back_failed_migration(
    connection: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_legacy_database(connection)

    before = connection.execute("SELECT * FROM payment_traces").fetchall()

    original_schema = connection.execute(
        """
        SELECT sql
        FROM sqlite_master
        WHERE name = 'payment_traces'
        """
    ).fetchone()[0]

    monkeypatch.setattr(
        payment_schema,
        "RECONCILIATION_TABLE",
        "INVALID SQL STATEMENT",
    )

    with pytest.raises(sqlite3.OperationalError):
        initialize_payment_schema(connection)

    assert schema_version(connection) == 0

    assert table_names(connection) == {
        "payment_traces",
        "payment_execution_guard",
    }

    assert connection.execute("SELECT * FROM payment_traces").fetchall() == before

    assert (
        connection.execute(
            """
        SELECT sql
        FROM sqlite_master
        WHERE name = 'payment_traces'
        """
        ).fetchone()[0]
        == original_schema
    )

    assert not connection.in_transaction

    assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
