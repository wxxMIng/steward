"""
Steward — Unified Task Management Framework for Hermes Agent.

Usage:
  stew create <name>     Create a task
  stew list              List tasks
  stew show <name>       Show task details
  stew run <name>        Execute a task
  stew scheduler start   Start the scheduler daemon
"""

from steward.models import Task, TaskState, TaskType, RetryPolicy
from steward.manager import TaskManager
from steward.repo import get_repository, SqliteTaskRepository
from steward.hermes_integration import build_hermes_executor, CronSyncDaemon
from steward.config import STEWARD_AGENT_ID, STEWARD_DB_DRIVER

__version__ = "0.1.0"
__all__ = [
    "Task", "TaskState", "TaskType", "RetryPolicy",
    "TaskManager", "get_repository", "SqliteTaskRepository",
    "build_hermes_executor", "CronSyncDaemon",
    "STEWARD_AGENT_ID", "STEWARD_DB_DRIVER",
]
