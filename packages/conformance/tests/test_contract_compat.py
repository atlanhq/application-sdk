"""Meta-tests for B005 NonAdditiveContractChange and B006 StaleContractLedger.

Both rules are BLOCK from day 0.  These tests guard against:
- false negatives (a violation that should fire, but doesn't), and
- false positives (a safe change that incorrectly fires).

Test helpers
------------
``_scan`` writes a set of Python source files to a tmp directory, populates a
ledger with any provided entries, and calls ``scan_contract_compat`` directly.
``_scan_via_suite`` calls the full B-series ``scan_all`` to confirm the rules
integrate end-to-end.
"""

from __future__ import annotations

import ast
import typing
from pathlib import Path

import pytest

from conformance.suite.checks._entrypoint_contract_fields import (
    _canonical_type,
    recanonicalize,
)
from conformance.suite.checks.deprecation import _contract_compat as compat_mod
from conformance.suite.checks.deprecation._contract_compat import scan_contract_compat
from conformance.suite.checks.deprecation._ledger_schema import (
    ContractField,
    ContractLedger,
    regen_command,
    serialize,
)
from conformance.suite.rules import get_rule
from conformance.suite.schema.disposition import EnforcementTier, RuleScope
from tests._helpers import active_ids

# ── Helpers ───────────────────────────────────────────────────────────────────


def _make_ledger(*fields: ContractField) -> ContractLedger:
    return ContractLedger(version=1, fields=list(fields))


def _scan(
    tmp_path: Path,
    files: dict[str, str],
    ledger: ContractLedger | None = None,
    scope: RuleScope | None = None,
) -> list:
    """Write *files* to *tmp_path* and run scan_contract_compat."""
    paths: list[Path] = []
    for name, src in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src, encoding="utf-8")
        paths.append(p)
    if ledger is None:
        ledger = ContractLedger(version=1, fields=[])
    return scan_contract_compat(paths, tmp_path, ledger, scope)


# ── Rule metadata ─────────────────────────────────────────────────────────────


def test_b005_is_block_tier() -> None:
    rule = get_rule("B005")
    assert rule.tier is EnforcementTier.BLOCK


def test_b006_is_block_tier() -> None:
    rule = get_rule("B006")
    assert rule.tier is EnforcementTier.BLOCK


# ── B005: field removed ───────────────────────────────────────────────────────

_EP_WITH_RUN = """\
from application_sdk.app import App

class MyInput:
    name: str

class MyApp(App):
    async def run(self, input: MyInput) -> None:
        pass
"""

_EP_WITHOUT_FIELD = """\
from application_sdk.app import App

class MyInput:
    pass  # 'name' field removed

class MyApp(App):
    async def run(self, input: MyInput) -> None:
        pass
"""


def test_b005_field_removed_fires(tmp_path: Path) -> None:
    ledger = _make_ledger(ContractField("MyInput", "name", "str", "active"))
    findings = _scan(tmp_path, {"app.py": _EP_WITHOUT_FIELD}, ledger)
    assert "B005" in active_ids(findings)


def test_b005_field_still_present_silent(tmp_path: Path) -> None:
    ledger = _make_ledger(ContractField("MyInput", "name", "str", "active"))
    findings = _scan(tmp_path, {"app.py": _EP_WITH_RUN}, ledger)
    assert "B005" not in active_ids(findings)


# ── B005: type changed ────────────────────────────────────────────────────────

_EP_TYPE_INT = """\
from application_sdk.app import App

class MyInput:
    count: int

class MyApp(App):
    async def run(self, input: MyInput) -> None:
        pass
"""


def test_b005_type_changed_fires(tmp_path: Path) -> None:
    ledger = _make_ledger(ContractField("MyInput", "count", "str", "active"))
    findings = _scan(tmp_path, {"app.py": _EP_TYPE_INT}, ledger)
    b005 = [f for f in findings if f.rule_id == "B005"]
    assert b005, "expected B005 on type change"
    assert "type changed" in b005[0].message.lower()


def test_b005_same_type_silent(tmp_path: Path) -> None:
    ledger = _make_ledger(ContractField("MyInput", "count", "int", "active"))
    findings = _scan(tmp_path, {"app.py": _EP_TYPE_INT}, ledger)
    assert "B005" not in active_ids(findings)


# ── B005: Optional normalization prevents false positives ─────────────────────

_EP_OPTIONAL = """\
from application_sdk.app import App
from typing import Optional

class MyInput:
    name: Optional[str]

class MyApp(App):
    async def run(self, input: MyInput) -> None:
        pass
"""

_EP_UNION_NONE = """\
from application_sdk.app import App

class MyInput:
    name: str | None

class MyApp(App):
    async def run(self, input: MyInput) -> None:
        pass
"""


def test_b005_optional_and_union_none_equivalent(tmp_path: Path) -> None:
    """Optional[str] and str | None normalize to the same canonical type."""
    # Ledger recorded as Optional[str] normalizes to str | None
    ledger = _make_ledger(ContractField("MyInput", "name", "str | None", "active"))
    findings_opt = _scan(tmp_path / "opt", {"app.py": _EP_OPTIONAL}, ledger)
    findings_union = _scan(tmp_path / "union", {"app.py": _EP_UNION_NONE}, ledger)
    assert "B005" not in active_ids(findings_opt), (
        "Optional[str] should match str | None"
    )
    assert "B005" not in active_ids(findings_union), (
        "str | None should match str | None"
    )


# ── B005: canonical type normalization (typing aliases + Annotated + Union) ───

_EP_LIST_STR = """\
from application_sdk.app import App
from typing import List

class MyInput:
    items: List[str]

class MyApp(App):
    async def run(self, input: MyInput) -> None:
        pass
"""

_EP_LIST_STR_LOWER = """\
from application_sdk.app import App

class MyInput:
    items: list[str]

class MyApp(App):
    async def run(self, input: MyInput) -> None:
        pass
"""

_EP_DICT = """\
from application_sdk.app import App
from typing import Dict

class MyInput:
    mapping: Dict[str, int]

class MyApp(App):
    async def run(self, input: MyInput) -> None:
        pass
"""

_EP_ANNOTATED = """\
from application_sdk.app import App
from typing import Annotated

class MyInput:
    count: Annotated[int, "metadata"]

class MyApp(App):
    async def run(self, input: MyInput) -> None:
        pass
"""

_EP_UNION_THREE = """\
from application_sdk.app import App
from typing import Union

class MyInput:
    value: Union[str, int, None]

class MyApp(App):
    async def run(self, input: MyInput) -> None:
        pass
"""


def test_b005_list_capitalized_equivalent(tmp_path: Path) -> None:
    """List[str] and list[str] normalize to the same canonical type."""
    ledger = _make_ledger(ContractField("MyInput", "items", "list[str]", "active"))
    findings_cap = _scan(tmp_path / "cap", {"app.py": _EP_LIST_STR}, ledger)
    findings_low = _scan(tmp_path / "low", {"app.py": _EP_LIST_STR_LOWER}, ledger)
    assert "B005" not in active_ids(findings_cap), "List[str] should match list[str]"
    assert "B005" not in active_ids(findings_low), "list[str] should match list[str]"


def test_b005_dict_capitalized_equivalent(tmp_path: Path) -> None:
    """Dict[str, int] and dict[str, int] normalize to the same canonical type."""
    ledger = _make_ledger(
        ContractField("MyInput", "mapping", "dict[str, int]", "active")
    )
    findings = _scan(tmp_path, {"app.py": _EP_DICT}, ledger)
    assert "B005" not in active_ids(findings), (
        "Dict[str, int] should match dict[str, int]"
    )


def test_b005_annotated_strips_metadata(tmp_path: Path) -> None:
    """Annotated[int, ...] strips metadata and matches plain int."""
    ledger = _make_ledger(ContractField("MyInput", "count", "int", "active"))
    findings = _scan(tmp_path, {"app.py": _EP_ANNOTATED}, ledger)
    assert "B005" not in active_ids(findings), "Annotated[int, ...] should match int"


def test_b005_union_three_way(tmp_path: Path) -> None:
    """Union[str, int, None] normalizes to str | int | None."""
    ledger = _make_ledger(
        ContractField("MyInput", "value", "str | int | None", "active")
    )
    findings = _scan(tmp_path, {"app.py": _EP_UNION_THREE}, ledger)
    assert "B005" not in active_ids(findings), (
        "Union[str, int, None] should match str | int | None"
    )


# ── B005: union arm order is not a type change (FND-4685) ─────────────────────

_EP_UNION_REORDERED = """\
from application_sdk.app import App
from typing import Union

class MyInput:
    value: Union[int, str]

class MyApp(App):
    async def run(self, input: MyInput) -> None:
        pass
"""


@pytest.mark.parametrize(
    "recorded",
    [
        # The ledger froze an arm order written before arms were sorted.
        "str | int",
        "int | str",
        # None recorded mid-chain by the pre-FND-4685 canonicaliser.
        "str | None | int",
    ],
)
def test_b005_union_arm_order_is_not_a_type_change(
    tmp_path: Path, recorded: str
) -> None:
    """A ledger's frozen arm order is compared as the set it is."""
    source = _EP_UNION_REORDERED
    if "None" in recorded:
        source = source.replace("Union[int, str]", "None | str | int")
    ledger = _make_ledger(ContractField("MyInput", "value", recorded, "active"))
    findings = _scan(tmp_path, {"app.py": source}, ledger)
    assert "B005" not in active_ids(findings)


def test_b005_union_arm_change_still_fires(tmp_path: Path) -> None:
    """Sorting arms does not hide a real change of arms."""
    ledger = _make_ledger(ContractField("MyInput", "value", "str | bytes", "active"))
    findings = _scan(tmp_path, {"app.py": _EP_UNION_REORDERED}, ledger)
    assert "B005" in active_ids(findings)


# ── Parity: the AST canonicaliser and the runtime one agree (FND-4685) ────────

#: Annotations both canonicalisers must render identically. The AST side backs
#: B005/B006 and the contract ledger; the runtime side backs
#: ``application_sdk.contracts.compat.check_backwards_compatible``. They live in
#: two distributions and cannot share code, so this corpus is what keeps them
#: one rule.
_PARITY_CORPUS = [
    "int",
    "str | None",
    "Optional[str]",
    "None | str",
    "Union[int, str]",
    "Union[str, int]",
    "Union[str, int, None]",
    "None | str | int",
    "Optional[Union[str, int]]",
    "Union[int, Optional[str]]",
    "List[int]",
    "list[int]",
    "Dict[str, Any]",
    "dict[str, Union[str, int, float, bool, None]]",
    "Annotated[List[int], 'meta']",
    "Annotated[Optional[Union[str, int]], 'meta']",
    "list[str | None]",
    "Tuple[int, ...]",
    "Set[str]",
    "FrozenSet[str]",
    "Type[int]",
    "Literal['a', 'b']",
    "Union[Literal['a'], int]",
    "typing.Literal['x'] | int",
    "typing.Optional[typing.List[int]]",
    "typing.Any",
    "typing_extensions.Literal['b'] | str",
]


@pytest.mark.parametrize("annotation", _PARITY_CORPUS)
def test_ast_and_runtime_canonical_forms_agree(annotation: str) -> None:
    import typing_extensions
    from application_sdk.contracts.compat import canonical_type_str

    namespace: dict[str, object] = {
        name: getattr(typing, name) for name in typing.__all__
    }
    namespace.update(typing=typing, typing_extensions=typing_extensions)
    runtime = canonical_type_str(eval(annotation, namespace))  # noqa: S307
    static = _canonical_type(ast.parse(annotation, mode="eval").body)
    assert static == runtime


@pytest.mark.parametrize(
    ("annotation", "expected"),
    [
        ("Union[str, int]", "int | str"),
        ("None | str | int", "int | str | None"),
        ("Union[str, Optional[str]]", "str | None"),
        ("dict[str, str | int | None]", "dict[str, int | str | None]"),
        ("typing.Literal['x'] | int", "Literal['x'] | int"),
    ],
)
def test_canonical_union_is_sorted_deduplicated_none_last(
    annotation: str, expected: str
) -> None:
    assert _canonical_type(ast.parse(annotation, mode="eval").body) == expected


def test_recanonicalize_sorts_a_frozen_ledger_string() -> None:
    assert recanonicalize("str | None | int") == "int | str | None"
    assert recanonicalize("not a ( type") == "not a ( type"


# ── B005: @entrypoint decorator variant ───────────────────────────────────────

_EP_DECORATOR = """\
from application_sdk.app import App, entrypoint

class ExtractInput:
    url: str

class ExtractOutput:
    count: int

class MyApp(App):
    @entrypoint
    async def extract(self, input: ExtractInput) -> ExtractOutput:
        pass
"""

_EP_DECORATOR_FIELD_REMOVED = """\
from application_sdk.app import App, entrypoint

class ExtractInput:
    pass  # url removed

class ExtractOutput:
    count: int

class MyApp(App):
    @entrypoint
    async def extract(self, input: ExtractInput) -> ExtractOutput:
        pass
"""


def test_b005_entrypoint_decorator_input_fires(tmp_path: Path) -> None:
    ledger = _make_ledger(ContractField("ExtractInput", "url", "str", "active"))
    findings = _scan(tmp_path, {"app.py": _EP_DECORATOR_FIELD_REMOVED}, ledger)
    assert "B005" in active_ids(findings)


def test_b005_entrypoint_decorator_output_fires(tmp_path: Path) -> None:
    ledger = _make_ledger(ContractField("ExtractOutput", "count", "str", "active"))
    findings = _scan(tmp_path, {"app.py": _EP_DECORATOR}, ledger)
    b005 = [f for f in findings if f.rule_id == "B005"]
    assert b005, "expected B005 on Output type change"


# ── B005: @task contracts are excluded ───────────────────────────────────────

_TASK_CONTRACT = """\
from application_sdk.app import App, task

class TaskInput:
    data: str

class MyApp(App):
    @task
    async def process(self, input: TaskInput) -> None:
        pass
"""


