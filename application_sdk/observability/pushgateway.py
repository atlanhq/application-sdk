"""Prometheus Pushgateway client for short-lived workers.

Workers don't run a FastAPI server, so Prometheus has no scrape target.
Instead they push the global ``prometheus_client.REGISTRY`` to a Pushgateway
periodically and on shutdown.

The OTel ``PrometheusMetricReader`` already writes all OTel instruments
(MetricsInterceptor outputs + custom user metrics from
``application_sdk.observability.metrics``) into ``prometheus_client.REGISTRY``,
so a single push covers everything.

Temporal Rust-core metrics live on a separate localhost endpoint
(``127.0.0.1:9464``). ``TemporalCoreCollector`` registers a
``prometheus_client`` Collector that fetches and re-parses that endpoint on
each scrape, so Temporal core metrics flow through the same registry and ride
along with every push.
"""

from __future__ import annotations

import asyncio
import re
import socket
import threading
import time
from collections.abc import Iterable
from typing import TYPE_CHECKING
from urllib.error import HTTPError, URLError

import httpx
from prometheus_client import (
    REGISTRY,
    CollectorRegistry,
    delete_from_gateway,
    push_to_gateway,
)
from prometheus_client.exposition import default_handler
from prometheus_client.parser import text_string_to_metric_families

from application_sdk import _deprecation
from application_sdk._runtime.offload import run_in_thread
from application_sdk.constants import TEMPORAL_CORE_METRICS_MAX_BYTES
from application_sdk.observability.logger_adaptor import get_logger
from application_sdk.observability.pushgateway_errors import (
    PushGatewayJobRequiredError,
    PushGatewayUrlRequiredError,
)
from application_sdk.observability.temporal_core_metrics import (
    CoreMetricsUnavailable,
    fetch_core_metrics_blocking,
)

#: Regex extracting ``push_time_seconds{labels} value`` lines from a
#: Pushgateway ``/metrics`` response. The Pushgateway emits one such series
#: per ``{job, ...}`` group, recording when that group last received a push.
_PUSH_TIME_LINE = re.compile(
    r"^push_time_seconds\{(?P<labels>.*)\}\s+(?P<ts>[0-9.eE+\-]+)$",
    re.MULTILINE,
)
#: Regex parsing one ``key="value"`` pair out of a Prometheus label string.
_LABEL_PAIR = re.compile(r'(\w+)="([^"]*)"')

if TYPE_CHECKING:
    from prometheus_client.metrics_core import Metric

logger = get_logger(__name__)


class TemporalCoreCollector:
    """Bridge Temporal's Rust-core Prometheus endpoint into the OTel registry.

    Registered once with ``prometheus_client.REGISTRY``. On each scrape (i.e.
    each Pushgateway push or each ``/metrics`` GET on the server) it fetches
    the Temporal exposition text from a loopback URL, parses it, and yields
    the metric families. Failures are silent — we never want a flaky Temporal
    sidecar to break the entire metrics pipeline.
    """

    def __init__(
        self,
        url: str,
        timeout_s: float = 1.0,
        max_bytes: int | None = None,
    ) -> None:
        self._url = url
        self._timeout_s = timeout_s
        # None → ATLAN_TEMPORAL_CORE_METRICS_MAX_BYTES, the cap shared by
        # every reader of the core endpoint.
        self._max_bytes = (
            TEMPORAL_CORE_METRICS_MAX_BYTES if max_bytes is None else max_bytes
        )

    def collect(self) -> Iterable[Metric]:
        try:
            # Bounded read: a high-cardinality core exporter must not make
            # every push allocate an unbounded body.
            read = fetch_core_metrics_blocking(
                self._url, timeout_s=self._timeout_s, max_bytes=self._max_bytes
            )
            if isinstance(read, CoreMetricsUnavailable):
                logger.debug(
                    "Temporal-core metric scrape of %s unusable (%s, cap %d bytes); skipping this cycle",
                    self._url,
                    read.reason,
                    self._max_bytes,
                )
                return
            yield from text_string_to_metric_families(
                read.body.decode("utf-8", errors="replace")
            )
        # conformance: ignore[E004] best-effort scrape; exc_info already present; transient hiccup must not poison the push
        except Exception:
            # Best-effort — a transient Temporal core hiccup must not poison the push.
            logger.debug(
                "Temporal-core metric scrape failed; skipping this cycle",
                exc_info=True,
            )
            return


def _default_grouping_key() -> dict[str, str]:
    # Do NOT include task_queue here: Temporal metrics already carry task_queue
    # as a metric label, and the Pushgateway rejects pushes where a label appears
    # in both the metric body and the grouping-key URL path (400 Bad Request).
    return {"instance": socket.gethostname()}


