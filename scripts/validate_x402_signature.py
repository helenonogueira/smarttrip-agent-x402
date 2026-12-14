
"""Validate EIP-712 signing through the real AWS KMS wallet."""

import os
from pathlib import Path
from secrets import token_bytes

import boto3
from dotenv import load_dotenv
from eth_account import Account
from eth_account.messages import encode_typed_data
from x402.mechanisms.evm.types import TypedDataDomain, TypedDataField

from buyer.services.kms_signer import KMSSigner
from buyer.services.kms_wallet import KMSWallet
from buyer.services.x402_signer import KMSX402Signer

ROOT_DIR = Path(__file__).resolve().parents[1]

USDC_ADDRESS = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"
TEST_RECIPIENT = "0x000000000000000000000000000000000000dEaD"
CHAIN_ID = 84532
PRIMARY_TYPE = "TransferWithAuthorization"


def main() -> None:
    load_dotenv(ROOT_DIR / ".env")

    key_id = os.getenv("BUYER_KMS_KEY_ID", "").strip()

    if not key_id or key_id.startswith("REPLACE_"):
        raise ValueError("BUYER_KMS_KEY_ID is not configured.")

    session = boto3.Session(
        profile_name=os.getenv("AWS_PROFILE", "heleno"),
        region_name=os.getenv("AWS_REGION", "us-east-1"),
    )

    kms_client = session.client("kms")

    wallet = KMSWallet(kms_client, key_id)
    buyer_address = wallet.get_address()

    kms_signer = KMSSigner(
        kms_client,
        key_id,
        buyer_address,
    )

    adapter = KMSX402Signer(kms_signer)

    domain = TypedDataDomain(
        name="USDC",
        version="2",
        chain_id=CHAIN_ID,
        verifying_contract=USDC_ADDRESS,
    )

    types = {
        PRIMARY_TYPE: [
            TypedDataField(name="from", type="address"),
            TypedDataField(name="to", type="address"),
            TypedDataField(name="value", type="uint256"),
            TypedDataField(name="validAfter", type="uint256"),
            TypedDataField(name="validBefore", type="uint256"),
            TypedDataField(name="nonce", type="bytes32"),
        ]
    }

    # Deliberately expired, zero-value test authorization.
    message = {
        "from": buyer_address,
        "to": TEST_RECIPIENT,
        "value": 0,
        "validAfter": 1,
        "validBefore": 2,
        "nonce": token_bytes(32),
    }

    signature = adapter.sign_typed_data(
        domain,
        types,
        PRIMARY_TYPE,
        message,
    )

    reference_message = encode_typed_data(
        domain_data={
            "name": "USDC",
            "version": "2",
            "chainId": CHAIN_ID,
            "verifyingContract": USDC_ADDRESS,
        },
        message_types={
            PRIMARY_TYPE: [
                {"name": "from", "type": "address"},
                {"name": "to", "type": "address"},
                {"name": "value", "type": "uint256"},
                {"name": "validAfter", "type": "uint256"},
                {"name": "validBefore", "type": "uint256"},
                {"name": "nonce", "type": "bytes32"},
            ]
        },
        message_data=message,
    )

    recovered_address = Account.recover_message(
        reference_message,
        signature=signature,
    )

    if len(signature) != 65:
        raise RuntimeError("Invalid signature length.")

    if signature[-1] not in (27, 28):
        raise RuntimeError("Invalid Ethereum recovery value.")

    if recovered_address != buyer_address:
        raise RuntimeError("Recovered address does not match Buyer.")

    print("=" * 64)
    print("SMARTTRIP - REAL KMS X402 SIGNATURE VALIDATION")
    print("=" * 64)
    print("Custody provider: AWS KMS")
    print("Key specification: ECC_SECG_P256K1")
    print("Signature standard: EIP-712")
    print("Authorization standard: EIP-3009")
    print(f"Network: eip155:{CHAIN_ID}")
    print("Environment: Base Sepolia Testnet")
    print(f"Token contract: {USDC_ADDRESS}")
    print(f"Buyer address: {buyer_address}")
    print(f"Recovered address: {recovered_address}")
    print(f"Signature length: {len(signature)} bytes")
    print(f"Recovery value (v): {signature[-1]}")
    print("Address match: PASS")
    print("Authorization value: 0 USDC")
    print("Authorization status: EXPIRED BY DESIGN")
    print("Private key exported: NO")
    print("Blockchain transaction submitted: NO")
    print("Payment executed: NO")
    print("Validation result: SUCCESS")
    print("=" * 64)


if __name__ == "__main__":
    main()
