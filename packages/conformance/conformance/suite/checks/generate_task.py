"""K036/K037 — generated files must come from the one standard regeneration.

``atlan.yaml``, ``app.yaml`` and ``app/generated/**`` are the output of
``pkl eval contract/app.pkl``. The freshness gate regenerates them and compares,
so a repo whose own ``generate`` task does something else, or that turns part of
the output off, ends up with files CI can't reproduce or never looks at.

* **K036 NonStandardGenerateTask** — the ``generate`` poe task in
  ``pyproject.toml`` is not the SDK command ``python -m application_sdk.dev.pkl
  generate``, which runs the pinned pkl and ruff of the installed SDK. Installing
  the app playground into the ignored ``app/generated/frontend`` afterwards is
  allowed. K036 cannot be suppressed: a second way to generate is what it exists
  to stop. A missing task is K012's.
* **K037 GenerationOptOut** — ``emitAtlanYaml``, ``emitAppYaml`` or
  ``emitGeneratedArtifacts`` set to ``false`` in a contract, or
  ``check-freshness: false`` passed to the generated-freshness workflow.

Both are ``APP``-scoped and skip a repo without ``contract/app.pkl``.
"""

from __future__ import annotations

import re
import shlex
import sys
from pathlib import Path

from conformance.suite.checks._ast_common import (
    _make_pkl_finding_suppressed,
    _parse_pkl_directives,
    contract_files,
    make_cli_main,
    make_toml_finding,
    parse_toml_suppressions,
    pkl_code_lines,
    safe_read_text,
    strip_yaml_comment,
)
from conformance.suite.checks._ast_common._poe import (
    poe_config,
    poe_task_line,
    poe_tasks,
    shell_commands,
)
from conformance.suite.schema.findings import Finding

SERIES = "K"

__all__ = ["SERIES", "discover", "main", "scan_all"]

# ---------------------------------------------------------------------------
# K036 — the standard generate task
# ---------------------------------------------------------------------------

#: The whole standard task (``docs/guides/pkl-contracts.md``, Step 3).
_COMMAND = "python -m application_sdk.dev.pkl generate"

_ERREXIT_RE = re.compile(r"set (?:-[a-z]*e[a-z]*(?: pipefail)?|-o errexit)")
_PLAYGROUND_RE = re.compile(
    r"(?:npm exec (?:(?:--yes|-y) )?-- |npx (?:(?:--yes|-y) )?)"
    r"@atlanhq/app-playground(?:@\S+)? install-to app/generated/frontend(?:/[\w-]+)*"
)

#: Task keys that hold the command or don't change what it does.
_NEUTRAL_KEYS = frozenset({"cmd", "shell", "help", "verbosity"})
_POSIX_INTERPRETERS = frozenset({"posix", "sh", "bash", "zsh"})


def _normalised(command: str) -> str | None:
    """*command* with one space between words and no quotes; ``None`` if unbalanced."""
    try:
        return " ".join(shlex.split(command))
    except ValueError:
        return None


def _shown(command: str) -> str:
    """*command* as a finding quotes it: one line, cut at 60 characters."""
    flat = " ".join(command.split())
    return f"`{flat if len(flat) <= 60 else flat[:57] + '...'}`"


def _shell_problems(script: str) -> list[str]:
    """What keeps a shell task from being the SDK command, ``[]`` when nothing does.

    The one thing allowed after the command is the playground install. ``set -e``
    is then required, or the install's exit status would hide a failed generate.
    """
    commands = shell_commands(script)
    texts = [_normalised(c.text) for c in commands]
    errexit = bool(texts and texts[0] and _ERREXIT_RE.fullmatch(texts[0]))
    if errexit:
        commands, texts = commands[1:], texts[1:]

    problems: list[str] = []
    if _COMMAND not in texts:
        problems.append(f"it does not run `{_COMMAND}`")
    elif texts[0] != _COMMAND or texts.count(_COMMAND) > 1:
        problems.append(f"`{_COMMAND}` has to come first and only once")
    extra = [
        _shown(command.text)
        for command, text in zip(commands, texts, strict=True)
        if text is None or (text != _COMMAND and not _PLAYGROUND_RE.fullmatch(text))
    ]
    if extra:
        more = f" and {len(extra) - 3} more" if len(extra) > 3 else ""
        problems.append("it also runs " + ", ".join(extra[:3]) + more)
    if problems:
        return problems
    chained = sorted({c.terminator for c in commands} - {"\n", ";", ""})
    if chained:
        problems.append(
            f"it joins commands with {', '.join(f'`{op}`' for op in chained)}, "
            "which can hide a failure"
        )
    elif len(commands) > 1 and not errexit:
        problems.append("it has no `set -e`, so a failed generate is hidden")
    return problems


