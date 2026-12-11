"""Pin which contract bases are frozen, and keep the agent coding standard in step.

``docs/agents/coding-standards.md`` lists the frozen and the mutable
contracts. These tests read both lists from the doc and check each named
class's ``model_config``, so neither the doc nor the code can change alone.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

from application_sdk.contracts.base import HeartbeatDetails, Input, Output, Record
from application_sdk.contracts.types import (
    ConnectionAttributes,
    ConnectionRef,
    FileReference,
    GitReference,
)
from application_sdk.credentials.ref import CredentialRef
from application_sdk.credentials.registry import CredentialTypeRegistry
from application_sdk.credentials.types import RawCredential

_DOC = Path(__file__).parents[3] / "docs" / "agents" / "coding-standards.md"

_KNOWN: dict[str, type[BaseModel]] = {
    cls.__name__: cls
    for cls in (
        Input,
        Output,
        HeartbeatDetails,
        Record,
        FileReference,
        GitReference,
        ConnectionRef,
        ConnectionAttributes,
        CredentialRef,
    )
}


def _doc_sentence(label: str) -> str:
    """The first sentence of the doc's ``- <label>:`` rule line."""
    lines = [
        line
        for line in _DOC.read_text(encoding="utf-8").splitlines()
        if line.startswith(f"- {label}:")
    ]
    assert len(lines) == 1, f"expected one '- {label}:' line in {_DOC}"
    return lines[0].split(".")[0]


def _doc_list(label: str) -> list[str]:
    """The backticked names in the doc's ``- <label>:`` rule sentence."""
    return re.findall(r"`(\w+)`", _doc_sentence(label))


def _builtin_credential_types() -> list[type[BaseModel]]:
    registry = CredentialTypeRegistry()
    registry._ensure_initialized()
    classes = {cls for cls, _parser in registry._registry.values()}
    classes.add(RawCredential)
    return sorted(classes, key=lambda cls: cls.__name__)


def _is_frozen(cls: type[BaseModel]) -> bool:
    return bool(cls.model_config.get("frozen"))


@pytest.mark.parametrize("name", _doc_list("Frozen contracts"))
def test_doc_frozen_contract_is_frozen(name: str) -> None:
    assert name in _KNOWN, f"{name} is listed as frozen but this test does not know it"
    assert _is_frozen(_KNOWN[name])


@pytest.mark.parametrize("name", _doc_list("Mutable contracts"))
def test_doc_mutable_contract_is_mutable(name: str) -> None:
    assert name in _KNOWN, f"{name} is listed as mutable but this test does not know it"
    assert not _is_frozen(_KNOWN[name])


def test_doc_lists_cover_every_known_contract() -> None:
    listed = set(_doc_list("Frozen contracts")) | set(_doc_list("Mutable contracts"))
    assert listed == set(_KNOWN)


@pytest.mark.parametrize(
    "cls", _builtin_credential_types(), ids=lambda cls: cls.__name__
)
def test_builtin_credential_type_is_frozen(cls: type[BaseModel]) -> None:
    assert _is_frozen(cls)


def test_doc_claims_every_builtin_credential_type_is_frozen() -> None:
    # test_builtin_credential_type_is_frozen checks the code; this checks the
    # doc still makes the claim, so the two cannot drift apart.
    assert "every built-in credential type" in _doc_sentence("Frozen contracts")


def test_input_and_output_fields_are_assignable() -> None:
    # The framework assigns these after construction (dispatch, routes).
    class _In(Input):
        x: int = 0

    class _Out(Output):
        y: int = 0

    inp = _In()
    inp.workflow_id = "wf"
    inp.x = 1
    out = _Out()
    out.y = 2
    assert (inp.workflow_id, inp.x, out.y) == ("wf", 1, 2)


def test_frozen_contract_rejects_assignment() -> None:
    ref = CredentialRef(name="example")
    with pytest.raises(ValidationError):
        ref.name = "other"  # type: ignore[misc]
