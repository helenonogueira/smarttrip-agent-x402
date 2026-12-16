"""Tests for the isolated financial service."""

import json
from io import BytesIO
from typing import Any
from unittest.mock import MagicMock

import pytest
from buyer.services.lambda_consultation_client import (
    LambdaConsultationClient,
)
from buyer.services.payment_service import handler
from buyer.services.payment_validator import InsufficientBudgetError
from buyer.services.x402_client import UnresolvedPaymentError


@pytest.fixture
def valid_event() -> dict[str, Any]:
    return {
        "task_id": "task-test",
        "user_id": "user-test",
        "url": "https://seller.example.com/atracoes",
    }


@pytest.fixture
def remote_client() -> tuple[LambdaConsultationClient, MagicMock]:
    sdk = MagicMock()

    client = LambdaConsultationClient(
        client=sdk,
        function_name="smarttrip-payment-service",
        task_id="task-test",
        user_id="user-test",
    )

    return client, sdk


def lambda_response(
    body: dict[str, Any],
) -> dict[str, Any]:
    return {
        "StatusCode": 200,
        "Payload": BytesIO(
            json.dumps(body).encode("utf-8"),
        ),
    }


@pytest.mark.parametrize(
    "event",
    [
        {},
        {"task_id": "task-test"},
        {
            "task_id": "",
            "user_id": "user-test",
            "url": "https://seller.example.com/atracoes",
        },
        {
            "task_id": "task-test",
            "user_id": 123,
            "url": "https://seller.example.com/atracoes",
        },
        {
            "task_id": "task-test",
            "user_id": "user-test",
            "url": "https://seller.example.com/atracoes",
            "amount": 50000,
        },
    ],
)
def test_rejects_invalid_payment_requests(
    event: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = MagicMock()

    monkeypatch.setattr(
        "buyer.services.payment_service.boto3.client",
        factory,
    )

    assert handler(event, None) == {
        "status": "error",
        "code": "INVALID_REQUEST",
    }

    factory.assert_not_called()


def test_rejects_development_mode(
    valid_event: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "SMARTTRIP_DEVELOPMENT_MODE",
        "1",
    )

    with pytest.raises(
        RuntimeError,
        match="Development mode is forbidden",
    ):
        handler(valid_event, None)


def test_rejects_local_aws_profile(
    valid_event: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(
        "SMARTTRIP_DEVELOPMENT_MODE",
        raising=False,
    )
    monkeypatch.setenv("AWS_PROFILE", "local")

    with pytest.raises(
        RuntimeError,
        match="IAM execution role",
    ):
        handler(valid_event, None)


def test_rejects_missing_configuration(
    valid_event: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(
        "SMARTTRIP_DEVELOPMENT_MODE",
        raising=False,
    )
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("OPERATIONAL_TABLE", raising=False)

    with pytest.raises(
        RuntimeError,
        match="OPERATIONAL_TABLE",
    ):
        handler(valid_event, None)


@pytest.mark.parametrize(
    "paid_units,transaction",
    [
        (0, None),
        (10000, "0x" + "ab" * 32),
        (20000, "0x" + "cd" * 32),
        (30000, "0x" + "ef" * 32),
    ],
)
def test_remote_consultation_success(
    remote_client: tuple[LambdaConsultationClient, MagicMock],
    paid_units: int,
    transaction: str | None,
) -> None:
    client, sdk = remote_client

    sdk.invoke.return_value = lambda_response(
        {
            "status": "ok",
            "result": {
                "data": {"available": True},
                "paid_units": paid_units,
                "transaction": transaction,
            },
        },
    )

    result = client.get(
        "https://seller.example.com/atracoes",
    )

    assert result.data == {"available": True}
    assert result.paid_units == paid_units
    assert result.transaction == transaction
    assert client.blocked is False

    sdk.invoke.assert_called_once()

    request = sdk.invoke.call_args.kwargs

    assert request["InvocationType"] == "RequestResponse"

    assert json.loads(request["Payload"]) == {
        "task_id": "task-test",
        "user_id": "user-test",
        "url": "https://seller.example.com/atracoes",
    }


def test_insufficient_budget_allows_free_consultation(
    remote_client: tuple[LambdaConsultationClient, MagicMock],
) -> None:
    client, sdk = remote_client

    sdk.invoke.side_effect = [
        lambda_response(
            {
                "status": "error",
                "code": "INSUFFICIENT_BUDGET",
            },
        ),
        lambda_response(
            {
                "status": "ok",
                "result": {
                    "data": {"available": True},
                    "paid_units": 0,
                    "transaction": None,
                },
            },
        ),
    ]

    with pytest.raises(InsufficientBudgetError):
        client.get(
            "https://seller.example.com/bilheteria/cotacoes",
        )

    assert client.blocked is False

    result = client.get(
        "https://seller.example.com/atracoes",
    )

    assert result.paid_units == 0
    assert sdk.invoke.call_count == 2


def test_timeout_blocks_additional_invocations(
    remote_client: tuple[LambdaConsultationClient, MagicMock],
) -> None:
    client, sdk = remote_client

    sdk.invoke.side_effect = TimeoutError()

    with pytest.raises(UnresolvedPaymentError):
        client.get(
            "https://seller.example.com/bilheteria/cotacoes",
        )

    assert client.blocked is True

    with pytest.raises(UnresolvedPaymentError):
        client.get(
            "https://seller.example.com/bilheteria/cotacoes",
        )

    sdk.invoke.assert_called_once()


@pytest.mark.parametrize(
    "result",
    [
        {
            "data": {},
            "paid_units": 50001,
            "transaction": None,
        },
        {
            "data": {},
            "paid_units": True,
            "transaction": None,
        },
        {
            "data": {},
            "paid_units": 0,
            "transaction": "0x" + "ab" * 32,
        },
        {
            "data": {},
            "paid_units": 30000,
            "transaction": "invalid",
        },
        {
            "data": {},
            "paid_units": 30000,
            "transaction": "0x" + "00" * 32,
        },
        {
            "data": [],
            "paid_units": 0,
            "transaction": None,
        },
    ],
)
def test_invalid_remote_result_blocks_execution(
    remote_client: tuple[LambdaConsultationClient, MagicMock],
    result: dict[str, Any],
) -> None:
    client, sdk = remote_client

    sdk.invoke.return_value = lambda_response(
        {
            "status": "ok",
            "result": result,
        },
    )

    with pytest.raises(UnresolvedPaymentError):
        client.get(
            "https://seller.example.com/atracoes",
        )

    assert client.blocked is True
    sdk.invoke.assert_called_once()


def test_lambda_function_error_blocks_execution(
    remote_client: tuple[LambdaConsultationClient, MagicMock],
) -> None:
    client, sdk = remote_client

    sdk.invoke.return_value = {
        "StatusCode": 200,
        "FunctionError": "Unhandled",
        "Payload": BytesIO(b"{}"),
    }

    with pytest.raises(UnresolvedPaymentError):
        client.get(
            "https://seller.example.com/atracoes",
        )

    assert client.blocked is True
    sdk.invoke.assert_called_once()


@pytest.mark.parametrize(
    "task_running,insufficient_budget",
    [
        (False, False),
        (True, False),
        (True, True),
    ],
)
def test_payment_service_execution(
    valid_event: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    task_running: bool,
    insufficient_budget: bool,
) -> None:
    from buyer.services import payment_service
    from buyer.services.task_models import TaskStatus
    from buyer.services.x402_client import ConsultationResult

    monkeypatch.delenv(
        "SMARTTRIP_DEVELOPMENT_MODE",
        raising=False,
    )
    monkeypatch.delenv("AWS_PROFILE", raising=False)

    monkeypatch.setenv(
        "OPERATIONAL_TABLE",
        "smarttrip-operational-test",
    )
    monkeypatch.setenv("BUYER_KMS_KEY_ID", "test-key")
    monkeypatch.setenv(
        "SELLER_BASE_URL",
        "https://seller.example.com",
    )
    monkeypatch.setenv(
        "SELLER_WALLET_ADDRESS",
        "0x" + "ab" * 20,
    )

    aws = MagicMock()
    repository = MagicMock()
    wallet = MagicMock()
    signer = MagicMock()
    consultation = MagicMock()

    monkeypatch.setattr(
        "buyer.services.payment_service.boto3.client",
        aws,
    )
    monkeypatch.setattr(
        payment_service,
        "DynamoDBOperationalRepository",
        repository,
    )
    monkeypatch.setattr(
        payment_service,
        "KMSWallet",
        wallet,
    )
    monkeypatch.setattr(
        payment_service,
        "KMSSigner",
        signer,
    )
    monkeypatch.setattr(
        payment_service,
        "KMSX402Signer",
        MagicMock(),
    )
    monkeypatch.setattr(
        payment_service,
        "OperationalX402HttpClient",
        consultation,
    )

    task = repository.return_value.get.return_value
    task.task_id = valid_event["task_id"]
    task.user_id = valid_event["user_id"]
    task.status = TaskStatus.RUNNING if task_running else TaskStatus.CREATED

    client = consultation.return_value

    client.get.return_value = ConsultationResult(
        data={"available": True},
        paid_units=0,
        transaction=None,
    )

    if insufficient_budget:
        client.get.side_effect = InsufficientBudgetError("Insufficient budget.")

    result = handler(valid_event, None)

    repository.return_value.get.assert_called_once_with(
        task_id=valid_event["task_id"],
        user_id=valid_event["user_id"],
    )

    if not task_running:
        assert result == {
            "status": "error",
            "code": "TASK_UNAVAILABLE",
        }
        wallet.assert_not_called()
        consultation.assert_not_called()
        return

    client.get.assert_called_once_with(valid_event["url"])
    client.close.assert_called_once()

    if insufficient_budget:
        assert result == {
            "status": "error",
            "code": "INSUFFICIENT_BUDGET",
        }
    else:
        assert result == {
            "status": "ok",
            "result": {
                "data": {"available": True},
                "paid_units": 0,
                "transaction": None,
            },
        }


@pytest.mark.parametrize(
    "available_units,expected_code",
    [
        (10000, "INSUFFICIENT_BUDGET"),
        (50000, "CONSULTATION_BLOCKED"),
    ],
)
def test_paid_consultation_blocks_before_kms(
    monkeypatch: pytest.MonkeyPatch,
    available_units: int,
    expected_code: str,
) -> None:
    from buyer.services import payment_service
    from buyer.services.reservation_models import (
        FinancialExecutionBlockedError,
    )
    from buyer.services.task_models import TaskStatus

    monkeypatch.delenv(
        "SMARTTRIP_DEVELOPMENT_MODE",
        raising=False,
    )
    monkeypatch.delenv("AWS_PROFILE", raising=False)

    configuration = {
        "OPERATIONAL_TABLE": "smarttrip-test",
        "BUYER_KMS_KEY_ID": "test-key",
        "SELLER_BASE_URL": "https://seller.example.com",
        "SELLER_WALLET_ADDRESS": "0x" + "ab" * 20,
    }

    for name, value in configuration.items():
        monkeypatch.setenv(name, value)

    aws = MagicMock()
    repository = MagicMock()

    monkeypatch.setattr(
        "buyer.services.payment_service.boto3.client",
        aws,
    )

    monkeypatch.setattr(
        payment_service,
        "DynamoDBOperationalRepository",
        repository,
    )

    instance = repository.return_value
    task = instance.get.return_value

    task.task_id = "task-test"
    task.user_id = "user-test"
    task.status = TaskStatus.RUNNING
    task.available_units = available_units

    instance.claim_paid_consultation.side_effect = FinancialExecutionBlockedError(
        "Consultation already claimed."
    )

    result = handler(
        {
            "task_id": "task-test",
            "user_id": "user-test",
            "url": ("https://seller.example.com/bilheteria/cotacoes"),
        },
        None,
    )

    assert result == {
        "status": "error",
        "code": expected_code,
    }

    assert aws.call_count == 1
    assert aws.call_args.args[0] == "dynamodb"

    if expected_code == "INSUFFICIENT_BUDGET":
        instance.claim_paid_consultation.assert_not_called()
    else:
        instance.claim_paid_consultation.assert_called_once()
