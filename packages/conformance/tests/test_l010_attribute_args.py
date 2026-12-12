"""L010 CredentialInLogOutput: positional arguments reached through an attribute.

In app code a credential is usually read off an object (``self.password``,
``creds.api_key``) rather than held in a bare local. The rule takes the
attribute's final name and tests it like a bare name; these tests pin that
branch so it cannot silently stop flagging, and keep a bare-name case beside
it as the control.
"""

from __future__ import annotations

import pytest

from conformance.suite.checks.logging import scan_text
from conformance.suite.schema.findings import Finding


def _l010(src: str) -> list[Finding]:
    """Return the active L010 findings for *src*."""
    return [
        f for f in scan_text(src, "x.py") if f.rule_id == "L010" and not f.suppressed
    ]


@pytest.mark.parametrize(
    ("arg", "name"),
    [
        ("creds.password", "password"),
        ("self.password", "password"),
        ("creds.api_key", "api_key"),
        ("self.config.auth.secret", "secret"),
    ],
)
def test_l010_fires_on_attribute_positional_arg(arg: str, name: str) -> None:
    src = f"from loguru import logger\nlogger.info('%s', {arg})\n"
    findings = _l010(src)
    assert len(findings) == 1
    assert findings[0].line == 2
    assert f"(argument '{name}')" in findings[0].message


def test_l010_fires_on_attribute_arg_with_stdlib_logger() -> None:
    src = (
        "import logging\n"
        "logger = logging.getLogger(__name__)\n"
        "logger.warning('connecting with %s', creds.password)\n"
    )
    findings = _l010(src)
    assert len(findings) == 1
    assert findings[0].line == 3


def test_l010_fires_on_bare_name_positional_arg() -> None:
    # Control beside the attribute cases: the bare-name branch.
    src = "from loguru import logger\nlogger.info('%s', password)\n"
    findings = _l010(src)
    assert len(findings) == 1
    assert "(argument 'password')" in findings[0].message


@pytest.mark.parametrize("arg", ["creds.username", "creds.token_name", "self.host"])
def test_l010_silent_on_non_credential_attribute(arg: str) -> None:
    src = f"from loguru import logger\nlogger.info('%s', {arg})\n"
    assert _l010(src) == []


def test_l010_attribute_judged_by_final_name_only() -> None:
    # ``password_store.host`` names a host, not a credential: only the final
    # attribute is the value being logged.
    src = "from loguru import logger\nlogger.info('%s', password_store.host)\n"
    assert _l010(src) == []
