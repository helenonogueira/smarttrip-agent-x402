"""Task management endpoints for the SmartTrip Buyer."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from buyer.api.dependencies import (
    get_current_user,
    get_execution_service,
    get_repository,
)
from buyer.api.schemas import (
    CreateTaskRequest,
    ExecuteTaskResponse,
    PaymentResponse,
    TaskResponse,
)
from buyer.services.agent_execution import AgentExecutionService
from buyer.services.repository_protocol import OperationalRepositoryProtocol
from buyer.services.task_models import Task, TaskStateError
from buyer.services.task_repository import TaskNotFoundError

router = APIRouter(
    prefix="/tasks",
    tags=["Tasks"],
)


RepositoryDependency = Annotated[
    OperationalRepositoryProtocol,
    Depends(get_repository),
]

UserDependency = Annotated[
    str,
    Depends(get_current_user),
]

ExecutionDependency = Annotated[
    AgentExecutionService,
    Depends(get_execution_service),
]


@router.post(
    "",
    response_model=TaskResponse,
    status_code=201,
)
def create_task(
    body: CreateTaskRequest,
    user_id: UserDependency,
    repository: RepositoryDependency,
) -> TaskResponse:
    """Create a task with an immutable authorized budget."""

    task = Task.create(
        user_id=user_id,
        prompt=body.prompt,
        budget_limit_units=body.budget_limit_units,
    )

    created = repository.create(task)

    return TaskResponse.from_task(created)


@router.get(
    "",
    response_model=list[TaskResponse],
)
def list_tasks(
    user_id: UserDependency,
    repository: RepositoryDependency,
) -> list[TaskResponse]:
    """List tasks belonging to the current user."""

    tasks = repository.list_for_user(
        user_id=user_id,
    )

    return [TaskResponse.from_task(task) for task in tasks]


@router.get(
    "/{task_id}",
    response_model=TaskResponse,
)
def get_task(
    task_id: str,
    user_id: UserDependency,
    repository: RepositoryDependency,
) -> TaskResponse:
    """Retrieve a task belonging to the current user."""

    try:
        task = repository.get(
            task_id=task_id,
            user_id=user_id,
        )

    except TaskNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail="Task not found.",
        ) from exc

    return TaskResponse.from_task(task)


@router.get(
    "/{task_id}/payments",
    response_model=list[PaymentResponse],
)
def list_task_payments(
    task_id: str,
    user_id: UserDependency,
    repository: RepositoryDependency,
) -> list[PaymentResponse]:
    """Return the financial history of an authorized task."""

    try:
        payments = repository.list_task_payments(
            task_id=task_id,
            user_id=user_id,
        )

    except TaskNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail="Task not found.",
        ) from exc

    return [PaymentResponse.from_payment(payment) for payment in payments]


@router.post(
    "/{task_id}/execute",
    response_model=ExecuteTaskResponse,
)
def execute_task(
    task_id: str,
    user_id: UserDependency,
    execution_service: ExecutionDependency,
) -> ExecuteTaskResponse:
    """Execute an authorized task once."""

    try:
        result = execution_service.execute(
            task_id=task_id,
            user_id=user_id,
        )

    except TaskNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail="Task not found.",
        ) from exc

    except TaskStateError as exc:
        raise HTTPException(
            status_code=409,
            detail="Task cannot be executed in its current state.",
        ) from exc

    return ExecuteTaskResponse(
        task=TaskResponse.from_task(result.task),
        recommendation=result.recommendation,
        payments=[PaymentResponse.from_payment(payment) for payment in result.payments],
    )
