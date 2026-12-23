import os
import subprocess
import sys
from pathlib import Path

import msgspec
import pytest

from conformance.suite.checks.preflight._common import build_registry
from conformance.suite.checks.preflight._contracts import scan

IMPORTS = """from application_sdk.handler.base import Handler
from application_sdk.handler.contracts import PreflightInput, PreflightOutput, PreflightCheck
from application_sdk.errors import AuthError, FailureDetails
"""


def check(
    tmp_path: Path,
    body: str,
    extra: str = "",
    signature: str = "self, input: PreflightInput) -> PreflightOutput",
) -> list[str]:
    path = tmp_path / "handler.py"
    path.write_text(
        IMPORTS
        + extra
        + "\nclass H(Handler):\n    async def preflight_check("
        + signature
        + ":\n"
        + "\n".join("        " + line for line in body.splitlines())
        + "\n"
    )
    return [f.rule_id for f in scan(build_registry([path], tmp_path))]


def f007_messages(tmp_path: Path, body: str, extra: str = "") -> list[str]:
    path = tmp_path / "handler.py"
    path.write_text(
        IMPORTS
        + extra
        + "\nclass H(Handler):\n    async def preflight_check("
        + "self, input: PreflightInput) -> PreflightOutput"
        + ":\n"
        + "\n".join("        " + line for line in body.splitlines())
        + "\n"
    )
    return [
        f.message for f in scan(build_registry([path], tmp_path)) if f.rule_id == "F007"
    ]


@pytest.mark.parametrize("signature", ["self, input)", "self, input: dict) -> dict"])
def test_handler_contract_rejects_untyped(tmp_path: Path, signature: str) -> None:
    assert "F006" in check(tmp_path, "return None", signature=signature)


def test_handler_contract_alias(tmp_path: Path) -> None:
    assert (
        check(
            tmp_path,
            "return PreflightOutput(checks=[])",
            "from application_sdk.handler.contracts import PreflightInput as Request, PreflightOutput as Result\n",
            "self, input: Request) -> Result",
        )
        == []
    )


def test_handler_legacy_result(tmp_path: Path) -> None:
    assert "F006" in check(tmp_path, 'return {"success": True}')


@pytest.mark.parametrize("action", ["None", '"  "'])
def test_blank_failure_action(tmp_path: Path, action: str) -> None:
    assert "F007" in check(
        tmp_path,
        f'return PreflightOutput(checks=[PreflightCheck(passed=False, error=FailureDetails(message="Probe failed", suggested_action={action}))])',
    )


def test_missing_failure_action(tmp_path: Path) -> None:
    assert "F007" in check(
        tmp_path,
        'return PreflightOutput(checks=[PreflightCheck(passed=False, error=FailureDetails(message="Probe failed"))])',
    )


def test_inherited_action(tmp_path: Path) -> None:
    extra = 'class ProbeError(AuthError):\n    message: str = "Probe failed"\n    suggested_action: str = "Check the configured permission."\n'
    assert (
        check(
            tmp_path,
            "return PreflightOutput(checks=[PreflightCheck(passed=False, error=ProbeError().to_failure_details())])",
            extra,
        )
        == []
    )


def test_unknown_factory_action(tmp_path: Path) -> None:
    assert check(
        tmp_path,
        "return PreflightOutput(checks=[PreflightCheck(passed=False, error=external_factory())])",
    ) == ["F019"]


def test_expected_error_escapes(tmp_path: Path) -> None:
    assert "F008" in check(tmp_path, 'raise AuthError(message="Probe failed")')


def test_helper_error_escapes(tmp_path: Path) -> None:
    assert "F008" in check(
        tmp_path,
        "return probe()",
        'def probe():\n    raise AuthError(message="Probe failed")\n',
    )


def test_helper_error_converted(tmp_path: Path) -> None:
    assert "F008" not in check(
        tmp_path,
        "try:\n    return probe()\nexcept AuthError as exc:\n    return PreflightOutput(checks=[PreflightCheck(passed=False, error=exc.to_failure_details())])",
        'def probe():\n    raise AuthError(message="Probe failed")\n',
    )


