import { paymentMiddleware, x402ResourceServer } from "@x402/express";

import { HTTPFacilitatorClient } from "@x402/core/server";

import { ExactEvmScheme } from "@x402/evm/exact/server";

import { getX402Config } from "../config/x402.js";
import { providerOffers } from "../data/offers.js";

export function createPaymentMiddleware() {
  const config = getX402Config();

  const facilitator = new HTTPFacilitatorClient({
    url: config.X402_FACILITATOR_URL,
  });

  const resourceServer = new x402ResourceServer(facilitator).register(
    config.X402_NETWORK,
    new ExactEvmScheme(),
  );

  const routes = Object.fromEntries(
    providerOffers.map((offer) => [
      `${offer.method} ${offer.endpoint}`,
      {
        accepts: [
          {
            scheme: "exact",
            network: config.X402_NETWORK,
            payTo: config.SELLER_WALLET_ADDRESS,
            price: `$${(offer.priceUsdcUnits / 1_000_000).toFixed(6)}`,
          },
        ],
        description: offer.description,
        mimeType: "application/json",
      },
    ]),
  );

  return paymentMiddleware(routes, resourceServer);
}
