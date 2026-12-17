"""Tell "waiting for a worker" from "stuck" while an AE node reads ``Running``.

AE's ``native-status`` reports a node as ``Running`` from the moment it is
dispatched until it closes. That one status covers two states a wait has to
treat differently:

* **waiting for capacity.** The node's work is queued and no worker has taken it
  yet, typically because a shared platform pool scaled to zero is starting up.
  Nothing is wrong, and nothing the app under test owns is involved.
* **being worked on.** A worker took the work. If it then stops producing
  anything, that is the wedge a progress watchdog exists to catch.

Judged on node status alone, both look the same, so a wall-clock watchdog fails a
healthy run whenever a pool is cold. Temporal can tell the two apart, and this
module asks it. For each node that is still open it reads the node's child
workflow tree (see
:meth:`~application_sdk.testing.harness.temporal.TemporalServiceReader.workflow_liveness`)
and turns what it sees into two things the wait uses:

* a **progress mark**, the history length across each node's tree. It grows only
  when something really happens: a task completes, a child starts, a timer
  fires. Heartbeats and retry attempts do not count, on purpose, because an
  activity can heartbeat or retry while it is stuck.
* a **waiting flag**, true only when every open node's tree has pending work and
  none of it has ever been claimed by a worker. Time spent waiting holds the
  watchdog and is given back to the wait's ceiling, up to a capacity budget per
  wait; past that budget the wait stops and names the queue nothing claimed.

When liveness cannot be read (no route to Temporal, a denied read, a node whose
child workflow is not found) the watch reports nothing, and the wait behaves
exactly as it did without it.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from application_sdk.observability.logger_adaptor import get_logger
from application_sdk.testing.harness._poll import monotonic
from application_sdk.testing.harness.automation_engine.wire import (
    DAGNodeStatus,
    DAGRunResult,
)
from application_sdk.testing.harness.temporal._states import WorkflowLiveness

if TYPE_CHECKING:
    from application_sdk.testing.harness.temporal.client import TemporalServiceReader

logger = get_logger(__name__)

__all__ = ["CapacityWait", "NodeLivenessReader", "TemporalNodeLiveness"]

#: Consecutive failed liveness reads after which a watch stops reading for the
#: rest of the run. One failure is a blip; three in a row is a route that does not
#: work, and retrying it on every poll would only slow the wait down.
_MAX_READ_FAILURES = 3

#: Longest one node's liveness read may take, connect included. A frontend that
#: drops packets instead of refusing would otherwise hold every poll for as long
#: as the client's own connect retries last.
_READ_TIMEOUT_SECONDS = 20.0


@runtime_checkable
class NodeLivenessReader(Protocol):
    """Reads what one AE node's Temporal work is doing.

    The seam between the AE wait and Temporal. The wait does not know how
    Temporal is reached or how AE names a node's child workflow; the e2e harness
    supplies both.
    """

    async def read(self, run_id: str, node_id: str) -> WorkflowLiveness | None:
        """Return the node's tree, or ``None`` when it cannot be found.

        Args:
            run_id: The AE run.
            node_id: The DAG node.

        Returns:
            The liveness of the node's child workflow tree, or ``None`` when the
            node has no child workflow Temporal knows about.
        """
        ...


class TemporalNodeLiveness:
    """Reads an AE node's liveness from the tenant's Temporal.

    AE starts each node's work as a child workflow named ``{run_id}-{node_id}``,
    and a publish node that goes through the publish app as
    ``{run_id}-{node_id}-publish`` (``WorkflowExecutor`` in the automation
    engine). Both names are tried, in that order. A node whose child workflow
    has neither name has no reading, which leaves that node judged by its status
    alone.

    Args:
        reader: The Temporal reader, bound to the tenant's namespace. Owned by
            the caller, which closes it.
    """

    def __init__(self, reader: TemporalServiceReader) -> None:
        self._reader = reader

    async def read(self, run_id: str, node_id: str) -> WorkflowLiveness | None:
        """Return the node's child workflow tree, or ``None`` when there is none.

        Args:
            run_id: The AE run.
            node_id: The DAG node.

        Returns:
            The tree's liveness, or ``None``.
        """
        for workflow_id in (f"{run_id}-{node_id}", f"{run_id}-{node_id}-publish"):
            reading = await self._reader.workflow_liveness(workflow_id)
            if reading is not None:
                return reading
        return None


@dataclass(frozen=True, slots=True)
class CapacityWait:
    """A wait that stopped because nothing claimed a node's work in time.

    Attributes:
        nodes: The nodes whose work was waiting, sorted.
        queues: The queues nothing claimed, sorted. Empty when Temporal did not
            name them.
        waited_seconds: How long the work had been waiting without a break.
        budget_seconds: The capacity budget it exceeded.
    """

    nodes: tuple[str, ...]
    queues: tuple[str, ...]
    waited_seconds: float
    budget_seconds: float


class _LivenessWatch:
    """Reads each open node's liveness once per poll and keeps the ledger.

    Args:
        reader: Where liveness comes from.
        run_id: The AE run being waited on.
        capacity_wait_seconds: Longest unbroken wait for a worker before the wait
            stops, or ``None`` for no limit beyond the wait's own ceiling.
    """

    def __init__(
        self,
        reader: NodeLivenessReader,
        run_id: str,
        capacity_wait_seconds: float | None,
    ) -> None:
        self._reader = reader
        self._run_id = run_id
        self._capacity = capacity_wait_seconds
        self._failures = 0
        self._disabled = False
        self._mark = ""
        self._ticks = 0
        self._waiting_since: float | None = None
        self._last_observed: float | None = None
        self._was_waiting = False
        #: Seconds observed waiting for a worker across the whole run.
        self.waited_seconds = 0.0
        #: Set once an unbroken wait for a worker outlasts the capacity budget.
        self.capacity_exceeded: CapacityWait | None = None

    @property
    def fingerprint_suffix(self) -> str:
        """What the latest reading adds to the wait's progress fingerprint.

        The history mark changes whenever a tree records a real event. While
        every open node is waiting for a worker, a counter is appended that
        changes on every reading, which holds the watchdog for exactly as long as
        the waiting lasts. Empty when nothing was read, so the fingerprint is the
        node summary alone, as it was before this existed.
        """
        if not self._mark:
            return ""
        waiting = f"|waiting#{self._ticks}" if self._was_waiting else ""
        return f"|history:{self._mark}{waiting}"

    async def observe(self, result: DAGRunResult) -> None:
        """Read liveness for every open node in *result* and update the ledger."""
        now = monotonic()
        previous, self._last_observed = self._last_observed, now
        if self._disabled or result.status.is_terminal:
            self._mark = ""
            self._end_waiting()
            return
        readings = await self._read_open_nodes(result)
        if readings is None:
            # A failed read is no information. Everything stays as the last
            # good read left it, so the fingerprint does not change: blanking
            # the mark here would read as progress and reset the watchdog, and
            # a read that failed every other poll would then hold a stuck node
            # open until the ceiling.
            if self._disabled:
                self._mark = ""
                self._end_waiting()
            return
        self._mark = ",".join(
            f"{node}:{reading.history_length}"
            for node, reading in sorted(readings.items())
        )
        running = {
            node.name for node in result.nodes if node.status is DAGNodeStatus.RUNNING
        }
        waiting = (
            bool(readings)
            and running <= readings.keys()
            and all(reading.awaiting_worker for reading in readings.values())
        )
        if not waiting:
            self._end_waiting()
            return
        self._ticks += 1
        if self._was_waiting and previous is not None:
            self.waited_seconds += now - previous
        if self._waiting_since is None:
            self._waiting_since = now
            self._log_waiting(readings)
        self._was_waiting = True
        waited = now - self._waiting_since
        if self._capacity is not None and waited >= self._capacity:
            self.capacity_exceeded = CapacityWait(
                nodes=tuple(sorted(readings)),
                queues=_queues(readings),
                waited_seconds=waited,
                budget_seconds=self._capacity,
            )

    async def _read_open_nodes(
        self, result: DAGRunResult
    ) -> dict[str, WorkflowLiveness] | None:
        """Read each open node's tree, or ``None`` when the read failed.

        Pending nodes are read too, because AE can hold a node at ``Pending``
        while its child workflow is already running. A node with no child
        workflow yet simply has no reading.
        """
        readings: dict[str, WorkflowLiveness] = {}
        for node in result.nodes:
            if node.status.is_terminal:
                continue
            try:
                reading = await asyncio.wait_for(
                    self._reader.read(self._run_id, node.name),
                    timeout=_READ_TIMEOUT_SECONDS,
                )
            # conformance: ignore[E004] a liveness read is advisory; any failure falls back to the node-status watchdog, and the warning below records it
            except Exception:
                self._failures += 1
                self._disabled = self._failures >= _MAX_READ_FAILURES
                logger.warning(
                    "could not read Temporal liveness for node %s of AE run %s "
                    "(%d/%d)%s — the wait judges progress from node status alone",
                    node.name,
                    self._run_id,
                    self._failures,
                    _MAX_READ_FAILURES,
                    ", so it stops reading liveness for this run"
                    if self._disabled
                    else "",
                    exc_info=True,
                )
                return None
            if reading is not None and reading.open:
                readings[node.name] = reading
        self._failures = 0
        return readings

    def _end_waiting(self) -> None:
        if self._was_waiting:
            logger.info(
                "AE run %s: work was claimed by a worker after waiting %.0fs; "
                "the progress watchdog runs again",
                self._run_id,
                monotonic() - (self._waiting_since or monotonic()),
            )
        self._was_waiting = False
        self._waiting_since = None

    def _log_waiting(self, readings: dict[str, WorkflowLiveness]) -> None:
        queues = _queues(readings)
        logger.info(
            "AE run %s: node(s) %s are waiting for a worker on %s, which no "
            "worker has claimed yet (a pool starting from zero, most often). The "
            "progress watchdog is held and the wait is extended for as long as "
            "this lasts%s",
            self._run_id,
            ", ".join(sorted(readings)),
            ", ".join(queues) if queues else "a queue Temporal did not name",
            f", up to {self._capacity:.0f}s" if self._capacity is not None else "",
        )


def _queues(readings: dict[str, WorkflowLiveness]) -> tuple[str, ...]:
    """The unclaimed queues across every reading, sorted, without repeats."""
    return tuple(
        sorted(
            {
                queue
                for reading in readings.values()
                for queue in reading.unclaimed_queues
            }
        )
    )
