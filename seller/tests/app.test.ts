import request from "supertest";
import { describe, expect, it } from "vitest";

import { createApp } from "../src/app.js";

const app = createApp();

describe("SmartTrip Seller API", () => {
  describe("GET /health", () => {
    it("should return HTTP 200", async () => {
      const response = await request(app).get("/health");

      expect(response.status).toBe(200);
    });

    it("should return the correct service information", async () => {
      const response = await request(app).get("/health");

      expect(response.body).toMatchObject({
        status: "ok",
        service: "smarttrip-seller",
        environment: "test",
      });
    });

    it("should return a valid timestamp", async () => {
      const response = await request(app).get("/health");

      expect(typeof response.body.timestamp).toBe("string");

      expect(Number.isNaN(Date.parse(response.body.timestamp))).toBe(false);
    });

    it("should return JSON content", async () => {
      const response = await request(app).get("/health");

      expect(response.headers["content-type"]).toMatch(/application\/json/);
    });
  });

  describe("Unknown routes", () => {
    it("should return HTTP 404", async () => {
      const response = await request(app).get("/unknown-route");

      expect(response.status).toBe(404);
    });

    it("should return a standardized error response", async () => {
      const response = await request(app).get("/unknown-route");

      expect(response.body).toEqual({
        error: {
          code: "ROUTE_NOT_FOUND",
          message: "Rota não encontrada.",
        },
      });
    });
  });

  describe("Security headers", () => {
    it("should not expose the Express framework", async () => {
      const response = await request(app).get("/health");

      expect(response.headers["x-powered-by"]).toBeUndefined();
    });

    it("should include Helmet security headers", async () => {
      const response = await request(app).get("/health");

      expect(response.headers["x-content-type-options"]).toBe("nosniff");

      expect(response.headers["content-security-policy"]).toBeDefined();
    });
  });
});
