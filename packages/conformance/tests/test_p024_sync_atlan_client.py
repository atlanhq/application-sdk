"""Meta-tests for P024 SyncAtlanClientInApp.

P024 flags the sync ``AtlanClient`` because it blocks the event loop on every
call in an app's async path. Apps import it from either ``pyatlan`` or its v9
alias ``pyatlan_v9``, and they are moving to ``pyatlan_v9``. Every case that
names a pyatlan module runs under both roots, so dropping either root from the
rule fails a test that names it.
"""

from __future__ import annotations

import pytest

from conformance.suite.checks.determinism import scan_text

_ROOTS = pytest.mark.parametrize("root", ["pyatlan", "pyatlan_v9"])


def _p024(body: str) -> list:
    """P024 findings from scanning *body* as one app module."""
    return [f for f in scan_text(body, "app/x.py") if f.rule_id == "P024"]


@_ROOTS
def test_p024_flags_sync_atlanclient_construction(root: str) -> None:
    body = (
        f"from {root}.client.atlan import AtlanClient\n"
        "def make():\n"
        "    return AtlanClient(base_url='x', api_key='y')\n"
    )
    assert len(_p024(body)) == 1


@_ROOTS
def test_p024_flags_from_token_factory(root: str) -> None:
    body = f"from {root}.client.atlan import AtlanClient\nc = AtlanClient.from_token('t')\n"
    assert len(_p024(body)) == 1


@_ROOTS
def test_p024_flags_attribute_construction(root: str) -> None:
    body = f"import {root}\nc = {root}.client.atlan.AtlanClient(base_url='x')\n"
    assert len(_p024(body)) == 1


@_ROOTS
def test_p024_alias_aware(root: str) -> None:
    body = (
        f"from {root}.client.atlan import AtlanClient as Client\n"
        "c = Client(base_url='x')\n"
    )
    assert len(_p024(body)) == 1


@_ROOTS
def test_p024_silent_on_async_client(root: str) -> None:
    body = (
        f"from {root}.client.aio import AsyncAtlanClient\n"
        "c = AsyncAtlanClient(base_url='x')\n"
    )
    assert _p024(body) == []


def test_p024_silent_on_sdk_seam() -> None:
    body = (
        "from application_sdk.credentials import create_async_atlan_client\n"
        "c = create_async_atlan_client(cred)\n"
    )
    assert _p024(body) == []


def test_p024_silent_on_non_pyatlan_same_name() -> None:
    # A same-named class from an unrelated package must not be flagged.
    body = "from mypkg import AtlanClient\nc = AtlanClient()\n"
    assert _p024(body) == []


@_ROOTS
def test_p024_suppression(root: str) -> None:
    body = (
        f"from {root}.client.atlan import AtlanClient\n"
        "c = AtlanClient()  # conformance: ignore[P024] legacy sync path\n"
    )
    findings = _p024(body)
    assert len(findings) == 1 and findings[0].suppressed
