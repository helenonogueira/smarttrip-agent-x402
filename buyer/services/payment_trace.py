"""Persistent local tracing of x402 payment authorizations."""

import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from buyer.services.payment_receipt_validator import PaymentReceipt
from buyer.services.payment_validator import (
    ALLOWED_NETWORK,
    SERVICE_PRICES,
    USDC_ADDRESS,
)
from buyer.services.signing_policy import SignedAuthorization

SCHEMA = """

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
            'CANCELLED'
        )
    ),
    transaction_hash TEXT UNIQUE,
    reported_amount_units INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    UNIQUE (network, asset, payer, nonce)
);
CREATE TABLE IF NOT EXISTS payment_execution_guard (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    payment_id TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
"""


class PaymentTraceError(RuntimeError):
    """Raised when a payment trace operation is invalid."""


@dataclass(frozen=True)
class PaymentTrace:
    """Persistent metadata without reusable payment signatures."""

    payment_id: str
    resource_url: str
    network: str
    asset: str
    payer: str
    recipient: str
    amount_units: int
    nonce: str
    valid_after: int
    valid_before: int
    status: str
    transaction_hash: str | None
    reported_amount_units: int | None
    created_at: int
    updated_at: int


class PaymentTraceStore:
    """Local SQLite store for payment authorization metadata."""

    def __init__(self, database_path: Path) -> None:
        self._database_path = database_path
        self._database_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        with self._connection() as connection:
            connection.executescript(SCHEMA)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(
            self._database_path,
            timeout=10.0,
        )

        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA synchronous = FULL")

            with connection:
                yield connection

        finally:
            connection.close()

    def create_signed(
        self,
        *,
        resource_url: str,
        signed: SignedAuthorization,
    ) -> PaymentTrace:
        """Persist validated authorization metadata before submission."""

        if (
            type(signed.amount_units) is not int
            or signed.amount_units not in SERVICE_PRICES.values()
        ):
            raise PaymentTraceError("Invalid payment trace amount.")

        if (
            not isinstance(signed.nonce, bytes)
            or len(signed.nonce) != 32
            or not any(signed.nonce)
        ):
            raise PaymentTraceError("Invalid payment trace nonce.")

        now = int(time.time())

        if signed.valid_before <= now:
            raise PaymentTraceError("Cannot record expired authorization.")

        payment_id = uuid4().hex

        try:
            with self._connection() as connection:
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
                        created_at,
                        updated_at
                    )
                    VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        'SIGNED', ?, ?
                    )
                    """,
                    (
                        payment_id,
                        resource_url,
                        ALLOWED_NETWORK,
                        USDC_ADDRESS.lower(),
                        signed.sender.lower(),
                        signed.recipient.lower(),
                        signed.amount_units,
                        "0x" + signed.nonce.hex(),
                        signed.valid_after,
                        signed.valid_before,
                        now,
                        now,
                    ),
                )

        except sqlite3.IntegrityError as exc:
            raise PaymentTraceError(
                "Duplicate or invalid payment authorization."
            ) from exc

        return self.get(payment_id)

    def get(self, payment_id: str) -> PaymentTrace:
        """Retrieve an individual payment trace."""

        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT *
                FROM payment_traces
                WHERE payment_id = ?
                """,
                (payment_id,),
            ).fetchone()

        if row is None:
            raise PaymentTraceError("Payment trace not found.")

        return PaymentTrace(**dict(row))

    def _transition(
        self,
        payment_id: str,
        *,
        expected_status: str,
        new_status: str,
    ) -> PaymentTrace:
        """Perform an atomic conditional state transition."""

        with self._connection() as connection:
            cursor = connection.execute(
                """
                UPDATE payment_traces
                SET status = ?, updated_at = ?
                WHERE payment_id = ?
                  AND status = ?
                """,
                (
                    new_status,
                    int(time.time()),
                    payment_id,
                    expected_status,
                ),
            )

            if cursor.rowcount != 1:
                raise PaymentTraceError("Invalid payment trace state transition.")

        return self.get(payment_id)

    def mark_submitted(self, payment_id: str) -> PaymentTrace:
        """Persist submission intent before transmitting payment."""

        with self._connection() as connection:
            now = int(time.time())

            cursor = connection.execute(
                """
                UPDATE payment_traces
                SET status = 'SUBMITTED', updated_at = ?
                WHERE payment_id = ?
                  AND status = 'SIGNED'
                  AND valid_before > ?
                """,
                (now, payment_id, now),
            )

            if cursor.rowcount != 1:
                raise PaymentTraceError("Invalid or expired payment submission.")

        return self.get(payment_id)

    def mark_pending(self, payment_id: str) -> PaymentTrace:
        """Preserve an authorization with uncertain settlement."""

        return self._transition(
            payment_id,
            expected_status="SUBMITTED",
            new_status="PENDING",
        )

    def mark_cancelled(self, payment_id: str) -> PaymentTrace:
        """Cancel an authorization that was never submitted."""

        return self._transition(
            payment_id,
            expected_status="SIGNED",
            new_status="CANCELLED",
        )

    def mark_settled(
        self,
        payment_id: str,
        receipt: PaymentReceipt,
    ) -> PaymentTrace:
        """Record a validated provider-reported settlement."""

        if (
            re.fullmatch(
                r"0x[0-9a-fA-F]{64}",
                receipt.transaction,
            )
            is None
            or int(receipt.transaction, 16) == 0
        ):
            raise PaymentTraceError("Invalid settlement transaction hash.")

        try:
            with self._connection() as connection:
                cursor = connection.execute(
                    """
                    UPDATE payment_traces
                    SET status = 'SETTLED',
                        transaction_hash = ?,
                        reported_amount_units = ?,
                        updated_at = ?
                    WHERE payment_id = ?
                      AND status = 'SUBMITTED'
                      AND network = ?
                      AND payer = ?
                      AND (? IS NULL OR amount_units = ?)
                    """,
                    (
                        receipt.transaction.lower(),
                        receipt.reported_amount_units,
                        int(time.time()),
                        payment_id,
                        receipt.network,
                        receipt.payer.lower(),
                        receipt.reported_amount_units,
                        receipt.reported_amount_units,
                    ),
                )

                if cursor.rowcount != 1:
                    raise PaymentTraceError("Invalid settlement state or receipt.")

        except sqlite3.IntegrityError as exc:
            raise PaymentTraceError("Settlement transaction already recorded.") from exc

        return self.get(payment_id)

    def list_unresolved(self) -> list[PaymentTrace]:
        """Find authorizations requiring investigation."""

        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT *
                FROM payment_traces
                WHERE status IN (
                    'SIGNED',
                    'SUBMITTED',
                    'PENDING'
                )
                ORDER BY created_at, payment_id
                """
            ).fetchall()

        return [PaymentTrace(**dict(row)) for row in rows]

    def block_payments(self, payment_id: str) -> None:
        """Persist a financial execution guard before settlement."""

        try:
            with self._connection() as connection:
                cursor = connection.execute(
                    """
                    INSERT INTO payment_execution_guard (
                        id,
                        payment_id,
                        created_at
                    )
                    SELECT 1, payment_id, ?
                    FROM payment_traces
                    WHERE payment_id = ?
                      AND status = 'SUBMITTED'
                    """,
                    (int(time.time()), payment_id),
                )

                if cursor.rowcount != 1:
                    raise PaymentTraceError(
                        "Invalid payment for financial execution guard."
                    )

        except sqlite3.IntegrityError as exc:
            raise PaymentTraceError(
                "Financial execution guard is already active."
            ) from exc

    def payments_blocked(self) -> bool:
        """Check whether financial execution requires investigation."""

        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT id
                FROM payment_execution_guard
                WHERE id = 1
                """
            ).fetchone()

        return row is not None

    def unblock_payments(self, payment_id: str) -> None:
        """Release the guard only for its associated settled payment."""

        with self._connection() as connection:
            cursor = connection.execute(
                """
                DELETE FROM payment_execution_guard
                WHERE id = 1
                  AND payment_id = ?
                  AND EXISTS (
                      SELECT 1
                      FROM payment_traces
                      WHERE payment_id = ?
                        AND status = 'SETTLED'
                  )
                """,
                (payment_id, payment_id),
            )

            if cursor.rowcount != 1:
                raise PaymentTraceError("Invalid financial execution guard release.")
