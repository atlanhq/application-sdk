"""Tests for the override check in check_symbol_removals.py (FND-6011).

3.63.0 added a keyword-only ``follow_redirects: bool = False`` to
``BaseClient.execute_http_get_request``. No caller broke, so the removal gate
stayed green, but every app that overrode the method failed pyright on its next
SDK bump. The override check compares, for classes apps subclass, everything an
override has to agree with. The suite pins:

  * the #5379 shape (overloads + implementation) -> one blocking finding that
    names the method and the new parameter;
  * every other breaking change the issue lists, one test each;
  * changes an override survives -> no finding;
  * the escape hatch: a ``!`` title AND a Migration section naming the method;
  * the config: malformed or stale files stop the gate (exit 2).
"""

from __future__ import annotations

import ast
import json
import subprocess
from pathlib import Path

import check_symbol_removals as mod
import pytest

MODULE = "application_sdk.clients.base"
CLIENT = f"{MODULE}:BaseClient"


def snap(source: str, module: str = MODULE) -> mod.Snapshot:
    snapshot = mod.Snapshot(package="application_sdk")
    mod.record_module(snapshot, ast.parse(source), module)
    return snapshot


def method(signature: str, *, prefix: str = "async def", body: str = "...") -> str:
    return f"class BaseClient:\n    {prefix} get{signature}:\n        {body}\n"


def overrides(
    base_src: str,
    head_src: str,
    *,
    commit_subject: str | None = None,
    migration_required: bool = True,
    classes: tuple[str, ...] = (CLIENT,),
) -> list[mod.Finding]:
    findings = mod.compare(
        snap(base_src),
        snap(head_src),
        commit_subject=commit_subject,
        override_classes=classes,
        migration_required=migration_required,
    )
    return [f for f in findings if f.kind == "override"]


def details(base_src: str, head_src: str) -> str:
    found = overrides(base_src, head_src)
    assert len(found) == 1, found
    assert found[0].blocking
    return found[0].detail


# ---------------------------------------------------------------------------
# The #5379 shape
# ---------------------------------------------------------------------------

_GET_3_62 = '''
from typing import Literal, overload

class BaseClient:
    @overload
    async def execute_http_get_request(
        self, url: str, *, raise_on_error: Literal[True]
    ) -> Response: ...
    @overload
    async def execute_http_get_request(
        self, url: str, *, raise_on_error: bool | None = None
    ) -> Response | None: ...
    async def execute_http_get_request(
        self, url: str, *, raise_on_error: bool | None = None
    ) -> Response | None:
        """Send a GET."""
        return None
'''

_GET_3_63 = _GET_3_62.replace(
    "raise_on_error: Literal[True]\n",
    "raise_on_error: Literal[True],\n        follow_redirects: bool = False,\n",
).replace(
    "raise_on_error: bool | None = None\n",
    "raise_on_error: bool | None = None,\n        follow_redirects: bool = False,\n",
)


def test_the_5379_change_fails_and_names_the_method_and_parameter():
    assert _GET_3_63.count("follow_redirects") == 3  # both overloads + the impl
    found = overrides(_GET_3_62, _GET_3_63)
    assert [(f.key, f.blocking) for f in found] == [
        (f"{CLIENT}.execute_http_get_request", True)
    ]
    assert found[0].detail == (
        "new parameter follow_redirects: bool = False (keyword-only) "
        "[implementation, @overload 1, @overload 2]"
    )


def test_the_5379_change_passes_the_caller_side_gate():
    """The reason a separate check is needed: no caller breaks."""
    findings = mod.compare(snap(_GET_3_62), snap(_GET_3_63))
    assert findings == []


def test_the_report_names_the_method_and_how_to_proceed():
    report = mod.render_report(
        overrides(_GET_3_62, _GET_3_63), base_label="v3.62.0", head_label="HEAD"
    )
    assert "1 blocking override break(s)" in report
    assert "BaseClient.execute_http_get_request" in report
    assert "follow_redirects" in report
    assert "## Migration" in report


def test_one_changed_overload_is_reported_against_that_overload():
    head = _GET_3_62.replace(
        "raise_on_error: Literal[True]\n",
        "raise_on_error: Literal[True], timeout: float = 1.0\n",
    )
    assert details(_GET_3_62, head) == (
        "new parameter timeout: float = 1.0 (keyword-only) [@overload 1]"
    )