def test_task_contract_excluded(tmp_path: Path) -> None:
    ledger = _make_ledger(ContractField("TaskInput", "data", "str", "active"))
    # Remove the field from source — but it's a @task contract, so B005 must NOT fire
    src = _TASK_CONTRACT.replace("    data: str\n", "")
    findings = _scan(tmp_path, {"app.py": src}, ledger)
    assert "B005" not in active_ids(findings), (
        "@task contract changes must never trigger B005"
    )


# ── B006: new field not in ledger ─────────────────────────────────────────────


def test_b006_new_field_not_in_ledger_fires(tmp_path: Path) -> None:
    # Ledger is empty but contract has a field → B006
    findings = _scan(tmp_path, {"app.py": _EP_WITH_RUN})
    assert "B006" in active_ids(findings)


def test_b006_field_recorded_silent(tmp_path: Path) -> None:
    ledger = _make_ledger(ContractField("MyInput", "name", "str", "active"))
    findings = _scan(tmp_path, {"app.py": _EP_WITH_RUN}, ledger)
    assert "B006" not in active_ids(findings)
    assert "B005" not in active_ids(findings)


# ── B005 suppress via inline directive ────────────────────────────────────────

_EP_SUPPRESSED = """\
from application_sdk.app import App

# conformance: ignore[B005] no deployed consumers yet
class MyInput:
    pass  # field removed — directive on line above this class

class MyApp(App):
    async def run(self, input: MyInput) -> None:
        pass
"""


def test_b005_inline_suppress_clears(tmp_path: Path) -> None:
    ledger = _make_ledger(ContractField("MyInput", "name", "str", "active"))
    findings = _scan(tmp_path, {"app.py": _EP_SUPPRESSED}, ledger)
    assert "B005" not in active_ids(findings)


# ── Inheritance: in-repo base class (cross-file) ──────────────────────────────

_BASE_FILE = """\
class BaseInput:
    name: str
"""

_SUBCLASS_FILE = """\
from application_sdk.app import App
from base import BaseInput

class MyInput(BaseInput):
    pass

class MyApp(App):
    async def run(self, input: MyInput) -> None:
        pass
"""

_SUBCLASS_FILE_OVERRIDE = """\
from application_sdk.app import App
from base import BaseInput

class MyInput(BaseInput):
    name: int  # own-body override changes the type

class MyApp(App):
    async def run(self, input: MyInput) -> None:
        pass
"""


def test_b005_inherited_field_across_files_not_flagged_removed(
    tmp_path: Path,
) -> None:
    """A field declared only on a cross-file base class is not 'removed'."""
    ledger = _make_ledger(ContractField("MyInput", "name", "str", "active"))
    findings = _scan(
        tmp_path,
        {"base.py": _BASE_FILE, "app.py": _SUBCLASS_FILE},
        ledger,
    )
    assert "B005" not in active_ids(findings)


def test_b006_inherited_field_across_files_tracked_silent(tmp_path: Path) -> None:
    """A ledger-recorded field inherited from a cross-file base is not 'stale'."""
    ledger = _make_ledger(ContractField("MyInput", "name", "str", "active"))
    findings = _scan(
        tmp_path,
        {"base.py": _BASE_FILE, "app.py": _SUBCLASS_FILE},
        ledger,
    )
    assert "B006" not in active_ids(findings)


def test_b006_inherited_field_not_yet_in_ledger_fires(tmp_path: Path) -> None:
    """An inherited field with no ledger entry at all is still B006-visible."""
    findings = _scan(tmp_path, {"base.py": _BASE_FILE, "app.py": _SUBCLASS_FILE})
    b006 = [f for f in findings if f.rule_id == "B006"]
    assert any("MyInput.name" in f.message for f in b006)
    assert any("inherited" in f.message for f in b006)


def test_b005_own_body_override_wins_over_inherited(tmp_path: Path) -> None:
    """A subclass redeclaring an inherited field changes its live type."""
    ledger = _make_ledger(ContractField("MyInput", "name", "str", "active"))
    findings = _scan(
        tmp_path,
        {"base.py": _BASE_FILE, "app.py": _SUBCLASS_FILE_OVERRIDE},
        ledger,
    )
    b005 = [f for f in findings if f.rule_id == "B005"]
    assert b005, "own-body override to a different type must still fire B005"
    assert "type changed" in b005[0].message.lower()


# ── Inheritance: ClassVar on a base class is excluded ─────────────────────────

_BASE_WITH_CLASSVAR = """\
from typing import ClassVar

class BaseInput:
    TEMPLATE: ClassVar[str] = "x"
    name: str
"""


def test_classvar_on_base_class_excluded_from_resolution(tmp_path: Path) -> None:
    """A ClassVar sentinel on a base class is never treated as a contract field."""
    ledger = _make_ledger(ContractField("MyInput", "name", "str", "active"))
    findings = _scan(
        tmp_path,
        {"base.py": _BASE_WITH_CLASSVAR, "app.py": _SUBCLASS_FILE},
        ledger,
    )
    # If TEMPLATE were (incorrectly) resolved as a field, it would be untracked
    # and fire B006. Only "name" is live and it is ledger-recorded, so no B005/B006.
    assert "B006" not in active_ids(findings)
    assert "B005" not in active_ids(findings)


# ── Inheritance: diamond multiple inheritance ─────────────────────────────────

_DIAMOND_A_FILE = """\
class A:
    shared: str
    unique_a: str = ""
"""

_DIAMOND_B_FILE = """\
from a import A

class B(A):
    pass
"""

_DIAMOND_C_FILE = """\
from a import A

class C(A):
    shared: int  # overrides A's type for this field
"""

_DIAMOND_APP_FILE = """\
from application_sdk.app import App
from b import B
from c import C

class D(B, C):
    pass

class MyApp(App):
    async def run(self, input: D) -> None:
        pass
"""

_DIAMOND_FILES = {
    "a.py": _DIAMOND_A_FILE,
    "b.py": _DIAMOND_B_FILE,
    "c.py": _DIAMOND_C_FILE,
    "app.py": _DIAMOND_APP_FILE,
}


def test_diamond_inheritance_resolves_via_mro_not_last_visited_path(
    tmp_path: Path,
) -> None:
    """D(B, C), B(A), C(A): D.shared must resolve to C's override (int), not A's
    original type (str), matching Python's actual MRO (D, B, C, A).

    Regression test: a shared ancestor (A) reachable via two sibling branches
    (B and C) must contribute its fields at most once. Re-merging A a second
    time (via B, after C already overrode 'shared') must not clobber C's
    override back to A's original type.
    """
    ledger = _make_ledger(ContractField("D", "shared", "int", "active"))
    findings = _scan(tmp_path, _DIAMOND_FILES, ledger)
    assert "B005" not in active_ids(findings), (
        "D.shared must resolve to C's override (int) via MRO, not A's str"
    )


def test_diamond_inheritance_untouched_field_still_resolves(tmp_path: Path) -> None:
    """A field only A declares (untouched by B, C, or D) is still resolved once."""
    ledger = _make_ledger(
        ContractField("D", "unique_a", "str", "active"),
        ContractField("D", "shared", "int", "active"),
    )
    findings = _scan(tmp_path, _DIAMOND_FILES, ledger)
    assert "B005" not in active_ids(findings)
    assert "B006" not in active_ids(findings)


# ── Inheritance: SDK-provided mixin resolved via static registry ─────────────

_EP_MIXIN_OUTPUT = """\
from application_sdk.app import App, entrypoint
from application_sdk.contracts.base import PublishInputMixin

class MyInput:
    url: str

class MyOutput(PublishInputMixin):
    custom: str = ""

class MyApp(App):
    @entrypoint
    async def extract(self, input: MyInput) -> MyOutput:
        pass
"""


def test_b005_sdk_mixin_field_resolved_via_static_registry(tmp_path: Path) -> None:
    """A field from an SDK mixin with no in-repo definition resolves via the registry."""
    ledger = _make_ledger(
        ContractField("MyOutput", "connection_qualified_name", "str", "active")
    )
    findings = _scan(tmp_path, {"app.py": _EP_MIXIN_OUTPUT}, ledger)
    assert "B005" not in active_ids(findings), (
        "PublishInputMixin.connection_qualified_name must resolve via the SDK registry"
    )


_SDK_TEMPLATE_OUTPUT = """\
from application_sdk.app import App, entrypoint
from application_sdk.templates.contracts.sql_metadata import (
    ExtractionInput,
    ExtractionOutput,
)

class DbtExtractOutput(ExtractionOutput):
    pass

class MyApp(App):
    @entrypoint
    async def extract(self, input: ExtractionInput) -> DbtExtractOutput:
        pass
"""


def test_b005_sdk_template_inherited_field_type_change_fires(tmp_path: Path) -> None:
    """A connector override of an SDK template field remains B005-visible."""
    source = _SDK_TEMPLATE_OUTPUT.replace(
        "    pass\n\nclass MyApp", "    records_uploaded: str\n\nclass MyApp"
    )
    ledger = _make_ledger(
        ContractField("DbtExtractOutput", "records_uploaded", "int", "active")
    )
    findings = _scan(tmp_path, {"app.py": source}, ledger)
    assert "B005" in active_ids(findings)


def test_b005_sdk_template_inherited_fields_silent(tmp_path: Path) -> None:
    """Fields inherited from SDK ExtractionOutput are not reported as removed."""
    ledger = _make_ledger(
        ContractField("DbtExtractOutput", "records_uploaded", "int", "active"),
        ContractField("DbtExtractOutput", "status", "OutputStatus", "active"),
    )
    findings = _scan(tmp_path, {"app.py": _SDK_TEMPLATE_OUTPUT}, ledger)
    assert "B005" not in active_ids(findings)


_SDK_TEMPLATE_INPUT = """\
from application_sdk.app import App, entrypoint
from application_sdk.templates.contracts.sql_metadata import (
    ExtractionInput,
    ExtractionOutput,
)

class DbtExtractInput(ExtractionInput):
    pass

class MyApp(App):
    @entrypoint
    async def extract(self, input: DbtExtractInput) -> ExtractionOutput:
        pass
"""


def test_b005_sdk_template_input_inherited_field_type_change_fires(
    tmp_path: Path,
) -> None:
    """Retyping a field inherited from SDK ExtractionInput stays B005-visible."""
    source = _SDK_TEMPLATE_INPUT.replace(
        "    pass\n\nclass MyApp", "    credential_guid: int\n\nclass MyApp"
    )
    ledger = _make_ledger(
        ContractField("DbtExtractInput", "credential_guid", "str", "active")
    )
    findings = _scan(tmp_path, {"app.py": source}, ledger)
    assert "B005" in active_ids(findings)


def test_b005_sdk_template_input_inherited_fields_silent(tmp_path: Path) -> None:
    """Fields inherited from SDK ExtractionInput are not reported as removed."""
    ledger = _make_ledger(
        ContractField("DbtExtractInput", "credential_guid", "str", "active"),
        ContractField("DbtExtractInput", "include_filter", "FilterMap | str", "active"),
        ContractField("DbtExtractInput", "app_name", "str", "active"),
    )
    findings = _scan(tmp_path, {"app.py": _SDK_TEMPLATE_INPUT}, ledger)
    assert "B005" not in active_ids(findings)


_SDK_TEMPLATE_NESTED_OUTPUT = """\
from application_sdk.app import App, entrypoint
from application_sdk.templates.contracts.incremental_sql import (
    IncrementalExtractionInput,
    IncrementalExtractionOutput,
)

class DbtIncrementalOutput(IncrementalExtractionOutput):
    pass

class MyApp(App):
    @entrypoint
    async def extract(
        self, input: IncrementalExtractionInput
    ) -> DbtIncrementalOutput:
        pass
"""


def test_b005_sdk_template_chain_inherited_field_type_change_fires(
    tmp_path: Path,
) -> None:
    """Retyping a field inherited two template levels up stays B005-visible."""
    source = _SDK_TEMPLATE_NESTED_OUTPUT.replace(
        "    pass\n\nclass MyApp", "    records_uploaded: str\n\nclass MyApp"
    )
    ledger = _make_ledger(
        ContractField("DbtIncrementalOutput", "records_uploaded", "int", "active")
    )
    findings = _scan(tmp_path, {"app.py": source}, ledger)
    assert "B005" in active_ids(findings)


def test_b005_sdk_template_chain_inherited_fields_silent(tmp_path: Path) -> None:
    """Fields reached through a template-to-template base chain stay silent.

    ``IncrementalExtractionOutput`` declares ``marker_updated`` itself,
    inherits ``records_uploaded`` from ``ExtractionOutput`` and ``status`` from
    ``Output`` beyond that. Registry lookup is by the immediate unresolved base
    name and does not recurse, so this only holds because the registry entry is
    flattened across the whole chain.
    """
    ledger = _make_ledger(
        ContractField("DbtIncrementalOutput", "marker_updated", "bool", "active"),
        ContractField("DbtIncrementalOutput", "records_uploaded", "int", "active"),
        ContractField("DbtIncrementalOutput", "status", "OutputStatus", "active"),
    )
    findings = _scan(tmp_path, {"app.py": _SDK_TEMPLATE_NESTED_OUTPUT}, ledger)
    assert "B005" not in active_ids(findings)


def test_b006_sdk_mixin_field_not_yet_in_ledger_fires_and_notes_inherited(
    tmp_path: Path,
) -> None:
    """An untracked SDK-mixin field still fires B006, anchored on the subclass."""
    findings = _scan(tmp_path, {"app.py": _EP_MIXIN_OUTPUT})
    b006 = [f for f in findings if f.rule_id == "B006"]
    mixin_findings = [
        f for f in b006 if "MyOutput.transformed_data_prefix" in f.message
    ]
    assert mixin_findings, "expected B006 for the untracked mixin field"
    assert "inherited" in mixin_findings[0].message
    assert mixin_findings[0].file == "app.py"


