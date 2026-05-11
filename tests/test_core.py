"""
Quick smoke tests for Steward core logic.
Run: python -m pytest tests/ -v
"""

import os
import sys
import json
import time
import pytest
from datetime import datetime, timezone, timedelta
from pathlib import Path

# Ensure package is importable
sys.path.insert(0, str(Path(__file__).parent.parent))

from steward.repo import reset_repository_for_testing, get_repository, SqliteTaskRepository
from steward.models import Task, TaskState, TaskType, RetryPolicy, LockState
from steward.manager import TaskManager


@pytest.fixture(autouse=True)
def fresh_db(tmp_path):
    """Each test gets an isolated temp database."""
    reset_repository_for_testing()
    db_path = str(tmp_path / "test.db")
    os.environ["STEWARD_DB_PATH"] = db_path
    os.environ["STEWARD_DB_DRIVER"] = "sqlite"
    repo = get_repository()
    yield repo
    reset_repository_for_testing()


# ── Model Tests ──────────────────────────────────────────────────────

class TestTaskModel:
    def test_create_defaults(self):
        t = Task(id="test-1", name="test-task", prompt="echo hello")
        assert t.state == TaskState.IDLE
        assert t.type == TaskType.ONCE
        assert t.lock_state == LockState.UNLOCKED
        assert t.run_count == 0
        assert t.retry_policy.max_retries == 3

    def test_roundtrip_dict(self):
        t = Task(
            id="test-1", name="test-task", prompt="echo hello",
            type=TaskType.CRON, cron_expression="*/5 * * * *",
            state=TaskState.PENDING,
            skills=["code-analysis"],
            labels={"env": "prod"},
            tags=["scan", "steward"],
        )
        d = t.to_dict()
        t2 = Task.from_dict(d)
        assert t2.id == t.id
        assert t2.name == t.name
        assert t2.type == t.type
        assert t2.state == t.state
        assert t2.cron_expression == t.cron_expression
        assert t2.skills == ["code-analysis"]
        assert t2.labels == {"env": "prod"}
        assert t2.tags == ["scan", "steward"]

    def test_retry_policy_serialization(self):
        rp = RetryPolicy(max_retries=5, backoff_seconds=30)
        s = rp.to_json()
        rp2 = RetryPolicy.from_json(s)
        assert rp2.max_retries == 5
        assert rp2.backoff_seconds == 30


# ── Repository Tests ─────────────────────────────────────────────────

class TestSqliteRepository:
    def test_create_and_get(self, fresh_db):
        repo = fresh_db
        t = Task(id="t1", name="task1", prompt="echo 1")
        repo.insert(t)

        fetched = repo.get("t1")
        assert fetched is not None
        assert fetched.name == "task1"
        assert fetched.prompt == "echo 1"

    def test_get_by_name(self, fresh_db):
        repo = fresh_db
        t = Task(id="t1", name="scan-daily", prompt="scan")
        repo.insert(t)

        fetched = repo.get_by_name("scan-daily")
        assert fetched is not None
        assert fetched.id == "t1"

    def test_update(self, fresh_db):
        repo = fresh_db
        t = Task(id="t1", name="task1", prompt="echo 1")
        repo.insert(t)

        t.state = TaskState.RUNNING
        t.run_count = 1
        repo.update(t)

        fetched = repo.get("t1")
        assert fetched.state == TaskState.RUNNING
        assert fetched.run_count == 1

    def test_delete(self, fresh_db):
        repo = fresh_db
        repo.insert(Task(id="t1", name="task1", prompt="echo 1"))
        assert repo.delete("t1") is True
        assert repo.get("t1") is None
        assert repo.delete("t1") is False

    def test_list_tasks(self, fresh_db):
        repo = fresh_db
        repo.insert(Task(id="t1", name="a", prompt="a", state=TaskState.PENDING))
        repo.insert(Task(id="t2", name="b", prompt="b", state=TaskState.SUCCESS))
        repo.insert(Task(id="t3", name="c", prompt="c", state=TaskState.FAILED))

        all_tasks = repo.list_tasks()
        assert len(all_tasks) == 3

        pending = repo.list_tasks(state=TaskState.PENDING)
        assert len(pending) == 1

    def test_find_due(self, fresh_db):
        repo = fresh_db
        now = datetime.now(timezone.utc)
        past = now - timedelta(minutes=5)

        # Due task
        repo.insert(Task(
            id="t1", name="due-task", prompt="x",
            state=TaskState.PENDING, next_run=past,
        ))
        # Future task
        repo.insert(Task(
            id="t2", name="future-task", prompt="x",
            state=TaskState.PENDING,
            next_run=now + timedelta(hours=1),
        ))
        # Idle task (not pending)
        repo.insert(Task(
            id="t3", name="idle-task", prompt="x",
            state=TaskState.IDLE, next_run=past,
        ))

        due = repo.find_due_tasks()
        assert len(due) == 1
        assert due[0].id == "t1"

    def test_acquire_lock(self, fresh_db):
        repo = fresh_db
        t = Task(id="t1", name="lock-test", prompt="x",
                 state=TaskState.PENDING)
        repo.insert(t)

        # Lock acquisition succeeds
        assert repo.acquire_lock("t1", "agent-A", 300) is True

        # Second agent can't acquire
        assert repo.acquire_lock("t1", "agent-B", 300) is False

        # Original agent releases
        assert repo.release_lock("t1", "agent-A") is True

        # Now agent-B can acquire
        assert repo.acquire_lock("t1", "agent-B", 300) is True

    def test_stale_lock_recovery(self, fresh_db):
        repo = fresh_db
        t = Task(id="t1", name="stale-test", prompt="x",
                 state=TaskState.PENDING)
        repo.insert(t)

        past = datetime.now(timezone.utc) - timedelta(seconds=10)

        # Simulate stale lock
        repo.acquire_lock("t1", "agent-A", 300)
        # Manually expire the lock (simulate crash)
        repo.release_lock("t1", "agent-A")
        repo.insert(t)
        # Actually, let's test expiry via direct state manipulation
        t2 = repo.get("t1")
        t2.lock_state = LockState.LOCKED
        t2.lock_holder = "agent-A"
        t2.lock_expires_at = past  # expired!
        repo.update(t2)

        # Agent-B should be able to recover
        assert repo.acquire_lock("t1", "agent-B", 300) is True


