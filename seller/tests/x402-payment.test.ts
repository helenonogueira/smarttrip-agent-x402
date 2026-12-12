import { HTTPFacilitatorClient } from "@x402/core/server";
import type { PaymentPayload, PaymentRequired } from "@x402/core/types";

import request from "supertest";

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { createApp } from "../src/app.js";
import { getX402Config } from "../src/config/x402.js";
import { createPaymentMiddleware } from "../src/middleware/payment.js";

const NETWORK = "eip155:84532";

const SELLER = "0x1111111111111111111111111111111111111111";

const BUYER = "0x2222222222222222222222222222222222222222";

const USDC = "0x036CbD53842c5426634e7929541eC2318f3dCF7e";

const TRANSACTION = `0x${"a".repeat(64)}`;

const agendaUrl =
  "/agenda/cotacoes?attractionId=passeio-de-barco&startDate=2026-12-20&endDate=2026-12-21";

const ticketingUrl =
  "/bilheteria/cotacoes?attractionId=passeio-de-barco&date=2026-12-20&groupSize=4";

const mobilityUrl =
  "/mobilidade/tempo-de-trajeto?originId=mercado-modelo&destinationId=passeio-de-barco&departureTime=14:00&transportMode=car";

function requireHeader(header: string | undefined, name: string): string {
  if (typeof header !== "string" || header.trim().length === 0) {
    throw new Error(`Missing or invalid HTTP header: ${name}`);
  }

  return header;
}

function decodeRequired(header: string | undefined): PaymentRequired {
  const value = requireHeader(header, "PAYMENT-REQUIRED");

  return JSON.parse(Buffer.from(value, "base64").toString("utf8")) as PaymentRequired;
}

function encodePayment(required: PaymentRequired): string {
  const accepted = required.accepts[0];

  if (!accepted) {
    throw new Error("Payment requirements missing");
  }

  const now = Math.floor(Date.now() / 1000);

  const payment: PaymentPayload = {
    x402Version: 2,
    resource: required.resource,
    accepted,
    payload: {
      signature: `0x${"11".repeat(65)}`,
      authorization: {
        from: BUYER,
        to: accepted.payTo,
        value: accepted.amount,
        validAfter: String(now - 60),
        validBefore: String(now + 300),
        nonce: `0x${"22".repeat(32)}`,
      },
    },
  };

  return Buffer.from(JSON.stringify(payment)).toString("base64");
}

function createTestApp() {
  const supported = vi.spyOn(HTTPFacilitatorClient.prototype, "getSupported").mockResolvedValue({
    kinds: [
      {
        x402Version: 2,
        scheme: "exact",
        network: NETWORK,
      },
    ],
    extensions: [],
    signers: {},
  });

  const verify = vi.spyOn(HTTPFacilitatorClient.prototype, "verify").mockResolvedValue({
    isValid: true,
    payer: BUYER,
  });

  const settle = vi.spyOn(HTTPFacilitatorClient.prototype, "settle").mockResolvedValue({
    success: true,
    payer: BUYER,
    transaction: TRANSACTION,
    network: NETWORK,
  });

  const app = createApp({
    paymentMiddleware: createPaymentMiddleware(),
  });

  return {
    app,
    supported,
    verify,
    settle,
  };
}

