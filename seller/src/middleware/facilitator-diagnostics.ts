import { randomUUID } from "node:crypto";

import { HTTPFacilitatorClient } from "@x402/core/server";

const ALLOWED_REASONS = new Set([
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
]);

function safeReason(value: unknown): string | null {
  if (value === undefined || value === null || value === "") {
    return null;
  }

  if (typeof value === "string" && ALLOWED_REASONS.has(value)) {
    return value;
  }

  return "unclassified_reason";
}

function safeError(error: unknown) {
  if (!(error instanceof Error)) {
    return {
      errorType: "UnknownError",
      statusCode: null,
      reason: null,
    };
  }

  const allowedErrorTypes = new Set([
    "VerifyError",
    "SettleError",
    "FacilitatorTimeoutError",
    "FacilitatorResponseError",
    "TypeError",
    "AbortError",
    "Error",
  ]);

  const statusCode =
    "statusCode" in error &&
    typeof error.statusCode === "number" &&
    Number.isInteger(error.statusCode) &&
    error.statusCode >= 100 &&
    error.statusCode <= 599
      ? error.statusCode
      : null;

  const reason =
    "invalidReason" in error
      ? safeReason(error.invalidReason)
      : "errorReason" in error
        ? safeReason(error.errorReason)
        : null;

  return {
    errorType: allowedErrorTypes.has(error.name) ? error.name : "UnclassifiedError",
    statusCode,
    reason,
  };
}

export class DiagnosticFacilitatorClient extends HTTPFacilitatorClient {
  override async verify(
    ...args: Parameters<HTTPFacilitatorClient["verify"]>
  ): ReturnType<HTTPFacilitatorClient["verify"]> {
    const operationId = randomUUID();
    const startedAt = Date.now();

    console.info(
      JSON.stringify({
        event: "facilitator_verify_started",
        operationId,
      }),
    );

    try {
      const result = await super.verify(...args);

      console.info(
        JSON.stringify({
          event: "facilitator_verify_completed",
          operationId,
          isValid: result.isValid,
          reason: safeReason(result.invalidReason),
          durationMs: Date.now() - startedAt,
        }),
      );

      return result;
    } catch (error: unknown) {
      console.warn(
        JSON.stringify({
          event: "facilitator_verify_failed",
          operationId,
          ...safeError(error),
          durationMs: Date.now() - startedAt,
        }),
      );

      throw error;
    }
  }

  override async settle(
    ...args: Parameters<HTTPFacilitatorClient["settle"]>
  ): ReturnType<HTTPFacilitatorClient["settle"]> {
    const operationId = randomUUID();
    const startedAt = Date.now();

    console.info(
      JSON.stringify({
        event: "facilitator_settle_started",
        operationId,
      }),
    );

    try {
      const result = await super.settle(...args);

      console.info(
        JSON.stringify({
          event: "facilitator_settle_completed",
          operationId,
          success: result.success,
          reason: safeReason(result.errorReason),
          durationMs: Date.now() - startedAt,
        }),
      );

      return result;
    } catch (error: unknown) {
      console.warn(
        JSON.stringify({
          event: "facilitator_settle_failed",
          operationId,
          ...safeError(error),
          durationMs: Date.now() - startedAt,
        }),
      );

      throw error;
    }
  }
}