def _task_problems(task: object, default_type: object) -> list[str]:
    """What keeps the ``generate`` *task* from being the standard one."""
    if isinstance(task, str):
        task = {str(default_type or "cmd"): task}
    if not isinstance(task, dict):
        return [f"it does not run `{_COMMAND}`"]
    cmd, shell = task.get("cmd"), task.get("shell")
    if isinstance(cmd, str):
        ok = _normalised(cmd) == _COMMAND
        problems = [] if ok else [f"it runs {_shown(cmd)}"]
    elif isinstance(shell, str):
        problems = _shell_problems(shell)
        interpreter = task.get("interpreter", "posix")
        if interpreter not in _POSIX_INTERPRETERS:
            problems.insert(0, f"it runs under the `{interpreter}` interpreter")
    else:
        return [f"it does not run `{_COMMAND}`"]
    keys = sorted(set(task) - _NEUTRAL_KEYS - {"interpreter"})
    if keys:
        problems.append("it sets " + ", ".join(f"`{k}`" for k in keys))
    return problems


def _scan_generate_task(root: Path) -> list[Finding]:
    """K036 — the ``generate`` task exists but is not the SDK command.

    Built without reading suppressions, so an ``ignore[K036]`` comment has no
    effect: a pull request cannot excuse its own change to the task.
    """
    text = safe_read_text(root / "pyproject.toml")
    if text is None:
        return []
    task = poe_tasks(text).get("generate")
    if not task:
        return []  # K012 reports a missing or empty task.
    problems = _task_problems(task, poe_config(text).get("default_task_type"))
    if not problems:
        return []
    return [
        Finding(
            rule_id="K036",
            file="pyproject.toml",
            line=poe_task_line(text, "generate"),
            column=1,
            message=(
                "The `generate` poe task is not the SDK's: "
                + "; ".join(problems)
                + f'. Replace the whole task with `generate = "{_COMMAND}"`, which '
                "does what the freshness gate does with the pkl and ruff the SDK "
                "pins. If it fails with `invalid choice`, bump "
                "atlan-application-sdk first. Move anything else the task did into "
                "contract/app.pkl. This rule cannot be suppressed."
            ),
        )
    ]


# ---------------------------------------------------------------------------
# K037 — generation opt-outs
# ---------------------------------------------------------------------------

_EMIT_OFF_RE = re.compile(
    r"\b(?P<field>emitAtlanYaml|emitAppYaml|emitGeneratedArtifacts)\s*"
    r"(?::\s*Boolean\s*)?=\s*false\b"
)
_EMIT_OUTPUT = {
    "emitAtlanYaml": "atlan.yaml",
    "emitAppYaml": "app.yaml",
    "emitGeneratedArtifacts": "app/generated/",
}
_FRESHNESS_USES_RE = re.compile(
    r"^(?P<indent>\s*)uses:\s*['\"]?atlanhq/application-sdk/\.github/workflows/"
    r"generated-freshness\.ya?ml@"
)
_FRESHNESS_OFF_RE = re.compile(
    r"(?:^|[\s{,])['\"]?check-freshness['\"]?\s*:\s*['\"]?"
    r"(?:false|\$\{\{\s*false\s*\}\})(?![\w-])",
    re.IGNORECASE,
)


