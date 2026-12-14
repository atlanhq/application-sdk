"""Tests for the L-series logging checks (L001–L021).

These checks are shipped in the conformance package and fanned out across the
fleet — a buggy check false-positives across hundreds of apps and triggers
spurious remediations.  Each rule is tested to fire *exactly* when it should
and stay silent otherwise: both false positives and false negatives are guarded.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conformance.suite.checks.logging import scan_all, scan_path, scan_text
from conformance.suite.checks.logging._constants import (
    CREDENTIAL_LABEL_SUFFIXES,
    CREDENTIAL_VALUE_SUFFIXES,
)
from conformance.suite.rules import get_rule
from conformance.suite.schema import SarifReport, derive_disposition, validate_sarif
from conformance.suite.schema.disposition import Disposition, EnforcementTier
from tests._helpers import scan_files

# Smoke-check that the constants are tuples (guards against silent import errors)
assert isinstance(CREDENTIAL_VALUE_SUFFIXES, tuple)
assert isinstance(CREDENTIAL_LABEL_SUFFIXES, tuple)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ids(src: str) -> list[str]:
    """Return sorted rule IDs of all active (non-suppressed) findings."""
    return sorted(f.rule_id for f in scan_text(src, "x.py") if not f.suppressed)


def _ids_unsorted(src: str) -> list[str]:
    """Return rule IDs in line order (for tests that check a specific finding exists)."""
    return [f.rule_id for f in scan_text(src, "x.py") if not f.suppressed]


def _scan_one(tmp_path: Path, src: str) -> list:
    """Write *src* to a single file and run the cross-file scanner."""
    p = tmp_path / "m.py"
    p.write_text(src)
    return scan_all([p], tmp_path)


# ---------------------------------------------------------------------------
# L001 FStringInLogMessage
# ---------------------------------------------------------------------------


def test_l001_fires_on_fstring_in_info() -> None:
    src = 'from loguru import logger\nlogger.info(f"value is {x}")\n'
    assert "L001" in _ids(src)


def test_l001_fires_on_fstring_in_error() -> None:
    src = 'from loguru import logger\nlogger.error(f"failed: {e}")\n'
    assert "L001" in _ids(src)


def test_l001_silent_on_pct_style() -> None:
    src = 'from loguru import logger\nlogger.info("value is %s", x)\n'
    assert "L001" not in _ids(src)


def test_l001_silent_on_plain_string() -> None:
    src = 'from loguru import logger\nlogger.info("hello world")\n'
    assert "L001" not in _ids(src)


def test_l001_block_tier() -> None:
    assert get_rule("L001").tier == EnforcementTier.BLOCK


# ---------------------------------------------------------------------------
# L003 ExtraKwargsWrongFramework
# ---------------------------------------------------------------------------


def test_l003_fires_for_structlog() -> None:
    src = 'import structlog\nlogger = structlog.get_logger()\nlogger.info("msg", extra={"k": "v"})\n'
    assert "L003" in _ids(src)


def test_l003_fires_for_loguru() -> None:
    src = 'from loguru import logger\nlogger.info("msg", extra={"k": "v"})\n'
    assert "L003" in _ids(src)


def test_l003_silent_for_stdlib() -> None:
    src = 'import logging\nlogger = logging.getLogger(__name__)\nlogger.info("msg", extra={"k": "v"})\n'
    assert "L003" not in _ids(src)


# ---------------------------------------------------------------------------
# L004 ExceptBlockMissingExcInfoLog
# ---------------------------------------------------------------------------


def test_l004_fires_on_error_without_exc_info() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    x()\nexcept Exception:\n    logger.error('failed')\n"
    )
    assert "L004" in _ids(src)


def test_l004_fires_on_warning_without_exc_info() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    x()\nexcept Exception:\n    logger.warning('degraded')\n"
    )
    assert "L004" in _ids(src)


def test_l004_silent_with_exc_info_true() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    x()\nexcept Exception:\n    logger.error('failed', exc_info=True)\n"
    )
    assert "L004" not in _ids(src)


def test_l004_fires_without_exc_info_for_bound_exception() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    x()\nexcept Exception as exc:\n"
        "    logger.error('failed')\n"
    )
    assert "L004" in _ids(src)


def test_l004_silent_with_bound_exception_as_exc_info() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    x()\nexcept Exception as exc:\n"
        "    logger.error('failed', exc_info=exc)\n"
    )
    assert "L004" not in _ids(src)


def test_l004_silent_for_exception_method() -> None:
    # logger.exception() implicitly attaches exc_info — exempt from L004
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    x()\nexcept Exception:\n    logger.exception('failed')\n"
    )
    assert "L004" not in _ids(src)


def test_l004_block_tier() -> None:
    assert get_rule("L004").tier == EnforcementTier.BLOCK


# ---------------------------------------------------------------------------
# L005 PrintInProductionCode
# ---------------------------------------------------------------------------


def test_l005_fires_on_bare_print() -> None:
    assert "L005" in _ids('print("hello")\n')


def test_l005_silent_in_main_guard() -> None:
    src = 'if __name__ == "__main__":\n    print("main output")\n'
    assert "L005" not in _ids(src)


def test_l005_suppressed_with_directive() -> None:
    src = 'print("cli output")  # conformance: ignore[L005] CLI progress indicator\n'
    findings = scan_text(src, "x.py")
    assert all(f.suppressed for f in findings if f.rule_id == "L005")


# ---------------------------------------------------------------------------
# L006 InfoInTightLoop
# ---------------------------------------------------------------------------


def test_l006_fires_in_unbounded_for() -> None:
    src = (
        "from loguru import logger\nfor item in items:\n    logger.info('processing')\n"
    )
    assert "L006" in _ids(src)


def test_l006_fires_in_large_range() -> None:
    src = "from loguru import logger\nfor i in range(100):\n    logger.info('item')\n"
    assert "L006" in _ids(src)


def test_l006_fires_in_while_loop() -> None:
    src = "from loguru import logger\nwhile True:\n    logger.info('tick')\n"
    assert "L006" in _ids(src)


def test_l006_silent_for_async_for_else_completion_summary() -> None:
    src = """
from loguru import logger

async def process_batches(batches):
    async for batch in batches:
        consume(batch)
    else:
        logger.info("ingest complete")
"""
    assert "L006" not in _ids(src)


def test_l006_fires_for_per_item_info_with_loop_else_summary() -> None:
    src = """
from loguru import logger

for item in items:
    logger.info("processing item")
else:
    logger.info("processing complete")
"""
    findings = scan_text(src, "x.py")
    assert sum(f.rule_id == "L006" for f in findings) == 1


def test_l006_fires_for_inner_loop_else_repeated_by_outer_loop() -> None:
    src = """
from loguru import logger

for batch in batches:
    for item in batch:
        consume(item)
    else:
        logger.info("batch complete")
"""
    assert "L006" in _ids(src)


def test_l006_silent_for_mutually_exclusive_terminal_break_summaries() -> None:
    src = """
from loguru import logger

def read_batches():
    while True:
        batch = next_batch()
        if not batch:
            logger.info("read complete")
            break
        for record in batch:
            consume(record)
        if len(batch) < page_limit:
            logger.info("read complete")
            break
"""
    assert "L006" not in _ids(src)


def test_l006_fires_for_per_item_info_before_conditional_break() -> None:
    src = """
from loguru import logger

for item in items:
    logger.info("processing %s", item)
    if is_last(item):
        break
"""
    assert "L006" in _ids(src)


def test_l006_silent_for_terminal_recovery_log_before_return() -> None:
    src = """
from loguru import logger

def fetch_with_retries():
    for attempt in attempts:
        try:
            response = fetch()
            if attempt > 0:
                logger.info("request recovered on attempt %d", attempt)
            return response
        except TransientError:
            continue
"""
    assert "L006" not in _ids(src)


def test_l006_silent_for_summary_then_fallthrough_statements_before_return() -> None:
    src = """
from loguru import logger

def collect(pages):
    while True:
        page = next_page()
        if page.done:
            logger.info("collected %d of %d", len(found), len(expected))
            missing = len(expected) - len(found)
            if len(found) < len(expected):
                logger.warning("%d items missing", missing)
            return Summary(found=found, missing=missing)
"""
    assert "L006" not in _ids(src)


def test_l006_fires_when_statement_between_log_and_return_continues() -> None:
    src = """
from loguru import logger

def collect(pages):
    while True:
        page = next_page()
        if page.done:
            logger.info("collected %d of %d", len(found), len(expected))
            if len(found) < len(expected):
                continue
            return Summary(found=found)
"""
    assert "L006" in _ids(src)


def test_l006_fires_when_statement_between_log_and_return_loops() -> None:
    src = """
from loguru import logger

def collect(pages):
    while True:
        page = next_page()
        logger.info("fetched page")
        with lock:
            for item in page.items:
                found.append(item)
        return found
"""
    assert "L006" in _ids(src)


def test_l006_fires_when_statement_between_log_and_return_defines_a_scope() -> None:
    """A nested ``def``/``class`` between the log and the return is not skipped."""
    src = """
from loguru import logger

def collect(pages):
    while True:
        page = next_page()
        logger.info("fetched page")
        if missing:
            def helper():
                pass
        return found
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_page_progress_logs_in_unbounded_loop() -> None:
    src = """
from loguru import logger

def read_pages():
    cursor = None
    while True:
        logger.info("fetching page for cursor %s", cursor)
        page = fetch_page(cursor)
        cursor = page.next_cursor
        logger.info("fetched page with %d records", len(page.records))
        if not cursor:
            break
"""
    findings = scan_text(src, "x.py")
    assert sum(f.rule_id == "L006" for f in findings) == 2


def test_l006_fires_for_per_item_info_before_conditional_return() -> None:
    src = """
from loguru import logger

def process(items):
    for item in items:
        logger.info("processing item")
        if is_final(item):
            return
"""
    assert "L006" in _ids(src)


def test_l006_fires_when_finally_continue_overrides_return() -> None:
    src = """
from loguru import logger

def poll():
    while True:
        try:
            if should_log():
                logger.info("still processing")
            return
        finally:
            continue
"""
    assert "L006" in _ids(src)


def test_l006_fires_when_finally_break_overrides_return_in_outer_loop() -> None:
    src = """
from loguru import logger

def process(items):
    for item in items:
        while True:
            try:
                if should_log(item):
                    logger.info("processed item")
                return
            finally:
                break
"""
    assert "L006" in _ids(src)


def test_l006_silent_when_finally_break_exits_outermost_loop() -> None:
    src = """
from loguru import logger

def process(items):
    for item in items:
        try:
            if should_log(item):
                logger.info("processed item")
            return
        finally:
            break
"""
    assert "L006" not in _ids(src)


def test_l006_fires_when_outer_finally_continue_overrides_return() -> None:
    src = """
from loguru import logger

def process(items):
    for item in items:
        try:
            for attempt in attempts:
                if should_log(item):
                    logger.info("processed item")
                return
        finally:
            continue
"""
    assert "L006" in _ids(src)


def test_l006_fires_when_return_is_in_nested_function() -> None:
    src = """
from loguru import logger

def process(items):
    for item in items:
        if should_log(item):
            logger.info("processing item")
        def finish_item():
            return
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_terminal_summary_repeated_by_outer_loop() -> None:
    src = """
from loguru import logger

for group in groups:
    while True:
        batch = next_batch(group)
        if not batch:
            logger.info("group complete")
            break
"""
    assert "L006" in _ids(src)


def test_l006_fires_when_finally_continue_overrides_break() -> None:
    src = """
from loguru import logger

while True:
    try:
        logger.info("done")
        break
    finally:
        continue
"""
    assert "L006" in _ids(src)


def test_l006_silent_when_finally_only_cleans_up() -> None:
    src = """
from loguru import logger

while True:
    try:
        fetch()
        logger.info("done")
        break
    finally:
        for conn in conns:
            if conn.idle:
                continue
            conn.close()
"""
    assert "L006" not in _ids(src)


def test_l006_silent_for_terminal_summary_in_bounded_outer_loop() -> None:
    src = """
from loguru import logger

for attempt in range(3):
    while True:
        batch = next_batch(attempt)
        if not batch:
            logger.info("attempt complete")
            break
"""
    assert "L006" not in _ids(src)


def test_l006_silent_in_bounded_range() -> None:
    src = "from loguru import logger\nfor i in range(5):\n    logger.info('item')\n"
    assert "L006" not in _ids(src)


def test_l006_silent_for_debug_in_loop() -> None:
    src = "from loguru import logger\nfor item in items:\n    logger.debug('processing')\n"
    assert "L006" not in _ids(src)


def test_l006_silent_for_name_bound_to_small_literal_sequence() -> None:
    src = """
from loguru import logger

def write_assets():
    asset_pairs = [
        ("payload_a", "kind_a"),
        ("payload_b", "kind_b"),
        ("payload_c", "kind_c"),
        ("payload_d", "kind_d"),
        ("payload_e", "kind_e"),
        ("payload_f", "kind_f"),
    ]
    for payload, kind in asset_pairs:
        logger.info("wrote %s", kind)
"""
    assert "L006" not in _ids(src)


def test_l006_silent_for_zip_with_small_local_literal() -> None:
    src = """
from loguru import logger

def transform(rows):
    kinds = ["a", "b", "c"]
    for kind, row in zip(kinds, rows):
        logger.info("transformed %s", kind)
"""
    assert "L006" not in _ids(src)


def test_l006_fires_for_zip_shadowed_by_parameter() -> None:
    # A callee spelled ``zip`` that is not the builtin (e.g. zip_longest
    # injected as a parameter) can yield for every unknown row.
    src = """
from loguru import logger

def transform(rows, zip):
    kinds = ["a", "b", "c"]
    for kind, row in zip(kinds, rows):
        logger.info("transformed %s", kind)
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_zip_shadowed_by_import_alias() -> None:
    src = """
from itertools import zip_longest as zip
from loguru import logger

def transform(rows):
    for kind, row in zip(["a", "b", "c"], rows):
        logger.info("transformed %s", kind)
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_range_shadowed_in_module() -> None:
    src = """
from loguru import logger

def range(n):
    return load_all_rows()

