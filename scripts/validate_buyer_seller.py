
"""Validate real Buyer-Seller communication without executing payments."""

import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from x402.mechanisms.evm.types import TypedDataDomain, TypedDataField

from buyer.services.payment_validator import (
    InsufficientBudgetError,
    PaymentPolicy,
)
from buyer.services.x402_client import TaskBudget, X402HttpClient
from tempfile import TemporaryDirectory

from buyer.services.payment_trace import PaymentTraceStore


class DisabledSigner:
    """Fail immediately if any payment signature is requested."""

    def __init__(self) -> None:
        self.signature_attempts = 0

    @property
    def address(self) -> str:
        return "0x1111111111111111111111111111111111111111"

    def sign_typed_data(
        self,
        domain: TypedDataDomain,
        types: dict[str, list[TypedDataField]],
        primary_type: str,
        message: dict[str, Any],
    ) -> bytes:
        self.signature_attempts += 1

        raise RuntimeError(
            "SECURITY FAILURE: Signing must not occur in this test."
        )


def main() -> None:
    root = Path(__file__).resolve().parents[1]

    load_dotenv(root / ".env")

    seller_url = os.environ["SELLER_BASE_URL"].rstrip("/")
    seller_address = os.environ["SELLER_WALLET_ADDRESS"]

    if seller_url != "http://localhost:3001":
        raise RuntimeError(
            "This integration test requires the local Seller."
        )

    policy = PaymentPolicy(
        seller_base_url=seller_url,
        seller_address=seller_address,
    )

    budget = TaskBudget(0)
    signer = DisabledSigner()

    temporary_directory = TemporaryDirectory()

    trace_store = PaymentTraceStore(
        Path(temporary_directory.name)
        / "payment_traces.sqlite3"
    )

    client = X402HttpClient(
        policy=policy,
        signer=signer,
        budget=budget,
        trace_store=trace_store,
    )

    free_paths = [
        "/health",
        "/atracoes",
        "/ofertas",
    ]

    paid_paths = [
        (
            "/agenda/cotacoes"
            "?attractionId=passeio-de-barco"
            "&startDate=2026-12-20"
            "&endDate=2026-12-21"
        ),
        (
            "/bilheteria/cotacoes"
            "?attractionId=passeio-de-barco"
            "&date=2026-12-20"
            "&groupSize=4"
        ),
        (
            "/mobilidade/tempo-de-trajeto"
            "?originId=mercado-modelo"
            "&destinationId=passeio-de-barco"
            "&departureTime=14:00"
            "&transportMode=car"
        ),
    ]

    free_success = 0
    blocked_payments = 0

    print("=" * 64)
    print("SMARTTRIP - BUYER SELLER INTEGRATION VALIDATION")
    print("=" * 64)
    print(f"Seller: {seller_url}")
    print("Network: Base Sepolia Testnet")
    print("Task budget: 0.00 USDC")
    print("Signing provider: DISABLED")
    print()

    try:
        print("[1] FREE SERVICES")
        print("-" * 64)

        for path in free_paths:
            result = client.get(f"{seller_url}{path}")

            if result.paid_units != 0:
                raise RuntimeError("Unexpected paid consultation.")

            if result.transaction is not None:
                raise RuntimeError("Unexpected payment transaction.")

            free_success += 1

            print(f"GET {path}")
            print("  HTTP result: SUCCESS")
            print("  Payment required: NO")
            print("  Cost: 0.00 USDC")
            print("  Validation: PASS")

        print()
        print("[2] PAID SERVICES WITH ZERO BUDGET")
        print("-" * 64)

        for path in paid_paths:
            endpoint = path.split("?", 1)[0]

            print(f"GET {endpoint}")

            try:
                client.get(f"{seller_url}{path}")

            except InsufficientBudgetError:
                blocked_payments += 1

                print("  HTTP 402 requirements: VALID")
                print("  Payment authorization: BLOCKED")
                print("  Reason: Insufficient task budget")
                print("  Signature generated: NO")
                print("  Validation: PASS")

            else:
                raise RuntimeError(
                    "SECURITY FAILURE: Payment was not blocked."
                )

        if signer.signature_attempts != 0:
            raise RuntimeError("Unexpected signing attempt.")

        if budget.confirmed_units != 0:
            raise RuntimeError("Unexpected confirmed spending.")

        if budget.pending_units != 0:
            raise RuntimeError("Unexpected pending spending.")

        if budget.available_units != 0:
            raise RuntimeError("Unexpected available budget.")

        print()
        print("=" * 64)
        if trace_store.list_unresolved():
            raise RuntimeError(
                "Unexpected unresolved payment authorization."
            )
        print("INTEGRATION SUMMARY")
        print("Unresolved payment authorizations: 0")
        print("=" * 64)
        print(f"Free services validated: {free_success}/3")
        print(f"Paid services blocked: {blocked_payments}/3")
        print(f"Signature attempts: {signer.signature_attempts}")
        print("AWS KMS calls: 0")
        print("Confirmed spending: 0.00 USDC")
        print("Pending spending: 0.00 USDC")
        print("Blockchain transactions submitted: 0")
        print("Validation result: SUCCESS")
        print("=" * 64)

    finally:
        try:
            client.close()
        finally:
            temporary_directory.cleanup()


if __name__ == "__main__":
    main()
