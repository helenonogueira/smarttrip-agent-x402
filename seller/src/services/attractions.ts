import { attractions } from "../data/attractions.js";

import type { Attraction, AttractionCategory } from "../models/travel.js";

export interface AttractionFilters {
  category?: AttractionCategory;
  freeAdmission?: boolean;
}

export function listAttractions(filters: AttractionFilters = {}): Attraction[] {
  return attractions.filter((attraction) => {
    if (filters.category !== undefined && attraction.category !== filters.category) {
      return false;
    }

    if (filters.freeAdmission !== undefined && attraction.freeAdmission !== filters.freeAdmission) {
      return false;
    }

    return true;
  });
}

export function getAttractionById(id: string): Attraction | undefined {
  return attractions.find((attraction) => attraction.id === id);
}
