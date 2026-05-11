"""
Steward CLI — `stew` command.

Usage:
  stew create <name>                  Create a new cron task (interactive)
  stew list [--state|--type]          List tasks
  stew show <name|id>                 Show task details
  stew run <name|id>                  Execute immediately
  stew cancel <name|id>               Cancel a pending/running task
  stew tail <name|id>                 Follow output (todo)
  stew delete <name|id>               Delete a task
  stew scheduler start|stop|status    Control the scheduler
  stew config                         Show config
"""

from __future__ import annotations

import argparse
import sys
import textwrap
from datetime import datetime, timezone
from typing import Optional

from steward.config import (
    STEWARD_AGENT_ID,
    STEWARD_HOME,
    STEWARD_DB_DRIVER,
    STEWARD_DB_PATH,
    STEWARD_POLL_INTERVAL,
    STEWARD_MAX_CONCURRENT,
)
from steward.models import Task, TaskState, TaskType, RetryPolicy
from steward.manager import TaskManager
from steward.hermes_integration import build_hermes_executor


def _create_manager() -> TaskManager:
    return TaskManager()


def _resolve_task(tm: TaskManager, ref: str) -> Optional[Task]:
    """Resolve user input (ID or name) to a Task."""
    task = tm.get_task(ref)
    if task:
        return task
    return tm.get_task_by_name(ref)


# ── Subcommands ─────────────────────────────────────────────────────

def cmd_create(args):
    tm = _create_manager()

    name = args.name
    if tm.get_task_by_name(name):
        print(f"❌ Task '{name}' already exists")
        sys.exit(1)

    # Interactive or from args
    prompt = args.prompt
    if not prompt:
        prompt = input("Prompt (what to execute)> ").strip()

    cron_expr = args.schedule
    task_type = TaskType.CRON if cron_expr else TaskType.ONCE

    skills = args.skills.split(",") if args.skills else []
    description = args.description or ""
    delivery = args.deliver or "origin"

    task = tm.create_task(
        name=name,
        prompt=prompt,
        task_type=task_type,
        cron_expression=cron_expr,
        skills=skills,
        description=description,
        delivery_target=delivery,
        max_concurrent=args.max_concurrent or 1,
    )

    print(f"✅ Task created: {task.name}")
    print(f"   ID:    {task.id}")
    print(f"   Type:  {task.type.value}")
    print(f"   State: {task.state.value}")
    if task.next_run:
        print(f"   Next:  {task.next_run}")


def cmd_list(args):
    tm = _create_manager()
    state = TaskState(args.state) if args.state else None
    tasks = tm.list_tasks(
        state=state,
        task_type=args.type,
        limit=args.limit or 100,
        offset=args.offset or 0,
    )

    if not tasks:
        print("📭 No tasks found")
        return

    # Header
    print(f"{'NAME':<30} {'STATE':<12} {'TYPE':<8} {'NEXT RUN':<22} {'RUNS':<6}")
    print("-" * 80)

    for t in tasks:
        next_str = t.next_run.strftime("%Y-%m-%d %H:%M") if t.next_run else "-"
        print(
            f"{t.name:<30} "
            f"{t.state.value:<12} "
            f"{t.type.value:<8} "
            f"{next_str:<22} "
            f"{t.run_count:<6}"
        )

    print(f"\nTotal: {len(tasks)}")


def cmd_show(args):
    tm = _create_manager()
    task = _resolve_task(tm, args.ref)
    if not task:
        print(f"❌ Task not found: {args.ref}")
        sys.exit(1)

    print(f"📋 Task: {task.name}")
    print(f"   ID:           {task.id}")
    print(f"   Type:         {task.type.value}")
    print(f"   State:        {task.state.value}")
    print(f"   Prompt:       {task.prompt[:100]}{'...' if len(task.prompt) > 100 else ''}")
    print(f"   Skills:       {', '.join(task.skills) if task.skills else '(none)'}")
    print(f"   Cron:         {task.cron_expression or '-'}")
    print(f"   Timeout:      {task.timeout}s")
    print(f"   Delivery:     {task.delivery_target or 'local'}")
    print(f"   Retry:        {task.retry_count}/{task.retry_policy.max_retries}")
    print(f"   Max concur:   {task.max_concurrent}")
    print(f"   Lock:         {task.lock_state.value} by {task.lock_holder or '-'}")
    print(f"   Run count:    {task.run_count}")
    print(f"   Last run:     {task.last_run or '-'}")
    if task.last_duration_ms:
        print(f"   Last dur:     {task.last_duration_ms}ms")
    if task.last_error:
        print(f"   Last error:   {task.last_error[:200]}")
    if task.next_run:
        print(f"   Next run:     {task.next_run}")
    print(f"   Created:      {task.created_at}")
    print(f"   Updated:      {task.updated_at}")
    print(f"   Description:  {task.description or '-'}")
    if task.labels:
        print(f"   Labels:       {task.labels}")


