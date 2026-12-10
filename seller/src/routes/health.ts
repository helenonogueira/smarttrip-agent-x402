
import { Router } from "express";
import { env } from "../config/env.js";

export const healthRouter = Router();

healthRouter.get("/", (_req, res) => {
  res.status(200).json({
    status: "ok",
    service: "smarttrip-seller",
    environment: env.APP_ENV,
    timestamp: new Date().toISOString(),
  });
});
