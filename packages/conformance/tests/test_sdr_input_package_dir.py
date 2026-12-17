"""P039 and a hyphenated bundle entrypoint's input package dir (FND-6454).

The contract toolkit writes a bundle entrypoint's ``_input.py`` to
``app/generated/<entrypoint_snake>/``, because a kebab-case directory is not a
Python package, and keeps ``manifest.json`` under the wire-name directory. P039
pairs a manifest with its own generated contract, so it has to look there.

Kept out of ``test_sdr.py``, which is at its size baseline.
"""

from __future__ import annotations

from pathlib import Path

from tests.test_sdr import (
    _INPUT_BARE_CLOSED,
    _INPUT_EXTRACTION_FAMILY,
    _MANIFEST_AGENT_TOPLEVEL,
    _SDR_ATLAN_YAML,
    _run,
    _write,
)

_CONNECTOR = "class C:\n    async def run(self):\n        await self.upload('o')\n"


def test_p039_reads_hyphenated_entrypoints_own_contract_only(tmp_path: Path) -> None:
    """P039 reads the contract in the snake_case dir beside the manifest's
    wire-name dir, and does not fall back to every ``_input.py`` in the app:
    the closed contract here belongs to another module, not to this manifest."""
    _write(
        tmp_path,
        {
            "atlan.yaml": _SDR_ATLAN_YAML,
            "app/generated/usage-stats/manifest.json": _MANIFEST_AGENT_TOPLEVEL,
            "app/generated/usage_stats/_input.py": _INPUT_EXTRACTION_FAMILY,
            "app/other/_input.py": _INPUT_BARE_CLOSED,
            "app/connector.py": _CONNECTOR,
        },
    )
    assert not any(f.rule_id == "P039" for f in _run(tmp_path))


def test_p039_fires_on_hyphenated_entrypoints_closed_contract(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "atlan.yaml": _SDR_ATLAN_YAML,
            "app/generated/usage-stats/manifest.json": _MANIFEST_AGENT_TOPLEVEL,
            "app/generated/usage_stats/_input.py": _INPUT_BARE_CLOSED,
            "app/connector.py": _CONNECTOR,
        },
    )
    p039 = [f for f in _run(tmp_path) if f.rule_id == "P039"]
    assert len(p039) == 1
    assert p039[0].file == "app/generated/usage_stats/_input.py"


def test_p039_inspects_the_snake_case_contract_when_both_layouts_exist(
    tmp_path: Path,
) -> None:
    """Part-way through regenerating, an app can carry a stale safe copy under
    the wire-name dir next to the closed contract that actually imports. Both
    are this manifest's own contract, so both are inspected."""
    _write(
        tmp_path,
        {
            "atlan.yaml": _SDR_ATLAN_YAML,
            "app/generated/usage-stats/manifest.json": _MANIFEST_AGENT_TOPLEVEL,
            "app/generated/usage-stats/_input.py": _INPUT_EXTRACTION_FAMILY,
            "app/generated/usage_stats/_input.py": _INPUT_BARE_CLOSED,
            "app/connector.py": _CONNECTOR,
        },
    )
    p039 = [f for f in _run(tmp_path) if f.rule_id == "P039"]
    assert [f.file for f in p039] == ["app/generated/usage_stats/_input.py"]


# ── Real toolkit output ──────────────────────────────────────────────────────

_EXAMPLE = (
    Path(__file__).resolve().parents[3]
    / "contract-toolkit"
    / "examples"
    / "hyphenated-entrypoint"
)


def _example_tree() -> dict[str, str]:
    """The toolkit's committed output for its hyphenated-entrypoint example."""
    return {
        p.relative_to(_EXAMPLE).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted((_EXAMPLE / "app" / "generated").rglob("*"))
        if p.is_file()
    }


def test_p039_on_real_toolkit_output_passes_then_fires_on_a_closed_contract(
    tmp_path: Path,
) -> None:
    """Start from what the toolkit really emits for a hyphenated entrypoint
    (its manifest carries ``{{agent-json}}``; its ``_input.py`` sits in the
    snake_case dir and extends ``ExtractionInput``), then close only the
    contract."""
    files = _example_tree()
    assert "app/generated/usage_stats/_input.py" in files
    assert "{{agent-json}}" in files["app/generated/usage-stats/manifest.json"]
    files["atlan.yaml"] = _SDR_ATLAN_YAML
    files["app/connector.py"] = _CONNECTOR

    _write(tmp_path, files)
    assert not any(f.rule_id == "P039" for f in _run(tmp_path))

    (tmp_path / "app/generated/usage_stats/_input.py").write_text(
        _INPUT_BARE_CLOSED, encoding="utf-8"
    )
    p039 = [f for f in _run(tmp_path) if f.rule_id == "P039"]
    assert [f.file for f in p039] == ["app/generated/usage_stats/_input.py"]
