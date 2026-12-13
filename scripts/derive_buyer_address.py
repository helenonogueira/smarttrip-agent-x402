"""Validate the SmartTrip Buyer wallet using AWS KMS."""

import os
from pathlib import Path

import boto3
from dotenv import load_dotenv
from eth_utils import is_checksum_address

from buyer.services.kms_wallet import KMSWallet


def main() -> None:
    project_root = Path(__file__).resolve().parents[1]

    load_dotenv(project_root / ".env")

    key_id = os.getenv("BUYER_KMS_KEY_ID")

    if not key_id or key_id.strip() in {
    "",
    "REPLACE_WITH_KMS_KEY_ID",
}:
        raise RuntimeError(
            "BUYER_KMS_KEY_ID must contain a valid AWS KMS key identifier."
        )

    session = boto3.Session(
        profile_name=os.getenv("AWS_PROFILE", "heleno"),
        region_name=os.getenv("AWS_REGION", "us-east-1"),
    )

    kms_client = session.client("kms")

    wallet = KMSWallet(
        kms_client=kms_client,
        key_id=key_id,
    )

    address = wallet.get_address()

    if not is_checksum_address(address):
        raise RuntimeError("Invalid Ethereum checksum address.")

    print("SmartTrip Buyer Wallet")
    print("------------------------------")
    print("Custody: AWS KMS")
    print("Key specification: ECC_SECG_P256K1")
    print("Target network: Base Sepolia")
    print("Chain ID: 84532")
    print(f"Wallet address: {address}")
    print("Checksum validation: PASSED")
    print("Private key exported: NO")
    print("------------------------------")
    print("Buyer wallet validation successful.")


if __name__ == "__main__":
    main()
