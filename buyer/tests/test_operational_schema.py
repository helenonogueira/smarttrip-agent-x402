"""Tests for the integrated SmartTrip operational schema."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from buyer.services.operational_schema import (
    APPLICATION_ID,
    EXPECTED_INDEXES,
    EXPECTED_TABLES,
    OPERATIONAL_SCHEMA_VERSION,
    OperationalSchemaError,
    initialize_operational_schema,
)
from buyer.services.payment_schema import initialize_payment_schema


@pytest.fixture
def connection() -> Iterator[sqlite3.Connection]:
    database = sqlite3.connect(":memory:")

    try:
        yield database
    finally:
        database.close()


@pytest.fixture
def initialized(
    connection: sqlite3.Connection,
) -> sqlite3.Connection:
    initialize_operational_schema(connection)

    return connection


def insert_task(
    connection: sqlite3.Connection,
    task_id: str = "task-001",
) -> None:
    connection.execute(
        """
        INSERT INTO tasks (
            task_id,
            user_id,
            prompt,
            status,
            budget_limit_units,
            confirmed_units,
            pending_units,
            created_at,
            updated_at
        )
        VALUES (?, 'user-001', 'Plan a trip.',
                'RUNNING', 50000, 0, 0, 1, 1)
        """,
        (task_id,),
    )


def insert_reservation(
    connection: sqlite3.Connection,
    *,
    reservation_id: str = "reservation-001",
    task_id: str = "task-001",
    amount: int = 10_000,
    status: str = "RESERVED",
) -> None:
    connection.execute(
        """
        INSERT INTO payment_reservations (
            reservation_id,
            task_id,
            amount_units,
            status,
            created_at,
            updated_at
        )
        VALUES (?, ?, ?, ?, 1, 1)
        """,
        (
            reservation_id,
            task_id,
            amount,
            status,
        ),
    )


def test_creates_expected_tables(
    initialized: sqlite3.Connection,
) -> None:
    tables = {
        row[0]
        for row in initialized.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type = 'table'
              AND name NOT LIKE 'sqlite_%'
            """
        )
    }

    assert tables == EXPECTED_TABLES


def test_creates_expected_indexes(
    initialized: sqlite3.Connection,
) -> None:
    indexes = {
        row[0]
        for row in initialized.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type = 'index'
              AND sql IS NOT NULL
            """
        )
    }

    assert indexes == EXPECTED_INDEXES


def test_sets_application_identifier(
    initialized: sqlite3.Connection,
) -> None:
    result = initialized.execute("PRAGMA application_id").fetchone()[0]

    assert result == APPLICATION_ID


def test_sets_schema_version(
    initialized: sqlite3.Connection,
) -> None:
    result = initialized.execute("PRAGMA user_version").fetchone()[0]

    assert result == OPERATIONAL_SCHEMA_VERSION


def test_enables_foreign_keys(
    initialized: sqlite3.Connection,
) -> None:
    assert initialized.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_initialization_is_idempotent(
    initialized: sqlite3.Connection,
) -> None:
    insert_task(initialized)
    initialized.commit()

    initialize_operational_schema(initialized)

    count = initialized.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]

    assert count == 1


def test_rejects_existing_transaction(
    connection: sqlite3.Connection,
) -> None:
    connection.execute("BEGIN")

    with pytest.raises(
        OperationalSchemaError,
        match="idle connection",
    ):
        initialize_operational_schema(connection)

    assert connection.in_transaction

    connection.rollback()


def test_rejects_legacy_payment_database(
    connection: sqlite3.Connection,
) -> None:
    initialize_payment_schema(connection)

    with pytest.raises(
        OperationalSchemaError,
        match="not SmartTrip operational storage",
    ):
        initialize_operational_schema(connection)

    tables = {
        row[0]
        for row in connection.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type = 'table'
            """
        )
    }

    assert tables == {
        "payment_traces",
        "payment_execution_guard",
        "payment_reconciliations",
    }


def test_rejects_unexpected_existing_database(
    connection: sqlite3.Connection,
) -> None:
    connection.execute("CREATE TABLE unrelated (id INTEGER)")
    connection.commit()

    with pytest.raises(
        OperationalSchemaError,
        match="Unexpected existing database",
    ):
        initialize_operational_schema(connection)


def test_rejects_unexpected_existing_view(
    connection: sqlite3.Connection,
) -> None:
    connection.execute("CREATE VIEW unrelated AS SELECT 1")
    connection.commit()

    with pytest.raises(
        OperationalSchemaError,
        match="Unexpected existing database",
    ):
        initialize_operational_schema(connection)


