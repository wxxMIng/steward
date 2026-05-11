"""
Standalone smoke test — run directly with python3, no pytest needed.
"""
import sys
import os
import json
import tempfile
from datetime import datetime, timezone, timedelta
from pathlib import Path

# Add project root
sys.path.insert(0, str(Path(__file__).parent))

# Temporary DB
tmp_db = tempfile.mktemp(suffix=".db")
os.environ["STEWARD_DB_PATH"] = tmp_db
os.environ["STEWARD_DB_DRIVER"] = "sqlite"

from steward.repo import reset_repository_for_testing, get_repository
from steward.models import Task, TaskState, TaskType, RetryPolicy, LockState
from steward.manager import TaskManager

passed = 0
failed = 0

def ok(name):
    global passed
    passed += 1
    print(f"  ✅ {name}")

def ng(name, msg=""):
    global failed
    failed += 1
    print(f"  ❌ {name}: {msg}")

# ── Setup ────────────────────────────────────────────────────────────
reset_repository_for_testing()
repo = get_repository()

# ── 1. Model roundtrip ──────────────────────────────────────────────
print("\n1. Model → dict → Model roundtrip")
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
ok("fields match") if t2.name == "test-task" and t2.type == TaskType.CRON else ng("fields mismatch")
ok("skills list") if t2.skills == ["code-analysis"] else ng("skills mismatch")
ok("labels dict") if t2.labels == {"env": "prod"} else ng("labels mismatch")
ok("tags list") if t2.tags == ["scan", "steward"] else ng("tags mismatch")

# ── 2. RetryPolicy serialization ────────────────────────────────────
print("\n2. RetryPolicy serialization")
rp = RetryPolicy(max_retries=5, backoff_seconds=30)
rp2 = RetryPolicy.from_json(rp.to_json())
ok("retry_policy fields") if rp2.max_retries == 5 and rp2.backoff_seconds == 30 else ng("retry_policy mismatch")

# ── 3. Repository CRUD ──────────────────────────────────────────────
print("\n3. Repository CRUD")
repo.insert(Task(id="t1", name="task1", prompt="echo 1"))
ok("insert") if repo.get("t1") is not None else ng("insert failed")

fetched = repo.get_by_name("task1")
ok("get_by_name") if fetched and fetched.id == "t1" else ng("get_by_name failed")

t1 = repo.get("t1")
t1.state = TaskState.RUNNING
repo.update(t1)
ok("update state") if repo.get("t1").state == TaskState.RUNNING else ng("update failed")

ok("delete") if repo.delete("t1") else ng("delete failed")
ok("delete nonexistent") if not repo.delete("nonexistent") else ng("delete of nonexistent returned True")
ok("get after delete") if repo.get("t1") is None else ng("found deleted task")

# ── 4. List and filter ──────────────────────────────────────────────
print("\n4. List & filter")
repo.insert(Task(id="l1", name="pending-task", prompt="a", state=TaskState.PENDING))
repo.insert(Task(id="l2", name="success-task", prompt="b", state=TaskState.SUCCESS))
repo.insert(Task(id="l3", name="failed-task", prompt="c", state=TaskState.FAILED))

all_tasks = repo.list_tasks()
ok("list all") if len(all_tasks) == 3 else ng(f"expected 3, got {len(all_tasks)}")

pending = repo.list_tasks(state=TaskState.PENDING)
ok("filter by state") if len(pending) == 1 else ng(f"expected 1 pending, got {len(pending)}")

# ── 5. Due task discovery ───────────────────────────────────────────
print("\n5. Due task discovery")
now = datetime.now(timezone.utc)
past = now - timedelta(minutes=5)

repo.insert(Task(id="d1", name="due", prompt="x", state=TaskState.PENDING, next_run=past))
repo.insert(Task(id="d2", name="future", prompt="x", state=TaskState.PENDING, next_run=now + timedelta(hours=1)))
repo.insert(Task(id="d3", name="idle", prompt="x", state=TaskState.IDLE, next_run=past))

