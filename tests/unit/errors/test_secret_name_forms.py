"""``redact_secrets`` on the name forms ``is_secret_name`` added: plurals,
``*_token`` outside the cursor allowlist, and bare header-name pairs."""

from __future__ import annotations

import pytest


@pytest.mark.parametrize("name", ["credentials", "secrets", "passwords", "api_keys"])
def test_redacts_a_plural_secret_name(name: str) -> None:
    """A key holding several secrets is as secret as one holding one."""
    from application_sdk.errors import redact_secrets

    assert redact_secrets(f"{{'{name}': 'FAKEV'}}") == f"{{'{name}': '***'}}"
    assert redact_secrets(f"{name}=FAKEV") == f"{name}=***"


def test_redacts_a_plural_header_name_as_a_quoted_key() -> None:
    from application_sdk.errors import redact_secrets

    assert redact_secrets("{'Cookies': 'FAKEV'}") == "{'Cookies': '***'}"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("cookies=FAKECOOKIE", "cookies=***"),
        ("Cookie=FAKEC; Path=/", "Cookie=***; Path=/"),
        ("authorization=Basic FAKEB64", "authorization=Basic ***"),
        ("authorization=FAKERAW next", "authorization=*** next"),
        ("x-api-key=FAKEK&page=2", "x-api-key=***&page=2"),
    ],
)
def test_redacts_a_bare_header_name_pair(text: str, expected: str) -> None:
    """``is_secret_name`` matches header names, so the bare ``name=value``
    form masks them like every other secret name."""
    from application_sdk.errors import redact_secrets

    assert redact_secrets(text) == expected
    assert redact_secrets(expected) == expected


def test_redacts_a_token_suffix_but_keeps_cursors() -> None:
    """``*_token`` is a credential unless a pagination prefix names a cursor:
    the exemption is an allowlist, so an unknown ``*_token`` fails closed."""
    from application_sdk.errors import redact_secrets

    assert (
        redact_secrets("oauth_token=FAKE1 github_token=FAKE2 api_token=FAKE3")
        == "oauth_token=*** github_token=*** api_token=***"
    )
    cursors = (
        "sync_token=s1 delta_token=d1 skip_token=k1 resume_token=r1 "
        "pagination_token=p1 nextToken=n1 max_tokens=4096"
    )
    assert redact_secrets(cursors) == cursors