def test_adding_an_overload_is_reported():
    head = _GET_3_62.replace(
        '    async def execute_http_get_request(\n        self, url: str, *, raise_on_error: bool | None = None\n    ) -> Response | None:\n        """',
        "    @overload\n    async def execute_http_get_request(self, url: bytes) -> None: ...\n"
        '    async def execute_http_get_request(\n        self, url: str, *, raise_on_error: bool | None = None\n    ) -> Response | None:\n        """',
    )
    assert "number of @overload signatures changed: 2 → 3" in details(_GET_3_62, head)


# ---------------------------------------------------------------------------
# Every other breaking change
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("base_sig", "head_sig", "expected"),
    [
        pytest.param(
            "(self, url)",
            "(self, url, retries=3)",
            "new parameter retries = 3 (positional-or-keyword)",
            id="new-optional-positional",
        ),
        pytest.param(
            "(self, url)",
            "(self, url, *args)",
            "new parameter *args (var-positional)",
            id="new-var-positional",
        ),
        pytest.param(
            "(self, url)",
            "(self, url, **kwargs)",
            "new parameter **kwargs (var-keyword)",
            id="new-var-keyword",
        ),
        pytest.param(
            "(self, url, timeout=1)",
            "(self, url)",
            "parameter timeout removed",
            id="removed",
        ),
        pytest.param(
            "(self, url, timeout=1)",
            "(self, url, deadline=1)",
            "new parameter deadline = 1 (positional-or-keyword); "
            "parameter timeout removed",
            id="renamed",
        ),
        pytest.param(
            "(self, url, timeout=1)",
            "(self, url, timeout=5)",
            "parameter timeout default changed: 1 → 5",
            id="changed-default",
        ),
        pytest.param(
            "(self, url, timeout)",
            "(self, url, timeout=5)",
            "parameter timeout gained a default (5)",
            id="gained-default",
        ),
        pytest.param(
            "(self, url, timeout=1)",
            "(self, url, timeout)",
            "parameter timeout lost its default (1)",
            id="lost-default",
        ),
        pytest.param(
            "(self, url, timeout=1)",
            "(self, url, *, timeout=1)",
            "parameter timeout changed kind: positional-or-keyword → keyword-only",
            id="kind-hardened",
        ),
        pytest.param(
            "(self, url, *, timeout=1)",
            "(self, url, timeout=1)",
            "parameter timeout changed kind: keyword-only → positional-or-keyword",
            id="kind-loosened",
        ),
        pytest.param(
            "(self, url, method)",
            "(self, method, url)",
            "positional parameters reordered: (url, method) → (method, url)",
            id="reordered",
        ),
        pytest.param(
            "(self, url) -> Response | None",
            "(self, url) -> Response",
            "return type narrowed: Response | None → Response",
            id="return-narrowed",
        ),
        pytest.param(
            "(self, url) -> Optional[Response]",
            "(self, url) -> Response",
            "return type narrowed: Optional[Response] → Response",
            id="return-narrowed-optional-spelling",
        ),
        pytest.param(
            "(self, url: str)",
            "(self, url: str | bytes)",
            "parameter url type widened: str → str | bytes",
            id="param-type-widened",
        ),
    ],
)
def test_breaking_change(base_sig: str, head_sig: str, expected: str):
    assert details(method(base_sig), method(head_sig)) == expected


def test_sync_to_async_is_breaking():
    detail = details(method("(self)", prefix="def"), method("(self)"))
    assert detail == "became async"


def test_instance_to_static_is_breaking():
    base = method("(self)")
    head = "class BaseClient:\n    @staticmethod\n    async def get():\n        ...\n"
    assert details(base, head) == "changed from a instance to a static method"


