import { Router } from "express";

import { agendaQuerySchema } from "../schemas/travel.js";
import { getAgendaQuotes } from "../services/agenda.js";
import { getAttractionById } from "../services/attractions.js";

export const agendaRouter = Router();

agendaRouter.get("/cotacoes", (req, res) => {
  const result = agendaQuerySchema.safeParse(req.query);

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

  const data = getAgendaQuotes(result.data);

  res.status(200).json({
    data,
    metadata: {
      provider: "agenda",
      total: data.length,
      simulated: true,
      currency: "BRL",
      priceType: "estimated",
      availabilityGuaranteed: false,
    },
  });
});
