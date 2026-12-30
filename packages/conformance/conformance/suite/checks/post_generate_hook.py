"""K038 PostGenerateHook — something other than ``pkl eval`` writes generated files.

``atlan.yaml``, ``app.yaml`` and ``app/generated/**`` must be exactly what
``pkl eval contract/app.pkl`` writes. This rule reports the app-owned code that
changes them afterwards:

* **the hook file**: ``contract/post-generate.sh``, the script the SDK's
  regeneration runs after the eval, or any ``contract/post-generate*`` /
  ``contract/post_generate*`` file;
* **the task that runs it**: a ``generate`` poe task in ``pyproject.toml`` that
  runs that hook, whether or not the file still exists;
* **any other script**: one the ``generate`` task runs once the contract is
  evaluated, and that writes ``app/generated/``, ``atlan.yaml`` or ``app.yaml``.

A task is read with the tasks it refers to (``sequence``, ``ref``, ``deps``,
``uses``). Commands written straight into the task are K036's: this rule is about
code that lives in its own file.

``APP``-scoped; skips a repo with no ``contract/``.
"""

from __future__ import annotations

import ast
import re
import shlex
import sys
from collections.abc import Iterator
from pathlib import Path

from conformance.suite.checks._ast_common import (
    discover_contract_repo,
    make_cli_main,
    make_toml_finding,
    parse_toml_suppressions,
    safe_read_text,
)
from conformance.suite.checks._ast_common._poe import (
    poe_task_line,
    poe_tasks,
    shell_commands,
)
from conformance.suite.checks.generated_freshness import _hash_suppressed
from conformance.suite.schema.findings import Finding

SERIES = "K"
_RULE_ID = "K038"

__all__ = ["SERIES", "discover", "main", "scan_all"]

discover = discover_contract_repo

_TASK = "generate"
_HOOK_FILE_RE = re.compile(r"post[-_]generate(?:\.\w+)?")
_HOOK_RUN_RE = re.compile(r"\bcontract/(post[-_]generate\.\w+)")
_EVAL_RE = re.compile(r"\beval\b.*\.pkl\b", re.S)

#: A path of the contract's output: ``app/generated/…``, ``./atlan.yaml``,
#: ``"$ROOT/app.yaml"``.
_OUTPUT_RE = re.compile(
    r"(?:^|[/\s\"'])(?:app/generated(?=$|[/\s\"'])|(?:atlan|app)\.yaml$)"
)
_REDIRECT_RE = re.compile(r">\s*(?P<target>[^\s>&;|]+)")
_SHELL_KEYWORDS = frozenset({"do", "then", "else", "if", "while", "!", "{", "("})
#: Commands whose last argument is where they write.
_COPIERS = frozenset({"cp", "mv", "install", "rsync", "ln"})
#: Commands that write every file they are given.
_WRITERS = frozenset({"tee", "touch"})
_IN_PLACE_EDITORS = frozenset({"sed", "perl", "yq"})
_INTERPRETERS = frozenset({"sh", "bash", "zsh", "python", "python3"})
_PYTHON_WRITE_RE = re.compile(
    r"\.write_(?:text|bytes)\(|\.writelines?\(|\bjson\.dump\(|\byaml\.(?:safe_)?dump\("
    r"|\bshutil\.(?:copy\w*|move)\(|\bos\.(?:replace|rename)\(|\.(?:replace|rename)\(\s*\w*path"
    r"|\bopen\([^)]*[\"'][wax]b?\+?[\"']"
)


def _is_output(path: str) -> bool:
    return _OUTPUT_RE.search(path) is not None


def _words(command: str) -> list[str]:
    """*command*'s words, without leading shell keywords; ``[]`` if unparsable."""
    try:
        words = shlex.split(command)
    except ValueError:
        return []
    while words and words[0] in _SHELL_KEYWORDS:
        words = words[1:]
    return words


def _writes_output(command: str) -> bool:
    """True when this one shell command writes a generated path."""
    if any(_is_output(m.group("target")) for m in _REDIRECT_RE.finditer(command)):
        return True
    words = _words(command)
    if len(words) < 2:
        return False
    verb = words[0].rsplit("/", 1)[-1]
    if verb in _COPIERS:
        # Copied to the repo root, a file keeps its own name.
        return any(
            map(_is_output, words[1:] if words[-1] in {".", "./"} else words[-1:])
        )
    in_place = verb in _IN_PLACE_EDITORS and any(
        re.match(r"-\w*i|--in-?place", w) for w in words[1:]
    )
    return (verb in _WRITERS or in_place) and any(map(_is_output, words[1:]))


