"""``PayloadsTooLarge`` is never retried by Temporal.

temporalio's worker fails a task whose result is over the server's payload
error limit with ``ApplicationError(type="PayloadsTooLarge")``, marked
retryable. The same input yields the same oversized result on every attempt, so
the SDK adds the type to every retry policy it builds.
"""

from application_sdk.execution.retry import (
    _PAYLOADS_TOO_LARGE_TYPE,
    RetryPolicy,
    _to_temporal_retry_policy,
)


def test_type_matches_temporalio() -> None:
    # The string temporalio's worker sets on the error (TMPRL1103); a rename
    # upstream would silently make oversized results retryable again.
    assert _PAYLOADS_TOO_LARGE_TYPE == "PayloadsTooLarge"


def test_every_policy_makes_payloads_too_large_final() -> None:
    policy = _to_temporal_retry_policy(RetryPolicy(max_attempts=5))
    assert _PAYLOADS_TOO_LARGE_TYPE in (policy.non_retryable_error_types or [])


def test_user_non_retryables_are_kept_and_not_duplicated() -> None:
    policy = _to_temporal_retry_policy(
        RetryPolicy(
            max_attempts=3,
            non_retryable_errors=("ValueError", _PAYLOADS_TOO_LARGE_TYPE),
        )
    )
    types = policy.non_retryable_error_types or []
    assert "ValueError" in types
    assert types.count(_PAYLOADS_TOO_LARGE_TYPE) == 1
