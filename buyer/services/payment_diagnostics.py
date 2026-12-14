"""Sanitized diagnostics for SmartTrip payment execution."""

import base64
import logging
import re
from contextlib import suppress

import httpx

from buyer.services.strict_json import decode_json_object

LOGGER = logging.getLogger(__name__)

MAX_DIAGNOSTIC_HEADER_LENGTH = 65_536

ALLOWED_REASONS = frozenset(
    {
        "Payment required",
        "No matching payment requirements",
        "invalid_signature",
        "invalid_network",
        "invalid_scheme",
        "invalid_payload",
        "insufficient_funds",
        "invalid_exact_evm_payload_signature",
        "invalid_exact_evm_payload_authorization_valid_after",
        "invalid_exact_evm_payload_authorization_valid_before",
        "invalid_exact_evm_payload_authorization_value",
        "invalid_exact_evm_payload_authorization_to",
        "invalid_exact_evm_payload_authorization_nonce",
        "transaction_failed",
        "unexpected_error",
    }
)

ALLOWED_ERROR_TYPES = frozenset(
    {
        "PaymentProtocolError",
        "PaymentValidationError",
        "PaymentReceiptValidationError",
        "PaymentTraceError",
        "ConnectError",
        "ConnectTimeout",
        "ReadTimeout",
        "WriteTimeout",
        "PoolTimeout",
        "ReadError",
        "WriteError",
        "RemoteProtocolError",
        "OperationalError",
        "IntegrityError",
        "RuntimeError",
        "ValueError",
    }
)

ALLOWED_STAGES = frozenset(
    {
        "submission_persistence",
        "payment_transmission",
        "settlement_header",
        "settlement_decoding",
        "receipt_validation",
        "financial_guard",
        "settlement_persistence",
        "budget_confirmation",
        "service_delivery",
        "guard_release",
    }
)


def safe_reason(value: object) -> str | None:
    """Return only explicitly allowed diagnostic reasons."""
    if value is None or value == "":
        return None

    if isinstance(value, str) and value in ALLOWED_REASONS:
        return value

    return "unclassified_reason"


def extract_rejection_reason(
    response: httpx.Response,
) -> str | None:
    """Inspect a rejection header without trusting its contents."""
    headers = response.headers.get_list("PAYMENT-REQUIRED")

    if not headers:
        return None

    if len(headers) != 1:
        return "ambiguous_rejection_header"

    header = headers[0]

    if not header or len(header) > MAX_DIAGNOSTIC_HEADER_LENGTH:
        return "invalid_rejection_header"

    try:
        decoded = base64.b64decode(header, validate=True)
        raw = decode_json_object(decoded.decode("utf-8"))

        return safe_reason(raw.get("error"))

    except Exception:
        return "invalid_rejection_header"


def log_payment_failure(
    *,
    stage: str,
    payment_id: str | None,
    error: Exception,
    response: httpx.Response | None = None,
) -> None:
    """Emit bounded diagnostics without affecting payment state."""

    with suppress(Exception):
        safe_stage = stage if stage in ALLOWED_STAGES else "unclassified_stage"

        safe_id = (
            payment_id
            if payment_id is not None and re.fullmatch(r"[0-9a-f]{32}", payment_id)
            else None
        )

        error_type = type(error).__name__

        if error_type not in ALLOWED_ERROR_TYPES:
            error_type = "UnclassifiedError"

        status_code: int | None = None
        required_count = 0
        settlement_count = 0
        reason: str | None = None

        if response is not None:
            status_code = response.status_code

            required_count = len(response.headers.get_list("PAYMENT-REQUIRED"))

            settlement_count = len(response.headers.get_list("PAYMENT-RESPONSE"))

            reason = extract_rejection_reason(response)

        LOGGER.warning(
            "event=payment_failure stage=%s payment_id=%s "
            "error_type=%s http_status=%s "
            "payment_required_count=%s payment_response_count=%s "
            "rejection_reason=%s",
            safe_stage,
            safe_id,
            error_type,
            status_code,
            required_count,
            settlement_count,
            reason,
        )
