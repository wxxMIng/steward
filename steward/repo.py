"""
Repository abstraction — tasks storage backend interface.

`TaskRepository` is the abstract base. Currently implemented:
  - SqliteTaskRepository: local dev, single-agent, zero deps
  - (future) GaussDB via psycopg2 with the same interface

Migration path:
  1. Set STEWARD_DB_DRIVER=gauss
  2. Set STEWARD_DB_DSN=host=... dbname=steward user=...
  3. Factory weaves the right implementation automatically
"""

from __future__ import annotations

import abc
import json
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Optional

from .config import STEWARD_DB_PATH
from .models import (
    Task,
    TaskState,
    LockState,
    RetryPolicy,
)


class TaskRepository(abc.ABC):
    """Interface that all storage backends must implement."""

    @abc.abstractmethod
    def create_table(self) -> None:
        """Ensure the schema exists."""

    @abc.abstractmethod
    def insert(self, task: Task) -> Task:
        """Persist a new task."""

    @abc.abstractmethod
    def get(self, task_id: str) -> Optional[Task]:
        """Fetch by ID."""

    @abc.abstractmethod
    def get_by_name(self, name: str) -> Optional[Task]:
        """Fetch by unique name."""

    @abc.abstractmethod
    def update(self, task: Task) -> Task:
        """Update an existing task."""

    @abc.abstractmethod
    def delete(self, task_id: str) -> bool:
        """Delete a task. Returns True if existed."""

    @abc.abstractmethod
    def list_tasks(
        self,
        state: Optional[TaskState] = None,
        type: Optional[str] = None,
        label_filter: Optional[dict[str, str]] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Task]:
        """List tasks with optional filters."""

    @abc.abstractmethod
    def find_due_tasks(self, max_count: int = 10) -> list[Task]:
        """
        Tasks where:
          - state is PENDING or IDLE
          - (type is ONCE and next_run <= now) OR (type is CRON and next_run <= now)
        Used by the scheduler tick.
        """

    @abc.abstractmethod
    def acquire_lock(self, task_id: str, agent_id: str, ttl_seconds: int) -> bool:
        """
        Atomic lock acquisition for multi-agent safety.
        Returns True if this agent acquired the lock.
        """

    @abc.abstractmethod
    def release_lock(self, task_id: str, agent_id: str) -> bool:
        """Release the lock if held by this agent."""

    @abc.abstractmethod
    def update_next_run(self, task_id: str, next_run: Optional[datetime]) -> None:
        """Set next_run for a cron task."""


# ── SQLite Implementation ────────────────────────────────────────────

