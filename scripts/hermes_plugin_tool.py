#!/usr/bin/env python3
"""
Steward Task Management Tool — registered as a native Hermes tool.

Provides a unified tool for creating, listing, running, and managing
Steward tasks directly from within a Hermes session.

Design:
- Single `steward` tool with sub-command pattern (action + params)
- Delegates to `~/git-sources/steward/scripts/steward_tool.py` via terminal subprocess
- No state held in-memory — every call reads/writes Steward's SQLite DB directly
"""

import json, os, sys, shlex, subprocess

_STEWARD_TOOL_PATH = os.path.expanduser(
    "~/git-sources/steward/scripts/steward_tool.py"
)


def _run_steward(args: list) -> str:
    """Run steward_tool.py with given args and return formatted output."""
    cmd = [sys.executable, _STEWARD_TOOL_PATH] + args
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=30,
            env={**os.environ, "PYTHONPATH": os.path.expanduser("~/git-sources/steward")},
        )
        if result.returncode != 0:
            return json.dumps({
                "error": result.stderr.strip() or f"Exit code {result.returncode}",
            }, ensure_ascii=False)
        return json.dumps({
            "output": result.stdout.strip(),
        }, ensure_ascii=False)
    except subprocess.TimeoutExpired:
        return json.dumps({
            "error": "Steward tool timed out after 30s",
        }, ensure_ascii=False)


def steward_tool(
    action: str,
    name: str = None,
    prompt: str = None,
    task_type: str = "once",
    schedule: str = None,
    skills: list = None,
    description: str = "",
    delivery: str = "origin",
    max_retries: int = 3,
    timeout: int = 600,
    state: str = None,
    filter_type: str = None,
) -> str:
    """
    Manage Steward tasks — create, list, run, cancel, delete.

    Actions:
      list        — list tasks (optional --state pending/running/failed, --type once/cron)
      create      — create a new task (--name, --prompt required)
      show        — show task details (--name or id)
      run         — run a task immediately (--name or id)
      cancel      — cancel a task (--name or id)
      delete      — delete a task (--name or id)
      config      — show Steward configuration
    """
    args = [action]

    if action == "list":
        if state:
            args.extend(["--state", state])
        if filter_type:
            args.extend(["--type", filter_type])

    elif action == "create":
        if not name or not prompt:
            return json.dumps({
                "error": "create requires --name and --prompt",
            }, ensure_ascii=False)
        args.extend(["--name", name, "--prompt", prompt])
        if task_type:
            args.extend(["--type", task_type])
        if schedule:
            args.extend(["--schedule", schedule])
        if skills:
            for skill in skills:
                args.extend(["--skills", skill])
        if description:
            args.extend(["--desc", description])
        if delivery:
            args.extend(["--delivery", delivery])
        args.extend(["--max-retries", str(max_retries)])
        args.extend(["--timeout", str(timeout)])

    elif action in ("show", "run", "cancel", "delete"):
        if not name:
            return json.dumps({
                "error": f"{action} requires --name (task name or ID)",
            }, ensure_ascii=False)
        args.append(name)
        if action == "run":
            args.extend(["--timeout", str(timeout)])

    # elif action == "config": no extra args needed

    return _run_steward(args)


def check_steward_requirements() -> bool:
    """Check that steward_tool.py exists."""
    return os.path.isfile(_STEWARD_TOOL_PATH)


# =============================================================================
# OpenAI Function-Calling Schema
# =============================================================================

STEWARD_SCHEMA = {
    "name": "steward",
    "description": (
        "Manage tasks in the Steward task management framework. "
        "Use this to create, list, inspect, run, cancel, or delete tasks. "
        "Steward is a SQLite-backed, multi-agent-safe task scheduler.\\n\\n"
        "Actions:\\n"
        "- list — list tasks (optional filter by state=pending/running/failed/success, type=once/cron)\\n"
        "- create — create a task (requires name, prompt; optional type, schedule, skills, delivery, description)\\n"
        "- show — show detailed info about a task (requires name or task ID)\\n"
        "- run — execute a task immediately (requires name or task ID)\\n"
        "- cancel — cancel a pending/running task (requires name or task ID)\\n"
        "- delete — delete a task entirely (requires name or task ID)\\n"
        "- config — show current Steward configuration\\n\\n"
        "Examples:\\n"
        '  steward(action="list")\\n'
        '  steward(action="create", name="health-check", prompt="Check all services", schedule="*/30 * * * *", task_type="cron")\\n'
        '  steward(action="run", name="health-check")\\n'
        '  steward(action="show", name="health-check")'
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["list", "create", "show", "run", "cancel", "delete", "config"],
                "description": "What to do with Steward tasks"
            },
            "name": {
                "type": "string",
                "description": "Task name or ID (required for show/run/cancel/delete, and create)"
            },
            "prompt": {
                "type": "string",
                "description": "The prompt/command for the task (required for create)"
            },
            "task_type": {
                "type": "string",
                "enum": ["once", "cron"],
                "description": "Task type (default: once)",
                "default": "once"
            },
            "schedule": {
                "type": "string",
                "description": "Cron expression (e.g. '*/5 * * * *') or duration ('30m', '2h') for cron tasks"
            },
            "skills": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Hermes skills to load when running the task"
            },
            "description": {
                "type": "string",
                "description": "Human-readable task description"
            },
            "delivery": {
                "type": "string",
                "description": "Delivery target for task output (default: 'origin')",
                "default": "origin"
            },
            "max_retries": {
                "type": "integer",
                "description": "Maximum retry attempts on failure (default: 3)",
                "default": 3
            },
            "timeout": {
                "type": "integer",
                "description": "Task execution timeout in seconds (default: 600)",
                "default": 600
            },
            "state": {
                "type": "string",
                "description": "Filter by state (for action=list only): pending, running, success, failed, cancelled"
            },
            "filter_type": {
                "type": "string",
                "description": "Filter by type (for action=list only): once, cron"
            }
        },
        "required": ["action"]
    }
}


# --- Registry ---
from tools.registry import registry, tool_error

registry.register(
    name="steward",
    toolset="steward",
    schema=STEWARD_SCHEMA,
    handler=lambda args, **kw: steward_tool(
        action=args.get("action"),
        name=args.get("name"),
        prompt=args.get("prompt"),
        task_type=args.get("task_type", "once"),
        schedule=args.get("schedule"),
        skills=args.get("skills"),
        description=args.get("description", ""),
        delivery=args.get("delivery", "origin"),
        max_retries=args.get("max_retries", 3),
        timeout=args.get("timeout", 600),
        state=args.get("state"),
        filter_type=args.get("filter_type"),
    ),
    check_fn=check_steward_requirements,
    emoji="📋",
    description="Manage Steward tasks — create, list, run, cancel, delete",
)
