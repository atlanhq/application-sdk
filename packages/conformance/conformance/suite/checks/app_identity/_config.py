"""P074 over the files that set the app name for a deployment or a test run.

* ``APPLICATION_NAME`` in ``.env.example`` must be unset or equal ``app`` too.
  The SDK does not read it, but it is the name of the SDK constant every app
  imports, so a developer copies it as the app's name.
* ``ATLAN_APPLICATION_NAME`` in ``.env.example``, the root ``Dockerfile`` and
  ``.github/workflows/tests.yaml`` must be unset or equal ``app`` (ADR-0026
  rule 7). It is read at runtime into the task queue and the object-store
  prefixes, so any other value moves the worker off the app's own names.
* The ``app-name`` input ``tests.yaml`` passes to the reusable tests workflow
  must equal ``app``: the e2e harness derives the worker's queue from it.

A value that references another variable (``${...}``, ``$VAR``) is not a name
and is skipped. Other files that set the variable for a *different* app's
container (a local publish or Automation Engine run, for example) are out of
scope: the value there is that app's name, not this one's.

Each finding anchors on the line that sets the value, and takes a ``#``
directive there.
"""

from __future__ import annotations

import re
from pathlib import Path

from conformance.suite.checks._ast_common import yaml_comment_start
from conformance.suite.checks._ast_common._toml_suppress import (
    make_toml_finding,
    parse_toml_suppressions,
)
from conformance.suite.schema.findings import Finding

from ._rule import ADR, RULE_ID, SUPPRESSION_POLICY

_ENV_FILE = ".env.example"
_DOCKERFILE = "Dockerfile"
_TESTS_YAML = ".github/workflows/tests.yaml"

_ENV_LINE_RE = re.compile(
    r"^\s*(?:export\s+)?(?P<setting>(?:ATLAN_)?APPLICATION_NAME)\s*=\s*"
    r"(?P<value>[^#\s]*)"
)
# ``ENV ATLAN_APPLICATION_NAME=x`` (alone or as one pair of a multi-pair ENV,
# continuation lines included) and the legacy ``ENV ATLAN_APPLICATION_NAME x``.
_DOCKER_PAIR_RE = re.compile(
    r"(?<![\w${])ATLAN_APPLICATION_NAME=(?P<value>\"[^\"]*\"|'[^']*'|[^\s\\]*)"
)
_DOCKER_LEGACY_RE = re.compile(
    r"^\s*ENV\s+ATLAN_APPLICATION_NAME\s+(?P<value>[^\s=\\]+)\s*$", re.IGNORECASE
)
_YAML_ENV_RE = re.compile(
    r"^\s*-?\s*ATLAN_APPLICATION_NAME\s*[:=]\s*(?P<value>\S.*?)\s*$"
)
_YAML_APP_NAME_RE = re.compile(r"^\s*app-name\s*:\s*(?P<value>\S.*?)\s*$")


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] in "\"'" and value[0] == value[-1]:
        return value[1:-1]
    return value


def _is_reference(value: str) -> bool:
    return "$" in value or "{" in value


def _read(root: Path, rel: str) -> str | None:
    path = root / rel
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _values(rel: str, text: str) -> list[tuple[int, int, str, str]]:
    """``(line, column, setting, value)`` for each name the file sets."""
    out: list[tuple[int, int, str, str]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith("#"):
            continue
        if rel == _ENV_FILE:
            m = _ENV_LINE_RE.match(line)
            if m:
                out.append((lineno, 1, m.group("setting"), _unquote(m.group("value"))))
        elif rel == _DOCKERFILE:
            for m in _DOCKER_PAIR_RE.finditer(line):
                out.append(
                    (
                        lineno,
                        m.start() + 1,
                        "ATLAN_APPLICATION_NAME",
                        _unquote(m.group("value")),
                    )
                )
            legacy = _DOCKER_LEGACY_RE.match(line)
            if legacy:
                out.append(
                    (
                        lineno,
                        1,
                        "ATLAN_APPLICATION_NAME",
                        _unquote(legacy.group("value")),
                    )
                )
        else:
            content = line[: yaml_comment_start(line)]
            env = _YAML_ENV_RE.match(content)
            if env:
                out.append(
                    (lineno, 1, "ATLAN_APPLICATION_NAME", _unquote(env.group("value")))
                )
            app_name = _YAML_APP_NAME_RE.match(content)
            if app_name:
                out.append((lineno, 1, "app-name", _unquote(app_name.group("value"))))
    return out


def check_config(root: Path, app: str) -> list[Finding]:
    """P074 findings for app names set in the env, Dockerfile and tests workflow."""
    findings: list[Finding] = []
    for rel in (_ENV_FILE, _DOCKERFILE, _TESTS_YAML):
        text = _read(root, rel)
        if text is None:
            continue
        suppressions = parse_toml_suppressions(text)
        for line, column, setting, value in _values(rel, text):
            if _is_reference(value) or value == app:
                continue
            if not value and setting != "app-name":
                continue  # an empty env value leaves the variable unset
            why = (
                "it is read at runtime into the task queue and the object-store "
                "prefixes, so any other value moves the worker off the app's names. "
                "Leave it unset, or set it to the marketplace name"
                if setting == "ATLAN_APPLICATION_NAME"
                else (
                    "the SDK does not read it, but it names the SDK constant every "
                    "app imports, so it reads as the app's name. Remove it, or set "
                    "it to the marketplace name"
                )
                if setting == "APPLICATION_NAME"
                else "the e2e harness derives the worker's task queue from it"
            )
            findings.append(
                make_toml_finding(
                    rule_id=RULE_ID,
                    file=rel,
                    line=line,
                    column=column,
                    message=(
                        f"{setting} is '{value}' in '{rel}', but it must equal the "
                        f"marketplace name '{app}' ({setting}={app}): {why}. See "
                        f"{ADR}. {SUPPRESSION_POLICY} Suppress with "
                        f"'# conformance: ignore[{RULE_ID}] <M5 issue> <reason>' on "
                        f"the line above."
                    ),
                    suppressions=suppressions,
                    discriminator=f"{rel}:{setting}",
                )
            )
    return findings
