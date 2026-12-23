"""Health check HTTP server for Temporal workers.

Workers run separately from handlers and need their own health endpoints
for Kubernetes liveness and readiness probes. This module provides a
lightweight HTTP server (using asyncio) that runs alongside the worker.

Endpoints:
    GET /health - Always returns 200 (container is running)
    GET /ready  - Returns 200 only if Temporal client is connected
    GET /live   - Returns 200 unless the worker's poll loop is confirmed dead
                  or its import machinery is wedged

Usage::

    from application_sdk.server.health import WorkerHealthServer

    # Start health server alongside worker
    async def run():
        health_server = WorkerHealthServer(port=8081)

        async with health_server:
            # Server is running on port 8081
            await worker.run()

    # Or manually start/stop
    health_server = WorkerHealthServer()
    await health_server.start()
    # ... run worker ...
    await health_server.stop()
"""

import asyncio
import contextlib
import math
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Any, Protocol

from typing_extensions import deprecated

from application_sdk.observability.logger_adaptor import get_logger
from application_sdk.server._import_wait import ImportWaitWatch

__all__ = [
    "build_worker_health_server",
    "HealthStatus",
    "run_health_server",
    "TemporalClientProtocol",
    "WorkerHealthServer",
]


logger = get_logger("health")


def _utc_now() -> datetime:
    """Return current UTC time (timezone-aware)."""
    return datetime.now(UTC)


def _monotonic() -> float:
    """Return the monotonic clock, for measuring the ``/live`` windows.

    Durations must not move with wall-clock steps (VM resume, NTP
    correction): a forward step would fail ``/live`` early and a backward one
    would keep a dead poll loop alive past its budget. The wall clock
    (``_utc_now``) is kept only for the ISO timestamps in the probe payload.
    A module-level wrapper so tests can patch it without patching
    ``time.monotonic``, which the event loop also reads.
    """
    return time.monotonic()


class TemporalClientProtocol(Protocol):
    """Protocol for Temporal client health checks.

    Defines the minimum interface needed to verify the client was initialised.
    """

    @property
    def identity(self) -> str:
        """Get the client identity."""
        ...


@dataclass
class HealthStatus:
    """Health check status response.

    Attributes:
        healthy: Whether the check passed.
        message: Human-readable status message.
        details: Additional details for debugging.
        checked_at: When the check was performed.
    """

    healthy: bool
    message: str = ""
    details: dict[str, Any] = field(default_factory=dict)
    checked_at: datetime = field(default_factory=_utc_now)

    def to_dict(self) -> dict[str, Any]:
        """Convert to JSON-serializable dict."""
        return {
            "healthy": self.healthy,
            "message": self.message,
            "details": self.details,
            "checked_at": self.checked_at.isoformat(),
        }


