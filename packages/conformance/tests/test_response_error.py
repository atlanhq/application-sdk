"""Tests for E024 ResponseErrorIgnored and P076 FetchFailuresNotWired."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conformance.suite.checks import fetch_failure_wiring
from conformance.suite.checks.error_handling import scan_text


def _e024(src: str) -> list[int | None]:
    return [f.line for f in scan_text(src, "app/x.py") if f.rule_id == "E024"]


# ── E024 fires ────────────────────────────────────────────────────────────────

_SKIPPED_ROW = """\
def build(rows):
    out = []
    for row in rows:
        query = row.get("query", {})
        if "error" in query:
            continue
        out.append(query.get("sql"))
    return out
"""

_LOGGED_ERRORS = """\
def fetch(response, sink):
    body = response.json()
    errors = body.get("errors")
    if errors:
        logger.warning("GraphQL errors: %s", errors)
    for node in body["data"]["nodes"]:
        sink.add(node)
"""

_COUNTED = """\
def parse(datasets, writer):
    failed = 0
    for dataset in datasets:
        schema_error = dataset.get("schemaRetrievalError")
        if schema_error:
            failed += 1
            logger.warning("no schema: %s", schema_error)
        writer.write(dataset["tables"])
    return failed
"""


@pytest.mark.parametrize(
    ("src", "line"),
    [
        (_SKIPPED_ROW, 5),
        (_LOGGED_ERRORS, 4),
        (_COUNTED, 5),
        (_LOGGED_ERRORS.replace("if errors:", "if errors is not None:"), 4),
        (_LOGGED_ERRORS.replace('get("errors")', 'get("errors") or []'), 4),
        (_LOGGED_ERRORS.replace('"errors"', '"unreachable"'), 4),
        (_SKIPPED_ROW.replace('"error" in query', 'not row or query.get("error")'), 5),
        (_SKIPPED_ROW.replace('"error" in query', 'query["error"]'), 5),
        (_SKIPPED_ROW.replace('"error" in query', 'e := query.get("error")'), 5),
    ],
)
def test_e024_fires_when_an_error_in_the_body_is_only_noted(
    src: str, line: int
) -> None:
    assert _e024(src) == [line]


# ── E024 stays quiet ──────────────────────────────────────────────────────────

_THEN = '        logger.warning("GraphQL errors: %s", errors)\n'


@pytest.mark.parametrize(
    "src",
    [
        _LOGGED_ERRORS.replace(_THEN, _THEN + "        raise SourceError(errors)\n"),
        _LOGGED_ERRORS.replace(
            _THEN,
            _THEN + "        record_fetch_failure(reason, scope=scope)\n",
        ),
        _LOGGED_ERRORS + "    return errors\n",
        _LOGGED_ERRORS + "    failures.extend(errors)\n",
        _LOGGED_ERRORS + "    if errors:\n        raise SourceError()\n",
        _SKIPPED_ROW.replace(
            "        out.append(",
            '        e = query.get("error")\n        yield e\n        out.append(',
        ),
        _COUNTED.replace("    return failed", "    if failed:\n        raise Bad()"),
    ],
    ids=[
        "raise",
        "record",
        "return",
        "store",
        "raise-later",
        "alias-of-direct-test",
        "count-raises",
    ],
)
def test_e024_is_quiet_when_the_function_acts_on_the_error(src: str) -> None:
    assert _e024(src) == []


@pytest.mark.parametrize(
    "loop", ["for attempt in range(3):", "while True:"], ids=["range", "while"]
)
def test_e024_is_quiet_on_a_retry(loop: str) -> None:
    src = f"""\
def fetch(client):
    {loop}
        body = client.post().json()
        if body.get("errors"):
            logger.warning("retrying")
            continue
        return body["data"]
"""
    assert _e024(src) == []


def test_e024_is_quiet_on_a_text_search() -> None:
    src = """\
def scan(lines):
    for line in lines:
        if "error" in line:
            continue
        print(line)
"""
    assert _e024(src) == []


def test_e024_is_quiet_when_the_error_builds_a_message() -> None:
    src = """\
def check(response):
    message = "failed"
    data = response.json()
    if "error" in data:
        message += data["error"]["message"]
    return message
"""
    assert _e024(src) == []


def test_e024_is_quiet_on_a_name_with_another_source() -> None:
    src = """\
def run(body, strict):
    errors = body.get("errors")
    errors = validate(body)
    if errors:
        logger.warning("invalid")
"""
    assert _e024(src) == []


def test_e024_suppression() -> None:
    src = _SKIPPED_ROW.replace(
        "in query:", "in query:  # conformance: ignore[E024] recorded by the extract"
    )
    (finding,) = [f for f in scan_text(src, "app/x.py") if f.rule_id == "E024"]
    assert finding.suppressed


# ── P076 ──────────────────────────────────────────────────────────────────────

_RECORD = "def f():\n    record_fetch_failure(reason, scope=scope)\n"
_WIRED = {
    "fetch_failures_path": "$.extract.outputs.fetch_failures_path",
    "fetch_failure_count": "$.extract.outputs.fetch_failure_count",
}


def _p076(tmp_path: Path, source: str, *publishes: dict[str, str]) -> list[str]:
    generated = tmp_path / "app" / "generated"
    generated.mkdir(parents=True)
    dag: dict[str, object] = {"extract": {"app_name": "x", "inputs": {"args": {}}}}
    for number, args in enumerate(publishes):
        dag[f"publish{number}"] = {"app_name": "publish", "inputs": {"args": args}}
    (generated / "manifest.json").write_text(json.dumps({"dag": dag}), encoding="utf-8")
    module = tmp_path / "app" / "x.py"
    module.write_text(source, encoding="utf-8")
    return [
        f"{f.file}:{f.line}:{f.suppressed}"
        for f in fetch_failure_wiring.scan_all([module], tmp_path)
    ]


@pytest.mark.parametrize("missing", sorted(_WIRED))
def test_p076_fires_when_an_arg_is_missing(tmp_path: Path, missing: str) -> None:
    args = {key: value for key, value in _WIRED.items() if key != missing}
    assert _p076(tmp_path, _RECORD, args) == ["app/x.py:2:False"]


@pytest.mark.parametrize("arg", sorted(_WIRED))
@pytest.mark.parametrize(
    "value",
    [
        "$.other.outputs.{arg}",  # no such node
        "$.extract.outputs.transformed_data_prefix",
        "{arg}",
    ],
)
def test_p076_fires_when_an_arg_reads_something_else(
    tmp_path: Path, arg: str, value: str
) -> None:
    args = {**_WIRED, arg: value.format(arg=arg)}
    assert _p076(tmp_path, _RECORD, args) == ["app/x.py:2:False"]


def test_p076_suppression(tmp_path: Path) -> None:
    source = _RECORD.replace(
        "scope)\n", "scope)  # conformance: ignore[P076] wired outside the contract\n"
    )
    assert _p076(tmp_path, source, {}) == ["app/x.py:2:True"]


@pytest.mark.parametrize(
    ("source", "publishes"),
    [
        (_RECORD, [_WIRED]),
        (_RECORD, [_WIRED, {}]),
        (_RECORD, []),
        (_RECORD.replace(", scope=scope", ""), [{}]),
        (_RECORD.replace("scope=scope", "scope=None"), [{}]),
        ("def f():\n    return 1\n", [{}]),
    ],
    ids=["wired", "lineage-unwired", "no-publish", "unscoped", "none", "no-record"],
)
def test_p076_is_quiet(
    tmp_path: Path, source: str, publishes: list[dict[str, str]]
) -> None:
    assert _p076(tmp_path, source, *publishes) == []
