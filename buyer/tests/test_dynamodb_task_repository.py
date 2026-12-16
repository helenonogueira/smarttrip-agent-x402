"""Integration tests for DynamoDB task persistence."""

import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from time import time
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import boto3
import pytest
from buyer.services.dynamodb_operational_repository import (
    DynamoDBOperationalRepository,
)
from buyer.services.dynamodb_task_repository import (
    DynamoDBTaskRepository,
)
from buyer.services.payment_reconciliation import (
    PaymentReconciliationError,
)
from buyer.services.payment_trace import (
    PaymentTrace,
    PaymentTraceError,
)
from buyer.services.payment_validator import (
    InsufficientBudgetError,
)
from buyer.services.repository_protocol import OperationalRepositoryProtocol
from buyer.services.reservation_models import (
    FinancialExecutionBlockedError,
    PaymentReservation,
    ReservationError,
    ReservationStatus,
)
from buyer.services.signing_policy import SignedAuthorization
from buyer.services.task_models import Task, TaskStatus
from buyer.services.task_repository import (
    TaskNotFoundError,
    TaskRepositoryError,
)

pytestmark = pytest.mark.skipif(
    os.getenv("SMARTTRIP_DYNAMODB_LOCAL_TESTS") != "1",
    reason="DynamoDB Local integration tests are not enabled.",
)


@pytest.fixture
def dynamodb_client() -> Iterator[Any]:
    client = boto3.client(
        "dynamodb",
        endpoint_url="http://127.0.0.1:8001",
        region_name="us-east-1",
        aws_access_key_id="local",
        aws_secret_access_key="local",
    )

    try:
        yield client
    finally:
        client.close()