def test_unrelated_raise_not_probe_failure(tmp_path: Path) -> None:
    assert "F008" not in check(tmp_path, 'raise RuntimeError("Unexpected invariant")')


def test_ready_failed_check(tmp_path: Path) -> None:
    assert "F009" in check(
        tmp_path,
        'return PreflightOutput(status="READY", checks=[PreflightCheck(passed=False, error=external_factory())])',
    )


def test_not_ready_successful_checks(tmp_path: Path) -> None:
    assert "F009" in check(
        tmp_path,
        'return PreflightOutput(status="NOT_READY", checks=[PreflightCheck(passed=True)])',
    )


def test_partial_failed_check_is_valid(tmp_path: Path) -> None:
    assert check(
        tmp_path,
        'return PreflightOutput(status="PARTIAL", checks=[PreflightCheck(passed=False, error=external_factory())])',
    ) == ["F019"]


def test_interactive_input_without_entrypoint_valid(tmp_path: Path) -> None:
    assert (
        check(
            tmp_path,
            "request = PreflightInput(credentials=[])\nreturn PreflightOutput(checks=[])",
        )
        == []
    )


def test_workflow_input_wrong_entrypoint(tmp_path: Path) -> None:
    path = tmp_path / "app.py"
    path.write_text(
        IMPORTS
        + 'from application_sdk.app import entrypoint\n@entrypoint(name="crawl")\nasync def crawl(input):\n    return PreflightInput(entrypoint="mine")\n'
    )
    assert [f.rule_id for f in scan(build_registry([path], tmp_path))] == ["F010"]


def test_workflow_input_correct_entrypoint(tmp_path: Path) -> None:
    path = tmp_path / "app.py"
    path.write_text(
        IMPORTS
        + 'from application_sdk.app import entrypoint\n@entrypoint(name="crawl")\nasync def crawl(input):\n    return PreflightInput(entrypoint="crawl")\n'
    )
    assert scan(build_registry([path], tmp_path)) == []


def test_imported_failure_inherits_missing_action(tmp_path: Path):
    errors = tmp_path / "failures.py"
    errors.write_text(
        "from application_sdk.errors import AuthError\nclass ProbeDenied(AuthError):\n    pass\n"
    )
    handler = tmp_path / "handler.py"
    handler.write_text(
        IMPORTS
        + 'from failures import ProbeDenied\nclass H(Handler):\n    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:\n        return PreflightOutput(status="not_ready", checks=[PreflightCheck(name="auth", passed=False, error=ProbeDenied(message="Permission denied").to_failure_details())])\n'
    )
    assert "F007" in {
        f.rule_id for f in scan(build_registry([errors, handler], tmp_path))
    }


def test_imported_classifier_raise_is_detected(tmp_path: Path):
    helper = tmp_path / "failures.py"
    helper.write_text(
        'from application_sdk.errors import DependencyUnavailableError\ndef classify():\n    raise DependencyUnavailableError(message="Try later")\n'
    )
    handler = tmp_path / "handler.py"
    handler.write_text(
        IMPORTS
        + "from failures import classify\nclass H(Handler):\n    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:\n        return classify()\n"
    )
    assert "F008" in {
        f.rule_id for f in scan(build_registry([helper, handler], tmp_path))
    }


def test_unrelated_exception_catch_does_not_hide_raise(tmp_path: Path):
    assert "F008" in check(
        tmp_path,
        'try:\n    raise AuthError(message="Denied")\nexcept ValueError:\n    return PreflightOutput(status="ready")',
    )


_PREP_ERROR = "from application_sdk.errors import InternalError\nclass PrepError(InternalError):\n    pass\n"


