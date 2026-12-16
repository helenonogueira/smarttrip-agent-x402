import express from "express";
import type { RequestHandler } from "express";

import cors from "cors";
import helmet from "helmet";

import { env } from "./config/env.js";

import { healthRouter } from "./routes/health.js";
import { attractionsRouter } from "./routes/attractions.js";
import { createOffersRouter } from "./routes/offers.js";

import { agendaRouter } from "./routes/agenda.js";
import { ticketingRouter } from "./routes/ticketing.js";
import { mobilityRouter } from "./routes/mobility.js";

import { providerOffers } from "./data/offers.js";

import { validateCommercialRequest } from "./middleware/validate-commercial.js";
import { paymentDiagnostics } from "./middleware/payment-diagnostics.js";

interface AppOptions {
  paymentMiddleware?: RequestHandler;
}

export function createApp(options: AppOptions = {}) {
  const app = express();

  // Lambda Function URLs terminate TLS before forwarding requests.
  // Use the public HTTPS scheme without trusting client-supplied headers.
  if (process.env.AWS_LAMBDA_FUNCTION_NAME) {
    app.use((req, _res, next) => {
      Object.defineProperty(req, "protocol", {
        value: "https",
        configurable: true,
      });

      next();
    });
  }

  app.disable("x-powered-by");
  app.enable("case sensitive routing");
  app.enable("strict routing");

  app.use(helmet());

  app.use(
    cors({
      origin: env.FRONTEND_URL,
      methods: ["GET", "POST", "OPTIONS"],
      allowedHeaders: ["Content-Type", "Authorization", "PAYMENT-SIGNATURE"],
      exposedHeaders: ["PAYMENT-REQUIRED", "PAYMENT-RESPONSE"],
    }),
  );

  app.use(express.json({ limit: "100kb" }));

  app.use("/health", healthRouter);
  app.use("/atracoes", attractionsRouter);
  app.use("/ofertas", createOffersRouter(Boolean(options.paymentMiddleware)));

  if (options.paymentMiddleware) {
    const commercialRoutes = new Set(
      providerOffers.map((offer) => `${offer.method} ${offer.endpoint}`),
    );

    app.use((req, res, next) => {
      const route = `${req.method} ${req.path}`;

      if (!commercialRoutes.has(route)) {
        res.status(404).json({
          error: {
            code: "ROUTE_NOT_FOUND",
            message: "Rota não encontrada.",
          },
        });

        return;
      }

      next();
    });

    app.use(paymentDiagnostics);
    app.use(validateCommercialRequest);
    app.use(options.paymentMiddleware);

    app.use("/agenda", agendaRouter);
    app.use("/bilheteria", ticketingRouter);
    app.use("/mobilidade", mobilityRouter);
  }

  app.use((_req, res) => {
    res.status(404).json({
      error: {
        code: "ROUTE_NOT_FOUND",
        message: "Rota não encontrada.",
      },
    });
  });

  return app;
}

export const app = createApp();