@pytest.fixture
def table_name(
    dynamodb_client: Any,
) -> Iterator[str]:
    name = f"smarttrip-test-{uuid4().hex}"

    dynamodb_client.create_table(
        TableName=name,
        AttributeDefinitions=[
            {
                "AttributeName": "pk",
                "AttributeType": "S",
            },
            {
                "AttributeName": "sk",
                "AttributeType": "S",
            },
        ],
        KeySchema=[
            {
                "AttributeName": "pk",
                "KeyType": "HASH",
            },
            {
                "AttributeName": "sk",
                "KeyType": "RANGE",
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )

    try:
        dynamodb_client.get_waiter("table_exists").wait(TableName=name)

        yield name

    finally:
        dynamodb_client.delete_table(TableName=name)


@pytest.fixture
def repository(
    dynamodb_client: Any,
    table_name: str,
) -> DynamoDBTaskRepository:
    return DynamoDBTaskRepository(
        client=dynamodb_client,
        table_name=table_name,
    )


def make_task(
    user_id: str = "user-a",
    budget: int = 50000,
) -> Task:
    return Task.create(
        user_id=user_id,
        prompt="Plan a trip to Salvador.",
        budget_limit_units=budget,
    )


def test_create_and_retrieve_task(
    repository: DynamoDBTaskRepository,
) -> None:
    task = make_task()

    assert repository.create(task) == task

    assert (
        repository.get(
            task_id=task.task_id,
            user_id=task.user_id,
        )
        == task
    )


def test_task_survives_repository_reinitialization(
    repository: DynamoDBTaskRepository,
    dynamodb_client: Any,
    table_name: str,
) -> None:
    task = repository.create(make_task())

    restarted = DynamoDBTaskRepository(
        client=dynamodb_client,
        table_name=table_name,
    )

    assert (
        restarted.get(
            task_id=task.task_id,
            user_id=task.user_id,
        )
        == task
    )


@pytest.mark.parametrize(
    "budget",
    [0, 10000, 30000, 50000],
)
def test_authorized_budget_is_persisted(
    repository: DynamoDBTaskRepository,
    budget: int,
) -> None:
    task = repository.create(make_task(budget=budget))

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.budget_limit_units == budget
    assert stored.confirmed_units == 0
    assert stored.pending_units == 0
    assert stored.available_units == budget


def test_duplicate_task_is_rejected(
    repository: DynamoDBTaskRepository,
) -> None:
    task = repository.create(make_task())

    with pytest.raises(TaskRepositoryError):
        repository.create(task)


def test_existing_budget_cannot_be_overwritten(
    repository: DynamoDBTaskRepository,
) -> None:
    task = repository.create(make_task(budget=30000))

    modified = replace(
        task,
        budget_limit_units=50000,
    )

    with pytest.raises(TaskRepositoryError):
        repository.create(modified)

    stored = repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.budget_limit_units == 30000


def test_non_created_task_is_rejected(
    repository: DynamoDBTaskRepository,
) -> None:
    task = make_task().transition(TaskStatus.RUNNING)

    with pytest.raises(TaskRepositoryError):
        repository.create(task)


def test_unknown_task_is_rejected(
    repository: DynamoDBTaskRepository,
) -> None:
    with pytest.raises(TaskNotFoundError):
        repository.get(
            task_id=uuid4().hex,
            user_id="user-a",
        )


def test_other_user_cannot_retrieve_task(
    repository: DynamoDBTaskRepository,
) -> None:
    task = repository.create(make_task())

    with pytest.raises(TaskNotFoundError):
        repository.get(
            task_id=task.task_id,
            user_id="user-b",
        )


def test_list_returns_only_user_tasks(
    repository: DynamoDBTaskRepository,
) -> None:
    first = repository.create(make_task("user-a"))
    second = repository.create(make_task("user-a"))

    repository.create(make_task("user-b"))

    expected = sorted(
        [first, second],
        key=lambda task: (
            task.created_at,
            task.task_id,
        ),
        reverse=True,
    )

    assert repository.list_for_user(user_id="user-a") == expected


def test_user_without_tasks_receives_empty_list(
    repository: DynamoDBTaskRepository,
) -> None:
    repository.create(make_task("user-a"))

    assert repository.list_for_user(user_id="user-b") == []


def test_duplicate_creation_does_not_create_other_owner(
    repository: DynamoDBTaskRepository,
) -> None:
    task = repository.create(make_task("user-a"))

    modified = replace(
        task,
        user_id="user-b",
    )

    with pytest.raises(TaskRepositoryError):
        repository.create(modified)

    assert repository.list_for_user(user_id="user-b") == []

    assert (
        repository.get(
            task_id=task.task_id,
            user_id="user-a",
        )
        == task
    )


def test_concurrent_creation_allows_only_one(
    repository: DynamoDBTaskRepository,
) -> None:
    task = make_task()

    def attempt_creation() -> bool:
        try:
            repository.create(task)
        except TaskRepositoryError:
            return False

        return True

    with ThreadPoolExecutor(max_workers=8) as executor:
        futures = [executor.submit(attempt_creation) for _ in range(8)]

        results = [future.result() for future in futures]

    assert results.count(True) == 1
    assert results.count(False) == 7

    assert repository.list_for_user(user_id=task.user_id) == [task]


def test_reference_conflict_rolls_back_task_creation(
    repository: DynamoDBTaskRepository,
    dynamodb_client: Any,
    table_name: str,
) -> None:
    task = make_task()

    dynamodb_client.put_item(
        TableName=table_name,
        Item={
            "pk": {"S": f"USER#{task.user_id}"},
            "sk": {"S": f"TASK#{task.task_id}"},
            "entity": {"S": "USER_TASK"},
            "task_id": {"S": task.task_id},
            "user_id": {"S": task.user_id},
        },
    )

    with pytest.raises(TaskRepositoryError):
        repository.create(task)

    with pytest.raises(TaskNotFoundError):
        repository.get(
            task_id=task.task_id,
            user_id=task.user_id,
        )


@pytest.fixture
def operational_repository(
    dynamodb_client: Any,
    table_name: str,
) -> DynamoDBOperationalRepository:
    return DynamoDBOperationalRepository(
        client=dynamodb_client,
        table_name=table_name,
    )


def make_running_task(
    repository: DynamoDBOperationalRepository,
    user_id: str = "user-a",
    budget: int = 50000,
) -> Task:
    task = repository.create(make_task(user_id=user_id, budget=budget))

    return repository.transition(
        task_id=task.task_id,
        user_id=user_id,
        target=TaskStatus.RUNNING,
    )


def test_dynamodb_task_transition(
    operational_repository: DynamoDBOperationalRepository,
) -> None:
    task = make_running_task(operational_repository)

    completed = operational_repository.transition(
        task_id=task.task_id,
        user_id=task.user_id,
        target=TaskStatus.COMPLETED,
    )

    assert completed.status is TaskStatus.COMPLETED


def test_dynamodb_reservation_updates_budget(
    operational_repository: DynamoDBOperationalRepository,
) -> None:
    task = make_running_task(operational_repository)

    reservation = operational_repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=30000,
    )

    stored = operational_repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert reservation.status is ReservationStatus.RESERVED
    assert stored.budget_limit_units == 50000
    assert stored.confirmed_units == 0
    assert stored.pending_units == 30000
    assert stored.available_units == 20000

    assert (
        operational_repository.get_reservation(
            reservation_id=reservation.reservation_id,
            user_id=task.user_id,
        )
        == reservation
    )

    assert operational_repository.list_reservations(
        task_id=task.task_id,
        user_id=task.user_id,
    ) == [reservation]


@pytest.mark.parametrize("budget", [0, 10000, 20000])
def test_dynamodb_insufficient_budget(
    operational_repository: DynamoDBOperationalRepository,
    budget: int,
) -> None:
    task = make_running_task(
        operational_repository,
        budget=budget,
    )

    with pytest.raises(InsufficientBudgetError):
        operational_repository.reserve(
            task_id=task.task_id,
            user_id=task.user_id,
            amount_units=30000,
        )

    assert (
        operational_repository.get(
            task_id=task.task_id,
            user_id=task.user_id,
        )
        == task
    )

    assert (
        operational_repository.list_reservations(
            task_id=task.task_id,
            user_id=task.user_id,
        )
        == []
    )


def test_dynamodb_other_user_cannot_reserve(
    operational_repository: DynamoDBOperationalRepository,
) -> None:
    task = make_running_task(operational_repository)

    with pytest.raises(TaskNotFoundError):
        operational_repository.reserve(
            task_id=task.task_id,
            user_id="user-b",
            amount_units=30000,
        )


def test_dynamodb_other_user_cannot_read_reservation(
    operational_repository: DynamoDBOperationalRepository,
) -> None:
    task = make_running_task(operational_repository)

    reservation = operational_repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=30000,
    )

    with pytest.raises(ReservationError):
        operational_repository.get_reservation(
            reservation_id=reservation.reservation_id,
            user_id="user-b",
        )


