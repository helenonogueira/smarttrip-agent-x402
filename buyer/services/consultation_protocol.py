"""Contract for local and remote Seller consultations."""

from typing import Protocol

from buyer.services.x402_client import ConsultationResult


class ConsultationClient(Protocol):
    """Execute a consultation through a trusted payment service."""

    def get(self, url: str) -> ConsultationResult:
        """Retrieve free or paid Seller information."""
        ...