def process():
    for row in range(3):
        logger.info("row %s", row)
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_returned_constructor_field_across_methods() -> None:
    # ``Batch`` may rebuild ``names`` from an unbounded source, so the
    # producer's bounded loop proves nothing about ``result.names``.
    src = """
from loguru import logger

class Runner:
    def produce(self):
        pairs = [("a", 1), ("b", 2), ("c", 3)]
        names = []
        files = []
        for name, file in pairs:
            names.append(name)
            files.append(file)
        return Batch(names=names, files=files)

    def transform(self):
        result = self.produce()
        for name, file in zip(result.names, result.files, strict=True):
            logger.info("transformed %s", name)
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_self_method_a_subclass_overrides() -> None:
    # ``self.produce()`` dispatches to ``Child.produce`` at runtime; the
    # enclosing class's small literal is not a bound on the inherited loop.
    src = """
from loguru import logger

class Base:
    def produce(self):
        return ["a", "b", "c"]

    def transform(self):
        for name in self.produce():
            logger.info("transformed %s", name)

class Child(Base):
    def produce(self):
        return load_all_rows()
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_lists_built_from_unknown_input() -> None:
    src = """
from loguru import logger

class Runner:
    def produce(self, records):
        names = []
        files = []
        for record in records:
            names.append(record.name)
            files.append(record.file)
        return Batch(names=names, files=files)

    def transform(self, records):
        result = self.produce(records)
        for name, file in zip(result.names, result.files, strict=True):
            logger.info("transformed %s", name)
"""
    assert "L006" in _ids(src)


def test_l006_fires_when_returned_list_is_mutated_before_zip() -> None:
    src = """
from loguru import logger

class Runner:
    def produce(self):
        pairs = [("a", 1), ("b", 2), ("c", 3)]
        names = []
        files = []
        for name, file in pairs:
            names.append(name)
            files.append(file)
        return Batch(names=names, files=files)

    def transform(self, extra_names):
        result = self.produce()
        result.names.extend(extra_names)
        for name, file in zip(result.names, result.files, strict=True):
            logger.info("transformed %s", name)
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_two_per_item_logs_over_unknown_records() -> None:
    src = """
from loguru import logger

def process_records(records):
    for record in records:
        if record.get("kind") == "statement":
            logger.info("missing value for item %s", record)
        else:
            logger.info("skipping item %s", record)
"""
    assert _ids_unsorted(src).count("L006") == 2


def test_l006_fires_for_zip_with_only_unknown_inputs() -> None:
    src = """
from loguru import logger

def transform(names, files):
    for name, file in zip(names, files, strict=True):
        logger.info("transformed %s", name)
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_name_bound_to_more_than_ten_items() -> None:
    items = ", ".join(str(index) for index in range(11))
    src = f"""
from loguru import logger

def process_items():
    items = [{items}]
    for item in items:
        logger.info("item %s", item)
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_mutated_local_literal_collection() -> None:
    src = """
from loguru import logger

def process_items(extra_items):
    items = ["first", "second"]
    items.extend(extra_items)
    for item in items:
        logger.info("item %s", item)
"""
    assert "L006" in _ids(src)


def test_l006_silent_for_small_literal_mapping_items() -> None:
    src = """
from loguru import logger

def transform_entities():
    entity_folders = {
        "ENTITY_A": "processed/a",
        "ENTITY_B": "processed/b",
        "ENTITY_C": "processed/c",
        "ENTITY_D": "processed/d",
        "ENTITY_E": "processed/e",
        "ENTITY_F": "processed/f",
    }
    for entity_type, folder in entity_folders.items():
        logger.info("Transforming %s", entity_type)
        transform(folder)
        logger.info("Transformed %s entities", entity_type)

    for entity_type, folder in {"ENTITY_A": "a", "ENTITY_B": "b"}.items():
        logger.info("Transforming %s", entity_type)
"""
    assert "L006" not in _ids(src)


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


def test_l006_silent_for_small_mapping_get_values() -> None:
    src = """
from loguru import logger

def process_inputs(kind):
    try:
        input_sets = {
            "tables": ["a", "b", "c", "d", "e", "f", "g", "h", "i"],
            "views": ["j"],
        }
        required = input_sets.get(kind, [])
        if not required:
            raise ValueError("no inputs")
        logger.info("downloading %s inputs", len(required))
        for item in required:
            logger.info("missing optional input %s", item)
    except Exception:
        raise
"""
    assert "L006" not in _ids(src)


def test_l006_fires_for_mapping_get_with_large_possible_value() -> None:
    items = ", ".join(f'"item_{index}"' for index in range(11))
    src = f"""
from loguru import logger

def process_inputs(kind):
    try:
        input_sets = {{
            "small": ["alpha"],
            "large": [{items}],
        }}
        required = input_sets.get(kind, [])
        for item in required:
            logger.info("processing %s", item)
    except Exception:
        raise
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_mapping_get_with_large_default() -> None:
    items = ", ".join(f'"item_{index}"' for index in range(11))
    src = f"""
from loguru import logger

def process_inputs(kind):
    try:
        input_sets = {{"tables": ["alpha"]}}
        required = input_sets.get(kind, [{items}])
        for item in required:
            logger.info("processing %s", item)
    except Exception:
        raise
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_mapping_get_with_unknown_default() -> None:
    src = """
from loguru import logger

def process_inputs(kind, fallback):
    try:
        input_sets = {"tables": ["alpha", "beta"]}
        required = input_sets.get(kind, fallback)
        for item in required:
            logger.info("processing %s", item)
    except Exception:
        raise
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_mapping_get_from_unknown_mapping() -> None:
    src = """
from loguru import logger

def process_inputs(kind, input_sets):
    try:
        required = input_sets.get(kind, [])
        for item in required:
            logger.info("processing %s", item)
    except Exception:
        raise
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_mapping_get_after_mapping_mutation() -> None:
    src = """
from loguru import logger

def process_inputs(kind, extra_inputs):
    try:
        input_sets = {"tables": ["alpha"]}
        input_sets.update(extra_inputs)
        required = input_sets.get(kind, [])
        for item in required:
            logger.info("processing %s", item)
    except Exception:
        raise
"""
    assert "L006" in _ids(src)


@pytest.mark.parametrize(
    "rebind",
    [
        "match rows:\n            case required:\n                pass",
        "match rows:\n            case [*required]:\n                pass",
        "match rows:\n            case {**required}:\n                pass",
        "match rows:\n            case [_, required]:\n                pass",
        "try:\n            pass\n        except Exception as required:\n            pass",
        "from os import environ as required",
        "def required():\n            pass",
        "_ = [(required := row) for row in rows]",
    ],
    ids=[
        "match-as",
        "match-star",
        "match-mapping-rest",
        "match-sequence-capture",
        "except-as",
        "import-as",
        "nested-def",
        "comprehension-walrus",
    ],
)
@pytest.mark.parametrize("rebound", ["required", "input_sets"])
def test_l006_fires_when_non_name_binding_rebinds_mapping_get(
    rebind: str, rebound: str
) -> None:
    rebind = rebind.replace("required", rebound)
    src = f"""
from loguru import logger

def process_inputs(kind, rows):
    try:
        input_sets = {{"tables": ["alpha"]}}
        {rebind if rebound == "input_sets" else "pass"}
        required = input_sets.get(kind, [])
        {rebind if rebound == "required" else "pass"}
        for item in required:
            logger.info("processing %s", item)
    except Exception:
        raise
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_mapping_with_more_than_ten_items() -> None:
    entries = ",\n        ".join(
        f'"ENTITY_{index}": "processed/{index}"' for index in range(11)
    )
    src = f"""
from loguru import logger

def transform_entities():
    entity_folders = {{
        {entries}
    }}
    for entity_type, folder in entity_folders.items():
        logger.info("Transformed %s entities", entity_type)
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_mutated_local_literal_mapping() -> None:
    src = """
from loguru import logger

def transform_entities(extra_folders):
    entity_folders = {"ENTITY_A": "processed/a"}
    entity_folders.update(extra_folders)
    for entity_type, folder in entity_folders.items():
        logger.info("Transformed %s entities", entity_type)
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_global_literal_mapping_rebound_elsewhere() -> None:
    entries = ", ".join(f'"ENTITY_{index}": "processed/{index}"' for index in range(11))
    src = f"""
from loguru import logger

folders = {{}}

def widen():
    global folders
    folders = {{{entries}}}

def run():
    global folders
    folders = {{"ENTITY_A": "processed/a"}}
    widen()
    for entity_type, folder in folders.items():
        logger.info("Transformed %s entities", entity_type)
"""
    assert "L006" in _ids(src)


def test_l006_fires_for_nonlocal_literal_list_rebound_elsewhere() -> None:
    src = """
from loguru import logger

def outer(extra):
    items = []

    def run():
        nonlocal items
        items = ["a"]
        widen()
        for item in items:
            logger.info("Processed %s", item)

    def widen():
        nonlocal items
        items = extra

    run()
"""
    assert "L006" in _ids(src)


def test_l006_silent_for_modulo_throttled_producer_progress() -> None:
    """Progress gated by ``count % N == 0`` is a milestone, not per-item volume."""
    src = """
from loguru import logger

async def list_sources(client, writer, queue):
    source_count = 0
    async for source in client.get_sources():
        await writer.write(source)
        source_count += 1
        if source_count % 5000 == 0:
            logger.info("Producer progress: %s sources listed", source_count)
        await queue.put(source)
    logger.info("Producer done: %s sources listed", source_count)
"""
    assert "L006" not in _ids(src)


def test_l006_silent_for_modulo_throttled_stream_progress() -> None:
    src = """
from loguru import logger

async def stream_records(records):
    total_count = 0
    async for record in records:
        total_count += 1
        if total_count % 10000 == 0:
            logger.info("Streamed %s records so far", total_count)
    logger.info("Finished streaming %s records", total_count)
"""
    assert "L006" not in _ids(src)


def test_l006_silent_for_elapsed_time_throttle_in_while_loop() -> None:
    src = """
import time
from loguru import logger

def drain(queue):
    last_log = time.monotonic()
    while queue:
        queue.pop()
        if time.monotonic() - last_log >= 600:
            logger.info("still draining: %d left", len(queue))
            last_log = time.monotonic()
"""
    assert "L006" not in _ids(src)


def test_l006_silent_for_combined_modulo_time_and_final_throttle() -> None:
    src = """
import time
from loguru import logger

def run(items, total):
    completed = 0
    last = time.monotonic()
    for item in items:
        completed += 1
        now = time.monotonic()
        if completed % 500 == 0 or (now - last) >= 30 or completed == total:
            logger.info("Loop progress %d/%d", completed, total)
            last = now
"""
    assert "L006" not in _ids(src)


def test_l006_silent_for_elif_and_datetime_throttles() -> None:
    src = """
from datetime import datetime
from loguru import logger

def run(items, start):
    for n, item in enumerate(items):
        if item is None:
            continue
        elif (datetime.now() - start).total_seconds() > 60:
            logger.info("progress: %d", n)
"""
    assert "L006" not in _ids(src)


def test_l006_fires_for_info_in_else_of_modulo_throttle() -> None:
    """The else branch of a throttle runs on every other item."""
    src = """
from loguru import logger

def run(items):
    for n, item in enumerate(items):
        if n % 100 == 0:
            pass
        else:
            logger.info("item %s", item)
"""
    assert _ids_unsorted(src).count("L006") == 1


def test_l006_fires_for_unthrottled_info_beside_throttled_one() -> None:
    src = """
from loguru import logger

def run(items):
    for n, item in enumerate(items):
        logger.info("item %s", item)
        if n % 100 == 0:
            logger.info("progress %d", n)
"""
    assert _ids_unsorted(src).count("L006") == 1


def test_l006_fires_when_throttle_if_wraps_an_inner_loop() -> None:
    """A throttle outside the innermost loop does not limit that loop."""
    src = """
from loguru import logger

def run(batches):
    for n, batch in enumerate(batches):
        if n % 10 == 0:
            for item in batch:
                logger.info("item %s", item)
"""
    assert _ids_unsorted(src).count("L006") == 1


def test_l006_fires_when_a_disjunct_admits_every_item() -> None:
    src = """
from loguru import logger

def run(items):
    for n, item in enumerate(items):
        if item.failed or n % 100 == 0:
            logger.info("item %s", item)
"""
    assert _ids_unsorted(src).count("L006") == 1


@pytest.mark.parametrize(
    "disjunct",
    ['item.status == "failed"', 'status == "failed"', "item.retries == 3"],
    ids=["item-field-vs-literal", "string-literal", "item-field-vs-int"],
)
def test_l006_fires_when_or_equality_is_a_per_item_filter(disjunct: str) -> None:
    """An ``==`` that can hold on every item does not keep a throttle throttled."""
    src = f"""
from loguru import logger

def run(items, status):
    for n, item in enumerate(items):
        if n % 100 == 0 or {disjunct}:
            logger.info("item %s", item)
"""
    assert _ids_unsorted(src).count("L006") == 1


def test_l006_fires_for_elapsed_filter_on_the_loop_item_itself() -> None:
    """``now - ts`` for each ``ts`` in the loop filters items; it is no throttle."""
    src = """
import time
from loguru import logger

def run(timestamps):
    for timestamp in timestamps:
        if time.time() - timestamp > 5:
            logger.info("stale entry %s", timestamp)
"""
    assert _ids_unsorted(src).count("L006") == 1


def test_l006_fires_for_per_item_duration_filter() -> None:
    """A time difference read from the loop item filters items; it is no throttle."""
    src = """
from loguru import logger

def run(queries):
    for q in queries:
        if q.end_time - q.start_time > 5:
            logger.info("slow query %s", q.id)
"""
    assert _ids_unsorted(src).count("L006") == 1


def test_l006_fires_for_non_zero_modulo_or_non_time_subtraction() -> None:
    src = """
from loguru import logger

def run(items, size):
    for n, item in enumerate(items):
        if n % 100 == 1:
            pass
        if size - n >= 0:
            logger.info("item %s", item)
"""
    assert _ids_unsorted(src).count("L006") == 1


# ---------------------------------------------------------------------------
# L007 LoggerCriticalUsage
# ---------------------------------------------------------------------------


def test_l007_fires_on_critical() -> None:
    src = "from loguru import logger\nlogger.critical('fatal!')\n"
    assert "L007" in _ids(src)


def test_l007_silent_on_error() -> None:
    src = "from loguru import logger\nlogger.error('failed')\n"
    assert "L007" not in _ids(src)


# ---------------------------------------------------------------------------
# L008 UnguardedExpensiveDebug
# ---------------------------------------------------------------------------


def test_l008_fires_on_repr_in_debug() -> None:
    src = "from loguru import logger\ndef f(x):\n    logger.debug('data', repr(x))\n"
    assert "L008" in _ids(src)


def test_l008_fires_on_model_dump_in_debug() -> None:
    src = "from loguru import logger\ndef f(obj):\n    logger.debug('state', obj.model_dump())\n"
    assert "L008" in _ids(src)