def test_dynamodb_global_financial_lock(
    operational_repository: DynamoDBOperationalRepository,
) -> None:
    first = make_running_task(
        operational_repository,
        user_id="user-a",
    )

    second = make_running_task(
        operational_repository,
        user_id="user-b",
    )

    operational_repository.reserve(
        task_id=first.task_id,
        user_id=first.user_id,
        amount_units=30000,
    )

    with pytest.raises(FinancialExecutionBlockedError):
        operational_repository.reserve(
            task_id=second.task_id,
            user_id=second.user_id,
            amount_units=20000,
        )

    assert (
        operational_repository.get(
            task_id=second.task_id,
            user_id=second.user_id,
        )
        == second
    )


def test_dynamodb_concurrent_reservations(
    operational_repository: DynamoDBOperationalRepository,
) -> None:
    tasks = [
        make_running_task(
            operational_repository,
            user_id=f"user-{index}",
        )
        for index in range(8)
    ]

    barrier = Barrier(len(tasks))

    def attempt_reservation(task: Task) -> bool:
        barrier.wait(timeout=15)

        try:
            operational_repository.reserve(
                task_id=task.task_id,
                user_id=task.user_id,
                amount_units=30000,
            )
        except FinancialExecutionBlockedError:
            return False

        return True

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(attempt_reservation, tasks))

    assert results.count(True) == 1
    assert results.count(False) == 7

    stored_tasks = [
        operational_repository.get(
            task_id=task.task_id,
            user_id=task.user_id,
        )
        for task in tasks
    ]

    assert sum(task.pending_units for task in stored_tasks) == 30000


def test_dynamodb_lock_survives_repository_reinitialization(
    operational_repository: DynamoDBOperationalRepository,
    dynamodb_client: Any,
    table_name: str,
) -> None:
    first = make_running_task(operational_repository)

    second = make_running_task(
        operational_repository,
        user_id="user-b",
    )

    operational_repository.reserve(
        task_id=first.task_id,
        user_id=first.user_id,
        amount_units=30000,
    )

    restarted = DynamoDBOperationalRepository(
        client=dynamodb_client,
        table_name=table_name,
    )

    with pytest.raises(FinancialExecutionBlockedError):
        restarted.reserve(
            task_id=second.task_id,
            user_id=second.user_id,
            amount_units=20000,
        )