due = repo.find_due_tasks()
ok("finds only pending+due") if len(due) == 1 and due[0].id == "d1" else ng(f"expected 1 due (d1), got {len(due)}")

# Cleanup test data
for tid in ["l1", "l2", "l3", "d1", "d2", "d3"]:
    repo.delete(tid)

# ── 6. Lock mechanism ───────────────────────────────────────────────
print("\n6. Multi-agent lock")
repo.insert(Task(id="lk1", name="lock-test", prompt="x", state=TaskState.PENDING))
ok("A acquires lock") if repo.acquire_lock("lk1", "agent-A", 300) else ng("A failed")
ok("B cannot acquire") if not repo.acquire_lock("lk1", "agent-B", 300) else ng("B stole lock")
ok("A releases lock") if repo.release_lock("lk1", "agent-A") else ng("A release failed")
ok("B acquires after release") if repo.acquire_lock("lk1", "agent-B", 300) else ng("B failed after release")
repo.release_lock("lk1", "agent-B")
repo.delete("lk1")

# ── 7. Stale lock recovery ──────────────────────────────────────────
print("\n7. Stale lock recovery")
repo.insert(Task(id="stale", name="stale-test", prompt="x", state=TaskState.PENDING))
t = repo.get("stale")
t.lock_state = LockState.LOCKED
t.lock_holder = "agent-A"
t.lock_expires_at = datetime.now(timezone.utc) - timedelta(seconds=10)  # expired!
repo.update(t)

ok("B recovers stale lock") if repo.acquire_lock("stale", "agent-B", 300) else ng("stale lock not recovered")
repo.release_lock("stale", "agent-B")
repo.delete("stale")

# ── 8. TaskManager CRUD ─────────────────────────────────────────────
print("\n8. TaskManager CRUD")
reset_repository_for_testing()
tm = TaskManager()

t = tm.create_task(name="scan-daily", prompt="run daily scan")
ok("create task") if t.name == "scan-daily" else ng("create failed")
ok("auto pending") if t.state == TaskState.PENDING else ng(f"expected PENDING, got {t.state}")
ok("has next_run") if t.next_run is not None else ng("no next_run")
ok("has id") if len(t.id) == 36 else ng(f"bad id: {t.id}")

fetched = tm.get_task(t.id)
ok("get by id") if fetched is not None else ng("get failed")

fetched = tm.get_task_by_name("scan-daily")
ok("get by name") if fetched is not None else ng("get_by_name failed")

tasks = tm.list_tasks()
ok("list has 1") if len(tasks) == 1 else ng(f"expected 1, got {len(tasks)}")

# ── 9. Task execution ───────────────────────────────────────────────
print("\n9. Task execution")
reset_repository_for_testing()
tm = TaskManager()

t = tm.create_task(name="exec-test", prompt="echo ok")

called = []
def executor(task):
    called.append(task.id)

ok("run succeeds") if tm.run_task(t.id, executor=executor) else ng("run failed")
ok("executor called") if len(called) == 1 else ng(f"executor not called: {called}")

updated = tm.get_task(t.id)
ok("state → SUCCESS") if updated.state == TaskState.SUCCESS else ng(f"state is {updated.state}")
ok("run_count=1") if updated.run_count == 1 else ng(f"run_count={updated.run_count}")

# ── 10. Failure and retry ───────────────────────────────────────────
print("\n10. Failure and retry")
reset_repository_for_testing()
tm = TaskManager()

t = tm.create_task(
    name="retry-test",
    prompt="fail",
    retry_policy=RetryPolicy(max_retries=2, backoff_seconds=1),
)

def failer(task):
    raise RuntimeError("simulated failure")

result = tm.run_task(t.id, executor=failer)
ok("run returns False") if result is False else ng("expected False")

