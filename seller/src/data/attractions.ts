import type { Attraction } from "../models/travel.js";

export const attractions: Attraction[] = [
  {
    id: "mercado-modelo",
    name: "Mercado Modelo",
    description: "Centro de comércio de artesanato e cultura baiana.",
    category: "culture",
    city: "Salvador",
    state: "BA",
    neighborhood: "Comércio",
    freeAdmission: true,
  },
  {
    id: "pelourinho",
    name: "Pelourinho",
    description: "Centro histórico com arquitetura colonial e atividades culturais.",
    category: "history",
    city: "Salvador",
    state: "BA",
    neighborhood: "Centro Histórico",
    freeAdmission: true,
  },
  {
    id: "farol-da-barra",
    name: "Farol da Barra",
    description: "Atração histórica com visitação e atividades culturais.",
    category: "museum",
    city: "Salvador",
    state: "BA",
    neighborhood: "Barra",
    freeAdmission: false,
  },
  {
    id: "passeio-de-barco",
    name: "Passeio de barco",
    description: "Passeio turístico simulado pela Baía de Todos os Santos.",
    category: "boat-tour",
    city: "Salvador",
    state: "BA",
    neighborhood: "Comércio",
    freeAdmission: false,
  },
];