def test_l008_silent_on_plain_debug() -> None:
    src = "from loguru import logger\ndef f(x):\n    logger.debug('hello %s', x)\n"
    assert "L008" not in _ids(src)


@pytest.mark.parametrize("level", ["info", "warning", "error", "critical"])
def test_l008_silent_for_non_debug_level(level: str) -> None:
    # Expensive calls in non-debug levels are not flagged — the guard
    # requirement only applies to logger.debug() which is a no-op in production.
    src = f"from loguru import logger\ndef f(obj):\n    logger.{level}('state', obj.model_dump())\n"
    assert "L008" not in _ids(src)


# ---------------------------------------------------------------------------
# L009 WarnThenRaiseDuplication
# ---------------------------------------------------------------------------


def test_l009_fires_on_warning_before_raise() -> None:
    src = (
        "from loguru import logger\n"
        "def f():\n"
        "    logger.warning('about to fail')\n"
        "    raise ValueError('bad')\n"
    )
    assert "L009" in _ids(src)


def test_l009_fires_on_error_before_raise() -> None:
    src = (
        "from loguru import logger\n"
        "def f():\n"
        "    logger.error('oops')\n"
        "    raise RuntimeError('oops')\n"
    )
    assert "L009" in _ids(src)


def test_l009_silent_when_not_adjacent() -> None:
    # More than 3 statements between log and raise
    src = (
        "from loguru import logger\n"
        "def f():\n"
        "    logger.warning('starting')\n"
        "    a = 1\n"
        "    b = 2\n"
        "    c = 3\n"
        "    d = 4\n"
        "    raise ValueError('unrelated raise')\n"
    )
    assert "L009" not in _ids(src)


def test_l009_silent_on_debug_before_raise() -> None:
    src = (
        "from loguru import logger\n"
        "def f():\n"
        "    logger.debug('context')\n"
        "    raise ValueError('bad')\n"
    )
    assert "L009" not in _ids(src)


def test_l009_suppressed_with_directive() -> None:
    src = (
        "from loguru import logger\n"
        "def f():\n"
        "    # conformance: ignore[L009] adds context not visible to caller\n"
        "    logger.warning('retrying with fallback config')\n"
        "    raise ValueError('bad')\n"
    )
    findings = scan_text(src, "x.py")
    l009 = [f for f in findings if f.rule_id == "L009"]
    assert all(f.suppressed for f in l009)


def test_l009_silent_when_log_adds_context_the_raise_lacks() -> None:
    src = (
        "from loguru import logger\n"
        "def validate(connection, attrs):\n"
        "    if 'host' not in connection:\n"
        "        logger.error('bad connection: keys=%s attrs=%s',"
        " list(connection.keys()), list(attrs.keys()))\n"
        "        raise RequestInvalid('Connection is missing required properties')\n"
    )
    assert "L009" not in _ids(src)


def test_l009_silent_for_distinct_attribute_on_shared_receiver() -> None:
    src = (
        "from loguru import logger\n"
        "class C:\n"
        "    def f(self):\n"
        "        logger.warning('unreachable host %s', self.host)\n"
        "        raise ConnError(f'connection {self.name} failed')\n"
    )
    assert "L009" not in _ids(src)


def test_l009_fires_for_context_log_inside_except_handler() -> None:
    """In a handler the same line is an L004/E005 site; the carve-out applies."""
    src = (
        "from loguru import logger\n"
        "def f(connection):\n"
        "    try:\n"
        "        connect()\n"
        "    except KeyError:\n"
        "        logger.error('bad keys %s', list(connection.keys()))\n"
        "        raise RequestInvalid('missing')\n"
    )
    assert "L009" in _ids(src)


def test_l009_fires_when_raise_carries_the_logged_value() -> None:
    src = (
        "from loguru import logger\n"
        "def f(table):\n"
        "    logger.error('cannot read table %s', table)\n"
        "    raise ReadError(f'cannot read {table}')\n"
    )
    assert "L009" in _ids(src)


def test_l009_fires_when_raise_carries_the_logged_attribute() -> None:
    src = (
        "from loguru import logger\n"
        "class C:\n"
        "    def f(self):\n"
        "        logger.warning('unreachable host %s', self.host)\n"
        "        raise ConnError(self.host)\n"
    )
    assert "L009" in _ids(src)


def test_l009_fires_for_constant_only_log_arguments() -> None:
    src = (
        "from loguru import logger\n"
        "def f():\n"
        "    logger.error('failed: %s', 'config')\n"
        "    raise ValueError('bad')\n"
    )
    assert "L009" in _ids(src)


def test_l009_fires_for_bare_reraise_with_context_args() -> None:
    src = (
        "from loguru import logger\n"
        "def f(table):\n"
        "    logger.error('cannot read table %s', table)\n"
        "    raise\n"
    )
    assert "L009" in _ids(src)


@pytest.mark.parametrize(
    ("imports", "raised"),
    [
        ("from fastapi import HTTPException\n", "HTTPException(status_code=500)"),
        ("from starlette.exceptions import HTTPException as HE\n", "HE(500)"),
        ("import fastapi\n", "fastapi.HTTPException(status_code=500)"),
        ("", "HTTPException(status_code=500)"),
    ],
    ids=["fastapi", "starlette-alias", "module-attribute", "bare-name"],
)
def test_l009_silent_before_http_exception(imports: str, raised: str) -> None:
    """The framework never logs an HTTPException; the log is the only record."""
    src = (
        "from loguru import logger\n" + imports + "def f():\n"
        "    try:\n"
        "        run()\n"
        "    except Exception as e:\n"
        "        logger.error('check result refused: %s', e, exc_info=True)\n"
        f"        raise {raised} from None\n"
    )
    assert "L009" not in _ids(src)


def test_l009_fires_for_http_exception_named_on_another_module() -> None:
    src = (
        "from loguru import logger\n"
        "import mylib\n"
        "def f():\n"
        "    logger.error('refused')\n"
        "    raise mylib.HTTPException(500)\n"
    )
    assert "L009" in _ids(src)


def test_l009_fires_for_name_aliased_to_http_exception_in_another_function() -> None:
    """An ``HTTPException`` alias imported in one function exempts only that function."""
    src = (
        "from loguru import logger\n"
        "class HE(Exception):\n"
        "    pass\n"
        "def route():\n"
        "    from fastapi import HTTPException as HE\n"
        "    raise HE(500)\n"
        "def domain():\n"
        "    logger.error('refused')\n"
        "    raise HE('refused')\n"
    )
    findings = [f for f in scan_text(src, "x.py") if f.rule_id == "L009"]
    assert [f.line for f in findings] == [8]


def test_l009_silent_for_http_exception_alias_imported_in_the_same_function() -> None:
    src = (
        "from loguru import logger\n"
        "def route():\n"
        "    from fastapi import HTTPException as HE\n"
        "    logger.error('refused')\n"
        "    raise HE(500)\n"
    )
    assert "L009" not in _ids(src)


def test_l009_fires_for_earlier_duplicate_behind_a_context_log() -> None:
    """A context log closest to the raise does not hide a duplicate before it."""
    src = (
        "from loguru import logger\n"
        "def f(attrs):\n"
        "    logger.error('validation failed')\n"
        "    logger.error('attrs=%s', list(attrs))\n"
        "    raise ValueError('bad')\n"
    )
    findings = [f for f in scan_text(src, "x.py") if f.rule_id == "L009"]
    assert [f.line for f in findings] == [3]


# ---------------------------------------------------------------------------
# L010 CredentialInLogOutput
# ---------------------------------------------------------------------------


def test_l010_fires_on_password_kwarg() -> None:
    src = "from loguru import logger\nlogger.error('auth failed', password=pwd)\n"
    assert "L010" in _ids(src)


def test_l010_fires_on_token_positional_arg() -> None:
    src = "from loguru import logger\nlogger.warning('using %s', token)\n"
    assert "L010" in _ids(src)


@pytest.mark.parametrize("suffix", CREDENTIAL_VALUE_SUFFIXES)
def test_l010_fires_on_all_value_suffixes(suffix: str) -> None:
    # Every entry in CREDENTIAL_VALUE_SUFFIXES must trigger L010 as a kwarg.
    src = f"from loguru import logger\nlogger.error('auth failed', {suffix}=val)\n"
    assert "L010" in _ids(src)


def test_l010_silent_on_credential_name_label() -> None:
    # token_name is a label, not a value
    src = "from loguru import logger\nlogger.info('using credential %s', token_name)\n"
    assert "L010" not in _ids(src)


@pytest.mark.parametrize("suffix", CREDENTIAL_LABEL_SUFFIXES)
def test_l010_silent_on_all_label_suffixes(suffix: str) -> None:
    # Every entry in CREDENTIAL_LABEL_SUFFIXES must NOT trigger L010.
    name = f"credential{suffix}"
    src = f"from loguru import logger\nlogger.info('using %s', {name})\n"
    assert "L010" not in _ids(src)


def test_l010_silent_for_non_logger_call() -> None:
    # L010 must only fire on recognised logger calls; arbitrary function calls
    # that happen to carry credential-named kwargs must not produce findings.
    src = "db.connect(password=secret)\n"
    assert "L010" not in _ids(src)


def test_l010_block_tier() -> None:
    assert get_rule("L010").tier == EnforcementTier.BLOCK


# ---------------------------------------------------------------------------
# L011 StringConcatenationInLog
# ---------------------------------------------------------------------------


def test_l011_fires_on_concat_in_info() -> None:
    src = 'from loguru import logger\nlogger.info("val: " + x)\n'
    assert "L011" in _ids(src)


def test_l011_fires_on_chained_concat_in_error() -> None:
    # Chained concat (BinOp whose left is also a BinOp) must still fire.
    src = 'from loguru import logger\nlogger.error("val: " + x + " end")\n'
    assert "L011" in _ids(src)


def test_l011_silent_for_concat_in_non_first_arg() -> None:
    # Concat in a format argument (not the message itself) must NOT fire —
    # L011 only targets the message/format string position (args[0]).
    src = 'from loguru import logger\nlogger.info("msg: %s", "prefix" + x)\n'
    assert "L011" not in _ids(src)


def test_l011_silent_on_pct_style() -> None:
    src = 'from loguru import logger\nlogger.info("val: %s", x)\n'
    assert "L011" not in _ids(src)


def test_l011_suppressed_by_inline_directive() -> None:
    src = 'from loguru import logger\nlogger.info("val: " + x)  # conformance: ignore[L011] intentional\n'
    findings = scan_text(src, "x.py")
    l011 = [f for f in findings if f.rule_id == "L011"]
    assert l011 and all(f.suppressed for f in l011)


def test_l011_block_tier() -> None:
    assert get_rule("L011").tier == EnforcementTier.BLOCK


# ---------------------------------------------------------------------------
# L012 StdlibExtraReservedKeyCollision
# ---------------------------------------------------------------------------


def test_l012_fires_on_reserved_key() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        'logger.info("msg", extra={"name": "alice"})\n'
    )
    assert "L012" in _ids(src)


def test_l012_fires_on_module_key() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        'logger.info("msg", extra={"module": "mymod"})\n'
    )
    assert "L012" in _ids(src)


def test_l012_silent_on_safe_key() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        'logger.info("msg", extra={"user_id": 42})\n'
    )
    assert "L012" not in _ids(src)


def test_l012_silent_for_non_stdlib() -> None:
    # L012 is stdlib-only
    src = 'from loguru import logger\nlogger.info("msg", extra={"name": "alice"})\n'
    assert "L012" not in _ids(src)


def test_l012_block_tier() -> None:
    assert get_rule("L012").tier == EnforcementTier.BLOCK


# ---------------------------------------------------------------------------
# L013 StdlibArbitraryKwargs
# ---------------------------------------------------------------------------


def test_l013_fires_on_custom_kwarg() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        'logger.info("msg", user_id=123)\n'
    )
    assert "L013" in _ids(src)


def test_l013_silent_for_exc_info() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        'logger.error("msg", exc_info=True)\n'
    )
    assert "L013" not in _ids(src)


def test_l013_silent_for_extra() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        'logger.info("msg", extra={"k": "v"})\n'
    )
    assert "L013" not in _ids(src)


def test_l013_silent_for_non_stdlib() -> None:
    # L013 is stdlib-only; non-stdlib fires L018 instead
    src = 'from loguru import logger\nlogger.info("msg", user_id=123)\n'
    assert "L013" not in _ids(src)


def test_l013_block_tier() -> None:
    assert get_rule("L013").tier == EnforcementTier.BLOCK


# ---------------------------------------------------------------------------
# L014 StructlogEventKwargOverwrite
# ---------------------------------------------------------------------------


def test_l014_fires_on_event_kwarg() -> None:
    src = 'import structlog\nlogger = structlog.get_logger()\nlogger.info("msg", event=x)\n'
    assert "L014" in _ids(src)


def test_l014_silent_for_non_structlog() -> None:
    src = 'from loguru import logger\nlogger.info("msg", event=x)\n'
    assert "L014" not in _ids(src)


# ---------------------------------------------------------------------------
# L015 DictConfigDisableExistingLoggers
# ---------------------------------------------------------------------------


def test_l015_fires_when_key_absent() -> None:
    src = (
        "import logging.config\n"
        'logging.config.dictConfig({"version": 1, "handlers": {}})\n'
    )
    assert "L015" in _ids(src)


def test_l015_fires_when_key_true() -> None:
    src = (
        "import logging.config\n"
        'logging.config.dictConfig({"version": 1, "disable_existing_loggers": True})\n'
    )
    assert "L015" in _ids(src)


def test_l015_silent_when_key_false() -> None:
    src = (
        "import logging.config\n"
        'logging.config.dictConfig({"version": 1, "disable_existing_loggers": False})\n'
    )
    assert "L015" not in _ids(src)


def test_l015_silent_for_variable_arg() -> None:
    # Can't analyse statically — skip to avoid false positives
    src = "import logging.config\nlogging.config.dictConfig(config)\n"
    assert "L015" not in _ids(src)


# ---------------------------------------------------------------------------
# L016 BasicConfigNoopAfterFirstCall — cross-file
# ---------------------------------------------------------------------------


def test_l016_silent_for_single_call(tmp_path: Path) -> None:
    src = "import logging\nlogging.basicConfig(level=logging.INFO)\n"
    findings = _scan_one(tmp_path, src)
    assert not any(f.rule_id == "L016" for f in findings)


