"""The SDR activities fail with the same redacted, typed ApplicationError as a @task.

FND-6126: ``test_auth``, ``preflight_check`` and ``fetch_metadata`` let a
handler's exception escape raw, so temporalio encoded it itself — no
``FailureDetails``, the message verbatim, and retryable whatever the error's
own retry policy said. Each test runs the activity through temporalio's
``ActivityEnvironment``, the closest thing to a worker without a server.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from temporalio.exceptions import ApplicationError as TemporalApplicationError
from temporalio.exceptions import CancelledError as TemporalCancelledError
from temporalio.testing import ActivityEnvironment

from application_sdk.errors.leaves import AuthError
from application_sdk.errors.wire import FailureDetails
from application_sdk.execution._temporal._failure_wire import (
    _translate_activity_failures,
)
from application_sdk.execution._temporal.sdr import (
    SDR_FETCH_METADATA_ACTIVITY,
    SDR_PREFLIGHT_ACTIVITY,
    SDR_TEST_AUTH_ACTIVITY,
    build_sdr_activities,
)
from application_sdk.handler.base import Handler
from application_sdk.handler.contracts import (
    AuthInput,
    AuthOutput,
    MetadataInput,
    PreflightInput,
    PreflightOutput,
    SqlMetadataOutput,
)

# Synthetic placeholder, never a real credential.
_SECRET = "placeholder-pw-0000"
_DSN = f"postgresql://svc_user:{_SECRET}@db.example.invalid:5432/warehouse"


def _leaky_auth_error() -> AuthError:
    """An AuthError whose message and cause both quote a DSN with a password."""
    return AuthError(
        message=f"login rejected for {_DSN}",
        cause=ConnectionError(f"FATAL: password authentication failed: {_DSN}"),
    )


class _RaisingHandler(Handler):
    """A handler whose every operation raises the exception ``make()`` builds."""

    def __init__(self, make: Callable[[], BaseException]) -> None:
        super().__init__()
        self._make = make

    async def test_auth(self, input: AuthInput) -> AuthOutput:
        raise self._make()

    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
        raise self._make()

    async def fetch_metadata(self, input: MetadataInput) -> SqlMetadataOutput:
        raise self._make()


_CASES: list[tuple[str, Any]] = [
    (SDR_TEST_AUTH_ACTIVITY, AuthInput(credentials=[])),
    (SDR_PREFLIGHT_ACTIVITY, PreflightInput(credentials=[])),
    (SDR_FETCH_METADATA_ACTIVITY, MetadataInput(credentials=[])),
]


def _activity(handler: Handler, name: str) -> Callable[..., Any]:
    by_name = {
        getattr(a, "__temporal_activity_definition").name: a
        for a in build_sdr_activities(handler, app_name="myapp")
    }
    return by_name[name]


def _chain_text(exc: BaseException) -> str:
    """Every message Temporal would serialise: the error and each cause link."""
    parts: list[str] = []
    current: BaseException | None = exc
    while current is not None:
        parts.append(str(current))
        current = current.__cause__
    return "\n".join(parts)


@pytest.mark.parametrize(("name", "input_obj"), _CASES, ids=[c[0] for c in _CASES])
async def test_typed_error_leaves_as_typed_non_retryable_redacted_application_error(
    name: str, input_obj: Any
) -> None:
    activity_fn = _activity(_RaisingHandler(_leaky_auth_error), name)

    with pytest.raises(TemporalApplicationError) as exc_info:
        await ActivityEnvironment().run(activity_fn, input_obj)

    err = exc_info.value
    assert err.type == "AuthError"
    # AuthError.default_retryable is False: Temporal must not retry it against
    # the customer's source (fetch_metadata runs with maximum_attempts=2).
    assert err.non_retryable is True
    assert len(err.details) >= 1
    details = err.details[0]
    assert isinstance(details, FailureDetails)
    assert details.code == AuthError.code
    assert details.category == AuthError.category
    assert details.audience == AuthError.audience
    # No secret in the message or anywhere down the cause chain.
    assert _SECRET not in _chain_text(err)
    assert _SECRET not in details.message


@pytest.mark.parametrize(("name", "input_obj"), _CASES, ids=[c[0] for c in _CASES])
async def test_untyped_error_keeps_its_type_and_retryability_with_text_redacted(
    name: str, input_obj: Any
) -> None:
    def make() -> BaseException:
        try:
            raise OSError(f"socket closed while talking to {_DSN}")
        except OSError as inner:
            try:
                raise RuntimeError(f"driver failed: {_DSN}") from inner
            except RuntimeError as outer:
                return outer

    activity_fn = _activity(_RaisingHandler(make), name)

    with pytest.raises(TemporalApplicationError) as exc_info:
        await ActivityEnvironment().run(activity_fn, input_obj)

    err = exc_info.value
    assert err.type == "RuntimeError"
    assert err.non_retryable is False
    assert "driver failed" in str(err)
    assert err.__cause__ is not None
    assert _SECRET not in _chain_text(err)


async def test_application_error_raised_by_the_body_passes_through_unchanged() -> None:
    already = TemporalApplicationError("already translated", type="X")

    @_translate_activity_failures
    async def body() -> None:
        raise already

    with pytest.raises(TemporalApplicationError) as exc_info:
        await body()
    assert exc_info.value is already


async def test_temporal_cancellation_passes_through_unchanged() -> None:
    cancelled = TemporalCancelledError("cancelled")

    @_translate_activity_failures
    async def body() -> None:
        raise cancelled

    with pytest.raises(TemporalCancelledError) as exc_info:
        await body()
    assert exc_info.value is cancelled


def test_activity_definitions_still_decode_their_typed_input() -> None:
    # activity.defn reads the body's annotations to decode the payload; the
    # wrapper must not hide them, or the input arrives as a plain dict.
    expected = {
        SDR_TEST_AUTH_ACTIVITY: AuthInput,
        SDR_PREFLIGHT_ACTIVITY: PreflightInput,
        SDR_FETCH_METADATA_ACTIVITY: MetadataInput,
    }
    for activity_fn in build_sdr_activities(
        _RaisingHandler(RuntimeError), app_name="myapp"
    ):
        defn = getattr(activity_fn, "__temporal_activity_definition")
        assert defn.arg_types == [expected[defn.name]]
