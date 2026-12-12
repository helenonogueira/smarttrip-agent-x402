import express from "express";
import request from "supertest";
import { describe, expect, it, vi } from "vitest";

import { validateCommercialRequest } from "../src/middleware/validate-commercial.js";

describe("Commercial request validation middleware", () => {
  it("should reject unknown commercial routes", async () => {
    const app = express();

    const commercialHandler = vi.fn();

    app.use(validateCommercialRequest);

    app.use((_req, res) => {
      commercialHandler();

      res.status(200).json({
        data: "Commercial data",
      });
    });

    const response = await request(app).get("/unknown-commercial-route");

    expect(response.status).toBe(404);

    expect(response.body.error.code).toBe("ROUTE_NOT_FOUND");

    expect(response.body.data).toBeUndefined();

    expect(commercialHandler).not.toHaveBeenCalled();
  });
});