# ── FND-607: the prescribed remedy must be version-pinned ────────────────────
#
# CI runs `detect` from an unpinned `uvx atlan-application-sdk-conformance`
# install, so the checker is always the LATEST published version.  A bare
# `uv run atlan-application-sdk-conformance gen-contract-ledger` in a consumer
# app resolves that repo's LOCKED conformance dev dependency instead.  The
# generator's output is version-dependent (SDK_CONTRACT_BASE_FIELDS grows as the
# SDK gains fields), so when the lock lags the release, the prescribed remedy
# rewrites the ledger byte-identically and the BLOCK-tier finding survives with
# no diff to commit.  These tests pin the prescription, not the mechanism.


def test_regen_command_is_version_pinned_for_apps() -> None:
    """A consumer app is told to run the checker's OWN version, via uvx."""
    from conformance import __version__

    cmd = regen_command()

    assert cmd == (
        f"uvx atlan-application-sdk-conformance=={__version__} gen-contract-ledger"
    )
    assert "uv run" not in cmd


def test_regen_command_uses_in_tree_suite_for_the_sdk_repo() -> None:
    """In the SDK repo the suite is in-tree, so a published-wheel pin is wrong."""
    cmd = regen_command(RuleScope.SDK)

    assert cmd == "uv run atlan-application-sdk-conformance gen-contract-ledger"
    assert "uvx" not in cmd


def test_b006_message_prescribes_the_pinned_command(tmp_path: Path) -> None:
    """The B006 remedy an app developer reads must carry the version pin.

    The message is the only guidance the developer gets; an unpinned command
    there is what sent FND-607 to a dead end on a BLOCK-tier rule.
    """
    findings = _scan(tmp_path, {"app.py": _EP_MIXIN_OUTPUT}, scope=RuleScope.APP)
    b006 = [f for f in findings if f.rule_id == "B006"]
    assert b006, "expected at least one B006 for the untracked mixin fields"

    message = b006[0].message
    assert regen_command(RuleScope.APP) in message
    assert "uv run atlan-application-sdk-conformance gen-contract-ledger" not in message


def test_b006_message_prescribes_uv_run_in_the_sdk_repo(tmp_path: Path) -> None:
    """SDK-scope findings prescribe the in-tree command, not a published pin."""
    findings = _scan(tmp_path, {"app.py": _EP_MIXIN_OUTPUT}, scope=RuleScope.SDK)
    b006 = [f for f in findings if f.rule_id == "B006"]
    assert b006

    message = b006[0].message
    assert "uv run atlan-application-sdk-conformance gen-contract-ledger" in message
    assert "uvx" not in message


# ── End-to-end via full B-series scan_all ─────────────────────────────────────


