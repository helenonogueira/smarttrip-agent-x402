"""Remote consultation client for the isolated payment Lambda."""

import json
import re
from typing import Any

from buyer.services.payment_validator import InsufficientBudgetError
from buyer.services.x402_client import (
    ConsultationResult,
    UnresolvedPaymentError,
)


class LambdaConsultationClient:
    """Invoke the trusted financial service without automatic retries."""

    def __init__(
        self,
        *,
        client: Any,
        function_name: str,
        task_id: str,
        user_id: str,
    ) -> None:
        if not all(value.strip() for value in (function_name, task_id, user_id)):
            raise ValueError("Incomplete consultation configuration.")

        self._client = client
        self._function_name = function_name
        self._task_id = task_id
        self._user_id = user_id
        self._blocked = False

    @property
    def blocked(self) -> bool:
        """Indicate an uncertain remote execution."""

        return self._blocked

    def get(self, url: str) -> ConsultationResult:
        """Retrieve Seller data through the payment service."""

        if self._blocked:
            raise UnresolvedPaymentError("Remote consultation execution is blocked.")

        try:
            response = self._client.invoke(
                FunctionName=self._function_name,
                InvocationType="RequestResponse",
                Payload=json.dumps(
                    {
                        "task_id": self._task_id,
                        "user_id": self._user_id,
                        "url": url,
                    }
                ).encode("utf-8"),
            )

            payload = response["Payload"]

            try:
                raw = payload.read()
            finally:
                payload.close()

            if response.get("StatusCode") != 200 or response.get("FunctionError"):
                raise ValueError("Payment service invocation failed.")

            body = json.loads(raw)

            if not isinstance(body, dict):
                raise ValueError("Invalid consultation response.")

            if body == {
                "status": "error",
                "code": "INSUFFICIENT_BUDGET",
            }:
                raise InsufficientBudgetError("Insufficient task budget.")

            if body.get("status") != "ok":
                raise ValueError("Consultation failed.")

            result = body["result"]

            if not isinstance(result, dict):
                raise ValueError("Invalid consultation result.")

            data = result["data"]
            paid_units = result["paid_units"]
            transaction = result["transaction"]

            if (
                not isinstance(data, dict)
                or type(paid_units) is not int
                or paid_units not in (0, 10_000, 20_000, 30_000)
            ):
                raise ValueError("Invalid consultation metadata.")

            if paid_units == 0:
                if transaction is not None:
                    raise ValueError("Unexpected free transaction.")
            elif (
                not isinstance(transaction, str)
                or re.fullmatch(r"0x[0-9a-fA-F]{64}", transaction) is None
                or int(transaction, 16) == 0
            ):
                raise ValueError("Invalid transaction hash.")

            return ConsultationResult(
                data=data,
                paid_units=paid_units,
                transaction=transaction,
            )

        except InsufficientBudgetError:
            raise

        except Exception:
            self._blocked = True

            raise UnresolvedPaymentError(
                "Remote consultation outcome requires verification."
            ) from None
