"""Every caller-supplied path field refuses a dot segment by one shared rule.

Ten fields used to carry their own ``..`` check, and they disagreed: some split
on ``/`` only, so ``a\\..\\b`` passed ``UploadInput.storage_subdir`` and
``normalize_key`` then turned it into ``a/../b`` in the key. Each new path
field got its own check with its own gaps. This module pins three things:

* the shared rule itself (``application_sdk._storage_keys``);
* every one of the ten sites refuses the same four values (the matrix);
* no new inline ``".."`` check appears under ``application_sdk/`` (the guard).
"""

from __future__ import annotations

import ast
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from pydantic import ValidationError

import application_sdk
from application_sdk import _env
from application_sdk._storage_keys import (
    UnsafeRelativeKeyError,
    has_unsafe_segment,
    require_safe_relative_key,
)
from application_sdk.common.dispatch import validate_workflow_id
from application_sdk.common.errors import InvalidWorkflowIdError
from application_sdk.contracts.storage import DeclaredFile, UploadInput
from application_sdk.contracts.types import FileReference
from application_sdk.credentials import utils as credential_utils
from application_sdk.credentials.errors import CredentialParseError
from application_sdk.execution._temporal.store_assert import resolve_assert_prefix
from application_sdk.handler.object_routes import valid_upload_prefix
from application_sdk.storage.errors import UnsafeUploadPathError
from application_sdk.storage.factory import create_memory_store
from application_sdk.storage.reference import _validate_upload_path
from application_sdk.storage.transfer import _list_source_objects, upload

#: The values every site must refuse: a backslash dot segment (the gap this
#: module exists for), a leading ``..``, a ``.`` segment, and a NUL.
UNSAFE = [
    pytest.param("a\\..\\b", id="backslash-dotdot"),
    pytest.param("../x", id="leading-dotdot"),
    pytest.param("x/./y", id="dot-segment"),
    pytest.param("a\x00b", id="nul"),
]


# ── The shared rule ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("value", UNSAFE)
def test_has_unsafe_segment_refuses(value: str) -> None:
    assert has_unsafe_segment(value)


@pytest.mark.parametrize(
    "value", ["a/b", "a\\b", "a..b/c", ".hidden/x", "/a/b", "", "/"]
)
def test_has_unsafe_segment_accepts(value: str) -> None:
    assert not has_unsafe_segment(value)


@pytest.mark.parametrize("value", [*UNSAFE, "", "/", "\\"])
def test_require_safe_relative_key_refuses(value: str) -> None:
    with pytest.raises(UnsafeRelativeKeyError) as info:
        require_safe_relative_key(value, field="f")
    assert info.value.field == "f"
    if value.strip("/\\"):
        # Caller input never reaches the message.
        assert value not in str(info.value)


@pytest.mark.parametrize(
    ("value", "key"),
    [
        ("a/b", "a/b"),
        ("/a/b/", "a/b"),
        ("a\\b", "a/b"),
    ],
)
def test_require_safe_relative_key_returns_the_normalised_key(
    value: str, key: str
) -> None:
    assert require_safe_relative_key(value, field="f") == key


def test_require_safe_relative_key_accepts_a_staging_path() -> None:
    """The staging root's own leading ``.`` is normalised away, not refused."""
    staging = f"{_env.temporary_path()}/artifacts/x"
    assert require_safe_relative_key(staging, field="f") == "artifacts/x"


def test_unsafe_relative_key_error_is_a_value_error() -> None:
    """Pydantic validators rely on it: only a ValueError becomes a
    ValidationError."""
    assert issubclass(UnsafeRelativeKeyError, ValueError)


# ── The ten sites ────────────────────────────────────────────────────────────


async def _workflow_id(value: str, tmp_path: Path) -> None:
    with pytest.raises(InvalidWorkflowIdError):
        validate_workflow_id(value)


