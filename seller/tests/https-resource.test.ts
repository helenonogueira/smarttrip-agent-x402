import request from "supertest";
import { afterEach, describe, expect, it, vi } from "vitest";

import { createApp } from "../src/app.js";

describe("Seller public resource protocol", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  function createProtocolApp() {
    return createApp({
      paymentMiddleware: (req, res) => {
        res.status(402).json({
          resource: {
            url: `${req.protocol}://${req.headers.host}${req.originalUrl}`,
          },
        });
      },
    });
  }

  const route = "/bilheteria/cotacoes?attractionId=passeio-de-barco&date=2026-12-20&groupSize=4";

  it("preserves HTTP during local development", async () => {
    vi.stubEnv("AWS_LAMBDA_FUNCTION_NAME", undefined);

    const response = await request(createProtocolApp()).get(route).set("Host", "localhost:3001");

    expect(response.status).toBe(402);
    expect(response.body.resource.url).toBe(`http://localhost:3001${route}`);
  });

  it("advertises HTTPS when running on AWS Lambda", async () => {
    vi.stubEnv("AWS_LAMBDA_FUNCTION_NAME", "smarttrip-seller");

    const response = await request(createProtocolApp())
      .get(route)
      .set("Host", "seller.example.com");

    expect(response.status).toBe(402);
    expect(response.body.resource.url).toBe(`https://seller.example.com${route}`);
  });

  it("does not allow forwarded headers to downgrade HTTPS", async () => {
    vi.stubEnv("AWS_LAMBDA_FUNCTION_NAME", "smarttrip-seller");

    const response = await request(createProtocolApp())
      .get(route)
      .set("Host", "seller.example.com")
      .set("X-Forwarded-Proto", "http");

    expect(response.status).toBe(402);
    expect(response.body.resource.url).toBe(`https://seller.example.com${route}`);
  });
});
