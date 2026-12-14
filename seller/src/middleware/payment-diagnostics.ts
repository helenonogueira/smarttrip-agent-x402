import { randomUUID } from "node:crypto";
import type { RequestHandler } from "express";

export const paymentDiagnostics: RequestHandler = (req, res, next) => {
  const requestId = randomUUID();
  const startedAt = Date.now();

  const hasPaymentSignature = typeof req.headers["payment-signature"] === "string";

  console.info(
    JSON.stringify({
      event: "payment_request_received",
      requestId,
      method: req.method,
      path: req.path,
      hasPaymentSignature,
    }),
  );

  res.once("finish", () => {
    console.info(
      JSON.stringify({
        event: "payment_request_completed",
        requestId,
        method: req.method,
        path: req.path,
        statusCode: res.statusCode,
        hasPaymentSignature,
        hasPaymentRequired: res.hasHeader("PAYMENT-REQUIRED"),
        hasPaymentResponse: res.hasHeader("PAYMENT-RESPONSE"),
        durationMs: Date.now() - startedAt,
      }),
    );
  });

  res.once("close", () => {
    if (!res.writableFinished) {
      console.warn(
        JSON.stringify({
          event: "payment_request_interrupted",
          requestId,
          method: req.method,
          path: req.path,
          durationMs: Date.now() - startedAt,
        }),
      );
    }
  });

  next();
};