class WorkerHealthServer:
    """Lightweight health check HTTP server for workers.

    Provides health, readiness, and liveness endpoints for Kubernetes probes.
    Uses asyncio.Server directly to minimize dependencies (no FastAPI/aiohttp).

    The server can track Temporal client connectivity and worker activity
    for more sophisticated health checks.

    Attributes:
        port: Port to listen on (default 8081).
        host: Host to bind to (default 0.0.0.0).

    Example::

        # As context manager
        async with WorkerHealthServer(port=8081) as server:
            server.set_temporal_client(client)
            await worker.run()

        # Manual control
        server = WorkerHealthServer()
        await server.start()
        server.set_temporal_client(client)
        # ... run worker ...
        await server.stop()
    """

    def __init__(
        self,
        *,
        host: str = "0.0.0.0",
        port: int = 8081,
        max_idle_seconds: float | None = None,
        max_zero_poller_readings: int = 0,
        fatal_recovery_seconds: float = 0,
        max_import_wait_seconds: float = 0,
    ) -> None:
        """Initialize the health server.

        Args:
            host: Host to bind to.
            port: Port to listen on.
            max_idle_seconds: Optional liveness window. When a positive value is
                supplied, ``check_live`` reports unhealthy if no worker activity
                (activity execution or heartbeat) has been recorded within this
                many seconds, so a k8s ``livenessProbe`` can recycle a pod whose
                poll loop has silently stalled. Leave ``None``/``0`` (the
                default) to disable the window — enable it only for
                continuously-busy queues, since a positive value false-positives
                on a legitimately idle queue (see BLDX-1552). Note the window is
                refreshed at activity start and on every ``activity.heartbeat()``:
                even on a busy queue, an activity that runs longer than the
                window without heartbeating will trip ``/live`` mid-execution, so
                set the window strictly larger than the longest non-heartbeating
                activity.
            max_zero_poller_readings: When positive, ``check_live`` reports
                unhealthy once this many consecutive definitive zero-poller
                readings have been recorded (FND-4641). ``unknown`` and
                ``polling`` readings reset the count. ``0`` disables the check.
            fatal_recovery_seconds: When positive, ``check_live`` reports
                unhealthy once a fatal poll error has gone this many seconds
                without a later ``polling`` reading (FND-4641). ``0`` disables
                the check.
            max_import_wait_seconds: When positive, ``check_live`` reports
                unhealthy once a thread has waited longer than this on the
                same module import lock (FND-5531). A deadlock interrupt
                delivered inside ``importlib`` can strand such a wait forever,
                and every later import of that module then hangs. See
                ``application_sdk/server/_import_wait.py``. ``0`` disables the
                check.
        """
        self.host = host
        self.port = port
        self._server: asyncio.Server | None = None
        self._temporal_client: TemporalClientProtocol | None = None
        self._started_at: datetime | None = None
        self._last_activity: datetime | None = None
        # Monotonic twin of ``_last_activity``: the idle window is measured on
        # this, the wall-clock value is only served in the payload.
        self._last_activity_mono: float | None = None
        self._request_count: int = 0
        # Poll-loop diagnostics (ARUN-1127), served on ``/ready`` and ``/live``.
        # Two of them also gate ``/live`` (FND-4641): a sustained definitive
        # zero-poller reading, and a fatal poll error with no recovery. Both fail
        # open on anything that is not definitive evidence of a dead poll loop.
        # See ``execution/_temporal/supervisor.py::_observe_worker_poll_state``
        # for the readings.
        self._last_fatal_at: datetime | None = None
        self._last_fatal_type: str | None = None
        self._fatal_count: int = 0
        self._last_poller_counts: dict[str, float] | None = None
        self._last_poller_read_at: datetime | None = None
        self._consecutive_zero_readings: int = 0
        # Set on the first fatal since the last ``polling`` reading, cleared by
        # the next one. Kept at the first fatal so a crash loop that never
        # recovers cannot keep pushing the bound out.
        self._fatal_unrecovered_since: datetime | None = None
        # Monotonic twin of ``_fatal_unrecovered_since``, which the recovery
        # window is measured on.
        self._fatal_unrecovered_since_mono: float | None = None
        self._max_zero_poller_readings: int = max(0, int(max_zero_poller_readings))
        self._fatal_recovery_seconds: float | None = (
            fatal_recovery_seconds
            if fatal_recovery_seconds > 0 and math.isfinite(fatal_recovery_seconds)
            else None
        )
        self._max_import_wait_seconds: float | None = (
            max_import_wait_seconds
            if max_import_wait_seconds > 0 and math.isfinite(max_import_wait_seconds)
            else None
        )
        self._import_wait_watch: ImportWaitWatch | None = (
            ImportWaitWatch(self._max_import_wait_seconds)
            if self._max_import_wait_seconds is not None
            else None
        )
        # Reject non-finite windows to match the env loader
        # (``_load_worker_liveness_max_idle_seconds``): an ``inf`` window is set
        # but can never trip (``idle > inf`` is always False) and ``nan``
        # comparisons are always False too — both are silently useless, so treat
        # them as disabled.
        self._max_idle_seconds: float | None = (
            max_idle_seconds
            if max_idle_seconds
            and max_idle_seconds > 0
            and math.isfinite(max_idle_seconds)
            else None
        )

    def set_temporal_client(self, client: TemporalClientProtocol) -> None:
        """Set the Temporal client for readiness checks.

        Args:
            client: Temporal client to use for connectivity checks.
        """
        self._temporal_client = client

    def record_activity(self) -> None:
        """Record that the worker performed activity.

        Call this when the worker processes a task to update liveness tracking.
        """
        self._last_activity = _utc_now()
        self._last_activity_mono = _monotonic()

    def record_worker_fatal(self, exc: BaseException) -> None:
        """Record that a worker poll loop died with a fatal error.

        Wired to Temporal's ``on_fatal_error`` hook, which fires the moment a
        poll task raises. Only the exception *type* is retained: the full cause
        chain goes to the logs instead, because the probe payload is served over
        HTTP and a gRPC status repr can carry response metadata.
        """
        now = _utc_now()
        self._last_fatal_at = now
        self._last_fatal_type = type(exc).__name__
        self._fatal_count += 1
        if self._fatal_unrecovered_since_mono is None:
            self._fatal_unrecovered_since = now
            self._fatal_unrecovered_since_mono = _monotonic()

    def record_poller_counts(self, counts: dict[str, float] | None) -> None:
        """Record sdk-core's live poller gauge, keyed by poller type.

        ``None`` means the gauge could not be read (unknown), which is recorded
        as such and never as zero. Only a definitive all-zero reading extends
        the zero streak; any positive reading also counts as recovery from a
        prior fatal poll error.
        """
        self._last_poller_counts = counts
        self._last_poller_read_at = _utc_now()
        if counts is None:
            self._consecutive_zero_readings = 0
        elif sum(counts.values()) > 0:
            self._consecutive_zero_readings = 0
            self._fatal_unrecovered_since = None
            self._fatal_unrecovered_since_mono = None
        else:
            self._consecutive_zero_readings += 1

    def _poll_diagnostics(self) -> dict[str, Any]:
        """Poll-loop diagnostic fields shared by ``/ready`` and ``/live``."""
        return {
            "poller_counts": self._last_poller_counts,
            "poller_counts_read_at": (
                self._last_poller_read_at.isoformat()
                if self._last_poller_read_at
                else None
            ),
            "last_fatal_at": (
                self._last_fatal_at.isoformat() if self._last_fatal_at else None
            ),
            "last_fatal_type": self._last_fatal_type,
            "fatal_count": self._fatal_count,
            "consecutive_zero_poller_readings": self._consecutive_zero_readings,
            "fatal_unrecovered_since": (
                self._fatal_unrecovered_since.isoformat()
                if self._fatal_unrecovered_since
                else None
            ),
        }

    def _poll_loop_failure(self) -> str | None:
        """Why ``/live`` should fail on poll-loop evidence, or ``None``."""
        if (
            self._max_zero_poller_readings
            and self._consecutive_zero_readings >= self._max_zero_poller_readings
        ):
            return "Worker reports zero active pollers"
        if (
            self._fatal_recovery_seconds is not None
            and self._fatal_unrecovered_since_mono is not None
            and _monotonic() - self._fatal_unrecovered_since_mono
            > self._fatal_recovery_seconds
        ):
            return "Worker poll loop failed fatally and has not recovered"
        return None

    async def check_health(self) -> HealthStatus:
        """Basic health check - is the process running?

        Always returns healthy if the server is running.
        """
        return HealthStatus(
            healthy=True,
            message="Worker process is running",
            details={
                "started_at": self._started_at.isoformat()
                if self._started_at
                else None,
                "request_count": self._request_count,
            },
        )

    async def check_ready(self) -> HealthStatus:
        """Readiness check - has the worker successfully initialised?

        Returns healthy once the Temporal client has been configured, which
        happens after a successful connection to Temporal at startup.

        Workers do not serve HTTP traffic, so Kubernetes readiness routing does
        not apply to them. The sole purpose of this probe is to delay task
        dispatch until the worker process is fully up. Making a live Temporal
        gRPC call here is wrong: it fails under event-loop load and causes the
        probe to return 503, which Kubernetes treats as a pod kill trigger.
        """
        if self._temporal_client is None:
            return HealthStatus(
                healthy=False,
                message="Temporal client not configured",
            )

        return HealthStatus(
            healthy=True,
            message="Worker is ready",
            details={
                "identity": self._temporal_client.identity,
                **self._poll_diagnostics(),
            },
        )

    async def check_live(self) -> HealthStatus:
        """Liveness check - is the worker still doing work?

        Kubernetes uses this to decide whether to restart the pod. Fails when:

        * sdk-core's poller gauge has read a definitive zero for
          ``max_zero_poller_readings`` consecutive readings (FND-4641);
        * a fatal poll error has gone ``fatal_recovery_seconds`` without a
          later ``polling`` reading (FND-4641);
        * a thread has waited longer than ``max_import_wait_seconds`` on the
          same module import lock, which a deadlock interrupt delivered inside
          ``importlib`` leaves stranded forever (FND-5531). The rest of the
          process keeps polling, so no poll-loop check sees it; or
        * a liveness window is configured (``max_idle_seconds``) and no worker
          activity has been recorded within it — an opt-in proxy for a silently
          stalled poll loop, disabled by default because it false-positives on
          legitimately idle queues (see BLDX-1552).

        The restart supervisor (``execution/_temporal/supervisor.py``) already recovers a worker whose
        ``run()`` returns/raises, so this probe targets the harder cases where
        the poll loop parks, or the process stops being able to run its work,
        without the worker ever exiting.

        Returns healthy otherwise.
        """
        last_activity_iso = (
            self._last_activity.isoformat() if self._last_activity else None
        )

        poll_failure = self._poll_loop_failure()
        if poll_failure is not None:
            return HealthStatus(
                healthy=False,
                message=poll_failure,
                details={
                    "last_activity": last_activity_iso,
                    "max_zero_poller_readings": self._max_zero_poller_readings,
                    "fatal_recovery_seconds": self._fatal_recovery_seconds,
                    **self._poll_diagnostics(),
                },
            )

        stuck_import = (
            self._import_wait_watch.check()
            if self._import_wait_watch is not None
            else None
        )
        if stuck_import is not None:
            return HealthStatus(
                healthy=False,
                message="Worker import machinery is wedged",
                details={
                    "last_activity": last_activity_iso,
                    "stuck_import_module": stuck_import.module,
                    "stuck_import_thread": stuck_import.thread,
                    "stuck_import_waited_seconds": stuck_import.waited_seconds,
                    "stuck_import_site": stuck_import.import_site,
                    "max_import_wait_seconds": self._max_import_wait_seconds,
                    **self._poll_diagnostics(),
                },
            )

        if self._max_idle_seconds is not None and self._last_activity_mono is not None:
            idle_seconds = _monotonic() - self._last_activity_mono
            if idle_seconds > self._max_idle_seconds:
                return HealthStatus(
                    healthy=False,
                    message="No worker activity within liveness window",
                    details={
                        "last_activity": last_activity_iso,
                        "idle_seconds": idle_seconds,
                        "max_idle_seconds": self._max_idle_seconds,
                        # The poll-loop evidence matters most on this 503: it is
                        # the probe an operator reaches for when the worker looks
                        # stalled, so surface the same diagnostics the healthy
                        # branch serves.
                        **self._poll_diagnostics(),
                    },
                )

        return HealthStatus(
            healthy=True,
            message="Worker is responsive",
            details={
                "last_activity": last_activity_iso,
                **self._poll_diagnostics(),
            },
        )

    async def _handle_request(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """Handle an incoming HTTP request.

        Parses the request path and returns the appropriate health status.
        """
        self._request_count += 1

        try:
            # Read request line
            request_line = await asyncio.wait_for(
                reader.readline(),
                timeout=5.0,
            )
            request_text = request_line.decode("utf-8").strip()

            # Parse method and path
            parts = request_text.split(" ")
            if len(parts) < 2:
                await self._send_response(
                    writer, HTTPStatus.BAD_REQUEST, {"error": "Invalid request"}
                )
                return

            method, path = parts[0], parts[1]

            # Only accept GET requests
            if method != "GET":
                await self._send_response(
                    writer,
                    HTTPStatus.METHOD_NOT_ALLOWED,
                    {"error": "Method not allowed"},
                )
                return

            # Route to appropriate handler
            if path == "/health":
                status = await self.check_health()
            elif path == "/ready":
                status = await self.check_ready()
            elif path == "/live":
                status = await self.check_live()
            else:
                await self._send_response(
                    writer, HTTPStatus.NOT_FOUND, {"error": "Not found"}
                )
                return

            # Send response
            http_status = (
                HTTPStatus.OK if status.healthy else HTTPStatus.SERVICE_UNAVAILABLE
            )
            await self._send_response(writer, http_status, status.to_dict())

        except TimeoutError:
            logger.debug("Health check request timed out")
        except Exception as e:
            logger.warning("Error handling health check request", exc_info=True)
            # Best-effort error response to client; outer except already logged with exc_info.
            with contextlib.suppress(ConnectionResetError, BrokenPipeError, OSError):
                await self._send_response(
                    writer, HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(e)}
                )
        finally:
            writer.close()
            with contextlib.suppress(ConnectionResetError, BrokenPipeError, OSError):
                await writer.wait_closed()

    async def _send_response(
        self,
        writer: asyncio.StreamWriter,
        status: HTTPStatus,
        body: dict[str, Any],
    ) -> None:
        """Send an HTTP response.

        Args:
            writer: The stream writer to send to.
            status: HTTP status code.
            body: JSON body to send.
        """
        import msgspec  # noqa: PLC0415 — msgspec; lazy use only on health metrics

        body_bytes = msgspec.json.encode(body)
        response = (
            f"HTTP/1.1 {status.value} {status.phrase}\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(body_bytes)}\r\n"
            f"Connection: close\r\n"
            f"\r\n"
        )
        writer.write(response.encode("utf-8"))
        writer.write(body_bytes)
        await writer.drain()

    async def start(self) -> None:
        """Start the health check server.

        Raises:
            OSError: If the port is already in use.
        """
        if self._server is not None:
            logger.warning("Health server already running")
            return

        self._server = await asyncio.start_server(
            self._handle_request,
            self.host,
            self.port,
        )
        self._started_at = _utc_now()

        logger.info("Health server started: host=%s port=%d", self.host, self.port)

    async def stop(self) -> None:
        """Stop the health check server."""
        if self._server is None:
            return

        self._server.close()
        await self._server.wait_closed()
        self._server = None

        logger.info("Health server stopped")

    async def __aenter__(self) -> "WorkerHealthServer":
        """Start server as context manager."""
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: Any,
    ) -> None:
        """Stop server when exiting context."""
        await self.stop()