def test_b005_block_violation_fails_gate(tmp_path: Path) -> None:
    """B005 fires on a removed field, and the runner exits 1 (BLOCK tier)."""
    import os
    import subprocess
    import sys

    src_file = tmp_path / "app.py"
    src_file.write_text(_EP_WITHOUT_FIELD, encoding="utf-8")

    ledger = _make_ledger(ContractField("MyInput", "name", "str", "active"))
    ledger_file = tmp_path / "contract_schema.lock.json"
    ledger_file.write_text(serialize(ledger), encoding="utf-8")

    # Direct scan: B005 must fire
    findings = scan_contract_compat([src_file], tmp_path, ledger)
    assert "B005" in {f.rule_id for f in findings if not f.suppressed}

    # Subprocess: runner must exit 1; pass the temp ledger via env var.
    # Add conformance package to PYTHONPATH so the subprocess can import it
    # regardless of which venv Python is resolved to by sys.executable.
    conformance_pkg_root = str(Path(__file__).parent.parent)
    pythonpath = conformance_pkg_root + os.pathsep + os.environ.get("PYTHONPATH", "")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "conformance.suite.runner",
            "--repo",
            str(tmp_path),
            "--series",
            "B",
        ],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "ATLAN_CONTRACT_LEDGER_PATH": str(ledger_file),
            "PYTHONPATH": pythonpath,
        },
    )
    assert result.returncode == 1, (
        f"expected exit 1, got {result.returncode}\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )
    assert "B005" in result.stdout + result.stderr


# ── B005: ledger identity is a BARE class name ───────────────────────────────
# Two live false-positive families, both from the ledger keying fields by bare
# class name. Findings from atlanhq/atlan-clickhouse-app (25 B005, all noise).

_TWO_ENTRYPOINTS_SAME_NAME_A = """\
from application_sdk.app import App

class AppInputContract:
    crawler_only: str = ""

class CrawlerApp(App):
    async def run(self, input: AppInputContract) -> None:
        pass
"""

_TWO_ENTRYPOINTS_SAME_NAME_B = """\
from application_sdk.app import App

class AppInputContract:
    miner_only: str = ""

class MinerApp(App):
    async def run(self, input: AppInputContract) -> None:
        pass
"""


def test_b005_same_named_contracts_in_two_modules_silent(tmp_path: Path) -> None:
    """An app whose crawler and miner entrypoints BOTH declare
    `AppInputContract` gets one merged ledger bucket — the entry cannot be
    attributed to either declaration, so a field living on the sibling was
    not "removed". Live: 11 of clickhouse's 25 B005 findings."""
    ledger = _make_ledger(
        ContractField("AppInputContract", "crawler_only", "str", "active"),
        ContractField("AppInputContract", "miner_only", "str", "active"),
    )
    findings = _scan(
        tmp_path,
        {
            "crawler/_input.py": _TWO_ENTRYPOINTS_SAME_NAME_A,
            "miner/_input.py": _TWO_ENTRYPOINTS_SAME_NAME_B,
        },
        ledger,
    )
    assert "B005" not in active_ids(findings)


def test_b005_still_fires_when_the_name_is_unambiguous(tmp_path: Path) -> None:
    """The narrowing is scoped to ambiguity: one declaration, one bucket, a
    genuinely removed field still fires."""
    ledger = _make_ledger(
        ContractField("AppInputContract", "crawler_only", "str", "active"),
        ContractField("AppInputContract", "gone", "str", "active"),
    )
    findings = _scan(
        tmp_path, {"crawler/_input.py": _TWO_ENTRYPOINTS_SAME_NAME_A}, ledger
    )
    assert "B005" in active_ids(findings)


_RENAMED_BUNDLE_INPUT = """\
from application_sdk.app import App

class {cls}AppInputContract:
    {field}: str = ""

AppInputContract = {cls}AppInputContract

class {cls}App(App):
    async def run(self, input: {cls}AppInputContract) -> None:
        pass
"""


def _renamed_bundle(crawler_field: str, miner_field: str) -> dict[str, str]:
    return {
        "crawler/_input.py": _RENAMED_BUNDLE_INPUT.format(
            cls="Crawler", field=crawler_field
        ),
        "miner/_input.py": _RENAMED_BUNDLE_INPUT.format(cls="Miner", field=miner_field),
    }


@pytest.mark.parametrize(
    ("status", "removed", "fires"),
    [
        ("active", "miner_only", True),
        ("active", None, False),
        ("sunset", "miner_only", False),
    ],
    ids=["removed-from-every-class", "kept-on-a-sibling", "sunset"],
)
def test_b005_reads_rows_recorded_under_the_pre_rename_bundle_name(
    tmp_path: Path, status: str, removed: str | None, fires: bool
) -> None:
    ledger = _make_ledger(
        ContractField("AppInputContract", "crawler_only", "str", "active"),
        ContractField("AppInputContract", "miner_only", "str", status),
        ContractField("CrawlerAppInputContract", "crawler_only", "str", "active"),
    )
    miner_field = "other" if removed == "miner_only" else "miner_only"
    findings = _scan(tmp_path, _renamed_bundle("crawler_only", miner_field), ledger)
    legacy = [
        f
        for f in findings
        if f.rule_id == "B005"
        and not f.suppressed
        and "'AppInputContract.miner_only'" in f.message
    ]
    assert len(legacy) == (1 if fires else 0)


@pytest.mark.parametrize(
    ("status", "fires"),
    [("active", True), ("deprecated", True), ("sunset", False)],
)
def test_b005_pre_rename_rows_check_the_source_lifecycle(
    tmp_path: Path, status: str, fires: bool
) -> None:
    """A legacy row has no row under the renamed class for the main pass to read.

    So a direct sunset on a renamed bundle class must be caught here, or it
    passes B005 for this one bundle shape.
    """
    ledger = _make_ledger(
        ContractField("AppInputContract", "miner_only", "str", status),
    )
    files = _renamed_bundle("crawler_only", "miner_only")
    files["miner/_input.py"] = files["miner/_input.py"].replace(
        'miner_only: str = ""',
        "miner_only: str = Field(default='', deprecated=True, "
        'json_schema_extra={"x-lifecycle": "sunset"})',
    )
    findings = _scan(tmp_path, files, ledger)
    legacy = [
        f
        for f in findings
        if f.rule_id == "B005"
        and "'AppInputContract.miner_only'" in f.message
        and "is marked 'sunset'" in f.message
    ]
    assert len(legacy) == (1 if fires else 0)


def test_b005_pre_rename_rows_left_to_the_main_pass_when_the_class_exists(
    tmp_path: Path,
) -> None:
    ledger = _make_ledger(
        ContractField("AppInputContract", "crawler_only", "str", "active"),
        ContractField("AppInputContract", "gone", "str", "active"),
    )
    files = {
        **_renamed_bundle("crawler_only", "miner_only"),
        "legacy/_input.py": _TWO_ENTRYPOINTS_SAME_NAME_A,
    }
    b005 = [f for f in _scan(tmp_path, files, ledger) if f.rule_id == "B005"]
    assert [f.file for f in b005] == ["legacy/_input.py"]


@pytest.mark.parametrize(
    ("ledger_type", "live_type", "fires"),
    [("str | None", "str", True), ("str", "str | None", False)],
    ids=["narrowed", "widened"],
)
def test_b005_pre_rename_rows_are_type_checked(
    tmp_path: Path, ledger_type: str, live_type: str, fires: bool
) -> None:
    ledger = _make_ledger(
        ContractField("AppInputContract", "miner_only", ledger_type, "active")
    )
    files = _renamed_bundle("crawler_only", "miner_only")
    files["miner/_input.py"] = files["miner/_input.py"].replace(
        'miner_only: str = ""', f'miner_only: {live_type} = ""'
    )
    legacy = [
        f
        for f in _scan(tmp_path, files, ledger)
        if f.rule_id == "B005" and "'AppInputContract.miner_only'" in f.message
    ]
    assert len(legacy) == (1 if fires else 0)


@pytest.mark.parametrize(
    ("field", "expected"),
    [("miner_only", []), ("gone", ["legacy/_input.py"])],
    ids=["field-on-a-renamed-class", "field-nowhere"],
)
def test_b005_pre_rename_rows_with_a_class_still_named_app_input_contract(
    tmp_path: Path, field: str, expected: list[str]
) -> None:
    ledger = _make_ledger(ContractField("AppInputContract", field, "str", "active"))
    files = {
        **_renamed_bundle("crawler_only", "miner_only"),
        "legacy/_input.py": _TWO_ENTRYPOINTS_SAME_NAME_A,
    }
    b005 = [f for f in _scan(tmp_path, files, ledger) if f.rule_id == "B005"]
    assert [f.file for f in b005] == expected


_GENERATED_RENAMED_INPUT = """\
class CrawlerAppInputContract:
    kept: str = ""

AppInputContract = CrawlerAppInputContract
"""

_APP_BINDING_RENAMED_INPUT = """\
from application_sdk.app import App, entrypoint
from application_sdk.contracts.base import Output
from app.generated.crawler._input import CrawlerAppInputContract

class MyApp(App):
    @entrypoint
    {directive}async def crawl(self, input: CrawlerAppInputContract) -> Output:
        return Output()
"""


@pytest.mark.parametrize("suppressed", [False, True])
def test_b005_pre_rename_row_finding_lands_outside_generated_code(
    tmp_path: Path, suppressed: bool
) -> None:
    ledger = _make_ledger(ContractField("AppInputContract", "gone", "str", "active"))
    directive = "# conformance: ignore[B005] no consumers\n    " if suppressed else ""
    files = {
        "app/generated/crawler/_input.py": _GENERATED_RENAMED_INPUT,
        "app/app.py": _APP_BINDING_RENAMED_INPUT.format(directive=directive),
    }
    b005 = [f for f in _scan(tmp_path, files, ledger) if f.rule_id == "B005"]
    assert [(f.file, f.suppressed) for f in b005] == [("app/app.py", suppressed)]


# ── B005: the four changes that are not breaks ────────────────────────────────


_EP_TYPED = """\
from application_sdk.app import App

class MyInput:
    field: {ann}

class MyApp(App):
    async def run(self, input: MyInput) -> None:
        pass
"""


def _scan_typed(tmp_path: Path, ann: str, ledger_type: str, status: str = "active"):
    ledger = _make_ledger(ContractField("MyInput", "field", ledger_type, status))
    return _scan(tmp_path, {"app.py": _EP_TYPED.format(ann=ann)}, ledger)


def test_b005_sunset_field_may_be_absent(tmp_path: Path) -> None:
    """'sunset' is the remedy the rule's own message names.

    The status was never read, so marking a retired field sunset did nothing and
    the finding outlived the retirement — the documented fix was inert.
    """
    ledger = _make_ledger(ContractField("MyInput", "name", "str", "sunset"))
    findings = _scan(tmp_path, {"app.py": _EP_WITHOUT_FIELD}, ledger)
    assert "B005" not in active_ids(findings)


def test_b005_deprecated_field_must_still_be_present(tmp_path: Path) -> None:
    """'deprecated' means shipped-but-discouraged — it must stay on the class.

    Only 'sunset' withdraws a field; collapsing the two would let any removal
    through on the weaker marker.
    """
    ledger = _make_ledger(ContractField("MyInput", "name", "str", "deprecated"))
    findings = _scan(tmp_path, {"app.py": _EP_WITHOUT_FIELD}, ledger)
    assert "B005" in active_ids(findings)


def test_b005_active_field_must_still_be_present(tmp_path: Path) -> None:
    """The rule's whole point — an unmarked removal still fires."""
    ledger = _make_ledger(ContractField("MyInput", "name", "str", "active"))
    findings = _scan(tmp_path, {"app.py": _EP_WITHOUT_FIELD}, ledger)
    assert "B005" in active_ids(findings)


_EP_LIFECYCLE = """\
from pydantic import BaseModel, Field
from application_sdk.app import App

class MyInput(BaseModel):
    name: str = Field(default="", {kwargs})

class MyApp(App):
    async def run(self, input: MyInput) -> None:
        pass
"""
_SUNSET_KWARGS = 'deprecated=True, json_schema_extra={"x-lifecycle": "sunset"}'


@pytest.mark.parametrize(
    ("kwargs", "ledger_status", "remedy"),
    [
        (_SUNSET_KWARGS, "active", "Mark it 'deprecated'"),
        (_SUNSET_KWARGS, "retired", "Mark it 'deprecated'"),
        (_SUNSET_KWARGS, "deprecated", "Regenerate"),
        (_SUNSET_KWARGS, "sunset", None),
        ("deprecated=True", "active", None),
    ],
    ids=["active", "unknown-status", "deprecated-unregenerated", "sunset", "deprecate"],
)
def test_b005_sunset_requires_a_recorded_deprecation(
    tmp_path: Path, kwargs: str, ledger_status: str, remedy: str | None
) -> None:
    """Source 'sunset' must sit over a ledger 'sunset'.

    The generator records 'sunset' only over 'deprecated', so any other ledger
    status under it is a skipped deprecation or a stale (or hand-edited)
    ledger. A hand-edited 'deprecated' is reported too: it would otherwise
    excuse a direct sunset without the generator or ledger-guard seeing it.
    """
    ledger = _make_ledger(ContractField("MyInput", "name", "str", ledger_status))
    src = _EP_LIFECYCLE.format(kwargs=kwargs)
    findings = [
        f for f in _scan(tmp_path, {"app.py": src}, ledger) if f.rule_id == "B005"
    ]
    if remedy is None:
        assert findings == []
        return
    assert len(findings) == 1
    assert "MyInput.name" in findings[0].message
    assert f"records it '{ledger_status}'" in findings[0].message
    assert remedy in findings[0].message


def test_b005_widening_is_not_a_break(tmp_path: Path) -> None:
    """str -> str | list[...] keeps every payload that validated before."""
    findings = _scan_typed(tmp_path, "str | list[dict[str, object]]", "str")
    assert "B005" not in active_ids(findings)


def test_b005_narrowing_is_still_a_break(tmp_path: Path) -> None:
    """The mirror of the widening case must keep firing."""
    findings = _scan_typed(tmp_path, "str", "str | list[dict[str, object]]")
    assert "B005" in active_ids(findings)


def test_b005_nested_list_widening_is_not_a_break(tmp_path: Path) -> None:
    """list[str] -> list[str | None] is producer-safe; every old item still validates."""
    findings = _scan_typed(tmp_path, "list[str | None]", "list[str]")
    assert "B005" not in active_ids(findings)


def test_b005_nested_list_narrowing_is_still_a_break(tmp_path: Path) -> None:
    """The inverse of nested list widening must keep firing."""
    findings = _scan_typed(tmp_path, "list[str]", "list[str | None]")
    assert "B005" in active_ids(findings)


def test_b005_nested_dict_widening_is_not_a_break(tmp_path: Path) -> None:
    """dict[str, int] -> dict[str, int | None] is producer-safe on values."""
    findings = _scan_typed(tmp_path, "dict[str, int | None]", "dict[str, int]")
    assert "B005" not in active_ids(findings)


def test_b005_nested_dict_narrowing_is_still_a_break(tmp_path: Path) -> None:
    """The inverse of nested dict widening must keep firing."""
    findings = _scan_typed(tmp_path, "dict[str, int]", "dict[str, int | None]")
    assert "B005" in active_ids(findings)


def test_b005_moving_off_any_in_place_is_not_a_break(tmp_path: Path) -> None:
    """P001 refuses Any on a contract field at class-definition time.

    Replacing Any in the same outer shape is the required migration, not a
    break. A constructor change off Any is still a break — see the fire tests
    below.
    """
    findings = _scan_typed(tmp_path, "dict[str, str] | None", "dict[str, Any] | None")
    assert "B005" not in active_ids(findings)


def test_b005_nested_any_replaced_in_place_is_not_a_break(tmp_path: Path) -> None:
    """list[Any] -> list[str] keeps the constructor; only the Any slot changes."""
    findings = _scan_typed(tmp_path, "list[str]", "list[Any]")
    assert "B005" not in active_ids(findings)


def test_b005_constructor_change_off_any_still_fires(tmp_path: Path) -> None:
    """dict[str, Any] -> list[str] is a payload break, not a P001 migration."""
    findings = _scan_typed(tmp_path, "list[str]", "dict[str, Any]")
    assert "B005" in active_ids(findings)


def test_b005_constructor_change_off_any_union_still_fires(tmp_path: Path) -> None:
    """Same constructor-swap, with a None arm that used to look like 'off Any'."""
    findings = _scan_typed(tmp_path, "ConnectionRef | None", "dict[str, Any] | None")
    assert "B005" in active_ids(findings)


def test_b005_nested_narrowing_off_any_still_fires(tmp_path: Path) -> None:
    """Replacing an inner container that held Any, not Any itself, is a break."""
    findings = _scan_typed(tmp_path, "dict[str, str]", "dict[str, list[Any]]")
    assert "B005" in active_ids(findings)


def test_b005_a_swap_between_two_concrete_types_still_fires(tmp_path: Path) -> None:
    """No Any on either side and no widening — that is the real break."""
    findings = _scan_typed(tmp_path, "int", "str")
    assert "B005" in active_ids(findings)


def test_b005_moving_onto_any_still_fires(tmp_path: Path) -> None:
    """The exemption is one-directional: concrete -> Any is not mandated."""
    findings = _scan_typed(tmp_path, "dict[str, Any]", "dict[str, str]")
    assert "B005" in active_ids(findings)


_EP_ALIASED = """\
from typing import Annotated, TypeAlias

from application_sdk.app import App
from typing_extensions import TypeAliasType

{alias}

class MyInput:
    field: {ann}

class MyApp(App):
    async def run(self, input: MyInput) -> None:
        pass
"""


def _scan_aliased(tmp_path: Path, alias: str, ann: str, ledger_type: str):
    ledger = _make_ledger(ContractField("MyInput", "field", ledger_type, "active"))
    src = _EP_ALIASED.format(alias=alias, ann=ann)
    return _scan(tmp_path, {"app.py": src}, ledger)


def test_b005_self_referential_type_alias_off_any_is_not_a_break(
    tmp_path: Path,
) -> None:
    """A TypeAliasType spelling of an in-place Any replacement is not a break.

    The alias name must be expanded before the outer-shape comparison; the
    inline spelling of the same type already passes.
    """
    alias = (
        'Filter = TypeAliasType("Filter", '
        'Annotated[dict[str, "Filter"], MaxItems(1000)])'
    )
    findings = _scan_aliased(tmp_path, alias, "Filter", "dict[str, Any]")
    assert "B005" not in active_ids(findings)


def test_b005_type_alias_forms_off_any_are_not_a_break(tmp_path: Path) -> None:
    for alias in (
        "Filter = dict[str, str]",
        "Filter: TypeAlias = dict[str, str]",
        'Filter = TypeAliasType("Filter", value=dict[str, str])',
    ):
        findings = _scan_aliased(
            tmp_path, alias, "Filter | None", "dict[str, Any] | None"
        )
        assert "B005" not in active_ids(findings), alias


def test_b005_type_alias_with_a_different_outer_shape_still_fires(
    tmp_path: Path,
) -> None:
    """Expanding the alias must not wave through a real constructor change."""
    alias = 'Filter = TypeAliasType("Filter", list[str])'
    findings = _scan_aliased(tmp_path, alias, "Filter", "dict[str, Any]")
    assert "B005" in active_ids(findings)


def test_b005_chained_type_alias_off_any_is_not_a_break(tmp_path: Path) -> None:
    alias = "Inner = dict[str, str]\nFilter = Inner | None"
    findings = _scan_aliased(tmp_path, alias, "Filter", "dict[str, Any] | None")
    assert "B005" not in active_ids(findings)


def test_b005_plain_name_alias_is_not_expanded(tmp_path: Path) -> None:
    findings = _scan_aliased(tmp_path, "Ident = str", "Ident", "str")
    assert "B005" in active_ids(findings)
    terminal_state = get_rule("B005").terminal_state or ""
    assert "`X = <name>`" in terminal_state


def test_b005_dense_alias_chain_stays_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A16 doubles at each of 16 levels: unbounded, it expands 2**17 - 1 times.

    The bound is on expansion steps, not on wall-clock time: each step spends
    at least one node of the budget, so the budget caps the step count.
    """
    expand = compat_mod._AliasExpander._expand
    steps = 0

    def counted(self: compat_mod._AliasExpander, name: str, args: list[ast.expr]):
        nonlocal steps
        steps += 1
        return expand(self, name, args)

    monkeypatch.setattr(compat_mod._AliasExpander, "_expand", counted)
    lines = ["A0 = dict[str, str]"]
    lines += [f"A{i} = dict[A{i - 1}, A{i - 1}]" for i in range(1, 17)]
    findings = _scan_aliased(tmp_path, "\n".join(lines), "A16", "dict[str, Any]")
    assert 0 < steps <= compat_mod._ALIAS_EXPANSION_BUDGET + 1
    assert "B005" in active_ids(findings)


def test_b005_chained_type_alias_with_a_different_outer_shape_still_fires(
    tmp_path: Path,
) -> None:
    alias = "Inner = list[str]\nFilter = Inner | None"
    findings = _scan_aliased(tmp_path, alias, "Filter", "dict[str, Any] | None")
    assert "B005" in active_ids(findings)


def test_b005_mutually_recursive_type_aliases_terminate(tmp_path: Path) -> None:
    alias = "A = list[B]\nB = list[A]"
    findings = _scan_aliased(tmp_path, alias, "A", "dict[str, Any]")
    assert "B005" in active_ids(findings)


_EP_IMPORTED_ALIAS = """\
from application_sdk.app import App
{import_line}

class MyInput:
    field: {ann}

class MyApp(App):
    async def run(self, input: MyInput) -> None:
        pass
"""


def _scan_imported(tmp_path: Path, import_line: str, ann: str, ledger_type: str):
    ledger = _make_ledger(ContractField("MyInput", "field", ledger_type, "active"))
    src = _EP_IMPORTED_ALIAS.format(import_line=import_line, ann=ann)
    return _scan(tmp_path, {"app.py": src}, ledger)


def test_b005_sdk_alias_imported_via_reexport_off_any_is_not_a_break(
    tmp_path: Path,
) -> None:
    findings = _scan_imported(
        tmp_path,
        "from application_sdk.templates.contracts import FilterMap",
        "FilterMap",
        "dict[str, Any]",
    )
    assert "B005" not in active_ids(findings)


def test_b005_sdk_alias_imported_from_defining_module_is_not_a_break(
    tmp_path: Path,
) -> None:
    findings = _scan_imported(
        tmp_path,
        "from application_sdk.templates.contracts.sql_metadata import FilterMap",
        "FilterMap",
        "dict[str, Any]",
    )
    assert "B005" not in active_ids(findings)


def test_b005_renamed_sdk_alias_import_is_not_a_break(tmp_path: Path) -> None:
    findings = _scan_imported(
        tmp_path,
        "from application_sdk.templates.contracts import FilterMap as Tags",
        "Tags",
        "dict[str, Any]",
    )
    assert "B005" not in active_ids(findings)


def test_b005_sdk_alias_with_a_different_outer_shape_still_fires(
    tmp_path: Path,
) -> None:
    findings = _scan_imported(
        tmp_path,
        "from application_sdk.templates.contracts import FilterMap",
        "FilterMap",
        "list[str]",
    )
    assert "B005" in active_ids(findings)


def test_b005_alias_imported_from_outside_the_sdk_is_not_expanded(
    tmp_path: Path,
) -> None:
    findings = _scan_imported(
        tmp_path,
        "from somepkg.types import FilterMap",
        "FilterMap",
        "dict[str, Any]",
    )
    assert "B005" in active_ids(findings)


def test_b005_unresolvable_sdk_import_still_fires(tmp_path: Path) -> None:
    findings = _scan_imported(
        tmp_path,
        "from application_sdk.templates.contracts import NoSuchAlias",
        "NoSuchAlias",
        "dict[str, Any]",
    )
    assert "B005" in active_ids(findings)


@pytest.mark.parametrize(
    "rebinding",
    [
        "FilterMap = str",
        "FilterMap: type = str",
        "def FilterMap() -> None: ...",
        "class FilterMap: ...",
        "from somepkg.types import FilterMap",
        "if True:\n    FilterMap = str",
        "def helper():\n    global FilterMap\n    FilterMap = str",
        "def helper(v=(FilterMap := str)): ...",
        "class Other:\n    FilterMap = str",
        # Can't shadow the annotation, but still disables expansion: the rule is
        # deliberately flat, and B005 then fires exactly as it did before.
        "def helper():\n    FilterMap = str",
        "names = [FilterMap for FilterMap in ()]",
    ],
)
def test_b005_any_other_binding_of_the_name_disables_expansion(
    tmp_path: Path, rebinding: str
) -> None:
    findings = _scan_imported(
        tmp_path,
        f"from application_sdk.templates.contracts import FilterMap\n{rebinding}",
        "FilterMap",
        "dict[str, list[str]]",
    )
    assert "B005" in active_ids(findings)


@pytest.mark.parametrize("position", ["before", "after"])
def test_b005_any_star_import_disables_expansion(tmp_path: Path, position: str) -> None:
    sdk = "from application_sdk.templates.contracts import FilterMap"
    star = "from local_types import *"
    lines = f"{star}\n{sdk}" if position == "before" else f"{sdk}\n{star}"
    findings = _scan_imported(tmp_path, lines, "FilterMap", "dict[str, list[str]]")
    assert "B005" in active_ids(findings)


def test_b005_class_body_rebinding_disables_expansion(tmp_path: Path) -> None:
    ledger = _make_ledger(
        ContractField("MyInput", "field", "dict[str, list[str]]", "active")
    )
    src = """\
from application_sdk.app import App
from application_sdk.templates.contracts import FilterMap

class MyInput:
    FilterMap = str
    field: FilterMap

class MyApp(App):
    async def run(self, input: MyInput) -> None:
        pass
"""
    assert "B005" in active_ids(_scan(tmp_path, {"app.py": src}, ledger))


def test_b005_sdk_alias_bound_once_matching_the_ledger_is_not_a_break(
    tmp_path: Path,
) -> None:
    findings = _scan_imported(
        tmp_path,
        "from application_sdk.templates.contracts import FilterMap\n"
        "helper = lambda value: value",
        "FilterMap",
        "dict[str, list[str]]",
    )
    assert "B005" not in active_ids(findings)


def test_b005_rebound_local_alias_is_not_expanded(tmp_path: Path) -> None:
    alias = "Filter = dict[str, str]\nFilter = str"
    findings = _scan_aliased(tmp_path, alias, "Filter", "dict[str, str]")
    assert "B005" in active_ids(findings)


def test_b005_generic_sdk_alias_applies_its_type_arguments(tmp_path: Path) -> None:
    findings = _scan_imported(
        tmp_path,
        "from application_sdk.contracts import BoundedDict",
        "BoundedDict[str, Any]",
        "dict[str, Any]",
    )
    assert "B005" not in active_ids(findings)


def test_b005_generic_sdk_alias_off_any_is_not_a_break(tmp_path: Path) -> None:
    findings = _scan_imported(
        tmp_path,
        "from application_sdk.contracts.types import BoundedList",
        "BoundedList[str]",
        "list[Any]",
    )
    assert "B005" not in active_ids(findings)


def test_b005_bare_generic_sdk_alias_defaults_its_parameters_to_any(
    tmp_path: Path,
) -> None:
    findings = _scan_imported(
        tmp_path,
        "from application_sdk.contracts import BoundedDict",
        "BoundedDict",
        "dict[Any, Any]",
    )
    assert "B005" not in active_ids(findings)


def test_b005_generic_sdk_alias_with_a_different_outer_shape_still_fires(
    tmp_path: Path,
) -> None:
    findings = _scan_imported(
        tmp_path,
        "from application_sdk.contracts import BoundedList",
        "BoundedList[str]",
        "dict[str, Any]",
    )
    assert "B005" in active_ids(findings)


def test_b005_generic_sdk_alias_with_a_changed_argument_still_fires(
    tmp_path: Path,
) -> None:
    findings = _scan_imported(
        tmp_path,
        "from application_sdk.contracts import BoundedDict",
        "BoundedDict[str, int]",
        "dict[str, str]",
    )
    assert "B005" in active_ids(findings)


def test_b005_generic_local_alias_applies_its_type_arguments(tmp_path: Path) -> None:
    alias = 'from typing import TypeVar\nT = TypeVar("T")\nTagged = dict[str, T]'
    findings = _scan_aliased(tmp_path, alias, "Tagged[int]", "dict[str, Any]")
    assert "B005" not in active_ids(findings)


def test_b005_generic_local_alias_with_a_changed_argument_still_fires(
    tmp_path: Path,
) -> None:
    alias = 'from typing import TypeVar\nT = TypeVar("T")\nTagged = dict[str, T]'
    findings = _scan_aliased(tmp_path, alias, "Tagged[int]", "dict[str, str]")
    assert "B005" in active_ids(findings)


def test_split_union_does_not_tear_nested_brackets() -> None:
    """A naive split on '|' would break dict[str, int | None] apart."""
    from conformance.suite.checks.deprecation._contract_compat import _split_union

    assert _split_union("dict[str, int | None] | None") == {
        "dict[str, int | None]",
        "None",
    }


def test_is_widening_recurses_into_list_and_dict() -> None:
    from conformance.suite.checks.deprecation._contract_compat import _is_widening

    assert _is_widening("list[str]", "list[str | None]")
    assert not _is_widening("list[str | None]", "list[str]")
    assert _is_widening("dict[str, int]", "dict[str, int | None]")
    assert not _is_widening("dict[str, int | None]", "dict[str, int]")


def test_any_replaced_in_place_requires_the_same_constructor() -> None:
    from conformance.suite.checks.deprecation._contract_compat import (
        _any_replaced_in_place,
        _parse_canonical,
    )

    def ok(old: str, new: str) -> bool:
        return _any_replaced_in_place(_parse_canonical(old), _parse_canonical(new))

    assert ok("dict[str, Any]", "dict[str, str]")
    assert ok("dict[str, Any] | None", "dict[str, str] | None")
    assert not ok("dict[str, Any]", "list[str]")
    assert not ok("dict[str, Any] | None", "ConnectionRef | None")
    assert not ok("dict[str, list[Any]]", "dict[str, str]")


_EP_INHERITED = """\
from application_sdk.app import App

class Base:
    status: {ann}

class MyInput(Base):
    own: str = ""

class MyApp(App):
    async def run(self, input: MyInput) -> None:
        pass
"""


def test_b005_inherited_type_change_is_not_this_apps_break(tmp_path: Path) -> None:
    """The base class owns the type, so the app cannot revert it.

    A connector was flagged because the SDK's own Output base retyped `status`
    from str to an enum. Reverting is impossible without ceasing to inherit.
    """
    ledger = _make_ledger(ContractField("MyInput", "status", "str", "active"))
    findings = _scan(
        tmp_path, {"app.py": _EP_INHERITED.format(ann="OutputStatus")}, ledger
    )
    assert "B005" not in active_ids(findings)


def test_b005_locally_declared_type_change_still_fires(tmp_path: Path) -> None:
    """The mirror: a field the app declares itself is the app's own change."""
    findings = _scan_typed(tmp_path, "OutputStatus", "str")
    assert "B005" in active_ids(findings)


# ── Module-level contract aliases (FND-2605) ──────────────────────────────────

_GENERATED_CONTRACT = """\
class AppInputContract:
    include_database_regex: str
    exclude_database_regex: str | None = None
"""

_ALIAS_MODULE = """\
from app.generated import AppInputContract

OpenAPIConnectorInput = AppInputContract
"""

_ALIAS_ENTRYPOINT = """\
from application_sdk.app import App

from app.contracts import OpenAPIConnectorInput


class MyApp(App):
    async def run(self, input: OpenAPIConnectorInput) -> None:
        pass
"""

_ALIAS_FILES = {
    "app/generated.py": _GENERATED_CONTRACT,
    "app/contracts.py": _ALIAS_MODULE,
    "app/entry.py": _ALIAS_ENTRYPOINT,
}


def _contract_fields_reported(findings: list, rule_id: str) -> set[str]:
    """The ``Contract.field`` names a rule reported, read out of its messages."""
    return {f.message.split("'")[1] for f in findings if f.rule_id == rule_id}


def test_aliased_entrypoint_contract_is_checked_at_all(tmp_path: Path) -> None:
    """A contract exposed under a module-level rebinding is guarded, not skipped.

    This is the shape a pkl-generated contract takes in a connector app: the
    generated class is imported and re-bound to a domain name, and the
    entrypoint annotates the domain name. Until the rebinding resolved, the
    annotated name matched no ``ClassDef``, so B005/B006 checked *nothing* for
    that contract — a clean run against an empty ledger meant no protection at
    all, not compliance (FND-2605).
    """
    findings = _scan(tmp_path, _ALIAS_FILES)
    assert _contract_fields_reported(findings, "B006") == {
        "AppInputContract.include_database_regex",
        "AppInputContract.exclude_database_regex",
    }


def test_aliased_contract_is_ledgered_under_the_declaring_class(
    tmp_path: Path,
) -> None:
    """The ledger key is the declaring class, not the local rebinding's name.

    Keying on the declaring class is what makes the identity stable: renaming
    or dropping the rebinding does not orphan the contract's ledger entries.
    """
    declaring = _make_ledger(
        ContractField("AppInputContract", "include_database_regex", "str", "active"),
        ContractField(
            "AppInputContract", "exclude_database_regex", "str | None", "active"
        ),
    )
    assert active_ids(_scan(tmp_path, _ALIAS_FILES, declaring)) == []

    # The mirror: entries keyed on the local rebinding satisfy nothing, which is
    # what makes the choice of key observable rather than vacuous.
    local = _make_ledger(
        ContractField(
            "OpenAPIConnectorInput", "include_database_regex", "str", "active"
        ),
        ContractField(
            "OpenAPIConnectorInput", "exclude_database_regex", "str | None", "active"
        ),
    )
    assert _contract_fields_reported(_scan(tmp_path, _ALIAS_FILES, local), "B006") == {
        "AppInputContract.include_database_regex",
        "AppInputContract.exclude_database_regex",
    }


def test_aliased_contract_field_removal_still_fires(tmp_path: Path) -> None:
    """B005's guarantee reaches through the rebinding — the point of resolving it."""
    ledger = _make_ledger(
        ContractField("AppInputContract", "include_database_regex", "str", "active"),
        ContractField("AppInputContract", "retired_field", "str", "active"),
    )
    findings = _scan(tmp_path, _ALIAS_FILES, ledger)
    assert _contract_fields_reported(findings, "B005") == {
        "AppInputContract.retired_field"
    }


def test_alias_chain_across_modules_resolves(tmp_path: Path) -> None:
    """A re-export chain (generated -> internal -> public) resolves to the class."""
    findings = _scan(
        tmp_path,
        {
            "app/generated.py": _GENERATED_CONTRACT,
            "app/_internal.py": (
                "from typing import TypeAlias\n"
                "from app.generated import AppInputContract\n"
                "InternalInput: TypeAlias = AppInputContract\n"
            ),
            "app/contracts.py": (
                "from app._internal import InternalInput\n"
                "OpenAPIConnectorInput = InternalInput\n"
            ),
            "app/entry.py": _ALIAS_ENTRYPOINT,
        },
    )
    assert _contract_fields_reported(findings, "B006") == {
        "AppInputContract.include_database_regex",
        "AppInputContract.exclude_database_regex",
    }


def test_alias_of_a_renamed_import_resolves(tmp_path: Path) -> None:
    """The rebinding's right-hand side is de-aliased through the file's imports."""
    findings = _scan(
        tmp_path,
        {
            "app/generated.py": _GENERATED_CONTRACT,
            "app/contracts.py": (
                "from app.generated import AppInputContract as _Base\n"
                "OpenAPIConnectorInput = _Base\n"
            ),
            "app/entry.py": _ALIAS_ENTRYPOINT,
        },
    )
    assert _contract_fields_reported(findings, "B006") == {
        "AppInputContract.include_database_regex",
        "AppInputContract.exclude_database_regex",
    }


def test_non_class_rebinding_is_not_treated_as_an_alias(tmp_path: Path) -> None:
    """``X = list[Y]`` names no class, so the annotated name stays unresolved.

    An unresolvable name must keep reading as unresolvable rather than being
    credited with some other class's fields.
    """
    findings = _scan(
        tmp_path,
        {
            "app/generated.py": _GENERATED_CONTRACT,
            "app/contracts.py": (
                "from app.generated import AppInputContract\n"
                "OpenAPIConnectorInput = list[AppInputContract]\n"
            ),
            "app/entry.py": _ALIAS_ENTRYPOINT,
        },
    )
    assert findings == []


def test_alias_never_shadows_a_real_contract_class(tmp_path: Path) -> None:
    """A class declaration of the same name wins over a rebinding of that name."""
    findings = _scan(
        tmp_path,
        {
            "app/generated.py": _GENERATED_CONTRACT,
            "app/contracts.py": ("class OpenAPIConnectorInput:\n    own_field: str\n"),
            "app/other.py": (
                "from app.generated import AppInputContract\n"
                "OpenAPIConnectorInput = AppInputContract\n"
            ),
            "app/entry.py": _ALIAS_ENTRYPOINT,
        },
    )
    assert _contract_fields_reported(findings, "B006") == {
        "OpenAPIConnectorInput.own_field"
    }


def test_contract_inheriting_from_an_aliased_base_resolves_its_fields(
    tmp_path: Path,
) -> None:
    """A base named through a rebinding contributes its fields like any other."""
    findings = _scan(
        tmp_path,
        {
            "app/generated.py": _GENERATED_CONTRACT,
            "app/contracts.py": (
                "from app.generated import AppInputContract\n"
                "GeneratedBase = AppInputContract\n"
                "class OpenAPIConnectorInput(GeneratedBase):\n"
                "    own_field: str\n"
            ),
            "app/entry.py": _ALIAS_ENTRYPOINT,
        },
    )
    assert _contract_fields_reported(findings, "B006") == {
        "OpenAPIConnectorInput.own_field",
        "OpenAPIConnectorInput.include_database_regex",
        "OpenAPIConnectorInput.exclude_database_regex",
    }


def test_b006_on_an_inherited_field_says_not_to_redeclare_it(tmp_path: Path) -> None:
    """The remedy names regeneration and rules out the hand-copy workaround.

    Shipped connector code carries redeclared mixin fields with a comment saying
    each one must be copied down to stay B005-protected. It never had to be, and
    every copy is a drift site — so the finding says so where it is read.
    """
    findings = _scan(tmp_path, {"base.py": _BASE_FILE, "app.py": _SUBCLASS_FILE})
    inherited = [
        f for f in findings if f.rule_id == "B006" and "MyInput.name" in f.message
    ]
    assert inherited
    assert all("do not redeclare it" in f.message for f in inherited)


# ── SDK-retired inherited fields (FND-3107) ───────────────────────────────────

_SDK_RETIRED_BASE = """\
from application_sdk.templates.contracts.sql_metadata import ExtractionInput

class ConnectorBase(ExtractionInput):
    pass
"""

_SDK_RETIRED_VIA_BASE = """\
from application_sdk.app import App, entrypoint
from application_sdk.templates.contracts.sql_metadata import ExtractionOutput
from base import ConnectorBase

class DbtExtractInput(ConnectorBase):
    pass

class MyApp(App):
    @entrypoint
    async def extract(self, input: DbtExtractInput) -> ExtractionOutput:
        pass
"""

_SDK_RETIRED_ON_PLAIN_INPUT = """\
from application_sdk.app import App, entrypoint
from application_sdk.contracts.base import Input
from application_sdk.templates.contracts.sql_metadata import ExtractionOutput

class DbtExtractInput(Input):
    pass

class MyApp(App):
    @entrypoint
    async def extract(self, input: DbtExtractInput) -> ExtractionOutput:
        pass
"""


@pytest.fixture
def _sdk_retired_credential_guid(monkeypatch: pytest.MonkeyPatch) -> ContractLedger:
    """The SDK removed ExtractionInput.credential_guid after sunsetting it.

    The conformance release that ships the removal no longer lists the field in
    its template table, and its bundled SDK ledger records it 'sunset'.
    """
    from conformance.suite.checks._sdk_contract_mixins import (
        SDK_TEMPLATE_CONTRACT_FIELDS,
    )

    monkeypatch.setitem(
        SDK_TEMPLATE_CONTRACT_FIELDS,
        "ExtractionInput",
        tuple(
            f
            for f in SDK_TEMPLATE_CONTRACT_FIELDS["ExtractionInput"]
            if f.name != "credential_guid"
        ),
    )
    return _make_ledger(
        ContractField("ExtractionInput", "credential_guid", "str", "sunset")
    )


def _scan_with_sdk_ledger(
    tmp_path: Path,
    files: dict[str, str],
    ledger: ContractLedger,
    sdk_ledger: ContractLedger,
) -> list:
    paths: list[Path] = []
    for name, src in files.items():
        p = tmp_path / name
        p.write_text(src, encoding="utf-8")
        paths.append(p)
    return scan_contract_compat(paths, tmp_path, ledger, sdk_ledger=sdk_ledger)


def test_b005_sdk_retired_inherited_field_is_not_this_apps_break(
    tmp_path: Path, _sdk_retired_credential_guid: ContractLedger
) -> None:
    """The SDK deliberately retired a field the app only inherited.

    The app's ledger still records it 'active' because the generator refreshes
    status only while a field is live. The app did not remove it and cannot
    restore it; the SDK's own B005 run guards the template field.
    """
    ledger = _make_ledger(
        ContractField("DbtExtractInput", "credential_guid", "str", "active"),
        ContractField("DbtExtractInput", "app_name", "str", "active"),
    )
    findings = _scan_with_sdk_ledger(
        tmp_path, {"app.py": _SDK_TEMPLATE_INPUT}, ledger, _sdk_retired_credential_guid
    )
    assert "B005" not in active_ids(findings)


@pytest.mark.parametrize("sdk_retired", [True, False], ids=["sdk-sunset", "no-record"])
def test_b005_inherited_sdk_sunset_is_not_this_apps_skipped_deprecation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sdk_retired: bool
) -> None:
    """An inherited field the SDK marks 'sunset' is the SDK's to order.

    The app's ledger still says 'active' because the app's generator refuses the
    move; the SDK's own B005 run enforced active → deprecated → sunset there.
    Without the SDK ledger's 'sunset' record, the same state still fires.
    """
    from conformance.suite.checks._sdk_contract_mixins import (
        SDK_TEMPLATE_CONTRACT_FIELDS,
        SdkField,
    )

    monkeypatch.setitem(
        SDK_TEMPLATE_CONTRACT_FIELDS,
        "ExtractionInput",
        tuple(
            SdkField(f.name, f.canonical_type, "sunset")
            if f.name == "credential_guid"
            else f
            for f in SDK_TEMPLATE_CONTRACT_FIELDS["ExtractionInput"]
        ),
    )
    sdk_ledger = _make_ledger(
        *(
            [ContractField("ExtractionInput", "credential_guid", "str", "sunset")]
            if sdk_retired
            else []
        )
    )
    ledger = _make_ledger(
        ContractField("DbtExtractInput", "credential_guid", "str", "active")
    )
    findings = _scan_with_sdk_ledger(
        tmp_path, {"app.py": _SDK_TEMPLATE_INPUT}, ledger, sdk_ledger
    )
    assert ("B005" in active_ids(findings)) is not sdk_retired


