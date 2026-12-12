import { Router } from "express";

import { listOffers, getOfferById } from "../services/offers.js";

export function createOffersRouter(paymentEnabled = false) {
  const router = Router();

  const paymentMetadata = {
    simulated: true,
    consultationPriceUsdc: "0.000000",
    paymentProtocol: "x402",
    paymentProtocolVersion: 2,
    paymentStatus: paymentEnabled ? "integrated" : "not-integrated",
    network: "eip155:84532",
  };

  router.get("/", (_req, res) => {
    const data = listOffers();

    res.status(200).json({
      data,
      metadata: {
        total: data.length,
        ...paymentMetadata,
      },
    });
  });

  router.get("/:id", (req, res) => {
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
      metadata: paymentMetadata,
    });
  });

  return router;
}