def test_l016_fires_for_two_calls_across_files(tmp_path: Path) -> None:
    files = {
        "a.py": "import logging\nlogging.basicConfig(level=logging.INFO)\n",
        "b.py": "import logging\nlogging.basicConfig(format='%(message)s')\n",
    }
    findings = scan_files(scan_all, tmp_path, files)
    l016 = [f for f in findings if f.rule_id == "L016"]
    assert len(l016) == 1  # only the 2nd call is flagged


def test_l016_silent_for_main_block_call(tmp_path: Path) -> None:
    src = (
        "import logging\n"
        'if __name__ == "__main__":\n'
        "    logging.basicConfig(level=logging.DEBUG)\n"
    )
    findings = _scan_one(tmp_path, src)
    assert not any(f.rule_id == "L016" for f in findings)


# ---------------------------------------------------------------------------
# L017 LoggerExceptionUsage
# ---------------------------------------------------------------------------


def test_l017_fires_on_exception_call() -> None:
    src = (
        "from loguru import logger\n"
        "try:\n    x()\nexcept Exception:\n    logger.exception('failed')\n"
    )
    assert "L017" in _ids(src)


def test_l017_silent_in_adapter_file() -> None:
    # Files that define AtlanLoggerAdapter are the adapter itself — exempt.
    # The source includes a real logger.exception() call so the exemption is
    # actually exercised (vacuous tests that can't fire prove nothing).
    src = (
        "from loguru import logger\n"
        "class AtlanLoggerAdapter:\n"
        "    def exception(self, msg, *args, **kwargs):\n"
        "        self.error(msg, *args, exc_info=True, **kwargs)\n"
        "try:\n"
        "    x()\n"
        "except Exception:\n"
        "    logger.exception('failed in adapter')\n"
    )
    assert "L017" not in _ids(src)


def test_l017_silent_for_error_method() -> None:
    src = "from loguru import logger\nlogger.error('failed', exc_info=True)\n"
    assert "L017" not in _ids(src)


# ---------------------------------------------------------------------------
# L022 HandledFailureLoggedAtError
# ---------------------------------------------------------------------------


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
    return [rule_id for rule_id in _ids(src) if rule_id == "L022"]


@pytest.mark.parametrize(
    "handler",
    [
        "    except Exception:\n        logger.error('close failed', exc_info=True)\n",
        (
            "    except Exception:\n"
            "        logger.error('lookup failed', exc_info=True)\n"
            "        return None\n"
        ),
        (
            "    except Exception:\n"
            "        logger.error('validation failed', exc_info=True)\n"
            "        return False\n"
        ),
        (
            "    except Exception:\n"
            "        logger.error('bad filter', exc_info=True)\n"
            "        return empty_default\n"
        ),
        # 4xx: the client's mistake, answered — the service did not fail.
        (
            "    except ValueError:\n"
            "        logger.error('bad request', exc_info=True)\n"
            "        return JSONResponse(content={}, status_code=400)\n"
        ),
        # A raise inside a nested scope does not run in the handler.
        (
            "    except Exception:\n"
            "        def cb():\n"
            "            raise RuntimeError('later')\n"
            "        logger.error('deferred', exc_info=True)\n"
            "        register(cb)\n"
        ),
    ],
    ids=[
        "bare",
        "return-none",
        "return-false",
        "return-default",
        "4xx",
        "nested-raise",
    ],
)
def test_l022_fires_when_the_handler_absorbs_the_failure(handler: str) -> None:
    assert _l022(handler) == ["L022"]


def test_l022_fires_on_stdlib_logging_error() -> None:
    src = (
        "import logging\n"
        "def f():\n"
        "    try:\n"
        "        work()\n"
        "    except Exception:\n"
        "        logging.error('exporter failed', exc_info=True)\n"
    )
    assert "L022" in _ids(src)


def test_l022_fires_per_item_in_a_loop() -> None:
    src = (
        "from application_sdk.observability import get_logger\n"
        "logger = get_logger(__name__)\n"
        "def f(rows):\n"
        "    for row in rows:\n"
        "        try:\n"
        "            transform(row)\n"
        "        except Exception:\n"
        "            logger.error('row failed', exc_info=True)\n"
        "            continue\n"
    )
    assert "L022" in _ids(src)


@pytest.mark.parametrize(
    "handler",
    [
        "    except Exception:\n        logger.error('failed', exc_info=True)\n        raise\n",
        (
            "    except Exception as exc:\n"
            "        logger.error('failed', exc_info=True)\n"
            "        if fatal(exc):\n"
            "            raise\n"
        ),
        (
            "    except Exception:\n"
            "        logger.error('fatal', exc_info=True)\n"
            "        sys.exit(1)\n"
        ),
        (
            "    except Exception:\n"
            "        logger.error('fatal', exc_info=True)\n"
            "        os._exit(1)\n"
        ),
        (
            "    except Exception:\n"
            "        logger.error('request failed', exc_info=True)\n"
            "        return {'success': False, 'error': 'boom'}\n"
        ),
        (
            "    except Exception:\n"
            "        logger.error('start failed', exc_info=True)\n"
            "        return JSONResponse(content={'status': 'RETRY'}, status_code=500)\n"
        ),
        (
            "    except Exception:\n"
            "        logger.error('prime failed', exc_info=True)\n"
            "        return PrimeOutput(success=False)\n"
        ),
        # Built from atlan-mysql-app app/handler.py `test_auth`.
        (
            "    except Exception as e:\n"
            "        logger.error('MySQL auth test failed: %s', safe_traceback(e))\n"
            "        err = transient_failure(e) or PreflightAuthError(cause=e)\n"
            "        return AuthOutput(status=AuthStatus.FAILED, error=err.to_failure_details())\n"
        ),
        # Built from atlan-openapi-app app/api_client.py `_parse_zip`.
        (
            "    except Exception:\n"
            "        logger.warning('skipping file in ZIP file=%s', name, exc_info=True)\n"
        ),
    ],
    ids=[
        "bare-raise",
        "conditional-raise",
        "sys-exit",
        "os-exit",
        "dict-success-false",
        "http-5xx",
        "call-success-false",
        "mysql-test-auth",
        "openapi-parse-zip-warning",
    ],
)
def test_l022_silent_when_the_failure_propagates_or_is_a_warning(handler: str) -> None:
    assert _l022(handler) == []


@pytest.mark.parametrize(
    "status",
    ["AuthStatus.FAILED", "AuthStatus.EXPIRED", "AuthStatus.INVALID_CREDENTIALS"],
)
def test_l022_silent_when_a_non_success_auth_status_is_returned(status: str) -> None:
    # Every AuthStatus member but SUCCESS is a failure the caller sees
    # (AuthStatus.is_success), whatever HTTP code the contract maps it to.
    handler = (
        "    except AuthenticationError:\n"
        "        logger.error('authentication rejected', exc_info=True)\n"
        f"        return AuthOutput(status={status}, message='rejected')\n"
    )
    assert _l022(handler) == []


def test_l022_still_fires_for_auth_success_status() -> None:
    handler = (
        "    except AuthenticationError:\n"
        "        logger.error('authentication rejected', exc_info=True)\n"
        "        return AuthOutput(status=AuthStatus.SUCCESS)\n"
    )
    assert _l022(handler) == ["L022"]


def test_l022_still_fires_for_a_non_sdk_enum_named_like_an_auth_status() -> None:
    # Only the SDK's AuthStatus carries the is_success contract; an app enum
    # with an EXPIRED member says nothing about the caller seeing a failure.
    handler = (
        "    except CacheError:\n"
        "        logger.error('cache entry stale', exc_info=True)\n"
        "        return CacheResult(status=CacheStatus.EXPIRED)\n"
    )
    assert _l022(handler) == ["L022"]


def test_l022_silent_outside_an_except_block() -> None:
    src = (
        "from application_sdk.observability import get_logger\n"
        "logger = get_logger(__name__)\n"
        "def f(typename):\n"
        "    logger.error('Unknown typename: %s', typename)\n"
        "    return None\n"
    )
    assert "L022" not in _ids(src)


def test_l022_silent_for_nonzero_cli_status_consumed_by_system_exit() -> None:
    src = (
        "import asyncio\n"
        "from application_sdk.observability import get_logger\n"
        "logger = get_logger(__name__)\n"
        "async def main():\n"
        "    try:\n"
        "        publish()\n"
        "    except Exception:\n"
        "        logger.error('registration failed', exc_info=True)\n"
        "        return 1\n"
        'if __name__ == "__main__":\n'
        "    raise SystemExit(asyncio.run(main()))\n"
    )
    assert "L022" not in _ids(src)


def test_l022_still_fires_for_unconsumed_nonzero_integer_return() -> None:
    handler = (
        "    except Exception:\n"
        "        logger.error('operation failed', exc_info=True)\n"
        "        return 1\n"
    )
    assert _l022(handler) == ["L022"]


def test_l022_silent_when_local_helper_returns_typed_failure() -> None:
    src = """
from application_sdk.observability import get_logger
logger = get_logger(__name__)

class OutcomeStatus:
    FAILED = "FAILED"

def make_failure(event):
    return OutcomeRecord(status=OutcomeStatus.FAILED)

def sync_event(event):
    try:
        process(event)
    except Exception as exc:
        logger.error("event sync failed: %s", exc, exc_info=True)
        return make_failure(event)
"""
    assert "L022" not in _ids(src)


def test_l022_still_fires_for_helper_returning_diagnostic_flag() -> None:
    src = """
from application_sdk.observability import get_logger
logger = get_logger(__name__)

def make_diagnostic_result():
    return ScopeResult(chunks=[], discovery_failed=True)

def list_scope():
    try:
        discover()
    except Exception as exc:
        logger.error("scope discovery failed: %s", exc, exc_info=True)
        return make_diagnostic_result()
"""
    assert "L022" in _ids(src)


def test_l022_still_fires_for_helper_with_a_success_return_path() -> None:
    # One branch returns a typed failure, but another returns success, so the
    # call is not proof that the caller receives a failure.
    src = """
from application_sdk.observability import get_logger
logger = get_logger(__name__)

def make_outcome(event):
    if event.retryable:
        return OutcomeRecord(status=OutcomeStatus.SUCCEEDED)
    return OutcomeRecord(status=OutcomeStatus.FAILED)

def sync_event(event):
    try:
        publish(event)
    except Exception:
        logger.error("sync failed", exc_info=True)
        return make_outcome(event)
"""
    assert "L022" in _ids(src)


_L022_CLI_MAIN = """
import asyncio, sys
from application_sdk.observability import get_logger
logger = get_logger(__name__)

async def main():
    try:
        publish()
    except Exception:
        logger.error("registration failed", exc_info=True)
        return 1
"""


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param("raise SystemExit(asyncio.run(main()))", id="raise-SystemExit"),
        pytest.param("raise SystemExit(code=asyncio.run(main()))", id="code-kw"),
        pytest.param("sys.exit(asyncio.run(main()))", id="sys-exit"),
    ],
)
def test_l022_silent_for_every_exit_sink_shape(entry: str) -> None:
    src = _L022_CLI_MAIN + f'if __name__ == "__main__":\n    {entry}\n'
    assert "L022" not in _ids(src)


@pytest.mark.parametrize(
    "entry",
    [
        # Constructing SystemExit without raising it exits nothing.
        pytest.param("SystemExit(asyncio.run(main()))", id="unraised-SystemExit"),
        pytest.param("err = SystemExit(asyncio.run(main()))", id="assigned-SystemExit"),
        # One call site reaches the exit; the other discards the status.
        pytest.param(
            "if sys.argv[1:]:\n        raise SystemExit(asyncio.run(main()))\n"
            "    asyncio.run(main())",
            id="one-discarding-call-site",
        ),
        # The function escapes as a value, so its callers are unknown.
        pytest.param(
            "raise SystemExit(asyncio.run(main()))\n    register(main)",
            id="escapes-as-value",
        ),
    ],
)
def test_l022_still_fires_when_status_does_not_always_reach_exit(entry: str) -> None:
    src = _L022_CLI_MAIN + f'if __name__ == "__main__":\n    {entry}\n'
    assert "L022" in _ids(src)


def test_l022_silent_for_awaited_async_failure_helper() -> None:
    src = """
from application_sdk.observability import get_logger
logger = get_logger(__name__)

async def make_failure():
    return OutcomeRecord(status=OutcomeStatus.FAILED)

async def sync_event(event):
    try:
        await publish(event)
    except Exception:
        logger.error("sync failed", exc_info=True)
        return await make_failure()
"""
    assert "L022" not in _ids(src)


def test_l022_still_fires_for_unawaited_async_failure_helper() -> None:
    # The un-awaited call returns a coroutine, not the failure result.
    src = """
from application_sdk.observability import get_logger
logger = get_logger(__name__)

async def make_failure():
    return OutcomeRecord(status=OutcomeStatus.FAILED)

async def sync_event(event):
    try:
        await publish(event)
    except Exception:
        logger.error("sync failed", exc_info=True)
        return make_failure()
"""
    assert "L022" in _ids(src)


@pytest.mark.parametrize(
    "shadow",
    [
        # The handler's call resolves to the import, not the nested def.
        pytest.param(
            "from diagnostics import make_failure\n"
            "def outer():\n"
            "    def make_failure():\n"
            "        return OutcomeRecord(status=OutcomeStatus.FAILED)\n"
            "    return make_failure\n",
            id="import-vs-nested-def",
        ),
        pytest.param(
            "def make_failure():\n"
            "    return OutcomeRecord(status=OutcomeStatus.FAILED)\n"
            "make_failure = diagnostic_result\n",
            id="rebound-at-module-level",
        ),
    ],
)
def test_l022_still_fires_when_helper_name_is_not_uniquely_bound(shadow: str) -> None:
    src = (
        "from application_sdk.observability import get_logger\n"
        "logger = get_logger(__name__)\n"
        f"{shadow}"
        "def sync_event(event):\n"
        "    try:\n"
        "        publish(event)\n"
        "    except Exception:\n"
        "        logger.error('sync failed', exc_info=True)\n"
        "        return make_failure()\n"
    )
    assert "L022" in _ids(src)


def test_l022_judges_the_innermost_handler() -> None:
    # The outer handler raises; the inner one, which holds the call, does not.
    handler = (
        "    except Exception:\n"
        "        try:\n"
        "            cleanup()\n"
        "        except Exception:\n"
        "            logger.error('cleanup failed', exc_info=True)\n"
        "        raise\n"
    )
    assert _l022(handler) == ["L022"]


def test_l022_respects_an_inline_suppression() -> None:
    handler = (
        "    except Exception:\n"
        "        # conformance: ignore[L022] fatal: collected and raised after the other targets\n"
        "        logger.error('upload failed', exc_info=True)\n"
    )
    assert _l022(handler) == []


