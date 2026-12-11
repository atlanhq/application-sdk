"""What the coverage step tests share: a spec, and records to build a run from."""

from __future__ import annotations

import json
from pathlib import Path

from application_sdk.observability.lineage import (
    AssetRule,
    CoverageSpec,
    FieldRule,
    ReasonRegistry,
)
from application_sdk.observability.lineage.run import ASSETS_FILE

CONN = "default/bi/1"
REGISTRY = ReasonRegistry()
SPEC = CoverageSpec(
    app_name="bi",
    assets=(
        AssetRule("BiDataset", keep_attributes=("kind", "absent")),
        AssetRule("BiReport"),
        AssetRule("BiBook"),
    ),
    fields=(
        FieldRule("BiField"),
        FieldRule("BiMeasure", parent_attributes=("report",)),
    ),
    sql_connectors=frozenset({"snowflake"}),
    generic_connectors=frozenset({"odbc"}),
)


def entity(type_name: str, name: str, **attributes) -> dict:
    return {
        "typeName": type_name,
        "attributes": {"qualifiedName": f"{CONN}/{name}", "name": name, **attributes},
    }


def ref(connector: str = "snowflake", table: str = "T", schema: str = "S") -> dict:
    return {
        "typeName": "Table",
        "attributes": {
            "arsIdentity": {
                "components": {
                    "connectorType": connector,
                    "databaseName": "DB",
                    "schemaName": schema,
                    "name": table,
                },
                "matchTypeNames": ["Table"],
                "noMatchAction": "drop",
            }
        },
        "uniqueAttributes": {"qualifiedName": f"{CONN}/unknown/{table}"},
    }


def link(name: str) -> dict:
    return {"typeName": "X", "uniqueAttributes": {"qualifiedName": f"{CONN}/{name}"}}


def process(name: str, output: str, inputs: list, column: bool = False) -> dict:
    return {
        "typeName": "ColumnProcess" if column else "Process",
        "attributes": {
            "qualifiedName": f"{CONN}/{name}",
            "inputs": inputs,
            "outputs": [link(output)],
        },
    }


def write(path: Path, records: list) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    return str(path)


def rows(out: Path) -> dict[str, dict]:
    lines = (out / ASSETS_FILE).read_text().splitlines()
    return {json.loads(x)["name"]: json.loads(x) for x in lines}
