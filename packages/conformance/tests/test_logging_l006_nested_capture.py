"""L006 LoggingInLoop: mappings captured by a nested function.

A nested function that loops over a mapping from its enclosing scope is
silent when that mapping is a small literal that is never mutated or rebound;
a large, unknown, mutated or rebound mapping still fires.
"""

from __future__ import annotations

from conformance.suite.checks.logging import scan_text


def _ids(src: str) -> list[str]:
    """Return sorted rule IDs of all active (non-suppressed) findings."""
    return sorted(f.rule_id for f in scan_text(src, "x.py") if not f.suppressed)


def test_l006_silent_for_small_literal_mapping_captured_by_nested_function() -> None:
    src = """
from loguru import logger

def transform_entities():
    targets = {
        "first": "path_a",
        "second": "path_b",
        "third": "path_c",
    }

    def run_transform():
        for target, folder in targets.items():
            logger.info("transformed %s", target)

    run_transform()
"""
    assert "L006" not in _ids(src)


def test_l006_fires_for_large_literal_mapping_captured_by_nested_function() -> None:
    entries = ",\n        ".join(
        f'"target_{index}": "path_{index}"' for index in range(11)
    )
    src = f"""
from loguru import logger

def transform_entities():
    targets = {{
        {entries}
    }}

    def run_transform():
        for target, folder in targets.items():
            logger.info("transformed %s", target)

    run_transform()
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_unknown_mapping_captured_by_nested_function() -> None:
    src = """
from loguru import logger

def transform_entities():
    targets = load_targets()

    def run_transform():
        for target, folder in targets.items():
            logger.info("transformed %s", target)

    run_transform()
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_mutated_mapping_captured_by_nested_function() -> None:
    src = """
from loguru import logger

def transform_entities(extra_targets):
    targets = {"first": "path_a"}
    targets.update(extra_targets)

    def run_transform():
        for target, folder in targets.items():
            logger.info("transformed %s", target)

    run_transform()
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_rebound_mapping_captured_by_nested_function() -> None:
    src = """
from loguru import logger

def transform_entities():
    targets = {"first": "path_a"}

    def run_transform():
        for target, folder in targets.items():
            logger.info("transformed %s", target)

    targets = load_targets()
    run_transform()
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_chained_alias_mapping_captured_by_nested_function() -> None:
    src = """
from loguru import logger

def transform_entities(extra_targets):
    targets = alias = {"first": "path_a"}
    alias.update(extra_targets)

    def run_transform():
        for target, folder in targets.items():
            logger.info("transformed %s", target)

    run_transform()
"""
    assert "L006" in _ids(src)