def cmd_run(args):
    tm = _create_manager()
    task = _resolve_task(tm, args.ref)
    if not task:
        print(f"❌ Task not found: {args.ref}")
        sys.exit(1)

    if task.state in (TaskState.RUNNING,):
        print(f"⚠️  Task '{task.name}' is already running")
        if not args.force:
            sys.exit(1)

    print(f"▶️  Running task '{task.name}'...")
    executor = build_hermes_executor(
        hermes_bin=args.hermes_bin or "hermes",
        timeout=task.timeout,
    )
    success = tm.run_task(task.id, executor=executor)
    if success:
        print(f"✅ Task '{task.name}' completed successfully")
    else:
        updated = tm.get_task(task.id)
        if updated and updated.last_error:
            print(f"❌ Task '{task.name}' failed: {updated.last_error[:200]}")
        else:
            print(f"❌ Task '{task.name}' failed")


def cmd_cancel(args):
    tm = _create_manager()
    task = _resolve_task(tm, args.ref)
    if not task:
        print(f"❌ Task not found: {args.ref}")
        sys.exit(1)

    task.state = TaskState.CANCELLED
    task.next_run = None
    tm.update_task(task)
    print(f"🛑 Task '{task.name}' cancelled")


def cmd_delete(args):
    tm = _create_manager()
    task = _resolve_task(tm, args.ref)
    if not task:
        print(f"❌ Task not found: {args.ref}")
        sys.exit(1)

    confirm = input(f"Delete task '{task.name}'? [y/N] ")
    if confirm.lower() != "y":
        return

    tm.delete_task(task.id)
    print(f"🗑️  Task '{task.name}' deleted")


def cmd_scheduler(args):
    tm = _create_manager()
    executor = build_hermes_executor(
        hermes_bin=args.hermes_bin or "hermes",
        timeout=600,
    )

    if args.action == "start":
        tm.start_scheduler(executor=executor)
        print(f"✅ Scheduler started (poll={STEWARD_POLL_INTERVAL}s, max_concurrent={STEWARD_MAX_CONCURRENT})")
    elif args.action == "stop":
        tm.stop_scheduler()
        print("🛑 Scheduler stopped")
    elif args.action == "status":
        if tm.is_scheduler_active():
            print(f"✅ Scheduler is RUNNING (agent={STEWARD_AGENT_ID})")
        else:
            print("⏸️  Scheduler is STOPPED")


def cmd_config(args):
    print("Steward Configuration")
    print(f"  Home:            {STEWARD_HOME}")
    print(f"  DB driver:       {STEWARD_DB_DRIVER}")
    print(f"  DB path:         {STEWARD_DB_PATH}")
    print(f"  Agent ID:        {STEWARD_AGENT_ID}")
    print(f"  Poll interval:   {STEWARD_POLL_INTERVAL}s")
    print(f"  Max concurrent:  {STEWARD_MAX_CONCURRENT}")
    print(f"  Lock timeout:    {300}s")
    print()


# ── Parser ──────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="stew",
        description="Steward — Unified Task Management Framework for Hermes Agent",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent("""\
            Examples:
              stew create oss-steward-cron-scan --prompt "Run OSS scan on repo" --schedule "*/30 * * * *"
              stew list
              stew show oss-steward-cron-scan
              stew run oss-steward-cron-scan
              stew scheduler start
        """),
    )

    sub = parser.add_subparsers(dest="command")
    sub.required = True

    # create
    p = sub.add_parser("create", help="Create a task")
    p.add_argument("name", help="Task name (unique)")
    p.add_argument("--prompt", "-p", help="Prompt/command to execute")
    p.add_argument("--schedule", "-s", help="Cron expression or duration (e.g. '*/30 * * * *', '30m')")
    p.add_argument("--skills", help="Comma-separated skill names")
    p.add_argument("--description", "-d", help="Task description")
    p.add_argument("--deliver", help="Delivery target (origin/local/platform:chat_id)")
    p.add_argument("--max-concurrent", type=int, default=1, help="Max concurrent executions")

    # list
    p = sub.add_parser("list", help="List tasks")
    p.add_argument("--state", choices=[s.value for s in TaskState], help="Filter by state")
    p.add_argument("--type", choices=["once", "cron", "webhook"], help="Filter by type")
    p.add_argument("--limit", type=int, default=100)
    p.add_argument("--offset", type=int, default=0)

    # show
    p = sub.add_parser("show", help="Show task details")
    p.add_argument("ref", help="Task name or ID")

    # run
    p = sub.add_parser("run", help="Execute a task immediately")
    p.add_argument("ref", help="Task name or ID")
    p.add_argument("--hermes-bin", help="Path to Hermes binary")
    p.add_argument("--force", "-f", action="store_true", help="Force run even if already running")

    # cancel
    p = sub.add_parser("cancel", help="Cancel a task")
    p.add_argument("ref", help="Task name or ID")

    # delete
    p = sub.add_parser("delete", help="Delete a task")
    p.add_argument("ref", help="Task name or ID")

    # scheduler
    p = sub.add_parser("scheduler", help="Control the scheduler daemon")
    p.add_argument("action", choices=["start", "stop", "status"])
    p.add_argument("--hermes-bin", help="Path to Hermes binary")

    # config
    sub.add_parser("config", help="Show configuration")

    return parser


def main(argv: Optional[list[str]] = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)

    cmds = {
        "create": cmd_create,
        "list": cmd_list,
        "show": cmd_show,
        "run": cmd_run,
        "cancel": cmd_cancel,
        "delete": cmd_delete,
        "scheduler": cmd_scheduler,
        "config": cmd_config,
    }

    fn = cmds.get(args.command)
    if fn:
        fn(args)


if __name__ == "__main__":
    main()