# ── TaskManager Tests ────────────────────────────────────────────────

class TestTaskManager:
    def test_create_task(self, fresh_db):
        tm = TaskManager()
        task = tm.create_task(
            name="test-scan",
            prompt="run scan",
            task_type=TaskType.ONCE,
        )
        assert task.name == "test-scan"
        assert task.state == TaskState.PENDING  # immediate run
        assert task.next_run is not None

    def test_create_cron_task(self, fresh_db):
        tm = TaskManager()
        task = tm.create_task(
            name="daily-scan",
            prompt="run scan",
            task_type=TaskType.CRON,
            cron_expression="*/30 * * * *",
        )
        assert task.type == TaskType.CRON
        assert task.cron_expression == "*/30 * * * *"

    def test_run_task_success(self, fresh_db):
        tm = TaskManager()
        task = tm.create_task(name="simple", prompt="echo hi")

        # Inject a mock executor that does nothing
        called = []

        def executor(t: Task):
            called.append(t.id)

        assert tm.run_task(task.id, executor=executor) is True
        assert len(called) == 1

        updated = tm.get_task(task.id)
        assert updated.state == TaskState.SUCCESS
        assert updated.run_count == 1

    def test_run_task_failure_and_retry(self, fresh_db):
        tm = TaskManager()

        # Override retry policy for quick test
        task = tm.create_task(
            name="failing-task",
            prompt="will fail",
            retry_policy=RetryPolicy(max_retries=2, backoff_seconds=1),
        )

        def failing_executor(t: Task):
            raise RuntimeError("simulated failure")

        assert tm.run_task(task.id, executor=failing_executor) is False

        updated = tm.get_task(task.id)
        assert updated.state == TaskState.BACKOFF
        assert updated.retry_count == 1
        assert updated.last_error == "simulated failure"
        assert updated.next_run is not None
        assert updated.next_run > datetime.now(timezone.utc)

    def test_run_task_exhaust_retries(self, fresh_db):
        tm = TaskManager()

        task = tm.create_task(
            name="always-fail",
            prompt="will fail",
            retry_policy=RetryPolicy(max_retries=1, backoff_seconds=1),
        )

        def failing_executor(t: Task):
            raise RuntimeError("always fails")

        # First attempt
        tm.run_task(task.id, executor=failing_executor)
        # Retry
        tm._run_task_wrapper(task.id, failing_executor)
        # Actually we need to trigger the retry from find_due
        tm.repo.find_due_tasks()  # This finds the BACKOFF task

        # Run again — this second call should exhaust retries
        # But we need to update next_run and state first
        t = tm.get_task(task.id)
        t.state = TaskState.PENDING
        t.next_run = datetime.now(timezone.utc) - timedelta(seconds=1)
        tm.update_task(t)

        tm.run_task(task.id, executor=failing_executor)

        updated = tm.get_task(task.id)
        assert updated.state == TaskState.FAILED
        assert updated.retry_count >= 1

    def test_cancel_task(self, fresh_db):
        tm = TaskManager()
        task = tm.create_task(name="cancel-me", prompt="sleep 100")
        task.state = TaskState.PENDING
        tm.update_task(task)

        task.state = TaskState.CANCELLED
        tm.update_task(task)

        updated = tm.get_task(task.id)
        assert updated.state == TaskState.CANCELLED

    def test_list_by_state(self, fresh_db):
        tm = TaskManager()
        tm.create_task(name="a", prompt="a")
        tm.create_task(name="b", prompt="b")
        # Run one
        t = tm.get_task_by_name("a")
        t.state = TaskState.SUCCESS
        tm.update_task(t)

        results = tm.list_tasks(state=TaskState.SUCCESS)
        assert len(results) == 1
        assert results[0].name == "a"

    def test_multi_agent_concurrency(self, fresh_db):
        """Simulate two agents competing for the same task."""
        tm_a = TaskManager(agent_id="agent-A")
        tm_b = TaskManager(agent_id="agent-B")

        task = tm_a.create_task(
            name="competitive-task",
            prompt="echo 1",
            max_concurrent=1,
        )
        task.state = TaskState.PENDING
        tm_a.update_task(task)

        # Both agents try to acquire lock
        repo = get_repository()
        locked_a = repo.acquire_lock(task.id, "agent-A", 300)
        locked_b = repo.acquire_lock(task.id, "agent-B", 300)

        assert locked_a is True
        assert locked_b is False  # Only A wins

    def test_scheduler_picks_due_tasks(self, fresh_db):
        tm = TaskManager()
        past = datetime.now(timezone.utc) - timedelta(minutes=5)

        t = tm.create_task(
            name="scheduled-task",
            prompt="echo 1",
        )
        t.state = TaskState.PENDING
        t.next_run = past
        tm.update_task(t)

        due = tm.repo.find_due_tasks()
        assert len(due) == 1
        assert due[0].name == "scheduled-task"
