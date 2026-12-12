import { Router } from "express";

import { mobilityQuerySchema } from "../schemas/travel.js";
import { getMobilityQuotes } from "../services/mobility.js";
import { getAttractionById } from "../services/attractions.js";

export const mobilityRouter = Router();

mobilityRouter.get("/tempo-de-trajeto", (req, res) => {
  const result = mobilityQuerySchema.safeParse(req.query);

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

  const origin = getAttractionById(result.data.originId);

  const destination = getAttractionById(result.data.destinationId);

  if (!origin || !destination) {
    res.status(404).json({
      error: {
        code: "ATTRACTION_NOT_FOUND",
        message: "Origem ou destino não encontrado.",
      },
    });

    return;
  }

  const data = getMobilityQuotes(result.data);

  res.status(200).json({
    data,
    metadata: {
      provider: "mobility",
      total: data.length,
      simulated: true,
      durationUnit: "minutes",
      timezone: "America/Bahia",
      estimateGuaranteed: false,
    },
  });
});
