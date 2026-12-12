import { z } from "zod";
import "./env.js";

const x402ConfigSchema = z.object({
  X402_VERSION: z.literal("2"),
  X402_NETWORK: z.literal("eip155:84532"),
  X402_FACILITATOR_URL: z.literal("https://x402.org/facilitator"),
  SELLER_WALLET_ADDRESS: z
    .string()
    .regex(/^0x[a-fA-F0-9]{40}$/)
    .refine((address) => !/^0x0{40}$/.test(address), "Seller wallet cannot be the zero address."),
});

export function getX402Config() {
  const result = x402ConfigSchema.safeParse(process.env);

  if (!result.success) {
    const fields = result.error.issues.map((issue) => issue.path.join(".")).join(", ");

    throw new Error(`Invalid x402 configuration: ${fields}`);
  }

  return result.data;
}
