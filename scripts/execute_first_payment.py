"""Execute one controlled x402 payment on Base Sepolia."""

import argparse
import base64
import json
import logging
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import boto3
import httpx
from botocore.config import Config
from dotenv import load_dotenv

from buyer.services.kms_signer import KMSSigner
from buyer.services.kms_wallet import KMSWallet
from buyer.services.payment_reconciliation import (
    verify_expired_authorization,
)
from buyer.services.payment_trace import (
    PaymentTrace,
    PaymentTraceStore,
)
from buyer.services.payment_validator import (
    PaymentPolicy,
    validate_payment_requirements,
)
from buyer.services.strict_json import decode_json_object
from buyer.services.x402_client import TaskBudget, X402HttpClient
from buyer.services.x402_signer import KMSX402Signer

ROOT_DIR = Path(__file__).resolve().parents[1]

RPC_URL = "https://sepolia.base.org"
CHAIN_ID = 84532

USDC_ADDRESS = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"

EXPECTED_BUYER = "0xfFF61B841ba304A844C13634B05774255E265F98"
EXPECTED_SELLER = "0x86B0a5358268ef86Df5a38970beb8a2f1d7E14C0"

SELLER_URL = "http://localhost:3001"

PAYMENT_UNITS = 10_000
USDC_DECIMALS = 1_000_000

SERVICE_PATH = (
    "/agenda/cotacoes"
    "?attractionId=passeio-de-barco"
    "&startDate=2026-12-20"
    "&endDate=2026-12-21"
)

DATA_DIR = ROOT_DIR / "buyer" / "data"

FIRST_DATABASE_PATH = DATA_DIR / "first_payment.sqlite3"
FIRST_ATTEMPT_MARKER = DATA_DIR / "first_payment.attempt"

SECOND_DATABASE_PATH = DATA_DIR / "second_payment.sqlite3"
SECOND_ATTEMPT_MARKER = DATA_DIR / "second_payment.attempt"

DATABASE_PATH = FIRST_DATABASE_PATH
ATTEMPT_MARKER = FIRST_ATTEMPT_MARKER

EXPECTED_FIRST_PAYMENT_ID = "7f62b62dfb454689967000582f09c48e"


def format_usdc(units: int) -> str:
    """Format USDC without floating-point arithmetic."""
    whole, fraction = divmod(units, USDC_DECIMALS)
    return f"{whole}.{fraction:06d}"


def rpc_call(method: str, params: list):
    """Execute a read-only JSON-RPC request."""

    response = httpx.post(
        RPC_URL,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": params,
        },
        timeout=30.0,
        follow_redirects=False,
        trust_env=False,
    )

    response.raise_for_status()
    data = response.json()

    if "error" in data:
        raise RuntimeError("Blockchain RPC returned an error.")

    if "result" not in data:
        raise RuntimeError("Invalid blockchain RPC response.")

    return data["result"]


def verify_network() -> None:
    """Ensure the RPC belongs to Base Sepolia."""

    chain_id = int(rpc_call("eth_chainId", []), 16)

    if chain_id != CHAIN_ID:
        raise RuntimeError("Unexpected blockchain network.")


def get_usdc_balance(address: str) -> int:
    """Read the USDC balance using ERC-20 balanceOf."""

    calldata = "0x70a08231" + address.removeprefix("0x").lower().zfill(64)

    result = rpc_call(
        "eth_call",
        [
            {
                "to": USDC_ADDRESS,
                "data": calldata,
            },
            "latest",
        ],
    )

    return int(result, 16)


def validate_seller_requirements(
    policy: PaymentPolicy,
    requested_url: str,
) -> None:
    """Validate the real HTTP 402 without signing."""

    response = httpx.get(
        requested_url,
        headers={"Accept": "application/json"},
        timeout=30.0,
        follow_redirects=False,
        trust_env=False,
    )

    if response.status_code != 402:
        raise RuntimeError("Expected HTTP 402 from Seller.")

    headers = response.headers.get_list("PAYMENT-REQUIRED")

    if len(headers) != 1:
        raise RuntimeError("Invalid PAYMENT-REQUIRED headers.")

    if len(headers[0]) > 65_536:
        raise RuntimeError("Payment requirements too large.")

    decoded = base64.b64decode(
        headers[0],
        validate=True,
    ).decode("utf-8")

    raw = decode_json_object(decoded)

    validated = validate_payment_requirements(
        raw,
        policy=policy,
        requested_url=requested_url,
        available_budget_units=PAYMENT_UNITS,
    )

    if int(validated.accepts[0].amount) != PAYMENT_UNITS:
        raise RuntimeError("Unexpected payment amount.")