class SqliteTaskRepository(TaskRepository):
    """
    SQLite-backed repository.

    Thread-safe via connection-per-thread + threading local.
    Lock acquisition uses SQLite's built-in row-level locking
    via UPDATE ... WHERE conditions.
    """

    SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS tasks (
        id              TEXT PRIMARY KEY,
        name            TEXT UNIQUE NOT NULL,
        type            TEXT NOT NULL DEFAULT 'once',
        cron_expression TEXT,
        state           TEXT NOT NULL DEFAULT 'idle',
        prompt          TEXT NOT NULL DEFAULT '',
        skills          TEXT NOT NULL DEFAULT '[]',
        timeout         INTEGER NOT NULL DEFAULT 600,
        delivery_target TEXT,
        retry_policy    TEXT NOT NULL DEFAULT '{"max_retries":3,"backoff_seconds":60,"backoff_multiplier":2.0,"max_backoff":3600}',
        retry_count     INTEGER NOT NULL DEFAULT 0,
        max_concurrent  INTEGER NOT NULL DEFAULT 1,
        lock_state      TEXT NOT NULL DEFAULT 'unlocked',
        lock_holder     TEXT,
        lock_expires_at TEXT,
        labels          TEXT NOT NULL DEFAULT '{}',
        tags            TEXT NOT NULL DEFAULT '[]',
        description     TEXT NOT NULL DEFAULT '',
        next_run        TEXT,
        last_run        TEXT,
        last_duration_ms INTEGER,
        last_error      TEXT,
        run_count       INTEGER NOT NULL DEFAULT 0,
        created_at      TEXT NOT NULL,
        updated_at      TEXT NOT NULL,
        created_by      TEXT
    );

    CREATE INDEX IF NOT EXISTS idx_tasks_state ON tasks(state);
    CREATE INDEX IF NOT EXISTS idx_tasks_next_run ON tasks(next_run);
    CREATE INDEX IF NOT EXISTS idx_tasks_type ON tasks(type);
    CREATE INDEX IF NOT EXISTS idx_tasks_lock_state ON tasks(lock_state);
    """

    def __init__(self, db_path: Optional[str] = None):
        self._db_path = db_path or STEWARD_DB_PATH
        self._local = threading.local()
        self._lock = threading.Lock()  # for schema init
        self._init_done = False

    def _get_conn(self) -> sqlite3.Connection:
        """Get a connection for the current thread."""
        if not hasattr(self._local, "conn") or self._local.conn is None:
            conn = sqlite3.connect(self._db_path)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
        return self._local.conn

    def create_table(self) -> None:
        if self._init_done:
            return
        with self._lock:
            if self._init_done:
                return
            conn = self._get_conn()
            conn.executescript(self.SCHEMA_SQL)
            conn.commit()
            self._init_done = True

    def _row_to_task(self, row: sqlite3.Row) -> Task:
        d = dict(row)
        return Task.from_dict(d)

    def insert(self, task: Task) -> Task:
        conn = self._get_conn()
        d = task.to_dict()
        now = d["created_at"]
        conn.execute(
            """INSERT INTO tasks (
                id, name, type, cron_expression, state,
                prompt, skills, timeout, delivery_target,
                retry_policy, retry_count, max_concurrent,
                lock_state, lock_holder, lock_expires_at,
                labels, tags, description,
                next_run, last_run, last_duration_ms, last_error, run_count,
                created_at, updated_at, created_by
            ) VALUES (
                :id, :name, :type, :cron_expression, :state,
                :prompt, :skills, :timeout, :delivery_target,
                :retry_policy, :retry_count, :max_concurrent,
                :lock_state, :lock_holder, :lock_expires_at,
                :labels, :tags, :description,
                :next_run, :last_run, :last_duration_ms, :last_error, :run_count,
                :created_at, :updated_at, :created_by
            )""",
            d,
        )
        conn.commit()
        return task

    def get(self, task_id: str) -> Optional[Task]:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM tasks WHERE id = ?", (task_id,)
        ).fetchone()
        return self._row_to_task(row) if row else None

    def get_by_name(self, name: str) -> Optional[Task]:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM tasks WHERE name = ?", (name,)
        ).fetchone()
        return self._row_to_task(row) if row else None

    def update(self, task: Task) -> Task:
        conn = self._get_conn()
        d = task.to_dict()
        d["updated_at"] = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """UPDATE tasks SET
                type=:type, cron_expression=:cron_expression,
                state=:state, prompt=:prompt, skills=:skills,
                timeout=:timeout, delivery_target=:delivery_target,
                retry_policy=:retry_policy, retry_count=:retry_count,
                max_concurrent=:max_concurrent,
                lock_state=:lock_state, lock_holder=:lock_holder,
                lock_expires_at=:lock_expires_at,
                labels=:labels, tags=:tags, description=:description,
                next_run=:next_run, last_run=:last_run,
                last_duration_ms=:last_duration_ms, last_error=:last_error,
                run_count=:run_count,
                updated_at=:updated_at, created_by=:created_by
            WHERE id = :id""",
            d,
        )
        conn.commit()
        return task

    def delete(self, task_id: str) -> bool:
        conn = self._get_conn()
        cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        conn.commit()
        return cur.rowcount > 0

    def list_tasks(
        self,
        state: Optional[TaskState] = None,
        type: Optional[str] = None,
        label_filter: Optional[dict[str, str]] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Task]:
        conn = self._get_conn()
        conditions = []
        params: list = []
        if state:
            conditions.append("state = ?")
            params.append(state.value)
        if type:
            conditions.append("type = ?")
            params.append(type)
        # label_filter would require JSON extraction — skip in MVP
        where = ""
        if conditions:
            where = "WHERE " + " AND ".join(conditions)
        rows = conn.execute(
            f"SELECT * FROM tasks {where} ORDER BY updated_at DESC LIMIT ? OFFSET ?",
            params + [limit, offset],
        ).fetchall()
        return [self._row_to_task(r) for r in rows]

    def find_due_tasks(self, max_count: int = 10) -> list[Task]:
        conn = self._get_conn()
        now = datetime.now(timezone.utc).isoformat()
        rows = conn.execute(
            """SELECT * FROM tasks
               WHERE state IN ('pending', 'backoff')
                 AND next_run IS NOT NULL
                 AND next_run <= ?
               ORDER BY next_run ASC
               LIMIT ?""",
            (now, max_count),
        ).fetchall()
        return [self._row_to_task(r) for r in rows]

    def acquire_lock(self, task_id: str, agent_id: str, ttl_seconds: int) -> bool:
        """
        Atomic lock: UPDATE ... WHERE conditions ensure only one agent wins.
        Only acquires if:
          - Task is in a runnable state (pending/running)
          - Lock is currently unlocked OR expired (stale lock recovery)
        """
        conn = self._get_conn()
        now = datetime.now(timezone.utc).isoformat()
        expires = datetime.now(timezone.utc).timestamp() + ttl_seconds
        expires_iso = datetime.fromtimestamp(expires, tz=timezone.utc).isoformat()

        cur = conn.execute(
            """UPDATE tasks
               SET lock_state = 'locked',
                   lock_holder = ?,
                   lock_expires_at = ?,
                   updated_at = ?
               WHERE id = ?
                 AND state IN ('pending', 'running', 'backoff')
                 AND (
                     lock_state = 'unlocked'
                     OR (lock_state = 'locked' AND lock_expires_at IS NOT NULL AND lock_expires_at < ?)
                 )""",
            (agent_id, expires_iso, now, task_id, now),
        )
        conn.commit()
        return cur.rowcount > 0

    def release_lock(self, task_id: str, agent_id: str) -> bool:
        conn = self._get_conn()
        cur = conn.execute(
            """UPDATE tasks
               SET lock_state = 'unlocked',
                   lock_holder = NULL,
                   lock_expires_at = NULL,
                   updated_at = ?
               WHERE id = ? AND lock_holder = ?""",
            (datetime.now(timezone.utc).isoformat(), task_id, agent_id),
        )
        conn.commit()
        return cur.rowcount > 0

    def update_next_run(self, task_id: str, next_run: Optional[datetime]) -> None:
        conn = self._get_conn()
        conn.execute(
            "UPDATE tasks SET next_run = ?, updated_at = ? WHERE id = ?",
            (
                next_run.isoformat() if next_run else None,
                datetime.now(timezone.utc).isoformat(),
                task_id,
            ),
        )
        conn.commit()


# ── Repository Factory ──────────────────────────────────────────────

_repo_instance: Optional[TaskRepository] = None


def get_repository() -> TaskRepository:
    """Get the configured repository singleton."""
    global _repo_instance
    if _repo_instance is not None:
        return _repo_instance

    from .config import STEWARD_DB_DRIVER

    if STEWARD_DB_DRIVER == "sqlite":
        _repo_instance = SqliteTaskRepository()
    elif STEWARD_DB_DRIVER in ("gauss", "postgres", "postgresql"):
        # Future: return GaussTaskRepository()
        raise NotImplementedError(
            "GaussDB driver not yet implemented. "
            "Set STEWARD_DB_DRIVER=sqlite for now."
        )
    else:
        raise ValueError(f"Unknown STEWARD_DB_DRIVER: {STEWARD_DB_DRIVER}")

    _repo_instance.create_table()
    return _repo_instance


def reset_repository_for_testing():
    """Only use in tests!"""
    global _repo_instance
    _repo_instance = None
