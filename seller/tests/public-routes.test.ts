import request from "supertest";
import { describe, expect, it } from "vitest";

import { createApp } from "../src/app.js";

const app = createApp();

describe("Public attraction routes", () => {
  it("should list all four attractions for free", async () => {
    const response = await request(app).get("/atracoes");

    expect(response.status).toBe(200);
    expect(response.body.data).toHaveLength(4);

    expect(response.body.metadata).toMatchObject({
      total: 4,
      simulated: true,
      consultationPriceUsdc: "0.000000",
    });
  });

  it("should filter attractions by category", async () => {
    const response = await request(app).get("/atracoes").query({ category: "boat-tour" });

    expect(response.status).toBe(200);
    expect(response.body.data).toHaveLength(1);

    expect(response.body.data[0].id).toBe("passeio-de-barco");
  });

  it("should filter free attractions", async () => {
    const response = await request(app).get("/atracoes").query({ freeAdmission: "true" });

    expect(response.status).toBe(200);
    expect(response.body.data).toHaveLength(2);

    expect(response.body.data).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          id: "mercado-modelo",
          freeAdmission: true,
        }),
        expect.objectContaining({
          id: "pelourinho",
          freeAdmission: true,
        }),
      ]),
    );
  });

  it("should filter paid attractions", async () => {
    const response = await request(app).get("/atracoes").query({ freeAdmission: "false" });

    expect(response.status).toBe(200);
    expect(response.body.data).toHaveLength(2);

    expect(response.body.data).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          id: "farol-da-barra",
          freeAdmission: false,
        }),
        expect.objectContaining({
          id: "passeio-de-barco",
          freeAdmission: false,
        }),
      ]),
    );
  });

  it("should combine category and admission filters", async () => {
    const response = await request(app).get("/atracoes").query({
      category: "boat-tour",
      freeAdmission: "false",
    });

    expect(response.status).toBe(200);
    expect(response.body.data).toHaveLength(1);
    expect(response.body.data[0].id).toBe("passeio-de-barco");
  });

  it("should return an empty list when no attraction matches", async () => {
    const response = await request(app).get("/atracoes").query({
      category: "boat-tour",
      freeAdmission: "true",
    });

    expect(response.status).toBe(200);
    expect(response.body.data).toEqual([]);
    expect(response.body.metadata.total).toBe(0);
  });

  it("should reject invalid categories", async () => {
    const response = await request(app).get("/atracoes").query({ category: "invalid" });

    expect(response.status).toBe(400);
    expect(response.body.error.code).toBe("INVALID_QUERY");
  });

  it("should reject invalid admission filters", async () => {
    const response = await request(app).get("/atracoes").query({ freeAdmission: "invalid" });

    expect(response.status).toBe(400);
    expect(response.body.error.code).toBe("INVALID_QUERY");
  });

  it("should reject unknown query parameters", async () => {
    const response = await request(app).get("/atracoes").query({ unknown: "value" });

    expect(response.status).toBe(400);
    expect(response.body.error.code).toBe("INVALID_QUERY");
  });

  it("should return an attraction by ID", async () => {
    const response = await request(app).get("/atracoes/mercado-modelo");

    expect(response.status).toBe(200);
    expect(response.body.data.id).toBe("mercado-modelo");
  });

  it("should return 404 for an unknown attraction", async () => {
    const response = await request(app).get("/atracoes/unknown");

    expect(response.status).toBe(404);

    expect(response.body.error.code).toBe("ATTRACTION_NOT_FOUND");
  });
});

describe("Public offer routes", () => {
  it("should list all three provider offers for free", async () => {
    const response = await request(app).get("/ofertas");

    expect(response.status).toBe(200);
    expect(response.body.data).toHaveLength(3);

    expect(response.body.metadata).toMatchObject({
      total: 3,
      simulated: true,
      consultationPriceUsdc: "0.000000",
      paymentProtocol: "x402",
      paymentProtocolVersion: 2,
      paymentStatus: "not-integrated",
      network: "eip155:84532",
    });
  });

  it("should expose the correct provider prices", async () => {
    const response = await request(app).get("/ofertas");

    expect(response.body.data).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          id: "agenda",
          priceUsdcUnits: 10000,
          priceUsdc: "0.010000",
        }),
        expect.objectContaining({
          id: "ticketing",
          priceUsdcUnits: 30000,
          priceUsdc: "0.030000",
        }),
        expect.objectContaining({
          id: "mobility",
          priceUsdcUnits: 20000,
          priceUsdc: "0.020000",
        }),
      ]),
    );
  });

  it("should return an offer by ID", async () => {
    const response = await request(app).get("/ofertas/ticketing");

    expect(response.status).toBe(200);

    expect(response.body.data).toMatchObject({
      id: "ticketing",
      endpoint: "/bilheteria/cotacoes",
      priceUsdcUnits: 30000,
    });
  });

  it("should return 404 for an unknown offer", async () => {
    const response = await request(app).get("/ofertas/unknown");

    expect(response.status).toBe(404);

    expect(response.body.error.code).toBe("OFFER_NOT_FOUND");
  });

  it("should not expose paid business data in public offers", async () => {
    const response = await request(app).get("/ofertas");

    expect(response.status).toBe(200);

    for (const offer of response.body.data) {
      expect(offer).not.toHaveProperty("availableSeats");
      expect(offer).not.toHaveProperty("finalPriceCents");
      expect(offer).not.toHaveProperty("estimatedPriceCents");
      expect(offer).not.toHaveProperty("estimatedDurationMinutes");
    }
  });
});
