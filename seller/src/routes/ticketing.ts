import { Router } from "express";

import { ticketingQuerySchema } from "../schemas/travel.js";
import { getTicketingQuotes } from "../services/ticketing.js";
import { getAttractionById } from "../services/attractions.js";

export const ticketingRouter = Router();

ticketingRouter.get("/cotacoes", (req, res) => {
  const result = ticketingQuerySchema.safeParse(req.query);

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

  if (!getAttractionById(result.data.attractionId)) {
    res.status(404).json({
      error: {
        code: "ATTRACTION_NOT_FOUND",
        message: "Atração não encontrada.",
      },
    });

    return;
  }

  const data = getTicketingQuotes(result.data);

  res.status(200).json({
    data,
    metadata: {
      provider: "ticketing",
      total: data.length,
      simulated: true,
      currency: "BRL",
      priceType: "final",
      groupSize: result.data.groupSize,
      reservationCreated: false,
    },
  });
});
