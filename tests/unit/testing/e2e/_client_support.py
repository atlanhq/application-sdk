"""Shared client factory, sleep seam and error doubles for the ``AEWorkflowClient`` tests.

Used by ``test_client.py``, ``test_client_retry.py`` and
``test_client_submit.py``.
"""

from __future__ import annotations

from unittest.mock import patch

import httpx

from application_sdk.testing.e2e._errors import (
    AtlanApiHttpError,
)
from application_sdk.testing.e2e.client import AEWorkflowClient
from application_sdk.testing.harness.bridge import run_sync

_RUN_ID = "test-run-123"


#: Where the AE write loops take their inter-attempt gap. The deadline loops
#: take theirs from ``_poll``'s swappable default instead, so patching this
#: cannot accidentally silence one of those.
_SLEEP = "application_sdk.testing.harness.automation_engine.client.sleep_async"


def _drive(coro):
    """Run one of the async reader's internals to completion.

    ``_request`` and ``_post_with_retry`` are private to
    :class:`~application_sdk.testing.harness.automation_engine.client.AEClient`
    and have no facade method, so the tests that drive them directly await them
    through the same bridge every public method uses.
    """
    return run_sync(coro)


def _make_client() -> AEWorkflowClient:
    return AEWorkflowClient(
        tenant_url="https://tenant.example.com",
        api_token="tok-test",
    )


def _http_error() -> AtlanApiHttpError:
    return AtlanApiHttpError(
        message="AE-COMMON-500-01: An unexpected error occurred",
        target="GET /api/service/package-workflows/native-status HTTP 500",
    )


def _patch_transport(*results: httpx.Response | Exception):
    """Patch the one httpx call ``_request`` makes, per attempt.

    ``_request`` now issues through one pooled ``httpx.AsyncClient``, dropped
    and rebuilt after a transport error so a retry still gets a fresh
    connection; patching ``AsyncClient.request`` covers every attempt from one
    place either way. Pass one entry per expected attempt: a ``Response`` to
    answer with, or an exception to raise. A single entry is repeated for every
    attempt.
    """
    if len(results) == 1:
        only = results[0]
        # A lone Response goes through return_value, not side_effect: an
        # httpx.Response is itself iterable (byte streaming), so mock would
        # consume it as a sequence of per-attempt results.
        kwargs = (
            {"side_effect": only}
            if isinstance(only, Exception)
            else {"return_value": only}
        )
    else:
        kwargs = {"side_effect": list(results)}
    return patch.object(httpx.AsyncClient, "request", autospec=True, **kwargs)