def build_worker_health_server(
    *, port: int, client: TemporalClientProtocol
) -> WorkerHealthServer:
    """Build a ``WorkerHealthServer`` wired for the worker liveness window.

    Shared by ``run_worker_mode`` and ``run_combined_mode`` (``main.py``) so the
    liveness-window wiring (BLDX-1552) lives beside ``WorkerHealthServer`` rather
    than growing ``main.py``. The window comes from
    ``ATLAN_WORKER_LIVENESS_MAX_IDLE_SECONDS`` (default disabled); the
    poll-loop checks (FND-4641) from ``ATLAN_WORKER_LIVENESS_MAX_ZERO_POLLER_READINGS``
    and ``ATLAN_WORKER_LIVENESS_FATAL_RECOVERY_SECONDS``; the import-wait check
    (FND-5531) from ``ATLAN_WORKER_LIVENESS_MAX_IMPORT_WAIT_SECONDS``. The per-mode
    ``on_activity`` recorder is wired separately in each ``_build_worker()``
    closure, since it depends on the mode's worker.

    Args:
        port: Port the health server binds to.
        client: Temporal client used for the readiness check.

    Returns:
        A configured (not yet started) ``WorkerHealthServer``.
    """
    # Lazy import: defers the os.getenv read behind WORKER_LIVENESS_MAX_IDLE_SECONDS
    # (evaluated at constants-module import time) until a worker/combined boot
    # actually builds the health server.
    from application_sdk.constants import (  # noqa: PLC0415 — cold path: worker/combined boot only
        WORKER_LIVENESS_FATAL_RECOVERY_SECONDS,
        WORKER_LIVENESS_MAX_IDLE_SECONDS,
        WORKER_LIVENESS_MAX_IMPORT_WAIT_SECONDS,
        WORKER_LIVENESS_MAX_ZERO_POLLER_READINGS,
    )

    server = WorkerHealthServer(
        port=port,
        max_idle_seconds=WORKER_LIVENESS_MAX_IDLE_SECONDS,
        max_zero_poller_readings=WORKER_LIVENESS_MAX_ZERO_POLLER_READINGS,
        fatal_recovery_seconds=WORKER_LIVENESS_FATAL_RECOVERY_SECONDS,
        max_import_wait_seconds=WORKER_LIVENESS_MAX_IMPORT_WAIT_SECONDS,
    )
    server.set_temporal_client(client)
    return server