@pytest.mark.parametrize(
    "extra, raised, caught",
    [
        (
            _PREP_ERROR + "from application_sdk.errors import AppError\n",
            "PrepError",
            "AppError",
        ),
        (
            _PREP_ERROR + "from application_sdk.errors.base import AppError\n",
            "PrepError",
            "AppError",
        ),
        (
            "from application_sdk.errors import AppTimeoutError, TaskStalledError\n",
            "TaskStalledError",
            "AppTimeoutError",
        ),
        (
            "from application_sdk.errors import InvalidInputValueError\n",
            "InvalidInputValueError",
            "ValueError",
        ),
    ],
    ids=["app-leaf-AppError", "submodule-AppError", "sdk-category", "builtin-base"],
)
def test_sdk_ancestor_catch_converts_raise(tmp_path, extra, raised, caught):
    assert "F008" not in check(
        tmp_path,
        f'try:\n    raise {raised}(message="Failure")\nexcept {caught} as exc:\n    return PreflightOutput(checks=[PreflightCheck(passed=False, error=exc.to_failure_details())])',
        extra,
    )


def test_sdk_ancestor_catch_converts_helper_raise(tmp_path):
    assert "F008" not in check(
        tmp_path,
        "try:\n    return probe()\nexcept AppError as exc:\n    return PreflightOutput(checks=[PreflightCheck(passed=False, error=exc.to_failure_details())])",
        _PREP_ERROR
        + "from application_sdk.errors import AppError\n"
        + 'def probe():\n    raise PrepError(message="Failure")\n',
    )


@pytest.mark.parametrize("caught", ["AuthError", "InvalidInputError"])
def test_sdk_sibling_catch_does_not_hide_raise(tmp_path, caught):
    assert "F008" in check(
        tmp_path,
        f'try:\n    raise PrepError(message="Failure")\nexcept {caught}:\n    return PreflightOutput(status="ready")',
        _PREP_ERROR + "from application_sdk.errors import InvalidInputError\n",
    )


def test_sdk_error_ancestry_matches_runtime_mro():
    import application_sdk.errors as sdk_errors

    from conformance.suite.checks.preflight._contracts import sdk_error_ancestry

    for name in sdk_errors.__all__:
        cls = getattr(sdk_errors, name)
        if not (isinstance(cls, type) and issubclass(cls, BaseException)):
            continue
        expected = {
            f"application_sdk.errors.{base.__name__}"
            if base.__module__.startswith("application_sdk.errors")
            else base.__name__
            for base in cls.__mro__
            if base is not object
        }
        assert sdk_error_ancestry(f"application_sdk.errors.{name}") == expected, name


@pytest.mark.parametrize(
    "catch, raised", [("Exception", ""), ("AuthError as exc", "exc")]
)
def test_typed_failure_reraise(tmp_path, catch, raised):
    assert "F008" in check(
        tmp_path,
        f'try:\n    raise AuthError(message="Failure")\nexcept {catch}:\n    raise {raised}',
    )


@pytest.mark.parametrize(
    "name", ["ObjectStoreReadError", "DiskFullError", "SdrDiskFullError"]
)
def test_sdk_default_action_not_missing(tmp_path, name):
    assert "F007" not in check(
        tmp_path, f"raise {name}()", f"from application_sdk.errors import {name}\n"
    )


@pytest.mark.parametrize(
    "status",
    [
        '"partial"',
        '"PARTIAL"',
        "PreflightStatus.PARTIAL",
        '"partial" if degraded else "ready"',
        '"ready"',
    ],
)
def test_partial_verdict_has_no_preflight_rule(tmp_path, status):
    """No F-series rule reports a PARTIAL verdict — that belongs to B001.

    ``PreflightStatus.PARTIAL`` is deprecated in the SDK, and B001 reports an
    app reading a deprecated enum member fleet-wide from the deprecated-symbol
    manifest, carrying the SDK's own migration guidance.  A preflight-specific
    rule would put a second WARN on the same line, so the preflight series
    deliberately has none.  This pins that: the verdict alone produces no F
    finding.
    """
    assert check(tmp_path, f"return PreflightOutput(status={status}, checks=[])") == []


