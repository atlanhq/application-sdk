"""Lab: join sheets into pair answers for a stack. Edge A -> B exists when B's sheet lists A in points_to
(the downstream app builds the cross-system edge). Within-system = the app's own within_system list.
Usage: python3 join.py snowflake databricks powerbi tableau"""
import pathlib
import sys

import yaml

LAB = pathlib.Path(__file__).resolve().parent.parent
stack = sys.argv[1:]
sheets = {}
for a in stack:
    p = LAB / "sheets" / f"{a}.yaml"
    sheets[a] = yaml.safe_load(p.read_text()) if p.exists() else None


def val(x):
    return x.get("value") if isinstance(x, dict) and "value" in x else x


print(f"{'step':28} {'answer':10} how / needs")
for b in stack:
    s = sheets[b]
    if s is None:
        print(f"{b + ' (no sheet)':28} {'?':10} no capability sheet → unknown")
        continue
    ws = s.get("within_system") or []
    print(f"{b + ' ⟲':28} {'yes' if ws else 'none':10} {len(ws)} within-system edge kinds")
    pt = s.get("points_to") or {}
    for a in stack:
        if a == b:
            continue
        e = pt.get(a) if isinstance(pt, dict) else None
        if e is None:
            continue
        sup = val(e.get("supported", True)) if isinstance(e, dict) else True
        via = val(e.get("via", "?")) if isinstance(e, dict) else "?"
        lv = val(e.get("levels_emitted") or e.get("level") or "?") if isinstance(e, dict) else "?"
        nc = val(e.get("needs_crawled")) if isinstance(e, dict) else None
        ans = "yes" if sup is not False else "no"
        print(f"{a + ' → ' + b:28} {ans:10} via {via}, level {lv}" + (f", needs {a} crawled first" if nc else ""))
