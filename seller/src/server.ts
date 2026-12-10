
import { app } from "./app.js";
import { env } from "./config/env.js";

const server = app.listen(
  env.SELLER_PORT,
  env.SELLER_HOST,
  () => {
    console.info("SmartTrip Seller API started");

    console.info(
      `Server: http://${env.SELLER_HOST}:${env.SELLER_PORT}`,
    );

    console.info(`Environment: ${env.APP_ENV}`);
  },
);

function shutdown(signal: string): void {
  console.info(`Received ${signal}. Shutting down server.`);

  server.close((error) => {
    if (error) {
      console.error("Error shutting down server:", error.message);
      process.exit(1);
    }

    console.info("Server stopped successfully.");
    process.exit(0);
  });
}

process.on("SIGINT", () => shutdown("SIGINT"));
process.on("SIGTERM", () => shutdown("SIGTERM"));
