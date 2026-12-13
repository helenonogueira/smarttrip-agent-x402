"""Controlled x402 HTTP client for SmartTrip payments."""

import base64
import binascii
import json
import re
from dataclasses import dataclass, field
from threading import Lock
from typing import Any
from urllib.parse import urlsplit

import httpx
from x402 import x402ClientSync
from x402.http.utils import (
    decode_payment_response_header,
    encode_payment_signature_header,
)
from x402.mechanisms.evm.exact.client import ExactEvmScheme
from x402.mechanisms.evm.signer import ClientEvmSigner
from x402.schemas.payments import PaymentPayload

from buyer.services.payment_validator import (
    ALLOWED_NETWORK,
    SERVICE_PRICES,
    InsufficientBudgetError,
    PaymentPolicy,
    PaymentValidationError,
    validate_payment_requirements,
)
from buyer.services.signing_policy import GuardedPaymentSigner

MAX_HEADER_LENGTH = 65_536
FREE_PATHS = {"/health", "/atracoes", "/ofertas"}


class PaymentProtocolError(RuntimeError):
    """Raised when the Seller violates the expected HTTP protocol."""


class PaymentPendingError(RuntimeError):
    """Raised when settlement cannot be safely determined."""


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
        data = json.loads(decoded.decode("utf-8"))
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise PaymentProtocolError("Invalid payment header encoding.") from exc

    if not isinstance(data, dict):
        raise PaymentProtocolError("Payment header must contain a JSON object.")

    return data


def read_json_response(response: httpx.Response) -> dict[str, Any]:
    """Require a JSON object as the Seller response."""

    content_type = response.headers.get("Content-Type", "")
    mime_type = content_type.split(";", 1)[0].strip().lower()

    if mime_type != "application/json":
        raise PaymentProtocolError("Unexpected response content type.")

    try:
        data = response.json()
    except ValueError as exc:
        raise PaymentProtocolError("Invalid JSON response.") from exc

    if not isinstance(data, dict):
        raise PaymentProtocolError("Response must contain a JSON object.")

    return data


class X402HttpClient:
    """Explicit two-request x402 client with pre-signing validation."""

    def __init__(
        self,
        *,
        policy: PaymentPolicy,
        signer: ClientEvmSigner,
        budget: TaskBudget,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._policy = policy
        self._signer = signer
        self._budget = budget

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

        # Normalize the URL before binding it to payment requirements.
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

        # Reserve before invoking the SDK or the signing provider.
        self._budget.reserve(amount)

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

            if not guarded_signer.used:
                raise PaymentProtocolError(
                    "Payment payload created without guarded signing."
                )

            if not isinstance(payload, PaymentPayload):
                raise PaymentProtocolError("Unexpected payment payload version.")

            signature_header = encode_payment_signature_header(payload)

            paid_request = self._http.build_request(
                "GET",
                requested_url,
                headers={"PAYMENT-SIGNATURE": signature_header},
            )

        except Exception:
            # The authorization has not been transmitted.
            self._budget.release(amount)
            raise

        # From this point onward, the authorization may reach the Seller.
        # Never release funds automatically or create another authorization
        # if the settlement outcome is uncertain.
        try:
            paid_response = self._http.send(
                paid_request,
                follow_redirects=False,
            )

            settlement_headers = paid_response.headers.get_list("PAYMENT-RESPONSE")

            if len(settlement_headers) != 1:
                raise PaymentProtocolError("Missing or ambiguous settlement response.")

            settlement_header = settlement_headers[0]
            raw_settlement = decode_raw_header(settlement_header)

            if raw_settlement.get("success") is not True:
                raise PaymentProtocolError("Settlement not confirmed.")

            settlement = decode_payment_response_header(settlement_header)

            if not settlement.success:
                raise PaymentProtocolError("Settlement not confirmed.")

            if settlement.network != ALLOWED_NETWORK:
                raise PaymentProtocolError("Unexpected settlement network.")

            if (
                settlement.payer is None
                or settlement.payer.lower() != self._signer.address.lower()
            ):
                raise PaymentProtocolError("Unexpected settlement payer.")

            if settlement.amount is not None and raw_settlement.get("amount") != str(
                amount
            ):
                raise PaymentProtocolError("Unexpected settlement amount.")

            if (
                re.fullmatch(
                    r"0x[0-9a-fA-F]{64}",
                    settlement.transaction,
                )
                is None
            ):
                raise PaymentProtocolError("Invalid transaction hash.")

        except Exception:
            raise PaymentPendingError(
                "Settlement outcome is uncertain. Reserved funds must remain pending."
            ) from None

        # A valid settlement receipt was returned by the Seller.
        # Independent blockchain verification is performed separately.
        self._budget.confirm(amount)

        if paid_response.status_code != 200:
            raise PaymentProtocolError(
                "Payment reported as settled, but service delivery failed."
            )

        return ConsultationResult(
            data=read_json_response(paid_response),
            paid_units=amount,
            transaction=settlement.transaction,
        )