def findings(tmp_path: Path, body: str, extra: str = ""):
    """``check`` with the whole finding, for assertions on the message."""
    path = tmp_path / "handler.py"
    path.write_text(
        IMPORTS
        + extra
        + "\nclass H(Handler):\n    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:\n"
        + "\n".join("        " + line for line in body.splitlines())
        + "\n"
    )
    return scan(build_registry([path], tmp_path))


AGGREGATION = "checks = []\nchecks.append(PreflightCheck(name='auth', passed=True))\n"


def test_computed_aggregation_is_unresolved(tmp_path: Path) -> None:
    """The baseline the next test is measured against."""
    assert check(tmp_path, AGGREGATION + "return PreflightOutput(checks=checks)") == [
        "F019"
    ]


@pytest.mark.parametrize(
    "aggregation",
    [
        pytest.param("[*checks]", id="starred-copy"),
        pytest.param("[*checks, PreflightCheck(name='spec', passed=True)]", id="mixed"),
        pytest.param("(*checks,)", id="starred-tuple"),
        pytest.param("[*list(checks)]", id="starred-call"),
    ],
)
def test_list_display_does_not_clear_an_opaque_aggregation(
    tmp_path: Path, aggregation: str
) -> None:
    """A cosmetic rewrap is not a resolution.

    ``[*checks]`` is a semantically identical copy of ``checks``: the list has
    ``elts`` so the node-type gate is satisfied, but nothing downstream can read
    a role or a verdict out of the one ``Starred`` node.  If that cleared F019,
    two characters would buy a green rule while an honest restructure bought
    nothing, and the rule's fleet-wide signal would be worthless.
    """
    assert check(
        tmp_path, AGGREGATION + f"return PreflightOutput(checks={aggregation})"
    ) == ["F019"]


def test_opaque_row_names_the_element(tmp_path: Path) -> None:
    """The finding points at the opaque row, not at the whole call."""
    reported = [
        f
        for f in findings(
            tmp_path, AGGREGATION + "return PreflightOutput(checks=[*checks])"
        )
        if f.rule_id == "F019"
    ]
    assert len(reported) == 1
    assert "`*checks`" in reported[0].message


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            "row = PreflightCheck(name='auth', passed=True)\n"
            "return PreflightOutput(checks=[row])",
            id="single-binding",
        ),
        pytest.param(
            "return PreflightOutput(checks=[self._probe()])\n",
            id="method-returning-a-row",
        ),
        pytest.param(
            "return PreflightOutput(checks=[PreflightCheck(name='a', passed=True)"
            " if input else PreflightCheck(name='b', passed=True)])",
            id="conditional-row",
        ),
        pytest.param(
            "return PreflightOutput(checks=[probe()])",
            id="helper-returning-a-row",
        ),
    ],
)
def test_resolvable_rows_are_not_reported(tmp_path: Path, body: str) -> None:
    """The gate is resolvability, so every row the analysis can read stays clean."""
    extra = "def probe():\n    return PreflightCheck(name='auth', passed=True)\n"
    tail = (
        "\n    def _probe(self):\n"
        "        return PreflightCheck(name='auth', passed=True)\n"
    )
    path = tmp_path / "handler.py"
    path.write_text(
        IMPORTS
        + extra
        + "\nclass H(Handler):\n    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:\n"
        + "\n".join("        " + line for line in body.splitlines())
        + tail
    )
    assert [f.rule_id for f in scan(build_registry([path], tmp_path))] == []


def test_rebound_row_is_unresolved(tmp_path: Path) -> None:
    """Two assignments leave the value the list carries at runtime unknown."""
    assert check(
        tmp_path,
        "row = PreflightCheck(name='auth', passed=True)\n"
        "row = reconcile(row)\n"
        "return PreflightOutput(checks=[row])",
    ) == ["F019"]


def test_f007_message_names_the_sdk_error_and_its_audience(tmp_path):
    (message,) = f007_messages(
        tmp_path,
        'return PreflightOutput(checks=[PreflightCheck(passed=False, error=RateLimitedError(message="Throttled").to_failure_details())])',
        "from application_sdk.errors import RateLimitedError\n",
    )
    assert "RateLimitedError" in message
    assert "audience USER" in message
    assert "customer-facing" in message
    assert "Unresolved factory values" not in message