# ---------------------------------------------------------------------------
# L018 KwargsInApplicationLogCalls
# ---------------------------------------------------------------------------


def test_l018_fires_for_loguru_kwargs() -> None:
    src = "from loguru import logger\nlogger.info('msg', user_id=123)\n"
    assert "L018" in _ids(src)


def test_l018_silent_for_exc_info() -> None:
    src = "from loguru import logger\nlogger.error('failed', exc_info=True)\n"
    assert "L018" not in _ids(src)


def test_l018_silent_for_stdlib() -> None:
    # stdlib fires L013 instead
    src = "import logging\nlogger = logging.getLogger(__name__)\nlogger.info('msg')\n"
    assert "L018" not in _ids(src)


def test_l018_silent_in_adapter_file() -> None:
    # get_logger definition marks this as the adapter file — exempt.
    # The source includes a real loguru call with non-allowlist kwargs so
    # the exemption is actually exercised (not a vacuous non-firing test).
    src = (
        "from loguru import logger\n"
        "def get_logger(name):\n"
        "    return logger.bind(name=name)\n"
        "logger.info('msg', user_id=123)\n"
    )
    assert "L018" not in _ids(src)


# ---------------------------------------------------------------------------
# L019 DiscardedBindResult
# ---------------------------------------------------------------------------


def test_l019_fires_on_bare_bind() -> None:
    src = "from loguru import logger\nlogger.bind(user='alice')\n"
    assert "L019" in _ids(src)


def test_l019_silent_when_assigned() -> None:
    src = "from loguru import logger\nlog = logger.bind(user='alice')\n"
    assert "L019" not in _ids(src)


def test_l019_silent_when_chained() -> None:
    src = "from loguru import logger\nlogger.bind(user='alice').info('msg')\n"
    # The bind result is used (chained) — not a bare expression
    assert "L019" not in _ids(src)


# ---------------------------------------------------------------------------
# L020 DeprecatedLoggingWarn
# ---------------------------------------------------------------------------


def test_l020_fires_on_logger_warn() -> None:
    src = "from loguru import logger\nlogger.warn('deprecated')\n"
    assert "L020" in _ids(src)


def test_l020_fires_on_logging_warn() -> None:
    src = "import logging\nlogging.warn('deprecated')\n"
    assert "L020" in _ids(src)


def test_l020_fires_on_logging_module_alias() -> None:
    # import logging as L; L.warn(...) must fire — L is an alias for logging
    src = "import logging as L\nL.warn('deprecated')\n"
    assert "L020" in _ids(src)


def test_l020_fires_on_bare_warn_from_import() -> None:
    # from logging import warn; warn(...) must fire
    src = "from logging import warn\nwarn('deprecated')\n"
    assert "L020" in _ids(src)


def test_l020_silent_on_warning() -> None:
    src = "from loguru import logger\nlogger.warning('correct')\n"
    assert "L020" not in _ids(src)


# ---------------------------------------------------------------------------
# L004 duplicate-finding regression
# ---------------------------------------------------------------------------


def test_l004_no_duplicate_in_nested_try() -> None:
    # A logger.error() inside a nested try/except within an outer except block
    # must produce exactly one L004 finding, not two (one from each handler).
    src = (
        "import logging\n"
        "logger = logging.getLogger(__name__)\n"
        "try:\n"
        "    x()\n"
        "except ValueError:\n"
        "    try:\n"
        "        y()\n"
        "    except TypeError:\n"
        "        logger.error('inner')\n"
    )
    findings = [f for f in scan_text(src, "x.py") if f.rule_id == "L004"]
    assert len(findings) == 1


# ---------------------------------------------------------------------------
# Framework gating (key cross-rule checks)
# ---------------------------------------------------------------------------


def test_stdlib_only_rules_silent_for_structlog() -> None:
    """L012, L013, L015 must not fire when the framework is structlog."""
    src = (
        "import structlog\n"
        "logger = structlog.get_logger()\n"
        "logger.info('msg', user_id=123)\n"
        'logger.info("msg", extra={"name": "alice"})\n'
    )
    ids = _ids(src)
    assert "L012" not in ids
    assert "L013" not in ids


def test_l014_only_fires_for_structlog() -> None:
    """event= kwarg is normal in loguru; only structlog has the overwrite problem."""
    structlog_src = "import structlog\nlogger = structlog.get_logger()\nlogger.info('msg', event=x)\n"
    loguru_src = "from loguru import logger\nlogger.info('msg', event=x)\n"
    assert "L014" in _ids(structlog_src)
    assert "L014" not in _ids(loguru_src)


# ---------------------------------------------------------------------------
# Inline suppression
# ---------------------------------------------------------------------------


def test_suppression_on_same_line() -> None:
    src = 'from loguru import logger\nlogger.info(f"hi {x}")  # conformance: ignore[L001] intentional\n'
    findings = scan_text(src, "x.py")
    l001 = [f for f in findings if f.rule_id == "L001"]
    assert l001 and all(f.suppressed for f in l001)


def test_suppression_on_line_above() -> None:
    src = (
        "from loguru import logger\n"
        "# conformance: ignore[L001] dynamic message needed\n"
        'logger.info(f"hi {x}")\n'
    )
    findings = scan_text(src, "x.py")
    l001 = [f for f in findings if f.rule_id == "L001"]
    assert l001 and all(f.suppressed for f in l001)


def test_suppression_requires_justification() -> None:
    # Bare directive with no justification text is not honoured
    src = 'from loguru import logger\nlogger.info(f"hi {x}")  # conformance: ignore[L001]\n'
    findings = scan_text(src, "x.py")
    l001 = [f for f in findings if f.rule_id == "L001"]
    assert l001 and all(not f.suppressed for f in l001)


# ---------------------------------------------------------------------------
# SARIF pipeline + disposition
# ---------------------------------------------------------------------------


def test_sarif_roundtrip(tmp_path: Path) -> None:
    """Findings round-trip through the SARIF builder and validate against schema."""
    from conformance.suite.schema.findings import findings_to_report

    src = (
        "from loguru import logger\n"
        'logger.info(f"broken {x}")\n'
        'logger.critical("critical")\n'
    )
    findings = scan_text(src, "x.py")
    assert findings

    report = findings_to_report(findings, tool_version="0.0.0")
    try:
        validate_sarif(report)
    except ImportError:
        pytest.skip("jsonschema not installed — run: uv sync --group conformance")

    payload = json.dumps(report.model_dump(by_alias=True, exclude_none=True))
    loaded = SarifReport.model_validate(json.loads(payload))
    assert loaded.runs

    run = loaded.runs[0]
    # Tool name must identify the conformance suite driver
    assert run.tool.driver.name == "atlan-conformance"
    # At least L001 (f-string) and L007 (critical) must appear
    result_rule_ids = {r.rule_id for r in (run.results or [])}
    assert "L001" in result_rule_ids
    assert "L007" in result_rule_ids
    # Finding count matches what scan_text returned
    active = [f for f in findings if not f.suppressed]
    assert len(run.results or []) == len(active)


def test_l001_block_disposition_failing(tmp_path: Path) -> None:
    """L001 is BLOCK-tier — active findings must map to FAILING disposition."""
    from conformance.suite.schema.findings import findings_to_report

    src = 'from loguru import logger\nlogger.info(f"broken {x}")\n'
    findings = [f for f in scan_text(src, "x.py") if not f.suppressed]
    assert findings

    report = findings_to_report(findings, tool_version="0.0.0")
    results = report.runs[0].results or []
    l001_results = [r for r in results if r.rule_id == "L001"]
    assert l001_results
    for result in l001_results:
        disp = derive_disposition(result)
        assert disp == Disposition.FAILING


def test_l007_warn_disposition(tmp_path: Path) -> None:
    """L007 is WARN-tier — active findings must map to WARNING disposition."""
    from conformance.suite.schema.findings import findings_to_report

    src = "from loguru import logger\nlogger.critical('fatal')\n"
    findings = [f for f in scan_text(src, "x.py") if not f.suppressed]

    report = findings_to_report(findings, tool_version="0.0.0")
    results = report.runs[0].results or []
    l007_results = [r for r in results if r.rule_id == "L007"]
    assert l007_results
    for result in l007_results:
        disp = derive_disposition(result)
        assert disp == Disposition.WARNING


# ---------------------------------------------------------------------------
# L002 NonCanonicalLoggerFactory — absolute SDK adapter enforcement
# ---------------------------------------------------------------------------

_SDK_LOGGER = (
    "from application_sdk.observability.logger_adaptor import get_logger\n"
    "logger = get_logger(__name__)\n"
)


def test_l002_silent_sdk_adapter(tmp_path: Path) -> None:
    files = {"a.py": _SDK_LOGGER, "b.py": _SDK_LOGGER}
    findings = scan_files(scan_all, tmp_path, files)
    assert not any(f.rule_id == "L002" for f in findings)


def test_l002_fires_stdlib_getlogger(tmp_path: Path) -> None:
    src = "import logging\nlogger = logging.getLogger(__name__)\n"
    findings = scan_files(scan_all, tmp_path, {"a.py": src})
    l002 = [f for f in findings if f.rule_id == "L002"]
    assert l002
    assert "stdlib" in l002[0].message


def test_l002_fires_structlog(tmp_path: Path) -> None:
    src = "import structlog\nlogger = structlog.get_logger()\n"
    findings = scan_files(scan_all, tmp_path, {"a.py": src})
    assert any(f.rule_id == "L002" for f in findings)


def test_l002_fires_loguru_direct(tmp_path: Path) -> None:
    src = "from loguru import logger\n"
    findings = scan_files(scan_all, tmp_path, {"a.py": src})
    assert any(f.rule_id == "L002" for f in findings)


def test_l002_silent_adapter_definition_file(tmp_path: Path) -> None:
    """The file defining get_logger is exempt even though it uses loguru."""
    src = (
        "from loguru import logger\n"
        "def get_logger(name: str):\n"
        "    return logger.bind(name=name)\n"
    )
    findings = scan_files(scan_all, tmp_path, {"logger_adaptor.py": src})
    assert not any(f.rule_id == "L002" for f in findings)


def test_l002_fires_mixed_only_non_sdk_flagged(tmp_path: Path) -> None:
    """SDK-adapter files are silent; non-canonical files are each flagged."""
    files = {
        "a.py": _SDK_LOGGER,
        "b.py": _SDK_LOGGER,
        "c.py": "import logging\nlogger = logging.getLogger(__name__)\n",
    }
    findings = scan_files(scan_all, tmp_path, files)
    l002 = [f for f in findings if f.rule_id == "L002"]
    assert len(l002) == 1
    assert "c.py" in l002[0].file


def test_l002_suppression_directive(tmp_path: Path) -> None:
    src = (
        "# conformance: ignore[L002] legacy module, migrating in next sprint\n"
        "import logging\n"
        "logger = logging.getLogger(__name__)\n"
    )
    findings = scan_files(scan_all, tmp_path, {"legacy.py": src})
    l002 = [f for f in findings if f.rule_id == "L002"]
    assert all(f.suppressed for f in l002)


@pytest.mark.parametrize(
    ("header", "line"),
    [
        ("#!/usr/bin/env python3\n", 2),
        ("#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n", 3),
        ("# -*- coding: utf-8 -*-\n", 2),
        ("# script\n# -*- coding: utf-8 -*-\n", 3),
        ("\n# -*- coding: utf-8 -*-\n", 3),
    ],
    ids=[
        "shebang",
        "shebang-and-coding",
        "coding",
        "comment-and-coding",
        "blank-and-coding",
    ],
)
def test_l002_suppression_after_shebang_or_coding_header(
    tmp_path: Path, header: str, line: int
) -> None:
    """A directive on the first line after a shebang/coding header suppresses L002.

    Neither header line can carry a directive, so a finding pinned to line 1
    of a shebang script could never be suppressed.
    """
    src = (
        header + "# conformance: ignore[L002] standalone CLI, runs outside workflows\n"
        "import logging\n"
        "logger = logging.getLogger(__name__)\n"
    )
    findings = scan_files(scan_all, tmp_path, {"tool.py": src})
    l002 = [f for f in findings if f.rule_id == "L002"]
    assert len(l002) == 1
    assert l002[0].line == line
    assert l002[0].suppressed


def test_l002_line_1_directive_before_coding_line_still_suppresses(
    tmp_path: Path,
) -> None:
    """A directive already on line 1 keeps the finding there."""
    src = (
        "# conformance: ignore[L002] legacy module, migrating in next sprint\n"
        "# -*- coding: utf-8 -*-\n"
        "import logging\n"
        "logger = logging.getLogger(__name__)\n"
    )
    findings = scan_files(scan_all, tmp_path, {"legacy.py": src})
    l002 = [f for f in findings if f.rule_id == "L002"]
    assert len(l002) == 1
    assert l002[0].line == 1
    assert l002[0].suppressed


def test_l002_stays_on_line_1_for_comment_without_coding_line(tmp_path: Path) -> None:
    src = "# generated\nimport logging\nlogger = logging.getLogger(__name__)\n"
    findings = scan_files(scan_all, tmp_path, {"a.py": src})
    assert [f.line for f in findings if f.rule_id == "L002"] == [1]


def test_l002_fires_after_shebang_without_directive(tmp_path: Path) -> None:
    src = (
        "#!/usr/bin/env python3\nimport logging\nlogger = logging.getLogger(__name__)\n"
    )
    findings = scan_files(scan_all, tmp_path, {"tool.py": src})
    l002 = [f for f in findings if f.rule_id == "L002"]
    assert len(l002) == 1
    assert l002[0].line == 2
    assert not l002[0].suppressed


def test_l002_reported_at_line_1_without_header(tmp_path: Path) -> None:
    src = "import logging\nlogger = logging.getLogger(__name__)\n"
    findings = scan_files(scan_all, tmp_path, {"a.py": src})
    assert [f.line for f in findings if f.rule_id == "L002"] == [1]


def test_l002_is_block_tier() -> None:
    """L002 is promoted to block tier (CNCT-108) — pin against regression."""
    rule = get_rule("L002")
    assert rule is not None
    assert rule.tier == EnforcementTier.BLOCK


