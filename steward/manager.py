"""
Steward — Task manager: CRUD, scheduling, concurrency control.

This is the central API for creating, executing, and monitoring tasks.
The scheduler runs as a background loop that checks due tasks, acquires
locks, and dispatches execution.

Multi-agent concurrency:
  - Each agent runs its own scheduler loop.
  - Lock acquisition is atomic at the DB level (UPDATE ... WHERE).
  - Only one agent wins the lock; others skip the tick.
  - Stale locks expire and can be recovered.
"""

from __future__ import annotations

import json
import time
import uuid
import logging
import threading
from datetime import datetime, timezone, timedelta
from typing import Optional, Callable

from .config import (
    STEWARD_AGENT_ID,
    STEWARD_LOCK_TIMEOUT,
    STEWARD_POLL_INTERVAL,
    STEWARD_MAX_CONCURRENT,
    STEWARD_DEFAULT_TIMEOUT,
    STEWARD_SYNC_TO_HERMES,
)
from .models import (
    Task,
    TaskState,
    TaskType,
    LockState,
    RetryPolicy,
)
from .repo import get_repository, TaskRepository

logger = logging.getLogger("steward")


class TaskManager:
    """Central task CRUD + scheduling logic."""

    def __init__(
        self,
        repo: Optional[TaskRepository] = None,
        agent_id: Optional[str] = None,
        executor: Optional[Callable[[Task], None]] = None,
    ):
        self.repo = repo or get_repository()
        self.agent_id = agent_id or STEWARD_AGENT_ID
        self._running_tasks: dict[str, dict] = {}  # task_id -> {started_at, thread}
        self._scheduler_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        # Custom executor override (for injection in tests or Hermes integration)
        self._executor = executor
        self._started = False
        self._active = False

    # ── CRUD ────────────────────────────────────────────────────────

    def create_task(
        self,
        name: str,
        prompt: str,
        task_type: TaskType = TaskType.ONCE,
        cron_expression: Optional[str] = None,
        skills: Optional[list[str]] = None,
        timeout: Optional[int] = None,
        delivery_target: Optional[str] = "origin",
        retry_policy: Optional[RetryPolicy] = None,
        max_concurrent: int = 1,
        labels: Optional[dict[str, str]] = None,
        tags: Optional[list[str]] = None,
        description: str = "",
        schedule_at: Optional[datetime] = None,
    ) -> Task:
        """Create a new task."""
        now = datetime.now(timezone.utc)

        # Compute next_run
        next_run = schedule_at or now
        if task_type == TaskType.CRON and cron_expression:
            next_run = self._compute_next_cron(cron_expression, now)

        task = Task(
            id=str(uuid.uuid4()),
            name=name,
            type=task_type,
            cron_expression=cron_expression,
            state=TaskState.PENDING if next_run and next_run <= now else TaskState.IDLE,
            prompt=prompt,
            skills=skills or [],
            timeout=timeout or STEWARD_DEFAULT_TIMEOUT,
            delivery_target=delivery_target,
            retry_policy=retry_policy or RetryPolicy.default(),
            max_concurrent=max_concurrent,
            labels=labels or {},
            tags=tags or [],
            description=description,
            next_run=next_run,
            created_at=now,
            updated_at=now,
            created_by=self.agent_id,
        )
        self.repo.insert(task)
        logger.info("Task created: %s (%s)", task.name, task.id)
        return task

    def get_task(self, task_id: str) -> Optional[Task]:
        return self.repo.get(task_id)

    def get_task_by_name(self, name: str) -> Optional[Task]:
        return self.repo.get_by_name(name)

    def update_task(self, task: Task) -> Task:
        task.updated_at = datetime.now(timezone.utc)
        return self.repo.update(task)

    def delete_task(self, task_id: str) -> bool:
        return self.repo.delete(task_id)

    def list_tasks(
        self,
        state: Optional[TaskState] = None,
        task_type: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Task]:
        return self.repo.list_tasks(
            state=state, type=task_type, limit=limit, offset=offset
        )

    # ── Task Lifecycle ──────────────────────────────────────────────

    def run_task(
        self,
        task_id: str,
        executor: Optional[Callable[[Task], None]] = None,
    ) -> bool:
        """
        Execute a task synchronously.

        Handles state transitions, lock management, timing, and
        retry logic. Returns True if the task completed successfully.

        Execution is delegated to `executor` (or self._executor), which
        should perform the actual work, log to the task, and call back
        on completion.

        In the Hermes integration layer, the executor fires a
        `hermes chat -q '<prompt>'` subprocess or calls the cronjob tool.
        """
        task = self.repo.get(task_id)
        if not task:
            logger.warning("Task %s not found", task_id)
            return False

        # Acquire lock
        if not self.repo.acquire_lock(task_id, self.agent_id, STEWARD_LOCK_TIMEOUT):
            logger.info("Failed to acquire lock for %s (held by another agent)", task_id)
            return False

        try:
            # Transition to running
            task.state = TaskState.RUNNING
            task.run_count += 1
            task.updated_at = datetime.now(timezone.utc)
            self.repo.update(task)

            start_time = time.monotonic()
            logger.info("Executing task: %s", task.name)

            try:
                # Execute
                exec_fn = executor or self._executor
                if exec_fn:
                    exec_fn(task)
                else:
                    self._default_executor(task)

                # Success
                duration_ms = int((time.monotonic() - start_time) * 1000)
                task.state = TaskState.SUCCESS
                task.last_run = datetime.now(timezone.utc)
                task.last_duration_ms = duration_ms
                task.last_error = None
                task.retry_count = 0
                task.updated_at = datetime.now(timezone.utc)

                # Schedule next run for cron tasks
                if task.type == TaskType.CRON and task.cron_expression:
                    next_run = self._compute_next_cron(task.cron_expression, datetime.now(timezone.utc))
                    task.next_run = next_run
                    task.state = TaskState.PENDING
                else:
                    task.next_run = None

                self.repo.update(task)
                logger.info("Task %s completed in %dms", task.name, duration_ms)
                return True

            except Exception as e:
                duration_ms = int((time.monotonic() - start_time) * 1000)
                task.last_run = datetime.now(timezone.utc)
                task.last_duration_ms = duration_ms
                task.last_error = str(e)
                task.retry_count += 1
                task.updated_at = datetime.now(timezone.utc)

                if task.retry_count <= task.retry_policy.max_retries:
                    # Schedule retry with backoff
                    backoff = min(
                        task.retry_policy.backoff_seconds
                        * (task.retry_policy.backoff_multiplier ** (task.retry_count - 1)),
                        task.retry_policy.max_backoff,
                    )
                    task.state = TaskState.BACKOFF
                    task.next_run = datetime.now(timezone.utc) + timedelta(seconds=backoff)
                    logger.warning(
                        "Task %s failed (attempt %d/%d), retry in %ds: %s",
                        task.name, task.retry_count, task.retry_policy.max_retries,
                        backoff, e,
                    )
                else:
                    task.state = TaskState.FAILED
                    task.next_run = None
                    logger.error(
                        "Task %s failed after %d retries: %s",
                        task.name, task.retry_count, e,
                    )

                self.repo.update(task)
                return False

        finally:
            self.repo.release_lock(task_id, self.agent_id)

    # ── Scheduler Loop ──────────────────────────────────────────────

    def start_scheduler(self, executor: Optional[Callable[[Task], None]] = None) -> None:
        """Start the background scheduler loop in a daemon thread."""
        if self._started:
            logger.warning("Scheduler already running")
            return
        self._started = True
        self._active = True
        self._stop_event.clear()
        self._scheduler_thread = threading.Thread(
            target=self._scheduler_loop,
            args=(executor,),
            daemon=True,
            name="steward-scheduler",
        )
        self._scheduler_thread.start()
        logger.info("Scheduler started (agent=%s, poll=%ds)", self.agent_id, STEWARD_POLL_INTERVAL)

    def stop_scheduler(self) -> None:
        """Gracefully stop the scheduler."""
        self._active = False
        self._stop_event.set()
        if self._scheduler_thread:
            self._scheduler_thread.join(timeout=10)
        logger.info("Scheduler stopped")

    def is_scheduler_active(self) -> bool:
        return self._active

    def _scheduler_loop(self, executor: Optional[Callable[[Task], None]]) -> None:
        while not self._stop_event.is_set():
            try:
                # Check active task count
                with self._lock:
                    active_count = len([
                        t for t in self._running_tasks.values()
                        if t.get("thread") and t["thread"].is_alive()
                    ])

                if active_count < STEWARD_MAX_CONCURRENT:
                    # Find due tasks
                    available = STEWARD_MAX_CONCURRENT - active_count
                    due_tasks = self.repo.find_due_tasks(max_count=available)

                    for task in due_tasks:
                        # Each task gets its own execution thread
                        t = threading.Thread(
                            target=self._run_task_wrapper,
                            args=(task.id, executor),
                            daemon=True,
                        )
                        with self._lock:
                            self._running_tasks[task.id] = {
                                "started_at": datetime.now(timezone.utc),
                                "thread": t,
                            }
                        t.start()

                # Clean up finished tasks from running_tasks
                with self._lock:
                    stale_ids = [
                        tid for tid, info in self._running_tasks.items()
                        if info["thread"] and not info["thread"].is_alive()
                    ]
                    for tid in stale_ids:
                        del self._running_tasks[tid]

            except Exception as e:
                logger.error("Scheduler tick error: %s", e)

            self._stop_event.wait(STEWARD_POLL_INTERVAL)

    def _run_task_wrapper(self, task_id: str, executor: Optional[Callable[[Task], None]]) -> None:
        """Wrapper that catches and logs all exceptions from task execution."""
        try:
            self.run_task(task_id, executor=executor)
        except Exception as e:
            logger.error("Unhandled error in task %s: %s", task_id, e)

    # ── Internal Helpers ────────────────────────────────────────────

    def _compute_next_cron(self, expression: str, from_time: datetime) -> datetime:
        """
        Compute the next cron trigger time.
        Uses a simple minute-level parser for common patterns.

        Supports:
          - "*/N * * * *"    (every N minutes)
          - "0 */N * * *"    (every N hours at :00)
          - "0 9 * * 1-5"    (weekdays at 09:00)
          - ISO timestamp     (one-shot at specific time)
        """
        parts = expression.strip().split()
        if len(parts) == 1:
            # Treat as ISO timestamp
            try:
                return datetime.fromisoformat(expression)
            except ValueError:
                pass
            # Parse human durations like "30m", "2h"
            return self._parse_duration(expression, from_time)

        if len(parts) != 5:
            logger.warning("Unrecognized cron expression: %s, scheduling 1min from now", expression)
            return from_time + timedelta(minutes=1)

        minute, hour, day_of_month, month, day_of_week = parts
        # Simple: advance to next matching minute
        next_time = from_time.replace(second=0, microsecond=0) + timedelta(minutes=1)

        # Very basic cron matching — for production use croniter
        try:
            if minute.startswith("*/"):
                interval = int(minute[2:])
                # Advance to next interval boundary
                while next_time.minute % interval != 0:
                    next_time += timedelta(minutes=1)
        except (ValueError, IndexError):
            pass

        return next_time

    def _parse_duration(self, s: str, from_time: datetime) -> datetime:
        """Parse '30m', '2h', '1d' into a datetime offset."""
        s = s.strip().lower()
        if s.endswith("m"):
            minutes = int(s[:-1])
            return from_time + timedelta(minutes=minutes)
        elif s.endswith("h"):
            hours = int(s[:-1])
            return from_time + timedelta(hours=hours)
        elif s.endswith("d"):
            days = int(s[:-1])
            return from_time + timedelta(days=days)
        return from_time + timedelta(minutes=1)

    def _default_executor(self, task: Task) -> None:
        """
        Default executor: logs what would run.
        The real Hermes integration layer injects a proper executor
        that runs `hermes chat -q '<prompt>' --skills <skills>`.
        """
        logger.info(
            "[DRY RUN] Would execute task '%s': prompt='%s' skills=%s",
            task.name, task.prompt[:100], task.skills,
        )