beforeEach(() => {
  vi.stubEnv("X402_VERSION", "2");
  vi.stubEnv("X402_NETWORK", NETWORK);

  vi.stubEnv("X402_FACILITATOR_URL", "https://x402.org/facilitator");

  vi.stubEnv("SELLER_WALLET_ADDRESS", SELLER);
  vi.stubEnv("USDC_TOKEN_ADDRESS", USDC);

  vi.stubGlobal(
    "fetch",
    vi.fn(() => {
      throw new Error("External network calls are forbidden during tests");
    }),
  );
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

describe("x402 configuration", () => {
  it("should accept valid testnet configuration", () => {
    const config = getX402Config();

    expect(config.X402_VERSION).toBe("2");
    expect(config.X402_NETWORK).toBe(NETWORK);
    expect(config.SELLER_WALLET_ADDRESS).toBe(SELLER);
  });

  it("should reject the zero seller wallet address", () => {
    vi.stubEnv("SELLER_WALLET_ADDRESS", `0x${"0".repeat(40)}`);

    expect(() => getX402Config()).toThrow("Invalid x402 configuration: SELLER_WALLET_ADDRESS");
  });

  it("should reject valid but unauthorized facilitator URLs", () => {
    vi.stubEnv("X402_FACILITATOR_URL", "https://example.com/facilitator");

    expect(() => getX402Config()).toThrow("Invalid x402 configuration: X402_FACILITATOR_URL");
  });

  it("should reject unsupported protocol versions", () => {
    vi.stubEnv("X402_VERSION", "1");

    expect(() => getX402Config()).toThrow();
  });

  it("should reject unsupported networks", () => {
    vi.stubEnv("X402_NETWORK", "eip155:8453");

    expect(() => getX402Config()).toThrow();
  });

  it("should reject invalid seller addresses", () => {
    vi.stubEnv("SELLER_WALLET_ADDRESS", "invalid-address");

    expect(() => getX402Config()).toThrow();
  });

  it("should reject invalid facilitator URLs", () => {
    vi.stubEnv("X402_FACILITATOR_URL", "invalid-url");

    expect(() => getX402Config()).toThrow();
  });
});

describe("x402 payment requirements", () => {
  it.each([
    [agendaUrl, "10000"],
    [ticketingUrl, "30000"],
    [mobilityUrl, "20000"],
  ])("should advertise correct payment requirements for %s", async (path, amount) => {
    const { app, supported, verify, settle } = createTestApp();

    const response = await request(app).get(path).set("Accept", "application/json");

    expect(response.status).toBe(402);

    expect(response.headers["payment-required"]).toBeDefined();

    const required = decodeRequired(response.headers["payment-required"]);

    expect(required.x402Version).toBe(2);
    expect(required.accepts).toHaveLength(1);

    expect(required.accepts[0]).toMatchObject({
      scheme: "exact",
      network: NETWORK,
      amount,
      payTo: SELLER,
    });

    expect(required.accepts[0]?.asset.toLowerCase()).toBe(USDC.toLowerCase());

    expect(response.body.data).toBeUndefined();

    expect(supported).toHaveBeenCalled();
    expect(verify).not.toHaveBeenCalled();
    expect(settle).not.toHaveBeenCalled();
  });

  it("should reject malformed payment signatures", async () => {
    const { app, verify, settle } = createTestApp();

    const response = await request(app)
      .get(ticketingUrl)
      .set("Accept", "application/json")
      .set("PAYMENT-SIGNATURE", "invalid-payment-signature");

    expect(response.status).toBe(402);
    expect(response.body.data).toBeUndefined();

    expect(verify).not.toHaveBeenCalled();
    expect(settle).not.toHaveBeenCalled();
  });
});

describe("x402 payment lifecycle", () => {
  it("should reject payments refused during verification", async () => {
    const { app, verify, settle } = createTestApp();

    verify.mockResolvedValue({
      isValid: false,
      invalidReason: "invalid_signature",
      payer: BUYER,
    });

    const initial = await request(app).get(ticketingUrl).set("Accept", "application/json");

    expect(initial.status).toBe(402);

    const required = decodeRequired(initial.headers["payment-required"]);

    const response = await request(app)
      .get(ticketingUrl)
      .set("Accept", "application/json")
      .set("PAYMENT-SIGNATURE", encodePayment(required));

    expect(response.status).toBe(402);
    expect(response.body.data).toBeUndefined();

    expect(verify).toHaveBeenCalledTimes(1);
    expect(settle).not.toHaveBeenCalled();
  });

  it("should block commercial data when settlement fails", async () => {
    const { app, verify, settle } = createTestApp();

    settle.mockResolvedValue({
      success: false,
      errorReason: "settlement_failed",
      transaction: "",
      network: NETWORK,
      payer: BUYER,
    });

    const initial = await request(app).get(ticketingUrl).set("Accept", "application/json");

    expect(initial.status).toBe(402);

    const required = decodeRequired(initial.headers["payment-required"]);

    const response = await request(app)
      .get(ticketingUrl)
      .set("Accept", "application/json")
      .set("PAYMENT-SIGNATURE", encodePayment(required));

    expect(response.status).toBeGreaterThanOrEqual(400);
    expect(response.body.data).toBeUndefined();

    expect(verify).toHaveBeenCalledTimes(1);
    expect(settle).toHaveBeenCalledTimes(1);
  });

  it("should deliver commercial data after successful simulated settlement", async () => {
    const { app, verify, settle } = createTestApp();

    const initial = await request(app).get(ticketingUrl).set("Accept", "application/json");

    expect(initial.status).toBe(402);

    const required = decodeRequired(initial.headers["payment-required"]);

    const response = await request(app)
      .get(ticketingUrl)
      .set("Accept", "application/json")
      .set("PAYMENT-SIGNATURE", encodePayment(required));

    expect(response.status).toBe(200);

    expect(response.body.data).toHaveLength(2);

    expect(response.body.metadata).toMatchObject({
      simulated: true,
      groupSize: 4,
      reservationCreated: false,
    });

    expect(verify).toHaveBeenCalledTimes(1);
    expect(settle).toHaveBeenCalledTimes(1);

    expect(verify.mock.invocationCallOrder[0]).toBeLessThan(settle.mock.invocationCallOrder[0]!);

    expect(response.headers["payment-response"]).toBeDefined();

    const settlement = JSON.parse(
      Buffer.from(
        requireHeader(response.headers["payment-response"], "PAYMENT-RESPONSE"),
        "base64",
      ).toString("utf8"),
    );

    expect(settlement).toMatchObject({
      success: true,
      transaction: TRANSACTION,
      network: NETWORK,
    });
  });

  it("should fail closed when verification is unavailable", async () => {
    const { app, verify, settle } = createTestApp();

    verify.mockRejectedValue(new Error("Simulated facilitator unavailable"));

    const initial = await request(app).get(ticketingUrl).set("Accept", "application/json");

    expect(initial.status).toBe(402);

    const required = decodeRequired(initial.headers["payment-required"]);

    const response = await request(app)
      .get(ticketingUrl)
      .set("Accept", "application/json")
      .set("PAYMENT-SIGNATURE", encodePayment(required));

    expect(response.status).toBeGreaterThanOrEqual(400);
    expect(response.body.data).toBeUndefined();

    expect(verify).toHaveBeenCalled();
    expect(settle).not.toHaveBeenCalled();
  });

  it("should fail closed when settlement is unavailable", async () => {
    const { app, verify, settle } = createTestApp();

    settle.mockRejectedValue(new Error("Simulated settlement unavailable"));

    const initial = await request(app).get(ticketingUrl).set("Accept", "application/json");

    expect(initial.status).toBe(402);

    const required = decodeRequired(initial.headers["payment-required"]);

    const response = await request(app)
      .get(ticketingUrl)
      .set("Accept", "application/json")
      .set("PAYMENT-SIGNATURE", encodePayment(required));

    expect(response.status).toBeGreaterThanOrEqual(400);
    expect(response.body.data).toBeUndefined();

    expect(verify).toHaveBeenCalledTimes(1);
    expect(settle).toHaveBeenCalledTimes(1);
  });
});