def test_l002_block_disposition_failing(tmp_path: Path) -> None:
    """L002 is BLOCK-tier — active findings must map to FAILING disposition."""
    from conformance.suite.schema.findings import findings_to_report

    src = "import logging\nlogger = logging.getLogger(__name__)\n"
    findings = [
        f for f in scan_files(scan_all, tmp_path, {"prod.py": src}) if not f.suppressed
    ]
    l002 = [f for f in findings if f.rule_id == "L002"]
    assert l002

    report = findings_to_report(l002, tool_version="0.0.0")
    results = report.runs[0].results or []
    l002_results = [r for r in results if r.rule_id == "L002"]
    assert l002_results
    for result in l002_results:
        disp = derive_disposition(result)
        assert disp == Disposition.FAILING


def test_l002_silent_scripts_dir(tmp_path: Path) -> None:
    """Files under scripts/ are dev harnesses — exempt from L002."""
    src = "import logging\nlogger = logging.getLogger(__name__)\n"
    findings = scan_files(scan_all, tmp_path, {"scripts/seed_store.py": src})
    assert not any(f.rule_id == "L002" for f in findings)


def test_l002_silent_run_dev_harness(tmp_path: Path) -> None:
    """run_dev*.py files are dev harnesses — exempt from L002."""
    src = "from loguru import logger\n"
    findings = scan_files(scan_all, tmp_path, {"run_dev_combined.py": src})
    assert not any(f.rule_id == "L002" for f in findings)


def test_l002_silent_nested_scripts_dir(tmp_path: Path) -> None:
    """A ``scripts/`` segment at any path depth is exempt, not just top-level."""
    src = "import logging\nlogger = logging.getLogger(__name__)\n"
    findings = scan_files(scan_all, tmp_path, {"app/scripts/db_helper.py": src})
    assert not any(f.rule_id == "L002" for f in findings)


def test_l002_silent_nested_run_dev_harness(tmp_path: Path) -> None:
    """``run_dev*.py`` is matched by basename at any depth (e.g. ``app/run_dev.py``)."""
    src = "from loguru import logger\n"
    findings = scan_files(scan_all, tmp_path, {"app/run_dev.py": src})
    assert not any(f.rule_id == "L002" for f in findings)


def test_l002_harness_exemption_does_not_leak_to_prod(tmp_path: Path) -> None:
    """The dev-harness exemption is per-file: production siblings still fail."""
    src = "import logging\nlogger = logging.getLogger(__name__)\n"
    files = {
        "scripts/tool.py": src,
        "run_dev.py": src,
        "app/auth.py": src,
    }
    findings = scan_files(scan_all, tmp_path, files)
    l002 = [f for f in findings if f.rule_id == "L002"]
    assert len(l002) == 1
    assert "app/auth.py" in l002[0].file


# ---------------------------------------------------------------------------
# scan_path round-trip
# ---------------------------------------------------------------------------


def test_scan_path_matches_scan_text(tmp_path: Path) -> None:
    src = 'from loguru import logger\nlogger.info(f"hi {x}")\n'
    path = tmp_path / "m.py"
    path.write_text(src)
    from_path = scan_path(path, tmp_path)
    from_text = scan_text(src, "m.py")
    assert [f.rule_id for f in from_path] == [f.rule_id for f in from_text]


# ---------------------------------------------------------------------------
# L021 MissingLoggingLintRules — pyproject.toml ruff config
# ---------------------------------------------------------------------------


def _l021_findings(tmp_path: Path, toml_content: str) -> list:
    """Write a pyproject.toml and run scan_all with no Python files."""
    (tmp_path / "pyproject.toml").write_text(toml_content)
    return [f for f in scan_all([], tmp_path) if f.rule_id == "L021"]


def test_l021_fires_when_no_ruff_config(tmp_path: Path) -> None:
    toml = '[project]\nname = "my-app"\n'
    findings = _l021_findings(tmp_path, toml)
    assert findings
    assert findings[0].rule_id == "L021"


def test_l021_fires_when_rules_missing(tmp_path: Path) -> None:
    toml = '[project]\nname = "my-app"\n[tool.ruff.lint]\nselect = ["E", "F"]\n'
    findings = _l021_findings(tmp_path, toml)
    assert findings
    msg = findings[0].message
    assert "G001" in msg
    assert "G004" in msg
    assert "T201" in msg


def test_l021_silent_all_in_select(tmp_path: Path) -> None:
    toml = (
        '[project]\nname = "my-app"\n'
        "[tool.ruff.lint]\n"
        'select = ["ALL"]\n'
        'ignore = ["ANN", "G201"]\n'
    )
    assert not _l021_findings(tmp_path, toml)


def test_l021_silent_category_prefix(tmp_path: Path) -> None:
    """Selecting a category prefix (G, T2, LOG) covers all rules in that group."""
    toml = (
        '[project]\nname = "my-app"\n'
        "[tool.ruff.lint]\n"
        'select = ["E", "F", "G", "T2", "LOG"]\n'
        'ignore = ["G201"]\n'
    )
    assert not _l021_findings(tmp_path, toml)


def test_l021_silent_exact_rule_ids(tmp_path: Path) -> None:
    toml = (
        '[project]\nname = "my-app"\n'
        "[tool.ruff.lint]\n"
        'select = ["E", "F", "G001", "G003", "G004", "T201", "LOG009"]\n'
        'ignore = ["G201"]\n'
    )
    assert not _l021_findings(tmp_path, toml)


def test_l021_fires_when_g201_is_off_today_but_not_ignored(tmp_path: Path) -> None:
    """An explicit select that leaves G201 out still needs the ignore.

    G201 is off only until someone adds ``G`` to ``select`` or the config moves
    to ``extend-select`` (ruff's defaults include G201 from 0.16); the ignore
    is what keeps ruff and L017 from asking for opposite code for good.
    """
    toml = (
        '[project]\nname = "my-app"\n'
        "[tool.ruff.lint]\n"
        'select = ["E", "F", "G001", "G003", "G004", "T201", "LOG009"]\n'
    )
    findings = _l021_findings(tmp_path, toml)
    assert findings and 'ignore = ["G201"]' in findings[0].message


def test_l021_fires_when_rule_explicitly_ignored(tmp_path: Path) -> None:
    """A rule that is selected but then ignored is not covered."""
    toml = (
        '[project]\nname = "my-app"\n'
        "[tool.ruff.lint]\n"
        'select = ["ALL"]\n'
        'ignore = ["G004"]\n'
    )
    findings = _l021_findings(tmp_path, toml)
    assert findings
    assert "G004" in findings[0].message


def test_l021_silent_extend_select(tmp_path: Path) -> None:
    """Rules in extend-select also count as covered."""
    toml = (
        '[project]\nname = "my-app"\n'
        "[tool.ruff.lint]\n"
        'select = ["E", "F"]\n'
        'extend-select = ["G001", "G003", "G004", "T201", "LOG009"]\n'
        'ignore = ["G201"]\n'
    )
    assert not _l021_findings(tmp_path, toml)


# ---------------------------------------------------------------------------
# L021 — G201 must be off, or ruff contradicts L017
#
# G201 rewrites logger.error(..., exc_info=True) to logger.exception(...),
# the exact call L017 forbids.  ruff's default rule set includes G201, so a
# config that only extends the defaults has it on, and a G or ALL selection
# turns it on explicitly.
# ---------------------------------------------------------------------------


def test_l021_fires_when_extend_select_leaves_default_g201_on(
    tmp_path: Path,
) -> None:
    """No ``select`` key means ruff's defaults apply, and they include G201."""
    toml = (
        '[project]\nname = "my-app"\n'
        "[tool.ruff.lint]\n"
        'extend-select = ["G001", "G003", "G004", "T201", "LOG009"]\n'
    )
    findings = _l021_findings(tmp_path, toml)
    assert findings
    msg = findings[0].message
    assert "G201" in msg
    assert 'extend-ignore = ["G201"]' in msg
    assert "G001" not in msg


def test_l021_silent_extend_select_with_g201_ignored(tmp_path: Path) -> None:
    toml = (
        '[project]\nname = "my-app"\n'
        "[tool.ruff.lint]\n"
        'extend-select = ["G001", "G003", "G004", "T201", "LOG009"]\n'
        'extend-ignore = ["G201"]\n'
    )
    assert not _l021_findings(tmp_path, toml)


def test_l021_silent_g201_ignored_by_prefix(tmp_path: Path) -> None:
    """Ignoring G2 turns G201 off as surely as naming it."""
    toml = (
        '[project]\nname = "my-app"\n'
        "[tool.ruff.lint]\n"
        'extend-select = ["G001", "G003", "G004", "T201", "LOG009"]\n'
        'ignore = ["G2"]\n'
    )
    assert not _l021_findings(tmp_path, toml)


def test_l021_fires_when_select_all_leaves_g201_on(tmp_path: Path) -> None:
    toml = '[project]\nname = "my-app"\n[tool.ruff.lint]\nselect = ["ALL"]\n'
    findings = _l021_findings(tmp_path, toml)
    assert findings
    assert "G201" in findings[0].message


def test_l021_fires_when_select_g_leaves_g201_on(tmp_path: Path) -> None:
    toml = (
        '[project]\nname = "my-app"\n'
        "[tool.ruff.lint]\n"
        'select = ["E", "F", "G", "T201", "LOG"]\n'
    )
    findings = _l021_findings(tmp_path, toml)
    assert findings
    assert "G201" in findings[0].message


def test_l021_no_ruff_config_also_asks_for_g201_ignore(tmp_path: Path) -> None:
    findings = _l021_findings(tmp_path, '[project]\nname = "my-app"\n')
    assert findings
    assert "G201" in findings[0].message


def test_l021_silent_sdk_self_check_exempt(tmp_path: Path) -> None:
    """The SDK's own pyproject.toml is exempt from L021."""
    toml = '[project]\nname = "atlan-application-sdk"\n'
    assert not _l021_findings(tmp_path, toml)


def test_l021_silent_no_pyproject(tmp_path: Path) -> None:
    """No pyproject.toml → no L021 finding (not every repo has one)."""
    findings = [f for f in scan_all([], tmp_path) if f.rule_id == "L021"]
    assert not findings


def test_l021_partial_coverage_lists_only_missing(tmp_path: Path) -> None:
    """When some rules are present, only the missing ones are reported."""
    toml = (
        '[project]\nname = "my-app"\n'
        "[tool.ruff.lint]\n"
        'select = ["E", "G", "LOG"]\n'  # covers G001/G003/G004 and LOG009, missing T201
    )
    findings = _l021_findings(tmp_path, toml)
    assert findings
    msg = findings[0].message
    assert "T201" in msg
    assert "G001" not in msg
    assert "G004" not in msg
    assert "LOG009" not in msg


# ---------------------------------------------------------------------------
# Regression tests for bugs fixed after initial review
# ---------------------------------------------------------------------------


def test_l020_fires_on_self_logger_warn() -> None:
    """self.logger.warn(...) must trigger L020 — one-level Attribute receiver."""
    src = "class Foo:\n    def bar(self):\n        self.logger.warn('x')\n"
    assert _ids(src) == ["L020"]


def test_l020_fires_on_cls_logger_warn() -> None:
    """cls._logger.warn(...) must trigger L020 — one-level Attribute receiver."""
    src = "class Foo:\n    def bar(cls):\n        cls._logger.warn('x')\n"
    assert _ids(src) == ["L020"]


def test_l013_fires_on_aliased_logging_module() -> None:
    """import logging as L; L.info('hi', custom=1) must fire L013.

    Regression: is_logger_call hard-coded obj.id == 'logging', so aliased
    imports silently bypassed every rule that routes through it.
    """
    src = "import logging as L\nL.info('hi', custom=1)\n"
    assert "L013" in _ids(src)


def test_l009_fires_on_aliased_logging_module() -> None:
    """import logging as L; L.error('failed'); raise must fire L009.

    Regression: WarnThenRaiseVisitor / _is_warn_or_error_log_stmt fell back to
    the default frozenset({'logging'}), so aliased module names were silently
    skipped by get_logger_method.
    """
    src = (
        "import logging as L\n"
        "def f():\n"
        "    L.error('failed')\n"
        "    raise ValueError('x')\n"
    )
    assert "L009" in _ids(src)


def test_l004_fires_in_inner_try_body_inside_except() -> None:
    """logger.error() in an inner try-body inside an outer except must fire L004.

    Regression: _walk_no_scope pruned ast.Try, so an inner try-body inside an
    outer except handler was unreachable and silently missed.
    """
    src = (
        "import logging\n"
        "logger = logging.getLogger(__name__)\n"
        "try:\n"
        "    pass\n"
        "except Exception:\n"
        "    try:\n"
        "        logger.error('inner')\n"
        "    finally:\n"
        "        pass\n"
    )
    assert "L004" in _ids(src)


# ---------------------------------------------------------------------------
# L004 — sanitizer / redaction-boundary exemption (FND-59)
# ---------------------------------------------------------------------------


def test_l004_silent_when_arg_flows_through_redaction_helper() -> None:
    # A log call formatting the exception through redact()/redact_secrets()
    # marks a deliberate no-traceback boundary: exc_info=True would serialize
    # the raw exception past the sanitizer (JDBC URLs, Authorization headers).
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    x()\nexcept Exception as e:\n"
        "    logger.warning('close failed: %s', redact(e))\n"
    )
    assert "L004" not in _ids(src)


def test_l004_silent_for_attribute_sanitizer_and_nested_call() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    x()\nexcept Exception as e:\n"
        "    logger.error('auth failed: %s', errors.redact_secrets(str(e)))\n"
    )
    assert "L004" not in _ids(src)


def test_l004_silent_for_presanitized_variable_argument() -> None:
    # The redacted text was built on a previous line; the variable name marks it.
    src = (
        "import logging\nimport traceback\nlogger = logging.getLogger(__name__)\n"
        "try:\n    x()\nexcept Exception as e:\n"
        "    safe_traceback = redact_secrets(''.join(traceback.format_exception(e)))\n"
        "    logger.error('prime failed:\\n%s', safe_traceback)\n"
    )
    assert "L004" not in _ids(src)


def test_l004_silent_for_sanitized_traceback_in_generic_local_alias() -> None:
    src = (
        "import logging\nimport traceback\nlogger = logging.getLogger(__name__)\n"
        "try:\n    x()\nexcept Exception as caught:\n"
        "    trace_text = scrub_secret_text(''.join(traceback.format_exception(caught)))\n"
        "    logger.error('operation failed:\\n%s', trace_text)\n"
    )
    assert "L004" not in _ids(src)


def test_l004_silent_for_sanitized_traceback_in_generic_local() -> None:
    # Follow the value, not its name: the local holds a redacted formatted trace.
    src = (
        "import logging\nimport traceback\nlogger = logging.getLogger(__name__)\n"
        "try:\n    perform()\nexcept Exception as error:\n"
        "    traceback_text = redact_text(''.join(traceback.format_exception(error)))\n"
        "    logger.error('operation failed:\\n%s', traceback_text)\n"
    )
    assert "L004" not in _ids(src)


