export type AttractionCategory = "culture" | "history" | "museum" | "boat-tour";

export type TransportMode = "walking" | "car" | "public-transport";

export type ProviderId = "agenda" | "ticketing" | "mobility";

export interface Attraction {
  id: string;
  name: string;
  description: string;
  category: AttractionCategory;
  city: string;
  state: string;
  neighborhood: string;
  freeAdmission: boolean;
}

export interface AgendaSession {
  id: string;
  attractionId: string;
  date: string;
  startTime: string;
  durationMinutes: number;
  estimatedPriceCents: number;
  updatedAt: string;
}

export interface TicketingSession {
  id: string;
  attractionId: string;
  date: string;
  startTime: string;
  durationMinutes: number;
  finalPriceCents: number;
  availableSeats: number;
  updatedAt: string;
}

export interface MobilityEstimate {
  id: string;
  originId: string;
  destinationId: string;
  transportMode: TransportMode;
  departureWindowStart: string;
  departureWindowEnd: string;
  estimatedDurationMinutes: number;
  updatedAt: string;
}

export interface ProviderOffer {
  id: ProviderId;
  name: string;
  description: string;
  endpoint: string;
  method: "GET";
  priceUsdcUnits: number;
  currency: "USDC";
  network: "eip155:84532";
  coverage: string;
  updateFrequency: string;
  bestFor: string[];
}
