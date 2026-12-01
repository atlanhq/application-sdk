"""No Python module under ``tests/unit`` is over 1,500 lines.

``docs/agents/testing.md`` sets the limit. Before this guard it held for
nothing: 19 modules were over it, and new tests kept landing in the largest
ones (FND-4679, FND-5242). When a module grows past the limit, split it by the
area it covers and move shared handlers and factories into a support module
beside it, as ``tests/unit/handler/test_service_*.py`` share
``_service_support.py``.

Every ``.py`` file counts, not only ``test_*.py``: a support module or a
``conftest.py`` that absorbs a split is held to the same limit.
"""

from __future__ import annotations

from pathlib import Path

_UNIT = Path(__file__).resolve().parent
_MAX_LINES = 1500


def _line_count(path: Path) -> int:
    with path.open("rb") as fh:
        return sum(1 for _ in fh)


def test_no_unit_test_module_exceeds_the_line_limit() -> None:
    oversized = sorted(
        (path.relative_to(_UNIT).as_posix(), lines)
        for path in _UNIT.rglob("*.py")
        if "__pycache__" not in path.parts and (lines := _line_count(path)) > _MAX_LINES
    )
    assert not oversized, (
        f"tests/unit modules over {_MAX_LINES} lines: {oversized}. Split each "
        "by the area it covers, with shared helpers in a support module "
        "beside it (docs/agents/testing.md)."
    )
