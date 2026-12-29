"""K036/K037 — generated files must come from the one standard regeneration.

``atlan.yaml``, ``app.yaml`` and ``app/generated/**`` are the output of
``pkl eval contract/app.pkl``. The freshness gate regenerates them and compares,
so a repo whose own ``generate`` task does something else, or that turns part of
the output off, ends up with files CI can't reproduce or never looks at.

* **K036 NonStandardGenerateTask** — the ``generate`` poe task in
  ``pyproject.toml`` is not the standard one
  (``docs/guides/pkl-contracts.md``): ``set -e``, pkl from
  ``application_sdk.dev.pkl``, one eval of ``contract/app.pkl`` into the repo
  root, then a pinned ruff over ``app/generated``. Commands are compared after
  normalisation, so layout, quoting, option order, ``-q``/``--quiet`` and the
  ruff version do not matter. Installing the app playground into the ignored
  ``app/generated/frontend`` is allowed. A ``contract/post-generate.sh`` line is
  not reported either: the SDK's regeneration still runs that hook, so a task
  without the line would differ from CI. A missing task is K012's.
* **K037 GenerationOptOut** — ``emitAtlanYaml``, ``emitAppYaml`` or
  ``emitGeneratedArtifacts`` set to ``false`` in a contract, or
  ``check-freshness: false`` passed to the generated-freshness workflow.

Both are ``APP``-scoped and skip a repo without ``contract/app.pkl``.
"""

from __future__ import annotations

import re
import shlex
import sys
from collections import Counter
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
    ShellCommand,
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

#: The five steps of the standard task, in order, and how a finding names one
#: that is missing.
_STEPS: dict[str, str] = {
    "errexit": "`set -e`",
    "pkl-path": '`PKL="$(python -m application_sdk.dev.pkl path)"`',
    "eval": '`"$PKL" eval --project-dir contract -m . contract/app.pkl`',
    "ruff-check": (
        "`uvx ruff==<version> check --fix --quiet --force-exclude app/generated`"
    ),
    "ruff-format": "`uvx ruff==<version> format --force-exclude app/generated`",
}

#: Allowed on top of the standard steps, and never required.
_IGNORED = "ignored"

_QUIET = frozenset({"-q", "--quiet", "-s", "--silent"})
_ERREXIT_RE = re.compile(r"set (?:-[a-z]*e[a-z]*(?: pipefail)?|-o errexit)")
_PKL_PATH_RE = re.compile(
    r'(?P<var>\w+)=(?P<q>"?)\$\(\s*python -m application_sdk\.dev\.pkl path\s*\)(?P=q)'
)
_PINNED_RUFF_RE = re.compile(r"ruff==\d+(?:\.\d+)+\w*")
_PLAYGROUND_RE = re.compile(
    r"(?:npm exec (?:(?:--yes|-y) )?-- |npx (?:(?:--yes|-y) )?)"
    r"@atlanhq/app-playground(?:@\S+)? install-to app/generated/frontend(?:/[\w-]+)*"
)
_HOOK_RE = re.compile(r"(?:(?:sh|bash) )?contract/post-generate\.sh")

#: Task keys that don't change what the ``shell`` script does.
_NEUTRAL_KEYS = frozenset({"shell", "help", "verbosity"})
_POSIX_INTERPRETERS = frozenset({"posix", "sh", "bash", "zsh"})


def _path(token: str) -> str:
    """*token* without the leading ``./`` and trailing ``/`` that name the same path."""
    return token.removeprefix("./").rstrip("/") or token


def _is_standard_eval(args: list[str]) -> bool:
    """True for the arguments of the one standard eval, in any order."""
    options: list[tuple[str, str]] = []
    positional: list[str] = []
    rest = iter(args)
    for token in rest:
        if not token.startswith("-"):
            positional.append(_path(token))
            continue
        name, sep, value = token.partition("=")
        name = "-m" if name == "--multiple-file-output-path" else name
        options.append((name, _path(value if sep else next(rest, ""))))
    return positional == ["contract/app.pkl"] and sorted(options) == [
        ("--project-dir", "contract"),
        ("-m", "."),
    ]


def _ruff_step(args: list[str]) -> str | None:
    """The ruff step the arguments after ``uvx ruff==<version>`` make, if standard."""
    normalised = sorted(_path(a) for a in args[1:])
    if args[:1] == ["check"]:
        wanted = ["--fix", "--force-exclude", "app/generated"]
        return "ruff-check" if normalised == wanted else None
    if args[:1] == ["format"]:
        wanted = ["--force-exclude", "app/generated"]
        return "ruff-format" if normalised == wanted else None
    return None


