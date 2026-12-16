"""DynamoDB persistence for SmartTrip task snapshots."""

from typing import Any

from botocore.exceptions import ClientError

from buyer.services.task_models import Task, TaskStatus
from buyer.services.task_repository import (
    TaskNotFoundError,
    TaskRepositoryError,
)


class DynamoDBTaskRepository:
    """Persistent task storage using DynamoDB."""

    def __init__(
        self,
        *,
        client: Any,
        table_name: str,
    ) -> None:
        if not table_name.strip():
            raise ValueError("DynamoDB table name is required.")

        self._client = client
        self._table_name = table_name

    @staticmethod
    def _task_key(task_id: str) -> dict[str, Any]:
        return {
            "pk": {"S": f"TASK#{task_id}"},
            "sk": {"S": "METADATA"},
        }

    @classmethod
    def _task_item(cls, task: Task) -> dict[str, Any]:
        return {
            **cls._task_key(task.task_id),
            "entity": {"S": "TASK"},
            "task_id": {"S": task.task_id},
            "user_id": {"S": task.user_id},
            "prompt": {"S": task.prompt},
            "status": {"S": task.status.value},
            "budget_limit_units": {"N": str(task.budget_limit_units)},
            "confirmed_units": {"N": str(task.confirmed_units)},
            "pending_units": {"N": str(task.pending_units)},
            "created_at": {"N": str(task.created_at)},
            "updated_at": {"N": str(task.updated_at)},
            "version": {"N": "0"},
        }

    @staticmethod
    def _to_task(item: dict[str, Any]) -> Task:
        return Task(
            task_id=item["task_id"]["S"],
            user_id=item["user_id"]["S"],
            prompt=item["prompt"]["S"],
            status=TaskStatus(item["status"]["S"]),
            budget_limit_units=int(item["budget_limit_units"]["N"]),
            confirmed_units=int(item["confirmed_units"]["N"]),
            pending_units=int(item["pending_units"]["N"]),
            created_at=int(item["created_at"]["N"]),
            updated_at=int(item["updated_at"]["N"]),
        )

    def create(self, task: Task) -> Task:
        """Atomically create a task and its ownership reference."""

        if task.status is not TaskStatus.CREATED:
            raise TaskRepositoryError("Only new tasks can be created.")

        user_reference = {
            "pk": {"S": f"USER#{task.user_id}"},
            "sk": {"S": f"TASK#{task.task_id}"},
            "entity": {"S": "USER_TASK"},
            "task_id": {"S": task.task_id},
            "user_id": {"S": task.user_id},
        }

        try:
            self._client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._table_name,
                            "Item": self._task_item(task),
                            "ConditionExpression": ("attribute_not_exists(pk)"),
                        }
                    },
                    {
                        "Put": {
                            "TableName": self._table_name,
                            "Item": user_reference,
                            "ConditionExpression": ("attribute_not_exists(pk)"),
                        }
                    },
                ]
            )
        except ClientError as exc:
            raise TaskRepositoryError("Unable to create task.") from exc

        return task

    def _get_owned_item(
        self,
        *,
        task_id: str,
        user_id: str,
    ) -> dict[str, Any]:
        """Retrieve a strongly consistent, user-owned task."""

        try:
            response = self._client.get_item(
                TableName=self._table_name,
                Key=self._task_key(task_id),
                ConsistentRead=True,
            )
        except ClientError as exc:
            raise TaskRepositoryError("Unable to retrieve task.") from exc

        item: dict[str, Any] | None = response.get("Item")

        if item is None or item.get("user_id", {}).get("S") != user_id:
            raise TaskNotFoundError("Task not found.")

        return item

    def get(
        self,
        *,
        task_id: str,
        user_id: str,
    ) -> Task:
        """Return a task belonging to the specified user."""

        item = self._get_owned_item(
            task_id=task_id,
            user_id=user_id,
        )

        return self._to_task(item)

    def list_for_user(
        self,
        *,
        user_id: str,
    ) -> list[Task]:
        """Return tasks belonging exclusively to one user."""

        tasks: list[Task] = []

        parameters: dict[str, Any] = {
            "TableName": self._table_name,
            "KeyConditionExpression": ("pk = :pk AND begins_with(sk, :prefix)"),
            "ExpressionAttributeValues": {
                ":pk": {"S": f"USER#{user_id}"},
                ":prefix": {"S": "TASK#"},
            },
            "ConsistentRead": True,
        }

        while True:
            try:
                response = self._client.query(**parameters)
            except ClientError as exc:
                raise TaskRepositoryError("Unable to list user tasks.") from exc

            for item in response.get("Items", []):
                tasks.append(
                    self.get(
                        task_id=item["task_id"]["S"],
                        user_id=user_id,
                    )
                )

            last_key = response.get("LastEvaluatedKey")

            if not last_key:
                break

            parameters["ExclusiveStartKey"] = last_key

        return sorted(
            tasks,
            key=lambda task: (
                task.created_at,
                task.task_id,
            ),
            reverse=True,
        )

    def claim_agent_invocation(
        self,
        *,
        task_id: str,
        user_id: str,
    ) -> None:
        """Persist an exclusive claim for a runtime invocation."""

        task = self.get(
            task_id=task_id,
            user_id=user_id,
        )

        if task.status is not TaskStatus.RUNNING:
            raise TaskRepositoryError("Agent invocation requires a running task.")

        try:
            self._client.put_item(
                TableName=self._table_name,
                Item={
                    "pk": {"S": f"INVOCATION#{task_id}"},
                    "sk": {"S": "CLAIM"},
                    "entity": {"S": "AGENT_INVOCATION"},
                    "task_id": {"S": task_id},
                    "user_id": {"S": user_id},
                },
                ConditionExpression="attribute_not_exists(pk)",
            )

        except ClientError as exc:
            raise TaskRepositoryError(
                "Agent invocation could not be claimed safely."
            ) from exc
