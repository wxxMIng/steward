#!/usr/bin/env python3
"""
Steward Hermes Tool — Task management CLI for use within Hermes sessions.

Usage (from Hermes execute_code):
    from hermes_tools import terminal
    r = terminal("python3 steward_tool.py create --name my-task --prompt '...'")
    r = terminal("python3 steward_tool.py list")
    r = terminal("python3 steward_tool.py run my-task")
    r = terminal("python3 steward_tool.py show my-task")
    r = terminal("python3 steward_tool.py cancel my-task")

Or import directly:
    from steward_tool import steward_list, steward_create, steward_run, ...
"""

import sys, os, json
from datetime import datetime, timezone

# Ensure steward package is importable
_STEWARD_DIR = os.path.expanduser("~/git-sources/steward")
if _STEWARD_DIR not in sys.path:
    sys.path.insert(0, _STEWARD_DIR)

from steward.manager import TaskManager
from steward.models import Task, TaskState, TaskType, RetryPolicy
from steward.hermes_integration import build_hermes_executor

tm = TaskManager()


def steward_list(state: str = None, task_type: str = None) -> str:
    """List tasks, optionally filtered by state and/or type."""
    state_enum = TaskState(state) if state else None
    tasks = tm.list_tasks(state=state_enum, task_type=task_type, limit=200)
    if not tasks:
        return "📭 No tasks found."
    lines = []
    for t in tasks:
        next_str = t.next_run.strftime("%m-%d %H:%M") if t.next_run else "-"
        lines.append(
            f"  {t.state.value:10s} {t.name:30s} type={t.type.value:6s} "
            f"next={next_str} retry={t.retry_count}/{t.retry_policy.max_retries}"
        )
    return f"📋 **Tasks ({len(tasks)}):**\n" + "\n".join(lines)


def steward_create(
    name: str,
    prompt: str,
    task_type: str = "once",
    schedule: str = None,
    skills: list = None,
    description: str = "",
    delivery: str = "origin",
    max_retries: int = 3,
    timeout: int = 600,
) -> str:
    """Create a new task."""
    rt = RetryPolicy(max_retries=max_retries)
    task = tm.create_task(
        name=name,
        prompt=prompt,
        task_type=TaskType(task_type),
        cron_expression=schedule,
        skills=skills or [],
        timeout=timeout,
        delivery_target=delivery,
        retry_policy=rt,
        description=description,
    )
    return (
        f"✅ **Task created:** `{task.name}`\n"
        f"  ID: `{task.id}`\n"
        f"  Type: {task.type.value}\n"
        f"  State: {task.state.value}\n"
        f"  Next run: {task.next_run.strftime('%Y-%m-%d %H:%M:%S UTC') if task.next_run else 'immediate'}"
    )


def steward_show(name_or_id: str) -> str:
    """Show detailed info about a task."""
    task = tm.get_task(name_or_id) or tm.get_task_by_name(name_or_id)
    if not task:
        return f"❌ Task not found: {name_or_id}"
    return (
        f"📋 **{task.name}**\n"
        f"  ID: {task.id}\n"
        f"  State: {task.state.value}\n"
        f"  Type: {task.type.value}\n"
        f"  Prompt: {task.prompt[:200]}\n"
        f"  Skills: {', '.join(task.skills) if task.skills else 'none'}\n"
        f"  Schedule: {task.cron_expression or 'once'}\n"
        f"  Next run: {task.next_run.strftime('%Y-%m-%d %H:%M:%S UTC') if task.next_run else '-'}\n"
        f"  Last run: {task.last_run.strftime('%Y-%m-%d %H:%M:%S UTC') if task.last_run else '-'}\n"
        f"  Duration: {task.last_duration_ms}ms\n"
        f"  Retries: {task.retry_count}/{task.retry_policy.max_retries}\n"
        f"  Last error: {task.last_error or 'none'}\n"
        f"  Delivery: {task.delivery_target or 'default'}\n"
        f"  Created: {task.created_at.strftime('%Y-%m-%d %H:%M:%S UTC')}"
    )