def verify_previous_attempt() -> None:
    """Allow a controlled second attempt only after on-chain verification."""

    if not FIRST_DATABASE_PATH.is_file():
        raise RuntimeError("Original payment database not found.")

    if not FIRST_ATTEMPT_MARKER.is_file():
        raise RuntimeError("Original payment marker not found.")

    backup = DATA_DIR / "first_payment.before_reconciliation.sqlite3"

    if not backup.is_file():
        raise RuntimeError("Original payment backup not found.")

    allowed_files = {
        FIRST_DATABASE_PATH.name,
        FIRST_ATTEMPT_MARKER.name,
        backup.name,
        ".gitkeep",
    }

    unexpected_files = {
        path.name for path in DATA_DIR.iterdir() if path.name not in allowed_files
    }

    if unexpected_files:
        raise RuntimeError(
            "Unexpected financial files detected. "
            "Investigate before performing another payment."
        )

    with closing(
        sqlite3.connect(
            FIRST_DATABASE_PATH.as_uri() + "?mode=ro",
            uri=True,
        )
    ) as connection:
        connection.row_factory = sqlite3.Row

        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]

        if integrity != "ok":
            raise RuntimeError("Original database integrity check failed.")

        rows = connection.execute("SELECT * FROM payment_traces").fetchall()

        if len(rows) != 1:
            raise RuntimeError("Unexpected previous payment count.")

        trace = PaymentTrace(**dict(rows[0]))

        guards = connection.execute(
            "SELECT COUNT(*) FROM payment_execution_guard"
        ).fetchone()[0]

        if guards != 0:
            raise RuntimeError("Previous financial guard remains active.")

        if trace.payment_id != EXPECTED_FIRST_PAYMENT_ID:
            raise RuntimeError("Unexpected previous payment ID.")

        if trace.status != "PENDING":
            raise RuntimeError("Unexpected previous payment status.")

        if trace.payer.lower() != EXPECTED_BUYER.lower():
            raise RuntimeError("Unexpected previous payer.")

        if trace.recipient.lower() != EXPECTED_SELLER.lower():
            raise RuntimeError("Unexpected previous recipient.")

        if trace.amount_units != PAYMENT_UNITS:
            raise RuntimeError("Unexpected previous payment amount.")

        if trace.resource_url != f"{SELLER_URL}{SERVICE_PATH}":
            raise RuntimeError("Unexpected previous payment resource.")

        evidence = verify_expired_authorization(
            trace=trace,
            rpc_call=rpc_call,
        )

    print()
    print("[PREVIOUS PAYMENT RECONCILIATION]")
    print("-" * 64)
    print("Previous payment ID:", evidence.payment_id)
    print("Finalized block:", evidence.block_number)
    print("Authorization used:", evidence.authorization_used)
    print("Authorization expired: True")
    print("Previous financial guards: 0")
    print("Previous payment reconciliation: PASS")
    print("Original database preserved: YES")


def ensure_first_attempt() -> None:
    """Prevent accidental execution after a previous attempt."""

    if ATTEMPT_MARKER.exists() or DATABASE_PATH.exists():
        raise RuntimeError(
            "Previous payment attempt detected. "
            "Investigate before performing another payment."
        )


def create_attempt_marker() -> None:
    """Atomically reserve this one-time payment execution."""

    ATTEMPT_MARKER.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with ATTEMPT_MARKER.open("x", encoding="utf-8") as marker:
        marker.write(
            f"SmartTrip payment attempt: {ATTEMPT_MARKER.stem}\n"
            "Network: Base Sepolia\n"
            "Maximum payment: 10000 USDC units\n"
        )

        marker.flush()
        os.fsync(marker.fileno())


