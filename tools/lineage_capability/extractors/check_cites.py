#!/usr/bin/env python3
"""Mechanical cite check: every `cite` = '<repo>@<sha> <path>[:ranges]' ('; ' separates more paths in the same repo).
Each path must exist under src/<app>; ranges must be <= file length. Directory cites (trailing '/') allowed for scans.
Usage: check_cites.py <app> (databricks|snowflake)"""
import os, re, sys
import yaml

app = sys.argv[1]
lab = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
repo = os.path.join(lab, "src", app)
d = yaml.safe_load(open(os.path.join(lab, "sheets", f"{app}.yaml")))
bad, n = [], 0


def walk(x):
    if isinstance(x, dict):
        if "cite" in x:
            yield x["cite"]
        for v in x.values():
            yield from walk(v)
    elif isinstance(x, list):
        for v in x:
            yield from walk(v)


for c in walk(d):
    n += 1
    for i, part in enumerate(c.split("; ")):
        part = re.sub(r"^\S+@\w+ ", "", part.strip())
        m = re.match(r"^([^:]+?)(?::([\d,\-]+))?$", part)
        if not m:
            bad.append((c, "unparsable: " + part)); continue
        path, rng = m.groups()
        full = os.path.join(repo, path)
        if path.endswith("/"):
            if not os.path.isdir(full): bad.append((c, "no dir " + path))
            continue
        if not os.path.isfile(full):
            bad.append((c, "missing file " + path)); continue
        if not rng:
            bad.append((c, "no line range: " + path)); continue
        nlines = sum(1 for _ in open(full, "rb"))
        for r in rng.split(","):
            a, _, b = r.partition("-")
            if int(b or a) > nlines or int(a) < 1 or (b and int(b) < int(a)):
                bad.append((c, f"range {r} outside {path} ({nlines})"))
print(app, "cites", n, "bad", len(bad))
for c, why in bad[:40]:
    print(" -", why, "|", c[:110])
