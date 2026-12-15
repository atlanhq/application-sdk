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
