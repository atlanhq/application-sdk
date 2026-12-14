"""Meta-tests for the P-series lineage-capability-sheet check (P074, P075, P076).

P074 fires when an app builds lineage entities (or ships a miner/lineage manifest) and has
no ``lineage-capabilities.yaml``; P075 when the sheet fails schema v0; P076 when its
``source_hash`` no longer matches the files in ``watched_paths``.  Signals are tested to
fire on construction and stay silent on imports, comparisons and reads.
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from conformance.suite.checks.lineage_capability import SERIES, scan_path
from conformance.suite.checks.lineage_capability._sheet import (
    SHEET_NAME,
    compute_source_hash,
)
from conformance.suite.checks.lineage_capability._signals import find_lineage_signals

_FACT = {"by": "script", "cite": "repo@abc1234 app/lineage/x.py:1-9"}


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _sheet(root: Path, **overrides: object) -> dict:
    """A valid sheet watching ``app/lineage/**``, hash computed from *root* now."""
    digest, _ = compute_source_hash(root, ["app/lineage/**"])
    sheet: dict = {
        "schema": "lineage-capabilities/v0",
        "app": "x-app",
        "commit": "abc1234",
        "source_hash": digest,
        "watched_paths": ["app/lineage/**"],
        "raw_material": [
            {"kind": "native", "what": "w", "needs": [dict(_FACT)], **_FACT}
        ],
        "points_to": {"snowflake": {"level": "column", **_FACT}},
        "within_system": [{"from": ["A"], "to": ["B"], **_FACT}],
    }
    sheet.update(overrides)
    return sheet


def _write_sheet(root: Path, sheet: dict) -> None:
    _write(root, SHEET_NAME, yaml.safe_dump(sheet))


def _ids(root: Path) -> list[str]:
    return [f.rule_id for f in scan_path(root / SHEET_NAME, root)]


def _repo(tmp_path: Path, src: str = "x = 1\n") -> Path:
    _write(tmp_path, "app/lineage/build.py", src)
    return tmp_path


def test_series_letter() -> None:
    assert SERIES == "P"


# ── signals ──────────────────────────────────────────────────────────────────


def test_signal_process_constructor_and_creator(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "app/a.py",
        "p = Process(name='x')\nq = pyatlan.ColumnProcess.creator(a=1)\n",
    )
    details = [s.detail for s in find_lineage_signals(tmp_path)]
    assert details == ["Process(...)", "ColumnProcess.creator(...)"]


def test_signal_type_name_dict_and_keyword(tmp_path: Path) -> None:
    _write(
        tmp_path, "app/a.py", "e = {'typeName': 'BIProcess'}\nf(type_name='Process')\n"
    )
    assert len(find_lineage_signals(tmp_path)) == 2


def test_signal_ars_identity_key_keyword_and_store(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "app/a.py",
        "d = {'arsIdentity': {}}\nf(ars_identity=1)\nd['arsIdentity'] = 2\nobj.arsIdentity = 3\n",
    )
    assert len(find_lineage_signals(tmp_path)) == 4


def test_no_signal_on_import_compare_read_or_docstring(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "app/a.py",
        '"""Builds a Process and sets arsIdentity."""\n'
        "from pyatlan.model.assets import Process\n"
        "def f(e):\n"
        "    if e.type_name == 'Process':\n"
        "        return e.get('arsIdentity') or e['arsIdentity']\n",
    )
    assert find_lineage_signals(tmp_path) == []


def test_no_signal_on_os_process_constructors(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "app/a.py",
        "import psutil\nimport multiprocessing as mp\n"
        "from multiprocessing import Process\n"
        "a = psutil.Process(1)\nb = mp.Process(target=f)\nc = Process(target=f)\n",
    )
    assert find_lineage_signals(tmp_path) == []


def test_no_signal_in_tests_dir(tmp_path: Path) -> None:
    _write(tmp_path, "tests/test_a.py", "p = Process()\n")
    assert find_lineage_signals(tmp_path) == []


def test_manifest_miner_workflow_is_a_signal(tmp_path: Path) -> None:
    manifest = {
        "dag": {
            "extract": {"app_name": "x-miner", "inputs": {"workflow_type": "x:miner"}}
        }
    }
    _write(tmp_path, "app/generated/miner/manifest.json", json.dumps(manifest))
    (signal,) = find_lineage_signals(tmp_path)
    assert signal.kind == "manifest" and "x-miner" in signal.detail


def test_manifest_crawler_is_not_a_signal(tmp_path: Path) -> None:
    manifest = {
        "dag": {
            "extract": {
                "app_name": "x-crawler",
                "inputs": {"workflow_type": "x:extract"},
            }
        }
    }
    _write(tmp_path, "app/generated/crawler/manifest.json", json.dumps(manifest))
    assert find_lineage_signals(tmp_path) == []


# ── P074 ─────────────────────────────────────────────────────────────────────


def test_p074_fires_when_signal_and_no_sheet(tmp_path: Path) -> None:
    _repo(tmp_path, "p = Process()\n")
    (f,) = scan_path(tmp_path / SHEET_NAME, tmp_path)
    assert f.rule_id == "P074" and "app/lineage/build.py:1" in f.message


def test_p074_silent_without_signal(tmp_path: Path) -> None:
    _repo(tmp_path)
    assert _ids(tmp_path) == []


def test_p074_silent_when_sheet_exists(tmp_path: Path) -> None:
    _repo(tmp_path, "p = Process()\n")
    _write_sheet(tmp_path, _sheet(tmp_path))
    assert _ids(tmp_path) == []


# ── P075 ─────────────────────────────────────────────────────────────────────


def test_p075_not_yaml(tmp_path: Path) -> None:
    _repo(tmp_path)
    _write(tmp_path, SHEET_NAME, "a: [unclosed\n")
    assert _ids(tmp_path) == ["P075"]


def test_p075_missing_required_keys(tmp_path: Path) -> None:
    _repo(tmp_path)
    _write(tmp_path, SHEET_NAME, "schema: lineage-capabilities/v0\napp: x\n")
    fs = scan_path(tmp_path / SHEET_NAME, tmp_path)
    missing = {f.discriminator for f in fs}
    assert {
        "missing required key `commit`",
        "missing required key `points_to`",
    } <= missing
    assert {f.rule_id for f in fs} == {"P075"}


def test_p075_wrong_schema_id(tmp_path: Path) -> None:
    _repo(tmp_path)
    _write_sheet(tmp_path, _sheet(tmp_path, schema="lineage-capabilities/v9"))
    assert _ids(tmp_path) == ["P075"]


def test_p075_fact_without_by_or_cite(tmp_path: Path) -> None:
    _repo(tmp_path)
    bad = _sheet(
        tmp_path,
        points_to={
            "snowflake": {"level": "column"},
            "odbc": {"supported": False, "by": "guess", "cite": "c"},
        },
    )
    _write_sheet(tmp_path, bad)
    problems = {f.discriminator for f in scan_path(tmp_path / SHEET_NAME, tmp_path)}
    assert "`points_to.snowflake.by` must be `script` or `ai`, got None" in problems
    assert "`points_to.snowflake.cite` is required" in problems
    assert "`points_to.odbc.by` must be `script` or `ai`, got 'guess'" in problems


def test_p075_nested_need_without_cite(tmp_path: Path) -> None:
    _repo(tmp_path)
    rm = [{"kind": "native", "needs": [{"text": "t", "by": "ai"}], **_FACT}]
    _write_sheet(tmp_path, _sheet(tmp_path, raw_material=rm))
    (f,) = scan_path(tmp_path / SHEET_NAME, tmp_path)
    assert f.discriminator == "`raw_material[0].needs[0].cite` is required"


def test_p075_watched_paths_matching_nothing(tmp_path: Path) -> None:
    _repo(tmp_path)
    _write_sheet(tmp_path, _sheet(tmp_path, watched_paths=["nope/**"]))
    (f,) = scan_path(tmp_path / SHEET_NAME, tmp_path)
    assert f.rule_id == "P075" and f.discriminator == "watched_paths-empty"


# ── P076 + hash ──────────────────────────────────────────────────────────────


def test_p076_silent_when_hash_matches(tmp_path: Path) -> None:
    _repo(tmp_path)
    _write_sheet(tmp_path, _sheet(tmp_path))
    assert _ids(tmp_path) == []


def test_p076_accepts_sha256_prefix(tmp_path: Path) -> None:
    _repo(tmp_path)
    digest, _ = compute_source_hash(tmp_path, ["app/lineage/**"])
    _write_sheet(tmp_path, _sheet(tmp_path, source_hash=f"sha256:{digest}"))
    assert _ids(tmp_path) == []


def test_p076_fires_after_a_watched_file_changes(tmp_path: Path) -> None:
    _repo(tmp_path)
    _write_sheet(tmp_path, _sheet(tmp_path))
    _write(tmp_path, "app/lineage/build.py", "x = 2\n")
    (f,) = scan_path(tmp_path / SHEET_NAME, tmp_path)
    assert f.rule_id == "P076" and "Regenerate" in f.message


def test_p076_fires_after_a_watched_file_is_added(tmp_path: Path) -> None:
    _repo(tmp_path)
    _write_sheet(tmp_path, _sheet(tmp_path))
    _write(tmp_path, "app/lineage/new.py", "y = 1\n")
    assert _ids(tmp_path) == ["P076"]


def test_p076_silent_when_an_unwatched_file_changes(tmp_path: Path) -> None:
    _repo(tmp_path)
    _write(tmp_path, "app/other.py", "a = 1\n")
    _write_sheet(tmp_path, _sheet(tmp_path))
    _write(tmp_path, "app/other.py", "a = 2\n")
    assert _ids(tmp_path) == []


def test_p076_fires_when_source_hash_is_absent(tmp_path: Path) -> None:
    _repo(tmp_path)
    sheet = _sheet(tmp_path)
    del sheet["source_hash"]
    _write_sheet(tmp_path, sheet)
    (f,) = scan_path(tmp_path / SHEET_NAME, tmp_path)
    assert f.rule_id == "P076" and "no `source_hash`" in f.message


def test_hash_is_deterministic_and_path_sensitive(tmp_path: Path) -> None:
    _write(tmp_path, "app/lineage/a.py", "1\n")
    _write(tmp_path, "app/lineage/b.py", "2\n")
    h1, n = compute_source_hash(tmp_path, ["app/lineage/**"])
    assert n == 2 and h1 == compute_source_hash(tmp_path, ["app/lineage/*.py"])[0]
    (tmp_path / "app/lineage/a.py").rename(tmp_path / "app/lineage/c.py")
    assert compute_source_hash(tmp_path, ["app/lineage/**"])[0] != h1


def test_hash_skips_the_sheet_pycache_and_venv(tmp_path: Path) -> None:
    _write(tmp_path, "app/lineage/a.py", "1\n")
    h1, _ = compute_source_hash(tmp_path, ["**/*.py", "**/*.yaml"])
    _write(tmp_path, SHEET_NAME, "changed: 1\n")
    _write(tmp_path, "app/lineage/__pycache__/a.py", "junk\n")
    _write(tmp_path, ".venv/lib/a.py", "junk\n")
    assert compute_source_hash(tmp_path, ["**/*.py", "**/*.yaml"])[0] == h1
