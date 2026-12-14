"""Controlled x402 HTTP client for SmartTrip payments."""

import base64
import binascii
from contextlib import suppress
from dataclasses import dataclass, field
from threading import Lock
from typing import Any
from urllib.parse import urlsplit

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
from buyer.services.payment_receipt_validator import (
    validate_payment_receipt,
)
from buyer.services.payment_trace import (
    PaymentTraceStore,
)
from buyer.services.payment_validator import (
    ALLOWED_NETWORK,
    SERVICE_PRICES,
    InsufficientBudgetError,
    PaymentPolicy,
    PaymentValidationError,
    validate_payment_requirements,
)
from buyer.services.signing_policy import GuardedPaymentSigner
from buyer.services.strict_json import (
    StrictJSONError,
    decode_json_object,
)

MAX_HEADER_LENGTH = 65_536
FREE_PATHS = {"/health", "/atracoes", "/ofertas"}
PAYMENT_EXECUTION_LOCK = Lock()


class PaymentProtocolError(RuntimeError):
    """Raised when the Seller violates the expected HTTP protocol."""


class PaymentPendingError(RuntimeError):
    """Raised when settlement cannot be safely determined."""


class UnresolvedPaymentError(RuntimeError):
    """Raised when a previous payment requires investigation."""


@dataclass
class TaskBudget:
    """Temporary, process-local budget for controlled payment tests."""

    limit_units: int
    _confirmed_units: int = field(default=0, init=False)
    _pending_units: int = field(default=0, init=False)
    _lock: Any = field(default_factory=Lock, init=False, repr=False)

    def __post_init__(self) -> None:
        if type(self.limit_units) is not int or self.limit_units < 0:
            raise ValueError("Invalid task budget.")

    @property
    def confirmed_units(self) -> int:
        with self._lock:
            return self._confirmed_units

    @property
    def pending_units(self) -> int:
        with self._lock:
            return self._pending_units

    @property
    def available_units(self) -> int:
        with self._lock:
            return self.limit_units - self._confirmed_units - self._pending_units

    def reserve(self, amount: int) -> None:
        if type(amount) is not int or amount <= 0:
            raise ValueError("Invalid reservation amount.")

        with self._lock:
            available = self.limit_units - self._confirmed_units - self._pending_units

            if amount > available:
                raise InsufficientBudgetError("Insufficient task budget.")

            self._pending_units += amount

    def release(self, amount: int) -> None:
        with self._lock:
            if type(amount) is not int or not 0 < amount <= self._pending_units:
                raise ValueError("Invalid release amount.")

            self._pending_units -= amount

    def confirm(self, amount: int) -> None:
        with self._lock:
            if type(amount) is not int or not 0 < amount <= self._pending_units:
                raise ValueError("Invalid confirmation amount.")

            self._pending_units -= amount
            self._confirmed_units += amount


@dataclass(frozen=True)
class ConsultationResult:
    """Result of a free or paid Seller consultation."""

    data: dict[str, Any]
    paid_units: int
    transaction: str | None = None


def decode_raw_header(header: str) -> dict[str, Any]:
    """Decode a bounded base64 JSON object without SDK coercion."""
    if not header or len(header) > MAX_HEADER_LENGTH:
        raise PaymentProtocolError("Invalid payment header length.")

    try:
        decoded = base64.b64decode(header, validate=True)

        return decode_json_object(decoded.decode("utf-8"))

    except (StrictJSONError, UnicodeError, binascii.Error) as exc:
        raise PaymentProtocolError("Invalid payment header encoding.") from exc


def read_json_response(response: httpx.Response) -> dict[str, Any]:
    """Require a strict JSON object as the Seller response."""
    content_type = response.headers.get("Content-Type", "")
    mime_type = content_type.split(";", 1)[0].strip().lower()

    if mime_type != "application/json":
        raise PaymentProtocolError("Unexpected response content type.")

    try:
        return decode_json_object(response.content.decode("utf-8"))

    except (StrictJSONError, UnicodeError) as exc:
        raise PaymentProtocolError("Invalid JSON response.") from exc


