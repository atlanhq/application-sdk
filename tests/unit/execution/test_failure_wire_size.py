"""A typed failure keeps its ``details`` when the serialized failure is large.

The server may replace an oversized activity failure with a "failure exceeds
size limit" error that keeps the causes' types and messages but drops the
``details`` envelope (category, code, retryable, audience) that retries,
routing and display read. The mirrored cause chain carries the largest part of
the failure (stack traces), so these tests pin its size.
"""

from __future__ import annotations

import traceback
from dataclasses import dataclass

from temporalio.api.failure.v1 import Failure
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.converter import DefaultFailureConverter

from application_sdk.errors.categories import Audience, FailureCategory
from application_sdk.errors.leaves import SourceUnavailableError
from application_sdk.errors.wire import FailureDetails
from application_sdk.execution._temporal._failure_wire import (
    _MIRROR_TRACEBACK_FRAMES,
    _redacted_cause_chain,
    _to_application_error,
)
from application_sdk.execution.errors import ApplicationError

_FRAMES = 40


@dataclass(kw_only=True)
class _Unreachable(SourceUnavailableError):
    pass


def _frame_chain(frames: int):
    """A call chain of ``frames`` distinct functions (identical frames collapse in a traceback)."""
    namespace: dict = {}
    source = "".join(
        f"def f{i}(exc):\n    return f{i - 1}(exc)\n"
        if i
        else "def f0(exc):\n    raise exc\n"
        for i in range(frames)
    )
    exec(compile(source, "<synthetic>", "exec"), namespace)
    return namespace[f"f{frames - 1}"]


def _caught(exc: BaseException) -> BaseException:
    """Raise ``exc`` from ``_FRAMES`` frames down and return it with that traceback."""
    try:
        _frame_chain(_FRAMES)(exc)
    except BaseException as caught:  # noqa: BLE001
        return caught
    raise AssertionError("unreachable")


def _typed_with_deep_chain() -> _Unreachable:
    root = _caught(ConnectionError("host unreachable"))
    typed = _Unreachable(message="source down", source_type="example")
    typed.__cause__ = root
    return _caught(typed)  # type: ignore[return-value]


def _serialize(typed: _Unreachable) -> Failure:
    try:
        raise _to_application_error(typed) from _redacted_cause_chain(typed)
    except ApplicationError as top:
        failure = Failure()
        DefaultFailureConverter().to_failure(
            top, pydantic_data_converter.payload_converter, failure
        )
        return failure


def _chain(failure: Failure) -> list[Failure]:
    links = [failure]
    while links[-1].HasField("cause"):
        links.append(links[-1].cause)
    return links


def test_mirror_links_carry_a_bounded_traceback() -> None:
    typed = _typed_with_deep_chain()
    assert len(traceback.extract_tb(typed.__traceback__)) > _MIRROR_TRACEBACK_FRAMES

    mirror = _redacted_cause_chain(typed)

    link: BaseException | None = mirror
    while link is not None:
        frames = traceback.extract_tb(link.__traceback__)
        assert len(frames) <= _MIRROR_TRACEBACK_FRAMES
        link = link.__cause__
    # The innermost frames, where the failure was raised, are the ones kept.
    assert traceback.extract_tb(mirror.__traceback__)[-1].name == "f0"


def test_mirror_does_not_mutate_the_original_traceback() -> None:
    typed = _typed_with_deep_chain()
    before = len(traceback.extract_tb(typed.__traceback__))
    _redacted_cause_chain(typed)
    assert len(traceback.extract_tb(typed.__traceback__)) == before


def test_serialized_failure_stays_small_and_keeps_typed_details() -> None:
    failure = _serialize(_typed_with_deep_chain())

    # Each link carries at most the bounded frames; far below the unbounded size.
    assert failure.ByteSize() < 1500
    info = failure.application_failure_info
    [details] = pydantic_data_converter.payload_converter.from_payloads(
        list(info.details.payloads), [FailureDetails]
    )
    assert details.category == FailureCategory.SOURCE_UNAVAILABLE
    assert details.code == "SOURCE_UNAVAILABLE"
    assert details.audience == Audience.USER


def test_mirror_links_keep_type_and_redacted_message() -> None:
    root = _caught(ConnectionError("password=hunter2"))
    mid = _caught(KeyError("k"))
    mid.__cause__ = root
    head = RuntimeError("top")
    head.__cause__ = mid

    links = _chain(_serialize_plain(head))

    assert [link.application_failure_info.type for link in links] == [
        "RuntimeError",
        "KeyError",
        "ConnectionError",
    ]
    assert "hunter2" not in "".join(link.message for link in links)


def _serialize_plain(head: BaseException) -> Failure:
    out = Failure()
    DefaultFailureConverter().to_failure(
        _redacted_cause_chain(head), pydantic_data_converter.payload_converter, out
    )
    return out


def test_short_chain_conversion_is_unchanged() -> None:
    typed = _Unreachable(message="source down", source_type="example")
    typed.__cause__ = ValueError("boom")

    converted = _to_application_error(typed)

    assert converted.type == "_Unreachable"
    assert converted.non_retryable is False
    assert "source down" in converted.message
    [details] = converted.details
    assert details.code == "SOURCE_UNAVAILABLE"
    mirror = _redacted_cause_chain(typed)
    assert getattr(mirror, "type") == "_Unreachable"
    cause = mirror.__cause__
    assert getattr(cause, "type") == "ValueError"
    assert cause is not None and cause.__cause__ is None