_SDK_TASK_INPUT_APP = """\
from application_sdk.app import App, entrypoint
from application_sdk.contracts.base import Output
from application_sdk.templates.contracts.sql_metadata import {base}

class MyInput({base}):
    mine: str = ""

class MyApp(App):
    @entrypoint
    async def go(self, input: MyInput) -> Output:
        return Output()
"""


@pytest.mark.parametrize(
    ("base", "retired_on", "exempt"),
    [
        ("FetchTablesInput", "Input", True),
        ("ExtractionTaskInput", "Input", True),
        ("IncrementalExtractionInput", "ExtractionInput", True),
        ("FetchTablesInput", "Output", False),
    ],
)
def test_b005_sdk_retired_field_on_a_template_base_is_exempt(
    tmp_path: Path, base: str, retired_on: str, exempt: bool
) -> None:
    ledger = _make_ledger(ContractField("MyInput", "gone", "str", "active"))
    sdk_ledger = _make_ledger(ContractField(retired_on, "gone", "str", "sunset"))
    findings = _scan_with_sdk_ledger(
        tmp_path, {"app.py": _SDK_TASK_INPUT_APP.format(base=base)}, ledger, sdk_ledger
    )
    assert ("B005" not in active_ids(findings)) is exempt


def test_b005_sdk_retired_field_inherited_through_in_repo_base_is_exempt(
    tmp_path: Path, _sdk_retired_credential_guid: ContractLedger
) -> None:
    """An in-repo base between the contract and the SDK template changes nothing."""
    ledger = _make_ledger(
        ContractField("DbtExtractInput", "credential_guid", "str", "active")
    )
    findings = _scan_with_sdk_ledger(
        tmp_path,
        {"base.py": _SDK_RETIRED_BASE, "app.py": _SDK_RETIRED_VIA_BASE},
        ledger,
        _sdk_retired_credential_guid,
    )
    assert "B005" not in active_ids(findings)