def test_dynamodb_unrelated_task_can_complete(
    operational_repository: DynamoDBOperationalRepository,
) -> None:
    first = make_running_task(operational_repository)

    second = make_running_task(
        operational_repository,
        user_id="user-b",
    )

    operational_repository.reserve(
        task_id=first.task_id,
        user_id=first.user_id,
        amount_units=30000,
    )

    completed = operational_repository.transition(
        task_id=second.task_id,
        user_id=second.user_id,
        target=TaskStatus.COMPLETED,
    )

    assert completed.status is TaskStatus.COMPLETED


def make_submitted_payment(
    repository: DynamoDBOperationalRepository,
    *,
    budget: int = 50000,
) -> tuple[Task, PaymentReservation, PaymentTrace]:
    task = make_running_task(
        repository,
        budget=budget,
    )

    reservation = repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=30000,
    )

    repository.begin_signing(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
    )

    signed = SignedAuthorization(
        sender="0x" + "11" * 20,
        recipient="0x" + "22" * 20,
        amount_units=30000,
        valid_after=0,
        valid_before=int(time()) + 300,
        nonce=uuid4().bytes + uuid4().bytes,
        signature=b"\x01" * 64 + b"\x1b",
    )

    repository.attach_signed_payment(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
        resource_url=("http://localhost:3001/bilheteria/cotacoes"),
        signed=signed,
    )

    payment = repository.submit_reserved_payment(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
    )

    return task, reservation, payment


def make_receipt(
    payment: PaymentTrace,
) -> dict[str, Any]:
    return {
        "success": True,
        "network": payment.network,
        "payer": payment.payer,
        "transaction": "0x" + "ab" * 32,
        "amount": str(payment.amount_units),
    }


def test_dynamodb_complete_payment_cycle(
    operational_repository: DynamoDBOperationalRepository,
) -> None:
    task, reservation, payment = make_submitted_payment(operational_repository)

    assert payment.status == "SUBMITTED"

    settled = operational_repository.confirm_reserved_payment(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
        raw_receipt=make_receipt(payment),
    )

    assert settled.status == "SETTLED"
    assert settled.transaction_hash == "0x" + "ab" * 32

    stored = operational_repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.confirmed_units == 30000
    assert stored.pending_units == 0
    assert stored.available_units == 20000

    operational_repository.complete_payment_delivery(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
    )

    assert operational_repository.list_task_payments(
        task_id=task.task_id,
        user_id=task.user_id,
    ) == [settled]

    second = operational_repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=20000,
    )

    assert second.amount_units == 20000


def test_dynamodb_budget_blocks_second_purchase(
    operational_repository: DynamoDBOperationalRepository,
) -> None:
    task, reservation, payment = make_submitted_payment(
        operational_repository,
        budget=30000,
    )

    operational_repository.confirm_reserved_payment(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
        raw_receipt=make_receipt(payment),
    )

    operational_repository.complete_payment_delivery(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
    )

    with pytest.raises(InsufficientBudgetError):
        operational_repository.reserve(
            task_id=task.task_id,
            user_id=task.user_id,
            amount_units=20000,
        )

    stored = operational_repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.confirmed_units == 30000
    assert stored.pending_units == 0
    assert stored.available_units == 0

    assert (
        len(
            operational_repository.list_task_payments(
                task_id=task.task_id,
                user_id=task.user_id,
            )
        )
        == 1
    )


def test_dynamodb_duplicate_confirmation_is_blocked(
    operational_repository: DynamoDBOperationalRepository,
) -> None:
    task, reservation, payment = make_submitted_payment(operational_repository)

    receipt = make_receipt(payment)

    operational_repository.confirm_reserved_payment(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
        raw_receipt=receipt,
    )

    with pytest.raises(FinancialExecutionBlockedError):
        operational_repository.confirm_reserved_payment(
            reservation_id=reservation.reservation_id,
            user_id=task.user_id,
            raw_receipt=receipt,
        )

    stored = operational_repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.confirmed_units == 30000


