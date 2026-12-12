import { Router } from "express";
import { z } from "zod";

import { getAttractionById, listAttractions } from "../services/attractions.js";

export const attractionsRouter = Router();

const filtersSchema = z
  .object({
    category: z.enum(["culture", "history", "museum", "boat-tour"]).optional(),

    freeAdmission: z
      .enum(["true", "false"])
      .transform((value) => value === "true")
      .optional(),
  })
  .strict();

attractionsRouter.get("/", (req, res) => {
  const result = filtersSchema.safeParse(req.query);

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

  const data = listAttractions(result.data);

  res.status(200).json({
    data,
    metadata: {
      total: data.length,
      simulated: true,
      consultationPriceUsdc: "0.000000",
    },
  });
});

attractionsRouter.get("/:id", (req, res) => {
  const attraction = getAttractionById(req.params.id);

  if (!attraction) {
    res.status(404).json({
      error: {
        code: "ATTRACTION_NOT_FOUND",
        message: "Atração não encontrada.",
      },
    });

    return;
  }

  res.status(200).json({
    data: attraction,
    metadata: {
      simulated: true,
      consultationPriceUsdc: "0.000000",
    },
  });
});
