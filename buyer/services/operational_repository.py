"""Integrated operational storage for SmartTrip."""

import sqlite3
from time import time
from typing import Any
from uuid import uuid4

from buyer.services.operational_schema import (
    initialize_operational_schema,
)
from buyer.services.payment_receipt_validator import (
    validate_payment_receipt,
)
from buyer.services.payment_reconciliation import (
    RpcCall,
    verify_expired_authorization,
)
from buyer.services.payment_trace import (
    PaymentTrace,
    PaymentTraceStore,
)
from buyer.services.payment_validator import (
    SERVICE_PRICES,
    InsufficientBudgetError,
)
from buyer.services.reservation_models import (
    FinancialExecutionBlockedError,
    PaymentReservation,
    ReservationError,
    ReservationStatus,
)
from buyer.services.signing_policy import SignedAuthorization
from buyer.services.task_models import Task, TaskStatus
from buyer.services.task_repository import (
    TaskNotFoundError,
    TaskRepository,
    TaskRepositoryError,
)


class OperationalRepository(TaskRepository):
    """Task repository backed by the integrated operational schema."""

    def _initialize(self) -> None:
        with self._connection() as connection:
            initialize_operational_schema(connection)

    @staticmethod
    def _to_reservation(
        row: sqlite3.Row,
    ) -> PaymentReservation:
        return PaymentReservation(
            reservation_id=row["reservation_id"],
            task_id=row["task_id"],
            payment_id=row["payment_id"],
            amount_units=row["amount_units"],
            status=ReservationStatus(row["status"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            signing_started=bool(row["signing_started"]),
        )

    @staticmethod
    def _ensure_financial_execution_available(
        connection: sqlite3.Connection,
    ) -> None:
        active_reservation = connection.execute(
            """
            SELECT reservation_id
            FROM payment_reservations
            WHERE status = 'RESERVED'
            LIMIT 1
            """
        ).fetchone()

        if active_reservation is not None:
            raise FinancialExecutionBlockedError(
                "An active financial reservation already exists."
            )

        guard = connection.execute(
            """
            SELECT payment_id
            FROM payment_execution_guard
            WHERE id = 1
            """
        ).fetchone()

        if guard is not None:
            raise FinancialExecutionBlockedError(
                "A financial execution guard is active."
            )

        unresolved = connection.execute(
            """
            SELECT payment_id
            FROM payment_traces
            WHERE status IN (
                'SIGNED',
                'SUBMITTED',
                'PENDING'
            )
            LIMIT 1
            """
        ).fetchone()

        if unresolved is not None:
            raise FinancialExecutionBlockedError(
                "An unresolved payment requires investigation."
            )

        pending_task = connection.execute(
            """
            SELECT task_id
            FROM tasks
            WHERE pending_units > 0
            LIMIT 1
            """
        ).fetchone()

        if pending_task is not None:
            raise FinancialExecutionBlockedError(
                "Unresolved task spending requires investigation."
            )

    def reserve(
        self,
        *,
        task_id: str,
        user_id: str,
        amount_units: int,
    ) -> PaymentReservation:
        """Atomically reserve an approved amount before signing."""

        if type(amount_units) is not int or amount_units not in SERVICE_PRICES.values():
            raise ReservationError("Invalid financial reservation amount.")

        reservation_id = uuid4().hex

        try:
            with self._connection() as connection:
                connection.execute("BEGIN IMMEDIATE")

                row = connection.execute(
                    """
                    SELECT *
                    FROM tasks
                    WHERE task_id = ?
                    AND user_id = ?
                    """,
                    (task_id, user_id),
                ).fetchone()

                if row is None:
                    raise TaskNotFoundError("Task not found.")

                task = self._to_task(row)

                if task.status is not TaskStatus.RUNNING:
                    raise ReservationError("Only running tasks can reserve funds.")

                if amount_units > task.available_units:
                    raise InsufficientBudgetError("Insufficient task budget.")

                self._ensure_financial_execution_available(connection)

                now = max(task.updated_at, int(time()))

                reservation_cursor = connection.execute(
                    """
                    INSERT INTO payment_reservations (
                        reservation_id,
                        task_id,
                        amount_units,
                        status,
                        created_at,
                        updated_at
                    )
                    VALUES (?, ?, ?, 'RESERVED', ?, ?)
                    """,
                    (
                        reservation_id,
                        task_id,
                        amount_units,
                        now,
                        now,
                    ),
                )

                if reservation_cursor.rowcount != 1:
                    raise ReservationError("Unable to persist financial reservation.")

                cursor = reservation_cursor = connection.execute(
                    """
                    UPDATE tasks
                    SET pending_units = pending_units + ?,
                        updated_at = ?
                    WHERE task_id = ?
                    AND user_id = ?
                    AND status = 'RUNNING'
                    AND budget_limit_units
                        - confirmed_units
                        - pending_units >= ?
                    """,
                    (
                        amount_units,
                        now,
                        task_id,
                        user_id,
                        amount_units,
                    ),
                )

                if cursor.rowcount != 1:
                    raise ReservationError("Unable to reserve task budget.")
                if reservation_cursor.rowcount != 1:
                    raise ReservationError("Unable to persist financial reservation.")

                reservation = PaymentReservation(
                    reservation_id=reservation_id,
                    task_id=task_id,
                    payment_id=None,
                    amount_units=amount_units,
                    status=ReservationStatus.RESERVED,
                    created_at=now,
                    updated_at=now,
                )

        except sqlite3.IntegrityError as exc:
            raise ReservationError("Unable to persist financial reservation.") from exc

        return reservation

    def get_reservation(
        self,
        *,
        reservation_id: str,
        user_id: str,
    ) -> PaymentReservation:
        """Retrieve a reservation belonging to the specified user."""

        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT reservation.*
                FROM payment_reservations AS reservation
                INNER JOIN tasks AS task
                    ON task.task_id = reservation.task_id
                WHERE reservation.reservation_id = ?
                AND task.user_id = ?
                """,
                (reservation_id, user_id),
            ).fetchone()

        if row is None:
            raise ReservationError("Financial reservation not found.")

        return self._to_reservation(row)

    def list_reservations(
        self,
        *,
        task_id: str,
        user_id: str,
    ) -> list[PaymentReservation]:
        """Return financial reservations for an owned task."""

        with self._connection() as connection:
            task = connection.execute(
                """
                SELECT task_id
                FROM tasks
                WHERE task_id = ?
                AND user_id = ?
                """,
                (task_id, user_id),
            ).fetchone()

            if task is None:
                raise TaskNotFoundError("Task not found.")

            rows = connection.execute(
                """
                SELECT reservation.*
                FROM payment_reservations AS reservation
                INNER JOIN tasks AS task
                    ON task.task_id = reservation.task_id
                WHERE reservation.task_id = ?
                AND task.user_id = ?
                ORDER BY reservation.created_at,
                         reservation.reservation_id
                """,
                (task_id, user_id),
            ).fetchall()

        return [self._to_reservation(row) for row in rows]

    def begin_signing(
        self,
        *,
        reservation_id: str,
        user_id: str,
    ) -> PaymentReservation:
        """Persist signing intent before invoking the wallet signer."""

        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")

            row = connection.execute(
                """
                SELECT reservation.*,
                       task.status AS task_status,
                       task.pending_units AS task_pending_units
                FROM payment_reservations AS reservation
                INNER JOIN tasks AS task
                    ON task.task_id = reservation.task_id
                WHERE reservation.reservation_id = ?
                AND task.user_id = ?
                """,
                (reservation_id, user_id),
            ).fetchone()

            if row is None:
                raise ReservationError("Financial reservation not found.")

            reservation = self._to_reservation(row)

            if reservation.status is not ReservationStatus.RESERVED:
                raise ReservationError("Reservation is not active.")

            if reservation.signing_started:
                raise FinancialExecutionBlockedError(
                    "Signing has already been initiated."
                )

            if reservation.payment_id is not None:
                raise FinancialExecutionBlockedError(
                    "Reservation already has a payment."
                )

            if row["task_status"] != TaskStatus.RUNNING.value:
                raise ReservationError("Only running tasks can initiate signing.")

            if row["task_pending_units"] != reservation.amount_units:
                raise FinancialExecutionBlockedError(
                    "Inconsistent reserved task budget."
                )

            guard = connection.execute(
                """
                SELECT payment_id
                FROM payment_execution_guard
                WHERE id = 1
                """
            ).fetchone()

            unresolved = connection.execute(
                """
                SELECT payment_id
                FROM payment_traces
                WHERE status IN (
                    'SIGNED',
                    'SUBMITTED',
                    'PENDING'
                )
                LIMIT 1
                """
            ).fetchone()

            other_pending = connection.execute(
                """
                SELECT task_id
                FROM tasks
                WHERE pending_units > 0
                AND task_id != ?
                LIMIT 1
                """,
                (reservation.task_id,),
            ).fetchone()

            if guard is not None or unresolved is not None or other_pending is not None:
                raise FinancialExecutionBlockedError("Unresolved financial execution.")

            now = max(reservation.updated_at, int(time()))

            cursor = connection.execute(
                """
                UPDATE payment_reservations
                SET signing_started = 1,
                    updated_at = ?
                WHERE reservation_id = ?
                AND status = 'RESERVED'
                AND signing_started = 0
                AND payment_id IS NULL
                """,
                (now, reservation_id),
            )

            if cursor.rowcount != 1:
                raise ReservationError("Unable to initiate signing.")

            updated = connection.execute(
                """
                SELECT *
                FROM payment_reservations
                WHERE reservation_id = ?
                """,
                (reservation_id,),
            ).fetchone()

            if updated is None:
                raise ReservationError("Unable to retrieve signing reservation.")

            result = self._to_reservation(updated)

        return result

    def attach_signed_payment(
        self,
        *,
        reservation_id: str,
        user_id: str,
        resource_url: str,
        signed: SignedAuthorization,
    ) -> PaymentTrace:
        """Atomically persist and associate a signed authorization."""

        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")

            row = connection.execute(
                """
                SELECT reservation.*,
                       task.status AS task_status,
                       task.pending_units AS task_pending_units
                FROM payment_reservations AS reservation
                INNER JOIN tasks AS task
                    ON task.task_id = reservation.task_id
                WHERE reservation.reservation_id = ?
                AND task.user_id = ?
                """,
                (reservation_id, user_id),
            ).fetchone()

            if row is None:
                raise ReservationError("Financial reservation not found.")

            reservation = self._to_reservation(row)

            if reservation.status is not ReservationStatus.RESERVED:
                raise ReservationError("Reservation is not active.")

            if not reservation.signing_started:
                raise ReservationError("Signing has not been initiated.")

            if reservation.payment_id is not None:
                raise FinancialExecutionBlockedError(
                    "Reservation already has a payment."
                )

            if row["task_status"] != TaskStatus.RUNNING.value:
                raise ReservationError("Only running tasks can attach payments.")

            if (
                type(signed.amount_units) is not int
                or signed.amount_units != reservation.amount_units
            ):
                raise ReservationError("Authorization amount differs from reservation.")

            if row["task_pending_units"] != reservation.amount_units:
                raise FinancialExecutionBlockedError(
                    "Inconsistent reserved task budget."
                )

            guard = connection.execute(
                """
                SELECT payment_id
                FROM payment_execution_guard
                WHERE id = 1
                """
            ).fetchone()

            unresolved = connection.execute(
                """
                SELECT payment_id
                FROM payment_traces
                WHERE status IN (
                    'SIGNED',
                    'SUBMITTED',
                    'PENDING'
                )
                LIMIT 1
                """
            ).fetchone()

            other_pending = connection.execute(
                """
                SELECT task_id
                FROM tasks
                WHERE pending_units > 0
                AND task_id != ?
                LIMIT 1
                """,
                (reservation.task_id,),
            ).fetchone()

            if guard is not None or unresolved is not None or other_pending is not None:
                raise FinancialExecutionBlockedError("Unresolved financial execution.")

            trace = PaymentTraceStore.insert_signed(
                connection,
                resource_url=resource_url,
                signed=signed,
            )

            now = max(
                reservation.updated_at,
                trace.updated_at,
            )

            cursor = connection.execute(
                """
                UPDATE payment_reservations
                SET payment_id = ?,
                    updated_at = ?
                WHERE reservation_id = ?
                AND status = 'RESERVED'
                AND signing_started = 1
                AND payment_id IS NULL
                """,
                (
                    trace.payment_id,
                    now,
                    reservation_id,
                ),
            )

            if cursor.rowcount != 1:
                raise ReservationError("Unable to associate payment authorization.")

        return trace

    def submit_reserved_payment(
        self,
        *,
        reservation_id: str,
        user_id: str,
    ) -> PaymentTrace:
        """Persist submission intent before transmitting a payment."""

        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")

            row = connection.execute(
                """
                SELECT reservation.*,
                       task.status AS task_status,
                       task.pending_units AS task_pending_units
                FROM payment_reservations AS reservation
                INNER JOIN tasks AS task
                    ON task.task_id = reservation.task_id
                WHERE reservation.reservation_id = ?
                AND task.user_id = ?
                """,
                (reservation_id, user_id),
            ).fetchone()

            if row is None:
                raise ReservationError("Financial reservation not found.")

            reservation = self._to_reservation(row)

            if (
                reservation.status is not ReservationStatus.RESERVED
                or not reservation.signing_started
                or reservation.payment_id is None
            ):
                raise ReservationError("Reservation has no active authorization.")

            if row["task_status"] != TaskStatus.RUNNING.value:
                raise ReservationError("Only running tasks can submit payments.")

            if row["task_pending_units"] != reservation.amount_units:
                raise FinancialExecutionBlockedError(
                    "Inconsistent reserved task budget."
                )

            guard = connection.execute(
                """
                SELECT payment_id
                FROM payment_execution_guard
                WHERE id = 1
                """
            ).fetchone()

            other_unresolved = connection.execute(
                """
                SELECT payment_id
                FROM payment_traces
                WHERE status IN (
                    'SIGNED',
                    'SUBMITTED',
                    'PENDING'
                )
                AND payment_id != ?
                LIMIT 1
                """,
                (reservation.payment_id,),
            ).fetchone()

            other_pending = connection.execute(
                """
                SELECT task_id
                FROM tasks
                WHERE pending_units > 0
                AND task_id != ?
                LIMIT 1
                """,
                (reservation.task_id,),
            ).fetchone()

            if (
                guard is not None
                or other_unresolved is not None
                or other_pending is not None
            ):
                raise FinancialExecutionBlockedError("Unresolved financial execution.")

            now = int(time())

            cursor = connection.execute(
                """
                UPDATE payment_traces
                SET status = 'SUBMITTED',
                    updated_at = MAX(updated_at, ?)
                WHERE payment_id = ?
                AND status = 'SIGNED'
                AND amount_units = ?
                AND valid_before > ?
                """,
                (
                    now,
                    reservation.payment_id,
                    reservation.amount_units,
                    now,
                ),
            )

            if cursor.rowcount != 1:
                raise ReservationError("Authorization cannot be submitted.")

            updated = connection.execute(
                """
                SELECT *
                FROM payment_traces
                WHERE payment_id = ?
                """,
                (reservation.payment_id,),
            ).fetchone()

            if updated is None:
                raise ReservationError("Unable to retrieve submitted payment.")

            result = PaymentTrace(**dict(updated))

        return result

    def confirm_reserved_payment(
        self,
        *,
        reservation_id: str,
        user_id: str,
        raw_receipt: dict[str, Any],
    ) -> PaymentTrace:
        """Atomically confirm settlement and persistent task spending."""

        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")

            row = connection.execute(
                """
                SELECT reservation.*,
                       task.status AS task_status,
                       task.pending_units AS task_pending_units,
                       task.updated_at AS task_updated_at
                FROM payment_reservations AS reservation
                INNER JOIN tasks AS task
                    ON task.task_id = reservation.task_id
                WHERE reservation.reservation_id = ?
                AND task.user_id = ?
                """,
                (reservation_id, user_id),
            ).fetchone()

            if row is None:
                raise ReservationError("Financial reservation not found.")

            reservation = self._to_reservation(row)

            if (
                reservation.status is not ReservationStatus.RESERVED
                or not reservation.signing_started
                or reservation.payment_id is None
            ):
                raise ReservationError("Reservation cannot be confirmed.")

            if row["task_status"] not in (
                TaskStatus.RUNNING.value,
                TaskStatus.BLOCKED.value,
            ):
                raise ReservationError("Invalid task state for payment confirmation.")

            if row["task_pending_units"] != reservation.amount_units:
                raise FinancialExecutionBlockedError(
                    "Inconsistent reserved task budget."
                )

            payment_row = connection.execute(
                """
                SELECT *
                FROM payment_traces
                WHERE payment_id = ?
                """,
                (reservation.payment_id,),
            ).fetchone()

            if payment_row is None:
                raise ReservationError("Associated payment not found.")

            payment = PaymentTrace(**dict(payment_row))

            if payment.status != "SUBMITTED":
                raise ReservationError("Payment is not awaiting settlement.")

            if payment.amount_units != reservation.amount_units:
                raise ReservationError("Payment amount differs from reservation.")

            receipt = validate_payment_receipt(
                raw_receipt,
                expected_payer=payment.payer,
                expected_amount_units=reservation.amount_units,
            )

            guard = connection.execute(
                """
                SELECT payment_id
                FROM payment_execution_guard
                WHERE id = 1
                """
            ).fetchone()

            if guard is not None:
                raise FinancialExecutionBlockedError(
                    "A financial execution guard is active."
                )

            other_unresolved = connection.execute(
                """
                SELECT payment_id
                FROM payment_traces
                WHERE status IN (
                    'SIGNED',
                    'SUBMITTED',
                    'PENDING'
                )
                AND payment_id != ?
                LIMIT 1
                """,
                (payment.payment_id,),
            ).fetchone()

            other_pending = connection.execute(
                """
                SELECT task_id
                FROM tasks
                WHERE pending_units > 0
                AND task_id != ?
                LIMIT 1
                """,
                (reservation.task_id,),
            ).fetchone()

            if other_unresolved is not None or other_pending is not None:
                raise FinancialExecutionBlockedError("Unresolved financial execution.")

            now = max(
                reservation.updated_at,
                payment.updated_at,
                row["task_updated_at"],
                int(time()),
            )

            guard_cursor = connection.execute(
                """
                INSERT INTO payment_execution_guard (
                    id,
                    payment_id,
                    created_at
                )
                VALUES (1, ?, ?)
                """,
                (payment.payment_id, now),
            )

            if guard_cursor.rowcount != 1:
                raise FinancialExecutionBlockedError(
                    "Unable to persist payment execution guard."
                )

            settled = PaymentTraceStore.update_settled(
                connection,
                payment_id=payment.payment_id,
                receipt=receipt,
            )

            reservation_cursor = connection.execute(
                """
                UPDATE payment_reservations
                SET status = 'CONFIRMED',
                    updated_at = ?
                WHERE reservation_id = ?
                AND payment_id = ?
                AND status = 'RESERVED'
                AND amount_units = ?
                """,
                (
                    now,
                    reservation_id,
                    payment.payment_id,
                    reservation.amount_units,
                ),
            )

            if reservation_cursor.rowcount != 1:
                raise ReservationError("Unable to confirm financial reservation.")

            task_cursor = connection.execute(
                """
                UPDATE tasks
                SET confirmed_units = confirmed_units + ?,
                    pending_units = pending_units - ?,
                    updated_at = ?
                WHERE task_id = ?
                AND user_id = ?
                AND status IN ('RUNNING', 'BLOCKED')
                AND pending_units = ?
                AND confirmed_units <=
                    budget_limit_units - pending_units
                """,
                (
                    reservation.amount_units,
                    reservation.amount_units,
                    now,
                    reservation.task_id,
                    user_id,
                    reservation.amount_units,
                ),
            )

            if task_cursor.rowcount != 1:
                raise ReservationError("Unable to confirm task spending.")

        return settled

    def release_reserved_payment(
        self,
        *,
        reservation_id: str,
        user_id: str,
    ) -> PaymentReservation:
        """Release funds only when submission has not occurred."""

        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")

            row = connection.execute(
                """
                SELECT reservation.*,
                       task.status AS task_status,
                       task.pending_units AS task_pending_units,
                       task.updated_at AS task_updated_at
                FROM payment_reservations AS reservation
                INNER JOIN tasks AS task
                    ON task.task_id = reservation.task_id
                WHERE reservation.reservation_id = ?
                AND task.user_id = ?
                """,
                (reservation_id, user_id),
            ).fetchone()

            if row is None:
                raise ReservationError("Financial reservation not found.")

            reservation = self._to_reservation(row)

            if reservation.status is not ReservationStatus.RESERVED:
                raise ReservationError("Reservation cannot be released.")

            if row["task_status"] not in (
                TaskStatus.RUNNING.value,
                TaskStatus.BLOCKED.value,
            ):
                raise ReservationError("Invalid task state for reservation release.")

            if row["task_pending_units"] != reservation.amount_units:
                raise FinancialExecutionBlockedError(
                    "Inconsistent reserved task budget."
                )

            guard = connection.execute(
                """
                SELECT payment_id
                FROM payment_execution_guard
                WHERE id = 1
                """
            ).fetchone()

            if guard is not None:
                raise FinancialExecutionBlockedError(
                    "A financial execution guard is active."
                )

            now = max(
                reservation.updated_at,
                row["task_updated_at"],
                int(time()),
            )

            if reservation.payment_id is None:
                if reservation.signing_started:
                    raise FinancialExecutionBlockedError(
                        "Signing outcome requires investigation."
                    )

            else:
                payment_row = connection.execute(
                    """
                    SELECT *
                    FROM payment_traces
                    WHERE payment_id = ?
                    """,
                    (reservation.payment_id,),
                ).fetchone()

                if payment_row is None:
                    raise ReservationError("Associated payment not found.")

                payment = PaymentTrace(**dict(payment_row))

                if (
                    payment.status != "SIGNED"
                    or payment.transaction_hash is not None
                    or payment.reported_amount_units is not None
                ):
                    raise FinancialExecutionBlockedError(
                        "Payment cannot be safely cancelled."
                    )

                if (
                    not reservation.signing_started
                    or payment.amount_units != reservation.amount_units
                ):
                    raise FinancialExecutionBlockedError(
                        "Inconsistent payment authorization."
                    )

                now = max(now, payment.updated_at)

                payment_cursor = connection.execute(
                    """
                    UPDATE payment_traces
                    SET status = 'CANCELLED',
                        updated_at = ?
                    WHERE payment_id = ?
                    AND status = 'SIGNED'
                    AND transaction_hash IS NULL
                    AND reported_amount_units IS NULL
                    """,
                    (
                        now,
                        payment.payment_id,
                    ),
                )

                if payment_cursor.rowcount != 1:
                    raise ReservationError("Unable to cancel payment authorization.")

            reservation_cursor = connection.execute(
                """
                UPDATE payment_reservations
                SET status = 'RELEASED',
                    updated_at = ?
                WHERE reservation_id = ?
                AND status = 'RESERVED'
                """,
                (
                    now,
                    reservation_id,
                ),
            )

            if reservation_cursor.rowcount != 1:
                raise ReservationError("Unable to release financial reservation.")

            task_cursor = connection.execute(
                """
                UPDATE tasks
                SET pending_units = pending_units - ?,
                    updated_at = ?
                WHERE task_id = ?
                AND user_id = ?
                AND status IN ('RUNNING', 'BLOCKED')
                AND pending_units = ?
                """,
                (
                    reservation.amount_units,
                    now,
                    reservation.task_id,
                    user_id,
                    reservation.amount_units,
                ),
            )

            if task_cursor.rowcount != 1:
                raise ReservationError("Unable to release task spending.")

            updated = connection.execute(
                """
                SELECT *
                FROM payment_reservations
                WHERE reservation_id = ?
                """,
                (reservation_id,),
            ).fetchone()

            if updated is None:
                raise ReservationError("Unable to retrieve released reservation.")

            result = self._to_reservation(updated)

        return result

    def mark_reserved_payment_pending(
        self,
        *,
        reservation_id: str,
        user_id: str,
    ) -> PaymentTrace:
        """Preserve uncertain spending and block task execution."""

        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")

            row = connection.execute(
                """
                SELECT reservation.*,
                       task.status AS task_status,
                       task.pending_units AS task_pending_units,
                       task.updated_at AS task_updated_at
                FROM payment_reservations AS reservation
                INNER JOIN tasks AS task
                    ON task.task_id = reservation.task_id
                WHERE reservation.reservation_id = ?
                AND task.user_id = ?
                """,
                (reservation_id, user_id),
            ).fetchone()

            if row is None:
                raise ReservationError("Financial reservation not found.")

            reservation = self._to_reservation(row)

            if (
                reservation.status is not ReservationStatus.RESERVED
                or not reservation.signing_started
                or reservation.payment_id is None
            ):
                raise ReservationError("Reservation has no unresolved payment.")

            if row["task_status"] not in (
                TaskStatus.RUNNING.value,
                TaskStatus.BLOCKED.value,
            ):
                raise ReservationError("Invalid task state for pending payment.")

            if row["task_pending_units"] != reservation.amount_units:
                raise FinancialExecutionBlockedError(
                    "Inconsistent reserved task budget."
                )

            payment_row = connection.execute(
                """
                SELECT *
                FROM payment_traces
                WHERE payment_id = ?
                """,
                (reservation.payment_id,),
            ).fetchone()

            if payment_row is None:
                raise ReservationError("Associated payment not found.")

            payment = PaymentTrace(**dict(payment_row))

            if (
                payment.status not in ("SUBMITTED", "PENDING")
                or payment.amount_units != reservation.amount_units
                or payment.transaction_hash is not None
                or payment.reported_amount_units is not None
            ):
                raise ReservationError("Payment cannot be marked pending.")

            now = max(
                reservation.updated_at,
                payment.updated_at,
                row["task_updated_at"],
                int(time()),
            )

            payment_cursor = connection.execute(
                """
                UPDATE payment_traces
                SET status = 'PENDING',
                    updated_at = ?
                WHERE payment_id = ?
                AND status IN ('SUBMITTED', 'PENDING')
                AND transaction_hash IS NULL
                AND reported_amount_units IS NULL
                """,
                (now, payment.payment_id),
            )

            if payment_cursor.rowcount != 1:
                raise ReservationError("Unable to preserve pending payment.")

            task_cursor = connection.execute(
                """
                UPDATE tasks
                SET status = 'BLOCKED',
                    updated_at = ?
                WHERE task_id = ?
                AND user_id = ?
                AND status IN ('RUNNING', 'BLOCKED')
                AND pending_units = ?
                """,
                (
                    now,
                    reservation.task_id,
                    user_id,
                    reservation.amount_units,
                ),
            )

            if task_cursor.rowcount != 1:
                raise ReservationError("Unable to block task execution.")

            updated = connection.execute(
                """
                SELECT *
                FROM payment_traces
                WHERE payment_id = ?
                """,
                (payment.payment_id,),
            ).fetchone()

            if updated is None:
                raise ReservationError("Unable to retrieve pending payment.")

            result = PaymentTrace(**dict(updated))

        return result

    def complete_payment_delivery(
        self,
        *,
        reservation_id: str,
        user_id: str,
    ) -> None:
        """Release the execution guard after validated service delivery."""

        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")

            row = connection.execute(
                """
                SELECT reservation.*,
                       task.status AS task_status,
                       task.pending_units AS task_pending_units,
                       task.confirmed_units AS task_confirmed_units
                FROM payment_reservations AS reservation
                INNER JOIN tasks AS task
                    ON task.task_id = reservation.task_id
                WHERE reservation.reservation_id = ?
                AND task.user_id = ?
                """,
                (reservation_id, user_id),
            ).fetchone()

            if row is None:
                raise ReservationError("Financial reservation not found.")

            reservation = self._to_reservation(row)

            if (
                reservation.status is not ReservationStatus.CONFIRMED
                or not reservation.signing_started
                or reservation.payment_id is None
            ):
                raise ReservationError("Payment has not been confirmed.")

            if row["task_status"] != TaskStatus.RUNNING.value:
                raise ReservationError("Task is not running.")

            if (
                row["task_pending_units"] != 0
                or row["task_confirmed_units"] < reservation.amount_units
            ):
                raise FinancialExecutionBlockedError(
                    "Inconsistent confirmed task budget."
                )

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
                    AND amount_units = ?
                    AND transaction_hash IS NOT NULL
                )
                """,
                (
                    reservation.payment_id,
                    reservation.payment_id,
                    reservation.amount_units,
                ),
            )

            if cursor.rowcount != 1:
                raise ReservationError("Unable to release payment execution guard.")

    def block_failed_delivery(
        self,
        *,
        reservation_id: str,
        user_id: str,
    ) -> Task:
        """Block a task after settlement without successful delivery."""

        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")

            row = connection.execute(
                """
                SELECT task.*
                FROM tasks AS task
                INNER JOIN payment_reservations AS reservation
                    ON reservation.task_id = task.task_id
                INNER JOIN payment_traces AS payment
                    ON payment.payment_id = reservation.payment_id
                INNER JOIN payment_execution_guard AS guard
                    ON guard.payment_id = payment.payment_id
                WHERE reservation.reservation_id = ?
                AND task.user_id = ?
                AND reservation.status = 'CONFIRMED'
                AND payment.status = 'SETTLED'
                AND payment.amount_units = reservation.amount_units
                AND payment.transaction_hash IS NOT NULL
                AND guard.id = 1
                """,
                (reservation_id, user_id),
            ).fetchone()

            if row is None:
                raise ReservationError("Confirmed payment delivery not found.")

            task = self._to_task(row)

            if task.status is TaskStatus.BLOCKED:
                return task

            if task.status is not TaskStatus.RUNNING:
                raise ReservationError("Invalid task state for delivery failure.")

            updated = task.transition(TaskStatus.BLOCKED)

            cursor = connection.execute(
                """
                UPDATE tasks
                SET status = ?,
                    updated_at = ?
                WHERE task_id = ?
                AND user_id = ?
                AND status = 'RUNNING'
                """,
                (
                    updated.status.value,
                    updated.updated_at,
                    task.task_id,
                    user_id,
                ),
            )

            if cursor.rowcount != 1:
                raise ReservationError("Unable to block failed delivery.")

        return updated

    def reconcile_reserved_payment(
        self,
        *,
        reservation_id: str,
        user_id: str,
        rpc_call: RpcCall,
    ) -> PaymentTrace:
        """Reconcile an expired authorization and release reserved funds."""

        def load_state(
            connection: sqlite3.Connection,
        ) -> tuple[PaymentReservation, Task, PaymentTrace]:
            reservation_row = connection.execute(
                """
                SELECT reservation.*
                FROM payment_reservations AS reservation
                INNER JOIN tasks AS task
                    ON task.task_id = reservation.task_id
                WHERE reservation.reservation_id = ?
                AND task.user_id = ?
                """,
                (reservation_id, user_id),
            ).fetchone()

            if reservation_row is None:
                raise ReservationError("Financial reservation not found.")

            reservation = self._to_reservation(reservation_row)

            if (
                reservation.status is not ReservationStatus.RESERVED
                or not reservation.signing_started
                or reservation.payment_id is None
            ):
                raise ReservationError(
                    "Reservation is not eligible for reconciliation."
                )

            task_row = connection.execute(
                """
                SELECT *
                FROM tasks
                WHERE task_id = ?
                AND user_id = ?
                """,
                (reservation.task_id, user_id),
            ).fetchone()

            if task_row is None:
                raise ReservationError("Associated task not found.")

            task = self._to_task(task_row)

            if task.status not in (
                TaskStatus.RUNNING,
                TaskStatus.BLOCKED,
            ):
                raise ReservationError("Invalid task state for reconciliation.")

            if task.pending_units != reservation.amount_units:
                raise FinancialExecutionBlockedError(
                    "Inconsistent reserved task budget."
                )

            payment_row = connection.execute(
                """
                SELECT *
                FROM payment_traces
                WHERE payment_id = ?
                """,
                (reservation.payment_id,),
            ).fetchone()

            if payment_row is None:
                raise ReservationError("Associated payment not found.")

            payment = PaymentTrace(**dict(payment_row))

            if (
                payment.status not in ("SUBMITTED", "PENDING")
                or payment.amount_units != reservation.amount_units
                or payment.transaction_hash is not None
                or payment.reported_amount_units is not None
            ):
                raise ReservationError("Payment is not eligible for reconciliation.")

            guard = connection.execute(
                """
                SELECT payment_id
                FROM payment_execution_guard
                WHERE id = 1
                """
            ).fetchone()

            if guard is not None:
                raise FinancialExecutionBlockedError(
                    "Active financial guard requires investigation."
                )

            return reservation, task, payment

        # Read a consistent snapshot before the external RPC call.
        with self._connection() as connection:
            connection.execute("BEGIN")

            original_reservation, original_task, original_payment = load_state(
                connection
            )

        # No database write lock is held during blockchain verification.
        evidence = verify_expired_authorization(
            trace=original_payment,
            rpc_call=rpc_call,
        )

        try:
            with self._connection() as connection:
                connection.execute("BEGIN IMMEDIATE")

                reservation, task, payment = load_state(connection)

                if (
                    reservation != original_reservation
                    or task != original_task
                    or payment != original_payment
                ):
                    raise FinancialExecutionBlockedError(
                        "Financial state changed during reconciliation."
                    )

                now = max(
                    reservation.updated_at,
                    task.updated_at,
                    payment.updated_at,
                    int(time()),
                )

                evidence_cursor = connection.execute(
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

                if evidence_cursor.rowcount != 1:
                    raise ReservationError("Unable to persist reconciliation evidence.")

                payment_cursor = connection.execute(
                    """
                    UPDATE payment_traces
                    SET status = 'EXPIRED',
                        updated_at = ?
                    WHERE payment_id = ?
                    AND status IN ('PENDING', 'SUBMITTED')
                    AND transaction_hash IS NULL
                    AND reported_amount_units IS NULL
                    """,
                    (now, payment.payment_id),
                )

                if payment_cursor.rowcount != 1:
                    raise ReservationError("Unable to expire payment authorization.")

                reservation_cursor = connection.execute(
                    """
                    UPDATE payment_reservations
                    SET status = 'RELEASED',
                        updated_at = ?
                    WHERE reservation_id = ?
                    AND payment_id = ?
                    AND status = 'RESERVED'
                    AND amount_units = ?
                    """,
                    (
                        now,
                        reservation.reservation_id,
                        payment.payment_id,
                        reservation.amount_units,
                    ),
                )

                if reservation_cursor.rowcount != 1:
                    raise ReservationError("Unable to release reconciled reservation.")

                task_cursor = connection.execute(
                    """
                    UPDATE tasks
                    SET pending_units = pending_units - ?,
                        status = 'BLOCKED',
                        updated_at = ?
                    WHERE task_id = ?
                    AND user_id = ?
                    AND status IN ('RUNNING', 'BLOCKED')
                    AND pending_units = ?
                    """,
                    (
                        reservation.amount_units,
                        now,
                        task.task_id,
                        user_id,
                        reservation.amount_units,
                    ),
                )

                if task_cursor.rowcount != 1:
                    raise ReservationError("Unable to reconcile task spending.")

                updated = connection.execute(
                    """
                    SELECT *
                    FROM payment_traces
                    WHERE payment_id = ?
                    """,
                    (payment.payment_id,),
                ).fetchone()

                if updated is None:
                    raise ReservationError("Unable to retrieve reconciled payment.")

                result = PaymentTrace(**dict(updated))

        except sqlite3.IntegrityError as exc:
            raise ReservationError(
                "Invalid or duplicate reconciliation evidence."
            ) from exc

        return result

    def transition(
        self,
        *,
        task_id: str,
        user_id: str,
        target: TaskStatus,
    ) -> Task:
        """Transition a task while preserving financial invariants."""

        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")

            row = connection.execute(
                """
                SELECT *
                FROM tasks
                WHERE task_id = ?
                AND user_id = ?
                """,
                (task_id, user_id),
            ).fetchone()

            if row is None:
                raise TaskNotFoundError("Task not found.")

            current = self._to_task(row)
            updated = current.transition(target)

            if target in (
                TaskStatus.COMPLETED,
                TaskStatus.FAILED,
            ):
                active_reservation = connection.execute(
                    """
                    SELECT reservation_id
                    FROM payment_reservations
                    WHERE task_id = ?
                    AND status = 'RESERVED'
                    LIMIT 1
                    """,
                    (task_id,),
                ).fetchone()

                if active_reservation is not None:
                    raise FinancialExecutionBlockedError(
                        "Task has an active financial reservation."
                    )

                active_guard = connection.execute(
                    """
                    SELECT guard.payment_id
                    FROM payment_execution_guard AS guard
                    INNER JOIN payment_reservations AS reservation
                        ON reservation.payment_id = guard.payment_id
                    WHERE guard.id = 1
                    AND reservation.task_id = ?
                    """,
                    (task_id,),
                ).fetchone()

                if active_guard is not None:
                    raise FinancialExecutionBlockedError(
                        "Task is awaiting payment delivery."
                    )

                unresolved_payment = connection.execute(
                    """
                    SELECT payment.payment_id
                    FROM payment_traces AS payment
                    INNER JOIN payment_reservations AS reservation
                        ON reservation.payment_id = payment.payment_id
                    WHERE reservation.task_id = ?
                    AND payment.status IN (
                        'SIGNED',
                        'SUBMITTED',
                        'PENDING'
                    )
                    LIMIT 1
                    """,
                    (task_id,),
                ).fetchone()

                if unresolved_payment is not None:
                    raise FinancialExecutionBlockedError(
                        "Task has an unresolved payment."
                    )

            cursor = connection.execute(
                """
                UPDATE tasks
                SET status = ?,
                    updated_at = ?
                WHERE task_id = ?
                AND user_id = ?
                AND status = ?
                """,
                (
                    updated.status.value,
                    updated.updated_at,
                    current.task_id,
                    current.user_id,
                    current.status.value,
                ),
            )

            if cursor.rowcount != 1:
                raise TaskRepositoryError("Unable to transition task.")

        return updated

    def list_task_payments(
        self,
        *,
        task_id: str,
        user_id: str,
    ) -> list[PaymentTrace]:
        """Return payment traces belonging to an authorized task."""

        with self._connection() as connection:
            connection.execute("BEGIN")

            task = connection.execute(
                """
                SELECT task_id
                FROM tasks
                WHERE task_id = ?
                AND user_id = ?
                """,
                (task_id, user_id),
            ).fetchone()

            if task is None:
                raise TaskNotFoundError("Task not found.")

            rows = connection.execute(
                """
                SELECT payment.*
                FROM payment_traces AS payment
                INNER JOIN payment_reservations AS reservation
                    ON reservation.payment_id = payment.payment_id
                INNER JOIN tasks AS task
                    ON task.task_id = reservation.task_id
                WHERE task.task_id = ?
                AND task.user_id = ?
                ORDER BY payment.created_at DESC,
                         payment.payment_id DESC
                """,
                (task_id, user_id),
            ).fetchall()

            return [PaymentTrace(**dict(row)) for row in rows]