def test_dynamodb_failed_delivery_preserves_spending(
    operational_repository: DynamoDBOperationalRepository,
) -> None:
    task, reservation, payment = make_submitted_payment(operational_repository)

    operational_repository.confirm_reserved_payment(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
        raw_receipt=make_receipt(payment),
    )

    blocked = operational_repository.block_failed_delivery(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
    )

    assert blocked.status is TaskStatus.BLOCKED
    assert blocked.confirmed_units == 30000
    assert blocked.pending_units == 0

    second = make_running_task(
        operational_repository,
        user_id="user-b",
    )

    with pytest.raises(FinancialExecutionBlockedError):
        operational_repository.reserve(
            task_id=second.task_id,
            user_id=second.user_id,
            amount_units=20000,
        )


def test_dynamodb_payment_history_is_private(
    operational_repository: DynamoDBOperationalRepository,
) -> None:
    task, _, _ = make_submitted_payment(operational_repository)

    with pytest.raises(TaskNotFoundError):
        operational_repository.list_task_payments(
            task_id=task.task_id,
            user_id="user-b",
        )


def test_dynamodb_signing_cannot_begin_twice(
    operational_repository: DynamoDBOperationalRepository,
) -> None:
    task = make_running_task(operational_repository)

    reservation = operational_repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=30000,
    )

    started = operational_repository.begin_signing(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
    )

    assert started.signing_started is True

    with pytest.raises(FinancialExecutionBlockedError):
        operational_repository.begin_signing(
            reservation_id=reservation.reservation_id,
            user_id=task.user_id,
        )


def test_dynamodb_submission_cannot_repeat(
    operational_repository: DynamoDBOperationalRepository,
) -> None:
    task, reservation, _ = make_submitted_payment(operational_repository)

    with pytest.raises(FinancialExecutionBlockedError):
        operational_repository.submit_reserved_payment(
            reservation_id=reservation.reservation_id,
            user_id=task.user_id,
        )


def test_dynamodb_operational_contract(
    operational_repository: DynamoDBOperationalRepository,
) -> None:
    repository: OperationalRepositoryProtocol = operational_repository
    assert isinstance(repository, OperationalRepositoryProtocol)


def test_dynamodb_release_unsigned_reservation(
    operational_repository: DynamoDBOperationalRepository,
) -> None:
    task = make_running_task(operational_repository)
    reservation = operational_repository.reserve(
        task_id=task.task_id, user_id=task.user_id, amount_units=30000
    )
    released = operational_repository.release_reserved_payment(
        reservation_id=reservation.reservation_id, user_id=task.user_id
    )
    assert released.status is ReservationStatus.RELEASED
    stored = operational_repository.get(task_id=task.task_id, user_id=task.user_id)
    assert stored.pending_units == 0
    assert stored.confirmed_units == 0
    assert stored.available_units == 50000
    second = operational_repository.reserve(
        task_id=task.task_id, user_id=task.user_id, amount_units=20000
    )
    assert second.status is ReservationStatus.RESERVED


def test_dynamodb_uncertain_signing_cannot_release(
    operational_repository: DynamoDBOperationalRepository,
) -> None:
    task = make_running_task(operational_repository)
    reservation = operational_repository.reserve(
        task_id=task.task_id, user_id=task.user_id, amount_units=30000
    )
    operational_repository.begin_signing(
        reservation_id=reservation.reservation_id, user_id=task.user_id
    )
    with pytest.raises(FinancialExecutionBlockedError):
        operational_repository.release_reserved_payment(
            reservation_id=reservation.reservation_id, user_id=task.user_id
        )
    stored = operational_repository.get(task_id=task.task_id, user_id=task.user_id)
    assert stored.pending_units == 30000


def test_dynamodb_submitted_payment_cannot_release(
    operational_repository: DynamoDBOperationalRepository,
) -> None:
    task, reservation, _ = make_submitted_payment(operational_repository)
    with pytest.raises(FinancialExecutionBlockedError):
        operational_repository.release_reserved_payment(
            reservation_id=reservation.reservation_id, user_id=task.user_id
        )
    stored = operational_repository.get(task_id=task.task_id, user_id=task.user_id)
    assert stored.pending_units == 30000
    assert stored.confirmed_units == 0