def test_an_inherited_method_is_covered_and_reported_once(tmp_path: Path):
    """A change on a parent reaches each listed subclass; one finding names them."""

    def tree(root: Path, sig: str) -> mod.Snapshot:
        pkg = root / "application_sdk"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("")
        (pkg / "base.py").write_text(
            f"class _Root:\n    def run(self{sig}): ...\n\n"
            "class App(_Root):\n    pass\n\n"
            "class SqlApp(App):\n    pass\n"
        )
        return mod.build_snapshot(root)

    found = [
        f
        for f in mod.compare(
            tree(tmp_path / "base", ""),
            tree(tmp_path / "head", ", *, fast=False"),
            override_classes=(
                "application_sdk.base:App",
                "application_sdk.base:SqlApp",
            ),
        )
        if f.kind == "override"
    ]
    assert [f.key for f in found] == ["application_sdk.base:App.run"]
    assert found[0].detail == (
        "new parameter fast = False (keyword-only) (also inherited by SqlApp.run)"
    )


# ---------------------------------------------------------------------------
# Changes an override survives
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("base_src", "head_src"),
    [
        pytest.param(
            method("(self, url)"),
            method("(self, url)", body='"""Now documented."""'),
            id="docstring",
        ),
        pytest.param(
            method("(self, url)"),
            method("(self, url)", body="return url.upper()"),
            id="body",
        ),
        pytest.param(
            method("(self, url)"),
            method("(self, url)") + "    def head(self, url, *, follow=False): ...\n",
            id="new-method",
        ),
        pytest.param(
            method("(self, url) -> Response"),
            method("(self, url) -> Response | None"),
            id="return-widened",
        ),
        pytest.param(
            method("(self, url: str | bytes)"),
            method("(self, url: str)"),
            id="param-type-narrowed",
        ),
        pytest.param(
            method("(self, url: Any)"),
            method("(self, url: object)"),
            id="unrankable-type-rewrite",
        ),
        pytest.param(
            method("(self, url: 'str')"),
            method("(self, url: str)"),
            id="string-annotation-unquoted",
        ),
        pytest.param(
            method("(self, url) -> Optional[Response]"),
            method("(self, url) -> Response | None"),
            id="optional-respelled-as-union",
        ),
    ],
)
def test_compatible_change_is_not_reported(base_src: str, head_src: str):
    assert overrides(base_src, head_src) == []


def test_private_method_change_is_not_reported():
    base = "class BaseClient:\n    def _send(self, url): ...\n"
    head = "class BaseClient:\n    def _send(self, url, *, retries=3): ...\n"
    assert overrides(base, head) == []


def test_init_is_not_covered():
    """pyright does not check ``__init__`` overrides against the base."""
    base = "class BaseClient:\n    def __init__(self, url): ...\n"
    head = "class BaseClient:\n    def __init__(self, url, *, retries=3): ...\n"
    assert overrides(base, head) == []


def test_a_class_not_listed_is_not_covered():
    assert overrides(_GET_3_62, _GET_3_63, classes=("other.module:Thing",)) == []


def test_a_method_the_base_deprecated_is_not_covered():
    base = method("(self, url)").replace(
        "    async def", "    @deprecated('x')\n    async def"
    )
    head = method("(self, url, *, retries=3)")
    assert overrides(base, head) == []


# ---------------------------------------------------------------------------
# The escape hatch
# ---------------------------------------------------------------------------

_MIGRATION = (
    "feat(clients)!: follow same-host redirects\n\n"
    "Some context.\n\n"
    "## Migration\n\n"
    "Apps that override `BaseClient.execute_http_get_request` add the keyword-only\n"
    "`follow_redirects: bool = False` to the override and to both overloads.\n"
)


def test_declared_break_with_migration_notes_is_advisory():
    found = overrides(_GET_3_62, _GET_3_63, commit_subject=_MIGRATION)
    assert [f.blocking for f in found] == [False]
    report = mod.render_report(found, base_label="v3.62.0", head_label="HEAD")
    assert "1 declared override break(s)" in report


def test_declared_break_without_migration_notes_stays_blocking():
    found = overrides(
        _GET_3_62, _GET_3_63, commit_subject="feat(clients)!: follow redirects\n\nBody."
    )
    assert [f.blocking for f in found] == [True]
    assert (
        "Migration section does not name BaseClient.execute_http_get_request, "
        "follow_redirects"
    ) in found[0].detail


