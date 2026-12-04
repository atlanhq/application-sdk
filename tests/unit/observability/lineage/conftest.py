"""Fixtures the coverage step tests share."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.observability.lineage._step_support import (
    entity,
    link,
    process,
    ref,
    write,
)


@pytest.fixture
def run_files(tmp_path: Path) -> list[str]:
    assets = [
        entity("BiDataset", "pending", kind="extract"),
        entity("BiDataset", "internal", book=link("book")),
        entity("BiBook", "book"),
        entity("BiBook", "empty-book"),
        entity("BiDataset", "nothing"),
        entity("BiDataset", "why"),
        entity("BiDataset", "generic"),
        entity("BiDataset", "file"),
        entity("BiDataset", "system"),
        entity("BiDataset", "fallback"),
        entity("BiDataset", "sparse"),
        entity("BiReport", "report", dataset={"uniqueAttributes": {}}),
        entity("BiReport", "linked"),
        entity("BiFolder", "ignored"),
        entity("BiField", "pending/f1"),
        entity("BiField", "pending/f2"),
        entity("BiField", "pending/f3"),
        entity("BiMeasure", "m1", report=link("linked")),
    ]
    relationships = [entity("BiReport", "linked", dataset=link("pending"))]
    processes = [
        process("p1", "pending", [ref(table="A"), ref(table="B")]),
        process("p2", "internal", [link("pending")]),
        process("p3", "generic", [ref("odbc")]),
        process("p4", "file", [ref("excel")]),
        process("p5", "system", [ref(schema="information_schema")]),
        process("p6", "fallback", [ref(table="FALLBACK")]),
        process("p7", "sparse", [ref(table="C")]),
        process("c1", "pending/f1", [ref(table="A")], column=True),
        process("c2", "pending/f2", [link("x")], column=True),
        process("c3", "m1", [link("pending/f1")], column=True),
        process("p9", "ignored", [ref()]),
    ]
    files = [
        write(tmp_path / "t" / "assets" / "result-0.json", assets),
        write(tmp_path / "t" / "rel" / "result-0.json", relationships),
        write(tmp_path / "t" / "resolvable" / "processes-0.json", processes),
    ]
    return files