def test_f007_message_resolves_an_app_subclass_audience(tmp_path):
    extra = (
        "from application_sdk.errors import InternalError\n"
        'class ProbeError(InternalError):\n    message: str = "Probe failed"\n'
    )
    (message,) = f007_messages(
        tmp_path,
        "return PreflightOutput(checks=[PreflightCheck(passed=False, error=ProbeError().to_failure_details())])",
        extra,
    )
    assert "ProbeError" in message
    assert "audience APP_OWNER" in message
    assert "engineer-facing" in message


def test_f007_message_honours_an_audience_override(tmp_path):
    extra = (
        "from typing import ClassVar\n"
        "from application_sdk.errors import Audience, InternalError\n"
        "class ProbeError(InternalError):\n"
        "    audience: ClassVar[Audience] = Audience.PLATFORM\n"
        '    message: str = "Probe failed"\n'
    )
    (message,) = f007_messages(
        tmp_path,
        "return PreflightOutput(checks=[PreflightCheck(passed=False, error=ProbeError().to_failure_details())])",
        extra,
    )
    assert "audience PLATFORM" in message
    assert "operator" in message


def test_f007_message_keeps_internals_out(tmp_path):
    (message,) = f007_messages(
        tmp_path,
        'return PreflightOutput(checks=[PreflightCheck(passed=False, error=RateLimitedError(message="Throttled").to_failure_details())])',
        "from application_sdk.errors import RateLimitedError\n",
    )
    assert "exception text" in message


def test_sdk_error_audience_matches_runtime():
    import application_sdk.errors as sdk_errors

    from conformance.suite.checks.preflight._contracts import sdk_error_audience

    for name in sdk_errors.__all__:
        cls = getattr(sdk_errors, name)
        if not (isinstance(cls, type) and issubclass(cls, sdk_errors.AppError)):
            continue
        assert (
            sdk_error_audience(f"application_sdk.errors.{name}") == cls.audience.value
        ), name


def test_f007_full_description_names_each_audience_voice():
    from conformance.suite.rules.preflight import RULES

    (f007,) = [r for r in RULES if r.id == "F007"]
    for audience in ("USER", "APP_OWNER", "PLATFORM"):
        assert audience in f007.full_description
    assert "exception text" in f007.full_description


def test_f007_message_lists_every_missing_field(tmp_path):
    (message,) = f007_messages(
        tmp_path,
        "return PreflightOutput(checks=[PreflightCheck(passed=False, error=FailureDetails())])",
    )
    assert "message and suggested_action" in message
    assert "explanation" in message
    assert "engineer-facing" in message


@pytest.mark.parametrize(
    "audience",
    [
        pytest.param("audience=Audience.PLATFORM", id="enum-member"),
        pytest.param('audience="PLATFORM"', id="string-value"),
    ],
)
def test_f007_message_honours_a_failure_details_audience(tmp_path, audience):
    """FailureDetails coerces the enum's string value, so both spellings route alike."""
    (message,) = f007_messages(
        tmp_path,
        f"return PreflightOutput(checks=[PreflightCheck(passed=False, error=FailureDetails({audience}))])",
        "from application_sdk.errors import Audience\n",
    )
    assert "audience PLATFORM" in message
    assert "operator" in message


def test_f007_reports_each_failed_error_on_one_line(tmp_path):
    """Dedup keys on the error occurrence, so a single-line checks list loses no F007."""
    messages = f007_messages(
        tmp_path,
        "return PreflightOutput(checks=["
        "PreflightCheck(passed=False, error=RateLimitedError().to_failure_details()), "
        "PreflightCheck(passed=False, error=InternalError().to_failure_details())])",
        "from application_sdk.errors import InternalError, RateLimitedError\n",
    )
    assert len(messages) == 2
    assert any("RateLimitedError" in m for m in messages)
    assert any("InternalError" in m for m in messages)


