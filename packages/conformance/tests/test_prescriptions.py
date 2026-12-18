"""Meta-tests for the P-series prescription checks (P001–P015).

These checks are shipped in the conformance package and fanned out across the
fleet — a buggy check false-positives across hundreds of apps and triggers
spurious remediations (BLDX-1394).  So each rule is tested to fire *exactly*
when it should and stay silent otherwise: both false positives and false
negatives are guarded.
"""

from __future__ import annotations

from pathlib import Path

import msgspec
import pytest

from conformance.suite.checks.prescriptions import main, scan_all, scan_text
from conformance.suite.rules import get_rule
from conformance.suite.schema import SarifReport, derive_disposition, validate_sarif
from conformance.suite.schema.disposition import Disposition, EnforcementTier
from tests._helpers import scan_files


def _ids(src: str) -> list[str]:
    return [f.rule_id for f in scan_text(src, "x.py")]


def _scan_one(tmp_path: Path, src: str) -> list:
    """Convenience: write *src* to a single file and run the cross-file scanner."""
    p = tmp_path / "m.py"
    p.write_text(src)
    return scan_all([p], tmp_path)


# ── P001 UnboundedContractFields ───────────────────────────────────────────────


def test_p001_fires_on_unbounded_input() -> None:
    src = "class MyInput(Input, allow_unbounded_fields=True):\n    pass\n"
    findings = scan_text(src, "x.py")
    assert [f.rule_id for f in findings] == ["P001"]
    assert findings[0].line == 1


def test_p001_fires_with_mixin_and_other_bases() -> None:
    src = "class O(PublishInputMixin, Output, allow_unbounded_fields=True):\n    x: str = ''\n"
    assert _ids(src) == ["P001"]


def test_p001_silent_on_plain_contract() -> None:
    assert _ids("class MyInput(Input):\n    pass\n") == []


def test_p001_silent_when_explicitly_false() -> None:
    src = "class MyInput(Input, allow_unbounded_fields=False):\n    pass\n"
    assert _ids(src) == []


def test_p001_silent_on_falsy_literals() -> None:
    # Literal-falsy values are genuine opt-back-ins (runtime `if x:` is False).
    for val in ("None", "0", "''"):
        src = f"class MyInput(Input, allow_unbounded_fields={val}):\n    pass\n"
        assert _ids(src) == [], f"should not fire on ={val}"


def test_p001_fires_on_truthy_non_true_values() -> None:
    # Runtime opt-out is `if allow_unbounded_fields:` — any truthy value opts
    # out, so =1 must be caught (was a false-negative when matching only `True`).
    assert _ids("class A(Input, allow_unbounded_fields=1):\n    pass\n") == ["P001"]


def test_p001_fires_on_dynamic_value() -> None:
    # A runtime-controlled opt-out on a BLOCK rule must be surfaced for review,
    # not silently missed.
    assert _ids(
        "FLAG = True\nclass A(Input, allow_unbounded_fields=FLAG):\n    pass\n"
    ) == ["P001"]
    assert _ids("class A(Input, allow_unbounded_fields=(1 == 1)):\n    pass\n") == [
        "P001"
    ]


def test_p001_silent_on_unrelated_class_keyword() -> None:
    # A different class keyword (e.g. metaclass) must not trip the rule.
    src = "class MyInput(Input, metaclass=ABCMeta):\n    pass\n"
    assert _ids(src) == []


def test_p001_suppressed_by_directive_line_above() -> None:
    src = (
        "# conformance: ignore[P001] generic cleanup payload — fields vary by app\n"
        "class CleanupInput(Input, allow_unbounded_fields=True):\n"
        "    pass\n"
    )
    findings = scan_text(src, "x.py")
    assert len(findings) == 1
    assert findings[0].rule_id == "P001"
    assert findings[0].suppressed is True
    assert "cleanup" in (findings[0].suppression_justification or "")


def test_p001_suppressed_by_trailing_directive() -> None:
    src = "class CleanupInput(Input, allow_unbounded_fields=True):  # conformance: ignore[P001] legit\n    pass\n"
    findings = scan_text(src, "x.py")
    assert findings[0].suppressed is True


# ── tier / disposition / gate ───────────────────────────────────────────────────


def test_p001_is_block_tier() -> None:
    # P-series is suppress-only / above-the-bar (BLDX-1428).
    assert get_rule("P001").tier is EnforcementTier.BLOCK


def test_p001_block_violation_fails_the_gate(tmp_path: Path) -> None:
    """An unsuppressed P001 (BLOCK) declaration fails the gate (exit 1)."""
    (tmp_path / "m.py").write_text(
        "class MyInput(Input, allow_unbounded_fields=True):\n    pass\n"
    )
    code = main(["--root", str(tmp_path), str(tmp_path / "m.py")])
    assert code == 1


def test_p001_suppressed_declaration_keeps_gate_green(tmp_path: Path) -> None:
    """A justified inline suppression clears the gate (exit 0) — suppress-only path."""
    (tmp_path / "m.py").write_text(
        "# conformance: ignore[P001] generic cleanup payload\n"
        "class MyInput(Input, allow_unbounded_fields=True):\n    pass\n"
    )
    code = main(["--root", str(tmp_path), str(tmp_path / "m.py")])
    assert code == 0