updated = tm.get_task(t.id)
ok("state → BACKOFF") if updated.state == TaskState.BACKOFF else ng(f"state={updated.state}")
ok("retry_count=1") if updated.retry_count == 1 else ng(f"retry_count={updated.retry_count}")
ok("has last_error") if updated.last_error == "simulated failure" else ng(f"last_error={updated.last_error}")
ok("next_run set") if updated.next_run is not None else ng("no next_run for retry")

# ── 11. Exhaust retries → FAILED ────────────────────────────────────
print("\n11. Exhaust retries → FAILED")
# Manually set state back to PENDING to trigger retry
t = tm.get_task(t.id)
t.state = TaskState.PENDING
t.next_run = datetime.now(timezone.utc) - timedelta(seconds=1)
tm.update_task(t)

result = tm.run_task(t.id, executor=failer)
ok("retry 2 fails") if result is False else ng("expected False")

# Set again for final retry
t = tm.get_task(t.id)
t.state = TaskState.PENDING
t.next_run = datetime.now(timezone.utc) - timedelta(seconds=1)
tm.update_task(t)

result = tm.run_task(t.id, executor=failer)
ok("exhausted → FAILED") if result is False else ng("expected False")

updated = tm.get_task(t.id)
ok("state=FAILED") if updated.state == TaskState.FAILED else ng(f"state={updated.state}")
ok("retry_count >= 2") if updated.retry_count >= 2 else ng(f"retry_count={updated.retry_count}")

# ── 12. Cancel task ─────────────────────────────────────────────────
print("\n12. Cancel task")
reset_repository_for_testing()
tm = TaskManager()
t = tm.create_task(name="cancel-me", prompt="echo 1")
t.state = TaskState.PENDING
tm.update_task(t)

t.state = TaskState.CANCELLED
tm.update_task(t)

updated = tm.get_task(t.id)
ok("state=CANCELLED") if updated.state == TaskState.CANCELLED else ng(f"state={updated.state}")

# ── 13. Delete task ─────────────────────────────────────────────────
print("\n13. Delete task")
reset_repository_for_testing()
tm = TaskManager()
t = tm.create_task(name="delete-me", prompt="echo 1")
ok("delete returns True") if tm.delete_task(t.id) else ng("delete failed")
ok("get returns None") if tm.get_task(t.id) is None else ng("found after delete")

# ── 14. Cron task scheduling ────────────────────────────────────────
print("\n14. Cron task creation")
reset_repository_for_testing()
tm = TaskManager()
t = tm.create_task(
    name="cron-test",
    prompt="scan",
    task_type=TaskType.CRON,
    cron_expression="*/30 * * * *",
)
ok("type=CRON") if t.type == TaskType.CRON else ng(f"type={t.type}")
ok("cron_expression set") if t.cron_expression == "*/30 * * * *" else ng("cron_expression missing")

# ── 15. Multi-agent concurrency ─────────────────────────────────────
print("\n15. Multi-agent concurrency")
reset_repository_for_testing()
tm_a = TaskManager(agent_id="agent-A")
tm_b = TaskManager(agent_id="agent-B")

t = tm_a.create_task(name="shared-task", prompt="echo 1")
t.state = TaskState.PENDING
tm_a.update_task(t)

locked_a = tm_a.repo.acquire_lock(t.id, "agent-A", 300)
locked_b = tm_a.repo.acquire_lock(t.id, "agent-B", 300)
ok("A locks first") if locked_a else ng("A failed")
ok("B can't lock") if not locked_b else ng("B stole lock")

# ── Summary ──────────────────────────────────────────────────────────
print(f"\n{'='*40}")
print(f"Results: {passed} passed, {failed} failed")
print(f"{'='*40}")

if failed > 0:
    sys.exit(1)
else:
    # Cleanup
    try:
        os.unlink(tmp_db)
    except:
        pass
    print("All tests passed! ✨")