def _python_names_output(source: str) -> bool:
    """True when a string of *source*, docstrings aside, is a generated path."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return False
    prose = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}
    return any(
        isinstance(n, ast.Constant)
        and isinstance(n.value, str)
        and id(n) not in prose
        and "\n" not in n.value
        and _is_output(n.value)
        for n in ast.walk(tree)
    )


def _script_run_by(command: str, root: Path) -> tuple[str, list[str]] | None:
    """``(repo path, arguments)`` of the script *command* runs, if it is in the repo."""
    words = _words(command)
    if words[:2] == ["uv", "run"]:
        words = words[2:]
    if words and words[0] in _INTERPRETERS:
        words = words[1:]
        while words and words[0].startswith("-"):
            words = words[1:]
    if not words or not words[0].endswith((".sh", ".bash", ".py")):
        return None
    script = words[0].removeprefix("./")
    if script.startswith("/") or ".." in script or not (root / script).is_file():
        return None
    return script, words[1:]


def _script_writes_output(root: Path, script: str, args: list[str]) -> bool:
    """True when *script*, run with *args*, writes a generated path."""
    source = safe_read_text(root / script) or ""
    if script.endswith(".py"):
        handed = any(_is_output(a) for a in args)
        return _PYTHON_WRITE_RE.search(source) is not None and (
            handed or _python_names_output(source)
        )
    return any(_writes_output(c.text) for c in shell_commands(source))


def _task_scripts(tasks: dict, task: object, seen: set[str]) -> Iterator[str]:
    """Every command string *task* runs, following the tasks it refers to."""
    if isinstance(task, str):
        yield task
    elif isinstance(task, list):
        for item in task:
            # A bare string in a sequence, or in deps/uses, names another task.
            name = item.split()[0] if isinstance(item, str) and item.split() else ""
            if name not in tasks:
                yield from _task_scripts(tasks, item, seen)
            elif name not in seen:
                seen.add(name)
                yield from _task_scripts(tasks, tasks[name], seen)
    elif isinstance(task, dict):
        uses = task.get("uses")
        references = [
            task.get("ref"),
            *(uses.values() if isinstance(uses, dict) else ()),
        ]
        yield from _task_scripts(tasks, task.get("deps") or [], seen)
        yield from _task_scripts(tasks, [r for r in references if r], seen)
        for key in ("cmd", "shell", "sequence"):
            yield from _task_scripts(tasks, task.get(key), seen)


def _generate_commands(pyproject: str) -> list[str]:
    """The commands of the ``generate`` poe task, in order, comments dropped."""
    tasks = poe_tasks(pyproject)
    return [
        command.text
        for script in _task_scripts(tasks, tasks.get(_TASK), {_TASK})
        for command in shell_commands(script)
    ]


def _line_naming(pyproject: str, path: str) -> int:
    """1-based line, at or after the task's own, that names *path*."""
    start = poe_task_line(pyproject, _TASK)
    lines = pyproject.splitlines()
    for lineno in (*range(start, len(lines) + 1), *range(1, start)):
        line = lines[lineno - 1]
        if path in line and not line.lstrip().startswith("#"):
            return lineno
    return start


_REMEDY = (
    "Generated files must be exactly what `pkl eval contract/app.pkl` writes: move "
    "each step into the contract, "
)


def _hook_file_findings(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    for path in sorted((root / "contract").iterdir()):
        if not path.is_file() or not _HOOK_FILE_RE.fullmatch(path.name):
            continue
        rel = path.relative_to(root).as_posix()
        suppressed, justification = _hash_suppressed(
            safe_read_text(path) or "", _RULE_ID
        )
        findings.append(
            Finding(
                rule_id=_RULE_ID,
                file=rel,
                line=1,
                column=1,
                message=(
                    f"`{rel}` changes the contract's output after `pkl eval`. "
                    f"{_REMEDY}run `uv run poe generate` to check the output is the "
                    f"same, then delete this file and the line that runs it. Suppress "
                    f"in the file's first lines with: "
                    f"# conformance: ignore[K038] <reason>"
                ),
                suppressed=suppressed,
                suppression_justification=justification,
            )
        )
    return findings


def _rewriting_scripts(commands: list[str], root: Path) -> list[str]:
    """Scripts *commands* run, once the contract is evaluated, that write its output.

    A script that evaluates the contract itself counts from its own eval.
    """
    scripts: list[str] = []
    evaluated = False
    for command in commands:
        run = _script_run_by(command, root)
        if run is None:
            evaluated = evaluated or _EVAL_RE.search(command) is not None
            continue
        script, args = run
        source = safe_read_text(root / script) or ""
        evaluated = evaluated or _EVAL_RE.search(source) is not None
        is_hook = _HOOK_RUN_RE.search(script) is not None
        if evaluated and not is_hook and _script_writes_output(root, script, args):
            scripts.append(script)
    return scripts


def _generate_task_findings(root: Path) -> list[Finding]:
    text = safe_read_text(root / "pyproject.toml") or ""
    commands = _generate_commands(text)
    hooks = [f"contract/{h}" for c in commands for h in _HOOK_RUN_RE.findall(c)]
    problems = {
        **{
            hook: f"The `generate` poe task runs `{hook}` after `pkl eval`. {_REMEDY}"
            "then drop the line from the task."
            for hook in hooks
        },
        **{
            script: f"The `generate` poe task runs `{script}`, which writes the "
            f"contract's output itself. {_REMEDY}and use the standard task from the "
            "SDK's docs/guides/pkl-contracts.md (Step 3)."
            for script in _rewriting_scripts(commands, root)
        },
    }
    suppressions = parse_toml_suppressions(text)
    return [
        make_toml_finding(
            rule_id=_RULE_ID,
            file="pyproject.toml",
            line=_line_naming(text, path),
            column=1,
            message=f"{message} Suppress with: # conformance: ignore[K038] <reason>",
            suppressions=suppressions,
        )
        for path, message in problems.items()
    ]


def scan_all(paths: list[Path], root: Path) -> list[Finding]:
    """Emit K038 for each hook file and each generate-task line that runs one."""
    if not paths:
        return []
    return [*_hook_file_findings(root), *_generate_task_findings(root)]


main = make_cli_main(
    scan_all=scan_all,
    discover=discover,
    description=(
        "K038: a hook or script changes the contract's generated files after pkl eval."
    ),
)


if __name__ == "__main__":
    sys.exit(main())