def test_rejects_unsupported_schema_version(
    initialized: sqlite3.Connection,
) -> None:
    initialized.execute("PRAGMA user_version = 999")

    with pytest.raises(
        OperationalSchemaError,
        match="Unsupported operational schema",
    ):
        initialize_operational_schema(initialized)


def test_rejects_missing_table(
    initialized: sqlite3.Connection,
) -> None:
    initialized.execute("DROP TABLE payment_reconciliations")
    initialized.commit()

    with pytest.raises(
        OperationalSchemaError,
        match="Incomplete operational database",
    ):
        initialize_operational_schema(initialized)


def test_rejects_missing_index(
    initialized: sqlite3.Connection,
) -> None:
    initialized.execute("DROP INDEX one_active_payment_reservation")
    initialized.commit()

    with pytest.raises(
        OperationalSchemaError,
        match="Invalid operational database indexes",
    ):
        initialize_operational_schema(initialized)


def test_reservation_requires_existing_task(
    initialized: sqlite3.Connection,
) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        insert_reservation(
            initialized,
            task_id="unknown-task",
        )


def test_reservation_accepts_valid_task(
    initialized: sqlite3.Connection,
) -> None:
    insert_task(initialized)
    insert_reservation(initialized)

    row = initialized.execute(
        """
        SELECT task_id, amount_units, status
        FROM payment_reservations
        """
    ).fetchone()

    assert row == (
        "task-001",
        10_000,
        "RESERVED",
    )


@pytest.mark.parametrize(
    "amount",
    [0, -1],
)
def test_rejects_invalid_reservation_amount(
    initialized: sqlite3.Connection,
    amount: int,
) -> None:
    insert_task(initialized)

    with pytest.raises(sqlite3.IntegrityError):
        insert_reservation(
            initialized,
            amount=amount,
        )


def test_rejects_invalid_reservation_status(
    initialized: sqlite3.Connection,
) -> None:
    insert_task(initialized)

    with pytest.raises(sqlite3.IntegrityError):
        insert_reservation(
            initialized,
            status="INVALID",
        )


def test_confirmed_reservation_requires_payment(
    initialized: sqlite3.Connection,
) -> None:
    insert_task(initialized)

    with pytest.raises(sqlite3.IntegrityError):
        insert_reservation(
            initialized,
            status="CONFIRMED",
        )


def test_only_one_active_reservation_is_allowed(
    initialized: sqlite3.Connection,
) -> None:
    insert_task(initialized)
    insert_reservation(initialized)

    with pytest.raises(sqlite3.IntegrityError):
        insert_reservation(
            initialized,
            reservation_id="reservation-002",
        )


def test_active_reservation_blocks_other_tasks(
    initialized: sqlite3.Connection,
) -> None:
    insert_task(initialized, "task-001")
    insert_task(initialized, "task-002")

    insert_reservation(initialized)

    with pytest.raises(sqlite3.IntegrityError):
        insert_reservation(
            initialized,
            reservation_id="reservation-002",
            task_id="task-002",
        )


def test_released_reservation_allows_new_reservation(
    initialized: sqlite3.Connection,
) -> None:
    insert_task(initialized)

    insert_reservation(
        initialized,
        status="RELEASED",
    )

    insert_reservation(
        initialized,
        reservation_id="reservation-002",
    )

    count = initialized.execute(
        """
        SELECT COUNT(*)
        FROM payment_reservations
        """
    ).fetchone()[0]

    assert count == 2


def test_task_with_reservation_cannot_be_deleted(
    initialized: sqlite3.Connection,
) -> None:
    insert_task(initialized)
    insert_reservation(initialized)

    with pytest.raises(sqlite3.IntegrityError):
        initialized.execute(
            "DELETE FROM tasks WHERE task_id = ?",
            ("task-001",),
        )


def test_foreign_key_check_passes(
    initialized: sqlite3.Connection,
) -> None:
    insert_task(initialized)
    insert_reservation(initialized)

    assert initialized.execute("PRAGMA foreign_key_check").fetchall() == []


def test_database_integrity(
    initialized: sqlite3.Connection,
) -> None:
    assert initialized.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_schema_persists_after_reopening(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "operational.sqlite3"

    first = sqlite3.connect(database_path)

    try:
        initialize_operational_schema(first)
        insert_task(first)
        insert_reservation(first)
        first.commit()
    finally:
        first.close()

    second = sqlite3.connect(database_path)

    try:
        initialize_operational_schema(second)

        count = second.execute(
            """
            SELECT COUNT(*)
            FROM payment_reservations
            """
        ).fetchone()[0]

        assert count == 1
    finally:
        second.close()