async def _upload_input_storage_subdir(value: str, tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        UploadInput(local_path="x", storage_subdir=value)


async def _declared_file_label(value: str, tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        DeclaredFile(ref=FileReference(storage_path="k"), label=value)


async def _source_storage_path(value: str, tmp_path: Path) -> None:
    with pytest.raises(UnsafeUploadPathError):
        await _list_source_objects(value, create_memory_store())


async def _upload_storage_subdir(value: str, tmp_path: Path) -> None:
    f = tmp_path / "f.txt"
    f.write_bytes(b"x")
    with pytest.raises(UnsafeUploadPathError):
        await upload(
            str(f),
            store=create_memory_store(),
            _app_prefix="run/1",
            storage_subdir=value,
        )


async def _credential_objectstore_key(value: str, tmp_path: Path) -> None:
    with pytest.raises(CredentialParseError):
        await credential_utils.resolve_credential_file(
            f"objectstore://{value}", "keytab.keytab", raise_on_error=True
        )


async def _credential_filename(value: str, tmp_path: Path) -> None:
    with pytest.raises(CredentialParseError):
        credential_utils._require_bare_filename(value)


async def _store_assert_prefix(value: str, tmp_path: Path) -> None:
    # Below an allowed root, so only the dot-segment rule can refuse it.
    with pytest.raises(ValueError, match="plain relative key"):
        resolve_assert_prefix(f"artifacts/apps/{value}")


async def _upload_route_prefix(value: str, tmp_path: Path) -> None:
    assert not valid_upload_prefix(value)


async def _local_upload_path(value: str, tmp_path: Path) -> None:
    with pytest.raises(UnsafeUploadPathError):
        _validate_upload_path(Path(value))


_SITES: dict[str, Callable[[str, Path], Awaitable[None]]] = {
    "dispatch.validate_workflow_id": _workflow_id,
    "UploadInput.storage_subdir": _upload_input_storage_subdir,
    "DeclaredFile.label": _declared_file_label,
    "transfer._list_source_objects": _source_storage_path,
    "transfer.upload(storage_subdir)": _upload_storage_subdir,
    "credentials objectstore:// key": _credential_objectstore_key,
    "credentials file name": _credential_filename,
    "store_assert.resolve_assert_prefix": _store_assert_prefix,
    "object_routes.valid_upload_prefix": _upload_route_prefix,
    "reference._validate_upload_path": _local_upload_path,
}

#: pathlib drops a ``.`` segment when the Path is built, so ``x/./y`` reaches
#: the local-path check as ``x/y``: a local file the filesystem resolves to
#: the same place, with no dot segment left to refuse.
_UNREPRESENTABLE = {("reference._validate_upload_path", "x/./y")}


@pytest.mark.parametrize("site", list(_SITES))
@pytest.mark.parametrize("value", UNSAFE)
async def test_every_site_refuses(site: str, value: str, tmp_path: Path) -> None:
    if (site, value) in _UNREPRESENTABLE:
        pytest.skip("pathlib normalises a '.' segment away before the check")
    await _SITES[site](value, tmp_path)


# ── The guard ────────────────────────────────────────────────────────────────

_ROOT = Path(application_sdk.__file__).parent

#: The one module allowed to spell a dot segment.
_RULE_MODULE = "_storage_keys.py"

#: Modules with a ``".."`` literal that is not a check on a caller-supplied
#: store key or upload path, with the reason. A new entry is a design
#: decision: route the check through ``application_sdk._storage_keys`` instead.
_ALLOWED: dict[str, str] = {
    "contracts/base.py": (
        "checks posixpath.normpath() output for a prefix that climbs out of "
        "output_prefix; derived from config, and it is a prefix test, not a "
        "segment test"
    ),
    "testing/integration/corpus.py": (
        "golden-corpus stage and tenant directory names, read in a pytest process only"
    ),
    "testing/harness/evidence.py": (
        "flattens a bundle's local relative paths, in a pytest process only"
    ),
}


def _dotdot_literals(source: str) -> list[int]:
    """Line numbers of every ``".."`` string literal in *source*."""
    return [
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant) and node.value == ".."
    ]


def _offenders(root: Path) -> dict[str, list[int]]:
    found: dict[str, list[int]] = {}
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel == _RULE_MODULE:
            continue
        lines = _dotdot_literals(path.read_text(encoding="utf-8"))
        if lines:
            found[rel] = lines
    return found


def test_no_inline_dot_segment_check() -> None:
    unexpected = {
        rel: lines for rel, lines in _offenders(_ROOT).items() if rel not in _ALLOWED
    }
    assert not unexpected, (
        "Inline '..' check(s) found. Use has_unsafe_segment or "
        "require_safe_relative_key from application_sdk._storage_keys, so every "
        f"path field refuses the same segments: {unexpected}"
    )


def test_allowlist_has_no_stale_entries() -> None:
    offenders = _offenders(_ROOT)
    stale = sorted(rel for rel in _ALLOWED if rel not in offenders)
    assert not stale, f"Allowlisted modules no longer spell '..': {stale}"


@pytest.mark.parametrize(
    "source",
    [
        'ok = ".." not in key.split("/")',
        'ok = segment not in (".", "..")',
        'SEGMENTS = frozenset({".", ".."})',
    ],
)
def test_guard_sees_the_shapes_it_replaced(source: str) -> None:
    assert _dotdot_literals(source)