# ---------------------------------------------------------------------------
# F008: a retryable, non-deprecated transient may be raised
# ---------------------------------------------------------------------------

# The gate's no-verdict path records a raise as an unverifiable source. A hard
# gate retries SOURCE_UNAVAILABLE and RATE_LIMITED and blocks only on the final
# attempt, and never blocks on TIMEOUT. A retryable leaf in one of those is
# "could not ask this time", not an expected failure escaping. The fail-open
# categories the gate deprecated (DEPENDENCY_UNAVAILABLE, RESOURCE_EXHAUSTED,
# CANCELLED) stay flagged, as does any raise whose category or retryability the
# detector cannot read.
_TRANSIENT_IMPORTS = (
    "from typing import ClassVar\n"
    "from application_sdk.errors import (\n"
    "    AppError, AppTimeoutError, CancelledError, DependencyUnavailableError,\n"
    "    FailureCategory, RateLimitedError, ResourceExhaustedError,\n"
    "    SourceUnavailableError,\n"
    ")\n"
)


@pytest.mark.parametrize(
    "extra, raised",
    [
        ("", 'SourceUnavailableError(message="Server restarting")'),
        ("", 'AppTimeoutError(message="Probe outran its budget")'),
        ("", 'RateLimitedError(message="429 Too Many Requests")'),
        (
            "class SourceRestartingError(SourceUnavailableError):\n"
            '    code: ClassVar[str] = "SOURCE_UNAVAILABLE_EXAMPLE_RESTART"\n',
            "SourceRestartingError()",
        ),
        ("", 'SourceUnavailableError(message="Server restarting", retryable=True)'),
    ],
    ids=[
        "sdk-source-unavailable",
        "sdk-timeout",
        "sdk-rate-limited",
        "app-leaf",
        "explicit-retryable",
    ],
)
def test_retryable_transient_raise_is_not_f008(
    tmp_path: Path, extra: str, raised: str
) -> None:
    assert "F008" not in check(tmp_path, f"raise {raised}", _TRANSIENT_IMPORTS + extra)


@pytest.mark.parametrize(
    "leaf",
    [
        "DependencyUnavailableError",
        "ResourceExhaustedError",
        "CancelledError",
    ],
)
def test_deprecated_fail_open_category_raise_is_f008(tmp_path: Path, leaf: str) -> None:
    assert "F008" in check(
        tmp_path, f'raise {leaf}(message="Blip")', _TRANSIENT_IMPORTS
    )


@pytest.mark.parametrize(
    "extra, raised",
    [
        ("", 'SourceUnavailableError(message="Down", retryable=False)'),
        (
            "class DefinitiveOutageError(SourceUnavailableError):\n"
            "    default_retryable: ClassVar[bool] = False\n",
            "DefinitiveOutageError()",
        ),
        (
            "class StoreBlipError(SourceUnavailableError):\n"
            "    category: ClassVar[FailureCategory] = FailureCategory.DEPENDENCY_UNAVAILABLE\n",
            "StoreBlipError()",
        ),
        (
            "class UnknownCategoryError(AppError):\n"
            "    category: ClassVar[FailureCategory] = pick_category()\n",
            "UnknownCategoryError()",
        ),
        ("", 'SourceUnavailableError(message="Down", retryable=flag)'),
    ],
    ids=[
        "explicit-not-retryable",
        "class-not-retryable",
        "category-overridden-to-deprecated",
        "unknown-category",
        "unknown-retryable",
    ],
)
def test_transient_raise_the_detector_cannot_clear_is_f008(
    tmp_path: Path, extra: str, raised: str
) -> None:
    assert "F008" in check(tmp_path, f"raise {raised}", _TRANSIENT_IMPORTS + extra)


# ---------------------------------------------------------------------------
# F008: a transient returned as a NOT_READY verdict (FND-4112)
# ---------------------------------------------------------------------------

_ACTION = 'suggested_action="Retry once the source answers."'


