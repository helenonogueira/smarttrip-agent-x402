import { HTTPFacilitatorClient } from "@x402/core/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { DiagnosticFacilitatorClient } from "../src/middleware/facilitator-diagnostics.js";

type VerifyArgs = Parameters<HTTPFacilitatorClient["verify"]>;

const args: VerifyArgs = [
  {
    x402Version: 2,
    payload: {
      signature: "SENSITIVE_SIGNATURE_TEST",
    },
  } as unknown as VerifyArgs[0],
  {} as VerifyArgs[1],
];

describe("DiagnosticFacilitatorClient", () => {
  let client: DiagnosticFacilitatorClient;

  beforeEach(() => {
    vi.spyOn(console, "info").mockImplementation(() => {});
    vi.spyOn(console, "warn").mockImplementation(() => {});

    client = new DiagnosticFacilitatorClient({
      url: "https://facilitator.example.invalid",
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("preserves a successful verification response", async () => {
    const response = {
      isValid: true,
    };

    const verify = vi.spyOn(HTTPFacilitatorClient.prototype, "verify").mockResolvedValue(response);

    const result = await client.verify(...args);

    expect(result).toBe(response);
    expect(verify).toHaveBeenCalledTimes(1);
    expect(verify).toHaveBeenCalledWith(...args);

    expect(console.info).toHaveBeenCalledWith(
      expect.stringContaining('"event":"facilitator_verify_completed"'),
    );

    expect(console.info).toHaveBeenCalledWith(expect.stringContaining('"isValid":true'));
  });

  it("logs an allowed verification rejection reason", async () => {
    const response = {
      isValid: false,
      invalidReason: "insufficient_funds",
    };

    vi.spyOn(HTTPFacilitatorClient.prototype, "verify").mockResolvedValue(response);

    expect(await client.verify(...args)).toBe(response);

    expect(console.info).toHaveBeenCalledWith(
      expect.stringContaining('"reason":"insufficient_funds"'),
    );
  });

  it("preserves verification exceptions without exposing messages", async () => {
    const error = Object.assign(new Error("SENSITIVE_ERROR_MESSAGE"), {
      name: "VerifyError",
      statusCode: 400,
      invalidReason: "invalid_signature",
    });

    const verify = vi.spyOn(HTTPFacilitatorClient.prototype, "verify").mockRejectedValue(error);

    await expect(client.verify(...args)).rejects.toBe(error);

    expect(verify).toHaveBeenCalledTimes(1);

    expect(console.warn).toHaveBeenCalledWith(expect.stringContaining('"errorType":"VerifyError"'));

    expect(console.warn).toHaveBeenCalledWith(expect.stringContaining('"statusCode":400'));

    const logs = JSON.stringify(vi.mocked(console.warn).mock.calls);

    expect(logs).not.toContain("SENSITIVE_ERROR_MESSAGE");
  });

  it("preserves a successful settlement response", async () => {
    const response = {
      success: true,
      transaction: `0x${"ab".repeat(32)}`,
      network: "eip155:84532" as const,
      payer: `0x${"11".repeat(20)}`,
    };

    const settle = vi.spyOn(HTTPFacilitatorClient.prototype, "settle").mockResolvedValue(response);

    const result = await client.settle(...args);

    expect(result).toBe(response);
    expect(settle).toHaveBeenCalledTimes(1);
    expect(settle).toHaveBeenCalledWith(...args);

    expect(console.info).toHaveBeenCalledWith(expect.stringContaining('"success":true'));
  });

  it("logs an allowed settlement rejection reason", async () => {
    const response = {
      success: false,
      transaction: "",
      network: "eip155:84532" as const,
      errorReason: "transaction_failed",
    };

    vi.spyOn(HTTPFacilitatorClient.prototype, "settle").mockResolvedValue(response);

    expect(await client.settle(...args)).toBe(response);

    expect(console.info).toHaveBeenCalledWith(
      expect.stringContaining('"reason":"transaction_failed"'),
    );
  });

  it("preserves settlement exceptions without exposing messages", async () => {
    const error = Object.assign(new Error("SENSITIVE_SETTLEMENT_MESSAGE"), {
      name: "SettleError",
      statusCode: 500,
      errorReason: "transaction_failed",
    });

    const settle = vi.spyOn(HTTPFacilitatorClient.prototype, "settle").mockRejectedValue(error);

    await expect(client.settle(...args)).rejects.toBe(error);

    expect(settle).toHaveBeenCalledTimes(1);

    expect(console.warn).toHaveBeenCalledWith(expect.stringContaining('"errorType":"SettleError"'));

    const logs = JSON.stringify(vi.mocked(console.warn).mock.calls);

    expect(logs).not.toContain("SENSITIVE_SETTLEMENT_MESSAGE");
  });

  it("sanitizes unknown reasons and never logs payment payloads", async () => {
    vi.spyOn(HTTPFacilitatorClient.prototype, "verify").mockResolvedValue({
      isValid: false,
      invalidReason: "SENSITIVE_UNKNOWN_REASON",
    });

    await client.verify(...args);

    const logs = JSON.stringify([
      ...vi.mocked(console.info).mock.calls,
      ...vi.mocked(console.warn).mock.calls,
    ]);

    expect(logs).toContain("unclassified_reason");
    expect(logs).not.toContain("SENSITIVE_UNKNOWN_REASON");
    expect(logs).not.toContain("SENSITIVE_SIGNATURE_TEST");
    expect(logs).not.toContain('"payload"');
  });
});