def test_dynamodb_pending_payment_blocks_execution(
    operational_repository: DynamoDBOperationalRepository,
) -> None:
    task, reservation, _ = make_submitted_payment(operational_repository)
    pending = operational_repository.mark_reserved_payment_pending(
        reservation_id=reservation.reservation_id, user_id=task.user_id
    )
    assert pending.status == "PENDING"
    stored = operational_repository.get(task_id=task.task_id, user_id=task.user_id)
    assert stored.status is TaskStatus.BLOCKED
    assert stored.pending_units == 30000
    assert stored.confirmed_units == 0
    second = make_running_task(operational_repository, user_id="user-b")
    with pytest.raises(FinancialExecutionBlockedError):
        operational_repository.reserve(
            task_id=second.task_id, user_id=second.user_id, amount_units=20000
        )


def test_dynamodb_reconcile_expired_payment(
    operational_repository: DynamoDBOperationalRepository,
) -> None:
    task, reservation, payment = make_submitted_payment(operational_repository)

    operational_repository.mark_reserved_payment_pending(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
    )

    rpc = Mock(
        side_effect=[
            hex(84532),
            {
                "number": hex(100),
                "timestamp": hex(payment.valid_before + 1),
                "hash": "0x" + "44" * 32,
            },
            "0x" + "00" * 32,
        ]
    )

    expired = operational_repository.reconcile_reserved_payment(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
        rpc_call=rpc,
    )

    assert expired.status == "EXPIRED"
    assert rpc.call_count == 3

    stored = operational_repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.status is TaskStatus.BLOCKED
    assert stored.pending_units == 0
    assert stored.confirmed_units == 0
    assert stored.available_units == 50000

    released = operational_repository.get_reservation(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
    )

    assert released.status is ReservationStatus.RELEASED

    second = make_running_task(
        operational_repository,
        user_id="user-b",
    )

    new_reservation = operational_repository.reserve(
        task_id=second.task_id,
        user_id=second.user_id,
        amount_units=20000,
    )

    assert new_reservation.status is ReservationStatus.RESERVED


@pytest.mark.parametrize(
    "failure",
    ["not_expired", "used", "rpc_timeout"],
)
def test_dynamodb_invalid_reconciliation_preserves_budget(
    operational_repository: DynamoDBOperationalRepository,
    failure: str,
) -> None:
    task, reservation, payment = make_submitted_payment(operational_repository)

    pending = operational_repository.mark_reserved_payment_pending(
        reservation_id=reservation.reservation_id,
        user_id=task.user_id,
    )

    timestamp = payment.valid_before + 1
    authorization = "0x" + "00" * 32

    if failure == "not_expired":
        timestamp = payment.valid_before

    if failure == "used":
        authorization = "0x" + "00" * 31 + "01"

    rpc = Mock(
        side_effect=[
            hex(84532),
            {
                "number": hex(100),
                "timestamp": hex(timestamp),
                "hash": "0x" + "44" * 32,
            },
            authorization,
        ]
    )

    if failure == "rpc_timeout":
        rpc.side_effect = TimeoutError("RPC unavailable.")

    with pytest.raises((PaymentReconciliationError, TimeoutError)):
        operational_repository.reconcile_reserved_payment(
            reservation_id=reservation.reservation_id,
            user_id=task.user_id,
            rpc_call=rpc,
        )

    stored = operational_repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.status is TaskStatus.BLOCKED
    assert stored.pending_units == 30000
    assert stored.confirmed_units == 0

    history = operational_repository.list_task_payments(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert history == [pending]

    second = make_running_task(
        operational_repository,
        user_id="user-b",
    )

    with pytest.raises(FinancialExecutionBlockedError):
        operational_repository.reserve(
            task_id=second.task_id,
            user_id=second.user_id,
            amount_units=20000,
        )


def test_dynamodb_concurrent_confirmations(
    operational_repository: DynamoDBOperationalRepository,
) -> None:
    task, reservation, payment = make_submitted_payment(operational_repository)

    barrier = Barrier(2)

    def confirm() -> bool:
        barrier.wait(timeout=10)

        try:
            operational_repository.confirm_reserved_payment(
                reservation_id=reservation.reservation_id,
                user_id=task.user_id,
                raw_receipt=make_receipt(payment),
            )
        except (ReservationError, PaymentTraceError):
            return False

        return True

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: confirm(), range(2)))

    assert results.count(True) == 1
    assert results.count(False) == 1

    stored = operational_repository.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert stored.confirmed_units == 30000
    assert stored.pending_units == 0
    assert stored.available_units == 20000