def _row(error: str, passed: str = "False") -> str:
    return f'PreflightCheck(name="auth", passed={passed}, error={error})'


@pytest.mark.parametrize(
    "extra, body",
    [
        (
            "",
            "return PreflightOutput(status=PreflightStatus.NOT_READY, checks=["
            + _row(
                f'SourceUnavailableError(message="No answer", {_ACTION}).to_failure_details()'
            )
            + "])",
        ),
        (
            "",
            "return PreflightOutput(status=PreflightStatus.NOT_READY, checks=["
            + _row(f'RateLimitedError(message="429", {_ACTION})')
            + "])",
        ),
        (
            "",
            f'blip = AppTimeoutError(message="Overran", {_ACTION})\n'
            "row = " + _row("blip.to_failure_details()") + "\n"
            "return PreflightOutput(status=PreflightStatus.NOT_READY, checks=[row])",
        ),
        (
            "class SourceRestartingError(SourceUnavailableError):\n"
            '    code: ClassVar[str] = "SOURCE_UNAVAILABLE_EXAMPLE_RESTART"\n'
            '    message: str = "Restarting"\n'
            '    suggested_action: str = "Retry once the source answers."\n',
            "return PreflightOutput(status=PreflightStatus.NOT_READY, checks=["
            + _row("SourceRestartingError().to_failure_details()")
            + ', PreflightCheck(name="tables", passed=True)])',
        ),
    ],
    ids=[
        "sdk-source-unavailable",
        "sdk-rate-limited",
        "bound-timeout",
        "app-leaf-with-passed-row",
    ],
)
def test_transient_returned_as_not_ready_verdict_is_f008(
    tmp_path: Path, extra: str, body: str
) -> None:
    assert "F008" in check(tmp_path, body, _VERDICT_IMPORTS + extra)


@pytest.mark.parametrize(
    "body",
    [
        # A transient on an advisory row of a READY output is the sanctioned shape.
        "return PreflightOutput(status=PreflightStatus.READY, checks=["
        + _row(f'SourceUnavailableError(message="No answer", {_ACTION})')
        + "])",
        # A definitive failure makes the verdict real; the transient row is context.
        "return PreflightOutput(status=PreflightStatus.NOT_READY, checks=["
        + _row(f'SourceUnavailableError(message="No answer", {_ACTION})')
        + ", "
        + _row(f'AuthError(message="Bad password", {_ACTION})')
        + "])",
        # A non-retryable SOURCE_UNAVAILABLE is not a raisable transient.
        "return PreflightOutput(status=PreflightStatus.NOT_READY, checks=["
        + _row(f'SourceUnavailableError(message="Gone", retryable=False, {_ACTION})')
        + "])",
        # A row the analysis cannot read clears the list.
        "return PreflightOutput(status=PreflightStatus.NOT_READY, checks=["
        + _row(f'SourceUnavailableError(message="No answer", {_ACTION})')
        + ", self.tables_row()])",
        # A later annotated rebinding replaces the transient: the value is unknown.
        f'error = RateLimitedError(message="429", {_ACTION})\n'
        f'error: AppError = AuthError(message="Bad password", {_ACTION})\n'
        "return PreflightOutput(status=PreflightStatus.NOT_READY, checks=["
        + _row("error.to_failure_details()")
        + "])",
        # So does a loop rebinding.
        f'error = RateLimitedError(message="429", {_ACTION})\n'
        "for error in candidates:\n"
        "    pass\n"
        "return PreflightOutput(status=PreflightStatus.NOT_READY, checks=["
        + _row("error")
        + "])",
    ],
    ids=[
        "ready-advisory",
        "definitive-failure-alongside",
        "not-retryable",
        "unresolved-row",
        "annotated-rebinding",
        "loop-rebinding",
    ],
)
def test_returned_transient_that_is_not_the_verdict_is_not_f008(
    tmp_path: Path, body: str
) -> None:
    assert "F008" not in check(tmp_path, body, _VERDICT_IMPORTS)


