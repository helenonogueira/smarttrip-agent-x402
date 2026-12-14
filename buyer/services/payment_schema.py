"""Versioned SQLite schema for SmartTrip payment traces."""

import sqlite3

SCHEMA_VERSION = 1

PAYMENT_COLUMNS = """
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
"""

PAYMENT_TABLE = """
CREATE TABLE IF NOT EXISTS payment_traces (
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
            'CANCELLED',
            'EXPIRED'
        )
    ),
    transaction_hash TEXT UNIQUE,
    reported_amount_units INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    UNIQUE (network, asset, payer, nonce)
)
"""

GUARD_TABLE = """
CREATE TABLE IF NOT EXISTS payment_execution_guard (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    payment_id TEXT NOT NULL,
    created_at INTEGER NOT NULL
)
"""

RECONCILIATION_TABLE = """
CREATE TABLE IF NOT EXISTS payment_reconciliations (
    payment_id TEXT PRIMARY KEY NOT NULL,
    network TEXT NOT NULL,
    asset TEXT NOT NULL,
    payer TEXT NOT NULL,
    nonce TEXT NOT NULL,
    block_number INTEGER NOT NULL CHECK (block_number > 0),
    block_hash TEXT NOT NULL,
    block_timestamp INTEGER NOT NULL,
    authorization_valid_before INTEGER NOT NULL,
    authorization_used INTEGER NOT NULL CHECK (
        authorization_used = 0
    ),
    reconciled_at INTEGER NOT NULL,
    CHECK (block_timestamp > authorization_valid_before),
    FOREIGN KEY (payment_id)
        REFERENCES payment_traces (payment_id)
        ON DELETE RESTRICT
)
"""


class PaymentSchemaError(RuntimeError):
    """Raised when a payment database cannot be safely migrated."""


def initialize_payment_schema(
    connection: sqlite3.Connection,
) -> None:
    """Initialize or migrate the payment database atomically."""

    if connection.in_transaction:
        raise PaymentSchemaError("Schema initialization requires an idle connection.")

    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("BEGIN IMMEDIATE")

    try:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])

        if version not in (0, SCHEMA_VERSION):
            raise PaymentSchemaError("Unsupported payment database schema version.")

        tables = {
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

        if version == 0:
            if not tables:
                connection.execute(PAYMENT_TABLE)
                connection.execute(GUARD_TABLE)

            elif tables == {
                "payment_traces",
                "payment_execution_guard",
            }:
                _migrate_version_zero(connection)

            else:
                raise PaymentSchemaError("Unexpected legacy database structure.")

            connection.execute(RECONCILIATION_TABLE)
            connection.execute("PRAGMA user_version = 1")

        else:
            expected_tables = {
                "payment_traces",
                "payment_execution_guard",
                "payment_reconciliations",
            }

            if tables != expected_tables:
                raise PaymentSchemaError("Incomplete payment database schema.")

        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise PaymentSchemaError("Payment database foreign key check failed.")

        connection.commit()

    except BaseException:
        connection.rollback()
        raise


def _migrate_version_zero(
    connection: sqlite3.Connection,
) -> None:
    """Rebuild the legacy table without losing payment records."""

    dependent_objects = connection.execute(
        """
        SELECT name
        FROM sqlite_master
        WHERE tbl_name = 'payment_traces'
          AND type IN ('index', 'trigger')
          AND sql IS NOT NULL
        """
    ).fetchall()

    if dependent_objects:
        raise PaymentSchemaError("Unexpected payment table dependencies.")

    original_count = connection.execute(
        "SELECT COUNT(*) FROM payment_traces"
    ).fetchone()[0]

    connection.execute(
        """
        ALTER TABLE payment_traces
        RENAME TO payment_traces_v0
        """
    )

    connection.execute(PAYMENT_TABLE)

    connection.execute(
        f"""
        INSERT INTO payment_traces ({PAYMENT_COLUMNS})
        SELECT {PAYMENT_COLUMNS}
        FROM payment_traces_v0
        """
    )

    migrated_count = connection.execute(
        "SELECT COUNT(*) FROM payment_traces"
    ).fetchone()[0]

    if migrated_count != original_count:
        raise PaymentSchemaError("Payment record count changed during migration.")

    connection.execute("DROP TABLE payment_traces_v0")
