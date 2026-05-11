"""
Task data models — pure dataclasses, no ORM dependency.
These serve as the canonical representation across all storage backends.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from enum import Enum
from typing import Optional


class TaskState(str, Enum):
    """Lifecycle states for a task."""
    IDLE = "idle"          # Defined but not actively scheduled
    PENDING = "pending"    # Queued for next tick
    RUNNING = "running"    # Currently executing
    SUCCESS = "success"    # Completed successfully
    FAILED = "failed"      # Failed after all retries
    CANCELLED = "cancelled"  # Manually cancelled
    BACKOFF = "backoff"    # In retry backoff period


class TaskType(str, Enum):
    ONCE = "once"       # One-shot execution
    CRON = "cron"       # Recurring schedule
    WEBHOOK = "webhook" # Triggered externally


class LockState(str, Enum):
    UNLOCKED = "unlocked"
    LOCKED = "locked"


@dataclass
class RetryPolicy:
    max_retries: int = 3
    backoff_seconds: int = 60        # base backoff
    backoff_multiplier: float = 2.0  # exponential factor
    max_backoff: int = 3600          # cap

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, s: str) -> RetryPolicy:
        return cls(**json.loads(s))

    @classmethod
    def default(cls) -> RetryPolicy:
        return cls()


@dataclass
class Task:
    """
    Core task model.

    Storage backends (SQLiteRepo, PostgresRepo) convert between this
    dataclass and their native row representation.
    """
    id: str                          # UUID
    name: str                        # Human-friendly, unique
    type: TaskType = TaskType.ONCE

    # Scheduling
    cron_expression: Optional[str] = None  # for cron tasks: "*/5 * * * *"
    next_run: Optional[datetime] = None

    # State
    state: TaskState = TaskState.IDLE
    last_run: Optional[datetime] = None
    last_duration_ms: Optional[int] = None
    last_error: Optional[str] = None
    run_count: int = 0

    # Execution
    prompt: str = ""                 # The command/prompt to execute
    skills: list[str] = field(default_factory=list)  # Skills to load
    timeout: int = 600               # Max execution seconds
    delivery_target: Optional[str] = None  # "origin" | "local" | "platform:chat_id"

    # Retry
    retry_policy: RetryPolicy = field(default_factory=RetryPolicy.default)
    retry_count: int = 0

    # Concurrency (multi-agent safety)
    max_concurrent: int = 1          # Max simultaneous executions across agents
    lock_state: LockState = LockState.UNLOCKED
    lock_holder: Optional[str] = None  # agent_id holding the lock
    lock_expires_at: Optional[datetime] = None  # lock TTL

    # Metadata
    labels: dict[str, str] = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)
    description: str = ""

    # Audit
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    created_by: Optional[str] = None

    def to_dict(self) -> dict:
        d = asdict(self)
        # Convert enums and objects to serializable forms
        d["type"] = self.type.value
        d["state"] = self.state.value
        d["lock_state"] = self.lock_state.value
        d["retry_policy"] = self.retry_policy.to_json()
        d["skills"] = json.dumps(self.skills)
        d["labels"] = json.dumps(self.labels)
        d["tags"] = json.dumps(self.tags)
        # Convert datetimes to ISO strings
        for key in ("next_run", "last_run", "lock_expires_at", "created_at", "updated_at"):
            v = d.get(key)
            if isinstance(v, datetime):
                d[key] = v.isoformat()
        return d

    @classmethod
    def from_dict(cls, d: dict) -> Task:
        """Rebuild from a flat dict (e.g. from DB row or JSON)."""
        data = dict(d)

        # Deserialize JSON fields
        for field_name in ("skills", "tags"):
            if isinstance(data.get(field_name), str):
                data[field_name] = json.loads(data[field_name])

        if isinstance(data.get("labels"), str):
            data["labels"] = json.loads(data["labels"])

        if isinstance(data.get("retry_policy"), str):
            data["retry_policy"] = RetryPolicy.from_json(data["retry_policy"])

        # Deserialize enums
        if isinstance(data.get("type"), str):
            data["type"] = TaskType(data["type"])
        if isinstance(data.get("state"), str):
            data["state"] = TaskState(data["state"])
        if isinstance(data.get("lock_state"), str):
            data["lock_state"] = LockState(data["lock_state"])

        # Deserialize datetimes
        for key in ("next_run", "last_run", "lock_expires_at", "created_at", "updated_at"):
            v = data.get(key)
            if isinstance(v, str):
                try:
                    data[key] = datetime.fromisoformat(v)
                except (ValueError, TypeError):
                    data[key] = None

        return cls(**data)