def _is_timeout(error: BaseException) -> bool:
    """Whether a ``delete_from_gateway`` failure was the HTTP timeout firing.

    urllib raises a read timeout as ``TimeoutError`` and wraps a connect
    timeout in ``URLError(reason=TimeoutError)``.
    """
    if isinstance(error, TimeoutError):
        return True
    return isinstance(error, URLError) and isinstance(error.reason, TimeoutError)


def _warn_task_queue_deprecated() -> None:
    """Warn that ``PushGatewayClient(task_queue=...)`` is accepted but ignored.

    A module-level helper rather than inline in ``PushGatewayClient.__init__``:
    the deprecation scanner attributes a warn emitted directly by ``__init__``
    to the whole class, and only this parameter is deprecated.
    ``stacklevel=3`` points at the code constructing the client.
    """
    _deprecation.warn_deprecated(
        "PushGatewayClient(task_queue=...)",
        "PushGatewayClient(...) without task_queue",
        "4.0.0",
        note="the parameter is ignored",
        stacklevel=3,
    )


def _log_push_failure(error: HTTPError, request_body: bytes) -> None:
    """Log a Pushgateway 4xx with the response body and the offending request lines.

    The bare HTTPError discards the response body, which is where Pushgateway
    puts the rejection reason (e.g. "second TYPE line for metric name 'x'",
    "invalid metric name in comment"). When the reason references a line
    number, also include a ±2 line slice of the request body to make the
    cause visible without re-running.

    Wrapped so a bug in the diagnostic itself never replaces the HTTPError
    that ``_run`` expects to catch and retry.
    """
    try:
        resp = ""
        try:
            resp = error.read().decode("utf-8", errors="replace")[:2000]
        except Exception:  # noqa: S110, BLE001 — diagnostic-only; diagnostic-only inner read; failure to decode response body must not replace the outer HTTPError
            pass
        msg = (
            f"Pushgateway PUT {error.url} returned {error.code}: {resp or error.reason}"
        )
        m = re.search(r"line (\d+)", resp)
        if m and request_body:
            line_no = int(m.group(1))
            lines = request_body.decode("utf-8", errors="replace").splitlines()
            lo, hi = max(0, line_no - 3), min(len(lines), line_no + 2)
            snippet = "\n".join(
                f"{'>>>' if (lo + i + 1) == line_no else '   '} {lo + i + 1}: {ln}"
                for i, ln in enumerate(lines[lo:hi])
            )
            msg += f"\n{snippet}"
        logger.warning(msg)
    except Exception:
        logger.warning("Pushgateway PUT failed (%s)", error, exc_info=True)


