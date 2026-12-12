import { ticketingSessions } from "../data/ticketing.js";

import type { TicketingSession } from "../models/travel.js";
import type { TicketingQuery } from "../schemas/travel.js";

export interface TicketingQuote extends TicketingSession {
  groupSize: number;
  totalPriceCents: number;
}

export function getTicketingQuotes(query: TicketingQuery): TicketingQuote[] {
  return ticketingSessions
    .filter(
      (session) =>
        session.attractionId === query.attractionId &&
        session.date === query.date &&
        session.availableSeats >= query.groupSize,
    )
    .map((session) => ({
      ...session,
      groupSize: query.groupSize,
      totalPriceCents: session.finalPriceCents * query.groupSize,
    }))
    .sort((first, second) => first.startTime.localeCompare(second.startTime));
}