def test_b005_app_declared_field_removed_still_fires_after_sdk_retirement(
    tmp_path: Path, _sdk_retired_credential_guid: ContractLedger
) -> None:
    """The exemption covers only what the SDK retired, not the app's own fields."""
    ledger = _make_ledger(
        ContractField("DbtExtractInput", "credential_guid", "str", "active"),
        ContractField("DbtExtractInput", "own_flag", "bool", "active"),
    )
    findings = _scan_with_sdk_ledger(
        tmp_path, {"app.py": _SDK_TEMPLATE_INPUT}, ledger, _sdk_retired_credential_guid
    )
    assert _contract_fields_reported(findings, "B005") == {"DbtExtractInput.own_flag"}


def test_b005_app_field_retyped_from_the_sdk_field_still_fires_after_retirement(
    tmp_path: Path, _sdk_retired_credential_guid: ContractLedger
) -> None:
    """Same name as the field the SDK retired, but the app's own type: the app's removal."""
    ledger = _make_ledger(
        ContractField("DbtExtractInput", "credential_guid", "int", "active")
    )
    findings = _scan_with_sdk_ledger(
        tmp_path, {"app.py": _SDK_TEMPLATE_INPUT}, ledger, _sdk_retired_credential_guid
    )
    assert _contract_fields_reported(findings, "B005") == {
        "DbtExtractInput.credential_guid"
    }


_NON_SDK_TEMPLATE_INPUT = _SDK_TEMPLATE_INPUT.replace(
    "from application_sdk.templates.contracts.sql_metadata import (\n"
    "    ExtractionInput,\n",
    "from thirdparty.models import ExtractionInput\n"
    "from application_sdk.templates.contracts.sql_metadata import (\n",
)


def test_b005_lookalike_base_from_a_non_sdk_module_is_not_exempt(
    tmp_path: Path, _sdk_retired_credential_guid: ContractLedger
) -> None:
    """A base named like an SDK contract but imported from elsewhere is not the SDK's."""
    assert "from thirdparty.models import ExtractionInput" in _NON_SDK_TEMPLATE_INPUT
    ledger = _make_ledger(
        ContractField("DbtExtractInput", "credential_guid", "str", "active")
    )
    findings = _scan_with_sdk_ledger(
        tmp_path,
        {"app.py": _NON_SDK_TEMPLATE_INPUT},
        ledger,
        _sdk_retired_credential_guid,
    )
    assert _contract_fields_reported(findings, "B005") == {
        "DbtExtractInput.credential_guid"
    }


def test_b005_third_party_base_is_not_resolved_through_a_same_named_repo_class(
    tmp_path: Path, _sdk_retired_credential_guid: ContractLedger
) -> None:
    """An in-repo ConnectorBase does not lend its SDK ancestry to a vendor's."""
    app = _SDK_RETIRED_VIA_BASE.replace(
        "from base import ConnectorBase", "from vendor.models import ConnectorBase"
    )
    assert "from vendor.models import ConnectorBase" in app
    ledger = _make_ledger(
        ContractField("DbtExtractInput", "credential_guid", "str", "active")
    )
    findings = _scan_with_sdk_ledger(
        tmp_path,
        {"base.py": _SDK_RETIRED_BASE, "app.py": app},
        ledger,
        _sdk_retired_credential_guid,
    )
    assert _contract_fields_reported(findings, "B005") == {
        "DbtExtractInput.credential_guid"
    }


def test_b005_in_repo_base_field_removed_still_fires(
    tmp_path: Path, _sdk_retired_credential_guid: ContractLedger
) -> None:
    """A field the app's own base declared is the app's change, SDK ancestor or not."""
    ledger = _make_ledger(
        ContractField("DbtExtractInput", "credential_guid", "str", "active"),
        ContractField("DbtExtractInput", "tenant_hint", "str", "active"),
    )
    findings = _scan_with_sdk_ledger(
        tmp_path,
        {"base.py": _SDK_RETIRED_BASE, "app.py": _SDK_RETIRED_VIA_BASE},
        ledger,
        _sdk_retired_credential_guid,
    )
    assert _contract_fields_reported(findings, "B005") == {
        "DbtExtractInput.tenant_hint"
    }


def test_b005_dropping_the_sdk_base_still_fires(
    tmp_path: Path, _sdk_retired_credential_guid: ContractLedger
) -> None:
    """Leaving the retiring template is the app's own removal of its fields."""
    ledger = _make_ledger(
        ContractField("DbtExtractInput", "credential_guid", "str", "active")
    )
    findings = _scan_with_sdk_ledger(
        tmp_path,
        {"app.py": _SDK_RETIRED_ON_PLAIN_INPUT},
        ledger,
        _sdk_retired_credential_guid,
    )
    assert _contract_fields_reported(findings, "B005") == {
        "DbtExtractInput.credential_guid"
    }


def test_b005_sdk_field_gone_without_sdk_sunset_still_fires(
    tmp_path: Path, _sdk_retired_credential_guid: ContractLedger
) -> None:
    """Only a retirement the SDK recorded as 'sunset' is excused."""
    unmarked = _make_ledger(
        ContractField("ExtractionInput", "credential_guid", "str", "active")
    )
    ledger = _make_ledger(
        ContractField("DbtExtractInput", "credential_guid", "str", "active")
    )
    findings = _scan_with_sdk_ledger(
        tmp_path, {"app.py": _SDK_TEMPLATE_INPUT}, ledger, unmarked
    )
    assert _contract_fields_reported(findings, "B005") == {
        "DbtExtractInput.credential_guid"
    }


_INPUT_BASED_APP = """\
from application_sdk.app import App, entrypoint
from application_sdk.contracts import Input, Output

class ReportsInput(Input):
    own_flag: bool = False

class ReportsOutput(Output):
    pass

class MyApp(App):
    @entrypoint
    async def extract(self, input: ReportsInput) -> ReportsOutput:
        pass
"""


@pytest.fixture
def _sdk_retired_workflow_slug(monkeypatch: pytest.MonkeyPatch) -> ContractLedger:
    """The SDK removed Input.workflow_slug after recording it 'sunset' (FND-3108)."""
    from conformance.suite.checks._sdk_contract_mixins import SDK_CONTRACT_BASE_FIELDS

    monkeypatch.setitem(
        SDK_CONTRACT_BASE_FIELDS,
        "Input",
        tuple(
            f for f in SDK_CONTRACT_BASE_FIELDS["Input"] if f.name != "workflow_slug"
        ),
    )
    return _make_ledger(ContractField("Input", "workflow_slug", "str", "sunset"))


def test_b005_sdk_retired_input_base_field_is_not_this_apps_break(
    tmp_path: Path, _sdk_retired_workflow_slug: ContractLedger
) -> None:
    """A contract built straight on ``Input`` is covered once the SDK ledger records ``Input``."""
    ledger = _make_ledger(
        ContractField("ReportsInput", "workflow_slug", "str", "active"),
        ContractField("ReportsInput", "own_flag", "bool", "active"),
    )
    findings = _scan_with_sdk_ledger(
        tmp_path, {"app.py": _INPUT_BASED_APP}, ledger, _sdk_retired_workflow_slug
    )
    assert "B005" not in active_ids(findings)


