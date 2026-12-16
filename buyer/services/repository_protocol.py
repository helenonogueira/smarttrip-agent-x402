"""Shared persistence contract for SmartTrip operational repositories."""

from typing import Any, Protocol, runtime_checkable

from buyer.services.payment_reconciliation import RpcCall
from buyer.services.payment_trace import PaymentTrace
from buyer.services.reservation_models import PaymentReservation
from buyer.services.signing_policy import SignedAuthorization
from buyer.services.task_models import Task, TaskStatus


@runtime_checkable
class OperationalRepositoryProtocol(Protocol):
    """Persistence operations required by the Buyer and travel agent."""

    def create(self, task: Task) -> Task: ...

    def get(
        self,
        *,
        task_id: str,
        user_id: str,
    ) -> Task: ...

    def list_for_user(
        self,
        *,
        user_id: str,
    ) -> list[Task]: ...

    def transition(
        self,
        *,
        task_id: str,
        user_id: str,
        target: TaskStatus,
    ) -> Task: ...

    def reserve(
        self,
        *,
        task_id: str,
        user_id: str,
        amount_units: int,
    ) -> PaymentReservation: ...

    def get_reservation(
        self,
        *,
        reservation_id: str,
        user_id: str,
    ) -> PaymentReservation: ...

    def list_reservations(
        self,
        *,
        task_id: str,
        user_id: str,
    ) -> list[PaymentReservation]: ...

    def begin_signing(
        self,
        *,
        reservation_id: str,
        user_id: str,
    ) -> PaymentReservation: ...

    def attach_signed_payment(
        self,
        *,
        reservation_id: str,
        user_id: str,
        resource_url: str,
        signed: SignedAuthorization,
    ) -> PaymentTrace: ...

    def submit_reserved_payment(
        self,
        *,
        reservation_id: str,
        user_id: str,
    ) -> PaymentTrace: ...

    def confirm_reserved_payment(
        self,
        *,
        reservation_id: str,
        user_id: str,
        raw_receipt: dict[str, Any],
    ) -> PaymentTrace: ...

    def release_reserved_payment(
        self,
        *,
        reservation_id: str,
        user_id: str,
    ) -> PaymentReservation: ...

    def mark_reserved_payment_pending(
        self,
        *,
        reservation_id: str,
        user_id: str,
    ) -> PaymentTrace: ...

    def complete_payment_delivery(
        self,
        *,
        reservation_id: str,
        user_id: str,
    ) -> None: ...

    def block_failed_delivery(
        self,
        *,
        reservation_id: str,
        user_id: str,
    ) -> Task: ...

    def reconcile_reserved_payment(
        self,
        *,
        reservation_id: str,
        user_id: str,
        rpc_call: RpcCall,
    ) -> PaymentTrace: ...

    def list_task_payments(
        self,
        *,
        task_id: str,
        user_id: str,
    ) -> list[PaymentTrace]: ...
