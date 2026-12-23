"""Every import line in docs/agents/sdk-capabilities.md resolves.

The manifest is the canonical lookup for "where do I import X from". The
drift check (``regen-capabilities`` then ``git diff --exit-code``) only proves
the committed file matches what the extractor writes; it cannot catch the
extractor writing a wrong line. That is how 20 deprecated methods and
properties came to be listed as ``from <module> import <method>`` (FND-6170):
``deprecated_symbols.json`` records them by bare name, so they looked like
module-level names. This test imports every line, so a generator bug of that
shape fails here, and the drift check keeps the committed file equal to the
generator's output.

The imports run in a fresh interpreter: importing every public module would
otherwise leave their import-time state in this xdist worker. Deprecated
names are served with a warning, which the probe ignores; only whether the
name resolves is under test.
"""

import re
import subprocess
import sys
from pathlib import Path

import msgspec

_MANIFEST = (
    Path(__file__).resolve().parents[3] / "docs" / "agents" / "sdk-capabilities.md"
)

_IMPORT_MARKER = "- **Import:** "
_IMPORT_LINE = re.compile(r"^- \*\*Import:\*\* `from ([\w.]+) import (\w+)`$")

_PROBE = """
import importlib, msgspec, sys, warnings
warnings.simplefilter("ignore")
failures = []
for module, name in msgspec.json.decode(sys.stdin.read()):
    try:
        getattr(importlib.import_module(module), name)
    except Exception as exc:
        failures.append(f"from {module} import {name}: {type(exc).__name__}: {exc}")
with open(sys.argv[1], "w", encoding="utf-8") as out:
    out.write(msgspec.json.encode(failures).decode())
"""


def _manifest_imports() -> list[tuple[str, str]]:
    """Each ``(module, name)`` the manifest tells an agent to import.

    A line carrying the Import marker in any other shape fails the test rather
    than being skipped, so a format change cannot hide lines from the probe.
    """
    pairs: list[tuple[str, str]] = []
    for lineno, line in enumerate(
        _MANIFEST.read_text(encoding="utf-8").splitlines(), 1
    ):
        if not line.startswith(_IMPORT_MARKER):
            continue
        match = _IMPORT_LINE.match(line)
        assert match, f"sdk-capabilities.md:{lineno}: unparsed import line {line!r}"
        pairs.append((match.group(1), match.group(2)))
    return pairs


def test_manifest_lists_imports() -> None:
    # Guards the probe below against passing on an empty or unparsed manifest.
    assert len(_manifest_imports()) > 1000


def test_every_manifest_import_line_resolves(tmp_path: Path) -> None:
    # The result goes to a file, not stdout: a module may print when imported.
    report = tmp_path / "failures.json"
    result = subprocess.run(
        [sys.executable, "-c", _PROBE, str(report)],
        input=msgspec.json.encode(_manifest_imports()).decode(),
        capture_output=True,
        text=True,
        timeout=110,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    failures = msgspec.json.decode(report.read_text(encoding="utf-8"))
    assert not failures, (
        f"{len(failures)} import line(s) in docs/agents/sdk-capabilities.md do not "
        "resolve; fix the extractor and run `uv run poe regen-capabilities`:\n"
        + "\n".join(failures)
    )
