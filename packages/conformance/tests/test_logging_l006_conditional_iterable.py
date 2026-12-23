"""L006 LoggingInLoop: conditional loop iterables.

A loop over ``a if cond else b`` is silent only when both branches are proven
small literals (including a local literal bound in a straight-line ``try`` or
``with`` body); an unknown or large branch, or an unbounded loop, still fires.
"""

from __future__ import annotations

from conformance.suite.checks.logging import scan_text


def _ids(src: str) -> list[str]:
    """Return sorted rule IDs of all active (non-suppressed) findings."""
    return sorted(f.rule_id for f in scan_text(src, "x.py") if not f.suppressed)


def test_l006_silent_for_conditional_small_local_literal_sequence() -> None:
    src = """
from loguru import logger

def write_routes(include_routes):
    try:
        with route_scope():
            routes = (
                ("source_a", "target_a"),
                ("source_b", "target_b"),
            )
            for source, target in (routes if include_routes else ()):
                logger.info("wrote %s", source)
    except RouteError:
        raise
"""
    assert "L006" not in _ids(src)


def test_l006_fires_for_conditional_iterable_with_unknown_branch() -> None:
    src = """
from loguru import logger

def write_routes(include_routes, incoming_routes):
    routes = (("source_a", "target_a"), ("source_b", "target_b"))
    for source, target in (routes if include_routes else incoming_routes):
        logger.info("wrote %s", source)
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_conditional_iterable_with_large_branch() -> None:
    src = """
from loguru import logger

def write_routes(use_short_routes):
    short_routes = ("source_a", "source_b")
    long_routes = (
        "route_0",
        "route_1",
        "route_2",
        "route_3",
        "route_4",
        "route_5",
        "route_6",
        "route_7",
        "route_8",
        "route_9",
        "route_10",
    )
    for route in (short_routes if use_short_routes else long_routes):
        logger.info("wrote %s", route)
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_unbounded_record_loop_near_conditional_case() -> None:
    src = """
from loguru import logger

def write_records(records):
    for record in records:
        logger.info("wrote %s", record)
"""
    assert "L006" in _ids(src)


def test_l006_fires_when_handler_sees_parameter_rebound_in_try_body() -> None:
    src = """
from loguru import logger

def write_routes(include_routes, routes):
    try:
        load_routes()
        routes = ("source_a", "source_b")
    except RouteError:
        for route in (routes if include_routes else ()):
            logger.info("wrote %s", route)
"""
    assert "L006" in _ids(src)


def test_l006_fires_after_suppressing_with_that_rebinds_parameter() -> None:
    src = """
from contextlib import suppress
from loguru import logger

def write_routes(routes):
    with suppress(RouteError):
        load_routes()
        routes = ("source_a", "source_b")
    for route in routes:
        logger.info("wrote %s", route)
"""
    assert "L006" in _ids(src)


def test_l006_silent_for_parameter_rebound_directly_in_function_body() -> None:
    src = """
from loguru import logger

def write_routes(routes):
    routes = ("source_a", "source_b")
    for route in routes:
        logger.info("wrote %s", route)
"""
    assert "L006" not in _ids(src)
