"""Domain models for SmartTrip tasks and financial state."""

from dataclasses import dataclass, replace
from enum import StrEnum
from time import time
from uuid import uuid4

DEFAULT_BUDGET_UNITS = 50_000
MAX_BUDGET_UNITS = 2**63 - 1
MAX_PROMPT_LENGTH = 10_000
MAX_USER_ID_LENGTH = 128


class TaskStatus(StrEnum):
    """Supported task execution states."""

    CREATED = "CREATED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"


class TaskStateError(ValueError):
    """Raised when a task state transition is invalid."""


@dataclass(frozen=True, slots=True)
class Task:
    """Immutable snapshot of a task and its financial state."""

    task_id: str
    user_id: str
    prompt: str
    status: TaskStatus
    budget_limit_units: int
    confirmed_units: int
    pending_units: int
    created_at: int
    updated_at: int

    def __post_init__(self) -> None:
        if not isinstance(self.task_id, str) or not self.task_id.strip():
            raise ValueError("Invalid task identifier.")

        if (
            not isinstance(self.user_id, str)
            or not self.user_id.strip()
            or len(self.user_id) > MAX_USER_ID_LENGTH
        ):
            raise ValueError("Invalid user identifier.")

        if (
            not isinstance(self.prompt, str)
            or not self.prompt.strip()
            or len(self.prompt) > MAX_PROMPT_LENGTH
        ):
            raise ValueError("Invalid task prompt.")

        if not isinstance(self.status, TaskStatus):
            raise ValueError("Invalid task status.")

        if (
            type(self.budget_limit_units) is not int
            or not 0 <= self.budget_limit_units <= MAX_BUDGET_UNITS
        ):
            raise ValueError("Invalid task budget.")

        for amount in (self.confirmed_units, self.pending_units):
            if type(amount) is not int or amount < 0:
                raise ValueError("Invalid financial amount.")

        if self.confirmed_units + self.pending_units > self.budget_limit_units:
            raise ValueError("Task budget exceeded.")

        if (
            type(self.created_at) is not int
            or type(self.updated_at) is not int
            or self.created_at <= 0
            or self.updated_at < self.created_at
        ):
            raise ValueError("Invalid task timestamps.")

        if self.status is TaskStatus.CREATED and (
            self.confirmed_units or self.pending_units
        ):
            raise ValueError("Unstarted task cannot contain spending.")

        if (
            self.status in (TaskStatus.COMPLETED, TaskStatus.FAILED)
            and self.pending_units
        ):
            raise ValueError("Unresolved task spending.")

    @property
    def available_units(self) -> int:
        """Return the remaining unreserved budget."""

        return self.budget_limit_units - self.confirmed_units - self.pending_units

    @classmethod
    def create(
        cls,
        *,
        user_id: str,
        prompt: str,
        budget_limit_units: int = DEFAULT_BUDGET_UNITS,
    ) -> "Task":
        """Create a task with an authorized initial budget."""

        now = int(time())

        return cls(
            task_id=uuid4().hex,
            user_id=user_id,
            prompt=prompt,
            status=TaskStatus.CREATED,
            budget_limit_units=budget_limit_units,
            confirmed_units=0,
            pending_units=0,
            created_at=now,
            updated_at=now,
        )

    def transition(self, target: TaskStatus) -> "Task":
        """Return a new snapshot after a valid state transition."""

        if not isinstance(target, TaskStatus):
            raise TaskStateError("Invalid target task status.")

        allowed = {
            TaskStatus.CREATED: frozenset({TaskStatus.RUNNING}),
            TaskStatus.RUNNING: frozenset(
                {
                    TaskStatus.COMPLETED,
                    TaskStatus.FAILED,
                    TaskStatus.BLOCKED,
                }
            ),
        }

        if target not in allowed.get(self.status, frozenset()):
            raise TaskStateError("Invalid task state transition.")

        if self.pending_units and target in (
            TaskStatus.COMPLETED,
            TaskStatus.FAILED,
        ):
            raise TaskStateError("Task has unresolved spending.")

        return replace(
            self,
            status=target,
            updated_at=max(self.updated_at, int(time())),
        )