class X402HttpClient:
    """Explicit two-request x402 client with pre-signing validation."""

    def __init__(
        self,
        *,
        policy: PaymentPolicy,
        signer: ClientEvmSigner,
        budget: TaskBudget,
        trace_store: PaymentTraceStore,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._policy = policy
        self._signer = signer
        self._budget = budget
        self._trace_store = trace_store
        self._payment_blocked = False

        self._http = httpx.Client(
            timeout=httpx.Timeout(120.0, connect=10.0),
            follow_redirects=False,
            trust_env=False,
            transport=transport,
            headers={"Accept": "application/json"},
        )

    def close(self) -> None:
        self._http.close()

    def _validate_url(self, url: str) -> str:
        requested = urlsplit(url)
        trusted = urlsplit(self._policy.seller_base_url)

        if (
            requested.scheme != trusted.scheme
            or requested.netloc != trusted.netloc
            or requested.fragment
            or requested.username is not None
            or requested.password is not None
        ):
            raise PaymentValidationError("Untrusted resource origin.")

        if requested.path not in SERVICE_PRICES and requested.path not in FREE_PATHS:
            raise PaymentValidationError("Unapproved Seller resource.")

        return requested.path

    def get(self, url: str) -> ConsultationResult:
        path = self._validate_url(url)

        request = self._http.build_request("GET", url)
        requested_url = str(request.url)

        self._validate_url(requested_url)

        response = self._http.send(
            request,
            follow_redirects=False,
        )

        if response.status_code == 200:
            if path in SERVICE_PRICES:
                raise PaymentProtocolError(
                    "Paid service returned an unexpected free response."
                )

            return ConsultationResult(
                data=read_json_response(response),
                paid_units=0,
            )

        if response.status_code != 402:
            raise PaymentProtocolError(
                f"Unexpected HTTP status: {response.status_code}."
            )

        if path not in SERVICE_PRICES:
            raise PaymentProtocolError("Free service requested an unexpected payment.")

        with PAYMENT_EXECUTION_LOCK:
            return self._execute_payment(
                response,
                requested_url,
            )

    def _execute_payment(
        self,
        response: httpx.Response,
        requested_url: str,
    ) -> ConsultationResult:
        """Execute a serialized and persistently traced payment."""

        if self._payment_blocked or self._trace_store.payments_blocked():
            raise UnresolvedPaymentError(
                "Payment execution is blocked after an uncertain outcome."
            )

        if self._trace_store.list_unresolved():
            raise UnresolvedPaymentError(
                "Previous payment authorization requires investigation."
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
            available_budget_units=self._budget.available_units,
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

        self._budget.reserve(amount)

        payment_id: str | None = None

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

            payload = sdk.create_payment_payload(validated)

            signed = guarded_signer.signed_authorization

            if signed is None:
                raise PaymentProtocolError(
                    "Payment payload created without successful guarded signing."
                )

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
                headers={"PAYMENT-SIGNATURE": signature_header},
            )

            trace = self._trace_store.create_signed(
                resource_url=requested_url,
                signed=signed,
            )

            payment_id = trace.payment_id

        except Exception:
            # No signed payment request has been transmitted.
            self._budget.release(amount)
            raise

            # Persist submission intent before the HTTP request.
        try:
            self._trace_store.mark_submitted(payment_id)

        except Exception as exc:
            # No request was transmitted, but the database transition
            # may have committed before the storage error occurred.
            self._payment_blocked = True

            # Preserve the unresolved record if cancellation fails.
            with suppress(Exception):
                self._trace_store.mark_cancelled(payment_id)

            self._budget.release(amount)

            log_payment_failure(
                stage="submission_persistence",
                payment_id=payment_id,
                error=exc,
            )

            raise

            # From this point onward, the authorization may reach the Seller.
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

            stage = "receipt_validation"

            receipt = validate_payment_receipt(
                raw_settlement,
                expected_payer=signed.sender,
                expected_amount_units=amount,
            )

            stage = "financial_guard"

            self._trace_store.block_payments(payment_id)

            stage = "settlement_persistence"

            self._trace_store.mark_settled(
                payment_id,
                receipt,
            )

        except Exception as exc:
            self._payment_blocked = True

            # SUBMITTED is also an unresolved state.
            # Never release the reservation after transmission.
            with suppress(Exception):
                self._trace_store.mark_pending(payment_id)

            log_payment_failure(
                stage=stage,
                payment_id=payment_id,
                error=exc,
                response=paid_response,
            )

            raise PaymentPendingError(
                "Settlement outcome is uncertain. Reserved funds must remain pending."
            ) from None

        try:
            self._budget.confirm(amount)

        except Exception as exc:
            self._payment_blocked = True

            log_payment_failure(
                stage="budget_confirmation",
                payment_id=payment_id,
                error=exc,
                response=paid_response,
            )

            raise PaymentPendingError(
                "Settlement was recorded, but budget confirmation failed."
            ) from None

        try:
            if paid_response.status_code != 200:
                raise PaymentProtocolError(
                    "Payment reported as settled, but service delivery failed."
                )

            result = ConsultationResult(
                data=read_json_response(paid_response),
                paid_units=amount,
                transaction=receipt.transaction,
            )

        except Exception as exc:
            self._payment_blocked = True

            log_payment_failure(
                stage="service_delivery",
                payment_id=payment_id,
                error=exc,
                response=paid_response,
            )

            raise

        try:
            self._trace_store.unblock_payments(payment_id)

        except Exception as exc:
            self._payment_blocked = True

            log_payment_failure(
                stage="guard_release",
                payment_id=payment_id,
                error=exc,
                response=paid_response,
            )

            raise PaymentPendingError(
                "Payment completed, but financial guard release failed."
            ) from None

        return result
