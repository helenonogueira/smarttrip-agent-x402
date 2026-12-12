import { z } from "zod";

const attractionIdSchema = z
  .string()
  .min(1)
  .max(100)
  .regex(/^[a-z0-9-]+$/);

const dateSchema = z.iso.date();

const timeSchema = z.string().regex(/^([01]\d|2[0-3]):[0-5]\d$/);

export const agendaQuerySchema = z
  .object({
    attractionId: attractionIdSchema,
    startDate: dateSchema,
    endDate: dateSchema,
  })
  .strict()
  .refine((data) => data.startDate <= data.endDate, {
    message: "A data inicial deve ser anterior ou igual à data final.",
    path: ["endDate"],
  });

export const ticketingQuerySchema = z
  .object({
    attractionId: attractionIdSchema,
    date: dateSchema,
    groupSize: z
      .string()
      .regex(/^[1-9]\d*$/)
      .transform(Number)
      .pipe(z.number().int().min(1).max(100)),
  })
  .strict();

export const mobilityQuerySchema = z
  .object({
    originId: attractionIdSchema,
    destinationId: attractionIdSchema,
    departureTime: timeSchema,
    transportMode: z.enum(["walking", "car", "public-transport"]),
  })
  .strict()
  .refine((data) => data.originId !== data.destinationId, {
    message: "A origem e o destino devem ser diferentes.",
    path: ["destinationId"],
  });

export type AgendaQuery = z.infer<typeof agendaQuerySchema>;

export type TicketingQuery = z.infer<typeof ticketingQuerySchema>;

export type MobilityQuery = z.infer<typeof mobilityQuerySchema>;
