"""SQLite persistence for SmartTrip tasks."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from buyer.services.task_models import Task, TaskStatus

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY NOT NULL,
    user_id TEXT NOT NULL,
    prompt TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN (
            'CREATED',
            'RUNNING',
            'COMPLETED',
            'FAILED',
            'BLOCKED'
        )
    ),
    budget_limit_units INTEGER NOT NULL CHECK (
        budget_limit_units >= 0
    ),
    confirmed_units INTEGER NOT NULL CHECK (
        confirmed_units >= 0
    ),
    pending_units INTEGER NOT NULL CHECK (
        pending_units >= 0
    ),
    created_at INTEGER NOT NULL CHECK (
        created_at > 0
    ),
    updated_at INTEGER NOT NULL CHECK (
        updated_at >= created_at
    ),
    CHECK (
        confirmed_units <= budget_limit_units - pending_units
    ),
    CHECK (
        status != 'CREATED'
        OR (confirmed_units = 0 AND pending_units = 0)
    ),
    CHECK (
        status NOT IN ('COMPLETED', 'FAILED')
        OR pending_units = 0
    )
) STRICT
"""


class TaskRepositoryError(RuntimeError):
    """Raised when task persistence fails."""


class TaskNotFoundError(TaskRepositoryError):
    """Raised when a task is unavailable to the requesting user."""


class TaskRepository:
    """Persistent storage for task snapshots."""

    def __init__(self, database_path: Path) -> None:
        self._database_path = database_path

        self._database_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        self._initialize()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(
            self._database_path,
            timeout=10,
        )

        connection.row_factory = sqlite3.Row

        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA synchronous = FULL")

            with connection:
                yield connection

        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")

            version = connection.execute("PRAGMA user_version").fetchone()[0]

            tables = {
                row["name"]
                for row in connection.execute(
                    """
                    SELECT name
                    FROM sqlite_master
                    WHERE type = 'table'
                    AND name NOT LIKE 'sqlite_%'
                    """
                )
            }

            if version == 0:
                if tables:
                    raise TaskRepositoryError("Unexpected existing database schema.")

                connection.execute(SCHEMA)
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

            elif version == SCHEMA_VERSION:
                if tables != {"tasks"}:
                    raise TaskRepositoryError("Invalid task database schema.")

            else:
                raise TaskRepositoryError("Unsupported task database version.")

    @staticmethod
    def _to_task(row: sqlite3.Row) -> Task:
        return Task(
            task_id=row["task_id"],
            user_id=row["user_id"],
            prompt=row["prompt"],
            status=TaskStatus(row["status"]),
            budget_limit_units=row["budget_limit_units"],
            confirmed_units=row["confirmed_units"],
            pending_units=row["pending_units"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def create(self, task: Task) -> Task:
        """Persist a new task without replacing existing records."""

        if task.status is not TaskStatus.CREATED:
            raise TaskRepositoryError("Only new tasks can be created.")

        try:
            with self._connection() as connection:
                connection.execute(
                    """
                    INSERT INTO tasks (
                        task_id,
                        user_id,
                        prompt,
                        status,
                        budget_limit_units,
                        confirmed_units,
                        pending_units,
                        created_at,
                        updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        task.task_id,
                        task.user_id,
                        task.prompt,
                        task.status.value,
                        task.budget_limit_units,
                        task.confirmed_units,
                        task.pending_units,
                        task.created_at,
                        task.updated_at,
                    ),
                )

        except sqlite3.IntegrityError as exc:
            raise TaskRepositoryError("Unable to create task.") from exc

        return task

    def get(self, *, task_id: str, user_id: str) -> Task:
        """Retrieve a task belonging to the specified user."""

        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT *
                FROM tasks
                WHERE task_id = ?
                AND user_id = ?
                """,
                (task_id, user_id),
            ).fetchone()

        if row is None:
            raise TaskNotFoundError("Task not found.")

        return self._to_task(row)

    def list_for_user(self, *, user_id: str) -> list[Task]:
        """Return only tasks belonging to the specified user."""

        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT *
                FROM tasks
                WHERE user_id = ?
                ORDER BY created_at DESC, task_id DESC
                """,
                (user_id,),
            ).fetchall()

        return [self._to_task(row) for row in rows]

    def transition(
        self,
        *,
        task_id: str,
        user_id: str,
        target: TaskStatus,
    ) -> Task:
        """Atomically transition a task to an allowed state."""

        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")

            row = connection.execute(
                """
                SELECT *
                FROM tasks
                WHERE task_id = ?
                AND user_id = ?
                """,
                (task_id, user_id),
            ).fetchone()

            if row is None:
                raise TaskNotFoundError("Task not found.")

            current = self._to_task(row)
            updated = current.transition(target)

            cursor = connection.execute(
                """
                UPDATE tasks
                SET status = ?,
                    updated_at = ?
                WHERE task_id = ?
                AND user_id = ?
                AND status = ?
                """,
                (
                    updated.status.value,
                    updated.updated_at,
                    current.task_id,
                    current.user_id,
                    current.status.value,
                ),
            )

            if cursor.rowcount != 1:
                raise TaskRepositoryError("Unable to transition task.")

        return updated
