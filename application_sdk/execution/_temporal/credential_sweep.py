"""Release a run's per-worker state on this worker once the run has closed.

Two kinds of per-run state sit in a worker process, on whichever workers ran
the run's tasks:

* the credential directories ``credentials.utils`` wrote (a keytab, a private
  key), and
* the run's ``_app_state`` slot: the ``FileReference`` objects its tasks
  tracked and whatever the app cached there (an ``AsyncAtlanClient``, a
  source client). A slot is made when any of the run's tasks starts here, so
  a run whose tasks here only failed has one too, and
* the run's scratch directory on this worker, which releasing the slot
  removes: raw records, skip files, downloaded inputs.

A run's own ``cleanup_files`` reaches only the worker it runs on, and the
workflow never touches a worker's slot. So each worker sweeps its own: it asks
Temporal whether each run that left state behind has closed, and for every
closed run removes the credential directories and releases the slot — its
tracked local files and scratch directory deleted, each value closed. Whatever is left is released
when the worker shuts down.

The Temporal client calls live here, in the execution adapter; the registries
they read are ``app.base``'s.
"""

from __future__ import annotations

import asyncio

from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.service import RPCError, RPCStatusCode

from application_sdk._logging import get_logger
from application_sdk.execution._temporal.run_scope import (
    _remove_run_credential_dirs,
    _runs_with_credential_dirs,
)

logger = get_logger(__name__)

#: How often a worker asks Temporal about runs with state left behind.
#: A sweep with nothing tracked makes no calls.
SWEEP_INTERVAL_SECONDS = 60.0


async def _run_is_closed(client: Client, workflow_id: str, run_id: str) -> bool:
    """Whether Temporal reports the run as no longer running.

    A run Temporal no longer knows (past retention) counts as closed. Any
    other failure to ask counts as open, so the directory is kept and the
    next sweep asks again.
    """
    try:
        description = await client.get_workflow_handle(
            workflow_id, run_id=run_id
        ).describe()
    except RPCError as exc:
        if exc.status == RPCStatusCode.NOT_FOUND:
            return True
        logger.warning(
            "Could not read run status for the run-state sweep; "
            "retrying on the next sweep",
            exc_info=True,
        )
        return False
    return description.status != WorkflowExecutionStatus.RUNNING


async def sweep_closed_runs(client: Client) -> None:
    """Release this worker's state of every closed run.

    For each run with credential directories or an app-state slot here that
    Temporal reports closed, removes the directories and releases the slot.
    A run with nothing to release (no app-state slot, nothing of it running
    here, and no scratch directory on this disk to delete) is forgotten
    first, without asking Temporal. A run something of which still runs here
    is released on a later sweep (``run_holds``).
    """
    from application_sdk.app.base import (  # noqa: PLC0415 — circular: app.base imports the execution package
        _drop_run_if_nothing_to_release,
        _release_run_state,
        _runs_with_app_state,
    )

    credential_runs = _runs_with_credential_dirs()
    with_credential_dirs = set(credential_runs)
    runs = dict.fromkeys([*credential_runs, *_runs_with_app_state()])
    for workflow_id, run_id in runs:
        run = (workflow_id, run_id)
        # A run with nothing to release is forgotten without a Temporal call:
        # this worker tracks every run it took any task of, open runs included.
        if run not in with_credential_dirs and await _drop_run_if_nothing_to_release(
            run
        ):
            continue
        if await _run_is_closed(client, workflow_id, run_id):
            await _remove_run_credential_dirs((workflow_id, run_id))
            await _release_run_state((workflow_id, run_id))


async def remove_all_credential_dirs() -> None:
    """Remove every credential directory this worker still tracks."""
    for run in _runs_with_credential_dirs():
        await _remove_run_credential_dirs(run)


#: Bound on asking Temporal, at shutdown, which runs have closed. A run not
#: answered in time counts as open, so its scratch directory is kept.
_SHUTDOWN_STATUS_TIMEOUT_SECONDS = 10.0

#: How many of those status calls run at once.
_SHUTDOWN_STATUS_CONCURRENCY = 20


async def _closed_runs(
    client: Client, runs: list[tuple[str, str]]
) -> set[tuple[str, str]]:
    """The *runs* Temporal reports closed, asked concurrently and bounded.

    Any failure to ask, a timeout included, counts as open.
    """
    gate = asyncio.Semaphore(_SHUTDOWN_STATUS_CONCURRENCY)

    async def _ask(run: tuple[str, str]) -> bool:
        async with gate:
            try:
                return await _run_is_closed(client, *run)
            # conformance: ignore[E004] shutdown path; a run whose status cannot be read keeps its scratch directory
            except Exception:
                logger.warning(
                    "Could not read run status at shutdown; keeping the run's "
                    "scratch directory",
                    exc_info=True,
                )
                return False

    tasks = {run: asyncio.create_task(_ask(run)) for run in runs}
    if tasks:
        await asyncio.wait(tasks.values(), timeout=_SHUTDOWN_STATUS_TIMEOUT_SECONDS)
    closed: set[tuple[str, str]] = set()
    for run, task in tasks.items():
        if task.done() and not task.cancelled() and task.result():
            closed.add(run)
        else:
            task.cancel()
    return closed


async def release_all_runs(client: Client | None = None) -> None:
    """Release every run's state on this worker (shutdown).

    Removes every credential directory, then releases every app-state slot,
    closing what each holds. Runs after the Temporal worker has stopped, so
    no task on this worker can still be using either.

    A run's scratch directory is removed only when *client* is given and
    Temporal reports the run closed. An open run's directory is kept: another
    process on the same disk may still be working in it, and the disk of a
    restarted container outlives the process.
    """
    from application_sdk.app.base import (  # noqa: PLC0415 — circular: app.base imports the execution package
        _drain_state_releases,
        _release_run_state,
        _runs_with_app_state,
    )

    await remove_all_credential_dirs()
    # A release the stopped sweeper had under way has already taken its slot
    # out of _app_state, so it is finished here, not enumerated below.
    await _drain_state_releases()
    runs = _runs_with_app_state()
    closed = await _closed_runs(client, runs) if client is not None else set()
    for run in runs:
        await _release_run_state(run, keep_scratch_dir=run not in closed, shutdown=True)


async def run_sweeper(
    client: Client, interval_seconds: float = SWEEP_INTERVAL_SECONDS
) -> None:
    """Sweep every *interval_seconds* until cancelled."""
    while True:
        # conformance: ignore[P060] fixed-cadence sweeper interval, not a retry ladder
        await asyncio.sleep(interval_seconds)
        try:
            await sweep_closed_runs(client)
        # conformance: ignore[E004] a background sweep must outlive one failed pass; logged, retried next interval
        except Exception:
            logger.warning(
                "Run-state sweep failed; retrying next interval",
                exc_info=True,
            )