def test_b005_app_field_removed_from_input_based_contract_still_fires(
    tmp_path: Path, _sdk_retired_workflow_slug: ContractLedger
) -> None:
    """The ``Input`` exemption reaches only what the SDK retired on ``Input``."""
    ledger = _make_ledger(
        ContractField("ReportsInput", "workflow_slug", "str", "active"),
        ContractField("ReportsInput", "dropped_flag", "bool", "active"),
    )
    findings = _scan_with_sdk_ledger(
        tmp_path, {"app.py": _INPUT_BASED_APP}, ledger, _sdk_retired_workflow_slug
    )
    assert _contract_fields_reported(findings, "B005") == {"ReportsInput.dropped_flag"}


def test_b005_input_field_gone_without_sdk_sunset_still_fires(
    tmp_path: Path, _sdk_retired_workflow_slug: ContractLedger
) -> None:
    """Without the SDK's 'sunset' for ``Input``, the same removal is the app's break."""
    ledger = _make_ledger(
        ContractField("ReportsInput", "workflow_slug", "str", "active"),
    )
    findings = _scan_with_sdk_ledger(
        tmp_path,
        {"app.py": _INPUT_BASED_APP},
        ledger,
        _make_ledger(ContractField("Input", "workflow_slug", "str", "active")),
    )
    assert _contract_fields_reported(findings, "B005") == {"ReportsInput.workflow_slug"}


_SDK_BASE_SOURCE = """\
from pydantic import BaseModel

class Input(BaseModel):
    workflow_id: str = ""
"""


@pytest.mark.parametrize(
    ("relpath", "expected"),
    [
        ("application_sdk/contracts/base.py", {"Input.workflow_id"}),
        ("app/contracts.py", set()),
    ],
)
def test_sdk_contract_bases_are_ledger_contracts_only_where_the_sdk_declares_them(
    tmp_path: Path, relpath: str, expected: set[str]
) -> None:
    """The SDK's own scan guards ``Input`` like an entrypoint contract; a same-named app class is not one."""
    src = tmp_path / relpath
    src.parent.mkdir(parents=True)
    src.write_text(_SDK_BASE_SOURCE, encoding="utf-8")
    findings = scan_contract_compat(
        [src], tmp_path, _make_ledger(), sdk_ledger=_make_ledger()
    )
    assert _contract_fields_reported(findings, "B006") == expected


# ── Requiredness: no new required field, no optional becoming required ───────

_EP_REQUIRED = """\
from typing import Annotated
from pydantic import BaseModel, Field
from application_sdk.app import App

class MyInput(BaseModel):
    name: str = ""
    extra: {decl}

class MyApp(App):
    async def run(self, input: MyInput) -> None:
        pass
"""


def _scan_required(tmp_path: Path, decl: str, extra_row: ContractField | None) -> list:
    rows = [ContractField("MyInput", "name", "str", "active", False)]
    if extra_row is not None:
        rows.append(extra_row)
    return _scan(
        tmp_path, {"app.py": _EP_REQUIRED.format(decl=decl)}, _make_ledger(*rows)
    )


def _required_findings(findings: list) -> list:
    return [f for f in findings if f.rule_id == "B005" and "required" in f.message]


@pytest.mark.parametrize(
    "decl",
    [
        "str",
        "str | None",
        "str = Field()",
        "str = Field(...)",
        "str = Field(default=...)",
        'Annotated[str, Field(description="d")]',
    ],
)
def test_b005_new_required_field_on_existing_contract_fires(
    tmp_path: Path, decl: str
) -> None:
    """A field with no default added to a recorded contract fails, naming it.

    ``Optional`` does not help: Pydantic v2 requires any field without a
    default.  It fires before regeneration too, beside B006, since the
    generator records the field not-required and the finding would survive.
    """
    findings = _scan_required(tmp_path, decl, None)
    (finding,) = _required_findings(findings)
    assert "'MyInput.extra' is new and required" in finding.message
    assert "Give it a default" in finding.message
    assert "B006" in active_ids(findings)


@pytest.mark.parametrize(
    "decl",
    [
        'str = ""',
        "str | None = None",
        'str = Field(default="")',
        'str = Field("")',
        "list[str] = Field(default_factory=list)",
        'Annotated[str, Field(default="")]',
    ],
)
def test_b005_new_field_with_default_on_existing_contract_passes(
    tmp_path: Path, decl: str
) -> None:
    findings = _scan_required(tmp_path, decl, None)
    assert "B005" not in active_ids(findings)
    assert "B006" in active_ids(findings)


def test_b005_optional_field_becoming_required_fires(tmp_path: Path) -> None:
    """A ledger 'required: false' under a source with no default fails."""
    findings = _scan_required(
        tmp_path, "str", ContractField("MyInput", "extra", "str", "active", False)
    )
    (finding,) = _required_findings(findings)
    assert "'MyInput.extra' is required" in finding.message
    assert "records it as not required" in finding.message
    assert "B006" not in active_ids(findings)


@pytest.mark.parametrize(
    ("decl", "recorded"),
    [("str", True), ('str = ""', True), ('str = ""', False), ("str", None)],
    ids=["still-required", "relaxed", "still-optional", "unknown-v1-ledger"],
)
def test_b005_requiredness_that_callers_already_meet_passes(
    tmp_path: Path, decl: str, recorded: bool | None
) -> None:
    """Only not-required → required is a break; unknown is not checked."""
    findings = _scan_required(
        tmp_path, decl, ContractField("MyInput", "extra", "str", "active", recorded)
    )
    assert active_ids(findings) == []


def test_b005_new_contract_may_declare_required_fields(tmp_path: Path) -> None:
    """A contract the ledger does not record yet has no callers to break."""
    findings = _scan(
        tmp_path,
        {"app.py": _EP_REQUIRED.format(decl="str")},
        _make_ledger(ContractField("OtherInput", "x", "str", "active", False)),
    )
    assert "B005" not in active_ids(findings)
    assert "B006" in active_ids(findings)


def test_b005_new_required_field_suppressible(tmp_path: Path) -> None:
    findings = _scan_required(
        tmp_path, "str  # conformance: ignore[B005] no deployed callers yet", None
    )
    assert [f.suppressed for f in _required_findings(findings)] == [True]


_EP_REQUIRED_ALIASED = _EP_REQUIRED.replace(
    "from pydantic import BaseModel, Field",
    "from pydantic import BaseModel, Field as F",
)


@pytest.mark.parametrize(
    ("decl", "required"),
    [
        ("str = F()", True),
        ("str = F(...)", True),
        ('Annotated[str, F(description="d")]', True),
        ('str = F(default="")', False),
        ('Annotated[str, F(default="")]', False),
    ],
)
def test_b005_reads_field_imported_under_an_alias(
    tmp_path: Path, decl: str, required: bool
) -> None:
    """``from pydantic import Field as F`` makes ``F(...)`` a ``Field`` call."""
    findings = _scan(
        tmp_path,
        {"app.py": _EP_REQUIRED_ALIASED.format(decl=decl)},
        _make_ledger(ContractField("MyInput", "name", "str", "active", False)),
    )
    assert len(_required_findings(findings)) == int(required)


def test_b005_reads_field_alias_of_a_base_in_another_file(tmp_path: Path) -> None:
    """An inherited field reads ``Field`` through its own file's alias."""
    findings = _scan(
        tmp_path,
        {
            "base.py": (
                "from pydantic import BaseModel, Field as F\n\n"
                "class Base(BaseModel):\n"
                "    extra: str = F(...)\n"
            ),
            "app.py": (
                "from base import Base\n"
                "from application_sdk.app import App\n\n"
                "class MyInput(Base):\n"
                '    name: str = ""\n\n'
                "class MyApp(App):\n"
                "    async def run(self, input: MyInput) -> None:\n"
                "        pass\n"
            ),
        },
        _make_ledger(ContractField("MyInput", "name", "str", "active", False)),
    )
    (finding,) = _required_findings(findings)
    assert "'MyInput.extra' is new and required" in finding.message


def test_b005_first_own_field_on_a_fieldless_input_contract_fires(
    tmp_path: Path,
) -> None:
    """A contract with no fields of its own is still recorded, via ``Input``'s.

    The SDK refuses an entrypoint input that does not subclass ``Input``, so a
    recorded contract always has the inherited rows a regeneration wrote; its
    first own field is a new field on an existing contract.
    """
    findings = _scan(
        tmp_path,
        {
            "app.py": (
                "from application_sdk.contracts import Input\n"
                "from application_sdk.app import App\n\n"
                "class MyInput(Input):\n"
                "    extra: str\n\n"
                "class MyApp(App):\n"
                "    async def run(self, input: MyInput) -> None:\n"
                "        pass\n"
            )
        },
        _make_ledger(
            *(
                ContractField("MyInput", name, "str", "active", None)
                for name in (
                    "workflow_id",
                    "correlation_id",
                    "app_name",
                    "workflow_slug",
                )
            )
        ),
    )
    (finding,) = _required_findings(findings)
    assert "'MyInput.extra' is new and required" in finding.message


# ── Sibling entrypoint modules rebinding one shared name ──────────────────────
# Each pkl-generated entrypoint module ends with ``AppInputContract =
# <Entrypoint>AppInputContract``. An app importing it per module
# (``from app.generated.miner._input import AppInputContract as _Base``) was
# resolved by the bare name, i.e. by whichever module's rebinding registered
# first, so the ledger recorded the crawler's fields under ``MinerInput``. Once
# the app imported the classes explicitly, every one of them read as removed.

_GEN_CRAWLER = """\
class CrawlerAppInputContract:
    crawl_only: str = ""
    shared: str = ""

AppInputContract = CrawlerAppInputContract
"""

_GEN_MINER = """\
class MinerAppInputContract:
    mine_only: str = ""
    shared: str = ""

AppInputContract = MinerAppInputContract
"""

_CONTRACTS_REBOUND = """\
from app.generated.crawler._input import AppInputContract as _Crawler
from app.generated.miner._input import AppInputContract as _Miner

class CrawlerInput(_Crawler):
    pass

class MinerInput(_Miner):
    pass
"""

_CONTRACTS_EXPLICIT = """\
from app.generated.crawler._input import CrawlerAppInputContract as _Crawler
from app.generated.miner._input import MinerAppInputContract as _Miner

class CrawlerInput(_Crawler):
    pass

class MinerInput(_Miner):
    pass
"""

_APPS = """\
from application_sdk.app import App
from app.contracts import CrawlerInput, MinerInput

class Crawler(App):
    async def run(self, input: CrawlerInput) -> None:
        pass

class Miner(App):
    async def run(self, input: MinerInput) -> None:
        pass
"""


def _two_entrypoint_app(contracts: str, *, miner: str = _GEN_MINER) -> dict[str, str]:
    return {
        "app/__init__.py": "",
        "app/generated/__init__.py": "",
        "app/generated/crawler/__init__.py": "",
        "app/generated/crawler/_input.py": _GEN_CRAWLER,
        "app/generated/miner/__init__.py": "",
        "app/generated/miner/_input.py": miner,
        "app/contracts.py": contracts,
        "app/apps.py": _APPS,
    }


def _rows(contract: str, *names: str) -> list[ContractField]:
    return [ContractField(contract, n, "str", "active") for n in names]


def _write(tmp_path: Path, files: dict[str, str]) -> None:
    for name, src in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src, encoding="utf-8")


def test_the_generator_records_each_entrypoint_contract_with_its_own_fields(
    tmp_path: Path,
) -> None:
    from conformance.tools.generate_contract_ledger import build_ledger

    _write(tmp_path, _two_entrypoint_app(_CONTRACTS_REBOUND))
    ledger = build_ledger(tmp_path, ContractLedger(version=1, fields=[]))
    recorded = {(f.contract, f.field) for f in ledger.fields}
    assert ("MinerInput", "mine_only") in recorded
    assert ("MinerInput", "crawl_only") not in recorded
    assert ("CrawlerInput", "crawl_only") in recorded
    assert ("CrawlerInput", "mine_only") not in recorded


def test_the_generator_resolves_a_base_re_exported_by_the_entrypoint_package(
    tmp_path: Path,
) -> None:
    from conformance.tools.generate_contract_ledger import build_ledger

    files = _two_entrypoint_app(
        _CONTRACTS_REBOUND.replace(
            "app.generated.crawler._input", "app.generated.crawler"
        ).replace("app.generated.miner._input", "app.generated.miner")
    )
    files["app/generated/crawler/__init__.py"] = (
        "from ._input import AppInputContract\n"
    )
    files["app/generated/miner/__init__.py"] = "from ._input import AppInputContract\n"
    _write(tmp_path, files)
    ledger = build_ledger(tmp_path, ContractLedger(version=1, fields=[]))
    recorded = {(f.contract, f.field) for f in ledger.fields}
    assert ("MinerInput", "mine_only") in recorded
    assert ("MinerInput", "crawl_only") not in recorded
    assert ("CrawlerInput", "crawl_only") in recorded
    assert ("CrawlerInput", "mine_only") not in recorded


def test_the_generator_refuses_a_base_only_an_ambiguous_rebinding_names(
    tmp_path: Path,
) -> None:
    # `m.AppInputContract` reaches the class by its bare name, which both
    # entrypoint modules bind. The first rebinding parsed is a guess, and an
    # append-only ledger would keep a wrong one — so nothing is written.
    from conformance.tools.generate_contract_ledger import (
        AmbiguousContractBase,
        build_ledger,
    )

    contracts = """\
from app.generated.crawler import _input as c
from app.generated.miner import _input as m

class CrawlerInput(c.AppInputContract):
    pass

class MinerInput(m.AppInputContract):
    pass
"""
    _write(tmp_path, _two_entrypoint_app(contracts))
    with pytest.raises(AmbiguousContractBase, match="AppInputContract"):
        build_ledger(tmp_path, ContractLedger(version=1, fields=[]))