def test_migration_notes_without_a_declared_break_stay_blocking():
    found = overrides(
        _GET_3_62,
        _GET_3_63,
        commit_subject=_MIGRATION.replace("feat(clients)!:", "feat(clients):"),
    )
    assert [f.blocking for f in found] == [True]


def test_migration_notes_must_name_the_method():
    text = _MIGRATION.replace("execute_http_get_request", "execute_http_post_request")
    found = overrides(_GET_3_62, _GET_3_63, commit_subject=text)
    assert [f.blocking for f in found] == [True]


def test_a_name_only_migration_note_stays_blocking():
    """F-daddae: naming the method says nothing an app can act on."""
    text = (
        "feat(clients)!: follow redirects\n\n## Migration\n\n"
        "BaseClient.execute_http_get_request changes.\n"
    )
    found = overrides(_GET_3_62, _GET_3_63, commit_subject=text)
    assert [f.blocking for f in found] == [True]
    assert found[0].detail.endswith("does not name follow_redirects")


def test_the_review_example_of_a_name_only_note_stays_blocking():
    """F-daddae's exact example: the method named, nothing to act on."""
    text = "feat!: x\n\n## Migration\n\nexecute_http_get_request changes.\n"
    found = overrides(_GET_3_62, _GET_3_63, commit_subject=text)
    assert [f.blocking for f in found] == [True]


def test_the_bare_method_name_does_not_document_the_break():
    """F-b8ba68: ``close`` alone would also match BaseSQLClient.close."""
    text = _MIGRATION.replace(
        "BaseClient.execute_http_get_request", "execute_http_get_request"
    )
    found = overrides(_GET_3_62, _GET_3_63, commit_subject=text)
    assert [f.blocking for f in found] == [True]


def test_a_note_for_one_class_does_not_waive_a_same_named_break_on_another():
    """F-b8ba68: BaseClient.close and BaseSQLClient.close are different methods."""
    base = (
        "class BaseClient:\n    def close(self): ...\n\n"
        "class BaseSQLClient:\n    def close(self): ...\n"
    )
    head = base.replace("def close(self)", "def close(self, *, force=False)")
    text = (
        "feat!: closing can be forced\n\n## Migration\n\n"
        "Apps that override BaseClient.close add `force=False`.\n"
    )
    found = overrides(
        base,
        head,
        commit_subject=text,
        classes=(CLIENT, f"{MODULE}:BaseSQLClient"),
    )
    assert {(f.key, f.blocking) for f in found} == {
        (f"{CLIENT}.close", False),
        (f"{MODULE}:BaseSQLClient.close", True),
    }


@pytest.mark.parametrize(
    ("base_sig", "head_sig", "word"),
    [
        pytest.param(
            "(self, url) -> Response | None",
            "(self, url) -> Response",
            "Response",
            id="return",
        ),
        pytest.param("(self, url)", "(self, url, *rest)", "rest", id="var-positional"),
    ],
)
def test_the_note_must_name_what_changed(base_sig: str, head_sig: str, word: str):
    note = "feat!: x\n\n## Migration\n\nOverrides of BaseClient.get must change.\n"
    found = overrides(method(base_sig), method(head_sig), commit_subject=note)
    assert [f.blocking for f in found] == [True]
    found = overrides(
        method(base_sig), method(head_sig), commit_subject=note + f"Use {word}.\n"
    )
    assert [f.blocking for f in found] == [False]


def test_a_method_named_outside_the_migration_section_does_not_count():
    text = (
        "feat(clients)!: change execute_http_get_request\n\n"
        "## Summary\n\nexecute_http_get_request changes.\n\n"
        "## Migration\n\nSee the summary.\n\n"
        "## Testing\n\nexecute_http_get_request is tested.\n"
    )
    found = overrides(_GET_3_62, _GET_3_63, commit_subject=text)
    assert [f.blocking for f in found] == [True]


def test_a_subsection_stays_inside_the_migration_section():
    text = (
        "fix!: x\n\n## Migration\n\nIntro.\n\n### Clients\n\n"
        "execute_http_get_request takes follow_redirects.\n\n## Testing\n\nNone.\n"
    )
    assert "execute_http_get_request" in mod.migration_notes(text)
    assert "None." not in mod.migration_notes(text)


