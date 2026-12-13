"""Validate untrusted x402 requirements before payment signing."""

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from eth_utils.address import is_address
from x402.schemas.payments import PaymentRequired

X402_VERSION = 2
ALLOWED_SCHEME = "exact"
ALLOWED_NETWORK = "eip155:84532"
USDC_ADDRESS = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"
MAX_TIMEOUT_SECONDS = 300

SERVICE_PRICES: dict[str, int] = {
    "/agenda/cotacoes": 10_000,
    "/bilheteria/cotacoes": 30_000,
    "/mobilidade/tempo-de-trajeto": 20_000,
}


class PaymentValidationError(ValueError):
    """Raised when payment requirements violate the Buyer policy."""


class InsufficientBudgetError(PaymentValidationError):
    """Raised when a payment exceeds the available task budget."""


@dataclass(frozen=True)
class PaymentPolicy:
    """Trusted payment configuration supplied by the backend."""

    seller_base_url: str
    seller_address: str

    def __post_init__(self) -> None:
        if not is_address(self.seller_address) or int(self.seller_address, 16) == 0:
            raise PaymentValidationError("Invalid trusted Seller address.")

        parsed = urlsplit(self.seller_base_url)

        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
        ):
            raise PaymentValidationError("Invalid trusted Seller URL.")

        if parsed.scheme == "http" and parsed.hostname not in (
            "localhost",
            "127.0.0.1",
            "::1",
        ):
            raise PaymentValidationError("HTTPS is required outside localhost.")


def validate_payment_requirements(
    raw: dict[str, Any],
    *,
    policy: PaymentPolicy,
    requested_url: str,
    available_budget_units: int,
) -> PaymentRequired:
    """Validate a raw x402 V2 response before creating a payment payload."""

    if type(available_budget_units) is not int or available_budget_units < 0:
        raise PaymentValidationError("Invalid available budget.")

    if type(raw.get("x402Version")) is not int or (raw["x402Version"] != X402_VERSION):
        raise PaymentValidationError("Unsupported x402 version.")

    requested = urlsplit(requested_url)
    trusted = urlsplit(policy.seller_base_url)

    if (
        requested.scheme != trusted.scheme
        or requested.netloc != trusted.netloc
        or requested.fragment
        or requested.username is not None
        or requested.password is not None
    ):
        raise PaymentValidationError("Untrusted resource origin.")

    expected_amount = SERVICE_PRICES.get(requested.path)

    if expected_amount is None:
        raise PaymentValidationError("Resource is not an approved paid service.")

    resource = raw.get("resource")

    if not isinstance(resource, dict):
        raise PaymentValidationError("Missing payment resource.")

    if resource.get("url") != requested_url:
        raise PaymentValidationError("Payment resource does not match request.")

    if resource.get("mimeType") != "application/json":
        raise PaymentValidationError("Unsupported resource MIME type.")

    extensions = raw.get("extensions")

    if extensions is not None and extensions != {}:
        raise PaymentValidationError("Unsupported payment extensions.")

    accepts = raw.get("accepts")

    if not isinstance(accepts, list) or len(accepts) != 1:
        raise PaymentValidationError("Exactly one payment requirement is expected.")

    requirement = accepts[0]

    if not isinstance(requirement, dict):
        raise PaymentValidationError("Invalid payment requirement.")

    if requirement.get("scheme") != ALLOWED_SCHEME:
        raise PaymentValidationError("Unsupported payment scheme.")

    if requirement.get("network") != ALLOWED_NETWORK:
        raise PaymentValidationError("Unsupported payment network.")

    asset = requirement.get("asset")

    if (
        not isinstance(asset, str)
        or not is_address(asset)
        or asset.lower() != USDC_ADDRESS.lower()
    ):
        raise PaymentValidationError("Untrusted payment asset.")

    pay_to = requirement.get("payTo")

    if (
        not isinstance(pay_to, str)
        or not is_address(pay_to)
        or pay_to.lower() != policy.seller_address.lower()
    ):
        raise PaymentValidationError("Untrusted payment recipient.")

    amount = requirement.get("amount")

    if not isinstance(amount, str) or re.fullmatch(r"[1-9][0-9]{0,77}", amount) is None:
        raise PaymentValidationError("Invalid payment amount.")

    if amount != str(expected_amount):
        raise PaymentValidationError("Payment amount does not match service price.")

    timeout = requirement.get("maxTimeoutSeconds")

    if type(timeout) is not int or not 1 <= timeout <= MAX_TIMEOUT_SECONDS:
        raise PaymentValidationError("Invalid payment timeout.")

    extra = requirement.get("extra")

    if not isinstance(extra, dict):
        raise PaymentValidationError("Missing EIP-712 metadata.")

    if extra.get("name") != "USDC" or extra.get("version") != "2":
        raise PaymentValidationError("Invalid EIP-712 domain metadata.")

    if extra.get("assetTransferMethod", "eip3009") != "eip3009":
        raise PaymentValidationError("Unsupported asset transfer method.")

    allowed_extra_fields = {"name", "version", "assetTransferMethod"}

    if set(extra) - allowed_extra_fields:
        raise PaymentValidationError("Unsupported payment metadata.")

    if expected_amount > available_budget_units:
        raise InsufficientBudgetError("Insufficient task budget.")

    # Rebuild a trusted response instead of forwarding arbitrary fields.
    validated = {
        "x402Version": X402_VERSION,
        "resource": {
            "url": requested_url,
            "mimeType": "application/json",
        },
        "accepts": [
            {
                "scheme": ALLOWED_SCHEME,
                "network": ALLOWED_NETWORK,
                "asset": USDC_ADDRESS,
                "amount": str(expected_amount),
                "payTo": policy.seller_address,
                "maxTimeoutSeconds": timeout,
                "extra": {
                    "name": "USDC",
                    "version": "2",
                    "assetTransferMethod": "eip3009",
                },
            }
        ],
    }

    return PaymentRequired.model_validate(validated)
