"""Temporal interceptors for the Atlan Application SDK.

The observability layer ships three uniform interceptors:

* :class:`LogInterceptor` — lifecycle log lines + ContextVars + correlation
  propagation.
* :class:`MetricsInterceptor` — OTel counters and histograms for
  workflow / activity executions.
* :class:`TraceInterceptor` — OpenTelemetry spans (gated on
  ``ATLAN_ENABLE_OTLP_TRACES``).

Product-feature interceptors live alongside but are not part of the
observability set:

* ``EventInterceptor`` (``events.py``) — v3 lifecycle event publishing.
* ``OutputInterceptor`` (``outputs.py``) — UI metrics / artifacts collection,
  plus skipped-record and fetch-failure persistence and the activity result
  decode check. Always registered; its setting gates only the UI metrics.
* ``RedisLockInterceptor`` (``lock.py``) — deprecated, removed in v4.0.0.
  ``create_worker`` never registers it or its lock activities, so
  ``needs_lock`` has no effect.

``LivenessInterceptor`` (``liveness.py``) is intentionally NOT re-exported here:
it is SDK-internal and wired only by ``create_worker`` when an ``on_activity``
callback is supplied. Exposing it as a public interceptor would let callers add
it manually and bypass the opt-in wiring — leave it out of ``__all__``.
"""

from application_sdk.execution._temporal.interceptors.log import LogInterceptor
from application_sdk.execution._temporal.interceptors.metrics import MetricsInterceptor
from application_sdk.execution._temporal.interceptors.trace import TraceInterceptor

__all__ = ["LogInterceptor", "MetricsInterceptor", "TraceInterceptor"]