@deprecated(
    "run_health_server is deprecated; construct WorkerHealthServer (or call "
    "build_worker_health_server) and start it with `async with` — will be "
    "removed in v4.0.0."
)
async def run_health_server(
    *,
    host: str = "0.0.0.0",
    port: int = 8081,
    temporal_client: TemporalClientProtocol | None = None,
    max_idle_seconds: float | None = None,
) -> WorkerHealthServer:
    """Create and start a health server.

    Convenience function that creates a server, optionally sets the
    Temporal client, and starts it.

    .. deprecated:: 3.56
        Use :class:`WorkerHealthServer` directly (``async with``) or
        :func:`build_worker_health_server`. Will be removed in v4.0.0.

    Args:
        host: Host to bind to.
        port: Port to listen on.
        temporal_client: Optional Temporal client for readiness checks.
        max_idle_seconds: Optional liveness window forwarded to
            :class:`WorkerHealthServer`. Leave ``None``/``0`` (the default) to
            disable the window (see the constructor for the enable-time caveat).

    Returns:
        Running WorkerHealthServer instance.

    Example::

        server = await run_health_server(
            port=8081,
            temporal_client=client,
        )
        # ... run worker ...
        await server.stop()
    """
    server = WorkerHealthServer(host=host, port=port, max_idle_seconds=max_idle_seconds)

    if temporal_client:
        server.set_temporal_client(temporal_client)

    await server.start()
    return server
