import { providerOffers } from "../data/offers.js";
import type { ProviderOffer } from "../models/travel.js";

export interface PublicOffer extends ProviderOffer {
  priceUsdc: string;
}

function toPublicOffer(offer: ProviderOffer): PublicOffer {
  return {
    ...offer,
    priceUsdc: (offer.priceUsdcUnits / 1_000_000).toFixed(6),
  };
}

export function listOffers(): PublicOffer[] {
  return providerOffers.map(toPublicOffer);
}

export function getOfferById(id: string): PublicOffer | undefined {
  const offer = providerOffers.find((item) => item.id === id);

  if (!offer) {
    return undefined;
  }

  return toPublicOffer(offer);
}