def test_b005_reports_a_ledger_polluted_by_the_old_resolution(
    tmp_path: Path,
) -> None:
    # A ledger written before per-module resolution holds the crawler's fields
    # under MinerInput. Nothing in the ledger or the source tells those rows
    # from a real removal, so B005 reports them; the one-time remedy is a
    # reviewed ledger PR deleting the rows (ledger-guard refuses the deletion,
    # so it merges by admin bypass).
    ledger = _make_ledger(
        *_rows("MinerInput", "crawl_only", "shared", "mine_only"),
        *_rows("CrawlerInput", "crawl_only", "shared"),
    )
    findings = _scan(tmp_path, _two_entrypoint_app(_CONTRACTS_EXPLICIT), ledger)
    assert [f.message.split("'")[1] for f in findings if f.rule_id == "B005"] == [
        "MinerInput.crawl_only"
    ]


def test_b005_reports_a_shared_field_removed_under_a_polluted_ledger(
    tmp_path: Path,
) -> None:
    miner_without_shared = _GEN_MINER.replace('    shared: str = ""\n', "")
    ledger = _make_ledger(
        *_rows("MinerInput", "crawl_only", "shared", "mine_only"),
        *_rows("CrawlerInput", "crawl_only", "shared"),
    )
    findings = _scan(
        tmp_path,
        _two_entrypoint_app(_CONTRACTS_EXPLICIT, miner=miner_without_shared),
        ledger,
    )
    reported = {f.message.split("'")[1] for f in findings if f.rule_id == "B005"}
    assert "MinerInput.shared" in reported


def test_b005_still_fires_on_a_field_genuinely_removed_from_that_contract(
    tmp_path: Path,
) -> None:
    ledger = _make_ledger(
        *_rows("MinerInput", "shared", "mine_only", "gone"),
        *_rows("CrawlerInput", "crawl_only", "shared"),
    )
    findings = _scan(tmp_path, _two_entrypoint_app(_CONTRACTS_EXPLICIT), ledger)
    assert [f.message.split("'")[1] for f in findings if f.rule_id == "B005"] == [
        "MinerInput.gone"
    ]


def test_b005_still_fires_on_a_shared_field_removed_when_the_ledger_is_clean(
    tmp_path: Path,
) -> None:
    # The miner drops `shared`, which the crawler still has. The ledger never
    # recorded the crawler's own field under MinerInput, so this is a removal.
    miner_without_shared = _GEN_MINER.replace('    shared: str = ""\n', "")
    ledger = _make_ledger(
        *_rows("MinerInput", "shared", "mine_only"),
        *_rows("CrawlerInput", "crawl_only", "shared"),
    )
    findings = _scan(
        tmp_path,
        _two_entrypoint_app(_CONTRACTS_EXPLICIT, miner=miner_without_shared),
        ledger,
    )
    assert [f.message.split("'")[1] for f in findings if f.rule_id == "B005"] == [
        "MinerInput.shared"
    ]


def test_b005_still_fires_when_a_misattributed_field_was_retyped(
    tmp_path: Path,
) -> None:
    ledger = _make_ledger(
        ContractField("MinerInput", "crawl_only", "int", "active"),
        *_rows("MinerInput", "shared", "mine_only"),
    )
    findings = _scan(tmp_path, _two_entrypoint_app(_CONTRACTS_EXPLICIT), ledger)
    assert "B005" in active_ids(findings)


# ── Sibling entrypoint modules each declaring one shared class name ───────────
# An older contract-toolkit generated ``class AppInputContract`` in every
# entrypoint's ``_input.py`` instead of a prefixed class plus a rebinding. A
# lookup by the bare name kept whichever declaration parsed first, so a
# contract based on the other one was resolved, and recorded in the
# append-only ledger, with the wrong fields.

_DECL_CRAWLER = """\
class AppInputContract:
    crawl_only: str = ""
    shared: str = ""
"""

_DECL_MINER = """\
class AppInputContract:
    mine_only: str = ""
    shared: int = 0
"""

_CONTRACTS_QUALIFIED = """\
from app.generated.crawler._input import AppInputContract as _Crawler
from app.generated.miner._input import AppInputContract as _Miner

class CrawlerInput(_Crawler):
    pass

class MinerInput(_Miner):
    pass
"""


def _declared_twice_app(contracts: str) -> dict[str, str]:
    files = _two_entrypoint_app(contracts)
    files["app/generated/crawler/_input.py"] = _DECL_CRAWLER
    files["app/generated/miner/_input.py"] = _DECL_MINER
    return files


def _recorded(tmp_path: Path) -> dict[tuple[str, str], str]:
    from conformance.tools.generate_contract_ledger import build_ledger

    ledger = build_ledger(tmp_path, ContractLedger(version=1, fields=[]))
    return {(f.contract, f.field): f.type for f in ledger.fields}


def _assert_each_contract_has_its_own_fields(recorded: dict) -> None:
    assert recorded[("MinerInput", "mine_only")] == "str"
    assert recorded[("MinerInput", "shared")] == "int"
    assert ("MinerInput", "crawl_only") not in recorded
    assert recorded[("CrawlerInput", "crawl_only")] == "str"
    assert recorded[("CrawlerInput", "shared")] == "str"
    assert ("CrawlerInput", "mine_only") not in recorded


def test_the_generator_resolves_a_duplicated_class_by_the_module_imported_from(
    tmp_path: Path,
) -> None:
    _write(tmp_path, _declared_twice_app(_CONTRACTS_QUALIFIED))
    _assert_each_contract_has_its_own_fields(_recorded(tmp_path))


def test_the_generator_follows_a_package_re_export_of_a_duplicated_class(
    tmp_path: Path,
) -> None:
    files = _declared_twice_app(
        _CONTRACTS_QUALIFIED.replace(
            "app.generated.crawler._input", "app.generated.crawler"
        ).replace("app.generated.miner._input", "app.generated.miner")
    )
    files["app/generated/crawler/__init__.py"] = (
        "from ._input import AppInputContract\n"
    )
    files["app/generated/miner/__init__.py"] = "from ._input import AppInputContract\n"
    _write(tmp_path, files)
    _assert_each_contract_has_its_own_fields(_recorded(tmp_path))


def test_the_generator_resolves_a_duplicated_class_inside_its_own_module(
    tmp_path: Path,
) -> None:
    # The one place the bare name is unambiguous is the module declaring it.
    files = _declared_twice_app(
        "from app.generated.crawler._input import CrawlerInput\n"
        "from app.generated.miner._input import MinerInput\n"
    )
    files["app/generated/crawler/_input.py"] = (
        _DECL_CRAWLER + "\nclass CrawlerInput(AppInputContract):\n    pass\n"
    )
    files["app/generated/miner/_input.py"] = (
        _DECL_MINER + "\nclass MinerInput(AppInputContract):\n    pass\n"
    )
    _write(tmp_path, files)
    _assert_each_contract_has_its_own_fields(_recorded(tmp_path))


@pytest.mark.parametrize(
    "contracts",
    [
        pytest.param(
            """\
from app.generated.crawler import _input as c
from app.generated.miner import _input as m

class CrawlerInput(c.AppInputContract):
    pass

class MinerInput(m.AppInputContract):
    pass
""",
            id="attribute-base",
        ),
        pytest.param(
            """\
from app.generated.crawler import _input as c
from app.generated.miner import _input as m

_Crawler = c.AppInputContract
_Miner = m.AppInputContract

class CrawlerInput(_Crawler):
    pass

class MinerInput(_Miner):
    pass
""",
            id="rebinding-of-the-bare-name",
        ),
    ],
)
def test_the_generator_refuses_a_duplicated_class_reached_by_its_bare_name(
    tmp_path: Path, contracts: str
) -> None:
    from conformance.tools.generate_contract_ledger import main

    _write(tmp_path, {"pyproject.toml": "", **_declared_twice_app(contracts)})
    out = tmp_path / "contract_schema.lock.json"
    with pytest.raises(SystemExit) as exc:
        main(["--repo", str(tmp_path), "--outfile", str(out)])
    assert exc.value.code == 2
    assert not out.exists()


def test_the_generator_refuses_two_entrypoint_contracts_sharing_a_class_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The ledger keys a contract by its bare class name, so two entrypoints
    # whose own contracts are both `AppInputContract` cannot be kept apart.
    from conformance.tools.generate_contract_ledger import main

    files = _declared_twice_app("")
    files["app/apps.py"] = """\
from application_sdk.app import App
from app.generated.crawler._input import AppInputContract as CrawlerContract
from app.generated.miner._input import AppInputContract as MinerContract

class Crawler(App):
    async def run(self, input: CrawlerContract) -> None:
        pass

class Miner(App):
    async def run(self, input: MinerContract) -> None:
        pass
"""
    _write(tmp_path, {"pyproject.toml": "", **files})
    out = tmp_path / "contract_schema.lock.json"
    with pytest.raises(SystemExit) as exc:
        main(["--repo", str(tmp_path), "--outfile", str(out)])
    assert exc.value.code == 2
    assert not out.exists()
    err = capsys.readouterr().err
    assert "'AppInputContract' is declared more than once" in err
    assert "app/generated/crawler/_input.py" in err
    assert "app/generated/miner/_input.py" in err


def test_b005_resolves_a_duplicated_class_by_the_module_imported_from(
    tmp_path: Path,
) -> None:
    # Read through the first declaration parsed, MinerInput carried the
    # crawler's `crawl_only` (B006: not in the ledger) and lost its own.
    ledger = _make_ledger(
        *_rows("CrawlerInput", "crawl_only", "shared"),
        *_rows("MinerInput", "mine_only"),
        ContractField("MinerInput", "shared", "int", "active"),
    )
    findings = _scan(tmp_path, _declared_twice_app(_CONTRACTS_QUALIFIED), ledger)
    assert not {"B005", "B006"} & set(active_ids(findings))


def test_b005_still_fires_on_a_field_removed_behind_a_duplicated_class(
    tmp_path: Path,
) -> None:
    ledger = _make_ledger(
        *_rows("CrawlerInput", "crawl_only", "shared"),
        *_rows("MinerInput", "mine_only", "gone"),
        ContractField("MinerInput", "shared", "int", "active"),
    )
    findings = _scan(tmp_path, _declared_twice_app(_CONTRACTS_QUALIFIED), ledger)
    assert [f.message.split("'")[1] for f in findings if f.rule_id == "B005"] == [
        "MinerInput.gone"
    ]


def test_the_generator_records_a_contract_that_subclasses_its_namesake(
    tmp_path: Path,
) -> None:
    # The app's contract subclasses the generated class under the same name;
    # only the subclass is the entrypoint's contract, so nothing is ambiguous.
    files = {
        "pyproject.toml": "",
        "app/__init__.py": "",
        "app/generated/__init__.py": "",
        "app/generated/_input.py": 'class AppInputContract:\n    generated: str = ""\n',
        "app/contracts.py": (
            "from app.generated._input import AppInputContract as _Generated\n\n"
            "class AppInputContract(_Generated):\n"
            '    own: str = ""\n'
        ),
        "app/apps.py": (
            "from application_sdk.app import App\n"
            "from app.contracts import AppInputContract\n\n"
            "class Connector(App):\n"
            "    async def run(self, input: AppInputContract) -> None:\n"
            "        pass\n"
        ),
    }
    _write(tmp_path, files)
    recorded = _recorded(tmp_path)
    assert ("AppInputContract", "own") in recorded
    assert ("AppInputContract", "generated") in recorded


def test_the_generator_ignores_an_unrelated_class_sharing_the_contracts_name(
    tmp_path: Path,
) -> None:
    # A same-named model elsewhere is not the entrypoint's contract, and its
    # fields were merged into the contract's ledger rows.
    files = {
        "app/__init__.py": "",
        "app/models.py": 'class LineageInput:\n    model_only: str = ""\n',
        "app/workflow.py": (
            "from application_sdk.app import App\n\n"
            "class LineageInput:\n"
            '    contract_only: str = ""\n\n'
            "class Lineage(App):\n"
            "    async def run(self, input: LineageInput) -> None:\n"
            "        pass\n"
        ),
    }
    _write(tmp_path, files)
    recorded = _recorded(tmp_path)
    assert ("LineageInput", "contract_only") in recorded
    assert ("LineageInput", "model_only") not in recorded


def test_the_generator_resolves_an_import_of_a_class_that_shadows_its_import(
    tmp_path: Path,
) -> None:
    # `from .base import Foo` then `class Foo(Foo)`: the module exports its own
    # class, the later binding, not the base it imported.
    files = {
        "app/__init__.py": "",
        "app/miner/__init__.py": "",
        "app/miner/base.py": 'class MinerBase:\n    base_only: str = ""\n',
        "app/miner/contract.py": (
            "from .base import MinerBase\n\n"
            "class MinerBase(MinerBase):\n"
            '    own: str = ""\n'
        ),
        "app/apps.py": (
            "from application_sdk.app import App\n"
            "from app.miner.contract import MinerBase as _Base\n\n"
            "class MinerInput(_Base):\n"
            "    pass\n\n"
            "class Miner(App):\n"
            "    async def run(self, input: MinerInput) -> None:\n"
            "        pass\n"
        ),
    }
    _write(tmp_path, files)
    recorded = _recorded(tmp_path)
    assert ("MinerInput", "own") in recorded
    assert ("MinerInput", "base_only") in recorded


def test_b005_ignores_an_unrelated_class_sharing_the_contracts_name(
    tmp_path: Path,
) -> None:
    # Only the declaration the entrypoint annotates is the contract: the
    # same-named model's field is not reported as missing from the ledger.
    files = {
        "app/__init__.py": "",
        "app/models.py": 'class LineageInput:\n    model_only: str = ""\n',
        "app/workflow.py": (
            "from application_sdk.app import App\n\n"
            "class LineageInput:\n"
            '    contract_only: str = ""\n\n'
            "class Lineage(App):\n"
            "    async def run(self, input: LineageInput) -> None:\n"
            "        pass\n"
        ),
    }
    findings = _scan(
        tmp_path, files, _make_ledger(*_rows("LineageInput", "contract_only"))
    )
    assert not {"B005", "B006"} & set(active_ids(findings))