def test_l004_fires_for_timeout_warning_without_sanitized_traceback() -> None:
    # A timeout warning with no sanitized traceback remains a missing-trace finding.
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    wait_for_result()\nexcept TimeoutError:\n"
        "    logger.warning('operation did not finish after %s seconds', seconds)\n"
    )
    assert "L004" in _ids(src)


def test_l004_fires_for_unredacted_traceback_in_generic_local() -> None:
    src = (
        "import logging\nimport traceback\nlogger = logging.getLogger(__name__)\n"
        "try:\n    perform()\nexcept Exception as error:\n"
        "    traceback_text = ''.join(traceback.format_exception(error))\n"
        "    logger.error('operation failed:\\n%s', traceback_text)\n"
    )
    assert "L004" in _ids(src)


def test_l004_fires_when_sanitized_local_is_not_the_logged_value() -> None:
    src = (
        "import logging\nimport traceback\nlogger = logging.getLogger(__name__)\n"
        "try:\n    perform()\nexcept Exception as error:\n"
        "    safe_details = redact_text(str(error))\n"
        "    raw_details = ''.join(traceback.format_exception(error))\n"
        "    logger.error('operation failed:\\n%s', raw_details)\n"
    )
    assert "L004" in _ids(src)


def test_l004_fires_when_sanitized_local_is_overwritten_before_logging() -> None:
    src = (
        "import logging\nimport traceback\nlogger = logging.getLogger(__name__)\n"
        "try:\n    perform()\nexcept Exception as error:\n"
        "    traceback_text = redact_text(''.join(traceback.format_exception(error)))\n"
        "    traceback_text = ''.join(traceback.format_exception(error))\n"
        "    logger.error('operation failed:\\n%s', traceback_text)\n"
    )
    assert "L004" in _ids(src)


def test_l004_fires_when_sanitizer_only_covers_part_of_the_local() -> None:
    # The raw traceback is concatenated past the redaction; the local is not
    # sanitizer output just because a sanitizer call appears in its value.
    src = (
        "import logging\nimport traceback\nlogger = logging.getLogger(__name__)\n"
        "try:\n    perform()\nexcept Exception as error:\n"
        "    raw_tb = ''.join(traceback.format_exception(error))\n"
        "    traceback_text = redact_text('header') + raw_tb\n"
        "    logger.error('operation failed:\\n%s', traceback_text)\n"
    )
    assert "L004" in _ids(src)


def test_l004_silent_for_alias_of_sanitized_local() -> None:
    src = (
        "import logging\nimport traceback\nlogger = logging.getLogger(__name__)\n"
        "try:\n    perform()\nexcept Exception as error:\n"
        "    traceback_text = redact_text(''.join(traceback.format_exception(error)))\n"
        "    details = traceback_text\n"
        "    logger.error('operation failed:\\n%s', details)\n"
    )
    assert "L004" not in _ids(src)


def test_l004_fires_when_walrus_in_assignment_rebinds_sanitized_local() -> None:
    src = (
        "import logging\nimport traceback\nlogger = logging.getLogger(__name__)\n"
        "try:\n    perform()\nexcept Exception as error:\n"
        "    raw_tb = ''.join(traceback.format_exception(error))\n"
        "    traceback_text = redact_text(raw_tb)\n"
        "    holder = (traceback_text := raw_tb)\n"
        "    logger.error('operation failed:\\n%s', traceback_text)\n"
    )
    assert "L004" in _ids(src)


def test_l004_fires_when_log_call_walrus_rebinds_sanitized_local() -> None:
    # The walrus target is a store, and the logged value is the raw traceback.
    src = (
        "import logging\nimport traceback\nlogger = logging.getLogger(__name__)\n"
        "try:\n    perform()\nexcept Exception as error:\n"
        "    raw_tb = ''.join(traceback.format_exception(error))\n"
        "    traceback_text = redact_text(raw_tb)\n"
        "    logger.error('operation failed:\\n%s', (traceback_text := raw_tb))\n"
    )
    assert "L004" in _ids(src)


def test_l004_fires_when_sanitized_local_is_logged_with_raw_exception() -> None:
    src = (
        "import logging\nimport traceback\nlogger = logging.getLogger(__name__)\n"
        "try:\n    perform()\nexcept Exception as error:\n"
        "    traceback_text = redact_text(''.join(traceback.format_exception(error)))\n"
        "    logger.error('operation failed: %s\\n%s', error, traceback_text)\n"
    )
    assert "L004" in _ids(src)


def test_l004_fires_when_direct_sanitizer_is_logged_with_raw_exception() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    perform()\nexcept Exception as error:\n"
        "    logger.error('operation failed: %s %s', redact(error), error)\n"
    )
    assert "L004" in _ids(src)


def test_l004_silent_when_sanitized_log_adds_exception_type_name() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    perform()\nexcept Exception as error:\n"
        "    logger.error('failed: %s (%s)', safe_traceback(error), type(error).__name__)\n"
    )
    assert "L004" not in _ids(src)


def test_l004_silent_when_same_exception_trace_was_already_logged() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    perform()\nexcept Exception as caught:\n"
        "    logger.error('operation failed: %s', safe_traceback(caught))\n"
        "    try:\n        save_failure_details()\n"
        "        logger.error('failure details saved to %s', details_path)\n"
        "    except OSError:\n        pass\n"
    )
    assert "L004" not in _ids(src)


def test_l004_silent_when_sanitized_formatted_trace_was_already_logged() -> None:
    src = (
        "import logging\nimport traceback\n"
        "logger = logging.getLogger(__name__)\n"
        "try:\n    perform()\nexcept Exception as caught:\n"
        "    logger.error('operation failed: %s', "
        "redact_secrets(''.join(traceback.format_exception(caught))))\n"
        "    logger.warning('failure details saved')\n"
    )
    assert "L004" not in _ids(src)


def test_l004_still_fires_when_prior_trace_is_for_another_exception() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    perform()\nexcept Exception as caught:\n"
        "    logger.error('another operation failed: %s', safe_traceback(other))\n"
        "    logger.error('failure details saved')\n"
    )
    assert _ids(src).count("L004") == 1


def test_l004_still_fires_when_later_log_formats_raw_exception() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    perform()\nexcept Exception as caught:\n"
        "    logger.error('operation failed: %s', safe_traceback(caught))\n"
        "    logger.error('raw error: %s', caught)\n"
    )
    assert _ids(src).count("L004") == 1


def test_l004_still_fires_after_cause_only_redaction() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    perform()\nexcept Exception as caught:\n"
        "    logger.error('operation failed: %s', sanitize_cause_repr(caught))\n"
        "    logger.error('failure details saved')\n"
    )
    assert _ids(src).count("L004") == 1


def test_l004_still_fires_when_prior_trace_is_in_nested_handler() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    perform()\nexcept Exception as caught:\n"
        "    try:\n        recover()\n"
        "    except OSError as nested:\n"
        "        logger.error('recovery failed: %s', safe_traceback(nested))\n"
        "    logger.error('failure details saved')\n"
    )
    assert _ids(src).count("L004") == 1


def test_l004_still_fires_when_prior_trace_is_lower_level() -> None:
    # Under LOG_LEVEL=ERROR the WARNING is filtered but the ERROR is emitted.
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    perform()\nexcept Exception as caught:\n"
        "    logger.warning('operation failed: %s', safe_traceback(caught))\n"
        "    logger.error('failure details saved')\n"
    )
    assert _ids(src).count("L004") == 1


def test_l004_silent_when_prior_trace_is_higher_level() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    perform()\nexcept Exception as caught:\n"
        "    logger.error('operation failed: %s', safe_traceback(caught))\n"
        "    logger.warning('failure details saved')\n"
    )
    assert "L004" not in _ids(src)


def test_l004_still_fires_when_caught_is_only_a_helper_option() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    perform()\nexcept Exception as caught:\n"
        "    logger.error('other failed: %s', "
        "safe_traceback(other, max_len=len(str(caught))))\n"
        "    logger.error('failure details saved')\n"
    )
    assert _ids(src).count("L004") == 1


def test_l004_silent_when_prior_trace_was_logged_via_local() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    perform()\nexcept Exception as caught:\n"
        "    trace_text = safe_traceback(caught)\n"
        "    logger.error('operation failed: %s', trace_text)\n"
        "    logger.error('failure details saved')\n"
    )
    assert "L004" not in _ids(src)


def test_l004_still_fires_when_trace_local_is_rebound_before_log() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    perform()\nexcept Exception as caught:\n"
        "    trace_text = safe_traceback(caught)\n"
        "    if retry:\n        trace_text = 'retrying'\n"
        "    logger.error('operation failed: %s', trace_text)\n"
        "    logger.error('failure details saved')\n"
    )
    assert _ids(src).count("L004") == 2


def test_l004_still_fires_when_trace_local_is_for_another_exception() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    perform()\nexcept Exception as caught:\n"
        "    trace_text = safe_traceback(other)\n"
        "    logger.error('other failed: %s', trace_text)\n"
        "    logger.error('failure details saved')\n"
    )
    assert _ids(src).count("L004") == 1


def test_l004_still_fires_when_sanitizer_used_elsewhere_in_handler() -> None:
    # Only the log call's own arguments count — a sanitizer on another
    # statement does not exempt an unrelated bare log call.
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    x()\nexcept Exception as e:\n"
        "    msg = redact(e)\n"
        "    logger.warning('failed')\n"
    )
    assert "L004" in _ids(src)


def test_l004_still_fires_for_sanitizer_named_flag_variable() -> None:
    # A bare variable that merely *contains* "redact" but holds a flag (not
    # sanitised text) must not exempt the call — the bare-Name branch is
    # narrowed to sanitised-*value* names (safe_traceback / redacted_* / …).
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "try:\n    x()\nexcept Exception as e:\n"
        "    redact_count = 3\n"
        "    logger.error('auth failed after %s tries', redact_count)\n"
    )
    assert "L004" in _ids(src)


# ---------------------------------------------------------------------------
# L005 — standalone script/CLI exemption (FND-61)
# ---------------------------------------------------------------------------


def test_l005_silent_in_shebang_script() -> None:
    src = "#!/usr/bin/env python3\ndef run():\n    print('progress')\n"
    assert "L005" not in _ids(src)


def test_l005_silent_with_main_guard_even_inside_functions() -> None:
    src = (
        "def run():\n    print('progress')\n\nif __name__ == \"__main__\":\n    run()\n"
    )
    assert "L005" not in _ids(src)


def test_l005_still_fires_for_argparse_import_without_main_guard() -> None:
    # A bare argparse import is not sufficient evidence of a standalone script:
    # a mixed library/CLI module imports it for its __main__ block but keeps
    # print() calls in reusable library functions.  Without a __main__ guard,
    # the file is treated as app code and the exemption does not apply.
    src = "import argparse\ndef run():\n    print('result')\n"
    assert "L005" in _ids(src)


def test_l005_silent_for_argparse_cli_with_main_guard() -> None:
    # argparse + a __main__ guard is a real CLI entry point — exempt.
    src = (
        "import argparse\n\n"
        "def run():\n    print('result')\n\n"
        'if __name__ == "__main__":\n    run()\n'
    )
    assert "L005" not in _ids(src)


def test_l005_still_fires_in_plain_module() -> None:
    src = "def handle():\n    print('debugging')\n"
    assert "L005" in _ids(src)


# ---------------------------------------------------------------------------
# L010 — redaction-placeholder exemption (FND-61)
# ---------------------------------------------------------------------------


def test_l010_silent_for_redaction_placeholder_positional() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "def connect(creds):\n"
        '    password = "[REDACTED]" if creds.get("password") else None\n'
        "    logger.info('connecting with password %s', password)\n"
    )
    assert "L010" not in _ids(src)


def test_l010_silent_for_redaction_placeholder_kwarg() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "def connect(creds):\n"
        '    token = "***masked***"\n'
        "    logger.info('auth', token=token)\n"
    )
    assert "L010" not in _ids(src)


def test_l010_still_fires_for_real_credential_value() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "def connect(creds):\n"
        '    password = creds.get("password")\n'
        "    logger.info('connecting with password %s', password)\n"
    )
    assert "L010" in _ids(src)


def test_l010_fires_when_placeholder_shadowed_cross_function() -> None:
    # Cross-function bypass: `password` is a placeholder in one function but a
    # real credential in another.  The exemption must NOT leak across scopes —
    # the real credential value has to be flagged.
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "def mask(creds):\n"
        '    password = "[REDACTED]"\n'
        "    logger.info('placeholder %s', password)\n"
        "def connect(creds):\n"
        '    password = creds.get("password")\n'
        "    logger.info('connecting with password %s', password)\n"
    )
    assert "L010" in _ids(src)


def test_l010_fires_when_name_rebound_to_real_value() -> None:
    # Reassignment: the same name is bound to a placeholder once and to a real
    # credential elsewhere, so the placeholder does not reliably reach the log
    # call.  The exemption is invalidated and the real value is flagged.
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "def connect(creds):\n"
        '    password = "[REDACTED]"\n'
        '    password = creds.get("password")\n'
        "    logger.info('connecting with password %s', password)\n"
    )
    assert "L010" in _ids(src)


def test_l010_fires_when_real_value_then_placeholder() -> None:
    # Real value first, placeholder second (either order disqualifies).
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "def connect(creds):\n"
        '    password = creds.get("password")\n'
        '    password = "[REDACTED]"\n'
        "    logger.info('connecting with password %s', password)\n"
    )
    assert "L010" in _ids(src)


def test_l010_silent_when_name_only_rebound_between_placeholders() -> None:
    # A name rebound only between placeholder literals never carries a real
    # value — logging it stays a presence indicator, so the exemption holds.
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "def connect(creds):\n"
        '    password = "[REDACTED]"\n'
        '    password = "***masked***"\n'
        "    logger.info('connecting with password %s', password)\n"
    )
    assert "L010" not in _ids(src)


def test_l010_fires_when_rebound_via_augassign() -> None:
    # ``password += creds.get(...)`` mutates from a non-placeholder source, so
    # the name no longer reliably holds a placeholder — flag the real value.
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        "def connect(creds):\n"
        '    password = "[REDACTED]"\n'
        '    password += creds.get("password")\n'
        "    logger.info('connecting with password %s', password)\n"
    )
    assert "L010" in _ids(src)


