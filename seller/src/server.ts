import { createApp } from "./app.js";
import { env } from "./config/env.js";

import { createPaymentMiddleware } from "./middleware/payment.js";

const paymentMiddleware = createPaymentMiddleware();

const app = createApp({
  paymentMiddleware,
});

const server = app.listen(env.SELLER_PORT, env.SELLER_HOST, () => {
  console.log(`SmartTrip Seller running at http://${env.SELLER_HOST}:${env.SELLER_PORT}`);

  console.log("x402 payment middleware configured.");
});

function shutdown(signal: string) {
  console.log(`Received ${signal}. Shutting down...`);

  server.close((error) => {
    if (error) {
      console.error("Error during server shutdown.");
      process.exit(1);
    }

    process.exit(0);
  });
}

process.on("SIGINT", () => shutdown("SIGINT"));
process.on("SIGTERM", () => shutdown("SIGTERM"));