class PushGatewayClient:
    """Periodic + shutdown Prometheus Pushgateway pusher.

    Usage::

        client = PushGatewayClient(
            url="http://pushgateway:9091",
            job="my-app-worker",
            grouping_key={"instance": "host-1", "task_queue": "default"},
            interval_s=30.0,
        )
        await client.start()
        ...
        await client.stop()
    """

    def __init__(
        self,
        *,
        url: str,
        job: str,
        grouping_key: dict[str, str] | None = None,
        interval_s: float = 30.0,
        delete_on_shutdown: bool = False,
        sweep_stale_on_start: bool = False,
        sweep_staleness_seconds: float = 300.0,
        http_timeout_s: float = 10.0,
        shutdown_delete_delay_s: float = 35.0,
        registry: CollectorRegistry = REGISTRY,
        task_queue: str | None = None,
    ) -> None:
        # None, not "", is the default so an explicit task_queue="" warns too.
        if task_queue is not None:
            _warn_task_queue_deprecated()
        if not url:
            raise PushGatewayUrlRequiredError()
        if not job:
            raise PushGatewayJobRequiredError()
        self._url = url
        self._job = job
        self._grouping_key = grouping_key or _default_grouping_key()
        self._interval_s = interval_s
        self._delete_on_shutdown = delete_on_shutdown
        self._sweep_stale_on_start = sweep_stale_on_start
        self._sweep_staleness_seconds = sweep_staleness_seconds
        self._http_timeout_s = http_timeout_s
        self._shutdown_delete_delay_s = shutdown_delete_delay_s
        self._registry = registry
        self._task: asyncio.Task[None] | None = None
        self._sweep_task: asyncio.Task[None] | None = None
        # One abort token per sweep, set by stop(): the sweep thread checks it
        # between DELETEs, because a cancelled await does not stop the thread
        # it was waiting on. start() makes a fresh token rather than clearing
        # this one, so a restart cannot revive a stopped sweep whose thread is
        # still blocked in a DELETE.
        self._sweep_abort = threading.Event()
        self._stopped = asyncio.Event()

    async def start(self) -> None:
        """Start the periodic pusher and return without waiting on the gateway.

        The stale-group sweep runs as a background task: it makes one GET plus
        one DELETE per stale group, each bounded only by ``http_timeout_s``,
        so awaiting it here would hold the worker's first poll behind a
        degraded gateway or a long tail of crash-loop leftovers.
        """
        if self._task is not None:
            return
        self._stopped.clear()
        self._task = asyncio.create_task(self._run(), name="pushgateway-pusher")
        if self._sweep_stale_on_start:
            self._sweep_abort = threading.Event()
            self._sweep_task = asyncio.create_task(
                self._sweep_in_background(self._sweep_abort),
                name="pushgateway-stale-sweep",
            )
        logger.info(
            "Pushgateway pusher started: url=%s job=%s interval_s=%s grouping_key=%s",
            self._url,
            self._job,
            self._interval_s,
            self._grouping_key,
        )

    async def push_now(self) -> None:
        await run_in_thread(self._push_blocking)

    async def _sweep_in_background(self, abort: threading.Event) -> None:
        try:
            await run_in_thread(self._sweep_stale_predecessors_blocking, abort)
        except Exception:
            logger.warning(
                "Pushgateway startup sweep failed; stale groups stay until the next pod's sweep",
                exc_info=True,
            )

    async def stop(self) -> None:
        self._stopped.set()
        self._sweep_abort.set()
        if self._sweep_task is not None:
            self._sweep_task.cancel()
            try:
                await self._sweep_task
            except (asyncio.CancelledError, Exception):  # noqa: S110, BLE001 — shutdown cleanup; the sweep is best-effort and logs its own failures
                pass
            self._sweep_task = None
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: S110, BLE001 — task cancellation is the goal; surface nothing on shutdown; shutdown cleanup; task cancellation swallows all exceptions by design
                pass
            self._task = None

        # Final push to capture metrics emitted between the last interval tick
        # and shutdown.
        try:
            await self.push_now()
        except Exception:
            logger.warning("Final Pushgateway push failed", exc_info=True)

        if self._delete_on_shutdown:
            # Sleep before DELETE so Prometheus has at least one scrape window
            # to read the just-pushed final batch. Without this, the DELETE
            # fires within milliseconds of the push and Prometheus' next scrape
            # finds nothing — the last interval of metrics (often the failure
            # increments that triggered scale-down) is lost. This runs under
            # the post-drain exit deadline, and the delay is derived from the
            # pod's grace period when one is declared, so a short grace
            # shrinks it rather than letting SIGKILL land mid-hold.
            if self._shutdown_delete_delay_s > 0:
                logger.info(
                    "Holding Pushgateway group for %.0fs before DELETE so "
                    "Prometheus can scrape the final push",
                    self._shutdown_delete_delay_s,
                )
                try:
                    await asyncio.sleep(self._shutdown_delete_delay_s)
                except asyncio.CancelledError:
                    # If shutdown is itself being cancelled (e.g. caller bound
                    # __aexit__ to a tighter timeout), skip the delay and the
                    # DELETE — the group will be reaped by the next pod's
                    # startup sweep instead.
                    raise
            try:
                await run_in_thread(self._delete_blocking)
            except Exception:
                logger.warning("Pushgateway delete on shutdown failed", exc_info=True)

    async def _run(self) -> None:
        try:
            while not self._stopped.is_set():
                try:
                    await asyncio.wait_for(
                        self._stopped.wait(), timeout=self._interval_s
                    )
                except TimeoutError:  # conformance: ignore[E002,E014] wait_for timeout = push interval elapsed; loop continues
                    pass
                if self._stopped.is_set():
                    return
                try:
                    await self.push_now()
                except Exception:
                    logger.warning("Pushgateway push failed", exc_info=True)
        except asyncio.CancelledError:
            return

    def _push_blocking(self) -> None:
        captured: dict[str, bytes] = {"data": b""}

        def capturing_handler(url, method, timeout, headers, data):
            captured["data"] = data
            return default_handler(url, method, timeout, headers, data)

        try:
            push_to_gateway(
                self._url,
                job=self._job,
                registry=self._registry,
                grouping_key=self._grouping_key,
                timeout=self._http_timeout_s,
                handler=capturing_handler,
            )
        except HTTPError as error:
            _log_push_failure(error, captured["data"])
            raise

    def _delete_blocking(self) -> None:
        delete_from_gateway(
            self._url,
            job=self._job,
            grouping_key=self._grouping_key,
            timeout=self._http_timeout_s,
        )

    def _sweep_stale_predecessors_blocking(
        self, abort: threading.Event | None = None
    ) -> None:
        """Reap stale ``{job=mine, instance=other}`` groups left by previous
        worker pods that died before they could DELETE themselves (OOM kill,
        eviction, SIGKILL, node loss).

        Safety guards layered top-to-bottom:

        1. **Strict job-equality** — never touch groups with a different
           ``job`` label, even on a multi-tenant gateway.
        2. **Skip own grouping_key** — defensively avoid reaping ourselves
           if any pre-existing series remains under our own group.
        3. **Threshold gate** — leave any group whose last push is more
           recent than ``self._sweep_staleness_seconds``. This protects
           live siblings during Temporal Worker Deployments overlap (old
           pod still draining workflows pushes every 30 s).
        4. **Soft-fail per group** — one DELETE refused (4xx/5xx, connection
           reset) must not abort the rest of the sweep.
        5. **Stop on the first DELETE timeout** — a gateway that lets one
           DELETE hang to the timeout will hang the next one too, so the
           sweep gives up rather than spend one full timeout per group.
           It also stops between DELETEs once *abort* is set (``stop()``
           sets the token of the sweep it started).

        Runs once on startup, in the background beside the periodic push
        loop (``start()`` does not wait for it). Failures here never block
        the worker — they only mean the leak persists until the next pod's
        sweep.
        """

        # 1. Fetch the gateway's exposition. push_time_seconds is the
        # bookkeeping series the gateway emits per group; we use it to
        # discover groups and determine staleness in a single hop.
        try:
            with httpx.Client(timeout=self._http_timeout_s) as client:
                resp = client.get(f"{self._url}/metrics")
            # Mirror prometheus_client's symmetric behavior: any 2xx is
            # success, only 4xx/5xx triggers a skip. Pushgateway returns 200
            # for /metrics in practice, but accepting all 2xx is more robust
            # to proxies and edge-gateway behavior.
            resp.raise_for_status()
            text = resp.text
        except (httpx.HTTPError, OSError):
            logger.warning(
                "Pushgateway sweep skipped: GET /metrics failed", exc_info=True
            )
            return

        now = time.time()
        my_instance = self._grouping_key.get("instance")
        deleted = skipped_other_job = skipped_self = skipped_live = 0

        for match in _PUSH_TIME_LINE.finditer(text):
            try:
                last_push = float(match.group("ts"))
            # conformance: ignore[E014] malformed timestamp line; skip to next match
            except ValueError:
                continue
            labels = dict(_LABEL_PAIR.findall(match.group("labels")))
            # Guard 1: strict job-scope. Multi-tenant gateways host many
            # apps; we only reap our own ghosts.
            if labels.get("job") != self._job:
                skipped_other_job += 1
                continue
            # Guard 2: never reap our own group.
            if labels.get("instance") == my_instance:
                skipped_self += 1
                continue
            # Guard 3: leave live siblings alone.
            age = now - last_push
            if age <= self._sweep_staleness_seconds:
                skipped_live += 1
                continue
            if abort is not None and abort.is_set():
                logger.info(
                    "Pushgateway startup sweep stopped: the pusher is shutting down"
                )
                return
            # Build grouping_key (everything except job).
            group_key = {k: v for k, v in labels.items() if k != "job"}
            try:
                delete_from_gateway(
                    self._url,
                    job=self._job,
                    grouping_key=group_key,
                    timeout=self._http_timeout_s,
                )
                deleted += 1
                # conformance: ignore[L006] fires only for actually-stale groups found during a periodic sweep (rare, not per-item hot path); production logs are collected at INFO floor, so DEBUG would delete this from observability
                logger.info(
                    "Swept stale Pushgateway group: job=%s instance=%s stale_for_seconds=%.1f",
                    self._job,
                    labels.get("instance", "?"),
                    round(age, 1),
                )
            except Exception as error:
                if _is_timeout(error):
                    # Guard 5: a hanging gateway costs one timeout, not N.
                    logger.warning(
                        "Pushgateway sweep stopped: DELETE for instance=%s timed out after %ss; %d stale group(s) deleted so far, the rest stay until the next pod's sweep",
                        labels.get("instance", "?"),
                        self._http_timeout_s,
                        deleted,
                        exc_info=True,
                    )
                    return
                # Guard 4: per-group soft-fail.
                logger.warning(
                    "Pushgateway sweep DELETE failed for instance=%s",
                    labels.get("instance", "?"),
                    exc_info=True,
                )

        logger.info(
            "Pushgateway startup sweep complete: job=%s deleted=%d skipped_self=%d skipped_live=%d skipped_other_job=%d staleness_threshold_seconds=%s",
            self._job,
            deleted,
            skipped_self,
            skipped_live,
            skipped_other_job,
            self._sweep_staleness_seconds,
        )


__all__ = ["PushGatewayClient", "TemporalCoreCollector"]
