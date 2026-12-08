#!/usr/bin/env python3
"""Merge <app>.script.yaml (verbatim) + <app>.ai.yaml -> <app>.yaml, then print fact counts.
fact = any mapping carrying a `by:` key. Usage: merge_wh.py <app> [sheets-dir]"""
import os
import sys

import yaml

app = sys.argv[1]
sd = os.path.abspath(sys.argv[2]) if len(sys.argv) > 2 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sheets")
script = yaml.safe_load(open(os.path.join(sd, f"{app}.script.yaml")))
ai = yaml.safe_load(open(os.path.join(sd, f"{app}.ai.yaml")))
out = {"schema": "lineage-capabilities/v0", "app": script["app"], "commit": script["commit"],
       "source_hash": script["source_hash"], "watched_paths": script["watched_paths"]}
for k in ("raw_material", "within_system", "points_to"):
    out[k] = ai[k]
out["linked_from"] = []
out["switches"] = script["switches"]
out["switch_notes"] = ai["switch_notes"]
out["catalogued_not_in_lineage"] = ai["catalogued_not_in_lineage"]
out["unknowns"] = ai["unknowns"]
for k in script:
    if k not in out and k not in ("schema", "app", "commit", "source_hash", "watched_paths", "watched_files_hashed"):
        out[k] = script[k]
with open(os.path.join(sd, f"{app}.yaml"), "w") as f:
    yaml.safe_dump(out, f, sort_keys=False, default_flow_style=False, width=200, allow_unicode=True)


def count(x, c):
    if isinstance(x, dict):
        if "by" in x:
            c[x["by"]] = c.get(x["by"], 0) + 1
        for v in x.values():
            count(v, c)
    elif isinstance(x, list):
        for v in x:
            count(v, c)


c = {}
count(out, c)
cs = {}
for sec in ("workflows", "switches", "ui_props_literal_in_lineage_node", "lineage_sql", "system_tables_in_python_strings",
            "uc_type_to_atlas_type", "definition_bearing_templates", "points_to_scan"):
    if sec in out:
        cc = {}
        count(out[sec], cc)
        cs[sec] = cc
print(app, c, "script frac=%.2f" % (c.get("script", 0) / max(1, sum(c.values()))), "unknown_strings", len(out["unknowns"]))
print({k: v for k, v in cs.items()})
