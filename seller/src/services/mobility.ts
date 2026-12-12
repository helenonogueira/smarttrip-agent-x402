import { mobilityEstimates } from "../data/mobility.js";

import type { MobilityEstimate } from "../models/travel.js";
import type { MobilityQuery } from "../schemas/travel.js";

export interface MobilityQuote extends MobilityEstimate {
  departureTime: string;
  estimatedArrivalTime: string;
  arrivalDayOffset: number;
}

function calculateArrivalTime(
  departureTime: string,
  durationMinutes: number,
): {
  time: string;
  dayOffset: number;
} {
  const hours = Number(departureTime.slice(0, 2));
  const minutes = Number(departureTime.slice(3, 5));

  const totalMinutes = hours * 60 + minutes + durationMinutes;

  const dayOffset = Math.floor(totalMinutes / 1440);

  const minutesOfDay = totalMinutes % 1440;

  const arrivalHours = Math.floor(minutesOfDay / 60);

  const arrivalMinutes = minutesOfDay % 60;

  const time =
    `${String(arrivalHours).padStart(2, "0")}:` + `${String(arrivalMinutes).padStart(2, "0")}`;

  return {
    time,
    dayOffset,
  };
}

export function getMobilityQuotes(query: MobilityQuery): MobilityQuote[] {
  return mobilityEstimates
    .filter(
      (estimate) =>
        estimate.originId === query.originId &&
        estimate.destinationId === query.destinationId &&
        estimate.transportMode === query.transportMode &&
        query.departureTime >= estimate.departureWindowStart &&
        query.departureTime < estimate.departureWindowEnd,
    )
    .map((estimate) => {
      const arrival = calculateArrivalTime(query.departureTime, estimate.estimatedDurationMinutes);

      return {
        ...estimate,
        departureTime: query.departureTime,
        estimatedArrivalTime: arrival.time,
        arrivalDayOffset: arrival.dayOffset,
      };
    });
}