def test_l010_fires_when_rebound_via_for_target() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        'password = "[REDACTED]"\n'
        "for password in creds_list:\n"
        "    logger.info('connecting with password %s', password)\n"
    )
    assert "L010" in _ids(src)


def test_l010_fires_when_rebound_via_with_as_target() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        'password = "[REDACTED]"\n'
        "with open_secret() as password:\n"
        "    logger.info('connecting with password %s', password)\n"
    )
    assert "L010" in _ids(src)


def test_l010_fires_when_rebound_via_import() -> None:
    # An ``import`` rebinds the name to a module object — no longer a
    # placeholder, so logging it must be flagged.
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        'password = "[REDACTED]"\n'
        "import password\n"
        "logger.info('connecting with password %s', password)\n"
    )
    assert "L010" in _ids(src)


def test_l010_fires_when_rebound_via_comprehension_target() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        'password = "[REDACTED]"\n'
        "vals = [c for password in creds_list]\n"
        "logger.info('connecting with password %s', password)\n"
    )
    assert "L010" in _ids(src)


def test_l010_fires_when_rebound_via_tuple_unpack() -> None:
    # Tuple destructuring binds the leaf name to a real (non-placeholder)
    # element of the unpacked value — not a placeholder.
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        'password = "[REDACTED]"\n'
        'password, token = creds.get("password"), "***"\n'
        "logger.info('connecting with password %s', password)\n"
    )
    assert "L010" in _ids(src)


def test_l010_fires_when_rebound_via_except_as() -> None:
    # ``except Exception as password:`` binds the exception object — a real
    # value, so the placeholder exemption no longer holds.
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        'password = "[REDACTED]"\n'
        "try:\n    x()\n"
        "except Exception as password:\n"
        "    logger.info('connecting with password %s', password)\n"
    )
    assert "L010" in _ids(src)


def test_l010_fires_when_rebound_via_function_parameter() -> None:
    # A ``def`` parameter binds a real argument at call time — logging it is
    # not a presence indicator even if the name was a placeholder elsewhere.
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        'password = "[REDACTED]"\n'
        "def connect(password):\n"
        "    logger.info('connecting with password %s', password)\n"
    )
    assert "L010" in _ids(src)


def test_l010_fires_when_rebound_via_lambda_parameter() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        'password = "[REDACTED]"\n'
        "f = lambda password: logger.info('pw %s', password)\n"
        "logger.info('connecting with password %s', password)\n"
    )
    assert "L010" in _ids(src)


def test_l010_fires_when_rebound_via_match_capture() -> None:
    # A ``match`` capture pattern binds the name to the matched value.
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        'password = "[REDACTED]"\n'
        "match creds:\n"
        '    case {"pw": password}:\n'
        "        logger.info('connecting with password %s', password)\n"
    )
    assert "L010" in _ids(src)


def test_l010_fires_when_rebound_via_def_name() -> None:
    # ``def password():`` binds the function object to the name — no longer a
    # placeholder, so logging it must be flagged.
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        'password = "[REDACTED]"\n'
        "def password():\n    pass\n"
        "logger.info('connecting with password %s', password)\n"
    )
    assert "L010" in _ids(src)


def test_l010_fires_when_rebound_via_class_name() -> None:
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        'password = "[REDACTED]"\n'
        "class password:\n    pass\n"
        "logger.info('connecting with password %s', password)\n"
    )
    assert "L010" in _ids(src)


def test_l010_fires_when_rebound_via_type_alias() -> None:
    # ``type password = str`` (Python >= 3.12) binds the alias object.
    src = (
        "import logging\nlogger = logging.getLogger(__name__)\n"
        'password = "[REDACTED]"\n'
        "type password = str\n"
        "logger.info('connecting with password %s', password)\n"
    )
    assert "L010" in _ids(src)


# ---------------------------------------------------------------------------
# L021 — the hint names the G201/L017 conflict and the ignore that ends it
# ---------------------------------------------------------------------------


def test_l021_message_explains_g201_conflict(tmp_path: Path) -> None:
    from conformance.suite.checks.logging._toml import check_ruff_config

    py = tmp_path / "pyproject.toml"
    py.write_text('[project]\nname = "some-app"\n[tool.ruff.lint]\n')
    findings = check_ruff_config(py, tmp_path)
    assert findings and findings[0].rule_id == "L021"
    msg = findings[0].message
    assert "G201" in msg and "L017" in msg, "hint must explain the G201/L017 conflict"
    assert 'extend-ignore = ["G201"]' in msg
    assert "covers all rules in that group" not in msg, (
        "hint must not recommend category prefixes"
    )


def test_l021_bare_g_selection_covers_rules_once_g201_ignored(
    tmp_path: Path,
) -> None:
    # A bare "G" selection covers G001/G003/G004; with G201 ignored it no
    # longer contradicts L017, so nothing is left to report.
    from conformance.suite.checks.logging._toml import check_ruff_config

    py = tmp_path / "pyproject.toml"
    py.write_text(
        '[project]\nname = "some-app"\n[tool.ruff.lint]\n'
        'select = ["G", "LOG", "T201"]\nignore = ["G201"]\n'
    )
    assert check_ruff_config(py, tmp_path) == []


# ---------------------------------------------------------------------------
# L010 — resource-identifier tokens used as URL path segments (FND-2549)
#
# Some source APIs call their resource identifiers "tokens" (Mode's
# report/collection/query tokens are the slugs in its public URLs).  A
# ``<noun>_token`` the same function interpolates as a URL path segment is an
# identifier; a secret travels in a header or query parameter.  Both halves of
# the exemption are pinned: the resource shapes stay silent, and every
# auth-shaped name or non-path use still fires.
# ---------------------------------------------------------------------------

_L010_PREAMBLE = "import logging\nlogger = logging.getLogger(__name__)\n"


@pytest.mark.parametrize(
    "body",
    [
        # Mode client: the id is the request path, then logged on retry.
        (
            "async def get_reports(self, workspace, collection_token):\n"
            "    await self._get(f'/api/{workspace}/collections/{collection_token}/reports')\n"
            "    logger.warning('retrying collection %s', collection_token)\n"
        ),
        # Abbreviated noun, relative path, followed by a space.
        (
            "def fetch(rpt_token, expected):\n"
            "    failed.append(f'queries/{rpt_token} ({expected})')\n"
            "    logger.error('failed report %s', rpt_token)\n"
        ),
        # Path ends the string; implicit f-string concatenation.
        (
            "def lineage(qn, report_token, query_token):\n"
            "    q = (f'{qn}/reports/{report_token}'\n"
            "         f'/queries/{query_token}')\n"
            "    logger.debug('skipping query %s', query_token)\n"
        ),
        # Attribute access in both places.
        (
            "def run(self):\n"
            "    self._get(f'/api/reports/{self.report_token}?page=1')\n"
            "    logger.info('report %s', self.report_token)\n"
        ),
        # Keyword form: both the key and the value are the resource token.
        (
            "def run(report_token):\n"
            "    self._get(f'/api/reports/{report_token}/queries')\n"
            "    logger.info('report', report_token=report_token)\n"
        ),
    ],
)
def test_l010_silent_for_resource_token_used_as_path_segment(body: str) -> None:
    assert "L010" not in _ids(_L010_PREAMBLE + body)


@pytest.mark.parametrize(
    "body",
    [
        # Auth-qualified tokens fire even when they appear in a path.
        *(
            f"def f({name}):\n"
            f"    get(f'/api/v1/{{{name}}}/me')\n"
            f"    logger.info('t %s', {name})\n"
            for name in (
                "access_token",
                "refresh_token",
                "github_token",
                "bearer_token",
                "id_token",
                "reset_token",
                "session_token",
                "client_token",
            )
        ),
        # Bare `token` never qualifies.
        (
            "def f(token):\n"
            "    get(f'/api/{token}/me')\n"
            "    logger.info('t %s', token)\n"
        ),
        # A resource-shaped name that is only logged, never a path segment.
        ("def f(report_token):\n    logger.info('report %s', report_token)\n"),
        # Query-string position is not a path segment.
        (
            "def f(report_token):\n"
            "    get(f'/api/reports?token=/{report_token}')\n"
            "    logger.info('report %s', report_token)\n"
        ),
        # URL authority (userinfo) is not a path segment.
        (
            "def f(repo_token):\n"
            "    clone(f'https://{repo_token}@github.com/org/repo')\n"
            "    logger.info('cloning with %s', repo_token)\n"
        ),
        (
            "def f(repo_token):\n"
            "    clone(f'https://x/{repo_token}:x@host/')\n"
            "    logger.info('cloning with %s', repo_token)\n"
        ),
        # The path use must be in the SAME function as the log call.
        (
            "def build(report_token):\n"
            "    return f'/reports/{report_token}'\n"
            "def log_it(report_token):\n"
            "    logger.info('report %s', report_token)\n"
        ),
        # A nested function's path use does not exempt the outer log call.
        (
            "def outer(report_token):\n"
            "    def inner():\n"
            "        return f'/reports/{report_token}'\n"
            "    logger.info('report %s', report_token)\n"
        ),
        # Keyword form with a bare `token=` key still fires.
        (
            "def run(report_token):\n"
            "    get(f'/api/reports/{report_token}/queries')\n"
            "    logger.info('report', token=report_token)\n"
        ),
        # Secrets that ride in a URL path carry an auth word: still fire.
        (
            "def post(secret_token):\n"
            "    send(f'/services/T1/B2/{secret_token}')\n"
            "    logger.info('posting with %s', secret_token)\n"
        ),
        (
            "def post(bot_token):\n"
            "    send(f'/bot/{bot_token}/sendMessage')\n"
            "    logger.info('posting with %s', bot_token)\n"
        ),
        (
            "def post(hook_id, webhook_token):\n"
            "    send(f'/webhooks/{hook_id}/{webhook_token}')\n"
            "    logger.info('posting with %s', webhook_token)\n"
        ),
        (
            "def resume(session_token):\n"
            "    get(f'/sessions/{session_token}')\n"
            "    logger.info('resuming %s', session_token)\n"
        ),
        # Query-parameter use of a resource-shaped name is not a path segment.
        (
            "def f(report_token):\n"
            "    get(f'/api/reports?report_token={report_token}')\n"
            "    logger.info('report %s', report_token)\n"
        ),
        # Query/fragment context is the whole f-string, not the previous Constant.
        (
            "def f(prefix, private_token):\n"
            "    get(f'/api?prefix={prefix}/{private_token}')\n"
            "    logger.info('t %s', private_token)\n"
        ),
        (
            "def f(foo, report_token):\n"
            "    get(f'/search?q={foo}&path=/{report_token}')\n"
            "    logger.info('report %s', report_token)\n"
        ),
        (
            "def f(report_token):\n"
            "    get(f'/page#/reports/{report_token}')\n"
            "    logger.info('report %s', report_token)\n"
        ),
        # Header and body uses are not path segments either.
        (
            "def f(report_token):\n"
            "    get('/api/reports', headers={'X-Report-Token': report_token})\n"
            "    logger.info('report %s', report_token)\n"
        ),
        (
            "def f(report_token):\n"
            "    post('/api/reports', json={'report_token': report_token})\n"
            "    logger.info('report %s', report_token)\n"
        ),
    ],
)
def test_l010_still_fires_outside_the_resource_token_exemption(body: str) -> None:
    assert "L010" in _ids(_L010_PREAMBLE + body)


# ── L004 / E005 / L009 pre-raise interaction ────────────────────────────────
#
# A warning/error log inside an except, within three statements of a raise,
# is reported by L004, E005 and L009 at once.  The prose prescribes L009's
# resolution (delete, sanitized DEBUG through locals, or bare raise) instead
# of enrichment, and claims that one edit clears all three.  These tests pin
# that claim against the checkers, so the prescription cannot drift from them.

_PRE_RAISE_PREAMBLE = (
    "import logging\n"
    "from application_sdk.errors import safe_traceback, sanitize_cause_repr\n"
    "logger = logging.getLogger(__name__)\n\n"
)

_PRE_RAISE_RULES = {"L004", "L006", "L008", "L009", "E004", "E005"}


def _pre_raise_ids(src: str) -> set[str]:
    from conformance.suite.checks.error_handling import scan_text as scan_e

    text = _PRE_RAISE_PREAMBLE + src
    found = {
        f.rule_id
        for f in [*scan_text(text, "x.py"), *scan_e(text, "x.py")]
        if not f.suppressed
    }
    return found & _PRE_RAISE_RULES


def test_pre_raise_log_is_reported_by_l004_e005_and_l009() -> None:
    src = (
        "def f():\n"
        "    try:\n"
        "        connect()\n"
        "    except ConnectionError as exc:\n"
        "        logger.error('connect failed: %s', exc)\n"
        "        raise\n"
    )
    assert _pre_raise_ids(src) == {"L004", "E005", "L009"}


def test_enriching_a_pre_raise_log_leaves_l009_standing() -> None:
    """The churn: the block-tier enrichment clears L004/E005 but not L009."""
    src = (
        "def f():\n"
        "    try:\n"
        "        connect()\n"
        "    except ConnectionError as exc:\n"
        "        logger.error('connect failed: %s\\n%s', sanitize_cause_repr(exc),"
        " safe_traceback(exc))\n"
        "        raise\n"
    )
    assert _pre_raise_ids(src) == {"L009"}


@pytest.mark.parametrize(
    "handler",
    [
        # (C) bare re-raise
        "    except Exception:\n        raise\n",
        # (D) sanitized DEBUG through locals, then bare raise
        (
            "    except ConnectionError as exc:\n"
            "        cause = sanitize_cause_repr(exc)\n"
            "        trace = safe_traceback(exc)\n"
            "        logger.debug('connect failed: %s\\n%s', cause, trace)\n"
            "        raise\n"
        ),
        # (E) sanitized DEBUG, then a classified raise
        (
            "    except ConnectionError as exc:\n"
            "        cause = sanitize_cause_repr(exc)\n"
            "        trace = safe_traceback(exc)\n"
            "        logger.debug('connect failed: %s\\n%s', cause, trace)\n"
            "        raise classify(exc, 'connect')\n"
        ),
        # Deleted: no log line at all before the raise
        "    except ConnectionError as exc:\n        raise classify(exc, 'connect')\n",
    ],
    ids=["bare-raise", "sanitized-debug", "sanitized-debug-classified", "deleted"],
)
def test_l009_resolution_clears_l004_e005_and_l009_together(handler: str) -> None:
    src = "def f():\n    try:\n        connect()\n" + handler
    assert _pre_raise_ids(src) == set()
