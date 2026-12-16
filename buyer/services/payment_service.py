"""Isolated AWS payment service for SmartTrip."""

import os
from contextlib import ExitStack
from dataclasses import asdict
from typing import Any
from urllib.parse import urlsplit

import boto3
from botocore.config import Config

from buyer.services.dynamodb_operational_repository import (
    DynamoDBOperationalRepository,
)
from buyer.services.kms_signer import KMSSigner
from buyer.services.kms_wallet import KMSWallet
from buyer.services.operational_x402_client import OperationalX402HttpClient
from buyer.services.payment_validator import (
    SERVICE_PRICES,
    InsufficientBudgetError,
    PaymentPolicy,
)
from buyer.services.reservation_models import (
    FinancialExecutionBlockedError,
)
from buyer.services.task_models import TaskStatus
from buyer.services.x402_signer import KMSX402Signer


def required_environment(name: str) -> str:
    """Require trusted deployment configuration."""

    value = os.getenv(name, "").strip()

    if not value or value.startswith("REPLACE_"):
        raise RuntimeError(f"Missing configuration: {name}.")

    return value


def handler(
    event: dict[str, Any],
    context: Any,
) -> dict[str, Any]:
    """Execute an authorized Seller consultation."""

    if not isinstance(event, dict) or set(event) != {
        "task_id",
        "user_id",
        "url",
    }:
        return {"status": "error", "code": "INVALID_REQUEST"}

    for name, limit in (
        ("task_id", 128),
        ("user_id", 128),
        ("url", 4096),
    ):
        value = event[name]

        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            return {"status": "error", "code": "INVALID_REQUEST"}

    if os.getenv("SMARTTRIP_DEVELOPMENT_MODE") == "1":
        raise RuntimeError("Development mode is forbidden.")

    if os.getenv("AWS_PROFILE", "").strip():
        raise RuntimeError("An IAM execution role is required.")

    table_name = required_environment("OPERATIONAL_TABLE")
    key_id = required_environment("BUYER_KMS_KEY_ID")

    policy = PaymentPolicy(
        seller_base_url=required_environment("SELLER_BASE_URL"),
        seller_address=required_environment("SELLER_WALLET_ADDRESS"),
    )

    if not policy.seller_base_url.startswith("https://"):
        raise RuntimeError("Production Seller must use HTTPS.")

    config = Config(
        retries={"total_max_attempts": 1},
    )

    with ExitStack() as stack:
        dynamodb = boto3.client("dynamodb", config=config)
        stack.callback(dynamodb.close)

        repository = DynamoDBOperationalRepository(
            client=dynamodb,
            table_name=table_name,
        )

        task = repository.get(
            task_id=event["task_id"],
            user_id=event["user_id"],
        )

        if task.status is not TaskStatus.RUNNING:
            return {
                "status": "error",
                "code": "TASK_UNAVAILABLE",
            }

        path = urlsplit(event["url"]).path

        if path in SERVICE_PRICES:
            if SERVICE_PRICES[path] > task.available_units:
                return {
                    "status": "error",
                    "code": "INSUFFICIENT_BUDGET",
                }

            try:
                repository.claim_paid_consultation(
                    task_id=task.task_id,
                    user_id=task.user_id,
                    url=event["url"],
                )

            except FinancialExecutionBlockedError:
                return {
                    "status": "error",
                    "code": "CONSULTATION_BLOCKED",
                }

        kms = boto3.client("kms", config=config)

        address = KMSWallet(kms, key_id).get_address()

        signer = KMSX402Signer(
            KMSSigner(kms, key_id, address),
        )

        client = OperationalX402HttpClient(
            policy=policy,
            signer=signer,
            repository=repository,
            task_id=task.task_id,
            user_id=task.user_id,
        )

        stack.callback(client.close)

        try:
            result = client.get(event["url"])

        except InsufficientBudgetError:
            return {
                "status": "error",
                "code": "INSUFFICIENT_BUDGET",
            }

        return {
            "status": "ok",
            "result": asdict(result),
        }
