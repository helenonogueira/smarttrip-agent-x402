"""Persistent x402 payment execution for SmartTrip tasks."""

from contextlib import suppress

import httpx
from x402 import x402ClientSync
from x402.http.utils import encode_payment_signature_header
from x402.mechanisms.evm.exact.client import ExactEvmScheme
from x402.mechanisms.evm.signer import ClientEvmSigner
from x402.schemas.payments import PaymentPayload

from buyer.services.payment_diagnostics import log_payment_failure
from buyer.services.payment_payload_validator import (
    validate_payment_payload,
)
from buyer.services.payment_validator import (
    ALLOWED_NETWORK,
    PaymentPolicy,
    validate_payment_requirements,
)
from buyer.services.repository_protocol import OperationalRepositoryProtocol
from buyer.services.signing_policy import GuardedPaymentSigner
from buyer.services.task_models import TaskStatus
from buyer.services.x402_client import (
    ConsultationResult,
    PaymentPendingError,
    PaymentProtocolError,
    UnresolvedPaymentError,
    X402HttpClient,
    decode_raw_header,
    read_json_response,
)


class OperationalX402HttpClient(X402HttpClient):
    """Execute x402 consultations using persistent task spending."""

    def __init__(
        self,
        *,
        policy: PaymentPolicy,
        signer: ClientEvmSigner,
        repository: OperationalRepositoryProtocol,
        task_id: str,
        user_id: str,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._policy = policy
        self._signer = signer
        self._repository = repository
        self._task_id = task_id
        self._user_id = user_id
        self._payment_blocked = False

        self._http = httpx.Client(
            timeout=httpx.Timeout(120.0, connect=10.0),
            follow_redirects=False,
            trust_env=False,
            transport=transport,
            headers={"Accept": "application/json"},
        )

    def _ensure_running_task(self) -> None:
        """Require an owned and executable task."""

        task = self._repository.get(
            task_id=self._task_id,
            user_id=self._user_id,
        )

        if task.status is not TaskStatus.RUNNING:
            raise UnresolvedPaymentError("Task is not available for execution.")

    def _block_task(self) -> None:
        """Best-effort task blocking after a financial failure."""

        self._payment_blocked = True

        with suppress(Exception):
            task = self._repository.get(
                task_id=self._task_id,
                user_id=self._user_id,
            )

            if task.status is TaskStatus.RUNNING:
                self._repository.transition(
                    task_id=self._task_id,
                    user_id=self._user_id,
                    target=TaskStatus.BLOCKED,
                )

    def get(self, url: str) -> ConsultationResult:
        """Execute a consultation for an owned running task."""

        if self._payment_blocked:
            raise UnresolvedPaymentError("Task execution is blocked.")

        self._ensure_running_task()

        return super().get(url)

    def _execute_payment(
        self,
        response: httpx.Response,
        requested_url: str,
    ) -> ConsultationResult:
        """Execute a payment with persistent financial controls."""

        if self._payment_blocked:
            raise UnresolvedPaymentError("Payment execution is blocked.")

        self._ensure_running_task()

        task = self._repository.get(
            task_id=self._task_id,
            user_id=self._user_id,
        )

        required_headers = response.headers.get_list("PAYMENT-REQUIRED")

        if len(required_headers) != 1:
            raise PaymentProtocolError(
                "Exactly one PAYMENT-REQUIRED header is required."
            )

        raw = decode_raw_header(required_headers[0])

        validated = validate_payment_requirements(
            raw,
            policy=self._policy,
            requested_url=requested_url,
            available_budget_units=task.available_units,
        )

        requirement = validated.accepts[0]
        amount = int(requirement.amount)

        if validated.resource is None:
            raise PaymentProtocolError("Missing validated payment resource.")

        expected_resource = validated.resource.model_dump(
            mode="json",
            by_alias=True,
            exclude_none=True,
        )

        expected_requirements = requirement.model_dump(
            mode="json",
            by_alias=True,
            exclude_none=True,
        )

        reservation = self._repository.reserve(
            task_id=self._task_id,
            user_id=self._user_id,
            amount_units=amount,
        )

        reservation_id = reservation.reservation_id
        payment_id: str | None = None

        # Prepare the SDK before persisting signing intent.
        try:
            guarded_signer = GuardedPaymentSigner(
                self._signer,
                recipient=self._policy.seller_address,
                amount_units=amount,
                timeout_seconds=requirement.max_timeout_seconds,
            )

            sdk = x402ClientSync()

            sdk.register(
                ALLOWED_NETWORK,
                ExactEvmScheme(guarded_signer),
            )

        except Exception:
            try:
                self._repository.release_reserved_payment(
                    reservation_id=reservation_id,
                    user_id=self._user_id,
                )
            except Exception:
                self._block_task()

            raise

        # Persist signing intent before invoking the wallet.
        stage = "signing_intent"

        try:
            self._repository.begin_signing(
                reservation_id=reservation_id,
                user_id=self._user_id,
            )

            stage = "guarded_signing"

            payload = sdk.create_payment_payload(validated)

            signed = guarded_signer.signed_authorization

            if signed is None:
                raise PaymentProtocolError(
                    "Payment payload created without guarded signing."
                )

            # Associate the authorization before further processing.
            stage = "authorization_persistence"

            trace = self._repository.attach_signed_payment(
                reservation_id=reservation_id,
                user_id=self._user_id,
                resource_url=requested_url,
                signed=signed,
            )

            payment_id = trace.payment_id

            stage = "payload_validation"

            if not isinstance(payload, PaymentPayload):
                raise PaymentProtocolError("Unexpected payment payload version.")

            signature_header = encode_payment_signature_header(payload)

            validate_payment_payload(
                decode_raw_header(signature_header),
                expected_resource=expected_resource,
                expected_requirements=expected_requirements,
                signed=signed,
            )

            paid_request = self._http.build_request(
                "GET",
                requested_url,
                headers={
                    "PAYMENT-SIGNATURE": signature_header,
                },
            )

        except Exception as exc:
            # Release only if the repository proves cancellation safe.
            try:
                self._repository.release_reserved_payment(
                    reservation_id=reservation_id,
                    user_id=self._user_id,
                )
            except Exception:
                self._block_task()

            log_payment_failure(
                stage=stage,
                payment_id=payment_id or reservation_id,
                error=exc,
            )

            raise

        # Persist submission before any paid HTTP transmission.
        try:
            self._repository.submit_reserved_payment(
                reservation_id=reservation_id,
                user_id=self._user_id,
            )

        except Exception as exc:
            # A failed database call may have committed.
            # Do not transmit or automatically retry.
            self._block_task()

            log_payment_failure(
                stage="submission_persistence",
                payment_id=payment_id or reservation_id,
                error=exc,
            )

            raise PaymentPendingError(
                "Payment submission requires investigation."
            ) from None

        stage = "payment_transmission"
        paid_response: httpx.Response | None = None

        try:
            paid_response = self._http.send(
                paid_request,
                follow_redirects=False,
            )

            stage = "settlement_header"

            settlement_headers = paid_response.headers.get_list("PAYMENT-RESPONSE")

            if len(settlement_headers) != 1:
                raise PaymentProtocolError("Missing or ambiguous settlement response.")

            stage = "settlement_decoding"

            raw_settlement = decode_raw_header(settlement_headers[0])

            stage = "settlement_persistence"

            settled = self._repository.confirm_reserved_payment(
                reservation_id=reservation_id,
                user_id=self._user_id,
                raw_receipt=raw_settlement,
            )

        except Exception as exc:
            # Never release reserved funds after transmission.
            with suppress(Exception):
                self._repository.mark_reserved_payment_pending(
                    reservation_id=reservation_id,
                    user_id=self._user_id,
                )

            self._block_task()

            log_payment_failure(
                stage=stage,
                payment_id=payment_id or reservation_id,
                error=exc,
                response=paid_response,
            )

            raise PaymentPendingError(
                "Settlement outcome requires investigation."
            ) from None

        # Settlement is already recorded at this point.
        # Delivery failures must not reverse confirmed spending.
        try:
            if paid_response.status_code != 200:
                raise PaymentProtocolError(
                    "Payment settled, but service delivery failed."
                )

            if settled.transaction_hash is None:
                raise PaymentProtocolError("Missing persisted transaction hash.")

            result = ConsultationResult(
                data=read_json_response(paid_response),
                paid_units=amount,
                transaction=settled.transaction_hash,
            )

        except Exception as exc:
            with suppress(Exception):
                self._repository.block_failed_delivery(
                    reservation_id=reservation_id,
                    user_id=self._user_id,
                )

            self._block_task()

            log_payment_failure(
                stage="service_delivery",
                payment_id=payment_id or reservation_id,
                error=exc,
                response=paid_response,
            )

            raise

        try:
            self._repository.complete_payment_delivery(
                reservation_id=reservation_id,
                user_id=self._user_id,
            )

        except Exception as exc:
            self._block_task()

            log_payment_failure(
                stage="guard_release",
                payment_id=payment_id or reservation_id,
                error=exc,
                response=paid_response,
            )

            raise PaymentPendingError(
                "Payment completed, but guard release failed."
            ) from None

        return result
