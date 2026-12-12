import { Router } from "express";

import { getOfferById, listOffers } from "../services/offers.js";

export const offersRouter = Router();

offersRouter.get("/", (_req, res) => {
  const data = listOffers();

  res.status(200).json({
    data,
    metadata: {
      total: data.length,
      simulated: true,
      consultationPriceUsdc: "0.000000",
      paymentProtocol: "x402",
      paymentProtocolVersion: 2,
      paymentStatus: "not-integrated",
      network: "eip155:84532",
    },
  });
});

offersRouter.get("/:id", (req, res) => {
  const offer = getOfferById(req.params.id);

  if (!offer) {
    res.status(404).json({
      error: {
        code: "OFFER_NOT_FOUND",
        message: "Oferta não encontrada.",
      },
    });

    return;
  }

  res.status(200).json({
    data: offer,
    metadata: {
      simulated: true,
      consultationPriceUsdc: "0.000000",
      paymentProtocol: "x402",
      paymentProtocolVersion: 2,
      paymentStatus: "not-integrated",
    },
  });
});
