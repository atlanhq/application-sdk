#!/usr/bin/env python3
"""checkcites.py <app> <repo>: print first/last line of every by:ai cite for eyeballing."""
import re, sys, yaml, pathlib
app, repo = sys.argv[1], pathlib.Path(sys.argv[2])
d = yaml.safe_load(open(pathlib.Path(__file__).parent.parent / "sheets" / f"{app}.yaml"))
seen = []
def walk(o):
    if isinstance(o, dict):
        if o.get("by") == "ai" and "cite" in o: seen.append(o["cite"])
        for v in o.values(): walk(v)
    elif isinstance(o, list):
        for v in o: walk(v)
walk(d)
for c in sorted(set(seen)):
    for part in c.split("@", 1)[1].split(" ", 1)[1].split("; "):
        for seg in part.split(","):
            m = re.match(r"\s*(?:(\S+):)?(\d+)(?:-(\d+))?$", seg.strip()) if ":" in seg else None
            if ":" in part and seg is part.split(",")[0]:
                path, rest = part.split(":", 1); rest = rest.split(",")[0]
            m = re.match(r"(\d+)(?:-(\d+))?", rest)
            lines = (repo / path).read_text().splitlines()
            a = int(m.group(1)); b = int(m.group(2) or a)
            ok = 1 <= a <= len(lines) and b <= len(lines)
            print(("OK " if ok else "BAD"), path, a, b, "|", lines[a-1].strip()[:70] if ok else "")
            break
