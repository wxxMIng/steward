"""
Steward — Unified Task Management Framework for Hermes Agent.

Configuration: all settings controlled via environment variables.
Supports SQLite (dev) → GaussDB (prod) migration.
"""

import os
from pathlib import Path

# ── Database ────────────────────────────────────────────────────────
# SQLite: STEWARD_DB_PATH
# GaussDB (future): STEWARD_DB_DRIVER=gauss + STEWARD_DB_DSN
STEWARD_HOME = Path(
    os.getenv("STEWARD_HOME", Path.home() / ".steward")
)
STEWARD_DB_DRIVER = os.getenv("STEWARD_DB_DRIVER", "sqlite")
STEWARD_DB_PATH = os.getenv("STEWARD_DB_PATH", str(STEWARD_HOME / "steward.db"))
STEWARD_DB_DSN = os.getenv(
    "STEWARD_DB_DSN",
    f"sqlite:///{STEWARD_DB_PATH}",
)

# ── Agent Identity ───────────────────────────────────────────────────
# Each Hermes Agent instance should have a unique ID.
# In a multi-agent deployment, set this explicitly per instance.
STEWARD_AGENT_ID = os.getenv("STEWARD_AGENT_ID", os.getenv("HERMES_AGENT_ID", "hermes-default"))

# ── Concurrency & Lock ───────────────────────────────────────────────
STEWARD_LOCK_TIMEOUT = int(os.getenv("STEWARD_LOCK_TIMEOUT", "300"))   # seconds a lock is held
STEWARD_LOCK_RETRY_INTERVAL = int(os.getenv("STEWARD_LOCK_RETRY_INTERVAL", "5"))
STEWARD_MAX_CONCURRENT = int(os.getenv("STEWARD_MAX_CONCURRENT", "3"))

# ── Scheduler ────────────────────────────────────────────────────────
STEWARD_POLL_INTERVAL = int(os.getenv("STEWARD_POLL_INTERVAL", "30"))  # seconds
STEWARD_DEFAULT_TIMEOUT = int(os.getenv("STEWARD_DEFAULT_TIMEOUT", "600"))

# ── Hermes Integration ──────────────────────────────────────────────
# Path to the Hermes CLI binary
HERMES_BIN = os.getenv("HERMES_BIN", "hermes")
# If set, cron jobs created through steward proxy to Hermes cronjob tool
STEWARD_SYNC_TO_HERMES = os.getenv("STEWARD_SYNC_TO_HERMES", "true").lower() in ("1", "true", "yes")

# ── Ensure directories exist ─────────────────────────────────────────
STEWARD_HOME.mkdir(parents=True, exist_ok=True)
