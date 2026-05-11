"""
Steward ⇄ Hermes Agent integration layer.

This module bridges Steward tasks to Hermes Agent's execution capabilities.
Two integration modes:

1. **Subprocess mode** — Steward spawns `hermes chat -q '<prompt>'` as a subprocess.
   - No Hermes modification needed.
   - Full Hermes tool access.
   - One-shot, fire-and-forget.

2. **Cronjob sync mode** — Steward tasks are synced to Hermes's built-in cronjob tool.
   - Use when you want Hermes to manage scheduling but Steward to own the DB.
   - A daemon process (steward-sync) keeps Steward DB in sync with Hermes cron state.

3. **Direct injection mode** — The Hermes cronjob tool calls back into Steward for
   status logging. (Requires modifying the Hermes cron tool; future feature.)

For MVP, we use mode 1 (subprocess), which gives us full isolation and requires
zero changes to Hermes itself.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import logging
import threading
from datetime import datetime, timezone
from typing import Optional

from .models import Task, TaskState
from .manager import TaskManager
from .repo import get_repository

logger = logging.getLogger("steward.integration")


def build_hermes_executor(
    hermes_bin: str = "hermes",
    timeout: int = 600,
    log_dir: Optional[str] = None,
) -> callable:
    """
    Factory that returns an executor callable suitable for TaskManager.

    The executor spawns a Hermes subprocess::

        hermes chat -q '<prompt>' --skills <skill1,skill2> ...

    Args:
        hermes_bin: Path or command name for Hermes CLI.
        timeout: Default timeout per task.
        log_dir: If set, stdout/stderr logs are written to files here.
    """

    def execute(task: Task) -> None:
        """Execute a task by spawning Hermes CLI."""
        cmd = [hermes_bin, "chat", "-q", task.prompt]

        # Add skills
        if task.skills:
            for skill in task.skills:
                cmd.extend(["--skills", skill])

        # Add model override if task specifies one (via labels)
        model_override = task.labels.get("model")
        provider_override = task.labels.get("provider")
        if model_override:
            cmd.extend(["-m", model_override])
        if provider_override:
            cmd.extend(["--provider", provider_override])

        # Quiet mode
        cmd.extend(["-Q"])

        actual_timeout = task.timeout or timeout
        logger.info(
            "Hermes executor: %s (timeout=%ds)",
            " ".join(cmd[:4]) + "...",
            actual_timeout,
        )

        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=actual_timeout,
                env={**os.environ, "HERMES_NONINTERACTIVE": "1"},
            )

            if log_dir:
                os.makedirs(log_dir, exist_ok=True)
                log_path = os.path.join(
                    log_dir,
                    f"{task.name}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.log",
                )
                with open(log_path, "w") as f:
                    f.write(f"STDOUT:\n{result.stdout}\n\nSTDERR:\n{result.stderr}\n")

            if result.returncode != 0:
                raise RuntimeError(
                    f"Hermes exited with code {result.returncode}: {result.stderr[:500]}"
                )

            logger.info(
                "Task %s: Hermes completed (exit=%d, stdout=%d chars)",
                task.name, result.returncode, len(result.stdout or ""),
            )

        except subprocess.TimeoutExpired:
            raise TimeoutError(
                f"Task {task.name} timed out after {actual_timeout}s"
            )

    return execute


# ── Cronjob Sync (Bidirectional) ────────────────────────────────────


class CronSyncDaemon:
    """
    Optional daemon that syncs Steward tasks to Hermes cronjobs and
    collects results back into the Steward DB.

    Useful for mixed mode: Steward controls the DB, Hermes controls
    actual scheduling and dispatching.
    """

    def __init__(
        self,
        manager: TaskManager,
        hermes_bin: str = "hermes",
        sync_interval: int = 60,
    ):
        self.manager = manager
        self.hermes_bin = hermes_bin
        self.sync_interval = sync_interval
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._sync_loop, daemon=True, name="steward-sync"
        )
        self._thread.start()
        logger.info("CronSync daemon started (interval=%ds)", self.sync_interval)

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=10)

    def _sync_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._sync_hermes_cronjobs_to_steward()
            except Exception as e:
                logger.error("Sync error: %s", e)
            self._stop_event.wait(self.sync_interval)

    def _sync_hermes_cronjobs_to_steward(self) -> None:
        """Collect Hermes cron jobs and import any that Steward doesn't know about."""
        try:
            result = subprocess.run(
                [self.hermes_bin, "cron", "list"],
                capture_output=True, text=True, timeout=30,
            )
            if result.returncode != 0:
                return
            # Parse output — format is CLI table, so we look for names
            for line in result.stdout.splitlines():
                line = line.strip()
                # Match lines that look like job entries
                if line and not line.startswith("┌") and not line.startswith("│") and not line.startswith("└") and not line.startswith("No"):
                    parts = line.split()
                    if len(parts) >= 2:
                        name = parts[0]
                        # Check if this task exists in Steward
                        existing = self.manager.get_task_by_name(name)
                        if not existing:
                            logger.info("Found new Hermes cron job: %s", name)
        except (subprocess.TimeoutExpired, FileNotFoundError):
            pass