def _step(command: str, pkl_vars: set[str]) -> str | None:
    """Which standard (or ignored) step *command* is; ``None`` for any other.

    *pkl_vars* collects the variables holding the SDK's pkl, so the eval is
    recognised whatever the variable is called.
    """
    assigned = _PKL_PATH_RE.fullmatch(command)
    if assigned is not None:
        pkl_vars.add(assigned.group("var"))
        return "pkl-path"
    try:
        tokens = [t for t in shlex.split(command) if t not in _QUIET]
    except ValueError:  # an unbalanced quote
        return None
    joined = " ".join(tokens)
    if _ERREXIT_RE.fullmatch(joined):
        return "errexit"
    if _PLAYGROUND_RE.fullmatch(joined) or _HOOK_RE.fullmatch(joined):
        return _IGNORED
    if tokens[1:2] == ["eval"] and tokens[0].strip("${}") in pkl_vars:
        return "eval" if _is_standard_eval(tokens[2:]) else None
    if tokens[:1] == ["uvx"] and _PINNED_RUFF_RE.fullmatch("".join(tokens[1:2])):
        return _ruff_step(tokens[2:])
    return None


def _shown(command: str) -> str:
    """*command* as a finding quotes it: one line, cut at 60 characters."""
    flat = " ".join(command.split())
    return f"`{flat if len(flat) <= 60 else flat[:57] + '...'}`"


def _command_problems(commands: list[ShellCommand]) -> list[str]:
    """What keeps *commands* from being the standard task, ``[]`` when nothing does."""
    pkl_vars: set[str] = set()
    steps: list[str] = []
    extra: list[str] = []
    for command in commands:
        step = _step(command.text, pkl_vars)
        if step is None:
            extra.append(_shown(command.text))
        elif step != _IGNORED:
            steps.append(step)

    problems: list[str] = []
    counts = Counter(steps)
    missing = [text for step, text in _STEPS.items() if not counts[step]]
    if missing:
        problems.append("it does not run " + ", ".join(missing))
    repeated = [text for step, text in _STEPS.items() if counts[step] > 1]
    if repeated:
        problems.append("it repeats " + ", ".join(repeated))
    if extra:
        more = f" and {len(extra) - 3} more" if len(extra) > 3 else ""
        problems.append("it also runs " + ", ".join(extra[:3]) + more)
    if not problems and steps != list(_STEPS):
        problems.append("its steps are out of order")
    chained = sorted({c.terminator for c in commands} - {"\n", ";", ""})
    if chained:
        problems.append(
            f"it joins commands with {', '.join(f'`{op}`' for op in chained)}, "
            "which hides a failure from `set -e`"
        )
    return problems


def _task_problems(task: object, default_type: object) -> list[str]:
    """What keeps the ``generate`` *task* from being the standard one."""
    if isinstance(task, str) and default_type == "shell":
        task = {"shell": task}
    if not isinstance(task, dict) or not isinstance(task.get("shell"), str):
        return ["it is not a `shell` task"]
    problems = _command_problems(shell_commands(task["shell"]))
    interpreter = task.get("interpreter", "posix")
    if interpreter not in _POSIX_INTERPRETERS:
        problems.insert(0, f"it runs under the `{interpreter}` interpreter")
    keys = sorted(set(task) - _NEUTRAL_KEYS - {"interpreter"})
    if keys:
        problems.append("it sets " + ", ".join(f"`{k}`" for k in keys))
    return problems


def _scan_generate_task(root: Path) -> list[Finding]:
    """K036 — the ``generate`` task exists but is not the standard one."""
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
        make_toml_finding(
            rule_id="K036",
            file="pyproject.toml",
            line=poe_task_line(text, "generate"),
            column=1,
            message=(
                "The `generate` poe task is not the standard one: "
                + "; ".join(problems)
                + ". Replace it with the task in the SDK's "
                "docs/guides/pkl-contracts.md (Step 3), which is what the "
                "freshness gate runs, then run `uv run poe generate` and commit "
                "what changes. Move anything else the task did into "
                "contract/app.pkl. "
                "Suppress with: # conformance: ignore[K036] <reason>"
            ),
            suppressions=parse_toml_suppressions(text),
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
