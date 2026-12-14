"""Request and response contracts for the SmartTrip API."""

from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from buyer.services.payment_trace import PaymentTrace
from buyer.services.task_models import (
    DEFAULT_BUDGET_UNITS,
    MAX_PROMPT_LENGTH,
    Task,
    TaskStatus,
)

MAX_API_BUDGET_UNITS = 50_000


class CreateTaskRequest(BaseModel):
    """Request to create a task with an authorized budget."""

    model_config = ConfigDict(
        extra="forbid",
        strict=True,
    )

    prompt: str = Field(
        min_length=1,
        max_length=MAX_PROMPT_LENGTH,
    )

    budget_limit_units: int = Field(
        default=DEFAULT_BUDGET_UNITS,
        ge=0,
        le=MAX_API_BUDGET_UNITS,
        description="Maximum authorized spending in USDC base units.",
    )

    @field_validator("prompt")
    @classmethod
    def validate_prompt(cls, value: str) -> str:
        value = value.strip()

        if not value:
            raise ValueError("Prompt cannot be empty.")

        return value


class TaskResponse(BaseModel):
    """Public representation of a task and its financial state."""

    task_id: str
    prompt: str
    status: TaskStatus
    budget_limit_units: int
    confirmed_units: int
    pending_units: int
    available_units: int
    created_at: int
    updated_at: int

    @classmethod
    def from_task(cls, task: Task) -> "TaskResponse":
        """Convert a domain task into an API response."""

        return cls(
            task_id=task.task_id,
            prompt=task.prompt,
            status=task.status,
            budget_limit_units=task.budget_limit_units,
            confirmed_units=task.confirmed_units,
            pending_units=task.pending_units,
            available_units=task.available_units,
            created_at=task.created_at,
            updated_at=task.updated_at,
        )


class PaymentResponse(BaseModel):
    """Public financial history entry."""

    payment_id: str
    service: str
    amount_units: int
    status: str
    network: str
    transaction_hash: str | None
    created_at: int
    updated_at: int

    @classmethod
    def from_payment(
        cls,
        payment: PaymentTrace,
    ) -> "PaymentResponse":
        """Convert an internal payment into a public response."""

        return cls(
            payment_id=payment.payment_id,
            service=urlsplit(payment.resource_url).path,
            amount_units=payment.amount_units,
            status=payment.status,
            network=payment.network,
            transaction_hash=payment.transaction_hash,
            created_at=payment.created_at,
            updated_at=payment.updated_at,
        )


class ExecuteTaskResponse(BaseModel):
    """Agent execution result with authoritative financial information."""

    task: TaskResponse
    recommendation: str | None
    payments: list[PaymentResponse]
