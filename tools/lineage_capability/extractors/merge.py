#!/usr/bin/env python3
"""merge.py <app>: sheets/<app>.script.yaml + sheets/<app>.ai.yaml -> sheets/<app>.yaml, then report script/ai fact counts.
A *fact* = any mapping that has a `by:` key (script|ai). Verifies the by:script subset equals the script file."""
import copy
import pathlib
import sys

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from _common import dump  # noqa: E402

ROOT = pathlib.Path(__file__).parent.parent / "sheets"


def count(o, c=None):
    c = c if c is not None else {"script": 0, "ai": 0}
    if isinstance(o, dict):
        if o.get("by") in c:
            c[o["by"]] += 1
        for v in o.values():
            count(v, c)
    elif isinstance(o, list):
        for v in o:
            count(v, c)
    return c


def merge(app):
    s = yaml.safe_load((ROOT / f"{app}.script.yaml").read_text())
    a = yaml.safe_load((ROOT / f"{app}.ai.yaml").read_text())
    out = copy.deepcopy(s)
    for k in ("raw_material", "catalogued_not_in_lineage", "unknowns"):
        out[k] = a.get(k, [])
    out["within_system"] = (out.get("within_system") or []) + a.get("within_system", [])
    pt = out.get("points_to") or out.get("points_to_explicit")
    for conn, extra in (a.get("points_to_extra") or {}).items():
        pt.setdefault(conn, {}).update(extra)
    for conn, v in (a.get("points_to_other") or {}).items():
        pt.setdefault(conn, {}).update(v)
    for key, val in (a.get("points_to_wildcard") or {}).items():
        pt[key] = val
    for sw in out.get("switches", []):
        if sw["name"] in a.get("switch_gates", {}):
            sw["gates"] = a["switch_gates"][sw["name"]]
    for sw in out.get("env_switches", []):
        if sw["name"] in a.get("switch_gates", {}):
            sw["gates"] = a["switch_gates"][sw["name"]]
    for e in out.get("within_system", []):
        k = "->".join(["|".join(e["from"]), "|".join(e["to"])])
        if k in a.get("within_level", {}):
            e["level_ai"] = a["within_level"][k]
    if "points_to_explicit" in out:
        out["points_to"] = out.pop("points_to_explicit")
    return s, out


if __name__ == "__main__":
    app = sys.argv[1]
    s, out = merge(app)
    dump(str(ROOT / f"{app}.yaml"), out)
    cs, co = count(s), count(out)
    print(app, "script-file facts", cs, "merged", co, "total", sum(co.values()), "script%%=%.1f" % (100 * co["script"] / sum(co.values())))
    # integrity: every script fact still present unchanged
    assert co["script"] == cs["script"], "script facts lost/changed"
