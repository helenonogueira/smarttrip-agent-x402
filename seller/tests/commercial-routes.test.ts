import express from "express";
import request from "supertest";
import { describe, expect, it } from "vitest";

import { createApp } from "../src/app.js";
import { agendaRouter } from "../src/routes/agenda.js";
import { ticketingRouter } from "../src/routes/ticketing.js";
import { mobilityRouter } from "../src/routes/mobility.js";

const app = express();

app.use("/agenda", agendaRouter);
app.use("/bilheteria", ticketingRouter);
app.use("/mobilidade", mobilityRouter);

const agendaQuery = {
  attractionId: "passeio-de-barco",
  startDate: "2026-12-20",
  endDate: "2026-12-21",
};

const ticketingQuery = {
  attractionId: "passeio-de-barco",
  date: "2026-12-20",
  groupSize: "4",
};

const mobilityQuery = {
  originId: "mercado-modelo",
  destinationId: "passeio-de-barco",
  departureTime: "14:00",
  transportMode: "car",
};

describe("Agenda commercial routes", () => {
  it("should return sessions within the date range", async () => {
    const response = await request(app).get("/agenda/cotacoes").query(agendaQuery);

    expect(response.status).toBe(200);
    expect(response.body.data).toHaveLength(3);

    expect(response.body.metadata).toMatchObject({
      provider: "agenda",
      simulated: true,
      currency: "BRL",
      priceType: "estimated",
      availabilityGuaranteed: false,
    });
  });

  it("should return sessions in chronological order", async () => {
    const response = await request(app).get("/agenda/cotacoes").query(agendaQuery);

    expect(response.body.data.map((session: { id: string }) => session.id)).toEqual([
      "agenda-001",
      "agenda-002",
      "agenda-003",
    ]);
  });

  it("should reject an invalid date", async () => {
    const response = await request(app)
      .get("/agenda/cotacoes")
      .query({
        ...agendaQuery,
        startDate: "2026-02-30",
      });

    expect(response.status).toBe(400);
    expect(response.body.error.code).toBe("INVALID_QUERY");
  });

  it("should reject an inverted date range", async () => {
    const response = await request(app)
      .get("/agenda/cotacoes")
      .query({
        ...agendaQuery,
        startDate: "2026-12-22",
      });

    expect(response.status).toBe(400);
  });

  it("should return 404 for an unknown attraction", async () => {
    const response = await request(app)
      .get("/agenda/cotacoes")
      .query({
        ...agendaQuery,
        attractionId: "unknown",
      });

    expect(response.status).toBe(404);
  });

  it("should return an empty list when no sessions match", async () => {
    const response = await request(app)
      .get("/agenda/cotacoes")
      .query({
        ...agendaQuery,
        startDate: "2026-12-25",
        endDate: "2026-12-26",
      });

    expect(response.status).toBe(200);
    expect(response.body.data).toEqual([]);
  });
});

describe("Ticketing commercial routes", () => {
  it("should return sessions with enough seats", async () => {
    const response = await request(app).get("/bilheteria/cotacoes").query(ticketingQuery);

    expect(response.status).toBe(200);
    expect(response.body.data).toHaveLength(2);
  });

  it("should calculate the total group price", async () => {
    const response = await request(app).get("/bilheteria/cotacoes").query(ticketingQuery);

    expect(response.body.data[0]).toMatchObject({
      startTime: "14:30",
      groupSize: 4,
      finalPriceCents: 8000,
      totalPriceCents: 32000,
    });

    expect(response.body.data[1]).toMatchObject({
      startTime: "16:00",
      totalPriceCents: 36000,
    });
  });

  it("should exclude sessions without enough seats", async () => {
    const response = await request(app)
      .get("/bilheteria/cotacoes")
      .query({
        ...ticketingQuery,
        groupSize: "5",
      });

    expect(response.status).toBe(200);
    expect(response.body.data).toHaveLength(1);
    expect(response.body.data[0].startTime).toBe("16:00");
  });

  it("should return no sessions when all are unavailable", async () => {
    const response = await request(app)
      .get("/bilheteria/cotacoes")
      .query({
        ...ticketingQuery,
        groupSize: "9",
      });

    expect(response.status).toBe(200);
    expect(response.body.data).toEqual([]);
  });

  it.each(["0", "-1", "2.5", "101", "invalid"])(
    "should reject invalid group size %s",
    async (groupSize) => {
      const response = await request(app)
        .get("/bilheteria/cotacoes")
        .query({
          ...ticketingQuery,
          groupSize,
        });

      expect(response.status).toBe(400);
    },
  );

  it("should return 404 for an unknown attraction", async () => {
    const response = await request(app)
      .get("/bilheteria/cotacoes")
      .query({
        ...ticketingQuery,
        attractionId: "unknown",
      });

    expect(response.status).toBe(404);
  });

  it("should not create a reservation", async () => {
    const response = await request(app).get("/bilheteria/cotacoes").query(ticketingQuery);

    expect(response.body.metadata.reservationCreated).toBe(false);
  });
});