def test_a_heading_in_the_title_line_is_ignored():
    assert mod.migration_notes("## Migration execute_http_get_request") == ""


def test_in_the_merge_queue_a_declared_break_alone_passes():
    found = overrides(
        _GET_3_62,
        _GET_3_63,
        commit_subject="feat(clients)!: follow redirects (#5379)\n",
        migration_required=False,
    )
    assert [f.blocking for f in found] == [False]


def test_in_the_merge_queue_an_undeclared_break_still_blocks():
    found = overrides(
        _GET_3_62,
        _GET_3_63,
        commit_subject="feat(clients): follow redirects (#5379)\n",
        migration_required=False,
    )
    assert [f.blocking for f in found] == [True]


# ---------------------------------------------------------------------------
# Snapshot round-trip
# ---------------------------------------------------------------------------


def test_shapes_and_overloads_survive_the_json_round_trip():
    snapshot = snap(_GET_3_63)
    restored = mod.Snapshot.from_json(snapshot.to_json())
    assert restored.symbols == snapshot.symbols
    symbol = restored.symbols[f"{CLIENT}.execute_http_get_request"]
    assert symbol.shape is not None and symbol.shape.is_async
    assert len(symbol.overloads) == 2


def _legacy(source: str) -> mod.Snapshot:
    raw = json.loads(snap(source).to_json())
    for record in raw["symbols"].values():
        record.pop("shape", None)
        record.pop("overloads", None)
    return mod.Snapshot.from_json(json.dumps(raw))


def test_an_old_snapshot_without_shapes_stops_the_override_check():
    """F-47d0a4: a snapshot written before FND-6011 has no shapes. Reading it
    as "no override breaks" would pass the #5379 change, so the gate refuses."""
    with pytest.raises(ValueError, match="no signature shape"):
        mod.compare(_legacy(_GET_3_62), snap(_GET_3_63), override_classes=(CLIENT,))


def test_override_changes_rejects_a_symbol_without_a_shape():
    key = f"{CLIENT}.execute_http_get_request"
    with pytest.raises(ValueError, match="no signature shape"):
        mod.override_changes(
            _legacy(_GET_3_62).symbols[key], snap(_GET_3_63).symbols[key]
        )


def test_an_old_snapshot_is_rejected_even_when_the_method_became_a_constant():
    """F-a6fecb: the base's missing shape is checked before the head's kind."""
    head = "class BaseClient:\n    execute_http_get_request = None\n"
    key = f"{CLIENT}.execute_http_get_request"
    head_snap = snap(head)
    head_snap.symbols[key] = mod.Symbol(
        module=MODULE,
        qualname="BaseClient.execute_http_get_request",
        kind=mod.SymbolKind.CONSTANT,
        deprecated=False,
    )
    with pytest.raises(ValueError, match="no signature shape"):
        mod.compare(_legacy(_GET_3_62), head_snap, override_classes=(CLIENT,))


def test_a_method_that_became_a_non_method_is_an_override_break():
    """No override of a constant is still an override; the caller side is blind
    to it because it compares only like kinds."""
    key = f"{CLIENT}.execute_http_get_request"
    head_snap = snap("class BaseClient:\n    pass\n")
    head_snap.symbols[key] = mod.Symbol(
        module=MODULE,
        qualname="BaseClient.execute_http_get_request",
        kind=mod.SymbolKind.CONSTANT,
        deprecated=False,
    )
    found = [
        f
        for f in mod.compare(snap(_GET_3_62), head_snap, override_classes=(CLIENT,))
        if f.kind == "override"
    ]
    assert [(f.key, f.blocking) for f in found] == [(key, True)]
    assert found[0].detail == "is no longer a method (now a constant)"


def test_an_old_snapshot_is_fine_without_the_override_check():
    assert mod.compare(_legacy(_GET_3_62), snap(_GET_3_63)) == []


def test_cli_compare_exits_2_on_an_old_snapshot(tmp_path: Path):
    base = tmp_path / "base.json"
    head = tmp_path / "head.json"
    base.write_text(_legacy(_GET_3_62).to_json())
    head.write_text(snap(_GET_3_63).to_json())
    config = _config(tmp_path, {CLIENT: "fleet apps override it"})
    code = mod.main(
        [
            "compare",
            "--base", str(base),
            "--head", str(head),
            "--override-config", str(config),
        ]
    )  # fmt: skip
    assert code == 2


