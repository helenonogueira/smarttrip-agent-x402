import type { RequestHandler } from "express";

import { agendaQuerySchema, ticketingQuerySchema, mobilityQuerySchema } from "../schemas/travel.js";

import { getAttractionById } from "../services/attractions.js";

export const validateCommercialRequest: RequestHandler = (req, res, next) => {
  const schema =
    req.path === "/agenda/cotacoes"
      ? agendaQuerySchema
      : req.path === "/bilheteria/cotacoes"
        ? ticketingQuerySchema
        : req.path === "/mobilidade/tempo-de-trajeto"
          ? mobilityQuerySchema
          : undefined;

  if (!schema) {
    res.status(404).json({
      error: {
        code: "ROUTE_NOT_FOUND",
        message: "Rota não encontrada.",
      },
    });

    return;
  }

  const result = schema.safeParse(req.query);

  if (!result.success) {
    res.status(400).json({
      error: {
        code: "INVALID_QUERY",
        message: "Parâmetros de consulta inválidos.",
        details: result.error.issues.map((issue) => ({
          field: issue.path.join("."),
          message: issue.message,
        })),
      },
    });

    return;
  }

  const data = result.data;

  const attractionIds =
    "attractionId" in data ? [data.attractionId] : [data.originId, data.destinationId];

  const hasUnknownAttraction = attractionIds.some((id) => !getAttractionById(id));

  if (hasUnknownAttraction) {
    res.status(404).json({
      error: {
        code: "ATTRACTION_NOT_FOUND",
        message: "Atração não encontrada.",
      },
    });

    return;
  }

  next();
};
