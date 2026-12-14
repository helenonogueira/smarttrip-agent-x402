"""Integrated SQLite schema for SmartTrip operational storage."""

import sqlite3

from buyer.services.payment_schema import (
    GUARD_TABLE,
    PAYMENT_TABLE,
    RECONCILIATION_TABLE,
)
from buyer.services.task_repository import SCHEMA as TASK_TABLE

OPERATIONAL_SCHEMA_VERSION = 1

# SQLite application identifier: ASCII "STRP".
APPLICATION_ID = 0x53545250

EXPECTED_TABLES = frozenset(
    {
        "tasks",
        "payment_traces",
        "payment_execution_guard",
        "payment_reconciliations",
        "payment_reservations",
    }
)

RESERVATION_TABLE = """
CREATE TABLE payment_reservations (
    reservation_id TEXT PRIMARY KEY NOT NULL,
    task_id TEXT NOT NULL,
    payment_id TEXT UNIQUE,
    signing_started INTEGER NOT NULL DEFAULT 0 CHECK (
        signing_started IN (0, 1)
    ),
    amount_units INTEGER NOT NULL CHECK (
        amount_units > 0
    ),
    status TEXT NOT NULL CHECK (
        status IN (
            'RESERVED',
            'CONFIRMED',
            'RELEASED'
        )
    ),
    created_at INTEGER NOT NULL CHECK (
        created_at > 0
    ),
    updated_at INTEGER NOT NULL CHECK (
        updated_at >= created_at
    ),
    CHECK (
        status != 'CONFIRMED'
        OR payment_id IS NOT NULL
    ),
    CHECK (
        payment_id IS NULL
        OR signing_started = 1
    ),
    FOREIGN KEY (task_id)
        REFERENCES tasks (task_id)
        ON DELETE RESTRICT,
    FOREIGN KEY (payment_id)
        REFERENCES payment_traces (payment_id)
        ON DELETE RESTRICT
) STRICT
"""

ACTIVE_RESERVATION_INDEX = """
CREATE UNIQUE INDEX one_active_payment_reservation
ON payment_reservations (status)
WHERE status = 'RESERVED'
"""

TASK_RESERVATION_INDEX = """
CREATE INDEX reservations_by_task
ON payment_reservations (task_id, created_at)
"""

USER_TASK_INDEX = """
CREATE INDEX tasks_by_user
ON tasks (user_id, created_at)
"""

EXPECTED_INDEXES = frozenset(
    {
        "one_active_payment_reservation",
        "reservations_by_task",
        "tasks_by_user",
    }
)


class OperationalSchemaError(RuntimeError):
    """Raised when operational storage cannot be safely initialized."""


def initialize_operational_schema(
    connection: sqlite3.Connection,
) -> None:
    """Initialize or validate the integrated operational database."""

    if connection.in_transaction:
        raise OperationalSchemaError(
            "Schema initialization requires an idle connection."
        )

    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("BEGIN IMMEDIATE")

    try:
        application_id = int(connection.execute("PRAGMA application_id").fetchone()[0])

        version = int(connection.execute("PRAGMA user_version").fetchone()[0])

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

        if application_id == 0 and version == 0:
            existing_object = connection.execute(
                """
                SELECT name
                FROM sqlite_master
                WHERE name NOT LIKE 'sqlite_%'
                LIMIT 1
                """
            ).fetchone()

            if existing_object is not None:
                raise OperationalSchemaError("Unexpected existing database structure.")

            connection.execute(TASK_TABLE)
            connection.execute(PAYMENT_TABLE)
            connection.execute(GUARD_TABLE)
            connection.execute(RECONCILIATION_TABLE)
            connection.execute(RESERVATION_TABLE)

            connection.execute(ACTIVE_RESERVATION_INDEX)
            connection.execute(TASK_RESERVATION_INDEX)
            connection.execute(USER_TASK_INDEX)

            connection.execute(f"PRAGMA application_id = {APPLICATION_ID}")

            connection.execute(f"PRAGMA user_version = {OPERATIONAL_SCHEMA_VERSION}")

        else:
            if application_id != APPLICATION_ID:
                raise OperationalSchemaError(
                    "Database is not SmartTrip operational storage."
                )

            if version != OPERATIONAL_SCHEMA_VERSION:
                raise OperationalSchemaError("Unsupported operational schema version.")

            if tables != EXPECTED_TABLES:
                raise OperationalSchemaError("Incomplete operational database schema.")

            indexes = {
                row[0]
                for row in connection.execute(
                    """
                    SELECT name
                    FROM sqlite_master
                    WHERE type = 'index'
                      AND sql IS NOT NULL
                    """
                )
            }

            if indexes != EXPECTED_INDEXES:
                raise OperationalSchemaError("Invalid operational database indexes.")

        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise OperationalSchemaError(
                "Operational database foreign key check failed."
            )

        connection.commit()

    except BaseException:
        connection.rollback()
        raise
