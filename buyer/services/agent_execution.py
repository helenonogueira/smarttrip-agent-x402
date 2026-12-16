"""Execute SmartTrip agents while preserving task financial invariants."""

from collections.abc import Callable
from dataclasses import dataclass
from logging import getLogger

from buyer.services.payment_trace import PaymentTrace
from buyer.services.repository_protocol import OperationalRepositoryProtocol
from buyer.services.reservation_models import FinancialExecutionBlockedError
from buyer.services.task_models import Task, TaskStateError, TaskStatus
from buyer.services.x402_client import UnresolvedPaymentError

logger = getLogger(__name__)

AgentRunner = Callable[[Task], str]


@dataclass(frozen=True, slots=True)
class AgentExecutionResult:
    """Agent recommendation and authoritative financial state."""

    task: Task
    recommendation: str | None
    payments: list[PaymentTrace]


class AgentExecutionService:
    """Coordinate a single execution of an authorized task."""

    def __init__(
        self,
        *,
        repository: OperationalRepositoryProtocol,
        runner: AgentRunner,
    ) -> None:
        self._repository = repository
        self._runner = runner

    def execute(
        self,
        *,
        task_id: str,
        user_id: str,
    ) -> AgentExecutionResult:
        """Execute a task once and return its persisted financial state."""

        task = self._repository.transition(
            task_id=task_id,
            user_id=user_id,
            target=TaskStatus.RUNNING,
        )

        recommendation: str | None = None

        try:
            response = self._runner(task)

            if not isinstance(response, str) or not response.strip():
                raise ValueError("Agent returned an empty recommendation.")

            recommendation = response.strip()

        except UnresolvedPaymentError:
            logger.warning(
                "Financial verification required for task %s.",
                task_id,
            )

            current = self._finalize(
                task_id=task_id,
                user_id=user_id,
                target=TaskStatus.BLOCKED,
            )

        except Exception:
            logger.warning(
                "Agent execution failed for task %s.",
                task_id,
            )

            current = self._finalize(
                task_id=task_id,
                user_id=user_id,
                target=TaskStatus.FAILED,
            )

        else:
            current = self._finalize(
                task_id=task_id,
                user_id=user_id,
                target=TaskStatus.COMPLETED,
            )

        if current.status is not TaskStatus.COMPLETED:
            recommendation = None

        payments = self._repository.list_task_payments(
            task_id=task_id,
            user_id=user_id,
        )

        return AgentExecutionResult(
            task=current,
            recommendation=recommendation,
            payments=payments,
        )

    def _finalize(
        self,
        *,
        task_id: str,
        user_id: str,
        target: TaskStatus,
    ) -> Task:
        """Finalize a task without discarding unresolved financial state."""

        current = self._repository.get(
            task_id=task_id,
            user_id=user_id,
        )

        if current.status is not TaskStatus.RUNNING:
            return current

        if current.pending_units:
            target = TaskStatus.BLOCKED

        try:
            return self._repository.transition(
                task_id=task_id,
                user_id=user_id,
                target=target,
            )

        except (FinancialExecutionBlockedError, TaskStateError):
            current = self._repository.get(
                task_id=task_id,
                user_id=user_id,
            )

            if current.status is not TaskStatus.RUNNING:
                return current

            return self._repository.transition(
                task_id=task_id,
                user_id=user_id,
                target=TaskStatus.BLOCKED,
            )
