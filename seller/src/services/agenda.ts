import { agendaSessions } from "../data/agenda.js";

import type { AgendaQuery } from "../schemas/travel.js";
import type { AgendaSession } from "../models/travel.js";

export function getAgendaQuotes(query: AgendaQuery): AgendaSession[] {
  return agendaSessions
    .filter(
      (session) =>
        session.attractionId === query.attractionId &&
        session.date >= query.startDate &&
        session.date <= query.endDate,
    )
    .sort((first, second) => {
      const firstDateTime = `${first.date}T${first.startTime}`;

      const secondDateTime = `${second.date}T${second.startTime}`;

      return firstDateTime.localeCompare(secondDateTime);
    });
}
