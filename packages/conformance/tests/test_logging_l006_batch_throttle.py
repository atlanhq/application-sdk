"""L006: batch-counter throttles, and a summary that precedes continue-as-new."""

from __future__ import annotations

import pytest

from conformance.suite.checks.logging import scan_text


def _l006(body: str, prefix: str = "") -> list[str]:
    src = (
        "from application_sdk.observability import get_logger\n"
        "from temporalio import workflow\n"
        "logger = get_logger(__name__)\n"
        "EVERY = 10_000\n"
        "BATCH = 5_000\n"
        "ONE = 1\n"
        "TEN = 10\n"
        "NINE: int = 9\n"
        f"{prefix}"
        "def f(batches, size):\n"
        "    n = seen = 0\n"
        "    for batch in batches:\n"
        f"{body}"
    )
    return [f.rule_id for f in scan_text(src, "x.py") if f.rule_id == "L006"]


@pytest.mark.parametrize(
    "test",
    [
        "n % 100_000 < size",
        "n % EVERY < size",
        "n % 100 < 10",
        "n % 10 < 5",
        "n % 10 <= 4",
        "n % EVERY < BATCH",
        "size > n % EVERY",
    ],
)
def test_modulo_window_is_a_throttle(test: str) -> None:
    body = (
        f"        n += size\n        if {test}:\n            logger.info('at %d', n)\n"
    )
    assert _l006(body) == []


@pytest.mark.parametrize(
    "test",
    [
        "n % 10 < 9",
        "n % 10 <= 5",
        "5 >= n % 10",
        "n % TEN < NINE",
        "n % ONE < size",
        "n % 10 <= size",
        "n % 10 >= size",
        "n % 10 < other",
        "n < size",
    ],
)
def test_wide_or_inverted_window_still_fires(test: str) -> None:
    body = (
        f"        n += size\n        if {test}:\n            logger.info('at %d', n)\n"
    )
    assert _l006(body) == ["L006"]


@pytest.mark.parametrize("update", ["n += 1", "n += size\n        n += 1", ""])
def test_window_that_is_not_the_step_of_the_counter_still_fires(update: str) -> None:
    body = (
        f"        {update}\n        if n % 10 < size:\n"
        "            logger.info('at %d', n)\n"
    )
    assert _l006(body) == ["L006"]


@pytest.mark.parametrize("rebind", ["def g(BATCH):\n    pass\n", "BATCH = 9_999\n"])
def test_constant_bound_twice_proves_nothing(rebind: str) -> None:
    body = (
        "        n += 1\n        if n % EVERY < BATCH:\n"
        "            logger.info('at %d', n)\n"
    )
    assert _l006(body) == []
    assert _l006(body, prefix=rebind) == ["L006"]


@pytest.mark.parametrize("limit", ["EVERY", "10_000"])
def test_counter_reset_is_a_throttle(limit: str) -> None:
    body = (
        "        seen += len(batch)\n"
        f"        if seen >= {limit}:\n"
        "            logger.info('progress')\n"
        "            seen = 0\n"
    )
    assert _l006(body) == []


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            "        seen += 1\n        if seen >= EVERY:\n"
            "            logger.info('progress')\n",
            id="never-reset",
        ),
        pytest.param(
            "        if seen >= EVERY:\n"
            "            logger.info('progress')\n            seen = 0\n",
            id="never-advanced",
        ),
        pytest.param(
            "        seen += 1\n        if seen > 0:\n"
            "            logger.info('progress')\n            seen = 0\n",
            id="threshold-holds-every-time",
        ),
        pytest.param(
            "        seen += 1\n        if seen >= size:\n"
            "            logger.info('progress')\n            seen = 0\n",
            id="threshold-not-a-constant",
        ),
        pytest.param(
            "        seen += 1\n        if seen >= ONE:\n"
            "            logger.info('progress')\n            seen = 0\n",
            id="constant-threshold-of-one",
        ),
        pytest.param(
            "        seen += 1\n        if seen >= IMPORTED:\n"
            "            logger.info('progress')\n            seen = 0\n",
            id="constant-of-unknown-value",
        ),
        pytest.param(
            "        seen += 1\n        if seen >= EVERY:\n"
            "            logger.info('progress')\n            if batch:\n"
            "                seen = 0\n",
            id="reset-only-sometimes",
        ),
    ],
)
def test_counter_that_does_not_throttle_still_fires(body: str) -> None:
    assert _l006(body) == ["L006"]


def test_summary_before_continue_as_new_is_terminal() -> None:
    body = (
        "        if batch.last:\n"
        "            logger.info('rolling over at %s', batch)\n"
        "            workflow.continue_as_new(batch)\n"
    )
    assert _l006(body) == []


def test_continue_as_new_that_a_handler_may_catch_still_fires() -> None:
    body = (
        "        try:\n"
        "            logger.info('rolling over at %s', batch)\n"
        "            workflow.continue_as_new(batch)\n"
        "        except BaseException:\n"
        "            n += 1\n"
    )
    assert _l006(body) == ["L006"]


def test_unrelated_call_named_continue_as_new_still_fires() -> None:
    body = "        logger.info('at %s', batch)\n        batch.continue_as_new()\n"
    assert _l006(body) == ["L006"]