def test_p001_result_is_failing_disposition(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text(
        "class MyInput(Input, allow_unbounded_fields=True):\n    pass\n"
    )
    sarif_file = tmp_path / "out.sarif"
    main(
        [
            "--root",
            str(tmp_path),
            str(tmp_path / "m.py"),
            "--sarif-output",
            str(sarif_file),
        ]
    )
    report = SarifReport.model_validate(msgspec.json.decode(sarif_file.read_text()))
    dispositions = [derive_disposition(r) for r in report.runs[0].results]
    assert dispositions == [Disposition.FAILING]


def test_p001_sarif_output_validates(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text(
        "class MyInput(Input, allow_unbounded_fields=True):\n    pass\n"
    )
    sarif_file = tmp_path / "out.sarif"
    main(
        [
            "--root",
            str(tmp_path),
            str(tmp_path / "m.py"),
            "--sarif-output",
            str(sarif_file),
        ]
    )
    report = SarifReport.model_validate(msgspec.json.decode(sarif_file.read_text()))
    validate_sarif(report)


# ── P003 ErrorCodePrefixMismatch ──────────────────────────────────────────────


def test_p003_silent_on_correctly_prefixed_subclass(tmp_path: Path) -> None:
    src = (
        "from typing import ClassVar\n"
        "class IamTokenError(AuthError):\n"
        '    code: ClassVar[str] = "AUTH_MYSQL_IAM_TOKEN"\n'
    )
    findings = _scan_one(tmp_path, src)
    assert [f.rule_id for f in findings] == []


def test_p003_fires_on_wrong_prefix(tmp_path: Path) -> None:
    src = (
        "from typing import ClassVar\n"
        "class AppNotFoundError(InvalidInputError):\n"
        '    code: ClassVar[str] = "APP_NOT_FOUND"\n'
    )
    findings = _scan_one(tmp_path, src)
    assert len(findings) == 1
    assert findings[0].rule_id == "P003"
    assert "INVALID_INPUT_" in findings[0].message
    assert "APP_NOT_FOUND" in findings[0].message


def test_p003_fires_on_missing_code_declaration(tmp_path: Path) -> None:
    """Subclasses (transitive) of a leaf must declare their own code."""
    src = "class SilentSubclass(InternalError):\n    pass\n"
    findings = _scan_one(tmp_path, src)
    assert len(findings) == 1
    assert findings[0].rule_id == "P003"
    assert "does not declare its own" in findings[0].message
    assert "INTERNAL_" in findings[0].message


def test_p003_fires_on_bare_leaf_prefix_without_underscore(tmp_path: Path) -> None:
    """A subclass that reuses the bare leaf code (e.g. ``"AUTH"``) collapses with
    the leaf — must add a suffix after the prefix underscore."""
    src = (
        "from typing import ClassVar\n"
        "class GenericAuth(AuthError):\n"
        '    code: ClassVar[str] = "AUTH"\n'
    )
    findings = _scan_one(tmp_path, src)
    assert [f.rule_id for f in findings] == ["P003"]


def test_p003_silent_on_leaf_class_itself(tmp_path: Path) -> None:
    """The 15 leaves themselves declare ``code = "<PREFIX>"`` — that's the
    canonical source, not a violation."""
    src = (
        "from typing import ClassVar\n"
        "class AuthError(AppError):\n"
        '    code: ClassVar[str] = "AUTH"\n'
    )
    findings = _scan_one(tmp_path, src)
    assert findings == []


def test_p003_silent_on_classes_outside_apperror_tree(tmp_path: Path) -> None:
    """A class with a ``code`` attribute that isn't an AppError subclass is out of scope."""
    src = (
        "from typing import ClassVar\n"
        "class UnrelatedThing(SomeOtherBase):\n"
        '    code: ClassVar[str] = "WHATEVER"\n'
    )
    findings = _scan_one(tmp_path, src)
    assert findings == []


def test_p003_resolves_transitive_inheritance_in_one_file(tmp_path: Path) -> None:
    """Pass-through intermediate (no ``code``) flagged; concrete grandchild OK."""
    src = (
        "from typing import ClassVar\n"
        "class _SqlAuth(AuthError):\n"  # intermediate, no code → flagged
        "    pass\n"
        "class SqlAuthFailed(_SqlAuth):\n"  # transitively under AuthError
        '    code: ClassVar[str] = "AUTH_SQL_FAILED"\n'
    )
    findings = _scan_one(tmp_path, src)
    rule_ids = [f.rule_id for f in findings]
    assert rule_ids == ["P003"]
    # The intermediate's missing-code message names the leaf prefix
    assert "AUTH" in findings[0].message
    assert "_SqlAuth" in findings[0].message


def test_p003_resolves_transitive_inheritance_across_files(tmp_path: Path) -> None:
    """The cross-file class registry walks bases that live in another module."""
    files = {
        "a.py": (
            "from typing import ClassVar\n"
            "class _SqlAuthBase(AuthError):\n"
            '    code: ClassVar[str] = "AUTH_SQL"\n'  # itself well-prefixed
        ),
        "b.py": (
            "from typing import ClassVar\n"
            "from a import _SqlAuthBase\n"
            "class WrongPrefixError(_SqlAuthBase):\n"
            '    code: ClassVar[str] = "DEPENDENCY_UNAVAILABLE_SQL_BAD"\n'
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    rule_ids = [f.rule_id for f in findings]
    assert rule_ids == ["P003"]
    assert "AUTH_" in findings[0].message
    assert "WrongPrefixError" in findings[0].message


def test_p003_resolves_transitive_chain_with_intermediate_in_separate_file(
    tmp_path: Path,
) -> None:
    """B → A → InternalError, all in different files: B flagged on wrong prefix."""
    files = {
        "leaf_proxy.py": (
            "from typing import ClassVar\n"
            "class _IntermediateOk(InternalError):\n"
            '    code: ClassVar[str] = "INTERNAL_INTERMEDIATE"\n'
        ),
        "concrete.py": (
            "from typing import ClassVar\n"
            "class GrandchildBad(_IntermediateOk):\n"
            '    code: ClassVar[str] = "AUTH_MIXED_UP"\n'
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    assert [f.rule_id for f in findings] == ["P003"]


def test_p003_handles_attribute_access_in_base(tmp_path: Path) -> None:
    """``class Foo(application_sdk.errors.AuthError)`` resolves via attribute access."""
    src = (
        "import application_sdk.errors as errors\n"
        "from typing import ClassVar\n"
        "class WeirdAuth(errors.AuthError):\n"
        '    code: ClassVar[str] = "INTERNAL_WRONG"\n'
    )
    findings = _scan_one(tmp_path, src)
    assert [f.rule_id for f in findings] == ["P003"]


def test_p003_handles_aliased_leaf_import(tmp_path: Path) -> None:
    """A leaf imported under a private alias (``InternalError as _InternalError``)
    must still be recognised as the leaf — otherwise aliased subclasses become
    silent false-negatives."""
    src = (
        "from application_sdk.errors.leaves import InternalError as _InternalError\n"
        "from typing import ClassVar\n"
        "class AppContextError(_InternalError):\n"
        '    code: ClassVar[str] = "APP_CONTEXT"\n'
    )
    findings = _scan_one(tmp_path, src)
    assert [f.rule_id for f in findings] == ["P003"]
    assert "INTERNAL_" in findings[0].message


def test_p003_aliased_import_with_correct_prefix_is_silent(tmp_path: Path) -> None:
    src = (
        "from application_sdk.errors.leaves import AuthError as _Auth\n"
        "from typing import ClassVar\n"
        "class TokenError(_Auth):\n"
        '    code: ClassVar[str] = "AUTH_OAUTH_TOKEN"\n'
    )
    findings = _scan_one(tmp_path, src)
    assert findings == []


def test_p003_fires_on_plain_code_assign_without_classvar_annotation(
    tmp_path: Path,
) -> None:
    """Plain ``code = "..."`` (no ClassVar annotation) is still extracted and checked."""
    src = 'class WrongPlain(InternalError):\n    code = "AUTH_BAD"\n'
    findings = _scan_one(tmp_path, src)
    assert [f.rule_id for f in findings] == ["P003"]


def test_p003_silent_on_non_string_code_constant(tmp_path: Path) -> None:
    """``code = 123`` (non-string Constant) is ignored — not extracted as a code string."""
    src = "class NumericCode(InternalError):\n    code = 123\n"
    findings = _scan_one(tmp_path, src)
    # Treated as missing code declaration; still fires P003 but must not crash.
    assert [f.rule_id for f in findings] == ["P003"]
    assert "does not declare" in findings[0].message


def test_p003_silent_on_dynamic_code_value(tmp_path: Path) -> None:
    """``code = SOME_VAR`` resolves through the module-level constant.

    The class DOES declare a code; it just isn't inline. With ``CODE`` set to
    a correctly-prefixed literal there is nothing to report."""
    src = "CODE = 'INTERNAL_X'\nclass DynCode(InternalError):\n    code = CODE\n"
    findings = _scan_one(tmp_path, src)
    assert [f.rule_id for f in findings] == []


def test_p003_fires_on_dynamic_code_value_with_wrong_prefix(tmp_path: Path) -> None:
    """Resolving the indirection makes the finding accurate: the code exists
    and its PREFIX is wrong — not "does not declare"."""
    src = "CODE = 'Atlan-X-500-01'\nclass DynCode(InternalError):\n    code = CODE\n"
    findings = _scan_one(tmp_path, src)
    assert [f.rule_id for f in findings] == ["P003"]
    assert "Atlan-X-500-01" in findings[0].message
    assert "does not declare" not in findings[0].message


def test_p003_unresolvable_code_still_fires(tmp_path: Path) -> None:
    """A value the scanner cannot prove (a call result) keeps today's
    conservative behaviour — resolution narrows nothing it cannot read."""
    src = (
        "def build() -> str:\n    return 'INTERNAL_X'\n\n"
        "class DynCode(InternalError):\n    code = build()\n"
    )
    findings = _scan_one(tmp_path, src)
    assert [f.rule_id for f in findings] == ["P003"]
    assert "does not declare" in findings[0].message


_CODES_MODULE_OK = """\
class AppErrorCode:
    def __init__(self, code: str) -> None:
        self.code = code

FT_INTERNAL_DUCKDB_INIT = AppErrorCode(code="INTERNAL_FT_DUCKDB_INIT")
"""

_CODES_MODULE_LEGACY = """\
class AppErrorCode:
    def __init__(self, code: str) -> None:
        self.code = code

FT_INTERNAL_DUCKDB_INIT = AppErrorCode(code="Atlan-FT-INTERNAL-500-01")
"""

_FAILURES_MODULE = """\
from typing import ClassVar

from app.errors import codes


class DuckDbInitError(InternalError):
    code: ClassVar[str] = codes.FT_INTERNAL_DUCKDB_INIT.code
"""


def test_p003_silent_on_cross_file_code_constant(tmp_path: Path) -> None:
    """The fleet's connector apps keep codes in their own module and
    reference them as ``codes.X.code``. That indirection is a declaration —
    with the prescribed prefix it must be silent."""
    findings = scan_files(
        scan_all,
        tmp_path,
        {
            "app/errors/codes.py": _CODES_MODULE_OK,
            "app/errors/failures.py": _FAILURES_MODULE,
        },
    )
    assert [f.rule_id for f in findings] == []


def test_p003_fires_on_cross_file_code_constant_with_wrong_prefix(
    tmp_path: Path,
) -> None:
    """Same shape carrying a legacy ``Atlan-*`` code fires — and names the
    code, so the app can see what to rename. Live: atlan-fivetran-app, 23
    findings that all read 'does not declare' while every class declared
    one."""
    findings = scan_files(
        scan_all,
        tmp_path,
        {
            "app/errors/codes.py": _CODES_MODULE_LEGACY,
            "app/errors/failures.py": _FAILURES_MODULE,
        },
    )
    assert [f.rule_id for f in findings] == ["P003"]
    assert "Atlan-FT-INTERNAL-500-01" in findings[0].message
    assert "INTERNAL_" in findings[0].message
    assert "does not declare" not in findings[0].message


def test_p003_silent_on_abstract_intermediate_with_directive(tmp_path: Path) -> None:
    """An abstract intermediate without a ``code`` can opt out with a directive."""
    src = (
        "# conformance: ignore[P003] genuinely abstract intermediate\n"
        "class _AbstractMid(InternalError):\n"
        "    pass\n"
    )
    findings = _scan_one(tmp_path, src)
    # Finding still emitted, but suppressed=True → gate stays green
    assert [f.rule_id for f in findings] == ["P003"]
    assert findings[0].suppressed is True


def test_p003_suppressed_by_directive_on_code_line(tmp_path: Path) -> None:
    src = (
        "from typing import ClassVar\n"
        "class WrongCode(InvalidInputError):\n"
        '    code: ClassVar[str] = "APP_NOT_FOUND"  # conformance: ignore[P003] deprecated v4.0 shim\n'
    )
    findings = _scan_one(tmp_path, src)
    assert findings[0].suppressed is True
    assert "shim" in (findings[0].suppression_justification or "")


def test_p003_handles_cycle_without_recursion_error(tmp_path: Path) -> None:
    """Self-referential or mutually-recursive base chains must not raise."""
    files = {
        "a.py": "class A(B): pass\n",
        "b.py": "class B(A): pass\n",
    }
    # Should resolve to None for both (cycle, no leaf reached) and emit nothing.
    findings = scan_files(scan_all, tmp_path, files)
    assert findings == []


def test_p003_first_wins_on_global_class_name_collision(tmp_path: Path) -> None:
    """When two files define a class with the same name, the first-seen record
    is used as the resolution source — this is best-effort, not a feature."""
    # Test purely confirms no crash; behaviour documented in scan_all.
    files = {
        "a.py": "class _Pivot(AuthError):\n    pass\n",
        "b.py": "class _Pivot(InternalError):\n    pass\n",
    }
    findings = scan_files(scan_all, tmp_path, files)
    # Both _Pivot definitions are intermediates without code — both flagged.
    assert all(f.rule_id == "P003" for f in findings)
    assert len(findings) == 2


def test_p003_collision_concrete_child_resolves_to_first_seen_prefix(
    tmp_path: Path,
) -> None:
    """A downstream child of the colliding name resolves to the first-seen definition."""
    files = {
        "a.py": "class _Pivot(AuthError):\n    pass\n",  # first-seen → AUTH
        "b.py": "class _Pivot(InternalError):\n    pass\n",
        "c.py": (
            "from typing import ClassVar\n"
            "class Concrete(_Pivot):\n"
            '    code: ClassVar[str] = "INTERNAL_CONCRETE"\n'
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    concrete = [f for f in findings if "Concrete" in f.message]
    assert len(concrete) == 1
    # First-seen _Pivot is from a.py (AuthError) — INTERNAL_ prefix is wrong
    assert "AUTH_" in concrete[0].message


def test_p003_first_base_wins_on_multiple_leaf_bases(tmp_path: Path) -> None:
    """class X(AuthError, InternalError): first base in list order picks the prefix."""
    src = (
        "from typing import ClassVar\n"
        "class MultiLeaf(AuthError, InternalError):\n"
        '    code: ClassVar[str] = "INTERNAL_MIXED"\n'
    )
    findings = _scan_one(tmp_path, src)
    assert [f.rule_id for f in findings] == ["P003"]
    # AUTH wins (first base) — INTERNAL_ code is wrong
    assert "AUTH_" in findings[0].message


def test_p003_multi_leaf_correct_first_prefix_is_silent(tmp_path: Path) -> None:
    src = (
        "from typing import ClassVar\n"
        "class MultiLeaf(AuthError, InternalError):\n"
        '    code: ClassVar[str] = "AUTH_MIXED"\n'
    )
    findings = _scan_one(tmp_path, src)
    assert findings == []


def test_p003_fires_on_empty_code(tmp_path: Path) -> None:
    src = (
        "from typing import ClassVar\n"
        "class EmptyCode(AuthError):\n"
        '    code: ClassVar[str] = ""\n'
    )
    findings = _scan_one(tmp_path, src)
    assert [f.rule_id for f in findings] == ["P003"]


def test_p003_silent_when_class_overrides_to_failure_details(tmp_path: Path) -> None:
    """A class that builds its own wire envelope does not emit ``code``.

    ``to_failure_details()`` is what produces the ``FailureDetails.code`` a
    dashboard reads. When a class replaces it, prefixing ``code`` changes
    nothing observable, so P003's premise ("collapses to the bare leaf") is
    false and the finding is noise.
    """
    src = (
        "class ConnectorAuthError(AuthError):\n"
        "    def to_failure_details(self):\n"
        "        details = super().to_failure_details()\n"
        '        return details.model_copy(update={"code": self.error_code.code})\n'
    )
    findings = _scan_one(tmp_path, src)
    assert [f.rule_id for f in findings] == []


def test_p003_silent_when_a_mixin_ancestor_overrides_emission(tmp_path: Path) -> None:
    """The override is usually on a shared mixin, not on each exception class."""
    files = {
        "mixin.py": (
            "class _ConnectorErrorMixin:\n"
            "    def to_failure_details(self):\n"
            "        details = super().to_failure_details()\n"
            '        return details.model_copy(update={"code": self.error_code.code})\n'
        ),
        "errors.py": (
            "from mixin import _ConnectorErrorMixin\n"
            "class ConnectorAuthError(_ConnectorErrorMixin, AuthError):\n"
            "    pass\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    assert [f.rule_id for f in findings] == []


def test_p003_still_fires_when_apperror_is_in_the_scanned_tree(tmp_path: Path) -> None:
    """``AppError.to_failure_details`` is the default envelope, not an exemption.

    When this repo is scanned, ``application_sdk/errors/base.py`` is in the tree
    and every leaf inherits that method. Crediting it as an override would
    hollow P003 on dogfood. Mixins (the previous test) still silence; this
    chain must still fire.
    """
    files = {
        "base.py": (
            "class AppError(Exception):\n"
            "    def to_failure_details(self):\n"
            "        return None\n"
        ),
        "leaves.py": (
            "from base import AppError\nclass AuthError(AppError):\n    pass\n"
        ),
        "errors.py": (
            "from leaves import AuthError\n"
            "class ConnectorAuthError(AuthError):\n"
            "    pass\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    assert [f.rule_id for f in findings] == ["P003"]


def test_p003_still_fires_when_only_qualified_code_is_overridden(
    tmp_path: Path,
) -> None:
    """``qualified_code`` is the log surface, not the wire.

    A class that overrides only that still ships ``code`` — the bare leaf — in
    ``FailureDetails``, which is precisely the collapse P003 exists to catch.
    Exempting on it would silence a true positive.
    """
    src = (
        "class ConnectorAuthError(AuthError):\n"
        "    @property\n"
        "    def qualified_code(self):\n"
        '        return f"{self.category.name}.{self.error_code.code}"\n'
    )
    findings = _scan_one(tmp_path, src)
    assert [f.rule_id for f in findings] == ["P003"]


def test_p003_still_fires_when_the_override_is_an_unrelated_method(
    tmp_path: Path,
) -> None:
    """Only ``to_failure_details`` buys the exemption — not any override."""
    src = (
        "class ConnectorAuthError(AuthError):\n"
        "    def __str__(self):\n"
        '        return "boom"\n'
    )
    findings = _scan_one(tmp_path, src)
    assert [f.rule_id for f in findings] == ["P003"]


def test_p003_fires_on_lowercase_prefix(tmp_path: Path) -> None:
    """Prefix match is case-sensitive (startswith); lowercase prefix must fire."""
    src = (
        "from typing import ClassVar\n"
        "class LowerPrefix(AuthError):\n"
        '    code: ClassVar[str] = "auth_token"\n'
    )
    findings = _scan_one(tmp_path, src)
    assert [f.rule_id for f in findings] == ["P003"]


def test_p003_recognises_leaf_via_star_import(tmp_path: Path) -> None:
    """from … import * then class Foo(InternalError): leaf resolved via LEAF_PREFIX_MAP."""
    src = (
        "from application_sdk.errors.leaves import *\n"
        "from typing import ClassVar\n"
        "class StarImportError(InternalError):\n"
        '    code: ClassVar[str] = "AUTH_WRONG"\n'
    )
    findings = _scan_one(tmp_path, src)
    assert [f.rule_id for f in findings] == ["P003"]
    assert "INTERNAL_" in findings[0].message


def test_p003_recognises_leaf_via_init_reexport(tmp_path: Path) -> None:
    """Leaf re-exported through a package __init__ is still recognised."""
    files = {
        "myerrors/__init__.py": "from application_sdk.errors.leaves import AuthError\n",
        "consumer.py": (
            "from myerrors import AuthError\n"
            "from typing import ClassVar\n"
            "class BadCode(AuthError):\n"
            '    code: ClassVar[str] = "INTERNAL_BAD"\n'
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    assert [f.rule_id for f in findings] == ["P003"]
    assert "AUTH_" in findings[0].message


def test_p003_detects_nested_class(tmp_path: Path) -> None:
    """ast.walk descends into nested ClassDef bodies."""
    src = (
        "from typing import ClassVar\n"
        "class Outer:\n"
        "    class Inner(InternalError):\n"
        '        code: ClassVar[str] = "AUTH_WRONG"\n'
    )
    findings = _scan_one(tmp_path, src)
    assert [f.rule_id for f in findings] == ["P003"]


def test_p003_detects_decorated_class(tmp_path: Path) -> None:
    """@decorator does not prevent ClassDef from being found."""
    src = (
        "from dataclasses import dataclass\n"
        "from typing import ClassVar\n"
        "@dataclass\n"
        "class DataError(InternalError):\n"
        '    code: ClassVar[str] = "AUTH_WRONG"\n'
    )
    findings = _scan_one(tmp_path, src)
    assert [f.rule_id for f in findings] == ["P003"]


def test_p003_handles_subscript_leaf_base(tmp_path: Path) -> None:
    """class X(InternalError, Generic[T]) — Subscript base handled by _get_name."""
    src = (
        "from typing import ClassVar, Generic, TypeVar\n"
        "T = TypeVar('T')\n"
        "class GenericError(InternalError, Generic[T]):\n"
        '    code: ClassVar[str] = "AUTH_WRONG"\n'
    )
    findings = _scan_one(tmp_path, src)
    assert [f.rule_id for f in findings] == ["P003"]


def test_p003_detects_class_inside_type_checking_block(tmp_path: Path) -> None:
    """ClassDef inside TYPE_CHECKING is found by ast.walk."""
    src = (
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    class FakeError(InternalError):\n"
        "        pass\n"
    )
    findings = _scan_one(tmp_path, src)
    assert [f.rule_id for f in findings] == ["P003"]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "collect_import_aliases uses iter_child_nodes (top-level only) so "
        "aliases inside 'if TYPE_CHECKING:' are invisible — known false-negative"
    ),
)
def test_p003_type_checking_aliased_import_is_false_negative(tmp_path: Path) -> None:
    """Leaf alias imported inside TYPE_CHECKING block escapes alias resolution."""
    src = (
        "from __future__ import annotations\n"
        "if TYPE_CHECKING:\n"
        "    from application_sdk.errors.leaves import InternalError as _IE\n"
        "from typing import ClassVar\n"
        "class Foo(_IE):\n"
        '    code: ClassVar[str] = "AUTH_WRONG"\n'
    )
    findings = _scan_one(tmp_path, src)
    assert [f.rule_id for f in findings] == ["P003"]


# ── P003 tier / disposition / gate ─────────────────────────────────────────────


def test_p003_is_block_tier() -> None:
    assert get_rule("P003").tier is EnforcementTier.BLOCK


def test_p003_block_violation_fails_the_gate(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text(
        "from typing import ClassVar\n"
        "class WrongCode(AuthError):\n"
        '    code: ClassVar[str] = "INTERNAL_SOMETHING"\n'
    )
    code = main(["--root", str(tmp_path), str(tmp_path / "m.py")])
    assert code == 1


def test_p003_suppressed_declaration_keeps_gate_green(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text(
        "from typing import ClassVar\n"
        "class WrongCode(AuthError):\n"
        '    code: ClassVar[str] = "INTERNAL_X"  # conformance: ignore[P003] deprecated v4.0 shim\n'
    )
    code = main(["--root", str(tmp_path), str(tmp_path / "m.py")])
    assert code == 0


def test_p003_result_is_failing_disposition(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text(
        "from typing import ClassVar\n"
        "class WrongCode(AuthError):\n"
        '    code: ClassVar[str] = "INTERNAL_X"\n'
    )
    sarif_file = tmp_path / "out.sarif"
    main(
        [
            "--root",
            str(tmp_path),
            str(tmp_path / "m.py"),
            "--sarif-output",
            str(sarif_file),
        ]
    )
    report = SarifReport.model_validate(msgspec.json.decode(sarif_file.read_text()))
    dispositions = [derive_disposition(r) for r in report.runs[0].results]
    assert Disposition.FAILING in dispositions


def test_p003_sarif_output_validates(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text(
        "from typing import ClassVar\n"
        "class WrongCode(AuthError):\n"
        '    code: ClassVar[str] = "INTERNAL_X"\n'
    )
    sarif_file = tmp_path / "out.sarif"
    main(
        [
            "--root",
            str(tmp_path),
            str(tmp_path / "m.py"),
            "--sarif-output",
            str(sarif_file),
        ]
    )
    report = SarifReport.model_validate(msgspec.json.decode(sarif_file.read_text()))
    validate_sarif(report)


# ── P001 finding names the fields it is about ─────────────────────────────────


def _p001_message(src: str) -> str:
    findings = [f for f in scan_text(src, "x.py") if f.rule_id == "P001"]
    assert len(findings) == 1, findings
    return findings[0].message


def test_p001_an_opt_out_guarding_no_unsafe_field_says_removing_it_is_the_fix() -> None:
    # Many opt-outs sit on classes whose fields are all str, int, nested models or already
    # bounded: the generic "type every field" message sent fixes looking for work that was not there.
    src = (
        "class TaskStats(Output, allow_unbounded_fields=True):\n"
        "    total: int = 0\n"
        "    name: str = ''\n"
        "    files: Annotated[list[FileReference], MaxItems(100)] = []\n"
        "    filters: FilterMap = {}\n"
    )
    message = _p001_message(src)
    assert "every field it declares is already payload-safe" in message
    assert "remove the opt-out" in message


_NOOP_OPTOUT = (
    "from application_sdk.contracts.base import Input, Output\n"
    "class TaskInput(Input, allow_unbounded_fields=True):\n"
    "    run_id: str = ''\n"
    "    total: int = 0\n"
)


def _optout_swap(tmp_path: Path, files: dict[str, str]) -> dict | None:
    p001 = [
        f
        for f in scan_files(scan_all, tmp_path, files)
        if f.rule_id == "P001" and f.file == "m.py"
    ]
    assert len(p001) == 1
    return (p001[0].properties or {}).get("atlan/safeSwap")


def test_p001_marks_an_opt_out_guarding_nothing_as_a_safe_swap(tmp_path: Path) -> None:
    swap = _optout_swap(tmp_path, {"m.py": _NOOP_OPTOUT})
    assert swap is not None
    assert swap == {
        "id": "remove-noop-optout",
        "find": ", allow_unbounded_fields=True",
        "replace": "",
        "requires": {"package": "atlan-application-sdk", "min": "3.22.1"},
    }
    fixed = _NOOP_OPTOUT.replace(swap["find"], swap["replace"])
    assert [f for f in _scan_one(tmp_path, fixed) if f.rule_id == "P001"] == []


@pytest.mark.parametrize(
    "other",
    [
        "from m import TaskInput\nclass Child(TaskInput):\n    blob: Any = None\n",
        "import m\nclass Child(m.TaskInput):\n    blob: Any = None\n",
        "from m import TaskInput\nLegacy = TaskInput\n",
        "from m import TaskInput\nM = create_model('M', __base__=TaskInput)\n",
        "def broken(:\n",
        "from m import TaskInput as Base\nclass Child(Base):\n    blob: Any = None\n",
        "from m import TaskInput\nLegacy: TypeAlias = TaskInput\n",
        "import m\nclass Child(getattr(m, 'TaskInput')):\n    blob: Any = None\n",
        "from m import TaskInput\nChild = type('Child', (TaskInput,), {})\n",
        "from m import TaskInput\nbases = (TaskInput,)\nclass Child(*bases):\n    pass\n",
        "from m import TaskInput\nA, B = TaskInput, int\n",
    ],
    ids=[
        "subclass",
        "dotted-subclass",
        "alias",
        "create-model",
        "unparsable-file",
        "renamed-import",
        "annotated-alias",
        "getattr-base",
        "type-call",
        "starred-bases",
        "tuple-unpacking",
    ],
)
def test_p001_no_safe_swap_when_another_class_can_inherit_the_opt_out(
    tmp_path: Path, other: str
) -> None:
    assert (
        _optout_swap(tmp_path, {"m.py": _NOOP_OPTOUT, "tests/other.py": other}) is None
    )


@pytest.mark.parametrize(
    "src",
    [
        _NOOP_OPTOUT.replace("Input, allow", "PublishInputMixin, Input, allow"),
        _NOOP_OPTOUT.replace("from application_sdk.contracts.base", "from app.base"),
        _NOOP_OPTOUT.replace("from application_sdk.contracts.base", "from pydantic"),
        _NOOP_OPTOUT.replace("from application_sdk.contracts.base", "from .base"),
        _NOOP_OPTOUT.replace(
            "import Input, Output\n",
            "import Output\nfrom application_sdk.contracts.base import Output as Input\n",
        ),
        _NOOP_OPTOUT.replace(
            "class TaskInput", "Input = make_input()\nclass TaskInput"
        ),
        _NOOP_OPTOUT.replace("    total: int = 0\n", "    rows: list[str] = []\n"),
        _NOOP_OPTOUT.replace("    total: int = 0\n", "    spec: ExternalSpec = None\n"),
        _NOOP_OPTOUT.replace("(Input, allow", "(\n    Input, allow"),
        _NOOP_OPTOUT.replace("=True)", "=True, frozen=True)"),
        _NOOP_OPTOUT.replace(
            "=True):", "=True):  # was (Output, allow_unbounded_fields=True)"
        ),
        _NOOP_OPTOUT + "    _allow_unbounded_fields = True\n",
        _NOOP_OPTOUT + "    if FLAG:\n        blob: list[str] = []\n",
        _NOOP_OPTOUT
        + "    try:\n        blob: list[str] = []\n    except Exception:\n        pass\n",
    ],
    ids=[
        "other-base",
        "app-local-input",
        "trusted-non-sdk-input",
        "relative-input",
        "renamed-import",
        "input-rebound",
        "unsafe-field",
        "unknown-field",
        "keyword-on-another-line",
        "other-keyword",
        "text-twice-on-the-line",
        "attribute-opt-out-too",
        "field-under-if",
        "field-under-try",
    ],
)
def test_p001_no_safe_swap_unless_the_opt_out_is_provably_a_no_op(
    tmp_path: Path, src: str
) -> None:
    assert _optout_swap(tmp_path, {"m.py": src}) is None


@pytest.mark.parametrize("folder", ["docs", "conformance", ".claude"])
def test_p001_no_safe_swap_when_a_subclass_lives_in_a_skipped_scan_folder(
    tmp_path: Path, folder: str
) -> None:
    other = "from m import TaskInput\nclass Child(TaskInput):\n    blob: Any = None\n"
    assert (
        _optout_swap(tmp_path, {"m.py": _NOOP_OPTOUT, f"{folder}/other.py": other})
        is None
    )


def test_p001_no_safe_swap_when_a_repo_file_cannot_be_read(tmp_path: Path) -> None:
    (tmp_path / "latin.py").write_bytes(b"x = '\xe9'\n")
    assert _optout_swap(tmp_path, {"m.py": _NOOP_OPTOUT}) is None


@pytest.mark.parametrize(
    "path", ["app/generated/contracts.py", "app/contracts/_input.py"]
)
def test_p001_no_safe_swap_in_a_generated_or_input_contract_file(
    tmp_path: Path, path: str
) -> None:
    p001 = [
        f
        for f in scan_files(scan_all, tmp_path, {path: _NOOP_OPTOUT})
        if f.rule_id == "P001"
    ]
    assert len(p001) == 1 and not p001[0].properties


def test_p001_no_safe_swap_on_the_class_attribute_opt_out(tmp_path: Path) -> None:
    src = (
        "from application_sdk.contracts.base import Input\n"
        "class TaskInput(Input):\n"
        "    _allow_unbounded_fields = True\n"
        "    run_id: str = ''\n"
    )
    assert _optout_swap(tmp_path, {"m.py": src}) is None


def test_p001_no_safe_swap_without_the_repo(tmp_path: Path) -> None:
    findings = [f for f in scan_text(_NOOP_OPTOUT, "m.py") if f.rule_id == "P001"]
    assert len(findings) == 1 and not findings[0].properties


def test_p001_treats_tree_selection_as_payload_safe() -> None:
    src = (
        "class C(Input, allow_unbounded_fields=True):\n"
        "    tree: TreeSelection = {}\n"
        "    tree_or_str: TreeSelection | str = ''\n"
    )
    message = _p001_message(src)
    assert "every field it declares is already payload-safe" in message
    assert "does not define" not in message


def test_p001_does_not_trust_a_local_definition_named_like_an_sdk_type() -> None:
    src = (
        "TreeSelection = TypeAliasType('TreeSelection', dict[str, Any])\n\n"
        "class C(Input, allow_unbounded_fields=True):\n"
        "    tree: TreeSelection = {}\n"
    )
    message = _p001_message(src)
    assert "already payload-safe" not in message
    assert "tree: `TreeSelection`, a type this file does not define" in message


@pytest.mark.parametrize(
    "import_line",
    [
        pytest.param("from app.types import Tree as TreeSelection", id="renamed"),
        pytest.param("from app.types import TreeSelection", id="foreign-module"),
        pytest.param("from .types import TreeSelection", id="relative"),
        pytest.param(
            "from application_sdk.contracts.types import FilterMap as TreeSelection",
            id="sdk-renamed",
        ),
    ],
)
def test_p001_does_not_trust_an_imported_type_bound_to_an_sdk_name(
    import_line: str,
) -> None:
    src = (
        f"{import_line}\n\n"
        "class C(Input, allow_unbounded_fields=True):\n"
        "    tree: TreeSelection = {}\n"
    )
    message = _p001_message(src)
    assert "already payload-safe" not in message
    assert "tree: `TreeSelection`, a type this file does not define" in message


def test_p001_trusts_an_sdk_name_imported_from_the_sdk() -> None:
    src = (
        "from application_sdk.contracts.types import TreeSelection\n\n"
        "class C(Input, allow_unbounded_fields=True):\n"
        "    tree: TreeSelection = {}\n"
    )
    assert "every field it declares is already payload-safe" in _p001_message(src)


def test_p001_names_each_unsafe_field_and_why() -> None:
    src = (
        "class ExtractInput(Input, allow_unbounded_fields=True):\n"
        "    credentials: dict[str, Any] = {}\n"
        "    counts: dict[str, int] = {}\n"
        "    connection: dict = {}\n"
        "    payload: bytes = b''\n"
        "    nested: Annotated[list[list[str]], MaxItems(10)] = []\n"
        "    blob: Annotated[dict[str, object], MaxItems(20)] = {}\n"
        "    ok: Annotated[dict[str, int], MaxItems(50)] = {}\n"
        "    _private: dict[str, Any] = {}\n"
        "    registry: ClassVar[dict[str, Any]] = {}\n"
    )
    message = _p001_message(src)
    assert "credentials: `Any`" in message
    assert "counts: `dict[...]` without MaxItems" in message
    assert (
        "connection: bare `dict`" in message
    )  # unbounded although the runtime check misses it
    assert "payload: `bytes`" in message
    assert (
        "nested: `list[...]` without MaxItems" in message
    )  # the inner list is unbounded
    assert (
        "blob: `object` (open-ended" in message
    )  # passes the runtime check, bounds nothing
    for safe in ("ok:", "_private", "registry"):
        assert safe not in message
    assert (
        "ConnectionRef" in message
        and "FilterMap" in message
        and "FileReference" in message
    )


def test_p001_fires_on_the_class_attribute_opt_out() -> None:
    # The runtime honours a truthy `_allow_unbounded_fields` on the class as well as the keyword.
    src = (
        "class QueryInput(Input):\n"
        "    _allow_unbounded_fields: ClassVar[bool] = True\n"
        "    filters: dict[str, Any] = {}\n"
    )
    message = _p001_message(src)
    assert "_allow_unbounded_fields class attribute" in message
    assert "filters: `Any`" in message
    assert (
        _ids(
            "class Q(Input):\n    _allow_unbounded_fields: ClassVar[bool] = False\n    x: str = ''\n"
        )
        == []
    )


def test_p001_fires_on_a_plain_falsy_attribute_on_a_contract() -> None:
    # Pydantic stores a non-ClassVar underscore assignment as a private attribute, and the class
    # reads it back as that truthy descriptor, so validation is skipped despite the literal False.
    src = "class Q(Input):\n    _allow_unbounded_fields = False\n    x: Any = None\n"
    message = _p001_message(src)
    assert "class attribute (line 2)" in message
    assert "truthy whatever it holds" in message and "ClassVar[bool]" in message
    assert "does NOT set" not in message


def test_p001_class_attribute_opt_out_honours_a_directive() -> None:
    src = (
        "# conformance: ignore[P001] the upstream API returns an arbitrary-depth tree\n"
        "class QueryInput(Input):\n"
        "    _allow_unbounded_fields = True\n"
    )
    findings = [f for f in scan_text(src, "x.py") if f.rule_id == "P001"]
    assert len(findings) == 1 and findings[0].suppressed


def test_p001_resolves_a_same_file_alias_to_an_unsafe_type() -> None:
    # Taking the alias name as safe told owners to drop the opt-out; get_type_hints resolves the
    # alias, payload safety refuses it, and the module stops importing.
    src = (
        "Payload = list[str]\n"
        "Value = Any\n"
        "class C(Input, allow_unbounded_fields=True):\n"
        "    payload: Payload = []\n"
        "    value: Value = None\n"
    )
    message = _p001_message(src)
    assert "already payload-safe" not in message
    assert "payload: `list[...]` without MaxItems" in message
    assert "value: `Any`" in message


def test_p001_reads_a_quoted_forward_reference() -> None:
    message = _p001_message(
        'class C(Input, allow_unbounded_fields=True):\n    payload: "Any" = None\n'
    )
    assert "payload: `Any`" in message and "already payload-safe" not in message


def test_p001_reports_a_type_it_cannot_resolve_as_unknown_not_safe() -> None:
    src = "class C(Input, allow_unbounded_fields=True):\n    spec: ImportedSpec = None\n    name: str = ''\n"
    message = _p001_message(src)
    assert "already payload-safe" not in message
    assert "spec: `ImportedSpec`, a type this file does not define" in message
    assert "name:" not in message


@pytest.mark.parametrize(
    ("annotation", "named"),
    [
        ("set[int]", "set"),
        ("frozenset[str]", "frozenset"),
        ("Set[str]", "Set"),
        ("FrozenSet[str]", "FrozenSet"),
        ("AbstractSet[str]", "AbstractSet"),
        ("tuple[str, ...]", "tuple"),
        ("Tuple[str, ...]", "Tuple"),
        ("Sequence[str]", "Sequence"),
        ("typing.Sequence[str]", "Sequence"),
        ("MutableSequence[str]", "MutableSequence"),
        ("Mapping[str, str]", "Mapping"),
        ("MutableMapping[str, str]", "MutableMapping"),
        ("deque[str]", "deque"),
        ("Optional[set[str]]", "set"),
        ("set[str] | None", "set"),
        ("'Sequence[str]'", "Sequence"),
    ],
)
def test_p001_names_every_unbounded_collection_as_a_blocker(
    annotation: str, named: str
) -> None:
    # Payload safety refuses every collection without MaxItems, not only dict and list, so
    # each of these blocks removing the opt-out.
    src = f"class C(Input, allow_unbounded_fields=True):\n    ids: {annotation}\n"
    message = _p001_message(src)
    assert f"ids: `{named}[...]` without MaxItems" in message
    assert "Fields payload safety refuses" in message


@pytest.mark.parametrize(
    "annotation",
    [
        "Annotated[set[int], MaxItems(10)]",
        "Annotated[tuple[str, ...], MaxItems(10)]",
        "Annotated[Sequence[str], MaxItems(10)]",
        "Annotated[Mapping[str, int], MaxItems(10)]",
        "tuple[str, int]",
        "Tuple[str, int]",
        "Annotated[list[Annotated[set[str], MaxItems(3)]], MaxItems(10)]",
    ],
)
def test_p001_accepts_a_bounded_collection_and_a_fixed_arity_tuple(
    annotation: str,
) -> None:
    src = f"class C(Input, allow_unbounded_fields=True):\n    ids: {annotation}\n"
    assert "already payload-safe" in _p001_message(src)


@pytest.mark.parametrize(
    ("annotation", "why"),
    [
        # MaxItems bounds the outer collection; an unbounded one inside it still blocks.
        ("Annotated[list[set[str]], MaxItems(10)]", "`set[...]` without MaxItems"),
        ("Annotated[set[bytes], MaxItems(10)]", "`bytes`"),
        ("Annotated[tuple[Any, ...], MaxItems(10)]", "`Any`"),
        # A fixed-arity tuple is bounded by its shape; its members are still judged.
        ("tuple[str, Sequence[str]]", "`Sequence[...]` without MaxItems"),
    ],
)
def test_p001_still_judges_the_elements_of_a_bounded_collection(
    annotation: str, why: str
) -> None:
    src = f"class C(Input, allow_unbounded_fields=True):\n    ids: {annotation}\n"
    assert f"ids: {why}" in _p001_message(src)


@pytest.mark.parametrize("annotation", ["dict", "list"])
def test_p001_reports_a_bare_dict_or_list_as_open_ended(annotation: str) -> None:
    # The runtime still accepts a bare builtin dict or list while it bounds nothing.
    src = f"class C(Input, allow_unbounded_fields=True):\n    ids: {annotation}\n"
    message = _p001_message(src)
    assert f"ids: bare `{annotation}`" in message
    assert "Fields it accepts that still bound nothing" in message


@pytest.mark.parametrize(
    "annotation",
    [
        "set",
        "frozenset",
        "tuple",
        "deque",
        # typing aliases have an origin, so the runtime refuses them bare.
        "Sequence",
        "typing.Sequence",
        "Set",
        "Tuple",
        "Dict",
        "List",
        "Annotated[list[set], MaxItems(5)]",
    ],
)
def test_p001_names_a_bare_collection_the_runtime_refuses(annotation: str) -> None:
    src = f"class C(Input, allow_unbounded_fields=True):\n    ids: {annotation}\n"
    message = _p001_message(src)
    assert "Fields payload safety refuses" in message
    assert "without MaxItems" in message
    assert "bound nothing" not in message


@pytest.mark.parametrize(
    "annotation",
    [
        "Annotated[set, MaxItems(5)]",
        "Annotated[typing.Sequence, MaxItems(5)]",
        # Python flattens nested Annotated: the outer MaxItems bounds the inner set.
        "Annotated[Annotated[set[str], Field(min_length=1)], MaxItems(10)]",
        "Annotated[Annotated[tuple[str, ...], object()], MaxItems(10)]",
    ],
)
def test_p001_accepts_a_bound_from_any_annotated_level(annotation: str) -> None:
    src = f"class C(Input, allow_unbounded_fields=True):\n    ids: {annotation}\n"
    assert "already payload-safe" in _p001_message(src)


def test_p001_the_last_class_attribute_assignment_decides() -> None:
    # The runtime reads the final value: an earlier falsy assignment does not hide a later truthy one.
    src = (
        "class C(Input):\n"
        "    _allow_unbounded_fields = False\n"
        "    _allow_unbounded_fields = True\n"
        "    payload: bytes = b''\n"
    )
    message = _p001_message(src)
    assert "class attribute (line 3)" in message and "payload: `bytes`" in message
    assert (
        _ids(
            "class C(Input):\n    _allow_unbounded_fields = True\n"
            "    _allow_unbounded_fields: ClassVar[bool] = False\n"
        )
        == []
    )


def test_p001_fires_on_a_contract_inheriting_the_attribute_from_a_mixin() -> None:
    src = (
        "class OptOutMixin:\n"
        "    _allow_unbounded_fields = True\n"
        "class Q(Input, OptOutMixin):\n"
        "    items: dict[str, str] = {}\n"
    )
    findings = [f for f in scan_text(src, "x.py") if f.rule_id == "P001"]
    assert len(findings) == 1  # reported on the contract, not again on the mixin
    assert findings[0].line == 3
    assert "inherited from OptOutMixin" in findings[0].message
    assert "items: `dict[...]` without MaxItems" in findings[0].message


_KEYWORD_PARENT = (
    "class ArgsInput(Input, allow_unbounded_fields=True):\n"
    "    args: dict[str, Any] = {}\n"
)


def _p001_by_line(src: str) -> dict[int, str]:
    return {f.line: f.message for f in scan_text(src, "x.py") if f.rule_id == "P001"}


def test_p001_fires_on_a_subclass_inheriting_the_class_keyword_opt_out() -> None:
    # The keyword sets _allow_unbounded_fields on the class, so a subclass that does
    # not repeat it is still opted out at runtime.
    src = _KEYWORD_PARENT + (
        "class TagsInput(ArgsInput):\n    refs: list[FileReference] = []\n"
    )
    found = _p001_by_line(src)
    assert sorted(found) == [1, 3]
    assert "inherits the payload-safety opt-out from ArgsInput" in found[3]
    assert "refs: `list[...]` without MaxItems" in found[3]
    assert "args:" not in found[3]
    assert "before ArgsInput drops its opt-out" in found[3]


def test_p001_reports_an_inheriting_subclass_only_for_the_fields_it_adds() -> None:
    # The parent's own finding covers a subclass that adds only safe fields.
    src = _KEYWORD_PARENT + (
        "class Mid(ArgsInput):\n    a: int = 0\n"
        "class Leaf(Mid):\n    refs: list[str] = []\n"
    )
    found = _p001_by_line(src)
    assert sorted(found) == [1, 5]
    assert "from ArgsInput" in found[5]


def test_p001_a_falsy_keyword_does_not_opt_a_subclass_back_in() -> None:
    # Input.__init_subclass__ only ever sets the attribute to True, so
    # allow_unbounded_fields=False leaves the parent's opt-out in force: the
    # subclass imports fine, and is still exempt.
    src = _KEYWORD_PARENT + (
        "class Sub(ArgsInput, allow_unbounded_fields=False):\n    extra: Any = None\n"
    )
    found = _p001_by_line(src)
    assert sorted(found) == [1, 3]
    assert "from ArgsInput" in found[3]
    assert "does NOT set" not in found[3]


def test_p001_a_plain_falsy_attribute_on_a_contract_does_not_end_the_inherited_opt_out() -> (
    None
):
    # Pydantic stores a non-ClassVar underscore assignment as a private attribute, so
    # the class still reads the parent's True and imports without validation.
    src = _KEYWORD_PARENT + (
        "class Sub(ArgsInput):\n    _allow_unbounded_fields = False\n    n: Any = None\n"
    )
    found = _p001_by_line(src)
    assert sorted(found) == [1, 3]
    assert "does NOT set" not in found[3]


def test_p001_a_classvar_falsy_attribute_ends_the_inherited_opt_out() -> None:
    src = _KEYWORD_PARENT + (
        "class Sub(ArgsInput):\n"
        "    _allow_unbounded_fields: ClassVar[bool] = False\n"
        "    n: Any = None\n"
    )
    found = _p001_by_line(src)
    assert sorted(found) == [1, 3]
    assert "does NOT set" in found[3]


def test_p001_the_first_base_that_sets_the_attribute_decides_like_the_mro() -> None:
    src = _KEYWORD_PARENT + (
        "class Off(Input):\n    _allow_unbounded_fields: ClassVar[bool] = False\n"
        "class C(Off, ArgsInput):\n    refs: list[str] = []\n"
    )
    assert sorted(_p001_by_line(src)) == [1]


def test_p001_a_mixin_falsy_on_the_contract_keeps_the_mixin_opt_out() -> None:
    src = (
        "class M:\n    _allow_unbounded_fields = True\n"
        "class C(M, Input):\n    _allow_unbounded_fields = False\n    a: Any = None\n"
    )
    found = _p001_by_line(src)
    assert sorted(found) == [3]
    assert "inherited from M" in found[3]
    assert "does NOT set" not in found[3]


def test_p001_reports_a_mixin_opt_out_once_and_descendants_only_for_what_they_add() -> (
    None
):
    # The first contract inheriting the mixin carries the finding; suppressing it must not
    # leave a BLOCK on a descendant that adds only safe fields.
    src = (
        "class M:\n    _allow_unbounded_fields = True\n"
        "class Parent(Input, M):\n    a: int = 0\n"
        "class Child(Parent):\n    note: str = ''\n"
        "class Leaf(Child):\n    refs: list[str] = []\n"
    )
    found = _p001_by_line(src)
    assert sorted(found) == [3, 7]
    assert "inherited from M" in found[3]
    assert (
        "from Parent" in found[7] and "refs: `list[...]` without MaxItems" in found[7]
    )


def test_p001_a_plain_falsy_attribute_on_a_contract_reads_through_to_an_off_base() -> (
    None
):
    # The private attribute leaves the class namespace, so the base's ClassVar False is what
    # the class reads: still enforced.
    src = (
        "class Off(Input):\n    _allow_unbounded_fields: ClassVar[bool] = False\n"
        "class D(Off):\n    _allow_unbounded_fields = False\n    a: Any = None\n"
    )
    found = _p001_by_line(src)
    assert sorted(found) == [3]
    assert "does NOT set" in found[3]


def test_p001_a_plain_mixin_falsy_attribute_ends_the_opt_out_before_the_parent() -> (
    None
):
    src = _KEYWORD_PARENT + (
        "class Off:\n    _allow_unbounded_fields = False\n"
        "class C(Off, ArgsInput):\n    z: Any = None\n"
    )
    found = _p001_by_line(src)
    assert sorted(found) == [1, 5]
    assert "does NOT set" in found[5]


def test_p001_a_nested_class_does_not_shadow_a_module_level_base() -> None:
    src = _KEYWORD_PARENT + (
        "class Holder:\n    class ArgsInput(Input):\n        n: int = 0\n"
        "class C(ArgsInput):\n    refs: list[str] = []\n"
    )
    assert sorted(_p001_by_line(src)) == [1, 6]


def test_p001_a_redefined_class_name_resolves_to_the_definition_in_force() -> None:
    src = _KEYWORD_PARENT + (
        "class C1(ArgsInput):\n    a: list[str] = []\n"
        "class ArgsInput(Input):\n    n: int = 0\n"
        "class C2(ArgsInput):\n    b: dict[str, Any] = {}\n"
    )
    found = _p001_by_line(src)
    assert sorted(found) == [1, 3, 7]
    assert "does NOT set" in found[7]


def test_p001_resolves_a_long_inheritance_chain_in_one_pass() -> None:
    src = _KEYWORD_PARENT + "".join(
        f"class C{i}({'ArgsInput' if i == 0 else f'C{i - 1}'}):\n    n{i}: int = 0\n"
        for i in range(1500)
    )
    assert sorted(_p001_by_line(src)) == [1]


def test_p001_inverse_fires_on_an_any_field_in_an_indirect_contract() -> None:
    src = (
        "class Base(Input):\n    n: int = 0\n"
        "class Sub(Base):\n    extra: dict[str, Any] = {}\n"
    )
    found = _p001_by_line(src)
    assert sorted(found) == [3]
    assert "does NOT set" in found[3]


def test_p001_is_silent_on_a_safe_subclass_of_an_enforced_contract() -> None:
    src = "class Base(Input):\n    n: int = 0\nclass Sub(Base):\n    s: str = ''\n"
    assert _p001_by_line(src) == {}


# ── P002 CategoryFieldOverride ─────────────────────────────────────────────────


def test_p002_fires_on_leaf_subclass_redeclaring_category() -> None:
    src = (
        "from typing import ClassVar\n"
        "class DomainErr(NotFoundError):\n"
        "    code: ClassVar[str] = 'X'\n"
        "    category: ClassVar[FailureCategory] = FailureCategory.NOT_FOUND\n"
    )
    findings = scan_text(src, "x.py")
    assert [f.rule_id for f in findings] == ["P002"]
    # Finding should anchor on the assignment line, not the class header.
    assert findings[0].line == 4


def test_p002_fires_on_plain_assignment_no_annotation() -> None:
    src = "class DomainErr(InternalError):\n    category = FailureCategory.INTERNAL\n"
    assert _ids(src) == ["P002"]


def test_p002_fires_on_divergent_value_override() -> None:
    # Worst case: a true taxonomy override (subclass picks a different category).
    src = (
        "from typing import ClassVar\n"
        "class DomainErr(InternalError):\n"
        "    category: ClassVar[FailureCategory] = FailureCategory.INVALID_INPUT\n"
    )
    assert _ids(src) == ["P002"]


def test_p002_fires_on_attribute_base() -> None:
    # ``class Foo(errors.NotFoundError)`` — base is Attribute; matched on simple name.
    src = (
        "from typing import ClassVar\n"
        "class DomainErr(errors.NotFoundError):\n"
        "    category: ClassVar[FailureCategory] = FailureCategory.NOT_FOUND\n"
    )
    assert _ids(src) == ["P002"]


def test_p002_fires_when_leaf_is_second_base() -> None:
    # Real SDK pattern: ``class StorageNotFoundError(NotFoundError, StorageError)``.
    # Categorical leaf may appear at any position in the bases.
    src = (
        "from typing import ClassVar\n"
        "class StorageNotFoundError(NotFoundError, StorageError):\n"
        "    category: ClassVar[FailureCategory] = FailureCategory.NOT_FOUND\n"
    )
    assert _ids(src) == ["P002"]


def test_p002_fires_on_appbase_subclass_redeclaring_category() -> None:
    # A class that subclasses ``AppError`` directly (creating a "new leaf") and
    # assigns ``category`` is still a taxonomy expansion — flag it.
    src = (
        "from typing import ClassVar\n"
        "class CustomLeaf(AppError):\n"
        "    category: ClassVar[FailureCategory] = FailureCategory.INTERNAL\n"
    )
    assert _ids(src) == ["P002"]


def test_p002_silent_on_canonical_leaves_themselves() -> None:
    # The 15 canonical leaves are the *defining sites* — they MUST set category.
    for leaf, cat in (
        ("CancelledError", "CANCELLED"),
        ("AppTimeoutError", "TIMEOUT"),
        ("RateLimitedError", "RATE_LIMITED"),
        ("AuthError", "AUTH"),
        ("AppPermissionDeniedError", "PERMISSION"),
        ("NotFoundError", "NOT_FOUND"),
        ("AlreadyExistsError", "ALREADY_EXISTS"),
        ("InvalidInputError", "INVALID_INPUT"),
        ("PreconditionError", "PRECONDITION"),
        ("DependencyUnavailableError", "DEPENDENCY_UNAVAILABLE"),
        ("SourceUnavailableError", "SOURCE_UNAVAILABLE"),
        ("ResourceExhaustedError", "RESOURCE_EXHAUSTED"),
        ("DataIntegrityError", "DATA_INTEGRITY"),
        ("InternalError", "INTERNAL"),
        ("UnimplementedError", "UNIMPLEMENTED"),
    ):
        src = (
            f"from typing import ClassVar\n"
            f"class {leaf}(AppError):\n"
            f"    category: ClassVar[FailureCategory] = FailureCategory.{cat}\n"
        )
        assert _ids(src) == [], f"should not fire on canonical leaf {leaf}"


def test_p002_silent_on_apperror_base_class_itself() -> None:
    # ``AppError`` itself defines the default category; not a redeclaration.
    src = (
        "from typing import ClassVar\n"
        "class AppError(Exception):\n"
        "    category: ClassVar[FailureCategory] = FailureCategory.INTERNAL\n"
    )
    assert _ids(src) == []


def test_p002_silent_on_subclass_that_does_not_redeclare_category() -> None:
    # The desired pattern: domain subclass overrides ``code``, inherits category.
    src = (
        "from typing import ClassVar\n"
        "class DomainErr(NotFoundError):\n"
        "    code: ClassVar[str] = 'DOMAIN_NOT_FOUND'\n"
        "    resource_type: str | None = 'widget'\n"
    )
    assert _ids(src) == []


def test_p002_silent_on_unrelated_class_assigning_category() -> None:
    # A class that doesn't inherit from any AppError leaf may use a field named
    # ``category`` for its own purposes — must not fire.
    src = "class Product(BaseModel):\n    category: str = 'electronics'\n"
    assert _ids(src) == []


def test_p002_silent_on_annotation_only_no_value() -> None:
    # ``category: ClassVar[FailureCategory]`` with no ``= ...`` is a type-only
    # refinement, not a value redeclaration — does not drift the taxonomy.
    src = (
        "from typing import ClassVar\n"
        "class DomainErr(NotFoundError):\n"
        "    category: ClassVar[FailureCategory]\n"
    )
    assert _ids(src) == []


def test_p002_silent_when_category_assigned_inside_method() -> None:
    # Instance-level mutation inside a method body is a different antipattern
    # and not what P002 is scoped to detect — only class-body redeclarations.
    src = (
        "class DomainErr(NotFoundError):\n"
        "    def reset(self) -> None:\n"
        "        category = FailureCategory.NOT_FOUND\n"
        "        self.x = category\n"
    )
    assert _ids(src) == []


def test_p002_suppressed_by_directive_line_above() -> None:
    src = (
        "from typing import ClassVar\n"
        "class DomainErr(NotFoundError):\n"
        "    code: ClassVar[str] = 'X'\n"
        "    # conformance: ignore[P002] redundant — tracked for cleanup\n"
        "    category: ClassVar[FailureCategory] = FailureCategory.NOT_FOUND\n"
    )
    findings = scan_text(src, "x.py")
    assert len(findings) == 1
    assert findings[0].rule_id == "P002"
    assert findings[0].suppressed is True
    assert "redundant" in (findings[0].suppression_justification or "")


def test_p002_suppressed_by_trailing_directive() -> None:
    src = (
        "from typing import ClassVar\n"
        "class DomainErr(NotFoundError):\n"
        "    category: ClassVar[FailureCategory] = FailureCategory.NOT_FOUND  # conformance: ignore[P002] legit\n"
    )
    findings = scan_text(src, "x.py")
    assert len(findings) == 1
    assert findings[0].suppressed is True


def test_p002_fires_on_subscripted_leaf_base() -> None:
    # ``class Foo(NotFoundError[T])`` — base is Subscript; _get_name must
    # unwrap it to reach the Name, otherwise the class escapes detection.
    src = (
        "from typing import ClassVar, TypeVar\n"
        "T = TypeVar('T')\n"
        "class DomainErr(NotFoundError[T]):\n"
        "    category: ClassVar[FailureCategory] = FailureCategory.NOT_FOUND\n"
    )
    assert _ids(src) == ["P002"]


def test_p002_fires_on_subscripted_attribute_base() -> None:
    # ``class Foo(errors.NotFoundError[T])`` — Subscript wrapping an Attribute.
    src = (
        "from typing import ClassVar, TypeVar\n"
        "T = TypeVar('T')\n"
        "class DomainErr(errors.NotFoundError[T]):\n"
        "    category: ClassVar[FailureCategory] = FailureCategory.NOT_FOUND\n"
    )
    assert _ids(src) == ["P002"]


def test_p002_fires_on_second_generation_override() -> None:
    # ``class TenantErr(SourceErr)`` where ``SourceErr`` is itself a
    # first-generation override.  Transitive closure must catch it.
    src = (
        "from typing import ClassVar\n"
        "class SourceErr(AppTimeoutError):\n"
        "    category: ClassVar[FailureCategory] = FailureCategory.TIMEOUT\n"
        "class TenantErr(SourceErr):\n"
        "    category: ClassVar[FailureCategory] = FailureCategory.TIMEOUT\n"
    )
    findings = scan_text(src, "x.py")
    rule_ids = [f.rule_id for f in findings]
    assert rule_ids.count("P002") == 2


def test_p002_does_not_match_p001_directive() -> None:
    # A P001 suppression must not absorb a P002 finding.
    src = (
        "from typing import ClassVar\n"
        "# conformance: ignore[P001] something else\n"
        "class DomainErr(NotFoundError):\n"
        "    category: ClassVar[FailureCategory] = FailureCategory.NOT_FOUND\n"
    )
    findings = scan_text(src, "x.py")
    assert len(findings) == 1
    assert findings[0].rule_id == "P002"
    assert findings[0].suppressed is False


# ── P002 tier / disposition / gate ─────────────────────────────────────────────


def test_p002_is_block_tier() -> None:
    # P-series is suppress-only / above-the-bar (BLDX-1432).
    assert get_rule("P002").tier is EnforcementTier.BLOCK


def test_p002_block_violation_fails_the_gate(tmp_path: Path) -> None:
    """An unsuppressed P002 (BLOCK) declaration fails the gate (exit 1)."""
    (tmp_path / "m.py").write_text(
        "from typing import ClassVar\n"
        "class DomainErr(NotFoundError):\n"
        '    code: ClassVar[str] = "NOT_FOUND_DOMAIN"\n'
        "    category: ClassVar[FailureCategory] = FailureCategory.NOT_FOUND\n"
    )
    code = main(["--root", str(tmp_path), str(tmp_path / "m.py")])
    assert code == 1


def test_p002_suppressed_declaration_keeps_gate_green(tmp_path: Path) -> None:
    """A justified inline suppression clears the gate (exit 0) — suppress-only path."""
    (tmp_path / "m.py").write_text(
        "from typing import ClassVar\n"
        "class DomainErr(NotFoundError):\n"
        '    code: ClassVar[str] = "NOT_FOUND_DOMAIN"\n'
        "    # conformance: ignore[P002] redundant redeclaration\n"
        "    category: ClassVar[FailureCategory] = FailureCategory.NOT_FOUND\n"
    )
    code = main(["--root", str(tmp_path), str(tmp_path / "m.py")])
    assert code == 0


def test_p002_result_is_failing_disposition(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text(
        "from typing import ClassVar\n"
        "class DomainErr(NotFoundError):\n"
        '    code: ClassVar[str] = "NOT_FOUND_DOMAIN"\n'
        "    category: ClassVar[FailureCategory] = FailureCategory.NOT_FOUND\n"
    )
    sarif_file = tmp_path / "out.sarif"
    main(
        [
            "--root",
            str(tmp_path),
            str(tmp_path / "m.py"),
            "--sarif-output",
            str(sarif_file),
        ]
    )
    report = SarifReport.model_validate(msgspec.json.decode(sarif_file.read_text()))
    dispositions = [derive_disposition(r) for r in report.runs[0].results]
    assert dispositions == [Disposition.FAILING]


def test_p002_sarif_output_validates(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text(
        "from typing import ClassVar\n"
        "class DomainErr(NotFoundError):\n"
        '    code: ClassVar[str] = "NOT_FOUND_DOMAIN"\n'
        "    category: ClassVar[FailureCategory] = FailureCategory.NOT_FOUND\n"
    )
    sarif_file = tmp_path / "out.sarif"
    main(
        [
            "--root",
            str(tmp_path),
            str(tmp_path / "m.py"),
            "--sarif-output",
            str(sarif_file),
        ]
    )
    report = SarifReport.model_validate(msgspec.json.decode(sarif_file.read_text()))
    validate_sarif(report)


# ── P013 UntypedEntrypointBoundary ────────────────────────────────────────────

# Shared contract fixtures for P013/P014 tests
_TYPED_CONTRACTS = (
    "from application_sdk.contracts import Input, Output\n"
    "\n"
    "class FetchInput(Input):\n"
    "    connection_id: str = ''\n"
    "\n"
    "class FetchOutput(Output):\n"
    "    rows: int = 0\n"
)

_APP_IMPORTS = "from application_sdk.app import App, entrypoint, task, signal, query\n"


def _boundary_connector(
    decorator: str, method: str, imports: str, signature: str
) -> str:
    """One-method ``App`` subclass for the P013/P014 boundary tables."""
    return (
        _APP_IMPORTS + imports + "class MyApp(App):\n"
        f"    @{decorator}\n"
        f"    async def {method}{signature}:\n"
        "        ...\n"
    )


@pytest.mark.parametrize(
    ("imports", "signature", "message_fragment"),
    [
        pytest.param(
            "from contracts import FetchOutput\n",
            "(self, input: dict) -> FetchOutput",
            "input",
            id="untyped_dict_input",
        ),
        # Even if bounded, a dict is not a typed contract.
        pytest.param(
            "from contracts import FetchOutput\n",
            "(self, input: dict[str, str]) -> FetchOutput",
            None,
            id="subscripted_dict_input",
        ),
        pytest.param(
            "from typing import Any\nfrom contracts import FetchOutput\n",
            "(self, input: Any) -> FetchOutput",
            None,
            id="any_input",
        ),
        pytest.param(
            "from contracts import FetchOutput\n",
            "(self, input) -> FetchOutput",
            "missing",
            id="missing_input_annotation",
        ),
        pytest.param(
            "from contracts import FetchInput\n",
            "(self, input: FetchInput) -> dict",
            "output",
            id="untyped_return",
        ),
        pytest.param(
            "from contracts import FetchInput\n",
            "(self, input: FetchInput)",
            "missing",
            id="missing_return_annotation",
        ),
    ],
)
def test_p013_fires_on_untyped_boundary(
    tmp_path: Path, imports: str, signature: str, message_fragment: str | None
) -> None:
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "connector.py": _boundary_connector("entrypoint", "run_it", imports, signature),
    }
    findings = scan_files(scan_all, tmp_path, files)
    p013 = [f for f in findings if f.rule_id == "P013"]
    assert len(p013) == 1
    if message_fragment is not None:
        assert message_fragment in p013[0].message


def test_p013_fires_on_plain_base_model_boundary(tmp_path: Path) -> None:
    """@entrypoint whose input is a plain BaseModel (not Input subclass) → P013."""
    files = {
        "contracts.py": (
            "from pydantic import BaseModel\n"
            "\n"
            "class FetchInput(BaseModel):\n"
            "    connection_id: str = ''\n"
        ),
        "out.py": (
            "from application_sdk.contracts import Output\n"
            "class FetchOutput(Output):\n"
            "    rows: int = 0\n"
        ),
        "connector.py": (
            _APP_IMPORTS + "from contracts import FetchInput\n"
            "from out import FetchOutput\n"
            "class MyApp(App):\n"
            "    @entrypoint\n"
            "    async def run_it(self, input: FetchInput) -> FetchOutput:\n"
            "        return FetchOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    p013 = [f for f in findings if f.rule_id == "P013"]
    assert len(p013) == 1
    assert "FetchInput" in p013[0].message


def test_p013_silent_on_correctly_typed_entrypoint(tmp_path: Path) -> None:
    """@entrypoint with proper Input/Output subclasses → no P013."""
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "connector.py": (
            _APP_IMPORTS + "from contracts import FetchInput, FetchOutput\n"
            "class MyApp(App):\n"
            "    @entrypoint\n"
            "    async def run_it(self, input: FetchInput) -> FetchOutput:\n"
            "        return FetchOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    p013 = [f for f in findings if f.rule_id == "P013"]
    assert p013 == []


def test_p013_silent_on_subclass_of_a_rebound_generated_contract(
    tmp_path: Path,
) -> None:
    """A base imported by a module-level alias name resolves to the class it names."""
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "generated/_input.py": (
            "from application_sdk.contracts import Input\n"
            "class MinerAppInputContract(Input):\n"
            "    x: str = ''\n"
            "AppInputContract = MinerAppInputContract\n"
        ),
        "connector.py": (
            _APP_IMPORTS + "from contracts import FetchOutput\n"
            "from generated._input import AppInputContract as _Gen\n"
            "class MinerInputContract(_Gen):\n"
            "    y: str = ''\n"
            "class MyApp(App):\n"
            "    @entrypoint\n"
            "    async def run_it(self, input: MinerInputContract) -> FetchOutput:\n"
            "        return FetchOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    assert [f for f in findings if f.rule_id in ("P013", "P014")] == []


def test_p013_silent_on_contracts_in_same_file(tmp_path: Path) -> None:
    """Contracts defined in the same file as the App → resolved correctly."""
    src = (
        "from application_sdk.contracts import Input, Output\n"
        "from application_sdk.app import App, entrypoint\n"
        "\n"
        "class FetchInput(Input):\n"
        "    x: str = ''\n"
        "\n"
        "class FetchOutput(Output):\n"
        "    y: int = 0\n"
        "\n"
        "class MyApp(App):\n"
        "    @entrypoint\n"
        "    async def run_it(self, input: FetchInput) -> FetchOutput:\n"
        "        return FetchOutput()\n"
    )
    findings = _scan_one(tmp_path, src)
    p013 = [f for f in findings if f.rule_id == "P013"]
    assert p013 == []


def test_p013_silent_on_third_party_unresolvable_annotation(tmp_path: Path) -> None:
    """A boundary type imported from a third-party lib (not in scanned tree) is
    assumed OK — no false-positive."""
    files = {
        "connector.py": (
            _APP_IMPORTS + "from some_third_party import SomeInput, SomeOutput\n"
            "class MyApp(App):\n"
            "    @entrypoint\n"
            "    async def run_it(self, input: SomeInput) -> SomeOutput:\n"
            "        return SomeOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    p013 = [f for f in findings if f.rule_id == "P013"]
    assert p013 == []


def test_p013_silent_on_signal_and_query_methods(tmp_path: Path) -> None:
    """@signal and @query are runtime interactions, not task boundaries → not P013."""
    src = (
        "from application_sdk.app import App, signal, query\n"
        "\n"
        "class MyApp(App):\n"
        "    @signal\n"
        "    async def pause(self, flag: bool) -> None:\n"
        "        pass\n"
        "\n"
        "    @query\n"
        "    def status(self) -> str:\n"
        "        return 'ok'\n"
    )
    findings = _scan_one(tmp_path, src)
    p013 = [f for f in findings if f.rule_id == "P013"]
    assert p013 == []


def test_p013_silent_on_non_sdk_entrypoint_decorator(tmp_path: Path) -> None:
    """@flask.entrypoint or other non-SDK decorator → not P013 (provenance excluded)."""
    src = (
        "from flask import entrypoint\n"
        "\n"
        "class MyThing:\n"
        "    @entrypoint\n"
        "    async def run_it(self, input: dict) -> dict:\n"
        "        return {}\n"
    )
    findings = _scan_one(tmp_path, src)
    p013 = [f for f in findings if f.rule_id == "P013"]
    assert p013 == []


def test_p013_implicit_run_fires_on_app_subclass(tmp_path: Path) -> None:
    """Implicit run() override on an App subclass with untyped input → P013."""
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "connector.py": (
            "from application_sdk.app import App\n"
            "from contracts import FetchOutput\n"
            "\n"
            "class MyConnector(App):\n"
            "    async def run(self, input: dict) -> FetchOutput:\n"
            "        return FetchOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    p013 = [f for f in findings if f.rule_id == "P013"]
    assert len(p013) == 1
    assert "input" in p013[0].message


@pytest.mark.parametrize("base", ["BaseMetadataExtractor", "SqlApp"])
def test_p013_implicit_run_fires_on_sdk_template_subclass(
    tmp_path: Path, base: str
) -> None:
    """Implicit run() on an SDK App-template subclass with untyped input → P013."""
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "connector.py": (
            f"from application_sdk.templates import {base}\n"
            "from contracts import FetchOutput\n"
            "\n"
            f"class MyConnector({base}):\n"
            "    async def run(self, input: dict) -> FetchOutput:\n"
            "        return FetchOutput()\n"
        ),
    }
    p013 = [f for f in scan_files(scan_all, tmp_path, files) if f.rule_id == "P013"]
    assert len(p013) == 1


def test_p013_implicit_run_silent_on_local_class_named_like_a_template(
    tmp_path: Path,
) -> None:
    """A local class that merely shares a template's name is not an App base."""
    src = (
        "class SqlApp:\n"
        "    pass\n"
        "\n"
        "class MyConnector(SqlApp):\n"
        "    async def run(self, input: dict) -> dict:\n"
        "        return {}\n"
    )
    p013 = [f for f in _scan_one(tmp_path, src) if f.rule_id == "P013"]
    assert p013 == []


_RUN_ON_APP_SUBCLASS = (
    "from contracts import FetchOutput\n"
    "\n"
    "class MyConnector(App):\n"
    "    async def run(self, input: dict) -> FetchOutput:\n"
    "        return FetchOutput()\n"
)


def _p013_for_app_prelude(tmp_path: Path, prelude: str) -> list:
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "connector.py": prelude + _RUN_ON_APP_SUBCLASS,
    }
    return [f for f in scan_files(scan_all, tmp_path, files) if f.rule_id == "P013"]


@pytest.mark.parametrize(
    "prelude",
    [
        pytest.param("class App:\n    pass\n\n", id="local-class"),
        pytest.param("from vendor.base import App\n\n", id="non-sdk-import"),
        pytest.param("from vendor.base import Base as App\n\n", id="non-sdk-alias"),
        pytest.param(
            "from application_sdk.app import App\nfrom vendor.base import App\n\n",
            id="sdk-import-shadowed-by-later-import",
        ),
    ],
)
def test_p013_implicit_run_silent_when_app_is_not_the_sdk_app(
    tmp_path: Path, prelude: str
) -> None:
    """A base spelled ``App`` that the module binds to something else is not App."""
    p013 = _p013_for_app_prelude(tmp_path, prelude)
    assert p013 == []


@pytest.mark.parametrize(
    "prelude",
    [
        pytest.param("", id="unimported"),
        pytest.param("from application_sdk.app import App\n\n", id="sdk-import"),
        pytest.param(
            "from vendor.base import App\nfrom application_sdk.app import App\n\n",
            id="later-sdk-import-wins",
        ),
    ],
)
def test_p013_implicit_run_fires_when_app_is_the_sdk_app(
    tmp_path: Path, prelude: str
) -> None:
    p013 = _p013_for_app_prelude(tmp_path, prelude)
    assert len(p013) == 1


def test_p013_implicit_run_silent_on_non_app_class(tmp_path: Path) -> None:
    """run() on a class that does not subclass App → not P013."""
    src = (
        "class SomeHelper:\n"
        "    async def run(self, input: dict) -> dict:\n"
        "        return {}\n"
    )
    findings = _scan_one(tmp_path, src)
    p013 = [f for f in findings if f.rule_id == "P013"]
    assert p013 == []


def test_p013_suppression_directive_clears_gate(tmp_path: Path) -> None:
    """A justified inline suppression on a P013 violation keeps gate green.

    The suppression comment must be on the same line as the finding (the ``def``
    line where the annotation lives).  An inline ``# conformance: ignore[P013]``
    on that line always suppresses regardless of ``comment_only`` status.
    """
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "connector.py": (
            _APP_IMPORTS + "from contracts import FetchOutput\n"
            "class MyApp(App):\n"
            "    @entrypoint\n"
            "    async def run_it(self, input: dict) -> FetchOutput:  # conformance: ignore[P013] legacy shim pending contract migration\n"
            "        return FetchOutput()\n"
        ),
    }
    paths = []
    for name, src in files.items():
        p = tmp_path / name
        p.write_text(src)
        paths.append(p)
    findings = [f for f in scan_all(paths, tmp_path) if f.rule_id == "P013"]
    assert len(findings) == 1
    assert findings[0].suppressed is True


def test_p013_is_block_tier() -> None:
    assert get_rule("P013").tier is EnforcementTier.BLOCK


def test_p013_block_violation_fails_gate(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text(
        "from application_sdk.app import App, entrypoint\n"
        "class MyApp(App):\n"
        "    @entrypoint\n"
        "    async def run_it(self, input: dict) -> dict:\n"
        "        return {}\n"
    )
    code = main(["--root", str(tmp_path), str(tmp_path / "m.py")])
    assert code == 1


def test_p013_result_is_failing_disposition(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text(
        "from application_sdk.app import App, entrypoint\n"
        "class MyApp(App):\n"
        "    @entrypoint\n"
        "    async def run_it(self, input: dict) -> dict:\n"
        "        return {}\n"
    )
    sarif_file = tmp_path / "out.sarif"
    main(
        [
            "--root",
            str(tmp_path),
            str(tmp_path / "m.py"),
            "--sarif-output",
            str(sarif_file),
        ]
    )
    report = SarifReport.model_validate(msgspec.json.decode(sarif_file.read_text()))
    p013_results = [r for r in report.runs[0].results if r.rule_id == "P013"]
    assert len(p013_results) >= 1
    assert all(derive_disposition(r) == Disposition.FAILING for r in p013_results)


# ── P014 UntypedTaskBoundary ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("imports", "signature", "message_fragment"),
    [
        pytest.param(
            "from contracts import FetchOutput\n",
            "(self, input: dict) -> FetchOutput",
            "input",
            id="untyped_dict_input",
        ),
        pytest.param(
            "from contracts import FetchInput\n",
            "(self, input: FetchInput) -> dict",
            "output",
            id="untyped_return",
        ),
        # Bounded containers are still untyped.
        pytest.param(
            "from contracts import FetchOutput\n",
            "(self, input: dict[str, str]) -> FetchOutput",
            None,
            id="subscripted_dict_input",
        ),
    ],
)
def test_p014_fires_on_untyped_boundary(
    tmp_path: Path, imports: str, signature: str, message_fragment: str | None
) -> None:
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "connector.py": _boundary_connector("task", "fetch", imports, signature),
    }
    findings = scan_files(scan_all, tmp_path, files)
    p014 = [f for f in findings if f.rule_id == "P014"]
    assert len(p014) == 1
    if message_fragment is not None:
        assert message_fragment in p014[0].message


def test_p014_fires_on_plain_base_model_boundary(tmp_path: Path) -> None:
    """@task whose input is a plain BaseModel (in scanned tree, not Input subclass) → P014."""
    files = {
        "contracts.py": (
            "from pydantic import BaseModel\n"
            "\n"
            "class FetchInput(BaseModel):\n"
            "    connection_id: str = ''\n"
        ),
        "out.py": (
            "from application_sdk.contracts import Output\n"
            "class FetchOutput(Output):\n"
            "    rows: int = 0\n"
        ),
        "connector.py": (
            _APP_IMPORTS + "from contracts import FetchInput\n"
            "from out import FetchOutput\n"
            "class MyApp(App):\n"
            "    @task\n"
            "    async def fetch(self, input: FetchInput) -> FetchOutput:\n"
            "        return FetchOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    p014 = [f for f in findings if f.rule_id == "P014"]
    assert len(p014) == 1
    assert "FetchInput" in p014[0].message


def test_p014_silent_on_correctly_typed_task(tmp_path: Path) -> None:
    """@task with proper Input/Output subclasses → no P014."""
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "connector.py": (
            _APP_IMPORTS + "from contracts import FetchInput, FetchOutput\n"
            "class MyApp(App):\n"
            "    @task\n"
            "    async def fetch(self, input: FetchInput) -> FetchOutput:\n"
            "        return FetchOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    p014 = [f for f in findings if f.rule_id == "P014"]
    assert p014 == []


def test_p014_silent_on_task_input_derived_from_sdk_template_contract(
    tmp_path: Path,
) -> None:
    """An in-tree input extending the SDK's ExtractionTaskInput is valid."""
    files = {
        "contracts.py": (
            "from application_sdk.templates.contracts import ExtractionTaskInput\n"
            "\n"
            "class SynapseTaskInput(ExtractionTaskInput):\n"
            "    pass\n"
        ),
        "connector.py": (
            _APP_IMPORTS + "from application_sdk.contracts import Output\n"
            "from contracts import SynapseTaskInput\n"
            "class MyApp(App):\n"
            "    @task\n"
            "    async def fetch(self, input: SynapseTaskInput) -> Output:\n"
            "        return Output()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    assert [f for f in findings if f.rule_id == "P014"] == []


def test_p014_fires_on_task_input_derived_from_local_extraction_task_input(
    tmp_path: Path,
) -> None:
    """A local class named like an SDK contract is still checked normally."""
    files = {
        "contracts.py": (
            "from pydantic import BaseModel\n"
            "\n"
            "class ExtractionTaskInput(BaseModel):\n"
            "    pass\n"
            "\n"
            "class SynapseTaskInput(ExtractionTaskInput):\n"
            "    pass\n"
        ),
        "connector.py": (
            _APP_IMPORTS + "from application_sdk.contracts import Output\n"
            "from contracts import SynapseTaskInput\n"
            "class MyApp(App):\n"
            "    @task\n"
            "    async def fetch(self, input: SynapseTaskInput) -> Output:\n"
            "        return Output()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    p014 = [f for f in findings if f.rule_id == "P014"]
    assert len(p014) == 1
    assert "SynapseTaskInput" in p014[0].message


def test_p014_silent_on_non_sdk_task_decorator(tmp_path: Path) -> None:
    """@celery.task with untyped args → not P014 (provenance-excluded)."""
    src = (
        "import celery\n"
        "\n"
        "class Worker:\n"
        "    @celery.task\n"
        "    async def fetch(self, input: dict) -> dict:\n"
        "        return {}\n"
    )
    findings = _scan_one(tmp_path, src)
    p014 = [f for f in findings if f.rule_id == "P014"]
    assert p014 == []


def test_p014_silent_on_from_celery_import_task(tmp_path: Path) -> None:
    """``from celery import task`` → not P014."""
    src = (
        "from celery import task\n"
        "\n"
        "class Worker:\n"
        "    @task\n"
        "    async def fetch(self, input: dict) -> dict:\n"
        "        return {}\n"
    )
    findings = _scan_one(tmp_path, src)
    p014 = [f for f in findings if f.rule_id == "P014"]
    assert p014 == []


def test_p014_silent_on_third_party_unresolvable_annotation(tmp_path: Path) -> None:
    """Boundary type from a third-party lib (not in tree) is assumed OK."""
    files = {
        "connector.py": (
            _APP_IMPORTS + "from some_lib import SomeInput, SomeOutput\n"
            "class MyApp(App):\n"
            "    @task\n"
            "    async def fetch(self, input: SomeInput) -> SomeOutput:\n"
            "        return SomeOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    p014 = [f for f in findings if f.rule_id == "P014"]
    assert p014 == []


def test_p014_is_block_tier() -> None:
    assert get_rule("P014").tier is EnforcementTier.BLOCK


def test_p014_block_violation_fails_gate(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text(
        "from application_sdk.app import App, task\n"
        "class MyApp(App):\n"
        "    @task\n"
        "    async def fetch(self, input: dict) -> dict:\n"
        "        return {}\n"
    )
    code = main(["--root", str(tmp_path), str(tmp_path / "m.py")])
    assert code == 1


def test_p014_result_is_failing_disposition(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text(
        "from application_sdk.app import App, task\n"
        "class MyApp(App):\n"
        "    @task\n"
        "    async def fetch(self, input: dict) -> dict:\n"
        "        return {}\n"
    )
    sarif_file = tmp_path / "out.sarif"
    main(
        [
            "--root",
            str(tmp_path),
            str(tmp_path / "m.py"),
            "--sarif-output",
            str(sarif_file),
        ]
    )
    report = SarifReport.model_validate(msgspec.json.decode(sarif_file.read_text()))
    p014_results = [r for r in report.runs[0].results if r.rule_id == "P014"]
    assert len(p014_results) >= 1
    assert all(derive_disposition(r) == Disposition.FAILING for r in p014_results)


# ── P013/P014 additional coverage ─────────────────────────────────────────────

# TEST 8 — multi-hop transitive resolution


def test_p013_silent_on_multi_hop_valid_base(tmp_path: Path) -> None:
    """FetchInput(MyBaseInput) where MyBaseInput(Input) across files → no P013."""
    files = {
        "base.py": (
            "from application_sdk.contracts import Input\n"
            "class MyBaseInput(Input):\n"
            "    x: str = ''\n"
        ),
        "contracts.py": (
            "from base import MyBaseInput\n"
            "class FetchInput(MyBaseInput):\n"
            "    y: int = 0\n"
        ),
        "out.py": (
            "from application_sdk.contracts import Output\n"
            "class FetchOutput(Output):\n"
            "    rows: int = 0\n"
        ),
        "connector.py": (
            _APP_IMPORTS + "from contracts import FetchInput\n"
            "from out import FetchOutput\n"
            "class MyApp(App):\n"
            "    @entrypoint\n"
            "    async def run_it(self, input: FetchInput) -> FetchOutput:\n"
            "        return FetchOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    assert [f for f in findings if f.rule_id == "P013"] == []


def test_p013_fires_on_multi_hop_invalid_base(tmp_path: Path) -> None:
    """FetchInput(MyBaseInput) where MyBaseInput(BaseModel) across files → P013."""
    files = {
        "base.py": (
            "from pydantic import BaseModel\n"
            "class MyBaseInput(BaseModel):\n"
            "    x: str = ''\n"
        ),
        "contracts.py": (
            "from base import MyBaseInput\n"
            "class FetchInput(MyBaseInput):\n"
            "    y: int = 0\n"
        ),
        "out.py": (
            "from application_sdk.contracts import Output\n"
            "class FetchOutput(Output):\n"
            "    rows: int = 0\n"
        ),
        "connector.py": (
            _APP_IMPORTS + "from contracts import FetchInput\n"
            "from out import FetchOutput\n"
            "class MyApp(App):\n"
            "    @entrypoint\n"
            "    async def run_it(self, input: FetchInput) -> FetchOutput:\n"
            "        return FetchOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    p013 = [f for f in findings if f.rule_id == "P013"]
    assert len(p013) == 1
    assert "FetchInput" in p013[0].message


def test_p013_fires_on_local_subclass_of_non_sdk_base(tmp_path: Path) -> None:
    """A local entrypoint contract inheriting from BaseModel is not an SDK contract."""
    files = {
        "contracts.py": (
            "from pydantic import BaseModel\n"
            "class OracleIncrementalExtractionInput(BaseModel):\n"
            "    connection_id: str = ''\n"
        ),
        "out.py": (
            "from application_sdk.contracts import Output\n"
            "class FetchOutput(Output):\n"
            "    rows: int = 0\n"
        ),
        "connector.py": (
            _APP_IMPORTS + "from contracts import OracleIncrementalExtractionInput\n"
            "from out import FetchOutput\n"
            "class MyApp(App):\n"
            "    @entrypoint\n"
            "    async def run_it(self, input: OracleIncrementalExtractionInput) -> FetchOutput:\n"
            "        return FetchOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    assert [f for f in findings if f.rule_id == "P013"]


def test_p013_silent_on_local_subclass_of_sdk_template_contract(tmp_path: Path) -> None:
    """A local contract subclassing an SDK template Input is a valid boundary."""
    files = {
        "contracts.py": (
            "from application_sdk.templates.contracts import IncrementalExtractionInput\n"
            "class OracleIncrementalExtractionInput(IncrementalExtractionInput):\n"
            "    connection_id: str = ''\n"
        ),
        "out.py": (
            "from application_sdk.templates.contracts import IncrementalExtractionOutput\n"
            "class OracleIncrementalExtractionOutput(IncrementalExtractionOutput):\n"
            "    rows: int = 0\n"
        ),
        "connector.py": (
            _APP_IMPORTS
            + "from contracts import OracleIncrementalExtractionInput\n"
            + "from out import OracleIncrementalExtractionOutput\n"
            "class MyApp(App):\n"
            "    @entrypoint\n"
            "    async def run_it(self, input: OracleIncrementalExtractionInput) -> OracleIncrementalExtractionOutput:\n"
            "        return OracleIncrementalExtractionOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    assert [f for f in findings if f.rule_id == "P013"] == []


# TEST 9 — attribute-form non-SDK entrypoint decorator


def test_p013_silent_on_flask_entrypoint_attribute_form(tmp_path: Path) -> None:
    """import flask; @flask.entrypoint → not P013 (provenance-excluded)."""
    src = (
        "import flask\n"
        "\n"
        "class Foo:\n"
        "    @flask.entrypoint\n"
        "    async def run_it(self, input: dict) -> dict:\n"
        "        return {}\n"
    )
    findings = _scan_one(tmp_path, src)
    assert [f for f in findings if f.rule_id == "P013"] == []


# TEST 10 — cycle guard (no RecursionError)


def test_p013_p014_cycle_in_class_hierarchy_no_error(tmp_path: Path) -> None:
    """A cycle A(B)/B(A) in the scanned tree must not cause RecursionError.

    A and B are in the scanned universe but don't reach Input/Output, so
    findings ARE emitted — this test guards against crashes, not false positives.
    """
    src = (
        "from application_sdk.app import App, entrypoint, task\n"
        "\n"
        "class A(B):\n"
        "    pass\n"
        "\n"
        "class B(A):\n"
        "    pass\n"
        "\n"
        "class MyApp(App):\n"
        "    @entrypoint\n"
        "    async def run_it(self, input: A) -> B:\n"
        "        pass\n"
        "\n"
        "    @task\n"
        "    async def fetch(self, input: B) -> A:\n"
        "        pass\n"
    )
    # Must not raise RecursionError or any exception.
    findings = _scan_one(tmp_path, src)
    # A and B are in tree but don't reach Input/Output → findings emitted.
    assert any(f.rule_id in ("P013", "P014") for f in findings)


# TEST 11 — SDK-contract-import provenance fast-path


def test_p013_silent_when_contracts_imported_directly_from_sdk(
    tmp_path: Path,
) -> None:
    """from application_sdk.contracts import Input, Output → direct SDK import fast-path."""
    src = (
        "from application_sdk.contracts import Input, Output\n"
        "from application_sdk.app import App, entrypoint\n"
        "\n"
        "class MyApp(App):\n"
        "    @entrypoint\n"
        "    async def run_it(self, input: Input) -> Output:\n"
        "        pass\n"
    )
    findings = _scan_one(tmp_path, src)
    assert [f for f in findings if f.rule_id == "P013"] == []


# TEST 12 — arity-0 entrypoint silently skipped


def test_p013_silent_on_arity_zero_entrypoint(tmp_path: Path) -> None:
    """@entrypoint async def run_it(self) → arity-0, skipped (runtime rejects it)."""
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "connector.py": (
            _APP_IMPORTS + "from contracts import FetchOutput\n"
            "class MyApp(App):\n"
            "    @entrypoint\n"
            "    async def run_it(self) -> FetchOutput:\n"
            "        return FetchOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    assert [f for f in findings if f.rule_id == "P013"] == []


# TEST 13 — Optional[...] / X | None unwrap for P013


def test_p013_silent_on_optional_valid_input(tmp_path: Path) -> None:
    """Optional[FetchInput] input annotation → valid after unwrap, no P013."""
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "connector.py": (
            _APP_IMPORTS + "from typing import Optional\n"
            "from contracts import FetchInput, FetchOutput\n"
            "class MyApp(App):\n"
            "    @entrypoint\n"
            "    async def run_it(self, input: Optional[FetchInput]) -> FetchOutput:\n"
            "        return FetchOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    assert [f for f in findings if f.rule_id == "P013"] == []


def test_p013_fires_on_optional_dict_input(tmp_path: Path) -> None:
    """Optional[dict] input annotation → unwraps to dict, still untyped, P013 fires."""
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "connector.py": (
            _APP_IMPORTS + "from typing import Optional\n"
            "from contracts import FetchOutput\n"
            "class MyApp(App):\n"
            "    @entrypoint\n"
            "    async def run_it(self, input: Optional[dict]) -> FetchOutput:\n"
            "        return FetchOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    p013 = [f for f in findings if f.rule_id == "P013"]
    assert len(p013) == 1
    assert "input" in p013[0].message


# TEST 13 continued — Optional for P014


def test_p014_silent_on_optional_valid_input(tmp_path: Path) -> None:
    """Optional[FetchInput] input on @task → valid after unwrap, no P014."""
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "connector.py": (
            _APP_IMPORTS + "from typing import Optional\n"
            "from contracts import FetchInput, FetchOutput\n"
            "class MyApp(App):\n"
            "    @task\n"
            "    async def fetch(self, input: Optional[FetchInput]) -> FetchOutput:\n"
            "        return FetchOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    assert [f for f in findings if f.rule_id == "P014"] == []


def test_p014_fires_on_optional_dict_input(tmp_path: Path) -> None:
    """Optional[dict] input on @task → unwraps to dict, still untyped, P014 fires."""
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "connector.py": (
            _APP_IMPORTS + "from typing import Optional\n"
            "from contracts import FetchOutput\n"
            "class MyApp(App):\n"
            "    @task\n"
            "    async def fetch(self, input: Optional[dict]) -> FetchOutput:\n"
            "        return FetchOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    p014 = [f for f in findings if f.rule_id == "P014"]
    assert len(p014) == 1
    assert "input" in p014[0].message


# BUG 1 regression — -> None return annotation fires


def test_p013_fires_on_none_return_annotation(tmp_path: Path) -> None:
    """@entrypoint with ``-> None`` return → treated as clearly untyped, P013 fires."""
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "connector.py": (
            _APP_IMPORTS + "from contracts import FetchInput\n"
            "class MyApp(App):\n"
            "    @entrypoint\n"
            "    async def run_it(self, input: FetchInput) -> None:\n"
            "        pass\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    p013 = [f for f in findings if f.rule_id == "P013"]
    assert len(p013) == 1
    assert "output" in p013[0].message


def test_p014_fires_on_none_return_annotation(tmp_path: Path) -> None:
    """@task with ``-> None`` return → treated as clearly untyped, P014 fires."""
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "connector.py": (
            _APP_IMPORTS + "from contracts import FetchInput\n"
            "class MyApp(App):\n"
            "    @task\n"
            "    async def fetch(self, input: FetchInput) -> None:\n"
            "        pass\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    p014 = [f for f in findings if f.rule_id == "P014"]
    assert len(p014) == 1
    assert "output" in p014[0].message


# BUG 3 regression — App aliased as BaseApp still fires for implicit run()


def test_p013_fires_on_implicit_run_with_aliased_app_base(tmp_path: Path) -> None:
    """from application_sdk.app import App as BaseApp; class MyApp(BaseApp) — implicit run() fires."""
    src = (
        "from application_sdk.app import App as BaseApp\n"
        "\n"
        "class MyApp(BaseApp):\n"
        "    async def run(self, input: dict) -> dict:\n"
        "        return {}\n"
    )
    findings = _scan_one(tmp_path, src)
    p013 = [f for f in findings if f.rule_id == "P013"]
    assert len(p013) >= 1


# ── P015 UnmodeledBoundedContractField ────────────────────────────────────────


def _p015_ids(src: str) -> list[str]:
    return [f.rule_id for f in scan_text(src, "x.py") if f.rule_id == "P015"]


@pytest.mark.parametrize(
    "annotation",
    [
        "dict",
        "dict[str, str]",
        "dict[str, int]",
        "Dict[str, Any]",
        "Mapping[str, str]",
        "Annotated[dict[str, bool], MaxItems(10)]",
        "list",
        "List",
        "set",
        "list[Any]",
        "List[Any]",
        "set[Any]",
        "frozenset[object]",
        "Sequence[Any]",
        "list[bytearray]",
        "Annotated[list[Any], MaxItems(10)]",
        "list[dict[str, str]]",
        "list[list[Any]]",
    ],
)
def test_p015_fires_on_unmodeled_container(annotation: str) -> None:
    """Dict of primitives, container of Any, or bare container → P015."""
    src = f"class MyInput(Input):\n    data: {annotation}\n"
    assert _p015_ids(src) == ["P015"], f"Expected P015 for annotation '{annotation}'"


@pytest.mark.parametrize(
    "annotation",
    [
        "list[str]",
        "List[int]",
        "set[str]",
        "Set[str]",
        "frozenset[float]",
        "FrozenSet[bool]",
        "Sequence[bytes]",
        "tuple[str, ...]",
        "Tuple[int, int]",
        "Annotated[list[str], MaxItems(100)]",
        "Optional[Annotated[set[int], MaxItems(100)]]",
        "list[str] | None",
        "list[Annotated[str, MaxLen(64)]]",
        "Annotated[list[Annotated[list[str], MaxItems(500)]], MaxItems(200)]",
        "list[set[int]]",
    ],
)
def test_p015_silent_on_scalar_collection(annotation: str) -> None:
    """List/set/tuple of a scalar primitive has no keys to model → no P015."""
    src = f"class MyInput(Input):\n    data: {annotation}\n"
    assert _p015_ids(src) == [], f"Expected no P015 for annotation '{annotation}'"


def test_p015_fires_on_bounded_annotated_dict(tmp_path: Path) -> None:
    """Annotated[dict[str, str], MaxItems(50)] — bounded but unmodeled → P015."""
    src = (
        "from typing import Annotated\n"
        "class MyInput(Input):\n"
        "    data: Annotated[dict[str, str], object()]\n"
    )
    assert _p015_ids(src) == ["P015"]


def test_p015_fires_on_optional_dict(tmp_path: Path) -> None:
    """dict[str, str] | None → P015 (optional wrapper doesn't exempt the container)."""
    src = "class MyInput(Input):\n    data: dict[str, str] | None\n"
    assert _p015_ids(src) == ["P015"]


def test_p015_fires_on_bare_dict_output_field(tmp_path: Path) -> None:
    """Bare dict on an Output contract → P015."""
    src = "class MyOutput(Output):\n    result: dict\n"
    assert _p015_ids(src) == ["P015"]


def test_p015_silent_on_list_of_model(tmp_path: Path) -> None:
    """list[FooModel] — container of a typed class → exempt, no P015."""
    src = (
        "class FooModel:\n"
        "    x: str = ''\n"
        "\n"
        "class MyInput(Input):\n"
        "    items: list[FooModel]\n"
    )
    assert _p015_ids(src) == []


def test_p015_silent_on_dict_str_model(tmp_path: Path) -> None:
    """dict[str, FooModel] — dict of model values → exempt, no P015."""
    src = (
        "class FooModel:\n"
        "    x: str = ''\n"
        "\n"
        "class MyInput(Input):\n"
        "    lookup: dict[str, FooModel]\n"
    )
    assert _p015_ids(src) == []


def test_p015_silent_on_scalar_field(tmp_path: Path) -> None:
    """Non-container scalar field on a contract → no P015."""
    src = (
        "class MyInput(Input):\n"
        "    connection_id: str\n"
        "    limit: int\n"
        "    enabled: bool\n"
    )
    assert _p015_ids(src) == []


def test_p015_silent_on_non_contract_class(tmp_path: Path) -> None:
    """dict[str, str] field on a non-contract class → no P015."""
    src = "class SomeConfig:\n    settings: dict[str, str]\n"
    assert _p015_ids(src) == []


def test_p015_fires_on_optional_annotated_dict(tmp_path: Path) -> None:
    """Optional[Annotated[dict[str, str], MaxItems(50)]] → BUG 2 regression.

    The unwrap loop must handle both Annotated-outer and Optional-outer orderings.
    """
    src = (
        "from typing import Annotated, Optional\n"
        "class FetchInput(Input):\n"
        "    metadata: Optional[Annotated[dict[str, str], 'MaxItems(50)']]\n"
    )
    assert _p015_ids(src) == ["P015"]


def test_p015_silent_on_foreign_output(tmp_path: Path) -> None:
    """A class extending Output imported from a non-SDK module is excluded."""
    src = (
        "from pydantic_ai import Output\n"
        "\n"
        "class MyResult(Output):\n"
        "    data: dict[str, str]\n"
    )
    assert _p015_ids(src) == []


def test_p015_suppression_directive(tmp_path: Path) -> None:
    """# conformance: ignore[P015] suppresses the finding."""
    src = (
        "class MyInput(Input):\n"
        "    # conformance: ignore[P015] schema varies per connector version\n"
        "    data: dict[str, str]\n"
    )
    findings = [f for f in scan_text(src, "x.py") if f.rule_id == "P015"]
    assert len(findings) == 1
    assert findings[0].suppressed is True


def test_p015_is_warn_tier() -> None:
    """P015 is WARN, not BLOCK — a modeling nudge, not a gate failure."""
    assert get_rule("P015").tier is EnforcementTier.WARN


def test_p015_warn_violation_passes_gate(tmp_path: Path) -> None:
    """An unsuppressed P015 (WARN) does not fail the gate (exit 0)."""
    (tmp_path / "m.py").write_text("class MyInput(Input):\n    data: dict[str, str]\n")
    code = main(["--root", str(tmp_path), str(tmp_path / "m.py")])
    assert code == 0


def test_p015_result_is_warning_disposition(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text("class MyInput(Input):\n    data: dict[str, str]\n")
    sarif_file = tmp_path / "out.sarif"
    main(
        [
            "--root",
            str(tmp_path),
            str(tmp_path / "m.py"),
            "--sarif-output",
            str(sarif_file),
        ]
    )
    report = SarifReport.model_validate(msgspec.json.decode(sarif_file.read_text()))
    p015_results = [r for r in report.runs[0].results if r.rule_id == "P015"]
    assert len(p015_results) >= 1
    assert all(derive_disposition(r) == Disposition.WARNING for r in p015_results)


# ── P013/P014 fixed-point unwrap regressions ──────────────────────────────────


def test_p013_fires_on_optional_annotated_dict_input(tmp_path: Path) -> None:
    """Optional[Annotated[dict[str,str], M]] input → fixed-point loop unwraps both layers → P013."""
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "connector.py": (
            _APP_IMPORTS + "from typing import Annotated, Optional\n"
            "from contracts import FetchOutput\n"
            "class MyApp(App):\n"
            "    @entrypoint\n"
            "    async def run_it(\n"
            "        self, input: Optional[Annotated[dict[str, str], object()]]\n"
            "    ) -> FetchOutput:\n"
            "        return FetchOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    p013 = [f for f in findings if f.rule_id == "P013"]
    assert len(p013) == 1
    assert "input" in p013[0].message


def test_p014_fires_on_optional_annotated_dict_input(tmp_path: Path) -> None:
    """Optional[Annotated[dict[str,str], M]] input on @task → P014."""
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "connector.py": (
            _APP_IMPORTS + "from typing import Annotated, Optional\n"
            "from contracts import FetchOutput\n"
            "class MyApp(App):\n"
            "    @task\n"
            "    async def fetch(\n"
            "        self, input: Optional[Annotated[dict[str, str], object()]]\n"
            "    ) -> FetchOutput:\n"
            "        return FetchOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    p014 = [f for f in findings if f.rule_id == "P014"]
    assert len(p014) == 1
    assert "input" in p014[0].message


def test_p013_fires_on_annotated_optional_dict_input(tmp_path: Path) -> None:
    """Annotated[Optional[dict], M] input → outer Annotated then Optional unwrapped → P013."""
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "connector.py": (
            _APP_IMPORTS + "from typing import Annotated, Optional\n"
            "from contracts import FetchOutput\n"
            "class MyApp(App):\n"
            "    @entrypoint\n"
            "    async def run_it(\n"
            "        self, input: Annotated[Optional[dict], object()]\n"
            "    ) -> FetchOutput:\n"
            "        return FetchOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    p013 = [f for f in findings if f.rule_id == "P013"]
    assert len(p013) == 1
    assert "input" in p013[0].message


# ── P013/P014 aliased SDK decorator regressions ───────────────────────────────


def test_p013_fires_on_aliased_sdk_entrypoint_decorator(tmp_path: Path) -> None:
    """from application_sdk.app import entrypoint as ep; @ep with dict input → P013."""
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "connector.py": (
            "from application_sdk.app import App\n"
            "from application_sdk.app import entrypoint as ep\n"
            "from contracts import FetchOutput\n"
            "class MyApp(App):\n"
            "    @ep\n"
            "    async def run_it(self, input: dict) -> FetchOutput:\n"
            "        return FetchOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    p013 = [f for f in findings if f.rule_id == "P013"]
    assert len(p013) == 1
    assert "input" in p013[0].message


def test_p014_fires_on_aliased_sdk_task_decorator(tmp_path: Path) -> None:
    """from application_sdk.app import task as sdk_task; @sdk_task with dict input → P014."""
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "connector.py": (
            "from application_sdk.app import App\n"
            "from application_sdk.app import task as sdk_task\n"
            "from contracts import FetchOutput\n"
            "class MyApp(App):\n"
            "    @sdk_task\n"
            "    async def fetch(self, input: dict) -> FetchOutput:\n"
            "        return FetchOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    p014 = [f for f in findings if f.rule_id == "P014"]
    assert len(p014) == 1
    assert "input" in p014[0].message


# ── P013/P014 keyword-only parameter regressions ──────────────────────────────


def test_p014_fires_on_kwonly_input(tmp_path: Path) -> None:
    """def fetch(self, *, input: dict) — keyword-only param caught by _get_non_self_params → P014."""
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "connector.py": (
            _APP_IMPORTS + "from contracts import FetchOutput\n"
            "class MyApp(App):\n"
            "    @task\n"
            "    async def fetch(self, *, input: dict) -> FetchOutput:\n"
            "        return FetchOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    p014 = [f for f in findings if f.rule_id == "P014"]
    assert len(p014) == 1
    assert "input" in p014[0].message


def test_p013_fires_on_kwonly_input(tmp_path: Path) -> None:
    """def run_it(self, *, input: dict) — keyword-only input on @entrypoint → P013."""
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "connector.py": (
            _APP_IMPORTS + "from contracts import FetchOutput\n"
            "class MyApp(App):\n"
            "    @entrypoint\n"
            "    async def run_it(self, *, input: dict) -> FetchOutput:\n"
            "        return FetchOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    p013 = [f for f in findings if f.rule_id == "P013"]
    assert len(p013) == 1
    assert "input" in p013[0].message


# ── P026 GetattrOnTypedContractField ───────────────────────────────────────────


def test_p026_fires_on_getattr_with_default_on_typed_param() -> None:
    src = (
        "class MyApp:\n"
        "    @task\n"
        "    async def fetch(self, input: FetchInput) -> FetchOutput:\n"
        '        wid = getattr(input, "workflow_id", "")\n'
        "        return FetchOutput()\n"
    )
    assert "P026" in _ids(src)


def test_p026_fires_on_entrypoint_too() -> None:
    src = (
        "class MyApp:\n"
        "    @entrypoint\n"
        "    async def run_it(self, input: FetchInput) -> FetchOutput:\n"
        '        return getattr(input, "output_path", None)\n'
    )
    assert "P026" in _ids(src)


def test_p026_fires_on_kwonly_input() -> None:
    # def fetch(self, *, input: FetchInput) — keyword-only typed contract param,
    # the canonical form P013/P014 accept; getattr-with-default must still fire.
    src = (
        "class MyApp:\n"
        "    @task\n"
        "    async def fetch(self, *, input: FetchInput) -> FetchOutput:\n"
        '        wid = getattr(input, "workflow_id", "")\n'
        "        return FetchOutput()\n"
    )
    assert "P026" in _ids(src)


def test_p026_fires_on_pep604_optional_input() -> None:
    # input: FetchInput | None (PEP 604 union) must unwrap to the typed contract,
    # like Optional[FetchInput] and bare FetchInput already do.
    src = (
        "class MyApp:\n"
        "    @task\n"
        "    async def fetch(self, input: FetchInput | None) -> FetchOutput:\n"
        '        wid = getattr(input, "workflow_id", "")\n'
        "        return FetchOutput()\n"
    )
    assert "P026" in _ids(src)


def test_p026_fires_on_optional_input() -> None:
    src = (
        "class MyApp:\n"
        "    @task\n"
        "    async def fetch(self, input: Optional[FetchInput]) -> FetchOutput:\n"
        '        wid = getattr(input, "workflow_id", "")\n'
        "        return FetchOutput()\n"
    )
    assert "P026" in _ids(src)


def test_p026_no_finding_on_attribute_access() -> None:
    src = (
        "class MyApp:\n"
        "    @task\n"
        "    async def fetch(self, input: FetchInput) -> FetchOutput:\n"
        "        wid = input.workflow_id\n"
        "        return FetchOutput()\n"
    )
    assert "P026" not in _ids(src)


def test_p026_no_finding_on_untyped_param() -> None:
    # input: dict is clearly-untyped — that boundary is P013/P014's concern.
    src = (
        "class MyApp:\n"
        "    @task\n"
        "    async def fetch(self, input: dict) -> FetchOutput:\n"
        '        wid = getattr(input, "workflow_id", "")\n'
        "        return FetchOutput()\n"
    )
    assert "P026" not in _ids(src)


def test_p026_no_finding_without_default() -> None:
    # Two-arg getattr still raises AttributeError — not the silent-substitution hazard.
    src = (
        "class MyApp:\n"
        "    @task\n"
        "    async def fetch(self, input: FetchInput) -> FetchOutput:\n"
        '        wid = getattr(input, "workflow_id")\n'
        "        return FetchOutput()\n"
    )
    assert "P026" not in _ids(src)


def test_p026_no_finding_outside_entrypoint_or_task() -> None:
    src = (
        "class MyApp:\n"
        "    async def helper(self, input: FetchInput) -> FetchOutput:\n"
        '        wid = getattr(input, "workflow_id", "")\n'
        "        return FetchOutput()\n"
    )
    assert "P026" not in _ids(src)


def test_p026_suppressed_inline() -> None:
    src = (
        "class MyApp:\n"
        "    @task\n"
        "    async def fetch(self, input: FetchInput) -> FetchOutput:\n"
        '        wid = getattr(input, "workflow_id", "")  '
        "# conformance: ignore[P026] input is sometimes a raw dict in this legacy path\n"
        "        return FetchOutput()\n"
    )
    fs = [f for f in scan_text(src, "x.py") if f.rule_id == "P026"]
    assert fs and all(f.suppressed for f in fs)


# ── P027 AppStateAsCrossTaskChannel ────────────────────────────────────────────


def _p027_ids(findings: list) -> list[str]:
    return [f.rule_id for f in findings if f.rule_id == "P027"]


def test_p027_fires_on_read_with_no_writer(tmp_path: Path) -> None:
    src = (
        "class MyApp:\n"
        "    def run(self):\n"
        '        return self.get_app_state("auth_header")\n'
    )
    assert _p027_ids(_scan_one(tmp_path, src)) == ["P027"]


def test_p027_fires_when_only_writer_stores_none(tmp_path: Path) -> None:
    # The openapi shape: a "claim ownership" write of None, no real populating write.
    src = (
        "class MyApp:\n"
        "    def run(self):\n"
        '        h = self.get_app_state("auth_header")\n'
        '        self.set_app_state("auth_header", None)\n'
    )
    assert _p027_ids(_scan_one(tmp_path, src)) == ["P027"]


def test_p027_no_finding_when_populating_writer_exists(tmp_path: Path) -> None:
    src = (
        "class MyApp:\n"
        "    def run(self):\n"
        '        cfg = self.get_app_state("cfg")\n'
        "        if cfg is None:\n"
        "            cfg = build()\n"
        '            self.set_app_state("cfg", cfg)\n'
    )
    assert _p027_ids(_scan_one(tmp_path, src)) == []


def test_p027_no_finding_on_dynamic_key(tmp_path: Path) -> None:
    src = "class MyApp:\n    def run(self, k):\n        return self.get_app_state(k)\n"
    assert _p027_ids(_scan_one(tmp_path, src)) == []


def test_p027_resolves_key_constant_across_files(tmp_path: Path) -> None:
    # Key defined in one module, read in another, no writer anywhere.
    files = {
        "consts.py": 'AUTH_KEY = "_validated_auth_header"\n',
        "connector.py": (
            "from consts import AUTH_KEY\n"
            "class MyApp:\n"
            "    def run(self):\n"
            "        return self.get_app_state(AUTH_KEY)\n"
        ),
    }
    assert _p027_ids(scan_files(scan_all, tmp_path, files)) == ["P027"]


def test_p027_suppressed_inline(tmp_path: Path) -> None:
    src = (
        "class MyApp:\n"
        "    def run(self):\n"
        '        return self.get_app_state("auth_header")  '
        "# conformance: ignore[P027] writer lives in an external base class\n"
    )
    fs = [f for f in _scan_one(tmp_path, src) if f.rule_id == "P027"]
    assert fs and all(f.suppressed for f in fs)


# ── P028 ManualQualifiedNameFString ────────────────────────────────────────────


def test_p028_fires_on_qualified_name_fstring() -> None:
    src = 'db_qn = f"{connection_qualified_name}/{db_name}"\n'
    assert "P028" in _ids(src)


def test_p028_fires_on_qn_chain_variable() -> None:
    # Second link references db_qn (matches *_qn) and has a separator.
    src = 'schema_qn = f"{db_qn}/{schema_name}"\n'
    assert "P028" in _ids(src)


def test_p028_no_finding_without_separator() -> None:
    src = 'label = f"qn is {connection_qualified_name}"\n'
    assert "P028" not in _ids(src)


def test_p028_no_finding_without_qualified_name_ref() -> None:
    src = 'path = f"{base_dir}/{child}"\n'
    assert "P028" not in _ids(src)


def test_p028_suppressed_inline() -> None:
    src = (
        'qn = f"{connection_qualified_name}/{db_name}"  '
        "# conformance: ignore[P028] raw qualifiedName required for a lineage shim\n"
    )
    fs = [f for f in scan_text(src, "x.py") if f.rule_id == "P028"]
    assert fs and all(f.suppressed for f in fs)


def test_p028_no_finding_on_object_store_key_prefix() -> None:
    # qn embedded AFTER a literal storage-namespace prefix → object-store key,
    # not an asset qualifiedName. Must not fire.
    src = (
        'k = f"persistent-artifacts/apps/publish/state/'
        '{connection_qualified_name}/publish-state"\n'
    )
    assert "P028" not in _ids(src)


def test_p028_no_finding_on_argo_artifacts_key() -> None:
    src = 'k = f"argo-artifacts/{connection_qualified_name}/current-state"\n'
    assert "P028" not in _ids(src)


def test_p028_no_finding_on_multiline_object_store_key() -> None:
    # Implicitly-concatenated f-string (parenthesised) is one JoinedStr node;
    # the leading literal still precedes the qn ref.
    src = (
        "k = (\n"
        '    f"persistent-artifacts/apps/publish/state/"\n'
        '    f"{connection_qn}/lineage/publish-state"\n'
        ")\n"
    )
    assert "P028" not in _ids(src)


def test_p028_still_fires_when_qn_is_rooted() -> None:
    # qn is the leading segment → genuine hand-built qualifiedName, still flagged
    # even though later literal segments contain slashes.
    src = 'qn = f"{connection_qn}/collections/{collection_id}"\n'
    assert "P028" in _ids(src)


def test_p028_no_finding_on_dynamic_prefix_embedded_qn() -> None:
    # Boundary case: a dynamic (non-literal) leading segment, then a bare "/"
    # separator, then an embedded qn. The qn is NOT the leading segment, so this
    # is object-store-key-shaped (a storage path with a runtime prefix), not a
    # rooted asset qualifiedName — the discriminator exempts it. Pinned so a
    # future refactor of the first-qn-ref early-return can't silently start
    # flagging it (which would reintroduce a false positive on non-rooted keys).
    src = 'k = f"{run_id}/{connection_qn}/current-state"\n'
    assert "P028" not in _ids(src)


# ── P052 EntitySerializationBypass ─────────────────────────────────────────────


def _p052(src: str, file: str = "app/connector.py") -> list:
    return [f for f in scan_text(src, file) if f.rule_id == "P052"]


def test_p052_fires_on_to_nested_bytes() -> None:
    # A transform that has the asset write its own wire line.
    src = 'out_f.write(asset.to_nested_bytes() + b"\\n")\n'
    assert len(_p052(src)) == 1


def test_p052_fires_on_to_nested_dict() -> None:
    src = "entity = map_connection(conn).to_nested_dict()\n"
    assert len(_p052(src)) == 1


def test_p052_fires_on_to_atlas_format_imported_from_pyatlan_v9() -> None:
    src = (
        "from pyatlan_v9.model.transform import to_atlas_format\n"
        "def f(asset):\n"
        "    return to_atlas_format(asset)\n"
    )
    assert len(_p052(src)) == 1


def test_p052_fires_on_aliased_to_atlas_format() -> None:
    src = (
        "from pyatlan_v9.model.transform import to_atlas_format as encode\n"
        "encode(asset)\n"
    )
    assert len(_p052(src)) == 1


@pytest.mark.parametrize(
    "src",
    [
        "from pyatlan_v9.model import transform\ntransform.to_atlas_format(a)\n",
        "import pyatlan_v9.model.transform as t\nt.to_atlas_format(a)\n",
        "import pyatlan_v9.model.transform\npyatlan_v9.model.transform.to_atlas_format(a)\n",
    ],
    ids=["from-module", "import-as", "dotted"],
)
def test_p052_fires_on_to_atlas_format_via_module(src: str) -> None:
    assert len(_p052(src)) == 1


def test_p052_fires_on_function_local_import() -> None:
    src = (
        "def f(asset):\n"
        "    from pyatlan_v9.model.transform import to_atlas_format\n"
        "    return to_atlas_format(asset)\n"
    )
    assert len(_p052(src)) == 1


_P052_ENCODER_IMPORT = "from pyatlan_v9.model.transform import to_atlas_format\n"


@pytest.mark.parametrize(
    "src",
    [
        # A parameter shadows the module-level import.
        "def f(to_atlas_format, a):\n    return to_atlas_format(a)\n",
        # A local helper shadows it.
        "def f(a):\n"
        "    def to_atlas_format(x):\n"
        "        return x\n"
        "    return to_atlas_format(a)\n",
        # A later module-level rebinding shadows it for calls after it.
        "def to_atlas_format(x):\n    return x\nto_atlas_format(1)\n",
    ],
    ids=["parameter", "local-def", "module-rebind"],
)
def test_p052_no_finding_when_encoder_is_shadowed(src: str) -> None:
    assert _p052(_P052_ENCODER_IMPORT + src) == []


def test_p052_import_in_one_function_does_not_leak_into_another() -> None:
    src = (
        "def g(a):\n"
        "    from pyatlan_v9.model.transform import to_atlas_format\n"
        "    return a\n"
        "def f(a):\n"
        "    return to_atlas_format(a)\n"
    )
    assert _p052(src) == []


def test_p052_unrelated_local_import_does_not_mask_module_encoder() -> None:
    # g's import of a same-named helper is g's business; f still calls
    # pyatlan's encoder through the module-level import.
    src = _P052_ENCODER_IMPORT + (
        "def g(a):\n"
        "    from mylib.encoders import to_atlas_format\n"
        "    return to_atlas_format(a)\n"
        "def f(a):\n"
        "    return to_atlas_format(a)\n"
    )
    fs = _p052(src)
    assert [f.line for f in fs] == [6]


def test_p052_class_body_binding_is_not_visible_to_methods() -> None:
    # Python skips class scope when resolving names inside a method, so the
    # method's call is the module-level pyatlan encoder.
    src = _P052_ENCODER_IMPORT + (
        "class C:\n"
        "    to_atlas_format = staticmethod(lambda a: a)\n"
        "    def m(self, a):\n"
        "        return to_atlas_format(a)\n"
    )
    assert len(_p052(src)) == 1


@pytest.mark.parametrize(
    "src",
    [
        "from application_sdk.common.entity_envelope import to_atlas_format_dict\n"
        "to_atlas_format_dict(asset)\n",
        "from application_sdk.common import entity_envelope as ee\n"
        "ee.to_atlas_format_dict(asset)\n",
        "import application_sdk.common.entity_envelope\n"
        "application_sdk.common.entity_envelope.to_atlas_format_dict(asset)\n",
        # asset_serialization imports it at module level, so it resolves there
        # too even though it is not in that module's __all__.
        "from application_sdk.common.asset_serialization import "
        "to_atlas_format_dict\n"
        "to_atlas_format_dict(asset)\n",
        "from application_sdk.common import asset_serialization as ser\n"
        "ser.to_atlas_format_dict(asset)\n",
    ],
    ids=[
        "from-import",
        "module-alias",
        "dotted",
        "asset-serialization-from-import",
        "asset-serialization-module-alias",
    ],
)
def test_p052_fires_on_sdk_to_atlas_format_dict(src: str) -> None:
    assert len(_p052(src)) == 1


def test_p052_no_finding_on_unrelated_to_atlas_format_dict() -> None:
    src = "from mylib import to_atlas_format_dict\nto_atlas_format_dict(asset)\n"
    assert _p052(src) == []


@pytest.mark.parametrize(
    "src",
    [
        "encode = asset.to_nested_bytes\nencode()\n",
        "def f(asset):\n    encode = asset.to_nested_dict\n    return encode()\n",
        _P052_ENCODER_IMPORT + "enc = to_atlas_format\nenc(asset)\n",
        _P052_ENCODER_IMPORT + "enc = to_atlas_format\nenc2 = enc\nenc2(asset)\n",
        "from pyatlan_v9.model import transform\n"
        "t = transform\n"
        "t.to_atlas_format(asset)\n",
    ],
    ids=[
        "bound-method",
        "bound-method-in-function",
        "encoder-alias",
        "alias-chain",
        "module-alias",
    ],
)
def test_p052_follows_saved_serializer_alias(src: str) -> None:
    assert len(_p052(src)) == 1


@pytest.mark.parametrize(
    "src",
    [
        # A rebinding in a branch that may not run leaves the import live.
        _P052_ENCODER_IMPORT
        + "if use_other:\n    to_atlas_format = other\nto_atlas_format(asset)\n",
        # Either branch may bind it; one of them is the encoder.
        "if flag:\n"
        "    from pyatlan_v9.model.transform import to_atlas_format as enc\n"
        "else:\n"
        "    enc = other\n"
        "enc(asset)\n",
        # The try-import fallback shape.
        "try:\n"
        "    from pyatlan_v9.model.transform import to_atlas_format\n"
        "except ImportError:\n"
        "    to_atlas_format = None\n"
        "to_atlas_format(asset)\n",
        # A loop that runs zero times never binds its target.
        _P052_ENCODER_IMPORT
        + "for to_atlas_format in callbacks:\n    pass\nto_atlas_format(asset)\n",
    ],
    ids=["if-no-else", "if-else", "try-except", "for-target"],
)
def test_p052_conditional_rebinding_keeps_the_encoder_visible(src: str) -> None:
    assert len(_p052(src)) == 1


def test_p052_unconditional_rebinding_after_a_branch_hides_it() -> None:
    # The straight-line rebinding definitely runs last, whatever the branch did.
    src = _P052_ENCODER_IMPORT + (
        "if flag:\n    enc = to_atlas_format\nenc = other\nenc(asset)\n"
    )
    assert _p052(src) == []


def test_p052_finally_rebinding_is_definite_after_the_try() -> None:
    # finally always runs before the statement after the try is reached.
    src = _P052_ENCODER_IMPORT + (
        "try:\n"
        "    pass\n"
        "finally:\n"
        "    to_atlas_format = other\n"
        "to_atlas_format(asset)\n"
    )
    assert _p052(src) == []


def test_p052_rebinding_in_try_body_stays_conditional_despite_finally() -> None:
    # The try body may raise before its rebinding; finally does not change that.
    src = _P052_ENCODER_IMPORT + (
        "try:\n"
        "    risky()\n"
        "    to_atlas_format = other\n"
        "except ValueError:\n"
        "    pass\n"
        "finally:\n"
        "    cleanup()\n"
        "to_atlas_format(asset)\n"
    )
    assert len(_p052(src)) == 1


def test_p052_rebinding_in_the_calls_own_branch_hides_it() -> None:
    src = _P052_ENCODER_IMPORT + (
        "if flag:\n    to_atlas_format = other\n    to_atlas_format(asset)\n"
    )
    assert _p052(src) == []


def test_p052_late_global_rebinding_is_seen_by_a_function() -> None:
    # f reads the module global when it is called — after the rebinding.
    # By source line the latest binding above f is the harmless one; by
    # runtime it is the encoder.
    src = (
        "enc = other\n"
        "def f(a):\n"
        "    return enc(a)\n"
        "from pyatlan_v9.model.transform import to_atlas_format as enc\n"
        "f(asset)\n"
    )
    fs = _p052(src)
    assert [f.line for f in fs] == [3]


def test_p052_comprehension_target_does_not_shadow_the_enclosing_scope() -> None:
    # The comprehension's target lives in its own scope; the later call is
    # still pyatlan's encoder.
    src = _P052_ENCODER_IMPORT + (
        "[x for to_atlas_format in callbacks]\nto_atlas_format(asset)\n"
    )
    fs = _p052(src)
    assert [f.line for f in fs] == [3]


def test_p052_comprehension_target_shadows_inside_the_comprehension() -> None:
    src = _P052_ENCODER_IMPORT + "[to_atlas_format(a) for to_atlas_format in cbs]\n"
    assert _p052(src) == []


def test_p052_comprehension_reads_its_enclosing_scope_with_control_flow() -> None:
    # The comprehension runs where it is written, after the rebinding.
    src = _P052_ENCODER_IMPORT + (
        "to_atlas_format = other\n[to_atlas_format(a) for a in assets]\n"
    )
    assert _p052(src) == []


def test_p052_comprehension_still_catches_the_encoder() -> None:
    src = _P052_ENCODER_IMPORT + "[to_atlas_format(a) for a in assets]\n"
    assert len(_p052(src)) == 1


@pytest.mark.parametrize("name", ["encode", "retained"])
def test_p052_chained_assignment_aliases_every_target(name: str) -> None:
    src = f"encode = retained = asset.to_nested_bytes\n{name}()\n"
    assert len(_p052(src)) == 1


def test_p052_cyclic_alias_terminates() -> None:
    assert _p052("a = b\nb = a\na()\n") == []


def test_p052_no_finding_on_entity_bytes() -> None:
    # The atlan-mysql-app shape: entity_bytes owns the wire line, the app
    # decorates what it produced.
    src = (
        "import orjson\n"
        "from application_sdk.common.asset_serialization import entity_bytes\n"
        "def map_view(asset, envelope):\n"
        "    entity = orjson.loads(entity_bytes(asset, envelope=envelope))\n"
        '    entity["defaultSchemaName"] = "s"\n'
        "    return entity\n"
    )
    assert _p052(src) == []


def test_p052_no_finding_on_unrelated_to_atlas_format() -> None:
    # A same-named local helper is not pyatlan's encoder.
    src = "def to_atlas_format(x):\n    return x\nto_atlas_format(1)\n"
    assert _p052(src) == []


def test_p052_no_finding_on_to_atlas_format_from_other_package() -> None:
    src = "from mylib.encoders import to_atlas_format\nto_atlas_format(a)\n"
    assert _p052(src) == []


@pytest.mark.parametrize(
    "file",
    ["app/generated/_models.py", "main.py", "scripts/seed.py", "x.py"],
)
def test_p052_scoped_to_hand_written_app_source(file: str) -> None:
    src = "asset.to_nested_bytes()\n"
    assert _p052(src, file) == []


def test_p052_fires_in_nested_app_package() -> None:
    assert len(_p052("asset.to_nested_bytes()\n", "app/mappers/tables.py")) == 1


def test_p052_justified_suppression_is_honoured() -> None:
    # The sanctioned carve-out: a ConnectionRef, not an entity line.
    src = (
        "from pyatlan_v9.model.transform import to_atlas_format\n"
        "# conformance: ignore[P052] ConnectionRef payload, not an entity line\n"
        "ref = ConnectionRef.model_validate(to_atlas_format(conn))\n"
    )
    fs = _p052(src)
    assert len(fs) == 1
    assert fs[0].suppressed


def test_p052_unrelated_suppression_does_not_hide_finding() -> None:
    src = "asset.to_nested_bytes()  # conformance: ignore[P028] wrong rule\n"
    fs = _p052(src)
    assert len(fs) == 1
    assert not fs[0].suppressed


def test_p052_scan_all_uses_repo_relative_path(tmp_path: Path) -> None:
    # scan_all passes the path relative to the repo root, so the app/ scope
    # gate must hold on the full-suite path too, not just scan_text.
    app = tmp_path / "app"
    (app / "generated").mkdir(parents=True)
    (app / "connector.py").write_text("asset.to_nested_bytes()\n", encoding="utf-8")
    (app / "generated" / "_m.py").write_text(
        "asset.to_nested_bytes()\n", encoding="utf-8"
    )
    findings = [
        f
        for f in scan_all(sorted(tmp_path.rglob("*.py")), tmp_path)
        if f.rule_id == "P052"
    ]
    assert [f.file for f in findings] == [str(Path("app") / "connector.py")]


def test_p052_rule_is_app_scoped_warn() -> None:
    rule = get_rule("P052")
    assert rule.tier is EnforcementTier.WARN
    assert rule.scope.value == "app"


# ── P013/P014 same-bare-name resolution ───────────────────────────────────────


def test_p014_silent_when_a_same_named_class_lives_in_another_file(
    tmp_path: Path,
) -> None:
    """The annotation resolves to the class defined in the SAME module.

    Two files define ``LineageInput``: a plain ``BaseModel`` in models.py and
    the real boundary contract next to the ``@task`` that uses it. Python binds
    the module-local one; a bare-name registry that keeps whichever it saw first
    can bind the other and report a violation on correct code.
    """
    files = {
        "models.py": (
            "from pydantic import BaseModel\n"
            "class LineageInput(BaseModel):\n"
            "    path: str = ''\n"
        ),
        "workflow.py": (
            _APP_IMPORTS + "from application_sdk.contracts import Input, Output\n"
            "class LineageInput(Input):\n"
            "    path: str = ''\n"
            "class LineageOutput(Output):\n"
            "    rows: int = 0\n"
            "class MyApp(App):\n"
            "    @task\n"
            "    async def process(self, input: LineageInput) -> LineageOutput:\n"
            "        return LineageOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    assert [f.rule_id for f in findings if f.rule_id in ("P013", "P014")] == []


def test_p014_still_fires_when_the_local_class_is_the_untyped_one(
    tmp_path: Path,
) -> None:
    """Shadowing must not become a blanket excuse: if the module-local class is
    the plain BaseModel, P014 still fires even though a valid same-named
    contract exists elsewhere."""
    files = {
        "contracts.py": (
            "from application_sdk.contracts import Input\n"
            "class LineageInput(Input):\n"
            "    path: str = ''\n"
        ),
        "workflow.py": (
            _APP_IMPORTS + "from application_sdk.contracts import Output\n"
            "from pydantic import BaseModel\n"
            "class LineageInput(BaseModel):\n"
            "    path: str = ''\n"
            "class LineageOutput(Output):\n"
            "    rows: int = 0\n"
            "class MyApp(App):\n"
            "    @task\n"
            "    async def process(self, input: LineageInput) -> LineageOutput:\n"
            "        return LineageOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    assert [f.rule_id for f in findings if f.rule_id == "P014"] == ["P014"]


def test_p013_silent_when_a_class_shadows_its_own_generated_base(
    tmp_path: Path,
) -> None:
    """The toolkit shape: the app subclasses the generated class of the SAME name.

    ``from app.generated.input import AppInputContract as _Generated`` followed by
    ``class AppInputContract(_Generated)`` de-aliases the base back to the class's
    own name. That is never literal self-inheritance — it is an import of a
    same-named class the bare-name registry cannot hold twice — so the chain is
    unresolvable, not a proven non-Input.

    Scan order is load-bearing: ``by_name`` is first-wins, so ``contracts.py``
    must be registered before ``generated.py``. Otherwise the generated
    ``AppInputContract(Input)`` occupies the name, the annotation resolves
    ``True`` against it, and neither file-local shadowing nor ``same_name_base``
    runs — the old resolver is silent on that fixture too.
    """
    files = {
        "contracts.py": (
            "from generated import AppInputContract as _GeneratedAppInputContract\n"
            "class AppInputContract(_GeneratedAppInputContract):\n"
            "    include_filter: str = ''\n"
        ),
        "generated.py": (
            "from application_sdk.contracts import Input\n"
            "class AppInputContract(Input):\n"
            "    connection_id: str = ''\n"
        ),
        "connector.py": (
            _APP_IMPORTS + "from application_sdk.contracts import Output\n"
            "from contracts import AppInputContract\n"
            "class AppOutput(Output):\n"
            "    rows: int = 0\n"
            "class MyApp(App):\n"
            "    @entrypoint\n"
            "    async def extract(self, input: AppInputContract) -> AppOutput:\n"
            "        return AppOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    assert [f.rule_id for f in findings if f.rule_id in ("P013", "P014")] == []


_ALIASED_SAME_NAME_CONTRACTS = (
    "from pydantic import BaseModel\n"
    "from generated import AppInputContract as _GeneratedInput\n"
    "from generated import AppOutputContract as _GeneratedOutput\n"
    "class AppInputContract(_GeneratedInput):\n"
    "    include_filter: str = ''\n"
    "class AppOutputContract(_GeneratedOutput):\n"
    "    rows: int = 0\n"
    "class NotAContract(BaseModel):\n"
    "    value: str = ''\n"
    "DomainInput = AppInputContract\n"
    "DomainOutput = AppOutputContract\n"
    "ReExportedInput = DomainInput\n"
    "UnrelatedInput = NotAContract\n"
)

_ALIASED_SAME_NAME_GENERATED = (
    "from application_sdk.contracts import Input, Output\n"
    "class AppInputContract(Input):\n"
    "    connection_id: str = ''\n"
    "class AppOutputContract(Output):\n"
    "    total: int = 0\n"
)


@pytest.mark.parametrize(
    ("method", "expected"),
    [
        pytest.param(
            "    async def run(self, input: DomainInput) -> DomainOutput:\n",
            [],
            id="p013-input-and-output-aliases",
        ),
        pytest.param(
            "    async def run(self, input: AppInputContract) -> DomainOutput:\n",
            [],
            id="p013-output-alias",
        ),
        pytest.param(
            "    @task\n"
            "    async def fetch(self, input: DomainInput) -> DomainOutput:\n",
            [],
            id="p014-task-aliases",
        ),
        pytest.param(
            "    async def run(self, input: ReExportedInput) -> DomainOutput:\n",
            [],
            id="p013-alias-of-alias",
        ),
        pytest.param(
            "    async def run(self, input: UnrelatedInput) -> AppOutputContract:\n",
            ["P013"],
            id="p013-alias-of-unrelated-class-still-fires",
        ),
    ],
)
@pytest.mark.parametrize("generated_first", [False, True])
def test_aliased_same_named_contracts_across_boundary_shapes(
    tmp_path: Path, method: str, expected: list[str], generated_first: bool
) -> None:
    """Aliases of a class that subclasses a same-named contract resolve through
    that contract on every boundary shape and in both scan orders; an alias of a
    class that never reaches Input is still a violation."""
    files = {
        "contracts.py": _ALIASED_SAME_NAME_CONTRACTS,
        "generated.py": _ALIASED_SAME_NAME_GENERATED,
    }
    if generated_first:
        files = dict(reversed(files.items()))
    files = {
        **files,
        "connector.py": (
            _APP_IMPORTS + "from contracts import AppInputContract, AppOutputContract, "
            "DomainInput, DomainOutput, ReExportedInput, UnrelatedInput\n"
            "class MyApp(App):\n" + method + "        return DomainOutput()\n"
        ),
    }
    findings = [
        f
        for f in scan_files(scan_all, tmp_path, files)
        if f.rule_id in ("P013", "P014")
    ]
    assert [f.rule_id for f in findings] == expected
    if expected:
        assert "'UnrelatedInput'" in findings[0].message


def test_p013_silent_on_the_rebinding_alias_itself(tmp_path: Path) -> None:
    """``input: Thing`` where another file binds ``Thing = Foo`` over
    ``class Foo(Thing)``: the base names the lookup key, so it stays
    unresolvable, as on main."""
    files = {
        "contracts.py": (
            "from thirdparty import Thing\nclass Foo(Thing):\n    x: str = ''\n"
        ),
        "rebind.py": "from contracts import Foo\nThing = Foo\n",
        "connector.py": (
            _APP_IMPORTS + "from application_sdk.contracts import Output\n"
            "from rebind import Thing\n"
            "class AppOutput(Output):\n"
            "    rows: int = 0\n"
            "class MyApp(App):\n"
            "    async def run(self, input: Thing) -> AppOutput:\n"
            "        return AppOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    assert [f.rule_id for f in findings if f.rule_id in ("P013", "P014")] == []


def test_p013_still_fires_when_another_file_rebinds_the_external_base_to_the_class(
    tmp_path: Path,
) -> None:
    """``Thing = Foo`` elsewhere must not turn ``class Foo(Thing)`` unresolvable."""
    files = {
        "contracts.py": (
            "from thirdparty import Thing\nclass Foo(Thing):\n    x: str = ''\n"
        ),
        "rebind.py": "from contracts import Foo\nThing = Foo\n",
        "connector.py": (
            _APP_IMPORTS + "from application_sdk.contracts import Output\n"
            "from contracts import Foo\n"
            "class AppOutput(Output):\n"
            "    rows: int = 0\n"
            "class MyApp(App):\n"
            "    async def run(self, input: Foo) -> AppOutput:\n"
            "        return AppOutput()\n"
        ),
    }
    findings = [
        f
        for f in scan_files(scan_all, tmp_path, files)
        if f.rule_id in ("P013", "P014")
    ]
    assert [f.rule_id for f in findings] == ["P013"]
    assert "'Foo'" in findings[0].message


@pytest.mark.parametrize("reverse_order", [False, True])
@pytest.mark.parametrize(
    "files",
    [
        pytest.param(
            {
                "contracts.py": (
                    "from generated import AppInputContract as _G\n"
                    "class AppInputContract(_G):\n"
                    "    x: str = ''\n"
                    "DomainInput = AppInputContract\n"
                ),
                "generated.py": (
                    "from pydantic import BaseModel\n"
                    "class AppInputContract(BaseModel):\n"
                    "    a: str = ''\n"
                ),
            },
            id="plain-basemodel-generated-base",
        ),
        pytest.param(
            {
                "contracts.py": (
                    "import plain\n"
                    "class Thing(plain.Thing):\n"
                    "    x: str = ''\n"
                    "DomainInput = Thing\n"
                ),
                "plain.py": (
                    "from pydantic import BaseModel\n"
                    "class Thing(BaseModel):\n"
                    "    a: str = ''\n"
                ),
            },
            id="attribute-base",
        ),
    ],
)
def test_p013_fires_on_alias_over_a_same_named_non_contract_base(
    tmp_path: Path, files: dict[str, str], reverse_order: bool
) -> None:
    """The type never reaches Input, so P013 fires in both scan orders."""
    if reverse_order:
        files = dict(reversed(files.items()))
    files = {
        **files,
        "connector.py": (
            _APP_IMPORTS + "from application_sdk.contracts import Output\n"
            "from contracts import DomainInput\n"
            "class AppOutput(Output):\n"
            "    rows: int = 0\n"
            "class MyApp(App):\n"
            "    async def run(self, input: DomainInput) -> AppOutput:\n"
            "        return AppOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    assert [f.rule_id for f in findings if f.rule_id in ("P013", "P014")] == ["P013"]


_NO_SDK_CONTRACTS_APP = (
    "from application_sdk.app import App, entrypoint, task\n"
    "from x import Output\n"
    "class O(Output):\n"
    "    pass\n"
)


@pytest.mark.parametrize("reverse_order", [False, True])
@pytest.mark.parametrize(
    ("files", "expected"),
    [
        pytest.param(
            {
                "app/__init__.py": "",
                "app/generated.py": (
                    "from x import Input\nclass C(Input):\n    a: str = ''\n"
                ),
                "app/contracts.py": (
                    "from .generated import C as _C\n"
                    "class C(_C):\n"
                    "    b: str = ''\n"
                    "Domain = C\n"
                ),
            },
            [],
            id="relative-import-of-same-named-input",
        ),
        pytest.param(
            {
                "app/__init__.py": "",
                "gen.py": "from x import Input\nclass C(Input):\n    pass\n",
                "app/contracts.py": (
                    "import gen\nclass C(gen.C):\n    pass\nDomain = C\n"
                ),
            },
            [],
            id="attribute-base-of-same-named-input",
        ),
    ],
)
def test_p013_same_named_base_resolves_by_import_provenance(
    tmp_path: Path,
    files: dict[str, str],
    expected: list[str],
    reverse_order: bool,
) -> None:
    """A same-named base resolves through the class in the module it is imported
    from, never through a same-named class elsewhere."""
    if reverse_order:
        files = dict(reversed(files.items()))
    files = {
        **files,
        "app/connector.py": (
            _NO_SDK_CONTRACTS_APP + "from app.contracts import Domain\n"
            "class MyApp(App):\n"
            "    async def run(self, input: Domain) -> O:\n"
            "        return O()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    assert [f.rule_id for f in findings if f.rule_id in ("P013", "P014")] == expected


def test_p013_unrelated_same_named_input_elsewhere_still_fires(
    tmp_path: Path,
) -> None:
    """A third-party same-named base is not resolved through an in-repo class of
    that name in another module."""
    files = {
        "app/__init__.py": "",
        "app/contracts.py": (
            "from thirdparty import C as _C\nclass C(_C):\n    pass\nDomain = C\n"
        ),
        "app/other.py": "from x import Input\nclass C(Input):\n    pass\n",
        "app/connector.py": (
            _NO_SDK_CONTRACTS_APP + "from app.contracts import Domain\n"
            "class MyApp(App):\n"
            "    async def run(self, input: Domain) -> O:\n"
            "        return O()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    assert [f.rule_id for f in findings if f.rule_id in ("P013", "P014")] == ["P013"]


_PLAIN_X = "from pydantic import BaseModel\nclass X(BaseModel):\n    pass\n"
_INPUT_X = "from x import Input\nclass X(Input):\n    pass\n"


@pytest.mark.parametrize(
    "files",
    [
        pytest.param(
            {
                "app/w.py": (
                    "from app.gen import X as _G\nclass X(_G):\n    pass\nDomain = X\n"
                ),
                "tests/app/gen.py": _INPUT_X,
            },
            id="same-path-suffix-elsewhere",
        ),
        pytest.param(
            {
                "app/w.py": (
                    "from app.gen import X as _G\nclass X(_G):\n    pass\nDomain = X\n"
                ),
                "app/gen.py": (
                    "def _f():\n"
                    "    from x import Input\n"
                    "    class X(Input):\n"
                    "        pass\n"
                ),
            },
            id="function-local-same-named-class",
        ),
        pytest.param(
            {
                "app/w.py": (
                    "from app.gen import X as _G\nclass X(_G):\n    pass\nDomain = X\n"
                ),
                "app/gen.py": _PLAIN_X,
                "src/app/gen.py": _INPUT_X,
            },
            id="ambiguous-module",
        ),
        pytest.param(
            {
                "app/w.py": (
                    "from app.gen import X as _G\n"
                    "class X(_G):\n"
                    "    pass\n"
                    "from app.other import X as _G\n"
                    "Domain = X\n"
                ),
                "app/gen.py": _PLAIN_X,
                "app/other.py": _INPUT_X,
            },
            id="base-name-rebound-after-the-class",
        ),
        pytest.param(
            {
                "app/y/w.py": (
                    "from ....gen import X as _G\nclass X(_G):\n    pass\nDomain = X\n"
                ),
                "app/y/gen.py": _PLAIN_X,
                "app/gen.py": _INPUT_X,
            },
            id="relative-import-above-the-scan-root",
        ),
        pytest.param(
            {
                "app/w.py": (
                    "from app.gen import X as _G\nclass X(_G):\n    pass\nDomain = X\n"
                ),
                "app/gen.py": _INPUT_X + "class Plain:\n    pass\nX = Plain\n",
            },
            id="candidate-module-rebinds-the-name",
        ),
        pytest.param(
            {
                "app/w.py": (
                    "from app.gen import X as Base\n"
                    "from app.helpers import *\n"
                    "class X(Base):\n"
                    "    pass\n"
                    "Domain = X\n"
                ),
                "app/gen.py": _INPUT_X,
                "app/helpers.py": "class Base:\n    pass\n",
            },
            id="star-import-rebinds-the-base",
        ),
        pytest.param(
            {
                "app/w.py": (
                    "import app.gen as g\n"
                    "g = None\n"
                    "class X(g.X):\n"
                    "    pass\n"
                    "Domain = X\n"
                ),
                "app/gen.py": _INPUT_X,
            },
            id="module-binding-rebound",
        ),
        pytest.param(
            {
                "app/w.py": (
                    "from ..gen import X as _G\nclass X(_G):\n    pass\nDomain = X\n"
                ),
                "gen.py": _INPUT_X,
            },
            id="relative-import-beyond-top-level-package",
        ),
        pytest.param(
            {
                "src/app/w.py": (
                    "from ..m import X as _G\nclass X(_G):\n    pass\nDomain = X\n"
                ),
                "src/m.py": _INPUT_X,
            },
            id="relative-import-into-src-dir",
        ),
    ],
)
def test_p013_same_named_base_never_resolves_through_another_module(
    tmp_path: Path, files: dict[str, str]
) -> None:
    """Only the one top-level class in the exact module the base is bound to
    once counts; anything else keeps main's finding."""
    first = next(iter(files))
    package = first.rsplit("/", 1)[0].replace("/", ".")
    files = {
        **files,
        "app/connector.py": (
            _NO_SDK_CONTRACTS_APP + f"from {package}.w import Domain\n"
            "class MyApp(App):\n"
            "    async def run(self, input: Domain) -> O:\n"
            "        return O()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    assert [f.rule_id for f in findings if f.rule_id in ("P013", "P014")] == ["P013"]


@pytest.mark.parametrize("reverse_order", [False, True])
@pytest.mark.parametrize(
    ("files", "module"),
    [
        pytest.param(
            {
                "app/__init__.py": "",
                "app/y/__init__.py": "",
                "app/y/w.py": (
                    "from ..gen import X as _G\nclass X(_G):\n    pass\nDomain = X\n"
                ),
                "app/gen.py": _INPUT_X,
            },
            "app.y.w",
            id="level-2-relative-import",
        ),
        pytest.param(
            {
                "app/w.py": (
                    "from app.gen import X as _G\nclass X(_G):\n    pass\nDomain = X\n"
                ),
                "app/gen/__init__.py": _INPUT_X,
            },
            "app.w",
            id="package-init-module",
        ),
        pytest.param(
            {
                "src/app/w.py": (
                    "from app.gen import X as _G\nclass X(_G):\n    pass\nDomain = X\n"
                ),
                "src/app/gen.py": _INPUT_X,
            },
            "app.w",
            id="src-layout",
        ),
    ],
)
def test_p013_same_named_base_resolves_across_module_layouts(
    tmp_path: Path, files: dict[str, str], module: str, reverse_order: bool
) -> None:
    """The same-named base resolves for relative, package and src layouts."""
    if reverse_order:
        files = dict(reversed(files.items()))
    files = {
        **files,
        "connector.py": (
            _NO_SDK_CONTRACTS_APP + f"from {module} import Domain\n"
            "class MyApp(App):\n"
            "    async def run(self, input: Domain) -> O:\n"
            "        return O()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    assert [f.rule_id for f in findings if f.rule_id in ("P013", "P014")] == []


def _subclass_entrypoint(files: dict[str, str], reverse_order: bool) -> dict[str, str]:
    """*files* plus an entrypoint typed as ``app.w.Sub``, a subclass of ``app.w.X``."""
    if reverse_order:
        files = dict(reversed(files.items()))
    return files | {
        "app/connector.py": (
            _NO_SDK_CONTRACTS_APP + "from app.w import Sub\n"
            "class MyApp(App):\n"
            "    async def run(self, input: Sub) -> O:\n"
            "        return O()\n"
        ),
    }


_WRAPPER_SUB = "class X(_G):\n    pass\nclass Sub(X):\n    pass\n"


@pytest.mark.parametrize("reverse_order", [False, True])
@pytest.mark.parametrize(
    ("w", "expected"),
    [
        pytest.param(
            "from app.gen import X as _G\ndef _reset():\n    _G = None\n"
            + _WRAPPER_SUB,
            [],
            id="function-local-store",
        ),
        pytest.param(
            "from app.gen import X as _G\nclass Holder:\n    _G = None\n"
            + _WRAPPER_SUB,
            [],
            id="class-body-store",
        ),
        pytest.param(
            "from app.gen import X as _G\nf = lambda _G: _G\n" + _WRAPPER_SUB,
            [],
            id="lambda-parameter",
        ),
    ],
)
def test_p013_nested_scope_store_keeps_base_provenance(
    tmp_path: Path, w: str, expected: list[str], reverse_order: bool
) -> None:
    """Only module-scope bindings make a base import ambiguous; a store in a
    nested scope does not."""
    files = _subclass_entrypoint({"app/w.py": w, "app/gen.py": _INPUT_X}, reverse_order)
    findings = scan_files(scan_all, tmp_path, files)
    assert [f.rule_id for f in findings if f.rule_id in ("P013", "P014")] == expected


def test_p013_global_store_in_nested_scope_rebinds_the_base(
    tmp_path: Path,
) -> None:
    """A ``global`` store rebinds the module name, so the base has no provenance.

    Forward order only: with ``gen.py`` scanned first, the first-wins registry
    resolves ``Sub`` through ``gen.X`` before provenance is consulted.
    """
    w = (
        "from app.gen import X as _G\n"
        "def _reset():\n"
        "    global _G\n"
        "    _G = None\n" + _WRAPPER_SUB
    )
    files = _subclass_entrypoint({"app/w.py": w, "app/gen.py": _INPUT_X}, False)
    findings = scan_files(scan_all, tmp_path, files)
    assert [f.rule_id for f in findings if f.rule_id in ("P013", "P014")] == ["P013"]


_W_OVER_GEN = "from app.gen import X as _G\n" + _WRAPPER_SUB


@pytest.mark.parametrize("reverse_order", [False, True])
@pytest.mark.parametrize(
    ("files", "expected"),
    [
        pytest.param(
            {
                "app/earlier.py": "from x import Input\nclass Base(Input):\n    pass\n",
                "app/w.py": _W_OVER_GEN,
                "app/gen.py": "from app.base_mod import Base\nclass X(Base):\n    pass\n",
                "app/base_mod.py": "class Base:\n    pass\n",
            },
            ["P013"],
            id="unrelated-same-named-contract-elsewhere",
        ),
        pytest.param(
            {
                "app/earlier.py": "class Base:\n    pass\n",
                "app/w.py": _W_OVER_GEN,
                "app/gen.py": "from app.base_mod import Base\nclass X(Base):\n    pass\n",
                "app/base_mod.py": "from x import Input\nclass Base(Input):\n    pass\n",
            },
            [],
            id="imported-contract-shadowed-elsewhere",
        ),
        pytest.param(
            {
                "app/earlier.py": "class Base:\n    pass\n",
                "app/w.py": _W_OVER_GEN,
                "app/gen.py": (
                    "from x import Input\n"
                    "class Base(Input):\n"
                    "    pass\n"
                    "class X(Base):\n"
                    "    pass\n"
                ),
            },
            [],
            id="same-file-contract-shadowed-elsewhere",
        ),
    ],
)
def test_p013_same_named_walk_follows_provenance_below_the_base(
    tmp_path: Path, files: dict[str, str], expected: list[str], reverse_order: bool
) -> None:
    """Below the selected same-named base, each parent resolves to the class its
    import names, never to the first-wins record of that bare name."""
    findings = scan_files(
        scan_all, tmp_path, _subclass_entrypoint(files, reverse_order)
    )
    assert [f.rule_id for f in findings if f.rule_id in ("P013", "P014")] == expected


@pytest.mark.parametrize("reverse_order", [False, True])
def test_p014_same_named_walk_does_not_poison_the_shared_cache(
    tmp_path: Path, reverse_order: bool
) -> None:
    """The walk into the same-named base must not cache a cycle-cut result for a
    class a later boundary looks up."""
    files = {
        "d.py": "from x import Input\nclass A(Input):\n    pass\n",
        "c.py": "from d import A\nclass X(A):\n    pass\n",
        "b.py": "from c import X\nclass A(X):\n    pass\n",
        "mix.py": "from x import Input\nclass Mixin(Input):\n    pass\n",
        "a.py": (
            "from b import A as _A\n"
            "from mix import Mixin\n"
            "class A(_A, Mixin):\n"
            "    pass\n"
        ),
    }
    if reverse_order:
        files = dict(reversed(files.items()))
    files = {
        **files,
        "connector.py": (
            _NO_SDK_CONTRACTS_APP + "from a import A\n"
            "from c import X\n"
            "class MyApp(App):\n"
            "    async def run(self, input: A) -> O:\n"
            "        return O()\n"
            "    @task\n"
            "    async def f(self, input: X) -> O:\n"
            "        return O()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    assert [f.rule_id for f in findings if f.rule_id in ("P013", "P014")] == []


def test_p013_still_fires_on_a_resolvable_unrelated_base(tmp_path: Path) -> None:
    """The self-name escape hatch must not leak: an ordinary resolvable class
    that does not reach Input is still a violation."""
    files = {
        "contracts.py": _TYPED_CONTRACTS,
        "connector.py": (
            _APP_IMPORTS + "from contracts import FetchOutput\n"
            "from pydantic import BaseModel\n"
            "class NotAContract(BaseModel):\n"
            "    x: int = 0\n"
            "class MyApp(App):\n"
            "    @entrypoint\n"
            "    async def run_it(self, input: NotAContract) -> FetchOutput:\n"
            "        return FetchOutput()\n"
        ),
    }
    findings = scan_files(scan_all, tmp_path, files)
    assert [f.rule_id for f in findings if f.rule_id == "P013"] == ["P013"]


# ── P001: the inverse — an Any field with no opt-out cannot be imported ───────


def test_p001_fires_when_an_any_field_has_no_optout(tmp_path: Path) -> None:
    """The exact shape a well-meaning remediation produces.

    Drop the opt-out, wrap the Any in MaxItems: the old rule went silent, B005
    stayed silent because the canonical type is unchanged, and the app stopped
    importing. Nine apps were broken this way.
    """
    src = (
        "from typing import Annotated, Any\n"
        "class MyInput(Input):\n"
        "    credentials: Annotated[dict[str, Any], MaxItems(50)] = {}\n"
    )
    findings = [f for f in _scan_one(tmp_path, src) if f.rule_id == "P001"]
    assert len(findings) == 1
    assert "PayloadSafetyError" in findings[0].message
    assert "MaxItems does not help" in findings[0].message


def test_p001_fires_on_a_bare_any_field_with_no_optout(tmp_path: Path) -> None:
    src = "from typing import Any\nclass MyOutput(Output):\n    payload: Any = None\n"
    assert [f.rule_id for f in _scan_one(tmp_path, src) if f.rule_id == "P001"] == [
        "P001"
    ]


def test_p001_silent_on_a_properly_bounded_contract(tmp_path: Path) -> None:
    """No Any anywhere, no opt-out — the compliant shape must stay quiet."""
    src = (
        "from typing import Annotated\n"
        "class MyInput(Input):\n"
        "    include_filter: Annotated[dict[str, list[str]], MaxItems(100)] = {}\n"
        "    name: str = ''\n"
    )
    assert [f.rule_id for f in _scan_one(tmp_path, src) if f.rule_id == "P001"] == []


def test_p001_reports_the_optout_once_not_twice(tmp_path: Path) -> None:
    """A class WITH the opt-out and an Any field is the normal, sanctioned
    escape hatch — it gets the opt-out finding only, never both."""
    src = (
        "from typing import Any\n"
        "class MyInput(Input, allow_unbounded_fields=True):\n"
        "    payload: dict[str, Any] = {}\n"
    )
    findings = [f for f in _scan_one(tmp_path, src) if f.rule_id == "P001"]
    assert len(findings) == 1
    assert "opts out of payload-safety" in findings[0].message


def test_p001_ignores_an_any_field_on_a_non_contract_class(tmp_path: Path) -> None:
    """Payload safety only governs Input/Output subclasses."""
    src = "from typing import Any\nclass Helper:\n    cache: dict[str, Any] = {}\n"
    assert [f.rule_id for f in _scan_one(tmp_path, src) if f.rule_id == "P001"] == []


def test_p001_ignores_private_any_fields(tmp_path: Path) -> None:
    """Underscore-prefixed class attrs are not contract fields."""
    src = (
        "from typing import Any, ClassVar\n"
        "class MyInput(Input):\n"
        "    _config_hash_exclude: ClassVar[Any] = None\n"
        "    name: str = ''\n"
    )
    assert [f.rule_id for f in _scan_one(tmp_path, src) if f.rule_id == "P001"] == []


def test_p001_ignores_public_classvar_any(tmp_path: Path) -> None:
    """Runtime skips ClassVar regardless of the field name — not a payload field."""
    src = (
        "from typing import Any, ClassVar\n"
        "class MyInput(Input):\n"
        "    schema_marker: ClassVar[Any] = None\n"
        "    name: str = ''\n"
    )
    assert [f.rule_id for f in _scan_one(tmp_path, src) if f.rule_id == "P001"] == []


def test_p001_fires_on_falsy_optout_with_any_field(tmp_path: Path) -> None:
    """A falsy keyword is an opt-back-in: runtime still validates and raises."""
    src = (
        "from typing import Any\n"
        "class MyInput(Input, allow_unbounded_fields=False):\n"
        "    payload: dict[str, Any] = {}\n"
    )
    findings = [f for f in _scan_one(tmp_path, src) if f.rule_id == "P001"]
    assert len(findings) == 1
    assert "PayloadSafetyError" in findings[0].message


def test_p001_fires_on_none_optout_with_any_field(tmp_path: Path) -> None:
    src = (
        "from typing import Any\n"
        "class MyInput(Input, allow_unbounded_fields=None):\n"
        "    payload: Any = None\n"
    )
    findings = [f for f in _scan_one(tmp_path, src) if f.rule_id == "P001"]
    assert len(findings) == 1
    assert "does NOT set" in findings[0].message


# ── P059 JsonEncodedContractField ─────────────────────────────────────────────


_P059_CONTRACTS = (
    "from typing import Annotated\n"
    "from application_sdk.contracts import Input, Output, MaxItems\n"
    "class DiscoverOutput(Output):\n"
    "    descriptors_json: Annotated[list[str], MaxItems(100)] = []\n"
    "    names: Annotated[list[str], MaxItems(100)] = []\n"
    "class ExtractInput(Input):\n"
    "    credentials_json: str = '{}'\n"
    "    note: str = ''\n"
)


def _p059(findings: list) -> list:
    return [f for f in findings if f.rule_id == "P059"]


def test_p059_fires_on_list_of_json_strings_across_files(tmp_path: Path) -> None:
    files = {
        "app/contracts.py": _P059_CONTRACTS,
        "app/extractor.py": (
            "import json\n"
            "def discover(all_descriptors):\n"
            "    return DiscoverOutput(\n"
            "        descriptors_json=[json.dumps(d) for d in all_descriptors]\n"
            "    )\n"
            "def extract(result: DiscoverOutput):\n"
            "    return [json.loads(s) for s in result.descriptors_json]\n"
        ),
    }
    hits = _p059(scan_files(scan_all, tmp_path, files))
    assert [(f.file, f.line) for f in hits] == [("app/contracts.py", 4)]
    assert "descriptors_json" in hits[0].message
    assert "app/extractor.py" in hits[0].message


def test_p059_fires_on_str_field_decoded(tmp_path: Path) -> None:
    files = {
        "app/contracts.py": _P059_CONTRACTS,
        "app/extractor.py": (
            "import json\n"
            "def extract(input: ExtractInput):\n"
            "    return json.loads(input.credentials_json)\n"
        ),
    }
    hits = _p059(scan_files(scan_all, tmp_path, files))
    assert [f.line for f in hits] == [7]


@pytest.mark.parametrize(
    "code",
    [
        "from json import dumps\nx = ExtractInput(credentials_json=dumps({}))\n",
        "import orjson\nx = ExtractInput(credentials_json=orjson.dumps({}).decode())\n",
        "def f(m):\n    return ExtractInput(credentials_json=m.model_dump_json())\n",
        "def f(i: ExtractInput, M):\n    return M.model_validate_json(i.credentials_json)\n",
        "import json\ndef f(i: ExtractInput):\n    i.credentials_json = json.dumps({})\n",
        # msgspec, through every binding form an app can import it with.
        "import msgspec\nx = ExtractInput(credentials_json=msgspec.json.encode({}).decode())\n",
        "import msgspec as ms\nx = ExtractInput(credentials_json=ms.json.encode({}).decode())\n",
        "from msgspec import json as j\nx = ExtractInput(credentials_json=j.encode({}).decode())\n",
        "import msgspec.json as mj\nx = ExtractInput(credentials_json=mj.encode({}).decode())\n",
        "from msgspec.json import encode as enc\nx = ExtractInput(credentials_json=enc({}).decode())\n",
        "import msgspec as ms\ndef f(i: ExtractInput):\n    return ms.json.decode(i.credentials_json)\n",
        "from msgspec.json import decode\ndef f(i: ExtractInput):\n    return decode(i.credentials_json)\n",
    ],
)
def test_p059_evidence_forms(tmp_path: Path, code: str) -> None:
    files = {"app/contracts.py": _P059_CONTRACTS, "app/x.py": code}
    assert [f.line for f in _p059(scan_files(scan_all, tmp_path, files))] == [7]


@pytest.mark.parametrize(
    "code",
    [
        # decode with a fallback, or through getattr
        "import json\ndef f(i: ExtractInput):\n    return json.loads(i.credentials_json or '{}')\n",
        "import json\ndef f(i: ExtractInput):\n    return json.loads(getattr(i, 'credentials_json', '{}'))\n",
        # annotated attribute assignment
        "import json\ndef f(i: ExtractInput):\n    i.credentials_json: str = json.dumps({})\n",
        # receiver typed by wrapper, string annotation, or keyword-only param
        "import json\ndef f(i: ExtractInput | None):\n    return json.loads(i.credentials_json)\n",
        "import json\ndef f(i: 'ExtractInput'):\n    return json.loads(i.credentials_json)\n",
        "import json\ndef f(*, i: ExtractInput):\n    return json.loads(i.credentials_json)\n",
        # receiver bound to a constructed or validated contract
        "import json\ndef f(d):\n    x = ExtractInput.model_validate(d)\n    return json.loads(x.credentials_json)\n",
        "import json\ndef f():\n    x = ExtractInput()\n    return json.loads(x.credentials_json)\n",
        "import json\ndef f(load):\n    x: ExtractInput = load()\n    return json.loads(x.credentials_json)\n",
        # every binding agrees on the contract
        "import json\ndef f(d):\n    x = ExtractInput()\n    x = ExtractInput.model_validate(d)\n    return json.loads(x.credentials_json)\n",
        "import json\ndef f():\n    x = y = ExtractInput()\n    return json.loads(y.credentials_json)\n",
        # outer binding seen from a nested function
        "import json\ndef f(i: ExtractInput):\n    def g():\n        return json.loads(i.credentials_json)\n    return g\n",
    ],
)
def test_p059_receiver_and_value_forms(tmp_path: Path, code: str) -> None:
    files = {"app/contracts.py": _P059_CONTRACTS, "app/x.py": code}
    assert [f.line for f in _p059(scan_files(scan_all, tmp_path, files))] == [7]


@pytest.mark.parametrize(
    "code",
    [
        # receiver of unknown type
        "import json\ndef f(i):\n    return json.loads(i.credentials_json)\n",
        # receiver typed as something other than a contract
        "import json\ndef f(r: Response):\n    return json.loads(r.credentials_json)\n",
        "import json\ndef f(r: Response):\n    r.credentials_json = json.dumps({})\n",
        # a nested function re-binds the name to a non-contract
        "import json\ndef f(i: ExtractInput):\n    def g(i: Response):\n        return json.loads(i.credentials_json)\n    return g\n",
        # self of a class that is not a contract
        "import json\nclass Client:\n    credentials_json: str = ''\n    def creds(self):\n        return json.loads(self.credentials_json)\n",
        # getattr with a computed name
        "import json\ndef f(i: ExtractInput, n):\n    return json.loads(getattr(i, n))\n",
        # a contract-typed name re-bound to something else anywhere in the scope
        "import json\ndef f(r):\n    x = ExtractInput()\n    x = r\n    return json.loads(x.credentials_json)\n",
        "import json\ndef f(i: ExtractInput, r):\n    i = r\n    return json.loads(i.credentials_json)\n",
        "import json\ndef f(rows):\n    x = ExtractInput()\n    for x in rows:\n        json.loads(x.credentials_json)\n",
        "import json\ndef f(i: ExtractInput):\n    with open('p') as i:\n        return json.loads(i.credentials_json)\n",
        "import json\ndef f(i: ExtractInput, pairs):\n    i, _ = pairs\n    return json.loads(i.credentials_json)\n",
        "import json\ndef f(i: ExtractInput, r):\n    if (i := r):\n        return json.loads(i.credentials_json)\n",
        "import json\nx = ExtractInput()\nx = load()\ndef f():\n    return json.loads(x.credentials_json)\n",
    ],
)
def test_p059_silent_on_untyped_or_foreign_receiver(tmp_path: Path, code: str) -> None:
    files = {"app/contracts.py": _P059_CONTRACTS, "app/x.py": code}
    assert _p059(scan_files(scan_all, tmp_path, files)) == []


def test_p059_self_in_contract_method(tmp_path: Path) -> None:
    files = {
        "app/contracts.py": (
            "import json\n"
            "from application_sdk.contracts import Input\n"
            "class I(Input):\n"
            "    blob: str = ''\n"
            "    def decoded(self) -> dict:\n"
            "        return json.loads(self.blob) if self.blob else {}\n"
        ),
    }
    assert [f.line for f in _p059(scan_files(scan_all, tmp_path, files))] == [4]


def test_p059_field_validator_that_dumps(tmp_path: Path) -> None:
    files = {
        "app/contracts.py": (
            "import json\n"
            "from pydantic import field_validator\n"
            "from application_sdk.contracts import Input\n"
            "class I(Input):\n"
            "    blob: str = ''\n"
            "    other: str = ''\n"
            "    plain: str = ''\n"
            "    @field_validator('blob', 'other', mode='before')\n"
            "    @classmethod\n"
            "    def _ser(cls, v):\n"
            "        if isinstance(v, dict):\n"
            "            return json.dumps(v)\n"
            "        return v\n"
        ),
    }
    hits = _p059(scan_files(scan_all, tmp_path, files))
    assert [f.line for f in hits] == [5, 6]
    assert "encoded as JSON at app/contracts.py:12" in hits[0].message


def test_p059_attributes_evidence_to_the_receivers_class(tmp_path: Path) -> None:
    """A field name shared by two contracts is flagged only where it is decoded."""
    files = {
        "app/contracts.py": (
            "from application_sdk.contracts import Input\n"
            "class A(Input):\n"
            "    blob: str = ''\n"
            "class B(Input):\n"
            "    blob: str = ''\n"
        ),
        "app/x.py": "import json\ndef f(b: B):\n    return json.loads(b.blob)\n",
    }
    assert [f.line for f in _p059(scan_files(scan_all, tmp_path, files))] == [5]


def test_p059_receiver_typed_as_subclass_flags_base_field(tmp_path: Path) -> None:
    files = {
        "app/contracts.py": (
            "from application_sdk.contracts import Input\n"
            "class Base(Input):\n"
            "    blob: str = ''\n"
            "class Child(Base):\n"
            "    note: str = ''\n"
        ),
        "app/x.py": "import json\ndef f(c: Child):\n    return json.loads(c.blob)\n",
    }
    assert [f.line for f in _p059(scan_files(scan_all, tmp_path, files))] == [3]


def test_p059_map_loads_over_list_field(tmp_path: Path) -> None:
    files = {
        "app/contracts.py": _P059_CONTRACTS,
        "app/x.py": "import json\ndef f(r: DiscoverOutput):\n    return list(map(json.loads, r.descriptors_json))\n",
    }
    assert [f.line for f in _p059(scan_files(scan_all, tmp_path, files))] == [4]


def test_p059_silent_on_plain_text_fields(tmp_path: Path) -> None:
    files = {
        "app/contracts.py": _P059_CONTRACTS,
        "app/x.py": (
            "import json\n"
            "def f(i: ExtractInput, out: DiscoverOutput):\n"
            "    ids = [n for n in out.names if n]\n"
            "    blob = json.dumps({'note': i.note})\n"
            "    return json.loads(blob)\n"
        ),
    }
    assert _p059(scan_files(scan_all, tmp_path, files)) == []


def test_p059_silent_on_non_text_field(tmp_path: Path) -> None:
    files = {
        "app/contracts.py": (
            "from application_sdk.contracts import Input\n"
            "class I(Input):\n"
            "    payload: dict[str, str] = {}\n"
        ),
        "app/x.py": "import json\nx = I(payload=json.dumps({}))\n",
    }
    assert _p059(scan_files(scan_all, tmp_path, files)) == []


def test_p059_silent_on_non_contract_class(tmp_path: Path) -> None:
    files = {
        "app/models.py": "class Row:\n    blob: str = ''\n",
        "app/x.py": "import json\ndef f(r):\n    return json.loads(r.blob)\n",
    }
    assert _p059(scan_files(scan_all, tmp_path, files)) == []


def test_p059_suppressed_with_reason(tmp_path: Path) -> None:
    files = {
        "app/contracts.py": _P059_CONTRACTS.replace(
            "    credentials_json: str = '{}'\n",
            "    credentials_json: str = '{}'  # conformance: ignore[P059] vendor API takes JSON text\n",
        ),
        "app/x.py": "import json\ndef f(i: ExtractInput):\n    return json.loads(i.credentials_json)\n",
    }
    hits = _p059(scan_files(scan_all, tmp_path, files))
    assert hits and all(f.suppressed for f in hits)


def test_p059_silent_on_same_named_keyword_of_other_call(tmp_path: Path) -> None:
    files = {
        "app/contracts.py": (
            "from application_sdk.contracts import Input\n"
            "class I(Input):\n"
            "    data: str = ''\n"
        ),
        "app/x.py": (
            "import json, requests\n"
            "def f(x):\n"
            "    return requests.post('u', data=json.dumps(x))\n"
        ),
    }
    assert _p059(scan_files(scan_all, tmp_path, files)) == []


def test_p059_aliased_json_module(tmp_path: Path) -> None:
    files = {
        "app/contracts.py": _P059_CONTRACTS,
        "app/x.py": "import json as j\ndef f(i: ExtractInput):\n    return j.loads(i.credentials_json)\n",
    }
    assert [f.line for f in _p059(scan_files(scan_all, tmp_path, files))] == [7]


@pytest.mark.parametrize(
    "annotation",
    [
        "Optional[str]",
        "str | None",
        "Annotated[str, Field(max_length=10)]",
        "set[str]",
        "Annotated[list[str], MaxItems(10)] | None",
        "Optional[Annotated[list[str], MaxItems(10)]]",
    ],
)
def test_p059_text_field_forms(tmp_path: Path, annotation: str) -> None:
    files = {
        "app/contracts.py": (
            "from typing import Annotated, Optional\n"
            "from pydantic import Field\n"
            "from application_sdk.contracts import Input, MaxItems\n"
            "class I(Input):\n"
            f"    blob: {annotation} = None\n"
        ),
        "app/x.py": "import json\ndef f(i: I):\n    return json.loads(i.blob)\n",
    }
    assert [f.line for f in _p059(scan_files(scan_all, tmp_path, files))] == [5]


def _p015_on(annotation: str) -> list[str]:
    src = (
        "from typing import Annotated, Any, Literal, Optional\n"
        "from application_sdk.contracts import Input, MaxItems\n"
        "class I(Input):\n"
        f"    f: {annotation} = None\n"
    )
    return [f.rule_id for f in scan_text(src, "x.py") if f.rule_id == "P015"]


@pytest.mark.parametrize(
    "annotation",
    [
        "list[str | None]",
        "list[Optional[str]]",
        "list[Literal['a', 'b']]",
        "Annotated[list[Literal['a']], MaxItems(5)] | None",
    ],
)
def test_p015_exempts_optional_and_literal_scalar_items(annotation: str) -> None:
    assert _p015_on(annotation) == []


@pytest.mark.parametrize(
    "annotation",
    ["dict[str, str | None]", "list[dict[str, str] | None]", "list[Any | None]"],
)
def test_p015_still_fires_on_keyed_or_any_items(annotation: str) -> None:
    assert _p015_on(annotation) == ["P015"]


# ── P068 SqlAppRunOverrideUnverified ─────────────────────────────────────────

_P068_LOCK = '[[package]]\nname = "atlan-application-sdk"\nversion = "3.59.0"\n'


def _p068(tmp_path: Path, files: dict[str, str], lock: str | None = _P068_LOCK) -> list:
    paths = []
    for name, src in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(src)
        paths.append(path)
    if lock is not None:
        (tmp_path / "uv.lock").write_text(lock)
    return [f for f in scan_all(paths, tmp_path) if f.rule_id == "P068"]


_SQL_IMPORT = "from application_sdk.templates import SqlApp\n"


def test_p068_fires_on_a_run_replacement_that_never_verifies(tmp_path: Path) -> None:
    src = _SQL_IMPORT + (
        "class Connector(SqlApp):\n"
        "    async def run(self, input):\n"
        "        out = await self.transform_tables(input)\n"
        "        return ExtractionOutput(transformed_data_prefix='p')\n"
    )
    [finding] = _p068(tmp_path, {"app/connector.py": src})
    assert finding.line == 3
    assert "Connector.run()" in finding.message
    assert "finalize_extraction" in finding.message


@pytest.mark.parametrize(
    "body",
    [
        "        return await super().run(input)\n",
        "        base = await super().run(input)\n        return base\n",
        "        return await SqlApp.run(self, input)\n",
        "        return await self.finalize_extraction(base, [out])\n",
        "        if input.x:\n            return await self.finalize_extraction(b)\n"
        "        return await super().run(input)\n",
    ],
)
def test_p068_silent_when_the_override_verifies(tmp_path: Path, body: str) -> None:
    src = (
        _SQL_IMPORT
        + "class Connector(SqlApp):\n    async def run(self, input):\n"
        + body
    )
    assert _p068(tmp_path, {"app/connector.py": src}) == []


def test_p068_follows_the_app_s_own_base_across_files(tmp_path: Path) -> None:
    files = {
        "app/base.py": _SQL_IMPORT + "class Base(SqlApp):\n    pass\n",
        "app/connector.py": (
            "from app.base import Base\n"
            "class Connector(Base):\n"
            "    async def run(self, input):\n"
            "        return None\n"
        ),
    }
    [finding] = _p068(tmp_path, files)
    assert finding.file == "app/connector.py"


def test_p068_accepts_the_intermediate_base_by_name(tmp_path: Path) -> None:
    files = {
        "app/base.py": _SQL_IMPORT + "class Base(SqlApp):\n    pass\n",
        "app/connector.py": (
            "from app.base import Base\n"
            "class Connector(Base):\n"
            "    async def run(self, input):\n"
            "        return await Base.run(self, input)\n"
        ),
    }
    assert _p068(tmp_path, files) == []


def test_p068_silent_on_a_class_that_is_not_the_sdk_sqlapp(tmp_path: Path) -> None:
    src = (
        "from elsewhere import SqlApp\n"
        "class Connector(SqlApp):\n"
        "    async def run(self, input):\n"
        "        return None\n"
        "class Plain(App):\n"
        "    async def run(self, input):\n"
        "        return None\n"
    )
    assert _p068(tmp_path, {"app/connector.py": src}) == []


def test_p068_silent_on_a_subclass_that_does_not_define_run(tmp_path: Path) -> None:
    src = _SQL_IMPORT + "class Connector(SqlApp):\n    fetch_table_sql = 'x'\n"
    assert _p068(tmp_path, {"app/connector.py": src}) == []


@pytest.mark.parametrize(
    "lock",
    [None, '[[package]]\nname = "atlan-application-sdk"\nversion = "3.33.1"\n'],
)
def test_p068_silent_below_the_sdk_that_ships_finalize_extraction(
    tmp_path: Path, lock: str | None
) -> None:
    src = _SQL_IMPORT + (
        "class Connector(SqlApp):\n    async def run(self, input):\n        return None\n"
    )
    assert _p068(tmp_path, {"app/connector.py": src}, lock=lock) == []


def test_p068_suppressed_by_directive(tmp_path: Path) -> None:
    src = _SQL_IMPORT + (
        "class Connector(SqlApp):\n"
        "    # conformance: ignore[P068] verifies via its own manifest check\n"
        "    async def run(self, input):\n"
        "        return None\n"
    )
    [finding] = _p068(tmp_path, {"app/connector.py": src})
    assert finding.suppressed is True


def test_p068_is_warn_tier() -> None:
    assert get_rule("P068").tier is EnforcementTier.WARN


@pytest.mark.parametrize(
    "body",
    [
        # Not awaited: builds a coroutine and verifies nothing.
        "        self.finalize_extraction(base, [out])\n        return base\n",
        "        super().run(input)\n        return None\n",
        # In a nested scope run() never calls.
        "        async def later():\n"
        "            return await self.finalize_extraction(base)\n"
        "        return None\n",
        "        class Helper:\n"
        "            async def run(self):\n"
        "                return await super().run()\n"
        "        return None\n",
        "        f = lambda: self.finalize_extraction(base)\n        return None\n",
        # Not the app's own finalize / run.
        "        return await other.finalize_extraction(base)\n",
        "        return await client.run(input)\n",
        "        return await SqlApp.run(other, input)\n",
    ],
)
def test_p068_fires_when_the_verification_is_inert(tmp_path: Path, body: str) -> None:
    src = (
        _SQL_IMPORT
        + "class Connector(SqlApp):\n    async def run(self, input):\n"
        + body
    )
    assert len(_p068(tmp_path, {"app/connector.py": src})) == 1


def test_p068_resolves_a_colliding_base_name_by_import(tmp_path: Path) -> None:
    """An unrelated ``Base`` scanned first must not hide the imported one."""
    files = {
        "app/aaa.py": "class Base:\n    pass\n",
        "app/base.py": _SQL_IMPORT + "class Base(SqlApp):\n    pass\n",
        "app/connector.py": (
            "from app.base import Base\n"
            "class Connector(Base):\n"
            "    async def run(self, input):\n"
            "        return None\n"
        ),
    }
    [finding] = _p068(tmp_path, files)
    assert finding.file == "app/connector.py"


def test_p068_does_not_follow_a_colliding_base_it_cannot_place(
    tmp_path: Path,
) -> None:
    """Two ``Base`` classes and no import naming one: a miss, not a guess."""
    files = {
        "app/aaa.py": "class Base:\n    pass\n",
        "app/base.py": _SQL_IMPORT + "class Base(SqlApp):\n    pass\n",
        "app/connector.py": (
            "class Connector(Base):\n"
            "    async def run(self, input):\n"
            "        return None\n"
        ),
    }
    assert _p068(tmp_path, files) == []
