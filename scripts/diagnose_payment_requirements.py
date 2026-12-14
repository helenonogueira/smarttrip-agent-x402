"""Compare original and validated x402 payment requirements."""

import base64
import json

import httpx

from buyer.services.payment_validator import (
    PaymentPolicy,
    validate_payment_requirements,
)
from buyer.services.strict_json import decode_json_object

from scripts.execute_first_payment import (
    EXPECTED_SELLER,
    PAYMENT_UNITS,
    SELLER_URL,
    SERVICE_PATH,
)


def compare_fields(
    original: dict,
    validated: dict,
) -> int:
    differences = 0

    for key in sorted(set(original) | set(validated)):
        if key not in original:
            print(f"[ADDED] {key}: {validated[key]!r}")
            differences += 1

        elif key not in validated:
            print(f"[REMOVED] {key}: {original[key]!r}")
            differences += 1

        elif original[key] != validated[key]:
            print(f"[CHANGED] {key}")
            print(f"  Original:  {original[key]!r}")
            print(f"  Validated: {validated[key]!r}")
            differences += 1

        else:
            print(f"[MATCH] {key}")

    return differences


def main() -> None:
    requested_url = f"{SELLER_URL}{SERVICE_PATH}"

    policy = PaymentPolicy(
        seller_base_url=SELLER_URL,
        seller_address=EXPECTED_SELLER,
    )

    response = httpx.get(
        requested_url,
        headers={"Accept": "application/json"},
        timeout=30.0,
        follow_redirects=False,
        trust_env=False,
    )

    print("=" * 64)
    print("SMARTTRIP - X402 REQUIREMENTS DIAGNOSTICS")
    print("=" * 64)

    print("HTTP status:", response.status_code)

    if response.status_code != 402:
        raise RuntimeError("Expected HTTP 402.")

    headers = response.headers.get_list("PAYMENT-REQUIRED")

    if len(headers) != 1:
        raise RuntimeError("Invalid PAYMENT-REQUIRED headers.")

    if len(headers[0]) > 65_536:
        raise RuntimeError("Payment requirements too large.")

    decoded = base64.b64decode(
        headers[0],
        validate=True,
    ).decode("utf-8")

    original = decode_json_object(decoded)

    validated = validate_payment_requirements(
        original,
        policy=policy,
        requested_url=requested_url,
        available_budget_units=PAYMENT_UNITS,
    )

    reconstructed = validated.model_dump(
        mode="json",
        by_alias=True,
        exclude_none=True,
    )

    print()
    print("[1] ORIGINAL SELLER REQUIREMENTS")
    print("-" * 64)
    print(json.dumps(original, indent=2, ensure_ascii=False))

    print()
    print("[2] VALIDATED BUYER REQUIREMENTS")
    print("-" * 64)
    print(
        json.dumps(
            reconstructed,
            indent=2,
            ensure_ascii=False,
        )
    )

    print()
    print("[3] RESOURCE COMPARISON")
    print("-" * 64)

    resource_differences = compare_fields(
        original["resource"],
        reconstructed["resource"],
    )

    print()
    print("[4] PAYMENT REQUIREMENTS COMPARISON")
    print("-" * 64)

    payment_differences = compare_fields(
        original["accepts"][0],
        reconstructed["accepts"][0],
    )

    print()
    print("[5] DIAGNOSTIC SUMMARY")
    print("-" * 64)

    print("Resource differences:", resource_differences)
    print("Payment requirement differences:", payment_differences)
    print("Payment policy validation: PASS")
    print("KMS signatures generated: 0")
    print("Payment requests submitted: 0")
    print("Database modified: NO")

    print("=" * 64)


if __name__ == "__main__":
    main()