_VERDICT_IMPORTS = _TRANSIENT_IMPORTS + (
    "from application_sdk.handler.contracts import PreflightStatus\n"
)


def test_sdk_error_category_matches_runtime():
    import application_sdk.errors as sdk_errors

    from conformance.suite.checks.preflight._contracts import sdk_error_category

    for name in sdk_errors.__all__:
        cls = getattr(sdk_errors, name)
        if not (isinstance(cls, type) and issubclass(cls, sdk_errors.AppError)):
            continue
        assert sdk_error_category(f"application_sdk.errors.{name}") == (
            cls.category.name,
            cls.default_retryable,
        ), name


_MONOREPO_ROOT = Path(__file__).resolve().parents[3]

# Reads the gate policy from the monorepo's SDK source, not the installed
# package: this venv pins a published SDK that can predate the policy the
# mirror tracks, and the mirror must match the SDK it ships beside.
_GATE_POLICY_PROBE = """
import inspect
import msgspec

from application_sdk.execution._temporal import preflight_gate as gate

# F015 covers PR #3685's renames, the aliases on the v3.40.0 horizon. Other
# deprecations share _DEPRECATED_CONSTANTS (FND-4122's _preflight_outcome
# re-exports) on later horizons: they are self-contained notice strings, while
# a rename is a (replacement, why) pair that takes the factory's 3.40.0.
renamed_constants = {
    name
    for name, notice in gate._DEPRECATED_CONSTANTS.items()
    if isinstance(notice, tuple)
}
renamed_functions = {
    name
    for name, value in vars(gate).items()
    if inspect.isfunction(value)
    and value.__module__ == gate.__name__
    and "v3.40.0" in (getattr(value, "__deprecated__", None) or "")
}
print(msgspec.json.encode({
    "raisable_transient": sorted(
        c.name
        for c in gate.GATE_RETRIED_CATEGORIES
        | (gate.GATE_NEVER_BLOCKING_CATEGORIES - gate.DEPRECATED_FAIL_OPEN_CATEGORIES)
    ),
    "removed_gate_symbols": sorted(renamed_constants | renamed_functions),
}).decode())
"""


@pytest.fixture(scope="module")
def sdk_gate_policy() -> dict:
    env = {**os.environ, "PYTHONPATH": str(_MONOREPO_ROOT)}
    probe = subprocess.run(
        [sys.executable, "-c", _GATE_POLICY_PROBE],
        cwd=_MONOREPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return msgspec.json.decode(probe.stdout)


def test_raisable_transient_categories_match_the_gate(sdk_gate_policy: dict):
    from conformance.suite.checks.preflight._contracts import (
        RAISABLE_TRANSIENT_CATEGORIES,
    )

    assert RAISABLE_TRANSIENT_CATEGORIES == set(sdk_gate_policy["raisable_transient"])


def test_f015_symbols_match_the_gate_deprecated_aliases(sdk_gate_policy: dict):
    """F015 flags exactly the renamed gate symbols the SDK still serves as aliases.

    A symbol the SDK adds to its deprecated surface that F015 misses leaves an
    app on a removal deadline with no nudge; one F015 keeps after the SDK
    removed it flags an import that already fails.
    """
    from conformance.suite.checks.preflight import _lifetime

    assert _lifetime._DEPRECATED == set(sdk_gate_policy["removed_gate_symbols"])


_NUMBER_WORDS = {
    1: "one",
    2: "two",
    3: "three",
    4: "four",
    5: "five",
    6: "six",
    7: "seven",
    8: "eight",
    9: "nine",
    10: "ten",
    11: "eleven",
    12: "twelve",
}


def test_f015_rule_text_counts_the_gate_deprecated_aliases(sdk_gate_policy: dict):
    from conformance.suite.rules.preflight import RULES

    (rule,) = [r for r in RULES if r.id == "F015"]
    count = _NUMBER_WORDS[len(sdk_gate_policy["removed_gate_symbols"])]
    for text in (rule.canonical_reference, rule.rationale):
        assert f"{count} " in text, text
