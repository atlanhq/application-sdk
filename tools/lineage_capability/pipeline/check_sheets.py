"""Lab: run agent A's real conformance validators (P075 invalid, P076 stale) over the generated sheets.
Usage (from sdk-conformance root): uv run --frozen --package atlan-application-sdk-conformance \
    python <lab>/pipeline/check_sheets.py [app=repo_path ...]"""
import pathlib
import sys

import yaml
from conformance.suite.checks.lineage_capability._sheet import compute_source_hash, validate_sheet

LAB = pathlib.Path(__file__).resolve().parent.parent
pairs = [a.split("=", 1) for a in sys.argv[1:]] or [
    (a, str(LAB / "src" / a)) for a in ["powerbi", "tableau", "databricks", "snowflake", "fivetran", "dbt"]
]
for app, repo in pairs:
    sheet_file = LAB / "sheets" / f"{app}.yaml"
    sheet = yaml.safe_load(sheet_file.read_text())
    problems = validate_sheet(sheet)
    wp = sheet.get("watched_paths") or []
    stale = "n/a (no watched_paths)"
    if wp:
        h, n = compute_source_hash(pathlib.Path(repo), wp)
        stale = f"fresh ({n} files)" if h == sheet.get("source_hash") else f"STALE: sheet {str(sheet.get('source_hash'))[:12]} vs code {h[:12]} ({n} files)"
    print(f"{app:11} P075 problems={len(problems):3}  P076 {stale}")
    for p in problems[:4]:
        print(f"{'':13}- {p}")