def test_dynamodb_duplicate_transaction_rolls_back(
    operational_repository: DynamoDBOperationalRepository,
) -> None:
    first, reservation, payment = make_submitted_payment(operational_repository)

    receipt = make_receipt(payment)

    operational_repository.confirm_reserved_payment(
        reservation_id=reservation.reservation_id,
        user_id=first.user_id,
        raw_receipt=receipt,
    )

    operational_repository.complete_payment_delivery(
        reservation_id=reservation.reservation_id,
        user_id=first.user_id,
    )

    second, second_reservation, second_payment = make_submitted_payment(
        operational_repository
    )

    with pytest.raises(FinancialExecutionBlockedError):
        operational_repository.confirm_reserved_payment(
            reservation_id=second_reservation.reservation_id,
            user_id=second.user_id,
            raw_receipt=receipt,
        )

    stored = operational_repository.get(
        task_id=second.task_id,
        user_id=second.user_id,
    )

    assert stored.confirmed_units == 0
    assert stored.pending_units == 30000

    history = operational_repository.list_task_payments(
        task_id=second.task_id,
        user_id=second.user_id,
    )

    assert history == [second_payment]

    active = operational_repository.get_reservation(
        reservation_id=second_reservation.reservation_id,
        user_id=second.user_id,
    )

    assert active.status is ReservationStatus.RESERVED


def test_dynamodb_stale_lock_cannot_modify_new_reservation(
    operational_repository: DynamoDBOperationalRepository,
) -> None:
    task = make_running_task(operational_repository)

    first = operational_repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=30000,
    )

    old_lock = operational_repository._read_item(operational_repository._lock_key())

    assert old_lock is not None

    operational_repository.release_reserved_payment(
        reservation_id=first.reservation_id,
        user_id=task.user_id,
    )

    second = operational_repository.reserve(
        task_id=task.task_id,
        user_id=task.user_id,
        amount_units=20000,
    )

    new_lock = operational_repository._read_item(operational_repository._lock_key())

    assert new_lock is not None
    assert old_lock["version"] == new_lock["version"]

    with pytest.raises(FinancialExecutionBlockedError):
        operational_repository._financial_transaction(
            [
                operational_repository._versioned_put(
                    old_lock,
                    old_lock,
                )
            ]
        )

    with pytest.raises(FinancialExecutionBlockedError):
        operational_repository._financial_transaction(
            [operational_repository._version_check(old_lock)]
        )

    current_lock = operational_repository._read_item(operational_repository._lock_key())

    assert current_lock == new_lock

    stored = operational_repository.get_reservation(
        reservation_id=second.reservation_id,
        user_id=task.user_id,
    )

    assert stored.status is ReservationStatus.RESERVED


@pytest.fixture
def consultation_repository(
    dynamodb_client: Any,
    table_name: str,
) -> DynamoDBOperationalRepository:
    return DynamoDBOperationalRepository(
        client=dynamodb_client,
        table_name=table_name,
    )


