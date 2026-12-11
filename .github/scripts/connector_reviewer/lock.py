"""This reviewer's run lock: one review per PR at a time
(`reviewer_core.run_lock` holds the rule)."""

from __future__ import annotations

from datetime import timedelta

from reviewer_core.run_lock import RunLock

from .identity import IDENTITY

WORKFLOW_FILE = "connector-reviewer.yaml"
# Must match `timeout-minutes:` of the review job in .github/workflows/connector-reviewer.yaml.
JOB_TIMEOUT = timedelta(minutes=45)
LOCK = RunLock(IDENTITY, WORKFLOW_FILE, command="/review", job_timeout=JOB_TIMEOUT)
BUSY_NOTE = LOCK.busy_note
run_name = LOCK.run_name
older_active_run = LOCK.older_active_run
