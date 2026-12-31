"""L022 HandledFailureLoggedAtError: typed failure results and returned tuples.

A handler that logs at ERROR and hands the caller a typed failure result,
such as ``to_failure_details()`` or an explicit failed outcome state, reports
the failure rather than absorbing it, so L022 stays silent. A tuple with no
failure marker in it is still an absorbed failure.
"""

from __future__ import annotations

import pytest

from conformance.suite.checks.logging import scan_text


def _l022(body: str, prefix: str = "") -> list[str]:
    """L022 findings for *body* as the handler of ``try: work()``."""
    src = (
        "from application_sdk.observability import get_logger\n"
        "logger = get_logger(__name__)\n"
        f"{prefix}"
        "async def f(items):\n"
        "    try:\n"
        "        work()\n"
        f"{body}"
    )
    return [
        f.rule_id
        for f in scan_text(src, "x.py")
        if not f.suppressed and f.rule_id == "L022"
    ]


@pytest.mark.parametrize(
    "result",
    [
        pytest.param("mapped.to_failure_details()", id="bare-payload"),
        pytest.param("None, mapped.to_failure_details()", id="payload-in-tuple"),
        pytest.param("None, Result(success=False)", id="failure-marker-in-tuple"),
    ],
)
def test_l022_silent_when_a_failure_payload_is_returned(result: str) -> None:
    handler = (
        "    except Exception as exc:\n"
        "        logger.error('operation failed', exc_info=True)\n"
        "        mapped = classify_failure(exc)\n"
        f"        return {result}\n"
    )
    assert _l022(handler) == []


def test_l022_silent_when_a_helper_returns_failure_details_in_a_tuple() -> None:
    prefix = (
        "def _failed(exc):\n"
        "    return None, classify_failure(exc).to_failure_details()\n"
    )
    handler = (
        "    except Exception as exc:\n"
        "        logger.error('operation failed', exc_info=True)\n"
        "        return _failed(exc)\n"
    )
    assert _l022(handler, prefix) == []


@pytest.mark.parametrize(
    "result",
    [
        pytest.param("None, None", id="empty-error-slot"),
        pytest.param("None, diagnostic", id="ordinary-diagnostic"),
        pytest.param(
            "None, mapped.to_diagnostic_details()", id="non-failure-details-call"
        ),
    ],
)
def test_l022_still_fires_for_a_tuple_without_failure_details(result: str) -> None:
    handler = (
        "    except Exception as exc:\n"
        "        logger.error('operation failed', exc_info=True)\n"
        f"        return {result}\n"
    )
    assert _l022(handler) == ["L022"]


@pytest.mark.parametrize(
    "result",
    [
        pytest.param(
            "OperationOutcome(state='failed', message='reason')",
            id="keyword-state",
        ),
        pytest.param("{'state': 'failed'}", id="dict-state"),
    ],
)
def test_l022_silent_when_an_explicit_failed_state_is_returned(result: str) -> None:
    handler = (
        "    except Exception as exc:\n"
        "        logger.error('operation failed', exc_info=True)\n"
        f"        return {result}\n"
    )
    assert _l022(handler) == []


def test_l022_silent_when_not_ready_preflight_status_is_returned() -> None:
    handler = (
        "    except Exception as exc:\n"
        "        logger.error('preflight failed', exc_info=True)\n"
        "        return ReadinessResult(status=PreflightStatus.NOT_READY)\n"
    )
    assert _l022(handler) == []


@pytest.mark.parametrize(
    "result",
    [
        pytest.param("OperationOutcome('disabled', 'not requested')", id="disabled"),
        pytest.param(
            "OperationOutcome(state='disabled', message='not requested')",
            id="keyword-disabled",
        ),
        pytest.param("perform('failed', 'reason')", id="non-outcome-positional"),
        pytest.param("OperationOutcome('failed', 'reason')", id="positional-state"),
        pytest.param(
            "ReadinessResult(status=PreflightStatus.READY)", id="preflight-ready"
        ),
        pytest.param(
            "ReadinessResult(status=OtherStatus.NOT_READY)", id="other-not-ready"
        ),
    ],
)
def test_l022_still_fires_for_non_failure_outcome_and_status_near_misses(
    result: str,
) -> None:
    handler = (
        "    except Exception as exc:\n"
        "        logger.error('operation failed', exc_info=True)\n"
        f"        return {result}\n"
    )
    assert _l022(handler) == ["L022"]


@pytest.mark.parametrize(
    "code",
    [
        "500",
        "status.HTTP_500_INTERNAL_SERVER_ERROR",
        "HTTP_503_SERVICE_UNAVAILABLE",
        "HTTPStatus.BAD_GATEWAY",
        "http.HTTPStatus.INTERNAL_SERVER_ERROR.value",
    ],
)
def test_l022_silent_when_a_5xx_status_is_returned(code: str) -> None:
    handler = (
        "    except Exception:\n"
        "        logger.error('operation failed', exc_info=True)\n"
        f"        return JSONResponse(body, status_code={code})\n"
    )
    assert _l022(handler) == []


@pytest.mark.parametrize(
    "code",
    [
        "200",
        "status.HTTP_404_NOT_FOUND",
        "HTTPStatus.OK",
        "HTTPStatus.NOT_FOUND.value",
        "codes.BAD_GATEWAY",
        "code",
    ],
)
def test_l022_fires_when_the_status_is_not_a_proven_5xx(code: str) -> None:
    handler = (
        "    except Exception:\n"
        "        logger.error('operation failed', exc_info=True)\n"
        f"        return JSONResponse(body, status_code={code})\n"
    )
    assert _l022(handler) == ["L022"]