def steward_run(name_or_id: str, timeout: int = 600) -> str:
    """Run a task immediately (blocking)."""
    task = tm.get_task(name_or_id) or tm.get_task_by_name(name_or_id)
    if not task:
        return f"❌ Task not found: {name_or_id}"

    # Build Hermes executor
    hermes_bin = os.environ.get("HERMES_BIN", "hermes")
    executor = build_hermes_executor(hermes_bin=hermes_bin, timeout=timeout)

    # Reset state to pending before running
    task.state = TaskState.PENDING
    tm.update_task(task)

    success = tm.run_task(task.id, executor=executor)
    if success:
        return f"✅ **Task `{task.name}` completed successfully**"
    else:
        task = tm.get_task(task.id)
        return f"❌ **Task `{task.name}` failed**: {task.last_error or 'unknown error'}"


def steward_cancel(name_or_id: str) -> str:
    """Cancel a task."""
    task = tm.get_task(name_or_id) or tm.get_task_by_name(name_or_id)
    if not task:
        return f"❌ Task not found: {name_or_id}"
    task.state = TaskState.CANCELLED
    task.next_run = None
    tm.update_task(task)
    return f"⏹️ **Task `{task.name}` cancelled**"


def steward_delete(name_or_id: str) -> str:
    """Delete a task."""
    task = tm.get_task(name_or_id) or tm.get_task_by_name(name_or_id)
    if not task:
        return f"❌ Task not found: {name_or_id}"
    tm.delete_task(task.id)
    return f"🗑️ **Task `{task.name}` deleted**"


def steward_config() -> str:
    """Show steward configuration."""
    from steward.config import (
        STEWARD_AGENT_ID, STEWARD_DB_PATH, STEWARD_DB_DRIVER,
        STEWARD_LOCK_TIMEOUT, STEWARD_POLL_INTERVAL, STEWARD_MAX_CONCURRENT,
    )
    return (
        "⚙️ **Steward Config**\n"
        f"  Agent ID: {STEWARD_AGENT_ID}\n"
        f"  DB: {STEWARD_DB_PATH} ({STEWARD_DB_DRIVER})\n"
        f"  Lock timeout: {STEWARD_LOCK_TIMEOUT}s\n"
        f"  Poll interval: {STEWARD_POLL_INTERVAL}s\n"
        f"  Max concurrent: {STEWARD_MAX_CONCURRENT}"
    )


# ── CLI entrypoint ────────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Steward Hermes Tool")
    sub = parser.add_subparsers(dest="command")

    # list
    p_list = sub.add_parser("list", help="List tasks")
    p_list.add_argument("--state", help="Filter by state (pending, running, failed, etc.)")
    p_list.add_argument("--type", dest="task_type", help="Filter by type (once, cron)")

    # create
    p_create = sub.add_parser("create", help="Create a task")
    p_create.add_argument("--name", required=True)
    p_create.add_argument("--prompt", required=True)
    p_create.add_argument("--type", dest="task_type", default="once", choices=["once", "cron"])
    p_create.add_argument("--schedule", help="Cron expression or duration (e.g. '*/5 * * * *', '30m')")
    p_create.add_argument("--skills", nargs="*", default=[])
    p_create.add_argument("--desc", dest="description", default="")
    p_create.add_argument("--delivery", default="origin")
    p_create.add_argument("--max-retries", type=int, default=3)
    p_create.add_argument("--timeout", type=int, default=600)

    # show
    p_show = sub.add_parser("show", help="Show task details")
    p_show.add_argument("name_or_id")

    # run
    p_run = sub.add_parser("run", help="Run a task immediately")
    p_run.add_argument("name_or_id")
    p_run.add_argument("--timeout", type=int, default=600)

    # cancel
    p_cancel = sub.add_parser("cancel", help="Cancel a task")
    p_cancel.add_argument("name_or_id")

    # delete
    p_delete = sub.add_parser("delete", help="Delete a task")
    p_delete.add_argument("name_or_id")

    # config
    sub.add_parser("config", help="Show configuration")

    args = parser.parse_args()

    if args.command == "list":
        print(steward_list(state=args.state, task_type=args.task_type))
    elif args.command == "create":
        print(steward_create(
            name=args.name, prompt=args.prompt, task_type=args.task_type,
            schedule=args.schedule, skills=args.skills,
            description=args.description, delivery=args.delivery,
            max_retries=args.max_retries, timeout=args.timeout,
        ))
    elif args.command == "show":
        print(steward_show(args.name_or_id))
    elif args.command == "run":
        print(steward_run(args.name_or_id, timeout=args.timeout))
    elif args.command == "cancel":
        print(steward_cancel(args.name_or_id))
    elif args.command == "delete":
        print(steward_delete(args.name_or_id))
    elif args.command == "config":
        print(steward_config())
    else:
        parser.print_help()
