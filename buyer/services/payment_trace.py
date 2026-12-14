"""Persistent local tracing of x402 payment authorizations."""

import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from buyer.services.payment_receipt_validator import PaymentReceipt
from buyer.services.payment_schema import initialize_payment_schema
from buyer.services.payment_validator import (
    ALLOWED_NETWORK,
    SERVICE_PRICES,
    USDC_ADDRESS,
)
from buyer.services.signing_policy import SignedAuthorization


class PaymentTraceError(RuntimeError):
    """Raised when a payment trace operation is invalid."""


if TYPE_CHECKING:
    from buyer.services.payment_reconciliation import RpcCall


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
            initialize_payment_schema(connection)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(
            self._database_path,
            timeout=10.0,
        )

        try:
            connection.row_factory = sqlite3.Row

            connection.execute("PRAGMA synchronous = FULL")
            connection.execute("PRAGMA foreign_keys = ON")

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

        with self._connection() as connection:
            trace = self.insert_signed(
                connection,
                resource_url=resource_url,
                signed=signed,
            )

        return trace

    @staticmethod
    def insert_signed(
        connection: sqlite3.Connection,
        *,
        resource_url: str,
        signed: SignedAuthorization,
    ) -> PaymentTrace:
        """Insert authorization metadata using an existing transaction."""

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

        row = connection.execute(
            """
            SELECT *
            FROM payment_traces
            WHERE payment_id = ?
            """,
            (payment_id,),
        ).fetchone()

        if row is None:
            raise PaymentTraceError("Unable to retrieve payment authorization.")

        return PaymentTrace(**dict(row))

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

        with self._connection() as connection:
            trace = self.update_settled(
                connection,
                payment_id=payment_id,
                receipt=receipt,
            )

        return trace

    @staticmethod
    def update_settled(
        connection: sqlite3.Connection,
        *,
        payment_id: str,
        receipt: PaymentReceipt,
    ) -> PaymentTrace:
        """Record settlement using an existing transaction."""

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

        row = connection.execute(
            """
            SELECT *
            FROM payment_traces
            WHERE payment_id = ?
            """,
            (payment_id,),
        ).fetchone()

        if row is None:
            raise PaymentTraceError("Unable to retrieve settled payment.")

        return PaymentTrace(**dict(row))

    def reconcile_expired(
        self,
        payment_id: str,
        *,
        rpc_call: "RpcCall",
    ) -> PaymentTrace:
        """Persist verified expiration evidence and close an authorization."""

        from buyer.services.payment_reconciliation import (
            verify_expired_authorization,
        )

        original = self.get(payment_id)

        evidence = verify_expired_authorization(
            trace=original,
            rpc_call=rpc_call,
        )

        try:
            with self._connection() as connection:
                connection.execute("BEGIN IMMEDIATE")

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

                current = PaymentTrace(**dict(row))

                if current != original:
                    raise PaymentTraceError("Payment changed during reconciliation.")

                guard = connection.execute(
                    """
                        SELECT payment_id
                        FROM payment_execution_guard
                        WHERE id = 1
                        """
                ).fetchone()

                if guard is not None:
                    raise PaymentTraceError(
                        "Active financial guard requires investigation."
                    )

                now = int(time.time())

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
                        evidence.payment_id,
                        evidence.network,
                        evidence.asset,
                        evidence.payer,
                        evidence.nonce,
                        evidence.block_number,
                        evidence.block_hash,
                        evidence.block_timestamp,
                        evidence.authorization_valid_before,
                        int(evidence.authorization_used),
                        now,
                    ),
                )

                cursor = connection.execute(
                    """
                        UPDATE payment_traces
                        SET status = 'EXPIRED',
                            updated_at = ?
                        WHERE payment_id = ?
                        AND status IN ('PENDING', 'SUBMITTED')
                        AND transaction_hash IS NULL
                        AND reported_amount_units IS NULL
                        """,
                    (now, payment_id),
                )

                if cursor.rowcount != 1:
                    raise PaymentTraceError("Invalid expiration state transition.")

        except sqlite3.IntegrityError as exc:
            raise PaymentTraceError(
                "Invalid or duplicate reconciliation evidence."
            ) from exc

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
