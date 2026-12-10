
import dotenv from "dotenv";
import { fileURLToPath } from "node:url";
import { z } from "zod";

dotenv.config({
  path: fileURLToPath(new URL("../../../.env", import.meta.url)),
  quiet: true,
});

const envSchema = z.object({
  APP_NAME: z.string().default("smarttrip-agent"),

  APP_ENV: z
    .enum(["development", "test", "production"])
    .default("development"),

  SELLER_HOST: z.string().default("127.0.0.1"),

  SELLER_PORT: z.coerce
    .number()
    .int()
    .min(1)
    .max(65535)
    .default(3001),

  FRONTEND_URL: z.url().default("http://localhost:5173"),

  LOG_LEVEL: z
    .enum(["DEBUG", "INFO", "WARN", "ERROR"])
    .default("INFO"),
});

const result = envSchema.safeParse(process.env);

if (!result.success) {
  console.error(
    "Invalid environment configuration:",
    result.error.issues.map((issue) => ({
      field: issue.path.join("."),
      message: issue.message,
    })),
  );

  throw new Error("Invalid environment configuration");
}

export const env = result.data;
