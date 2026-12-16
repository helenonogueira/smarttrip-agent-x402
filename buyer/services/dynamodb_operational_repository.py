"""DynamoDB operational persistence for SmartTrip."""

import re
from dataclasses import asdict, replace
from hashlib import sha256
from time import time
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import uuid4

from boto3.dynamodb.types import (
    TypeDeserializer,
    TypeSerializer,
)
from botocore.exceptions import ClientError

from buyer.services.dynamodb_task_repository import (
    DynamoDBTaskRepository,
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
    PaymentTraceError,
)
from buyer.services.payment_validator import (
    ALLOWED_NETWORK,
    SERVICE_PRICES,
    USDC_ADDRESS,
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
from buyer.services.task_repository import TaskRepositoryError


class DynamoDBOperationalRepository(DynamoDBTaskRepository):
    """Operational storage with atomic financial reservations."""

    @staticmethod
    def _lock_key() -> dict[str, Any]:
        return {
            "pk": {"S": "WALLET#BUYER"},
            "sk": {"S": "LOCK"},
        }

    @staticmethod
    def _reservation_key(
        task_id: str,
        reservation_id: str,
    ) -> dict[str, Any]:
        return {
            "pk": {"S": f"TASK#{task_id}"},
            "sk": {"S": f"RESERVATION#{reservation_id}"},
        }

    @staticmethod
    def _reservation_reference_key(
        reservation_id: str,
    ) -> dict[str, Any]:
        return {
            "pk": {"S": f"RESERVATION#{reservation_id}"},
            "sk": {"S": "REFERENCE"},
        }

    @classmethod
    def _reservation_item(
        cls,
        reservation: PaymentReservation,
    ) -> dict[str, Any]:
        return {
            **cls._reservation_key(
                reservation.task_id,
                reservation.reservation_id,
            ),
            "entity": {"S": "RESERVATION"},
            "reservation_id": {"S": reservation.reservation_id},
            "task_id": {"S": reservation.task_id},
            "payment_id": (
                {"S": reservation.payment_id}
                if reservation.payment_id is not None
                else {"NULL": True}
            ),
            "amount_units": {"N": str(reservation.amount_units)},
            "status": {"S": reservation.status.value},
            "created_at": {"N": str(reservation.created_at)},
            "updated_at": {"N": str(reservation.updated_at)},
            "signing_started": {"BOOL": reservation.signing_started},
            "version": {"N": "0"},
        }

    @staticmethod
    def _to_reservation(
        item: dict[str, Any],
    ) -> PaymentReservation:
        return PaymentReservation(
            reservation_id=item["reservation_id"]["S"],
            task_id=item["task_id"]["S"],
            payment_id=item["payment_id"].get("S"),
            amount_units=int(item["amount_units"]["N"]),
            status=ReservationStatus(item["status"]["S"]),
            created_at=int(item["created_at"]["N"]),
            updated_at=int(item["updated_at"]["N"]),
            signing_started=item["signing_started"]["BOOL"],
        )

    def _read_item(
        self,
        key: dict[str, Any],
    ) -> dict[str, Any] | None:
        try:
            response = self._client.get_item(
                TableName=self._table_name,
                Key=key,
                ConsistentRead=True,
            )
        except ClientError as exc:
            raise ReservationError("Unable to retrieve financial record.") from exc

        item: dict[str, Any] | None = response.get("Item")

        return item

    def _conditional_put(
        self,
        item: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "Put": {
                "TableName": self._table_name,
                "Item": item,
                "ConditionExpression": ("attribute_not_exists(pk)"),
            }
        }

    def claim_paid_consultation(
        self,
        *,
        task_id: str,
        user_id: str,
        url: str,
    ) -> None:
        """Claim a paid consultation before financial execution."""

        parsed = urlsplit(url)

        if parsed.path not in SERVICE_PRICES:
            raise ReservationError("Invalid paid consultation resource.")

        query = urlencode(
            sorted(
                parse_qsl(
                    parsed.query,
                    keep_blank_values=True,
                )
            )
        )

        resource = f"{parsed.path}?{query}"

        fingerprint = sha256(resource.encode("utf-8")).hexdigest()

        item = {
            "pk": {"S": f"TASK#{task_id}"},
            "sk": {"S": f"CONSULTATION#{fingerprint}"},
            "entity": {"S": "PAID_CONSULTATION"},
            "task_id": {"S": task_id},
            "user_id": {"S": user_id},
            "resource_hash": {"S": fingerprint},
            "created_at": {"N": str(int(time()))},
        }

        try:
            self._client.transact_write_items(
                TransactItems=[
                    {
                        "ConditionCheck": {
                            "TableName": self._table_name,
                            "Key": self._task_key(task_id),
                            "ConditionExpression": (
                                "user_id = :user AND #status = :running"
                            ),
                            "ExpressionAttributeNames": {
                                "#status": "status",
                            },
                            "ExpressionAttributeValues": {
                                ":user": {"S": user_id},
                                ":running": {
                                    "S": TaskStatus.RUNNING.value,
                                },
                            },
                        }
                    },
                    self._conditional_put(item),
                ]
            )

        except ClientError as exc:
            raise FinancialExecutionBlockedError(
                "Paid consultation could not be claimed safely."
            ) from exc

    def reserve(
        self,
        *,
        task_id: str,
        user_id: str,
        amount_units: int,
    ) -> PaymentReservation:
        """Atomically reserve funds before wallet signing."""

        if type(amount_units) is not int or amount_units not in SERVICE_PRICES.values():
            raise ReservationError("Invalid financial reservation amount.")

        task_item = self._get_owned_item(
            task_id=task_id,
            user_id=user_id,
        )

        task = self._to_task(task_item)

        if task.status is not TaskStatus.RUNNING:
            raise ReservationError("Only running tasks can reserve funds.")

        if amount_units > task.available_units:
            raise InsufficientBudgetError("Insufficient task budget.")

        if task.pending_units != 0:
            raise FinancialExecutionBlockedError("Task has unresolved spending.")

        if self._read_item(self._lock_key()) is not None:
            raise FinancialExecutionBlockedError(
                "A financial execution lock is active."
            )

        now = max(task.updated_at, int(time()))

        reservation = PaymentReservation(
            reservation_id=uuid4().hex,
            task_id=task_id,
            payment_id=None,
            amount_units=amount_units,
            status=ReservationStatus.RESERVED,
            created_at=now,
            updated_at=now,
        )

        updated_task = replace(
            task,
            pending_units=amount_units,
            updated_at=now,
        )

        version = int(task_item["version"]["N"])

        updated_item = self._task_item(updated_task)
        updated_item["version"] = {"N": str(version + 1)}

        reference = {
            **self._reservation_reference_key(reservation.reservation_id),
            "entity": {"S": "RESERVATION_REFERENCE"},
            "task_id": {"S": task_id},
            "user_id": {"S": user_id},
        }

        lock = {
            **self._lock_key(),
            "entity": {"S": "FINANCIAL_LOCK"},
            "phase": {"S": "RESERVED"},
            "task_id": {"S": task_id},
            "user_id": {"S": user_id},
            "reservation_id": {"S": reservation.reservation_id},
            "created_at": {"N": str(now)},
            "version": {"N": "0"},
        }

        try:
            self._client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._table_name,
                            "Item": updated_item,
                            "ConditionExpression": (
                                "#version = :version "
                                "AND user_id = :user "
                                "AND #status = :running "
                                "AND pending_units = :zero "
                                "AND budget_limit_units = :budget "
                                "AND confirmed_units = :confirmed"
                            ),
                            "ExpressionAttributeNames": {
                                "#version": "version",
                                "#status": "status",
                            },
                            "ExpressionAttributeValues": {
                                ":version": {"N": str(version)},
                                ":user": {"S": user_id},
                                ":running": {"S": "RUNNING"},
                                ":zero": {"N": "0"},
                                ":budget": {"N": str(task.budget_limit_units)},
                                ":confirmed": {"N": str(task.confirmed_units)},
                            },
                        }
                    },
                    self._conditional_put(self._reservation_item(reservation)),
                    self._conditional_put(reference),
                    self._conditional_put(lock),
                ]
            )
        except ClientError as exc:
            raise FinancialExecutionBlockedError(
                "Unable to safely reserve task budget."
            ) from exc

        return reservation

    def get_reservation(
        self,
        *,
        reservation_id: str,
        user_id: str,
    ) -> PaymentReservation:
        """Retrieve a reservation belonging to its owner."""

        reference = self._read_item(self._reservation_reference_key(reservation_id))

        if reference is None or reference.get("user_id", {}).get("S") != user_id:
            raise ReservationError("Financial reservation not found.")

        task_id = reference["task_id"]["S"]

        self.get(
            task_id=task_id,
            user_id=user_id,
        )

        item = self._read_item(
            self._reservation_key(
                task_id,
                reservation_id,
            )
        )

        if item is None:
            raise ReservationError("Financial reservation not found.")

        return self._to_reservation(item)

    def list_reservations(
        self,
        *,
        task_id: str,
        user_id: str,
    ) -> list[PaymentReservation]:
        """Return reservations for an authorized task."""

        self.get(
            task_id=task_id,
            user_id=user_id,
        )

        reservations: list[PaymentReservation] = []

        parameters: dict[str, Any] = {
            "TableName": self._table_name,
            "KeyConditionExpression": ("pk = :pk AND begins_with(sk, :prefix)"),
            "ExpressionAttributeValues": {
                ":pk": {"S": f"TASK#{task_id}"},
                ":prefix": {"S": "RESERVATION#"},
            },
            "ConsistentRead": True,
        }

        while True:
            try:
                response = self._client.query(**parameters)
            except ClientError as exc:
                raise ReservationError(
                    "Unable to list financial reservations."
                ) from exc

            for item in response.get("Items", []):
                reservations.append(self._to_reservation(item))

            last_key = response.get("LastEvaluatedKey")

            if not last_key:
                break

            parameters["ExclusiveStartKey"] = last_key

        return sorted(
            reservations,
            key=lambda reservation: (
                reservation.created_at,
                reservation.reservation_id,
            ),
        )

    def transition(
        self,
        *,
        task_id: str,
        user_id: str,
        target: TaskStatus,
    ) -> Task:
        """Transition a task while preserving financial invariants."""

        task_item = self._get_owned_item(
            task_id=task_id,
            user_id=user_id,
        )

        current = self._to_task(task_item)
        updated = current.transition(target)

        version = int(task_item["version"]["N"])

        updated_item = self._task_item(updated)
        updated_item["version"] = {"N": str(version + 1)}

        operations: list[dict[str, Any]] = [
            {
                "Put": {
                    "TableName": self._table_name,
                    "Item": updated_item,
                    "ConditionExpression": (
                        "#version = :version "
                        "AND user_id = :user "
                        "AND #status = :status "
                        "AND pending_units = :pending "
                        "AND confirmed_units = :confirmed "
                        "AND budget_limit_units = :budget"
                    ),
                    "ExpressionAttributeNames": {
                        "#version": "version",
                        "#status": "status",
                    },
                    "ExpressionAttributeValues": {
                        ":version": {"N": str(version)},
                        ":user": {"S": user_id},
                        ":status": {"S": current.status.value},
                        ":pending": {"N": str(current.pending_units)},
                        ":confirmed": {"N": str(current.confirmed_units)},
                        ":budget": {"N": str(current.budget_limit_units)},
                    },
                }
            }
        ]

        if target in (
            TaskStatus.COMPLETED,
            TaskStatus.FAILED,
        ):
            lock = self._read_item(self._lock_key())

            if lock is not None and lock.get("task_id", {}).get("S") == task_id:
                raise FinancialExecutionBlockedError(
                    "Task has unresolved financial execution."
                )

            operations.append(
                {
                    "ConditionCheck": {
                        "TableName": self._table_name,
                        "Key": self._lock_key(),
                        "ConditionExpression": (
                            "attribute_not_exists(pk) OR task_id <> :task"
                        ),
                        "ExpressionAttributeValues": {
                            ":task": {"S": task_id},
                        },
                    }
                }
            )

        try:
            self._client.transact_write_items(TransactItems=operations)
        except ClientError as exc:
            raise TaskRepositoryError("Unable to safely transition task.") from exc

        return updated

    @staticmethod
    def _payment_key(
        task_id: str,
        payment_id: str,
    ) -> dict[str, Any]:
        return {
            "pk": {"S": f"TASK#{task_id}"},
            "sk": {"S": f"PAYMENT#{payment_id}"},
        }

    @classmethod
    def _payment_item(
        cls,
        task_id: str,
        payment: PaymentTrace,
    ) -> dict[str, Any]:
        serializer = TypeSerializer()

        return {
            **cls._payment_key(
                task_id,
                payment.payment_id,
            ),
            "entity": {"S": "PAYMENT"},
            "version": {"N": "0"},
            **{
                key: serializer.serialize(value)
                for key, value in asdict(payment).items()
            },
        }

    @staticmethod
    def _to_payment(
        item: dict[str, Any],
    ) -> PaymentTrace:
        deserializer = TypeDeserializer()

        values = {
            key: deserializer.deserialize(value)
            for key, value in item.items()
            if key
            not in (
                "pk",
                "sk",
                "entity",
                "version",
            )
        }

        for field in (
            "amount_units",
            "valid_after",
            "valid_before",
            "created_at",
            "updated_at",
            "reported_amount_units",
        ):
            if values[field] is not None:
                values[field] = int(values[field])

        return PaymentTrace(**values)

    def _version_condition(
        self,
        item: dict[str, Any],
    ) -> dict[str, Any]:
        condition = "#version = :version"

        values = {
            ":version": item["version"],
        }

        if item["pk"] == self._lock_key()["pk"]:
            condition += " AND reservation_id = :reservation"
            values[":reservation"] = item["reservation_id"]

        return {
            "ConditionExpression": condition,
            "ExpressionAttributeNames": {
                "#version": "version",
            },
            "ExpressionAttributeValues": values,
        }

    def _versioned_put(
        self,
        previous: dict[str, Any],
        updated: dict[str, Any],
    ) -> dict[str, Any]:
        version = int(previous["version"]["N"])

        item = {
            **updated,
            "version": {"N": str(version + 1)},
        }

        return {
            "Put": {
                "TableName": self._table_name,
                "Item": item,
                **self._version_condition(previous),
            }
        }

    def _version_check(
        self,
        item: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "ConditionCheck": {
                "TableName": self._table_name,
                "Key": {
                    "pk": item["pk"],
                    "sk": item["sk"],
                },
                **self._version_condition(item),
            }
        }

    def _financial_transaction(
        self,
        operations: list[dict[str, Any]],
    ) -> None:
        try:
            self._client.transact_write_items(TransactItems=operations)
        except ClientError as exc:
            raise FinancialExecutionBlockedError(
                "Unable to safely persist financial state."
            ) from exc

    def _financial_context(
        self,
        *,
        reservation_id: str,
        user_id: str,
        expected_phase: str,
    ) -> tuple[
        dict[str, Any],
        dict[str, Any],
        dict[str, Any],
    ]:
        reservation = self.get_reservation(
            reservation_id=reservation_id,
            user_id=user_id,
        )

        task_item = self._get_owned_item(
            task_id=reservation.task_id,
            user_id=user_id,
        )

        reservation_item = self._read_item(
            self._reservation_key(
                reservation.task_id,
                reservation_id,
            )
        )

        lock = self._read_item(self._lock_key())

        if reservation_item is None or lock is None:
            raise FinancialExecutionBlockedError("Missing financial execution state.")

        if (
            lock.get("reservation_id", {}).get("S") != reservation_id
            or lock.get("task_id", {}).get("S") != reservation.task_id
            or lock.get("user_id", {}).get("S") != user_id
            or lock.get("phase", {}).get("S") != expected_phase
        ):
            raise FinancialExecutionBlockedError(
                "Unexpected financial execution state."
            )

        return task_item, reservation_item, lock

    def _active_payment(
        self,
        reservation: PaymentReservation,
    ) -> tuple[dict[str, Any], PaymentTrace]:
        if (
            reservation.status is not ReservationStatus.RESERVED
            or not reservation.signing_started
            or reservation.payment_id is None
        ):
            raise ReservationError("Reservation has no active authorization.")

        item = self._read_item(
            self._payment_key(
                reservation.task_id,
                reservation.payment_id,
            )
        )

        if item is None:
            raise FinancialExecutionBlockedError("Missing payment authorization.")

        payment = self._to_payment(item)

        if payment.amount_units != reservation.amount_units:
            raise FinancialExecutionBlockedError("Inconsistent authorization amount.")

        return item, payment

    def begin_signing(
        self,
        *,
        reservation_id: str,
        user_id: str,
    ) -> PaymentReservation:
        """Persist signing intent before wallet invocation."""

        task_item, reservation_item, lock = self._financial_context(
            reservation_id=reservation_id,
            user_id=user_id,
            expected_phase="RESERVED",
        )

        task = self._to_task(task_item)
        reservation = self._to_reservation(reservation_item)

        if (
            reservation.status is not ReservationStatus.RESERVED
            or reservation.signing_started
            or reservation.payment_id is not None
            or task.status is not TaskStatus.RUNNING
            or task.pending_units != reservation.amount_units
        ):
            raise FinancialExecutionBlockedError("Signing cannot be initiated.")

        updated = replace(
            reservation,
            signing_started=True,
            updated_at=max(
                reservation.updated_at,
                int(time()),
            ),
        )

        updated_lock = {
            **lock,
            "phase": {"S": "SIGNING"},
        }

        self._financial_transaction(
            [
                self._version_check(task_item),
                self._versioned_put(
                    reservation_item,
                    self._reservation_item(updated),
                ),
                self._versioned_put(
                    lock,
                    updated_lock,
                ),
            ]
        )

        return updated

    def attach_signed_payment(
        self,
        *,
        reservation_id: str,
        user_id: str,
        resource_url: str,
        signed: SignedAuthorization,
    ) -> PaymentTrace:
        """Persist authorization metadata without signatures."""

        task_item, reservation_item, lock = self._financial_context(
            reservation_id=reservation_id,
            user_id=user_id,
            expected_phase="SIGNING",
        )

        task = self._to_task(task_item)
        reservation = self._to_reservation(reservation_item)

        if (
            reservation.status is not ReservationStatus.RESERVED
            or not reservation.signing_started
            or reservation.payment_id is not None
            or task.status is not TaskStatus.RUNNING
            or task.pending_units != reservation.amount_units
        ):
            raise FinancialExecutionBlockedError("Authorization cannot be associated.")

        if (
            type(signed.amount_units) is not int
            or signed.amount_units != reservation.amount_units
            or signed.amount_units not in SERVICE_PRICES.values()
        ):
            raise ReservationError("Authorization amount differs from reservation.")

        if (
            not isinstance(signed.nonce, bytes)
            or len(signed.nonce) != 32
            or not any(signed.nonce)
        ):
            raise PaymentTraceError("Invalid payment trace nonce.")

        now = int(time())

        if signed.valid_before <= now:
            raise PaymentTraceError("Cannot record expired authorization.")

        payment = PaymentTrace(
            payment_id=uuid4().hex,
            resource_url=resource_url,
            network=ALLOWED_NETWORK,
            asset=USDC_ADDRESS.lower(),
            payer=signed.sender.lower(),
            recipient=signed.recipient.lower(),
            amount_units=signed.amount_units,
            nonce="0x" + signed.nonce.hex(),
            valid_after=signed.valid_after,
            valid_before=signed.valid_before,
            status="SIGNED",
            transaction_hash=None,
            reported_amount_units=None,
            created_at=now,
            updated_at=now,
        )

        updated_reservation = replace(
            reservation,
            payment_id=payment.payment_id,
            updated_at=max(
                reservation.updated_at,
                now,
            ),
        )

        nonce_key = (
            f"NONCE#{payment.network}#{payment.asset}#{payment.payer}#{payment.nonce}"
        )

        nonce_reference = {
            "pk": {"S": nonce_key},
            "sk": {"S": "UNIQUE"},
            "entity": {"S": "NONCE"},
            "payment_id": {"S": payment.payment_id},
            "task_id": {"S": task.task_id},
        }

        updated_lock = {
            **lock,
            "phase": {"S": "SIGNED"},
            "payment_id": {"S": payment.payment_id},
        }

        self._financial_transaction(
            [
                self._version_check(task_item),
                self._versioned_put(
                    reservation_item,
                    self._reservation_item(updated_reservation),
                ),
                self._conditional_put(
                    self._payment_item(
                        task.task_id,
                        payment,
                    )
                ),
                self._conditional_put(nonce_reference),
                self._versioned_put(
                    lock,
                    updated_lock,
                ),
            ]
        )

        return payment

    def submit_reserved_payment(
        self,
        *,
        reservation_id: str,
        user_id: str,
    ) -> PaymentTrace:
        """Persist submission before paid HTTP transmission."""

        task_item, reservation_item, lock = self._financial_context(
            reservation_id=reservation_id,
            user_id=user_id,
            expected_phase="SIGNED",
        )

        task = self._to_task(task_item)
        reservation = self._to_reservation(reservation_item)

        payment_item, payment = self._active_payment(reservation)

        if (
            task.status is not TaskStatus.RUNNING
            or task.pending_units != reservation.amount_units
            or payment.status != "SIGNED"
            or payment.transaction_hash is not None
            or payment.reported_amount_units is not None
            or lock.get("payment_id", {}).get("S") != payment.payment_id
        ):
            raise FinancialExecutionBlockedError("Authorization cannot be submitted.")

        now = int(time())

        if payment.valid_before <= now:
            raise ReservationError("Authorization has expired.")

        updated_payment = replace(
            payment,
            status="SUBMITTED",
            updated_at=max(
                payment.updated_at,
                now,
            ),
        )

        updated_lock = {
            **lock,
            "phase": {"S": "SUBMITTED"},
        }

        self._financial_transaction(
            [
                self._version_check(task_item),
                self._version_check(reservation_item),
                self._versioned_put(
                    payment_item,
                    self._payment_item(
                        task.task_id,
                        updated_payment,
                    ),
                ),
                self._versioned_put(
                    lock,
                    updated_lock,
                ),
            ]
        )

        return updated_payment

    def confirm_reserved_payment(
        self,
        *,
        reservation_id: str,
        user_id: str,
        raw_receipt: dict[str, Any],
    ) -> PaymentTrace:
        """Atomically confirm settlement and task spending."""

        task_item, reservation_item, lock = self._financial_context(
            reservation_id=reservation_id,
            user_id=user_id,
            expected_phase="SUBMITTED",
        )

        task = self._to_task(task_item)
        reservation = self._to_reservation(reservation_item)

        payment_item, payment = self._active_payment(reservation)

        if (
            task.status
            not in (
                TaskStatus.RUNNING,
                TaskStatus.BLOCKED,
            )
            or task.pending_units != reservation.amount_units
            or payment.status != "SUBMITTED"
            or payment.transaction_hash is not None
            or payment.reported_amount_units is not None
            or lock.get("payment_id", {}).get("S") != payment.payment_id
        ):
            raise FinancialExecutionBlockedError("Payment cannot be confirmed.")

        receipt = validate_payment_receipt(
            raw_receipt,
            expected_payer=payment.payer,
            expected_amount_units=reservation.amount_units,
        )

        if (
            re.fullmatch(
                r"0x[0-9a-fA-F]{64}",
                receipt.transaction,
            )
            is None
            or int(receipt.transaction, 16) == 0
            or receipt.network != payment.network
            or receipt.payer.lower() != payment.payer
        ):
            raise PaymentTraceError("Invalid settlement receipt.")

        now = max(
            task.updated_at,
            reservation.updated_at,
            payment.updated_at,
            int(time()),
        )

        settled = replace(
            payment,
            status="SETTLED",
            transaction_hash=receipt.transaction.lower(),
            reported_amount_units=(receipt.reported_amount_units),
            updated_at=now,
        )

        confirmed_reservation = replace(
            reservation,
            status=ReservationStatus.CONFIRMED,
            updated_at=now,
        )

        updated_task = replace(
            task,
            confirmed_units=(task.confirmed_units + reservation.amount_units),
            pending_units=(task.pending_units - reservation.amount_units),
            updated_at=now,
        )

        transaction_reference = {
            "pk": {"S": (f"TRANSACTION#{receipt.transaction.lower()}")},
            "sk": {"S": "UNIQUE"},
            "entity": {"S": "TRANSACTION"},
            "payment_id": {"S": payment.payment_id},
            "task_id": {"S": task.task_id},
        }

        updated_lock = {
            **lock,
            "phase": {"S": "SETTLED"},
        }

        self._financial_transaction(
            [
                self._versioned_put(
                    task_item,
                    self._task_item(updated_task),
                ),
                self._versioned_put(
                    reservation_item,
                    self._reservation_item(confirmed_reservation),
                ),
                self._versioned_put(
                    payment_item,
                    self._payment_item(
                        task.task_id,
                        settled,
                    ),
                ),
                self._conditional_put(transaction_reference),
                self._versioned_put(
                    lock,
                    updated_lock,
                ),
            ]
        )

        return settled

    def _settled_context(
        self,
        *,
        reservation_id: str,
        user_id: str,
    ) -> tuple[
        dict[str, Any],
        dict[str, Any],
        dict[str, Any],
        dict[str, Any],
    ]:
        task_item, reservation_item, lock = self._financial_context(
            reservation_id=reservation_id,
            user_id=user_id,
            expected_phase="SETTLED",
        )

        task = self._to_task(task_item)
        reservation = self._to_reservation(reservation_item)

        if (
            reservation.status is not ReservationStatus.CONFIRMED
            or not reservation.signing_started
            or reservation.payment_id is None
            or task.pending_units != 0
            or task.confirmed_units < reservation.amount_units
        ):
            raise FinancialExecutionBlockedError("Inconsistent confirmed reservation.")

        payment_item = self._read_item(
            self._payment_key(
                task.task_id,
                reservation.payment_id,
            )
        )

        if payment_item is None:
            raise ReservationError("Confirmed payment not found.")

        payment = self._to_payment(payment_item)

        if (
            payment.status != "SETTLED"
            or payment.transaction_hash is None
            or payment.amount_units != reservation.amount_units
            or lock.get("payment_id", {}).get("S") != payment.payment_id
        ):
            raise FinancialExecutionBlockedError("Inconsistent payment settlement.")

        return (
            task_item,
            reservation_item,
            payment_item,
            lock,
        )

    def _versioned_delete(
        self,
        item: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "Delete": {
                "TableName": self._table_name,
                "Key": {
                    "pk": item["pk"],
                    "sk": item["sk"],
                },
                "ConditionExpression": (
                    "#version = :version AND reservation_id = :reservation"
                ),
                "ExpressionAttributeNames": {
                    "#version": "version",
                },
                "ExpressionAttributeValues": {
                    ":version": item["version"],
                    ":reservation": item["reservation_id"],
                },
            }
        }

    def complete_payment_delivery(
        self,
        *,
        reservation_id: str,
        user_id: str,
    ) -> None:
        """Release the lock after validated service delivery."""

        (
            task_item,
            reservation_item,
            payment_item,
            lock,
        ) = self._settled_context(
            reservation_id=reservation_id,
            user_id=user_id,
        )

        task = self._to_task(task_item)

        if task.status is not TaskStatus.RUNNING:
            raise ReservationError("Task is not running.")

        self._financial_transaction(
            [
                self._version_check(task_item),
                self._version_check(reservation_item),
                self._version_check(payment_item),
                self._versioned_delete(lock),
            ]
        )

    def list_task_payments(
        self,
        *,
        task_id: str,
        user_id: str,
    ) -> list[PaymentTrace]:
        """Return payment metadata for an owned task."""

        self.get(
            task_id=task_id,
            user_id=user_id,
        )

        payments: list[PaymentTrace] = []

        parameters: dict[str, Any] = {
            "TableName": self._table_name,
            "KeyConditionExpression": ("pk = :pk AND begins_with(sk, :prefix)"),
            "ExpressionAttributeValues": {
                ":pk": {"S": f"TASK#{task_id}"},
                ":prefix": {"S": "PAYMENT#"},
            },
            "ConsistentRead": True,
        }

        while True:
            try:
                response = self._client.query(**parameters)
            except ClientError as exc:
                raise PaymentTraceError("Unable to list task payments.") from exc

            for item in response.get("Items", []):
                payments.append(self._to_payment(item))

            last_key = response.get("LastEvaluatedKey")

            if not last_key:
                break

            parameters["ExclusiveStartKey"] = last_key

        return sorted(
            payments,
            key=lambda payment: (
                payment.created_at,
                payment.payment_id,
            ),
            reverse=True,
        )

    def block_failed_delivery(
        self,
        *,
        reservation_id: str,
        user_id: str,
    ) -> Task:
        """Block execution after unsuccessful paid delivery."""

        (
            task_item,
            reservation_item,
            payment_item,
            lock,
        ) = self._settled_context(
            reservation_id=reservation_id,
            user_id=user_id,
        )

        task = self._to_task(task_item)

        if task.status is TaskStatus.BLOCKED:
            self._financial_transaction(
                [
                    self._version_check(task_item),
                    self._version_check(reservation_item),
                    self._version_check(payment_item),
                    self._version_check(lock),
                ]
            )

            return task

        if task.status is not TaskStatus.RUNNING:
            raise ReservationError("Task cannot be blocked.")

        updated = task.transition(TaskStatus.BLOCKED)

        self._financial_transaction(
            [
                self._versioned_put(
                    task_item,
                    self._task_item(updated),
                ),
                self._version_check(reservation_item),
                self._version_check(payment_item),
                self._version_check(lock),
            ]
        )

        return updated

    def _current_financial_phase(
        self,
        *,
        reservation_id: str,
        user_id: str,
    ) -> str:
        lock = self._read_item(self._lock_key())

        if (
            lock is None
            or lock.get("reservation_id", {}).get("S") != reservation_id
            or lock.get("user_id", {}).get("S") != user_id
        ):
            raise FinancialExecutionBlockedError("Financial lock not found.")

        phase = lock.get("phase", {}).get("S")

        if not isinstance(phase, str):
            raise FinancialExecutionBlockedError("Invalid financial phase.")

        return phase

    def _validate_pending_budget(
        self,
        task: Task,
        reservation: PaymentReservation,
    ) -> None:
        if (
            reservation.status is not ReservationStatus.RESERVED
            or task.status
            not in (
                TaskStatus.RUNNING,
                TaskStatus.BLOCKED,
            )
            or task.pending_units != reservation.amount_units
        ):
            raise FinancialExecutionBlockedError(
                "Inconsistent pending financial state."
            )

    def release_reserved_payment(
        self, *, reservation_id: str, user_id: str
    ) -> PaymentReservation:
        """Release funds only before transmission."""
        phase = self._current_financial_phase(
            reservation_id=reservation_id, user_id=user_id
        )
        if phase not in ("RESERVED", "SIGNED"):
            raise FinancialExecutionBlockedError("Payment cannot be safely released.")
        task_item, reservation_item, lock = self._financial_context(
            reservation_id=reservation_id, user_id=user_id, expected_phase=phase
        )
        task = self._to_task(task_item)
        reservation = self._to_reservation(reservation_item)
        self._validate_pending_budget(task, reservation)
        now = max(task.updated_at, reservation.updated_at, int(time()))
        operations: list[dict[str, Any]] = []
        if phase == "RESERVED":
            if reservation.signing_started or reservation.payment_id is not None:
                raise FinancialExecutionBlockedError("Signing outcome is uncertain.")
        else:
            payment_item, payment = self._active_payment(reservation)
            if (
                payment.status != "SIGNED"
                or payment.transaction_hash is not None
                or payment.reported_amount_units is not None
                or lock.get("payment_id", {}).get("S") != payment.payment_id
            ):
                raise FinancialExecutionBlockedError(
                    "Authorization cannot be cancelled."
                )
            now = max(now, payment.updated_at)
            cancelled = replace(payment, status="CANCELLED", updated_at=now)
            operations.append(
                self._versioned_put(
                    payment_item, self._payment_item(task.task_id, cancelled)
                )
            )
        released = replace(
            reservation, status=ReservationStatus.RELEASED, updated_at=now
        )
        updated_task = replace(task, pending_units=0, updated_at=now)
        operations.extend(
            [
                self._versioned_put(task_item, self._task_item(updated_task)),
                self._versioned_put(reservation_item, self._reservation_item(released)),
                self._versioned_delete(lock),
            ]
        )
        self._financial_transaction(operations)
        return released

    def mark_reserved_payment_pending(
        self, *, reservation_id: str, user_id: str
    ) -> PaymentTrace:
        """Preserve funds when settlement is uncertain."""
        phase = self._current_financial_phase(
            reservation_id=reservation_id, user_id=user_id
        )
        if phase not in ("SUBMITTED", "PENDING"):
            raise FinancialExecutionBlockedError("Payment is not awaiting settlement.")
        task_item, reservation_item, lock = self._financial_context(
            reservation_id=reservation_id, user_id=user_id, expected_phase=phase
        )
        task = self._to_task(task_item)
        reservation = self._to_reservation(reservation_item)
        self._validate_pending_budget(task, reservation)
        payment_item, payment = self._active_payment(reservation)
        if (
            payment.status != phase
            or payment.transaction_hash is not None
            or payment.reported_amount_units is not None
            or lock.get("payment_id", {}).get("S") != payment.payment_id
        ):
            raise FinancialExecutionBlockedError("Invalid pending payment state.")
        now = max(
            task.updated_at, reservation.updated_at, payment.updated_at, int(time())
        )
        pending = replace(payment, status="PENDING", updated_at=now)
        blocked_task = replace(task, status=TaskStatus.BLOCKED, updated_at=now)
        self._financial_transaction(
            [
                self._versioned_put(task_item, self._task_item(blocked_task)),
                self._version_check(reservation_item),
                self._versioned_put(
                    payment_item, self._payment_item(task.task_id, pending)
                ),
                self._versioned_put(lock, {**lock, "phase": {"S": "PENDING"}}),
            ]
        )
        return pending

    def reconcile_reserved_payment(
        self, *, reservation_id: str, user_id: str, rpc_call: RpcCall
    ) -> PaymentTrace:
        """Release expired, unused authorizations after verification."""
        phase = self._current_financial_phase(
            reservation_id=reservation_id, user_id=user_id
        )
        if phase not in ("SUBMITTED", "PENDING"):
            raise FinancialExecutionBlockedError("Payment cannot be reconciled.")
        task_item, reservation_item, lock = self._financial_context(
            reservation_id=reservation_id, user_id=user_id, expected_phase=phase
        )
        task = self._to_task(task_item)
        reservation = self._to_reservation(reservation_item)
        self._validate_pending_budget(task, reservation)
        payment_item, payment = self._active_payment(reservation)
        if (
            payment.status != phase
            or payment.transaction_hash is not None
            or payment.reported_amount_units is not None
            or lock.get("payment_id", {}).get("S") != payment.payment_id
        ):
            raise FinancialExecutionBlockedError("Invalid reconciliation state.")
        evidence = verify_expired_authorization(trace=payment, rpc_call=rpc_call)
        now = max(
            task.updated_at, reservation.updated_at, payment.updated_at, int(time())
        )
        expired = replace(payment, status="EXPIRED", updated_at=now)
        released = replace(
            reservation, status=ReservationStatus.RELEASED, updated_at=now
        )
        blocked_task = replace(
            task, status=TaskStatus.BLOCKED, pending_units=0, updated_at=now
        )
        serializer = TypeSerializer()
        evidence_item = {
            "pk": {"S": f"TASK#{task.task_id}"},
            "sk": {"S": f"RECONCILIATION#{payment.payment_id}"},
            "entity": {"S": "RECONCILIATION"},
            "reconciled_at": {"N": str(now)},
            **{
                key: serializer.serialize(value)
                for key, value in asdict(evidence).items()
            },
        }
        self._financial_transaction(
            [
                self._versioned_put(task_item, self._task_item(blocked_task)),
                self._versioned_put(reservation_item, self._reservation_item(released)),
                self._versioned_put(
                    payment_item, self._payment_item(task.task_id, expired)
                ),
                self._conditional_put(evidence_item),
                self._versioned_delete(lock),
            ]
        )
        return expired
