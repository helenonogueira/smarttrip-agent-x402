import type { RequestHandler } from "express";

import request from "supertest";

import { describe, expect, it, vi } from "vitest";

import { createApp } from "../src/app.js";

const agendaUrl =
  "/agenda/cotacoes?attractionId=passeio-de-barco&startDate=2026-12-20&endDate=2026-12-21";

const ticketingUrl =
  "/bilheteria/cotacoes?attractionId=passeio-de-barco&date=2026-12-20&groupSize=4";

const mobilityUrl =
  "/mobilidade/tempo-de-trajeto?originId=mercado-modelo&destinationId=passeio-de-barco&departureTime=14:00&transportMode=car";

function createProtectedApp() {
  const paymentMiddleware = vi.fn<RequestHandler>((_req, res) => {
    res.status(402).json({
      error: "Payment required",
    });
  });

  const app = createApp({
    paymentMiddleware,
  });

  return {
    app,
    paymentMiddleware,
  };
}

describe("Payment route protection", () => {
  it.each(["/health", "/atracoes", "/ofertas"])(
    "should keep %s accessible without payment",
    async (path) => {
      const { app, paymentMiddleware } = createProtectedApp();

      const response = await request(app).get(path);

      expect(response.status).toBe(200);

      expect(paymentMiddleware).not.toHaveBeenCalled();
    },
  );

  it.each([agendaUrl, ticketingUrl, mobilityUrl])(
    "should forward valid commercial requests to payment middleware: %s",
    async (path) => {
      const { app, paymentMiddleware } = createProtectedApp();

      const response = await request(app).get(path);

      expect(response.status).toBe(402);

      expect(paymentMiddleware).toHaveBeenCalledTimes(1);

      expect(response.body.data).toBeUndefined();
    },
  );

  it.each([
    "/agenda/cotacoes?attractionId=passeio-de-barco&startDate=invalid&endDate=2026-12-21",

    "/bilheteria/cotacoes?attractionId=passeio-de-barco&date=2026-12-20&groupSize=0",

    "/mobilidade/tempo-de-trajeto?originId=mercado-modelo&destinationId=passeio-de-barco&departureTime=25:00&transportMode=car",
  ])("should reject invalid queries before payment: %s", async (path) => {
    const { app, paymentMiddleware } = createProtectedApp();

    const response = await request(app).get(path);

    expect(response.status).toBe(400);

    expect(response.body.error.code).toBe("INVALID_QUERY");

    expect(paymentMiddleware).not.toHaveBeenCalled();
  });

  it("should reject unknown attractions before payment", async () => {
    const { app, paymentMiddleware } = createProtectedApp();

    const response = await request(app).get(
      ticketingUrl.replace("passeio-de-barco", "inexistente"),
    );

    expect(response.status).toBe(404);

    expect(response.body.error.code).toBe("ATTRACTION_NOT_FOUND");

    expect(paymentMiddleware).not.toHaveBeenCalled();
  });

  it.each([
    ticketingUrl.replace("/bilheteria/", "/BILHETERIA/"),

    ticketingUrl.replace("/cotacoes?", "/cotacoes/?"),

    ticketingUrl.replace("/cotacoes?", "//cotacoes?"),

    ticketingUrl.replace("/cotacoes?", "/%63otacoes?"),
  ])("should reject alternative commercial paths: %s", async (path) => {
    const { app, paymentMiddleware } = createProtectedApp();

    const response = await request(app).get(path);

    expect(response.status).toBe(404);

    expect(paymentMiddleware).not.toHaveBeenCalled();
  });

  it("should reject HEAD requests to commercial routes", async () => {
    const { app, paymentMiddleware } = createProtectedApp();

    const response = await request(app).head(ticketingUrl);

    expect(response.status).toBe(404);

    expect(paymentMiddleware).not.toHaveBeenCalled();
  });

  it("should reject POST requests to commercial routes", async () => {
    const { app, paymentMiddleware } = createProtectedApp();

    const response = await request(app).post(ticketingUrl);

    expect(response.status).toBe(404);

    expect(paymentMiddleware).not.toHaveBeenCalled();
  });
});

describe("Payment catalog metadata", () => {
  it("should advertise integrated payment when middleware is configured", async () => {
    const { app } = createProtectedApp();

    const response = await request(app).get("/ofertas");

    expect(response.status).toBe(200);

    expect(response.body.metadata.paymentStatus).toBe("integrated");
  });

  it("should advertise integrated payment in individual offers", async () => {
    const { app } = createProtectedApp();

    const response = await request(app).get("/ofertas/ticketing");

    expect(response.status).toBe(200);

    expect(response.body.metadata.paymentStatus).toBe("integrated");
  });

  it("should advertise not-integrated without payment middleware", async () => {
    const app = createApp();

    const response = await request(app).get("/ofertas");

    expect(response.status).toBe(200);

    expect(response.body.metadata.paymentStatus).toBe("not-integrated");
  });
});

describe("x402 CORS configuration", () => {
  it("should expose payment response headers", async () => {
    const { app } = createProtectedApp();

    const response = await request(app).get("/health");

    const exposedHeaders = response.headers["access-control-expose-headers"];

    expect(exposedHeaders).toContain("PAYMENT-REQUIRED");

    expect(exposedHeaders).toContain("PAYMENT-RESPONSE");
  });

  it("should allow payment signature in CORS preflight", async () => {
    const { app, paymentMiddleware } = createProtectedApp();

    const response = await request(app)
      .options(ticketingUrl)
      .set("Origin", "http://localhost:5173")
      .set("Access-Control-Request-Method", "GET")
      .set("Access-Control-Request-Headers", "PAYMENT-SIGNATURE");

    expect(response.status).toBe(204);

    expect(response.headers["access-control-allow-headers"]).toContain("PAYMENT-SIGNATURE");

    expect(paymentMiddleware).not.toHaveBeenCalled();
  });
});