def test_paid_consultation_claim_survives_restart(
    consultation_repository: DynamoDBOperationalRepository,
    dynamodb_client: Any,
    table_name: str,
) -> None:
    repository = consultation_repository
    task = repository.create(make_task())

    repository.transition(
        task_id=task.task_id,
        user_id=task.user_id,
        target=TaskStatus.RUNNING,
    )

    url = (
        "https://seller.example.com/bilheteria/cotacoes"
        "?attractionId=mercado-modelo&groupSize=4"
    )

    repository.claim_paid_consultation(
        task_id=task.task_id,
        user_id=task.user_id,
        url=url,
    )

    restarted = DynamoDBOperationalRepository(
        client=dynamodb_client,
        table_name=table_name,
    )

    with pytest.raises(FinancialExecutionBlockedError):
        restarted.claim_paid_consultation(
            task_id=task.task_id,
            user_id=task.user_id,
            url=url,
        )

    current = restarted.get(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    assert current.confirmed_units == 0
    assert current.pending_units == 0


def test_paid_consultation_query_order_cannot_bypass_claim(
    consultation_repository: DynamoDBOperationalRepository,
) -> None:
    repository = consultation_repository
    task = repository.create(make_task())

    repository.transition(
        task_id=task.task_id,
        user_id=task.user_id,
        target=TaskStatus.RUNNING,
    )

    base = "https://seller.example.com/bilheteria/cotacoes"

    repository.claim_paid_consultation(
        task_id=task.task_id,
        user_id=task.user_id,
        url=f"{base}?attractionId=mercado-modelo&groupSize=4",
    )

    with pytest.raises(FinancialExecutionBlockedError):
        repository.claim_paid_consultation(
            task_id=task.task_id,
            user_id=task.user_id,
            url=f"{base}?groupSize=4&attractionId=mercado-modelo",
        )


def test_concurrent_paid_consultation_claims(
    consultation_repository: DynamoDBOperationalRepository,
) -> None:
    repository = consultation_repository
    task = repository.create(make_task())

    repository.transition(
        task_id=task.task_id,
        user_id=task.user_id,
        target=TaskStatus.RUNNING,
    )

    barrier = Barrier(2)

    def claim() -> bool:
        barrier.wait(timeout=10)

        try:
            repository.claim_paid_consultation(
                task_id=task.task_id,
                user_id=task.user_id,
                url=("https://seller.example.com/bilheteria/cotacoes?groupSize=4"),
            )
        except FinancialExecutionBlockedError:
            return False

        return True

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(claim)
        second = executor.submit(claim)

        results = [
            first.result(timeout=20),
            second.result(timeout=20),
        ]

    assert sorted(results) == [False, True]


@pytest.mark.parametrize(
    "running,authorized",
    [
        (False, True),
        (True, False),
    ],
)
def test_paid_consultation_requires_authorized_running_task(
    consultation_repository: DynamoDBOperationalRepository,
    running: bool,
    authorized: bool,
) -> None:
    repository = consultation_repository
    task = repository.create(make_task())

    if running:
        repository.transition(
            task_id=task.task_id,
            user_id=task.user_id,
            target=TaskStatus.RUNNING,
        )

    user_id = task.user_id if authorized else "other-user"

    with pytest.raises(FinancialExecutionBlockedError):
        repository.claim_paid_consultation(
            task_id=task.task_id,
            user_id=user_id,
            url=("https://seller.example.com/bilheteria/cotacoes"),
        )


def test_agent_invocation_claim_survives_restart(
    dynamodb_client: Any,
    table_name: str,
) -> None:
    repository = DynamoDBOperationalRepository(
        client=dynamodb_client,
        table_name=table_name,
    )

    task = repository.create(make_task())

    repository.transition(
        task_id=task.task_id,
        user_id=task.user_id,
        target=TaskStatus.RUNNING,
    )

    repository.claim_agent_invocation(
        task_id=task.task_id,
        user_id=task.user_id,
    )

    restarted = DynamoDBOperationalRepository(
        client=dynamodb_client,
        table_name=table_name,
    )

    with pytest.raises(TaskRepositoryError):
        restarted.claim_agent_invocation(
            task_id=task.task_id,
            user_id=task.user_id,
        )


def test_concurrent_agent_invocation_claims(
    dynamodb_client: Any,
    table_name: str,
) -> None:
    repository = DynamoDBOperationalRepository(
        client=dynamodb_client,
        table_name=table_name,
    )

    task = repository.create(make_task())

    repository.transition(
        task_id=task.task_id,
        user_id=task.user_id,
        target=TaskStatus.RUNNING,
    )

    barrier = Barrier(2)

    def claim() -> bool:
        barrier.wait(timeout=10)

        try:
            repository.claim_agent_invocation(
                task_id=task.task_id,
                user_id=task.user_id,
            )
        except TaskRepositoryError:
            return False

        return True

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(claim)
        second = executor.submit(claim)

        results = [
            first.result(timeout=15),
            second.result(timeout=15),
        ]

    assert sorted(results) == [False, True]


@pytest.mark.parametrize(
    ("running", "authorized"),
    [
        (False, True),
        (True, False),
    ],
)
def test_agent_invocation_requires_authorized_running_task(
    dynamodb_client: Any,
    table_name: str,
    running: bool,
    authorized: bool,
) -> None:
    repository = DynamoDBOperationalRepository(
        client=dynamodb_client,
        table_name=table_name,
    )

    task = repository.create(make_task())

    if running:
        repository.transition(
            task_id=task.task_id,
            user_id=task.user_id,
            target=TaskStatus.RUNNING,
        )

    user_id = task.user_id if authorized else "unauthorized-user"

    with pytest.raises(
        (TaskRepositoryError, TaskNotFoundError),
    ):
        repository.claim_agent_invocation(
            task_id=task.task_id,
            user_id=user_id,
        )