describe("Mobility commercial routes", () => {
  it("should return the expected travel duration", async () => {
    const response = await request(app).get("/mobilidade/tempo-de-trajeto").query(mobilityQuery);

    expect(response.status).toBe(200);
    expect(response.body.data).toHaveLength(1);

    expect(response.body.data[0]).toMatchObject({
      estimatedDurationMinutes: 45,
      departureTime: "14:00",
      estimatedArrivalTime: "14:45",
      arrivalDayOffset: 0,
    });
  });

  it("should calculate walking travel time", async () => {
    const response = await request(app)
      .get("/mobilidade/tempo-de-trajeto")
      .query({
        ...mobilityQuery,
        transportMode: "walking",
      });

    expect(response.status).toBe(200);

    expect(response.body.data[0]).toMatchObject({
      estimatedDurationMinutes: 60,
      estimatedArrivalTime: "15:00",
    });
  });

  it("should return no estimates outside the time window", async () => {
    const response = await request(app)
      .get("/mobilidade/tempo-de-trajeto")
      .query({
        ...mobilityQuery,
        departureTime: "18:00",
      });

    expect(response.status).toBe(200);
    expect(response.body.data).toEqual([]);
  });

  it("should reject invalid departure times", async () => {
    const response = await request(app)
      .get("/mobilidade/tempo-de-trajeto")
      .query({
        ...mobilityQuery,
        departureTime: "25:00",
      });

    expect(response.status).toBe(400);
  });

  it("should reject invalid transport modes", async () => {
    const response = await request(app)
      .get("/mobilidade/tempo-de-trajeto")
      .query({
        ...mobilityQuery,
        transportMode: "invalid",
      });

    expect(response.status).toBe(400);
  });

  it("should reject identical origins and destinations", async () => {
    const response = await request(app)
      .get("/mobilidade/tempo-de-trajeto")
      .query({
        ...mobilityQuery,
        destinationId: "mercado-modelo",
      });

    expect(response.status).toBe(400);
  });

  it.each([{ originId: "unknown" }, { destinationId: "unknown" }])(
    "should reject unknown locations: %j",
    async (overrides) => {
      const response = await request(app)
        .get("/mobilidade/tempo-de-trajeto")
        .query({
          ...mobilityQuery,
          ...overrides,
        });

      expect(response.status).toBe(404);
    },
  );
});

describe("Commercial route isolation", () => {
  const publicApp = createApp();

  it.each(["/agenda/cotacoes", "/bilheteria/cotacoes", "/mobilidade/tempo-de-trajeto"])(
    "should not expose unprotected route %s",
    async (endpoint) => {
      const response = await request(publicApp).get(endpoint);

      expect(response.status).toBe(404);
      expect(response.body.error.code).toBe("ROUTE_NOT_FOUND");
    },
  );
});

describe("SmartTrip main travel scenario", () => {
  it("should identify a viable session within the travel budget", async () => {
    const ticketingResponse = await request(app).get("/bilheteria/cotacoes").query(ticketingQuery);

    const mobilityResponse = await request(app)
      .get("/mobilidade/tempo-de-trajeto")
      .query(mobilityQuery);

    expect(ticketingResponse.status).toBe(200);
    expect(mobilityResponse.status).toBe(200);

    const arrivalTime = mobilityResponse.body.data[0].estimatedArrivalTime;

    const travelBudgetCents = 40000;

    const viableSessions = ticketingResponse.body.data.filter(
      (session: { startTime: string; totalPriceCents: number }) =>
        session.startTime >= arrivalTime && session.totalPriceCents <= travelBudgetCents,
    );

    expect(viableSessions).toHaveLength(1);

    expect(viableSessions[0]).toMatchObject({
      startTime: "16:00",
      totalPriceCents: 36000,
    });
  });
});
