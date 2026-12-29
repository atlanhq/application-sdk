"""Read ``[tool.poe.tasks]`` and split a shell task into its commands.

Shared by the checks that look at what a repo's ``generate`` task runs. There is
no shell parser here: :func:`shell_commands` splits a script where one command
ends and the next begins, and leaves everything else (subshells, loops,
here-documents) as text a caller won't recognise.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass


@dataclass(frozen=True)
class ShellCommand:
    """One command of a shell script."""

    text: str
    """The command, comments dropped and line continuations joined."""
    terminator: str
    """What ends it: ``"\\n"``, ``";"``, ``"&&"``, ``"||"``, ``"|"``, ``"&"`` or
    ``""`` at the end of the script."""


def poe_config(pyproject_text: str) -> dict:
    """The ``[tool.poe]`` table, ``{}`` when it is absent or the TOML is malformed."""
    try:
        data = tomllib.loads(pyproject_text)
    except tomllib.TOMLDecodeError:
        return {}
    tool = data.get("tool")
    poe = tool.get("poe") if isinstance(tool, dict) else None
    return poe if isinstance(poe, dict) else {}


def poe_tasks(pyproject_text: str) -> dict:
    """The ``[tool.poe.tasks]`` table, ``{}`` when there is none."""
    tasks = poe_config(pyproject_text).get("tasks")
    return tasks if isinstance(tasks, dict) else {}


def poe_task_line(pyproject_text: str, name: str) -> int:
    """1-based line that defines the poe task *name*.

    Its own ``[tool.poe.tasks.<name>]`` header or its key under
    ``[tool.poe.tasks]``; the table header when neither is found, else 1.
    """
    key = rf"(?:{re.escape(name)}|\"{re.escape(name)}\")"
    own_header = re.compile(rf"\s*\[\s*tool\.poe\.tasks\.{key}\s*[.\]]")
    own_key = re.compile(rf"\s*{key}\s*(?:\.\s*[\w-]+\s*)*=")
    fallback = 1
    in_tasks = False
    for lineno, line in enumerate(pyproject_text.splitlines(), start=1):
        if own_header.match(line):
            return lineno
        if re.match(r"\s*\[", line):
            in_tasks = re.match(r"\s*\[\s*tool\.poe\.tasks\s*\]", line) is not None
            fallback = lineno if in_tasks else fallback
        elif in_tasks and own_key.match(line):
            return lineno
    return fallback


def _quoted_end(script: str, i: int) -> int:
    """End index of the quoted string, ``$(…)`` or ``(…)`` starting at *i*."""
    n = len(script)
    opener = script[i]
    if opener == "'":
        end = script.find("'", i + 1)
        return n if end < 0 else end + 1
    closer = '"' if opener == '"' else ")"
    j = i + 1
    while j < n:
        ch = script[j]
        if ch == "\\":
            j += 2
        elif ch == closer:
            return j + 1
        elif script.startswith("$(", j):
            j = _quoted_end(script, j + 1)
        elif opener == "(" and ch in "\"'(":
            j = _quoted_end(script, j)
        else:
            j += 1
    return n


def _pieces(script: str) -> Iterator[tuple[str, bool]]:
    """*script* as ``(text, is_terminator)`` pieces, comments dropped."""
    i, n = 0, len(script)
    word_start = True
    while i < n:
        ch = script[i]
        end = i + 1
        if script.startswith("\\\n", i):
            i += 2
            yield " ", False
            continue
        if ch == "#" and word_start:
            newline = script.find("\n", i)
            i = n if newline < 0 else newline
            continue
        if ch == "\\":
            end = min(n, i + 2)
        elif ch in "\"'(" or script.startswith("$(", i):
            end = _quoted_end(script, i + 1 if ch == "$" else i)
        elif script.startswith(("&&", "||"), i):
            end = i + 2
        is_terminator = script[i:end] in ("\n", ";", "&&", "||", "|", "&")
        # ``2>&1`` and ``&>file`` redirect; they do not end a command.
        if ch == "&" and end == i + 1:
            is_terminator = script[i - 1 : i] != ">" and script[i + 1 : i + 2] != ">"
        yield script[i:end], is_terminator
        word_start = is_terminator or ch.isspace()
        i = end


def shell_commands(script: str) -> list[ShellCommand]:
    """The commands of *script*, in order.

    A newline, ``;``, ``&&``, ``||``, ``|`` or ``&`` outside quotes, ``$(…)`` and
    ``(…)`` ends a command. A newline straight after an operator continues the
    list, as in a shell.
    """
    commands: list[ShellCommand] = []
    current: list[str] = []
    for text, is_terminator in _pieces(script):
        if not is_terminator:
            current.append(text)
            continue
        command = " ".join("".join(current).split("\n")).strip()
        if command:
            commands.append(ShellCommand(command, text))
        current = []
    command = " ".join("".join(current).split("\n")).strip()
    if command:
        commands.append(ShellCommand(command, ""))
    return commands
