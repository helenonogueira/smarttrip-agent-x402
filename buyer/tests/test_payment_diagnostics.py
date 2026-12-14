"""Tests for sanitized payment execution diagnostics."""

import base64
import json
import logging

import httpx
import pytest
from buyer.services.payment_diagnostics import (
    LOGGER,
    extract_rejection_reason,
    log_payment_failure,
    safe_reason,
)

PAYMENT_ID = "ab" * 16


def encode_header(data: dict[str, object]) -> str:
    return base64.b64encode(json.dumps(data).encode("utf-8")).decode("ascii")


@pytest.mark.parametrize(
    "reason",
    [
        "Payment required",
        "No matching payment requirements",
        "invalid_signature",
        "insufficient_funds",
        "transaction_failed",
    ],
)
def test_preserves_allowed_reasons(reason: str) -> None:
    assert safe_reason(reason) == reason


@pytest.mark.parametrize("reason", [None, ""])
def test_empty_reason(reason: object) -> None:
    assert safe_reason(reason) is None


@pytest.mark.parametrize(
    "reason",
    [
        "SENSITIVE_UNKNOWN_REASON",
        {"secret": "SENSITIVE_VALUE"},
        ["SENSITIVE_VALUE"],
        123,
        True,
    ],
)
def test_sanitizes_unknown_reasons(reason: object) -> None:
    assert safe_reason(reason) == "unclassified_reason"


def test_extracts_rejection_reason() -> None:
    response = httpx.Response(
        402,
        headers={"PAYMENT-REQUIRED": encode_header({"error": "invalid_signature"})},
    )

    assert extract_rejection_reason(response) == "invalid_signature"


def test_missing_rejection_header() -> None:
    response = httpx.Response(500)

    assert extract_rejection_reason(response) is None


def test_duplicate_rejection_headers() -> None:
    header = encode_header({"error": "invalid_signature"})

    response = httpx.Response(
        402,
        headers=[
            ("PAYMENT-REQUIRED", header),
            ("PAYMENT-REQUIRED", header),
        ],
    )

    assert extract_rejection_reason(response) == "ambiguous_rejection_header"


@pytest.mark.parametrize(
    "header",
    [
        "",
        "!!!invalid-base64!!!",
        "A" * 65_537,
        base64.b64encode(b"not-json").decode("ascii"),
        base64.b64encode(b"\xff").decode("ascii"),
        base64.b64encode(b"[]").decode("ascii"),
        base64.b64encode(
            b'{"error":"invalid_signature","error":"unexpected_error"}'
        ).decode("ascii"),
    ],
)
def test_invalid_rejection_headers(header: str) -> None:
    response = httpx.Response(
        402,
        headers={"PAYMENT-REQUIRED": header},
    )

    assert extract_rejection_reason(response) == "invalid_rejection_header"


def test_logs_http_rejection_without_sensitive_data(
    caplog: pytest.LogCaptureFixture,
) -> None:
    response = httpx.Response(
        402,
        headers={
            "PAYMENT-REQUIRED": encode_header(
                {
                    "error": "invalid_signature",
                    "payload": "SENSITIVE_PAYLOAD",
                }
            ),
            "Authorization": "SENSITIVE_CREDENTIAL",
        },
        content=b"SENSITIVE_RESPONSE_BODY",
    )

    with caplog.at_level(logging.WARNING, logger=LOGGER.name):
        log_payment_failure(
            stage="settlement_header",
            payment_id=PAYMENT_ID,
            error=RuntimeError("SENSITIVE_EXCEPTION_MESSAGE"),
            response=response,
        )

    assert "event=payment_failure" in caplog.text
    assert "stage=settlement_header" in caplog.text
    assert f"payment_id={PAYMENT_ID}" in caplog.text
    assert "error_type=RuntimeError" in caplog.text
    assert "http_status=402" in caplog.text
    assert "payment_required_count=1" in caplog.text
    assert "payment_response_count=0" in caplog.text
    assert "rejection_reason=invalid_signature" in caplog.text

    assert "SENSITIVE_" not in caplog.text


def test_logs_timeout_without_http_response(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger=LOGGER.name):
        log_payment_failure(
            stage="payment_transmission",
            payment_id=PAYMENT_ID,
            error=httpx.ReadTimeout("SENSITIVE_TIMEOUT_MESSAGE"),
        )

    assert "stage=payment_transmission" in caplog.text
    assert "error_type=ReadTimeout" in caplog.text
    assert "http_status=None" in caplog.text
    assert "payment_required_count=0" in caplog.text
    assert "payment_response_count=0" in caplog.text
    assert "SENSITIVE_TIMEOUT_MESSAGE" not in caplog.text


def test_logs_settlement_header_presence(
    caplog: pytest.LogCaptureFixture,
) -> None:
    response = httpx.Response(
        200,
        headers={
            "PAYMENT-RESPONSE": "SENSITIVE_SETTLEMENT_HEADER",
        },
    )

    with caplog.at_level(logging.WARNING, logger=LOGGER.name):
        log_payment_failure(
            stage="receipt_validation",
            payment_id=PAYMENT_ID,
            error=ValueError("SENSITIVE_RECEIPT_ERROR"),
            response=response,
        )

    assert "stage=receipt_validation" in caplog.text
    assert "http_status=200" in caplog.text
    assert "payment_response_count=1" in caplog.text
    assert "SENSITIVE_" not in caplog.text


def test_sanitizes_untrusted_diagnostic_fields(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class SensitiveError(Exception):
        pass

    response = httpx.Response(
        402,
        headers={
            "PAYMENT-REQUIRED": encode_header({"error": "SENSITIVE_REJECTION_REASON"})
        },
    )

    with caplog.at_level(logging.WARNING, logger=LOGGER.name):
        log_payment_failure(
            stage="SENSITIVE_STAGE",
            payment_id="SENSITIVE_PAYMENT_ID",
            error=SensitiveError("SENSITIVE_MESSAGE"),
            response=response,
        )

    assert "stage=unclassified_stage" in caplog.text
    assert "payment_id=None" in caplog.text
    assert "error_type=UnclassifiedError" in caplog.text
    assert "rejection_reason=unclassified_reason" in caplog.text
    assert "SENSITIVE_" not in caplog.text
    assert "SensitiveError" not in caplog.text


@pytest.mark.parametrize(
    "stage",
    [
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
    ],
)
def test_preserves_allowed_stages(
    stage: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger=LOGGER.name):
        log_payment_failure(
            stage=stage,
            payment_id=PAYMENT_ID,
            error=RuntimeError("test"),
        )

    assert f"stage={stage}" in caplog.text


def test_logging_failure_does_not_propagate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken_logger(*args: object, **kwargs: object) -> None:
        raise RuntimeError("Logging infrastructure unavailable.")

    monkeypatch.setattr(LOGGER, "warning", broken_logger)

    log_payment_failure(
        stage="payment_transmission",
        payment_id=PAYMENT_ID,
        error=RuntimeError("Original payment error."),
    )
