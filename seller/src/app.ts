import express from "express";
import cors from "cors";
import helmet from "helmet";

import { env } from "./config/env.js";

import { healthRouter } from "./routes/health.js";
import { attractionsRouter } from "./routes/attractions.js";
import { offersRouter } from "./routes/offers.js";

export function createApp() {
  const app = express();

  app.disable("x-powered-by");

  app.use(helmet());

  app.use(
    cors({
      origin: env.FRONTEND_URL,
      methods: ["GET", "POST", "OPTIONS"],
      allowedHeaders: ["Content-Type", "Authorization"],
    }),
  );

  app.use(express.json({ limit: "100kb" }));

  app.use("/health", healthRouter);
  app.use("/atracoes", attractionsRouter);
  app.use("/ofertas", offersRouter);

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
