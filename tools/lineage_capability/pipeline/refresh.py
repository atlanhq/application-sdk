"""Lab: channel 1/3 core. Given an app and a repo checkout, decide what part of the sheet must change.
  1. re-run the script extractor → compare `by: script` facts by VALUE with the committed sheet
     (a cite whose line numbers merely shifted is reported separately, not as a change)
  2. files changed since the sheet's commit → the `by: ai` facts whose cite points into them
     are the ONLY ones an AI pass must re-read (token cost ∝ changed cited code)
Usage: python3 refresh.py <app> <repo-path>"""
import pathlib
import re
import subprocess
import sys
import tempfile

import yaml

LAB = pathlib.Path(__file__).resolve().parent.parent
app, repo = sys.argv[1], pathlib.Path(sys.argv[2]).resolve()
sheet = yaml.safe_load((LAB / "sheets" / f"{app}.yaml").read_text())
old_script = yaml.safe_load((LAB / "sheets" / f"{app}.script.yaml").read_text())


def facts(node, path=""):
    """Yield (path, fact-dict) for every mapping that carries `by:`."""
    if isinstance(node, dict):
        if node.get("by") in ("script", "ai"):
            yield path, node
        for k, v in node.items():
            yield from facts(v, f"{path}.{k}" if path else str(k))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from facts(v, f"{path}[{i}]")


def value(f):  # the fact minus provenance
    return {k: v for k, v in f.items() if k not in ("by", "cite")}


with tempfile.TemporaryDirectory() as td:
    out = pathlib.Path(td) / "new.yaml"
    subprocess.run([sys.executable, str(LAB / "extractors" / f"{app}.py"), str(repo), str(out)], check=True,
                   capture_output=True)
    new_script = yaml.safe_load(out.read_text())

old = {p: f for p, f in facts(old_script) if f["by"] == "script"}
new = {p: f for p, f in facts(new_script) if f["by"] == "script"}
added = sorted(set(new) - set(old))
removed = sorted(set(old) - set(new))
changed = sorted(p for p in set(old) & set(new) if value(old[p]) != value(new[p]))
shifted = sorted(p for p in set(old) & set(new) if value(old[p]) == value(new[p]) and old[p].get("cite") != new[p].get("cite"))

base = sheet.get("commit")
diff_files = subprocess.run(["git", "-C", str(repo), "diff", "--name-only", base], capture_output=True, text=True).stdout.split()
hunks = {}  # file -> [(old_start, old_end)] changed line ranges, in the sheet commit's numbering
for fn in diff_files:
    d = subprocess.run(["git", "-C", str(repo), "diff", "-U0", base, "--", fn], capture_output=True, text=True).stdout
    for a, b in re.findall(r"^@@ -(\d+)(?:,(\d+))? ", d, flags=re.M):
        a, b = int(a), int(b or 1)
        hunks.setdefault(fn, []).append((a, a + max(b, 1) - 1) if b else (a, a + 1))  # b=0: pure insertion after line a
ai_recheck = []
for p, f in facts(sheet):
    if f["by"] == "ai":
        for m in re.finditer(r"\S+@\S+ (\S+?):([\d,\-]+)", str(f.get("cite", ""))):
            fn, spans = m.group(1), m.group(2)
            for s in spans.split(","):
                lo, _, hi = s.partition("-")
                lo, hi = int(lo), int(hi or lo)
                if any(lo <= h2 and h1 <= hi for h1, h2 in hunks.get(fn, [])):
                    ai_recheck.append((p, fn))
                    break
ai_total = sum(1 for _, f in facts(sheet) if f["by"] == "ai")

print(f"[{app}] files changed since sheet commit {base}: {diff_files or 'none'}")
print(f"  script facts: +{len(added)} added, -{len(removed)} removed, ~{len(changed)} value-changed, {len(shifted)} cite-only shifts")
for p in added[:8]:
    print(f"    + {p} = {value(new[p])}")
for p in removed[:8]:
    print(f"    - {p}")
for p in changed[:8]:
    print(f"    ~ {p}: {value(old[p])} -> {value(new[p])}")
print(f"  AI facts to re-read: {len(ai_recheck)} of {ai_total}" + (f" (cites in {sorted({f for _, f in ai_recheck})})" if ai_recheck else ""))
verdict = ("UPDATE SHEET: deterministic patch available" if added or removed or changed
           else "AI RECHECK ONLY" if ai_recheck else "NO CHANGE (refresh line numbers only)" if shifted or diff_files else "NO CHANGE")
print(f"  verdict: {verdict}")