def _scan_contract_opt_outs(root: Path) -> list[Finding]:
    """K037 — an ``emit… = false`` in a hand-written contract file."""
    findings: list[Finding] = []
    for path in contract_files(root):
        rel = path.relative_to(root).as_posix()
        if rel.startswith("contract/generated/"):
            continue
        text = safe_read_text(path)
        if text is None:
            continue
        code = "\n".join(pkl_code_lines(text))
        directives = _parse_pkl_directives(text)
        for match in _EMIT_OFF_RE.finditer(code):
            field = match.group("field")
            line = code.count("\n", 0, match.start()) + 1
            suppressed, justification = _make_pkl_finding_suppressed(
                rule_id="K037", line=line, directives=directives
            )
            findings.append(
                Finding(
                    rule_id="K037",
                    file=rel,
                    line=line,
                    column=1,
                    message=(
                        f"`{field} = false` stops the contract from generating "
                        f"{_EMIT_OUTPUT[field]}, so the repo keeps a hand-written "
                        f"copy nothing checks. Declare in the contract what the "
                        f"file holds, delete the line, run `uv run poe generate` "
                        f"and commit the result. "
                        f"Suppress with: // conformance: ignore[K037] <reason>"
                    ),
                    discriminator=field,
                    suppressed=suppressed,
                    suppression_justification=justification,
                )
            )
    return findings


def _job_lines(lines: list[str], uses_at: int, indent: int) -> range:
    """Indexes of the lines of the job mapping that holds the ``uses:`` line."""

    def inside(i: int) -> bool:
        line = lines[i]
        blank = not line.strip() or line.lstrip().startswith("#")
        return blank or len(line) - len(line.lstrip()) >= indent

    start = uses_at
    while start > 0 and inside(start - 1):
        start -= 1
    end = uses_at + 1
    while end < len(lines) and inside(end):
        end += 1
    return range(start, end)


def _scan_workflow_opt_outs(root: Path) -> list[Finding]:
    """K037 — ``check-freshness: false`` on a call of the freshness workflow."""
    findings: list[Finding] = []
    workflows = root / ".github" / "workflows"
    for path in sorted([*workflows.glob("*.yml"), *workflows.glob("*.yaml")]):
        text = safe_read_text(path) or ""
        lines = text.splitlines()
        suppressions = parse_toml_suppressions(text)
        for uses_at, line in enumerate(lines):
            uses = _FRESHNESS_USES_RE.match(line)
            if uses is None:
                continue
            for i in _job_lines(lines, uses_at, len(uses.group("indent"))):
                if not _FRESHNESS_OFF_RE.search(strip_yaml_comment(lines[i])):
                    continue
                findings.append(
                    make_toml_finding(
                        rule_id="K037",
                        file=path.relative_to(root).as_posix(),
                        line=i + 1,
                        column=1,
                        message=(
                            "`check-freshness: false` turns off the check that the "
                            "committed atlan.yaml, app.yaml and app/generated/ are "
                            "what the contract generates. Remove it, run "
                            "`uv run poe generate` and commit what changes. "
                            "Suppress with: # conformance: ignore[K037] <reason>"
                        ),
                        suppressions=suppressions,
                        discriminator="check-freshness",
                    )
                )
    return findings


# ---------------------------------------------------------------------------
# Scan API
# ---------------------------------------------------------------------------


def discover(root: Path) -> list[Path]:
    """``[root]`` for a repo with a ``contract/app.pkl``, else ``[]``.

    The checks read fixed files across the repo, so the one path is the repo.
    """
    return [root] if (root / "contract" / "app.pkl").is_file() else []


def scan_all(paths: list[Path], root: Path) -> list[Finding]:
    """Emit K036 for the ``generate`` task and K037 for each opt-out."""
    if not paths:
        return []
    return [
        *_scan_generate_task(root),
        *_scan_contract_opt_outs(root),
        *_scan_workflow_opt_outs(root),
    ]


main = make_cli_main(
    scan_all=scan_all,
    discover=discover,
    description=(
        "K036/K037: a non-standard generate poe task, and opt-outs from generating "
        "or checking the contract's output."
    ),
)


if __name__ == "__main__":
    sys.exit(main())