# ---------------------------------------------------------------------------
# The config
# ---------------------------------------------------------------------------


def test_the_shipped_config_names_classes_that_exist_at_head():
    """Guards the real file: a class that moves must be updated here."""
    repo = Path(__file__).resolve().parents[3]
    classes = mod.load_override_classes(mod.DEFAULT_OVERRIDE_CONFIG)
    assert "application_sdk.clients.base:BaseClient" in classes
    mod.verify_override_classes(classes, mod.build_snapshot(repo))


@pytest.mark.parametrize(
    ("payload", "error"),
    [
        pytest.param({}, "non-empty 'classes'", id="no-classes"),
        pytest.param({"classes": {}}, "non-empty 'classes'", id="empty"),
        pytest.param({"classes": ["a:B"]}, "non-empty 'classes'", id="not-an-object"),
        pytest.param({"classes": {"BaseClient": "x"}}, "module:Class", id="no-module"),
        pytest.param({"classes": {"a:B.c": "x"}}, "module:Class", id="a-method"),
        pytest.param({"classes": {"a:B": ""}}, "evidence", id="no-evidence"),
    ],
)
def test_a_malformed_config_is_rejected(tmp_path: Path, payload: object, error: str):
    path = tmp_path / "override_surface.json"
    path.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match=error):
        mod.load_override_classes(path)


def test_a_listed_class_missing_at_head_is_rejected():
    with pytest.raises(ValueError, match="Gone"):
        mod.verify_override_classes([CLIENT, f"{MODULE}:Gone"], snap(_GET_3_62))


def _git_repo(tmp_path: Path, base_src: str, head_src: str) -> Path:
    repo = tmp_path / "repo"
    pkg = repo / "application_sdk" / "clients"
    pkg.mkdir(parents=True)
    (repo / "application_sdk" / "__init__.py").write_text("")
    (pkg / "__init__.py").write_text("")
    (pkg / "base.py").write_text(base_src)

    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=repo,
            check=True,
            capture_output=True,
        )

    git("init", "-q")
    git("add", ".")
    git("commit", "-q", "--no-gpg-sign", "-m", "base")
    (pkg / "base.py").write_text(head_src)
    return repo


def _config(tmp_path: Path, classes: dict[str, str]) -> Path:
    path = tmp_path / "override_surface.json"
    path.write_text(json.dumps({"classes": classes}))
    return path


def test_cli_check_fails_on_the_5379_change(tmp_path: Path):
    repo = _git_repo(tmp_path, _GET_3_62, _GET_3_63)
    config = _config(tmp_path, {CLIENT: "fleet apps override it"})
    summary = tmp_path / "summary.md"
    code = mod.main(
        [
            "check",
            "--repo", str(repo),
            "--base-ref", "HEAD",
            "--override-config", str(config),
            "--event-name", "pull_request",
            "--summary-file", str(summary),
        ]
    )  # fmt: skip
    assert code == 1
    assert "follow_redirects" in summary.read_text()


def test_cli_check_passes_a_declared_and_documented_break(tmp_path: Path):
    repo = _git_repo(tmp_path, _GET_3_62, _GET_3_63)
    config = _config(tmp_path, {CLIENT: "fleet apps override it"})
    subject = tmp_path / "subject.txt"
    subject.write_text(_MIGRATION)
    code = mod.main(
        [
            "check",
            "--repo", str(repo),
            "--base-ref", "HEAD",
            "--override-config", str(config),
            "--event-name", "pull_request",
            "--commit-subject-file", str(subject),
        ]
    )  # fmt: skip
    assert code == 0


def test_cli_check_exits_2_on_a_stale_config(tmp_path: Path):
    repo = _git_repo(tmp_path, _GET_3_62, _GET_3_62)
    config = _config(tmp_path, {f"{MODULE}:Renamed": "fleet apps override it"})
    code = mod.main(
        [
            "check",
            "--repo", str(repo),
            "--base-ref", "HEAD",
            "--override-config", str(config),
        ]
    )  # fmt: skip
    assert code == 2