def main() -> None:
    global DATABASE_PATH, ATTEMPT_MARKER

    logging.basicConfig(
        level=logging.WARNING,
        format="%(levelname)s %(name)s %(message)s",
    )

    parser = argparse.ArgumentParser(description="SmartTrip controlled x402 payment.")

    parser.add_argument(
        "--execute",
        action="store_true",
        help="Enable the explicitly confirmed payment.",
    )

    parser.add_argument(
        "--second-attempt",
        action="store_true",
        help="Allow one controlled attempt after previous reconciliation.",
    )

    args = parser.parse_args()

    DATABASE_PATH = FIRST_DATABASE_PATH
    ATTEMPT_MARKER = FIRST_ATTEMPT_MARKER

    if args.second_attempt:
        DATABASE_PATH = SECOND_DATABASE_PATH
        ATTEMPT_MARKER = SECOND_ATTEMPT_MARKER

    load_dotenv(ROOT_DIR / ".env")

    key_id = os.environ["BUYER_KMS_KEY_ID"].strip()

    if not key_id or key_id.startswith("REPLACE_"):
        raise RuntimeError("Invalid KMS key configuration.")

    seller_url = os.environ["SELLER_BASE_URL"].rstrip("/")
    seller_address = os.environ["SELLER_WALLET_ADDRESS"]

    if seller_url != SELLER_URL:
        raise RuntimeError("Only the local Seller is allowed.")

    if seller_address.lower() != EXPECTED_SELLER.lower():
        raise RuntimeError("Unexpected Seller wallet.")

    ensure_first_attempt()

    if args.second_attempt:
        verify_previous_attempt()

    session = boto3.Session(
        profile_name=os.getenv("AWS_PROFILE", "heleno"),
        region_name=os.getenv("AWS_REGION", "us-east-1"),
    )

    kms_client = session.client(
        "kms",
        config=Config(
            retries={"total_max_attempts": 1},
        ),
    )

    wallet = KMSWallet(kms_client, key_id)
    buyer_address = wallet.get_address()

    if buyer_address.lower() != EXPECTED_BUYER.lower():
        raise RuntimeError("Unexpected Buyer wallet.")

    policy = PaymentPolicy(
        seller_base_url=seller_url,
        seller_address=seller_address,
    )

    requested_url = f"{seller_url}{SERVICE_PATH}"

    print("=" * 64)
    attempt_number = 2 if args.second_attempt else 1

    print(f"SMARTTRIP - X402 PAYMENT ATTEMPT {attempt_number}")
    print(f"Database: {DATABASE_PATH.name}")
    print(f"Attempt marker: {ATTEMPT_MARKER.name}")
    print("=" * 64)

    print()
    print("[1] PREFLIGHT VALIDATION")
    print("-" * 64)

    verify_network()
    print("Blockchain network: Base Sepolia")
    print(f"Chain ID: {CHAIN_ID}")
    print("Network validation: PASS")

    print(f"Buyer wallet: {buyer_address}")
    print(f"Seller wallet: {seller_address}")
    print("Wallet validation: PASS")

    buyer_balance = get_usdc_balance(buyer_address)
    seller_balance = get_usdc_balance(seller_address)

    print(f"Buyer balance: {format_usdc(buyer_balance)} USDC")
    print(f"Seller balance: {format_usdc(seller_balance)} USDC")

    if buyer_balance < PAYMENT_UNITS:
        raise RuntimeError("Insufficient Buyer USDC balance.")

    print("Balance validation: PASS")

    validate_seller_requirements(
        policy,
        requested_url,
    )

    print("HTTP 402 requirements: VALID")
    print("Payment requirements validation: PASS")
    print(f"Maximum payment: {format_usdc(PAYMENT_UNITS)} USDC")
    print("Payment signatures generated: 0")
    print("Preflight result: SUCCESS")

    if not args.execute:
        print()
        print("=" * 64)
        print("PREFLIGHT ONLY - NO PAYMENT EXECUTED")
        print("=" * 64)
        return

    print()
    print("[2] PAYMENT CONFIRMATION")
    print("-" * 64)

    confirmation = input("Type PAY 0.01 USDC to authorize this payment: ")

    if confirmation != "PAY 0.01 USDC":
        print("Payment cancelled by user.")
        return

    ensure_first_attempt()

    if args.second_attempt:
        verify_previous_attempt()

    create_attempt_marker()

    trace_store = PaymentTraceStore(DATABASE_PATH)

    if trace_store.list_unresolved():
        raise RuntimeError("Unresolved payment detected.")

    if trace_store.payments_blocked():
        raise RuntimeError("Financial execution is blocked.")

    budget = TaskBudget(PAYMENT_UNITS)

    kms_signer = KMSSigner(
        kms_client,
        key_id,
        buyer_address,
    )

    signer = KMSX402Signer(kms_signer)

    client = X402HttpClient(
        policy=policy,
        signer=signer,
        budget=budget,
        trace_store=trace_store,
    )

    print()
    print("[3] PAYMENT EXECUTION")
    print("-" * 64)

    try:
        result = client.get(requested_url)

        if result.paid_units != PAYMENT_UNITS:
            raise RuntimeError("Unexpected confirmed payment amount.")

        if not result.transaction:
            raise RuntimeError("Missing settlement transaction.")

        if budget.confirmed_units != PAYMENT_UNITS:
            raise RuntimeError("Unexpected confirmed spending.")

        if budget.pending_units != 0:
            raise RuntimeError("Unexpected pending spending.")

        if budget.available_units != 0:
            raise RuntimeError("Unexpected available budget.")

        if trace_store.list_unresolved():
            raise RuntimeError("Unresolved payment authorization.")

        if trace_store.payments_blocked():
            raise RuntimeError("Financial execution remains blocked.")

        print("Paid service delivery: SUCCESS")
        print(f"Transaction: {result.transaction}")

        print(f"Confirmed spending: {format_usdc(budget.confirmed_units)} USDC")

        print(f"Pending spending: {format_usdc(budget.pending_units)} USDC")

        print(f"Remaining budget: {format_usdc(budget.available_units)} USDC")

        print()
        print("[4] PAID SERVICE DATA")
        print("-" * 64)

        print(
            json.dumps(
                result.data,
                indent=2,
                ensure_ascii=False,
            )
        )

        print()
        print("=" * 64)
        print("X402 PAYMENT REPORTED AS SETTLED")
        print("Independent blockchain verification required.")
        print(f"Explorer: https://sepolia.basescan.org/tx/{result.transaction}")
        print("=" * 64)

    except Exception:
        print()
        print("PAYMENT ATTEMPT INTERRUPTED.")
        print("DO NOT RETRY.")
        print("Preserve the SQLite database and attempt marker.")
        raise

    finally:
        client.close()


if __name__ == "__main__":
    main()
