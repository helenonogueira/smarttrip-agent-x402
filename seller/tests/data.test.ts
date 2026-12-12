import { describe, expect, it } from "vitest";

import { attractions } from "../src/data/attractions.js";
import { agendaSessions } from "../src/data/agenda.js";
import { ticketingSessions } from "../src/data/ticketing.js";
import { mobilityEstimates } from "../src/data/mobility.js";
import { providerOffers } from "../src/data/offers.js";

describe("SmartTrip simulated data", () => {
  const attractionIds = new Set(attractions.map((attraction) => attraction.id));

  it("should contain unique attraction IDs", () => {
    expect(attractionIds.size).toBe(attractions.length);
  });

  it("should reference valid attractions in agenda sessions", () => {
    for (const session of agendaSessions) {
      expect(attractionIds.has(session.attractionId)).toBe(true);
    }
  });

  it("should reference valid attractions in ticketing sessions", () => {
    for (const session of ticketingSessions) {
      expect(attractionIds.has(session.attractionId)).toBe(true);
    }
  });

  it("should reference valid mobility origins and destinations", () => {
    for (const estimate of mobilityEstimates) {
      expect(attractionIds.has(estimate.originId)).toBe(true);
      expect(attractionIds.has(estimate.destinationId)).toBe(true);
      expect(estimate.originId).not.toBe(estimate.destinationId);
    }
  });

  it("should store agenda prices as non-negative integers", () => {
    for (const session of agendaSessions) {
      expect(Number.isInteger(session.estimatedPriceCents)).toBe(true);
      expect(session.estimatedPriceCents).toBeGreaterThanOrEqual(0);
    }
  });

  it("should store ticketing prices and seats as non-negative integers", () => {
    for (const session of ticketingSessions) {
      expect(Number.isInteger(session.finalPriceCents)).toBe(true);
      expect(session.finalPriceCents).toBeGreaterThanOrEqual(0);

      expect(Number.isInteger(session.availableSeats)).toBe(true);
      expect(session.availableSeats).toBeGreaterThanOrEqual(0);
    }
  });

  it("should contain positive mobility durations", () => {
    for (const estimate of mobilityEstimates) {
      expect(estimate.estimatedDurationMinutes).toBeGreaterThan(0);
    }
  });

  it("should contain exactly three provider offers", () => {
    expect(providerOffers).toHaveLength(3);
  });

  it("should contain the expected consultation prices", () => {
    expect(providerOffers.find((offer) => offer.id === "agenda")?.priceUsdcUnits).toBe(10000);

    expect(providerOffers.find((offer) => offer.id === "ticketing")?.priceUsdcUnits).toBe(30000);

    expect(providerOffers.find((offer) => offer.id === "mobility")?.priceUsdcUnits).toBe(20000);
  });

  it("should use USDC on Base Sepolia", () => {
    for (const offer of providerOffers) {
      expect(offer.currency).toBe("USDC");
      expect(offer.network).toBe("eip155:84532");
    }
  });

  it("should match the full consultation budget", () => {
    const ticketing = providerOffers.find((offer) => offer.id === "ticketing");

    const mobility = providerOffers.find((offer) => offer.id === "mobility");

    const total = (ticketing?.priceUsdcUnits ?? 0) + (mobility?.priceUsdcUnits ?? 0);

    expect(total).toBe(50000);
  });
});
