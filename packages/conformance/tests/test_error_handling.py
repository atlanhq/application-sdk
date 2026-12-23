"""Tests for E-series error-handling checks (suite/checks/error_handling.py)."""

from __future__ import annotations

from pathlib import Path

import msgspec
import pytest

from conformance.suite.checks.error_handling import (
    BUILTIN_RAISES,
    LEAF_CLASSES,
    LEGACY_ATLAN_ERRORS,
    is_broad_suppress,
    is_builtin_raise,
    main,
    parse_ignore_directive,
    scan_text,
)
from conformance.suite.schema import SarifReport, derive_disposition, validate_sarif
from conformance.suite.schema.disposition import Disposition

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _findings(src: str) -> list[str]:
    """Return sorted rule_id list from scan_text."""
    return sorted(f.rule_id for f in scan_text(src, "fake.py"))


def _single(src: str, rule_id: str) -> None:
    """Assert exactly one finding with the given rule_id."""
    found = _findings(src)
    assert found == [rule_id], f"Expected [{rule_id}], got {found!r}\nSource:\n{src}"


def _none(src: str) -> None:
    """Assert no active (non-suppressed) findings."""
    active = [f for f in scan_text(src, "fake.py") if not f.suppressed]
    assert not active, (
        f"Expected no findings, got {[f.rule_id for f in active]!r}\nSource:\n{src}"
    )


def _suppressed(src: str, rule_id: str) -> None:
    """Assert the finding exists but is suppressed."""
    fs = scan_text(src, "fake.py")
    matching = [f for f in fs if f.rule_id == rule_id]
    assert matching, f"No {rule_id} finding at all"
    assert all(f.suppressed for f in matching), f"{rule_id} finding is not suppressed"


# ── parse_ignore_directive ────────────────────────────────────────────────────


def test_parse_directive_with_rule_ids() -> None:
    d = parse_ignore_directive("# conformance: ignore[E001,E002] some reason")
    assert d is not None
    assert d.rule_ids == frozenset({"E001", "E002"})
    assert d.justification == "some reason"


def test_parse_directive_without_rule_ids() -> None:
    d = parse_ignore_directive("# conformance: ignore intentional")
    assert d is not None
    assert d.rule_ids is None
    assert d.justification == "intentional"


def test_parse_directive_no_match() -> None:
    assert parse_ignore_directive("# just a normal comment") is None
    assert parse_ignore_directive("# type: ignore") is None


def test_parse_directive_bare_no_justification_rejected() -> None:
    # Bare directive with no justification text must NOT suppress — returns None.
    assert parse_ignore_directive("# conformance: ignore[E018]") is None
    assert parse_ignore_directive("# conformance: ignore[E001,E002]") is None
    assert parse_ignore_directive("# conformance: ignore") is None


def test_bare_directive_does_not_suppress() -> None:
    # A bare # conformance: ignore[E001] with no text leaves the finding active.
    src = """\
try:
    do_something()
except:  # conformance: ignore[E001]
    pass
"""
    active = [f for f in scan_text(src, "fake.py") if not f.suppressed]
    assert any(f.rule_id == "E001" for f in active), (
        "E001 should be active — bare directive without justification must not suppress"
    )


def test_parse_directive_case_insensitive() -> None:
    d = parse_ignore_directive("# CONFORMANCE: IGNORE[E003] ok")
    assert d is not None
    assert "E003" in (d.rule_ids or set())


# ── is_broad_suppress / is_builtin_raise truth tables ────────────────────────


@pytest.mark.parametrize(
    "src,expected",
    [
        ("suppress(Exception)", True),
        ("suppress(BaseException)", True),
        ("suppress(FileNotFoundError)", False),
        ("suppress(OSError, FileNotFoundError)", False),
        # contextlib.suppress(...) — _get_name returns the attr "suppress", so it IS matched
        ("contextlib.suppress(Exception)", True),
        ("contextlib.suppress(FileNotFoundError)", False),
    ],
)
def test_is_broad_suppress(src: str, expected: bool) -> None:
    import ast

    tree = ast.parse(src, mode="eval")
    assert isinstance(tree.body, ast.Call)
    assert is_broad_suppress(tree.body) == expected


@pytest.mark.parametrize(
    "src,expected",
    [
        ("raise ValueError('bad')", True),
        ("raise RuntimeError()", True),
        ("raise Exception('oops')", True),
        ("raise NotImplementedError()", True),
        ("raise OSError()", True),
        ("raise KeyError('k')", True),
        ("raise LookupError()", True),
        ("raise TypeError('t')", True),
        ("raise InternalError()", False),
        ("raise", False),  # bare re-raise has exc=None
    ],
)
def test_is_builtin_raise(src: str, expected: bool) -> None:
    import ast

    tree = ast.parse(src)
    raise_node = tree.body[0]
    assert isinstance(raise_node, ast.Raise)
    assert is_builtin_raise(raise_node) == expected


# ── E001 — BareExceptPass ─────────────────────────────────────────────────────


def test_p001_bare_except_pass() -> None:
    _single(
        """\
try:
    do_something()
except:
    pass
""",
        "E001",
    )


def test_p001_no_finding_typed_except_pass() -> None:
    # E002, not E001
    findings = _findings(
        """\
try:
    do_something()
except ValueError:
    pass
"""
    )
    assert "E001" not in findings


def test_p001_no_finding_bare_except_with_body() -> None:
    # E006, not E001
    findings = _findings(
        """\
try:
    do_something()
except:
    logger.warning("oops", exc_info=True)
"""
    )
    assert "E001" not in findings


# ── E002 — TypedExceptPass ────────────────────────────────────────────────────


def test_p002_typed_except_pass() -> None:
    _single(
        """\
try:
    connect()
except ConnectionError:
    pass
""",
        "E002",
    )


def test_p002_no_finding_with_logging() -> None:
    _none(
        """\
try:
    connect()
except ConnectionError:
    logger.debug("connection unavailable, skipping")
"""
    )


def test_p002_no_finding_with_raise() -> None:
    _none(
        """\
try:
    connect()
except ConnectionError:
    raise
"""
    )


# ── E003 — BroadContextlibSuppress ────────────────────────────────────────────


def test_p003_suppress_exception() -> None:
    _single(
        """\
from contextlib import suppress
with suppress(Exception):
    do_something()
""",
        "E003",
    )


def test_p003_suppress_base_exception() -> None:
    _single(
        """\
from contextlib import suppress
with suppress(BaseException):
    do_something()
""",
        "E003",
    )


def test_p003_no_finding_narrow_suppress() -> None:
    _none(
        """\
from contextlib import suppress
with suppress(FileNotFoundError):
    os.remove(path)
"""
    )


def test_p003_no_finding_multiple_narrow_types() -> None:
    _none(
        """\
from contextlib import suppress
with suppress(FileNotFoundError, PermissionError):
    os.remove(path)
"""
    )


# ── P004 — BroadExceptClause ──────────────────────────────────────────────────


def test_p004_broad_except_no_log() -> None:
    # P009 also fires (assignment-only body) — check P004 is present, not _single
    findings = _findings(
        """\
try:
    run()
except Exception:
    x = 1
"""
    )
    assert "E004" in findings


def test_p004_no_finding_with_exc_info() -> None:
    _none(
        """\
try:
    run()
except Exception:
    logger.error("failed", exc_info=True)
"""
    )


def test_p004_no_finding_with_exception_method() -> None:
    _none(
        """\
try:
    run()
except Exception:
    logger.exception("failed")
"""
    )


def test_p004_base_exception_flagged() -> None:
    findings = _findings(
        """\
try:
    run()
except BaseException:
    pass
"""
    )
    assert "E004" in findings or "E002" in findings  # E002 wins for pass-only body


def test_p004_tuple_containing_broad_type_flagged() -> None:
    # except (KeyError, Exception): body — the tuple contains a broad type, fires E004.
    findings = _findings(
        """\
try:
    run()
except (KeyError, Exception):
    x = 1
"""
    )
    assert "E004" in findings


def test_p004_tuple_all_narrow_types_no_finding() -> None:
    # except (KeyError, ValueError): — all narrow, must not fire E004.
    assert "E004" not in _findings(
        """\
try:
    run()
except (KeyError, ValueError):
    logger.error("failed", exc_info=True)
"""
    )


def test_p004_no_finding_when_reraised_chained() -> None:
    # Broad catch that translates-and-chains into a typed error preserves the
    # trace via `from e` — nothing is swallowed, so E004 must not fire.
    assert "E004" not in _findings(
        """\
try:
    run()
except Exception as e:
    raise MetadataFetchError("failed") from e
"""
    )


def test_p004_no_finding_when_bare_reraise() -> None:
    assert "E004" not in _findings(
        """\
try:
    run()
except Exception:
    cleanup()
    raise
"""
    )


def test_p004_no_finding_when_all_branches_reraise() -> None:
    # if/else where both branches raise → the handler always re-raises.
    assert "E004" not in _findings(
        """\
try:
    run()
except Exception as e:
    if isinstance(e, AppError):
        raise
    raise MetadataFetchError("failed") from e
"""
    )


def test_p004_no_finding_when_reraise_no_from() -> None:
    # `raise X(...)` with no `from` still preserves the trace (its ``.cause`` is
    # Python ``None``, not ``raise ... from None``), so E004 must not fire. The
    # missing explicit chaining is E016 (MissingExceptionChaining)'s concern.
    assert "E004" not in _findings(
        """\
try:
    run()
except Exception:
    raise MetadataFetchError("failed")
"""
    )


def test_p004_still_flags_reraise_from_none() -> None:
    # `raise ... from None` deliberately discards the original context/trace —
    # this is the trace-losing case E004 should still catch.
    assert "E004" in _findings(
        """\
try:
    run()
except Exception as e:
    raise MetadataFetchError("failed") from None
"""
    )


# ---------------------------------------------------------------------------
# E004 — severed-but-redacted re-raise (FND-2602)
#
# `raise X(...) from None` exists so a raw traceback cannot reach the sink when
# the frame holds a resolved credential.  Severing and *dropping* the cause is
# trace-loss; severing while the raised error carries the cause through a
# sanitizer is not.  Without this distinction E004's only escape (log through a
# sanitizer at warning/error) is exactly what L009 forbids, so a translate-and-
# sever handler could satisfy neither rule.
# ---------------------------------------------------------------------------


def test_p004_no_finding_when_severed_raise_redacts_cause() -> None:
    # atlan-openapi-app app/connector.py shape: the cause survives as a
    # redacted summary in the typed error's own message.
    assert "E004" not in _findings(
        """\
try:
    store = CloudStore.from_credentials(credential_data)
except Exception as exc:
    raise ObjectStoreCredentialError(
        message=f"credential was rejected: {sanitize_cause_repr(exc)}",
        field="openapi_credential",
    ) from None
"""
    )


_SDK_LEAF_PRELUDE = """\
from application_sdk.errors import SourceUnavailableError


class StoreTransientError(SourceUnavailableError):
    pass


"""


@pytest.mark.parametrize(
    "prelude, raised",
    [
        (_SDK_LEAF_PRELUDE, "StoreTransientError"),
        (
            "from application_sdk.errors import SourceUnavailableError\n",
            "SourceUnavailableError",
        ),
        (
            "from application_sdk.errors.leaves import SourceUnavailableError as Down\n",
            "Down",
        ),
        ("from application_sdk import errors\n", "errors.SourceUnavailableError"),
        (
            "import application_sdk.errors as sdk_errors\n",
            "sdk_errors.SourceUnavailableError",
        ),
        (
            "from application_sdk import errors\n\n\n"
            "class StoreTransientError(errors.SourceUnavailableError):\n    pass\n",
            "StoreTransientError",
        ),
    ],
    ids=[
        "local-leaf",
        "sdk-leaf",
        "sdk-submodule-alias",
        "module-attr",
        "module-alias",
        "local-leaf-attr-base",
    ],
)
def test_p004_no_finding_when_severed_raise_hands_the_cause_to_a_typed_error(
    prelude: str, raised: str
) -> None:
    # An SDK error given the caught exception as ``cause=`` carries it through
    # the SDK's own redaction: the wire envelope renders it with
    # sanitize_cause_repr, so ``from None`` severs only the raw traceback.
    assert "E004" not in _findings(
        prelude
        + f"""\
try:
    found = read_store(credential)
except Exception as exc:
    raise {raised}(message="store did not answer", cause=exc) from None
"""
    )


@pytest.mark.parametrize(
    "prelude",
    [
        "class StoreTransientError(Exception):\n"
        "    def __init__(self, message, cause):\n"
        '        super().__init__(f"{message}: {cause}")\n',
        "from app.errors import StoreTransientError\n",
        "",
        "from somewhere.errors import SourceUnavailableError\n\n\n"
        "class StoreTransientError(SourceUnavailableError):\n    pass\n",
    ],
    ids=[
        "app-class-on-exception",
        "unresolvable-import",
        "undefined-name",
        "lookalike-base",
    ],
)
def test_p004_still_flags_severed_cause_to_an_unproven_error(prelude: str) -> None:
    # Capitalisation is not proof of the SDK's redaction: an app error that
    # formats its cause raw would put a credential-bearing exception in the log.
    assert "E004" in _findings(
        prelude
        + """\
try:
    found = read_store(credential)
except Exception as exc:
    raise StoreTransientError(message="store did not answer", cause=exc) from None
"""
    )


def _scan_repo(tmp_path, files: dict[str, str], target: str) -> list[str]:
    from conformance.suite.checks.error_handling import scan_path

    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return sorted(f.rule_id for f in scan_path(tmp_path / target, tmp_path))


_SEVERED_HANDLER = """\
from app.errors import StoreTransientError


def probe(credential):
    try:
        return read_store(credential)
    except Exception as exc:
        raise StoreTransientError(message="store did not answer", cause=exc) from None
"""


@pytest.mark.parametrize("relative", [False, True])
def test_p004_resolves_an_sdk_leaf_defined_in_another_module(
    tmp_path, relative
) -> None:
    handler = _SEVERED_HANDLER.replace(
        "from app.errors", "from .errors" if relative else "from app.errors"
    )
    files = {
        "app/__init__.py": "",
        "app/errors.py": (
            "from application_sdk.errors import SourceUnavailableError\n\n\n"
            "class StoreTransientError(SourceUnavailableError):\n    pass\n"
        ),
        "app/handler.py": handler,
    }
    assert "E004" not in _scan_repo(tmp_path, files, "app/handler.py")


def test_p004_flags_an_app_error_in_another_module_not_on_the_sdk_chain(
    tmp_path,
) -> None:
    files = {
        "app/__init__.py": "",
        "app/errors.py": "class StoreTransientError(Exception):\n    pass\n",
        "app/handler.py": _SEVERED_HANDLER,
    }
    assert "E004" in _scan_repo(tmp_path, files, "app/handler.py")


@pytest.mark.parametrize(
    "raised",
    [
        'StoreTransientError(message="store did not answer", cause=str(exc))',
        'StoreTransientError(message="store did not answer", cause=previous)',
        'make_store_error(message="store did not answer", cause=exc)',
        'StoreTransientError(message="store did not answer", context=exc)',
    ],
    ids=["stringified-cause", "other-cause", "lowercase-factory", "other-keyword"],
)
def test_p004_still_flags_severed_raise_without_a_typed_cause(raised: str) -> None:
    assert "E004" in _findings(
        f"""\
def probe(previous):
    try:
        found = read_store(credential)
    except Exception as exc:
        raise {raised} from None
"""
    )


def test_p004_no_finding_when_severed_raise_uses_staged_redacted_local() -> None:
    # The redacted text may be built up over several statements before the
    # raise references it — the fixpoint in redaction_scope() resolves the chain.
    assert "E004" not in _findings(
        """\
try:
    run()
except Exception as exc:
    detail = sanitize_cause_repr(exc)
    message = f"credential was rejected: {detail}"
    raise ObjectStoreCredentialError(message) from None
"""
    )


def test_p004_no_finding_when_staged_redacted_local_is_annotated() -> None:
    # `detail: str = sanitize_cause_repr(exc)` binds exactly as a plain assign
    # does — an annotation must not cost the handler its exemption.
    assert "E004" not in _findings(
        """\
try:
    run()
except Exception as exc:
    detail: str = sanitize_cause_repr(exc)
    raise ObjectStoreCredentialError(detail) from None
"""
    )


def test_p004_still_flags_when_redacted_local_is_overwritten_before_raise() -> None:
    # Tracking is flow-sensitive: `detail` no longer holds the redacted cause by
    # the time the raise reads it, so the cause is dropped after all.
    assert "E004" in _findings(
        """\
try:
    run()
except Exception as exc:
    detail = sanitize_cause_repr(exc)
    detail = config
    raise ObjectStoreCredentialError(detail) from None
"""
    )


def test_p004_still_flags_when_only_one_branch_redacts_the_local() -> None:
    # A name is live at the raise only when *every* path into it redacted the
    # cause — here the else branch substitutes a constant.
    assert "E004" in _findings(
        """\
try:
    run()
except Exception as exc:
    if terse(exc):
        detail = sanitize_cause_repr(exc)
    else:
        detail = "unavailable"
    raise ObjectStoreCredentialError(detail) from None
"""
    )


def test_p004_no_finding_when_every_branch_redacts_the_local() -> None:
    # The converse of the above, so the branch join is pinned in both directions.
    assert "E004" not in _findings(
        """\
try:
    run()
except Exception as exc:
    if terse(exc):
        detail = redact(exc)
    else:
        detail = sanitize_cause_repr(exc)
    raise ObjectStoreCredentialError(detail) from None
"""
    )


def test_p004_still_flags_when_redacted_local_is_augmented_or_rebound() -> None:
    # `+=` folds in text that was never redacted; a `for` target rebinds the
    # name outright. Both drop it from the live set.
    for mutation in (
        "    detail += extra\n",
        "    for detail in parts:\n        note(detail)\n",
    ):
        assert "E004" in _findings(
            """\
try:
    run()
except Exception as exc:
    detail = sanitize_cause_repr(exc)
"""
            + mutation
            + """\
    raise ObjectStoreCredentialError(detail) from None
"""
        ), mutation


def test_p004_still_flags_when_loop_kills_the_local_on_a_later_iteration() -> None:
    # The loop body is iterated to a fixpoint: `detail` survives the first pass
    # (it reads the still-live `carrier`) but not the second.
    assert "E004" in _findings(
        """\
try:
    run()
except Exception as exc:
    detail = sanitize_cause_repr(exc)
    for part in parts:
        detail = carrier
        carrier = part
    raise ObjectStoreCredentialError(detail) from None
"""
    )


def test_p004_still_flags_severed_raise_redacting_a_different_value() -> None:
    # A sanitizer applied to something *other* than the caught exception does
    # not carry the cause out — the failure is still dropped.
    assert "E004" in _findings(
        """\
try:
    run()
except Exception as exc:
    raise ObjectStoreCredentialError(redact(config)) from None
"""
    )


def test_p004_still_flags_severed_raise_when_exception_is_unbound() -> None:
    # `except Exception:` binds no name, so nothing can be carried out redacted.
    assert "E004" in _findings(
        """\
try:
    run()
except Exception:
    raise ObjectStoreCredentialError(f"rejected: {sanitize_cause_repr(exc)}") from None
"""
    )


def test_p004_still_flags_swallowing_branch_before_severed_redacted_raise() -> None:
    # The redaction exemption applies to the raise, not to the handler: a path
    # that returns before reaching it still swallows.
    assert "E004" in _findings(
        """\
def f():
    try:
        run()
    except Exception as exc:
        if quiet(exc):
            return None
        raise ObjectStoreCredentialError(sanitize_cause_repr(exc)) from None
"""
    )


def test_p004_severed_redacted_raise_is_jointly_satisfiable_with_l009() -> None:
    """The FND-2602 deadlock: E004 and L009 must both clear on one handler.

    E004's sanitizer-log exemption only accepts warning/error/critical, which
    are exactly the levels L009 fires on before a raise.  A handler that severs
    and redacts instead of logging must therefore clear both rules with no log
    call at all — otherwise the app carries a permanent warning or a suppression.
    """
    from conformance.suite.checks.logging import scan_text as scan_logging

    src = """\
try:
    store = CloudStore.from_credentials(credential_data)
except Exception as exc:
    raise ObjectStoreCredentialError(
        message=f"credential was rejected: {sanitize_cause_repr(exc)}",
        field="openapi_credential",
    ) from None
"""
    assert "E004" not in _findings(src)
    assert "L009" not in {f.rule_id for f in scan_logging(src, "fake.py")}


def test_p004_still_flags_conditional_reraise_that_can_fall_through() -> None:
    # A raise guarded by `if` with no else can be skipped — the fall-through path
    # swallows, so E004 must still fire.
    assert "E004" in _findings(
        """\
try:
    run()
except Exception as e:
    if should_propagate(e):
        raise
    x = 1
"""
    )


def test_p004_still_flags_swallow_in_branch_before_reraise() -> None:
    # A branch that returns (swallows) before the trailing re-raise means not
    # every path re-raises — E004 must still fire.
    assert "E004" in _findings(
        """\
def f():
    try:
        run()
    except Exception as e:
        if quiet(e):
            return None
        raise AppError("f") from e
"""
    )


def test_p004_still_flags_from_none_in_branch_before_reraise() -> None:
    # A `raise ... from None` on a branch before the trailing re-raise discards
    # the trace on that path — E004 must still fire.
    assert "E004" in _findings(
        """\
try:
    run()
except Exception as e:
    if isinstance(e, TimeoutError):
        raise AppTimeout("t") from None
    raise AppError("f") from e
"""
    )


def test_p004_no_finding_when_benign_branch_then_reraise() -> None:
    # A branch that does work but does NOT early-exit still reaches the trailing
    # re-raise on every path — stays exempt (guards against over-firing).
    assert "E004" not in _findings(
        """\
try:
    run()
except Exception as e:
    if noisy(e):
        logger.info("context")
    raise AppError("f") from e
"""
    )


def test_p004_no_finding_when_break_controls_nested_loop() -> None:
    # `break` controls a loop nested inside the handler — it is loop control, not
    # a handler exit; the trailing re-raise still runs, so stay exempt.
    assert "E004" not in _findings(
        """\
try:
    run()
except Exception as e:
    for x in xs:
        if done(x):
            break
    raise AppError("f") from e
"""
    )


def test_p004_still_flags_return_inside_nested_loop() -> None:
    # `return` swallows the exception on some path regardless of loop nesting.
    assert "E004" in _findings(
        """\
def f():
    try:
        run()
    except Exception as e:
        for x in xs:
            if bad(x):
                return None
        raise AppError("f") from e
"""
    )


def test_p004_still_flags_continue_escaping_to_outer_loop() -> None:
    # `continue` at the handler's top level targets the loop OUTSIDE the handler,
    # skipping the trailing re-raise — a genuine swallow, must still fire.
    assert "E004" in _findings(
        """\
for item in items:
    try:
        run()
    except Exception as e:
        if skip(item):
            continue
        raise AppError("f") from e
"""
    )


def test_p004_still_flags_swallow_in_except_star_handler() -> None:
    # A `return` inside an `except*` handler (PEP 654, ast.TryStar — not an
    # ast.Try subclass) swallows before the trailing re-raise; must still fire.
    assert "E004" in _findings(
        """\
def f():
    try:
        run()
    except Exception as e:
        try:
            work()
        except* ValueError:
            return None
        raise AppError("f") from e
"""
    )


# ── E004 — typed-failure exemption (FND-2628) ────────────────────────────────


_PREFLIGHT_IMPORTS = (
    "from application_sdk.handler.base import Handler\n"
    "from application_sdk.handler.contracts import "
    "PreflightCheck, PreflightInput, PreflightOutput\n"
)


def _probe(level: str) -> str:
    """A preflight probe whose last-resort arm returns the failure as typed data."""
    return (
        _PREFLIGHT_IMPORTS + "class H(Handler):\n"
        "    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:\n"
        "        try:\n"
        "            count = await self._count_dashboards()\n"
        "        except Exception as exc:\n"
        f'            logger.{level}("dashboardCountCheck failed", exc_info=True)\n'
        "            return PreflightOutput(\n"
        "                checks=[\n"
        "                    PreflightCheck(\n"
        '                        name="dashboardCountCheck",\n'
        "                        passed=False,\n"
        "                        error=SourceUnavailableError(\n"
        '                            message="Failed to fetch dashboards.", cause=exc\n'
        "                        ).to_failure_details(),\n"
        "                    )\n"
        "                ]\n"
        "            )\n"
        "        return PreflightOutput(checks=[])\n"
    )


def _preflight_ids(root: Path, src: str) -> set[str]:
    from conformance.suite.checks.preflight import scan_all

    root.mkdir(parents=True, exist_ok=True)
    path = root / "h.py"
    path.write_text(src)
    return {f.rule_id for f in scan_all([path], root)}


def test_p004_typed_failure_return_is_jointly_satisfiable_with_f005(
    tmp_path: Path,
) -> None:
    """The FND-2628 deadlock: E004 and F005 must both clear on one probe.

    E004's log exemption accepts only warning/error/critical, and F005 forbids
    warning inside ``preflight_check`` — so no log level clears both, and
    narrowing the clause is wrong at the last-resort arm of a probe that
    deliberately fails closed.  The arm converts the exception into a typed
    failed-check row, so nothing is swallowed and neither rule has anything to
    report.
    """
    debug = _probe("debug")
    assert "E004" not in _findings(debug)
    assert "F005" not in _preflight_ids(tmp_path / "debug", debug)
    # The level is not the escape: the only levels E004's log exemption accepts
    # are exactly the one F005 forbids in this gate.
    assert "F005" in _preflight_ids(tmp_path / "warn", _probe("warning"))


def test_p004_no_finding_when_typed_failure_is_returned() -> None:
    # The exception leaves the frame as typed data — the same property a
    # cause-preserving re-raise has, so no log level decides its visibility.
    assert "E004" not in _findings(
        """\
def probe():
    try:
        run()
    except Exception as exc:
        logger.debug("probe failed", exc_info=True)
        return failed_check("probe", SourceUnavailableError(cause=exc), start)
"""
    )


def test_p004_no_finding_when_typed_failure_is_staged_across_statements() -> None:
    # The row is built over several statements before the return references it —
    # the fixpoint in typed_failure_scope() resolves the chain.
    assert "E004" not in _findings(
        """\
def probe():
    try:
        run()
    except Exception as exc:
        transient = transient_failure(exc)
        failure = transient if transient is not None else AuthError(cause=exc)
        check = PreflightCheck(name="auth", passed=False, error=failure.to_failure_details())
        return PreflightOutput(status=status, checks=[check])
"""
    )


def test_p004_no_finding_when_staged_row_is_returned_after_the_try() -> None:
    # The arm stages the row and lets the function's single trailing return hand
    # it back, so the cleanup that must run on every path stays in one place.
    assert "E004" not in _findings(
        """\
async def probe(self):
    client = None
    try:
        client = await self._client()
        return PreflightCheck(name="auth", passed=True), client
    except Exception as exc:
        logger.debug("auth failed", exc_info=True)
        check = self._failed_check("auth", SourceUnavailableError(cause=exc), start)
    if client is not None:
        await client.close()
    return check, None
"""
    )


def test_p004_no_finding_when_failure_row_is_appended_to_returned_checks() -> None:
    # The caught failure is preserved in a typed row inside the returned checks list.
    assert "E004" not in _findings(
        """\
async def probe():
    checks = []
    try:
        await connect()
    except Exception as exc:
        error = SourceUnavailableError(cause=exc)
        checks.append(
            PreflightCheck(
                name="connectivity",
                passed=False,
                error=error.to_failure_details(),
            )
        )
    return PreflightOutput(checks=checks)
"""
    )


def test_p004_no_finding_when_each_classified_row_reaches_returned_checks() -> None:
    # Branches may classify the caught error differently, but both typed rows
    # must be carried by the early or trailing PreflightOutput.
    assert "E004" not in _findings(
        """\
async def probe():
    checks = []
    try:
        await list_schemas()
    except Exception as exc:
        if is_connection_limit(exc):
            error = ConnectionLimitError(cause=exc)
            checks.append(PreflightCheck(name="schema", passed=False, error=error.to_failure_details()))
        else:
            error = SchemaAccessError(cause=exc)
            checks.append(PreflightCheck(name="schema", passed=False, error=error.to_failure_details()))
            return PreflightOutput(checks=checks)
    return PreflightOutput(checks=checks)
"""
    )


def test_p004_still_flags_untyped_row_appended_to_returned_checks() -> None:
    # Returning a check list is not enough: the row must carry the caught failure.
    assert "E004" in _findings(
        """\
async def probe():
    checks = []
    try:
        await connect()
    except Exception as exc:
        error = SourceUnavailableError(message="unavailable")
        checks.append(
            PreflightCheck(
                name="connectivity",
                passed=False,
                error=error.to_failure_details(),
            )
        )
    return PreflightOutput(checks=checks)
"""
    )


def test_p004_still_flags_typed_row_cleared_before_return() -> None:
    # A row removed before the output is returned is no longer inspectable.
    assert "E004" in _findings(
        """\
async def probe():
    checks = []
    try:
        await connect()
    except Exception as exc:
        error = SourceUnavailableError(cause=exc)
        checks.append(PreflightCheck(name="connectivity", passed=False, error=error.to_failure_details()))
        checks.clear()
    return PreflightOutput(checks=checks)
"""
    )


def test_p004_still_flags_typed_row_handed_to_an_opaque_sink() -> None:
    # A custom append method is not proven to preserve its argument in the output.
    assert "E004" in _findings(
        """\
class OpaqueBucket:
    def append(self, row):
        pass

async def probe():
    checks = OpaqueBucket()
    try:
        await connect()
    except Exception as exc:
        error = SourceUnavailableError(cause=exc)
        checks.append(PreflightCheck(name="connectivity", passed=False, error=error.to_failure_details()))
    return PreflightOutput(checks=checks)
"""
    )


def test_p004_no_finding_when_returned_checks_are_summarised_first() -> None:
    # Reading row attributes to pick a status keeps every staged row intact.
    assert "E004" not in _findings(
        """\
async def probe():
    checks: list[PreflightCheck] = []
    try:
        await connect()
    except Exception as exc:
        error = SourceUnavailableError(cause=exc)
        row = PreflightCheck(name="connectivity", passed=False, error=error.to_failure_details())
        checks.append(row)
    failed = any(not check.passed for check in checks)
    return PreflightOutput(status=failed, checks=checks, count=len(checks))
"""
    )


@pytest.mark.parametrize(
    "after_append",
    [
        pytest.param("removed = checks.pop()", id="assigned-pop"),
        pytest.param("rows = checks\n        rows.clear()", id="alias-cleared"),
        pytest.param("checks[0].error = None", id="slot-row-erased"),
        pytest.param(
            "checks[0] = PreflightCheck(name='ok', passed=True)", id="slot-replaced"
        ),
        pytest.param("del checks[0]", id="slot-deleted"),
        pytest.param("discard(checks)", id="opaque-call"),
        pytest.param(
            "for check in checks:\n            check.error = None", id="loop-row-erased"
        ),
    ],
)
def test_p004_still_flags_staged_row_that_may_be_dropped(after_append: str) -> None:
    # Any use that can remove or rewrite the staged row voids the list proof.
    assert "E004" in _findings(
        f"""\
async def probe():
    checks = []
    try:
        await connect()
    except Exception as exc:
        error = SourceUnavailableError(cause=exc)
        checks.append(PreflightCheck(name="connectivity", passed=False, error=error.to_failure_details()))
        {after_append}
    return PreflightOutput(checks=checks)
"""
    )


def test_p004_still_flags_staged_list_rebound_to_a_dropping_sink() -> None:
    # Rebinding the list in the handler means `append` is no longer list.append.
    assert "E004" in _findings(
        """\
async def probe():
    checks = []
    try:
        await connect()
    except Exception as exc:
        checks = DropAppendList()
        error = SourceUnavailableError(cause=exc)
        checks.append(PreflightCheck(name="connectivity", passed=False, error=error.to_failure_details()))
    return PreflightOutput(checks=checks)
"""
    )


def test_p004_still_flags_appended_row_erased_through_its_local() -> None:
    # The list holds the same object, so erasing it via `row` erases the staged row.
    assert "E004" in _findings(
        """\
async def probe():
    checks = []
    try:
        await connect()
    except Exception as exc:
        error = SourceUnavailableError(cause=exc)
        row = PreflightCheck(name="connectivity", passed=False, error=error.to_failure_details())
        checks.append(row)
        row.error = None
    return PreflightOutput(checks=checks)
"""
    )


def test_p004_still_flags_unbound_broad_catch_that_only_debug_logs() -> None:
    # A best-effort missing prefix is still a broad swallow without typed data.
    assert "E004" in _findings(
        """\
async def download_type():
    try:
        await storage_download()
    except Exception:
        logger.debug("type has no objects")
"""
    )


def test_p004_still_flags_debug_exc_info_without_typed_data() -> None:
    # DEBUG does not clear E004, even when it attaches a traceback.
    assert "E004" in _findings(
        """\
def safe_int(value):
    try:
        return convert(value)
    except Exception as exc:
        logger.debug("ignoring %s", exc, exc_info=True)
"""
    )


def test_p004_still_flags_typed_failure_returned_without_a_binding() -> None:
    # `except Exception:` names nothing, so nothing of the caught exception can
    # be carried out — the typed row below is about the probe, not the failure.
    assert "E004" in _findings(
        """\
def probe():
    try:
        run()
    except Exception:
        logger.debug("probe failed", exc_info=True)
        return failed_check("probe", SourceUnavailableError(message="unreachable"), start)
"""
    )


def test_p004_still_flags_untyped_handoff_of_the_caught_exception() -> None:
    # Handing the raw binding to a helper proves nothing about what it becomes,
    # and under a broad catch nothing about the binding's own type either.
    assert "E004" in _findings(
        """\
def probe():
    try:
        run()
    except Exception as exc:
        logger.debug("probe failed", exc_info=True)
        return failed_check("probe", exc, start)
"""
    )


def test_p004_still_flags_return_none_after_building_a_typed_failure() -> None:
    # Building the typed error and then returning a bare sentinel drops it.
    assert "E004" in _findings(
        """\
def probe():
    try:
        run()
    except Exception as exc:
        failure = SourceUnavailableError(cause=exc)
        return None
"""
    )


def test_p004_still_flags_bare_sentinel_return() -> None:
    assert "E004" in _findings(
        """\
def probe():
    try:
        run()
    except Exception as exc:
        logger.debug("probe failed", exc_info=True)
        return False
"""
    )


def test_p004_sanitizer_exemption_does_not_apply_at_debug() -> None:
    # The sanitizer exemption is a warning/error/critical exemption, like the
    # exc_info one.  A debug line through a redaction helper is invisible under
    # the customer's ERROR filter, so on its own it still swallows — which is
    # why error-handling.prose.md routes preflight arms to the typed return
    # rather than to a sanitized debug log (FND-2499).
    assert "E004" in _findings(
        """\
def probe():
    try:
        run()
    except Exception as exc:
        logger.debug("probe failed: %s", sanitize_cause_repr(exc))
        return None
"""
    )
    assert "E004" not in _findings(
        """\
def probe():
    try:
        run()
    except Exception as exc:
        logger.warning("probe failed: %s", sanitize_cause_repr(exc))
        return None
"""
    )


def test_p004_no_finding_when_module_helper_logs_redacted_caught_exception() -> None:
    # The helper forwards the received exception through a sanitizer on every
    # branch, even though the except handler itself contains no logger call.
    src = """\
def _report_failure(operation, problem, classification):
    if classification.audience == "owner":
        logger.error("%s failed: %s", operation, safe_traceback(problem))
    else:
        logger.error(
            "%s failed [%s]: %s",
            operation,
            classification.code,
            sanitize_cause_repr(problem),
        )


def probe():
    try:
        connect()
    except Exception as caught:
        classification = classify_failure(caught)
        _report_failure("authentication", caught, classification)
        return None
"""
    assert "E004" not in _findings(src)


def test_p004_no_finding_when_helper_log_disables_exc_info() -> None:
    # A provably falsy `exc_info` attaches no traceback; the sanitized message
    # remains the only form the failure leaves in.
    src = """\
def _report_failure(problem):
    logger.error("%s", safe_traceback(problem), exc_info=False)


def probe():
    try:
        connect()
    except Exception as caught:
        _report_failure(caught)
        return None
"""
    assert "E004" not in _findings(src)


@pytest.mark.parametrize(
    "src",
    [
        # A conditional exit before the helper can bypass the log. (A guard
        # that re-raises with the cause intact is not a bypass: see
        # test_p004_no_finding_when_a_raising_guard_precedes_the_helper.)
        """\
def _report_failure(operation, problem, classification):
    if classification.audience == "owner":
        logger.error("%s failed: %s", operation, safe_traceback(problem))
    else:
        logger.error("%s failed: %s", operation, sanitize_cause_repr(problem))


def probe():
    try:
        connect()
    except Exception as caught:
        classification = classify_failure(caught)
        if classification is None:
            return None
        _report_failure("query", caught, classification)
        return None
""",
        # Every helper branch needs a warning/error/critical log; DEBUG is not enough.
        """\
def _report_failure(operation, problem, classification):
    if classification.audience == "owner":
        logger.error("%s failed: %s", operation, safe_traceback(problem))
    else:
        logger.debug("%s failed: %s", operation, sanitize_cause_repr(problem))


def probe():
    try:
        connect()
    except Exception as caught:
        _report_failure("operation", caught, classify_failure(caught))
        return None
""",
        # The helper exposes the exception raw instead of redacting it.
        """\
def _report_failure(operation, problem):
    logger.error("%s failed: %s", operation, problem)


def probe():
    try:
        connect()
    except Exception as caught:
        _report_failure("operation", caught)
        return None
""",
        # A sanitizer in the helper is not enough when it is applied to a
        # different value than the caught exception.
        """\
def _report_failure(operation, problem, endpoint):
    logger.error(
        "%s failed: %s", operation, sanitize_cause_repr(endpoint)
    )


def probe():
    try:
        connect()
    except Exception as caught:
        _report_failure("operation", caught, endpoint)
        return None
""",
        # `exc_info` is a traceback switch: a truthy sanitized value still
        # attaches the raw active traceback, so it proves no redaction.
        """\
def _report_failure(problem):
    logger.error("failed", exc_info=safe_traceback(problem))


def probe():
    try:
        connect()
    except Exception as caught:
        _report_failure(caught)
        return None
""",
        # A sanitized message does not redact the raw traceback that a
        # truthy `exc_info` attaches alongside it.
        """\
def _report_failure(problem):
    logger.error("%s", safe_traceback(problem), exc_info=problem)


def probe():
    try:
        connect()
    except Exception as caught:
        _report_failure(caught)
        return None
""",
        """\
def _report_failure(problem):
    logger.error("%s", safe_traceback(problem), exc_info=True)


def probe():
    try:
        connect()
    except Exception as caught:
        _report_failure(caught)
        return None
""",
        # A walrus in an `if` test replaces the failure before the log.
        """\
def _report_failure(problem):
    if (problem := None):
        pass
    logger.error("%s", safe_traceback(problem))


def probe():
    try:
        connect()
    except Exception as caught:
        _report_failure(caught)
        return None
""",
        # A conditional module-level rebinding may replace the proven helper.
        """\
def _report_failure(problem):
    logger.error("%s", safe_traceback(problem))


if DISABLE_LOGGING:
    _report_failure = lambda problem: None


def probe():
    try:
        connect()
    except Exception as caught:
        _report_failure(caught)
        return None
""",
        # A positional-only parameter cannot be bound by keyword.
        """\
def _report_failure(problem, /):
    logger.error("%s", safe_traceback(problem))


def probe():
    try:
        connect()
    except Exception as caught:
        _report_failure(problem=caught)
        return None
""",
    ],
    ids=[
        "conditional-bypass",
        "helper-unaccepted-debug-branch",
        "raw-exception",
        "sanitizes-other-value",
        "sanitizer-in-exc-info",
        "sanitized-message-raw-exc-info",
        "sanitized-message-exc-info-true",
        "walrus-in-if-test",
        "conditional-module-rebinding",
        "positional-only-by-keyword",
    ],
)
def test_p004_still_flags_unproven_redacted_logging_helper(src: str) -> None:
    assert "E004" in _findings(src)


def test_p004_still_flags_row_built_by_a_lowercase_helper() -> None:
    # The classifier returns an AppError, but recognition is by construction
    # of a capitalised type: a lowercase helper wrapping a lowercase classifier
    # proves nothing.  Building the PreflightCheck inline is what clears it.
    helper = """\
def probe():
    try:
        run()
    except Exception as exc:
        return [_check("probe", started, error=classify_driver_error(exc))]
"""
    inline = """\
def probe():
    try:
        run()
    except Exception as exc:
        return [
            PreflightCheck(
                name="probe",
                passed=False,
                error=classify_driver_error(exc).to_failure_details(),
            )
        ]
"""
    assert "E004" in _findings(helper)
    assert "E004" not in _findings(inline)


def test_p004_no_finding_when_local_helper_returns_typed_failure() -> None:
    # The helper's return is inspectable in this module: the caught value flows
    # through classification into a typed check, whether returned directly or
    # staged in a value handed to the enclosing function's return.
    src = """\
def _build_failed_outcome(error):
    details = classify_failure(error)
    return Outcome(checks=[Check(name="connection", passed=False, error=details)])


def direct_probe():
    try:
        connect()
    except Exception as caught:
        return _build_failed_outcome(caught)


def staged_probe():
    try:
        connect()
    except Exception as caught:
        outcome = _build_failed_outcome(caught)
        return ProbeOutput(checks=outcome.checks)
"""
    findings = _findings(src)
    assert "E004" not in findings
    assert "E007" not in findings


def test_p004_still_flags_a_proven_helper_whose_result_an_opaque_call_consumes() -> (
    None
):
    # A proven helper nested inside a lowercase call does not reach the return:
    # ``discard`` may drop the typed result, so the handoff stays opaque.
    src = """\
def _build_failed_outcome(error):
    return Outcome(checks=[Check(name="connection", passed=False, error=classify_failure(error))])


def probe():
    try:
        connect()
    except Exception as caught:
        return discard(_build_failed_outcome(caught))
"""
    findings = _findings(src)
    assert "E004" in findings
    assert "E007" in findings


def test_p004_no_finding_when_a_typed_constructor_wraps_the_helper_result() -> None:
    # A class-like constructor keeps its arguments as part of the typed value.
    src = """\
def _build_failed_check(error):
    return Check(name="connection", passed=False, error=classify_failure(error))


def probe():
    try:
        connect()
    except Exception as caught:
        return ProbeOutput(checks=[_build_failed_check(caught)])
"""
    assert "E004" not in _findings(src)


def test_p004_still_flags_a_helper_whose_return_only_mentions_a_typed_constructor() -> (
    None
):
    # The helper's actual result is None: a constructor elsewhere in the return
    # expression proves nothing about what the caller receives.
    src = """\
def _build_failed_outcome(error):
    return (Outcome(error=error), None)[1]


def probe():
    try:
        connect()
    except Exception as caught:
        return _build_failed_outcome(caught)
"""
    findings = _findings(src)
    assert "E004" in findings
    assert "E007" in findings


def test_p004_still_flags_a_helper_name_an_enclosing_function_rebinds() -> None:
    # The call resolves to the outer local, not the module helper.
    src = """\
def _build_failed_outcome(error):
    return Outcome(error=classify_failure(error))


def make_probe(normalize):
    _build_failed_outcome = normalize

    def probe():
        try:
            connect()
        except Exception as caught:
            return _build_failed_outcome(caught)

    return probe
"""
    assert "E004" in _findings(src)


def test_p004_still_flags_a_helper_name_declared_nonlocal() -> None:
    src = """\
def _build_failed_outcome(error):
    return Outcome(error=classify_failure(error))


def make_probe():
    _build_failed_outcome = None

    def probe():
        nonlocal _build_failed_outcome
        try:
            connect()
        except Exception as caught:
            return _build_failed_outcome(caught)

    return probe
"""
    assert "E004" in _findings(src)


def test_p004_still_flags_a_helper_another_function_rebinds_with_global() -> None:
    # Any function in the module can swap the helper through ``global``, so its
    # summary is not a proof of what the call returns.
    src = """\
def _build_failed_outcome(error):
    return Outcome(error=classify_failure(error))


def install(replacement):
    global _build_failed_outcome
    _build_failed_outcome = replacement


def probe():
    try:
        connect()
    except Exception as caught:
        return _build_failed_outcome(caught)
"""
    assert "E004" in _findings(src)


def test_p004_still_flags_a_helper_reassigned_at_module_level() -> None:
    src = """\
def _build_failed_outcome(error):
    return Outcome(error=classify_failure(error))


_build_failed_outcome = normalize


def probe():
    try:
        connect()
    except Exception as caught:
        return _build_failed_outcome(caught)
"""
    assert "E004" in _findings(src)


def test_p004_no_finding_when_the_helper_returns_a_private_typed_class() -> None:
    # The evidence app's helper returns a module-private result class
    # (``_TargetOutcome``); a leading underscore does not make it less class-like.
    src = """\
def _connect_failed_outcome(flavor, label, e, *, operation="connect"):
    connect_error = classify_failure(e, operation=operation).to_failure_details()
    return _TargetOutcome(
        reachable=False,
        checks=[PreflightCheck(name="version", passed=False, error=connect_error)],
        message=f"{flavor} connection failed",
    )


async def preflight(flavor):
    try:
        targets = await discover(flavor)
    except Exception as e:
        outcome = _connect_failed_outcome(flavor, "", e, operation="discover targets")
        return PreflightOutput(checks=outcome.checks, message=outcome.message)
    return targets


async def probe(flavor, label):
    try:
        client = await build(flavor, label)
    except Exception as e:
        return _connect_failed_outcome(flavor, label, e)
    return client
"""
    findings = _findings(src)
    assert "E004" not in findings
    assert "E007" not in findings


def test_p004_still_flags_opaque_helper_handoff() -> None:
    # Passing the binding to a lowercase helper is not proof that its returned
    # value preserves the failure as typed data.
    assert "E004" in _findings(
        """\
def _opaque_outcome(error):
    return normalize(error)


def probe():
    try:
        connect()
    except Exception as caught:
        return _opaque_outcome(caught)
"""
    )


def test_p004_still_flags_helper_with_a_dropping_return_path() -> None:
    # A typed result on one branch is not enough when another branch returns a
    # bare sentinel instead of carrying the caught failure.
    assert "E004" in _findings(
        """\
def _sometimes_typed(error):
    if should_report(error):
        return Outcome(error=classify_failure(error))
    return None


def probe():
    try:
        connect()
    except Exception as caught:
        return _sometimes_typed(caught)
"""
    )


def test_p004_still_flags_unbound_exception_continue() -> None:
    # A broad handler with no binding cannot hand the caught exception to a
    # typed-result helper; continuing silently loses it.
    assert "E004" in _findings(
        """\
def probe(items):
    for item in items:
        try:
            inspect(item)
        except Exception:
            continue
"""
    )


def test_p004_still_flags_typed_row_appended_inside_a_loop() -> None:
    # A loop-body arm falls off its end into the next iteration, so the row
    # staged in `checks` is never provably returned from the handler; moving
    # the probe into a helper that returns its row is the provable shape.
    loop = """\
def probe(subchecks):
    checks = []
    for sub in subchecks:
        try:
            run(sub)
        except Exception as exc:
            checks.append(PreflightCheck(name=sub, passed=False, error=Err(cause=exc)))
    return checks
"""
    helper = """\
def run_subcheck(sub):
    try:
        run(sub)
    except Exception as exc:
        return PreflightCheck(name=sub, passed=False, error=Err(cause=exc))
    return PreflightCheck(name=sub, passed=True)
"""
    assert "E004" in _findings(loop)
    assert "E004" not in _findings(helper)


def test_p004_still_flags_swallowing_path_before_the_typed_return() -> None:
    # One branch returns the row, the other swallows — not every exit carries it.
    assert "E004" in _findings(
        """\
def probe():
    try:
        run()
    except Exception as exc:
        if quiet(exc):
            return None
        return failed_check("probe", SourceUnavailableError(cause=exc), start)
"""
    )


def test_p004_still_flags_staged_row_that_is_never_returned() -> None:
    # The row is staged and then dropped: the handler falls through and the
    # function returns something else.
    assert "E004" in _findings(
        """\
def probe():
    try:
        run()
    except Exception as exc:
        check = failed_check("probe", SourceUnavailableError(cause=exc), start)
    return None
"""
    )


def test_p004_still_flags_staged_row_swallowed_on_a_branch_after_the_try() -> None:
    # One arm below the `try` hands the row back, the other returns None — the
    # staged row is not what the function hands back on every path.
    assert "E004" in _findings(
        """\
def probe():
    try:
        run()
    except Exception as exc:
        check = failed_check("probe", SourceUnavailableError(cause=exc), start)
    if cond:
        return check
    return None
"""
    )


def test_p004_still_flags_staged_row_rebound_after_the_try() -> None:
    # The name is reassigned below the handler, so the return hands back
    # something else entirely.
    assert "E004" in _findings(
        """\
def probe():
    try:
        run()
    except Exception as exc:
        check = failed_check("probe", SourceUnavailableError(cause=exc), start)
    check = None
    return check
"""
    )


def test_p004_still_flags_staged_row_when_the_try_sits_in_a_loop() -> None:
    # A `try` inside a loop changes what "after" means — the next iteration can
    # overwrite the row before any return is reached, so the shape is not
    # modelled and the handler has to prove itself some other way.
    assert "E004" in _findings(
        """\
def probe():
    for item in items:
        try:
            run(item)
        except Exception as exc:
            check = failed_check("probe", SourceUnavailableError(cause=exc), start)
    return check
"""
    )


def test_p004_still_flags_staged_row_when_a_continue_skips_the_later_return() -> None:
    # The `try` sits in an `if` inside a loop: `continue` skips the loop-body
    # `return` entirely, and the function then falls off with an implicit None.
    # The walk must reject the loop owner before the appended sibling `return`
    # makes the concatenated suffix read as always-exiting.
    assert "E004" in _findings(
        """\
def probe():
    for item in items:
        if cond(item):
            try:
                run(item)
            except Exception as exc:
                check = failed_check("probe", SourceUnavailableError(cause=exc), start)
            continue
        return check
"""
    )


def test_p004_still_flags_staged_row_when_a_break_skips_the_later_return() -> None:
    # Same composition with `break` — it leaves the loop past the `return`.
    assert "E004" in _findings(
        """\
def probe():
    for item in items:
        if cond(item):
            try:
                run(item)
            except Exception as exc:
                check = failed_check("probe", SourceUnavailableError(cause=exc), start)
            break
        return check
"""
    )


def test_p004_still_flags_staged_row_when_a_continue_escapes_through_a_with() -> None:
    # The `with` between the handler and the loop is walked through, so the
    # loop-owner check alone would not catch this: the `continue` at the
    # handler's own depth is what leaves the chain past the return.
    assert "E004" in _findings(
        """\
def probe():
    for item in items:
        with lock:
            try:
                run(item)
            except Exception as exc:
                check = failed_check("probe", SourceUnavailableError(cause=exc), start)
            if cond:
                continue
            return check
"""
    )


def test_p004_no_finding_when_staged_row_is_returned_after_a_nested_try() -> None:
    # The probe's `try` sits in an outer `try` body (the outer one owns the
    # `finally` that closes the client) — the outer body runs in sequence after
    # the inner construct, so the trailing return is genuinely reached.
    assert "E004" not in _findings(
        """\
async def preflight_check(self, input):
    client = SQLClient()
    try:
        try:
            result = await client.get_results(sql)
            tables_check = PreflightCheck(name="connectivity", passed=True)
        except Exception as e:
            logger.debug("connectivity check failed", exc_info=True)
            listing_failure = TableListingError(cause=e)
            tables_check = PreflightCheck(
                name="connectivity",
                passed=False,
                error=listing_failure.to_failure_details(),
            )
        return PreflightOutput(status=status, checks=[tables_check])
    finally:
        await client.close()
"""
    )


def test_p004_no_finding_when_loop_control_stays_inside_the_trailing_segment() -> None:
    # A `break` for a loop nested in the trailing statements is ordinary loop
    # control — it does not leave the chain, so the return still carries.
    assert "E004" not in _findings(
        """\
def probe():
    try:
        run()
    except Exception as exc:
        check = failed_check("probe", SourceUnavailableError(cause=exc), start)
    for x in xs:
        if done(x):
            break
    return check
"""
    )


def test_p004_no_finding_when_staged_row_is_returned_from_the_enclosing_if() -> None:
    # The fall-through leaves the `try` and then the `if` arm it sits in; the
    # segments are collected outwards until one is guaranteed to exit.
    assert "E004" not in _findings(
        """\
def probe():
    if enabled:
        try:
            run()
        except Exception as exc:
            check = failed_check("probe", SourceUnavailableError(cause=exc), start)
        cleanup()
        return check
    return failed_check("probe", DisabledError(), start)
"""
    )


def test_p004_still_flags_typed_return_escaped_by_an_outer_continue() -> None:
    # `continue` at the handler's top level targets the loop outside the handler,
    # skipping the return that would have carried the failure out.
    assert "E004" in _findings(
        """\
def probe():
    for item in items:
        try:
            run(item)
        except Exception as exc:
            if skip(item):
                continue
            return failed_check("probe", SourceUnavailableError(cause=exc), start)
"""
    )


# ── P005 — ExceptBlockMissingExcInfo ─────────────────────────────────────────


def test_p005_warning_without_exc_info() -> None:
    _single(
        """\
try:
    run()
except ValueError as e:
    logger.warning("failed: something went wrong")
""",
        "E005",
    )


def test_p005_error_without_exc_info() -> None:
    _single(
        """\
try:
    run()
except ValueError as e:
    logger.error("failed")
""",
        "E005",
    )


def test_p005_no_finding_exc_info_true() -> None:
    _none(
        """\
try:
    run()
except ValueError:
    logger.warning("failed", exc_info=True)
"""
    )


def test_p005_no_finding_logger_exception() -> None:
    _none(
        """\
try:
    run()
except ValueError:
    logger.exception("failed")
"""
    )


# ── P006 — BareExceptWithBody ─────────────────────────────────────────────────


def test_p006_bare_except_with_body() -> None:
    # P005 also fires (warning without exc_info) — check P006 is present
    findings = _findings(
        """\
try:
    do_something()
except:
    logger.warning("failed")
"""
    )
    assert "E006" in findings


def test_p006_no_finding_typed_except() -> None:
    _none(
        """\
try:
    do_something()
except Exception:
    logger.warning("failed", exc_info=True)
"""
    )


# ── P007 — ErrorToReturnValue ─────────────────────────────────────────────────


def test_p007_return_none_without_log() -> None:
    _single(
        """\
def get_value():
    try:
        return fetch()
    except KeyError:
        return None
""",
        "E007",
    )


@pytest.mark.parametrize("sentinel", ["None", "[]", "{}", "()", '""', "dict()"])
def test_p007_broad_catch_that_logs_then_returns_a_sentinel(sentinel: str) -> None:
    # Logging leaves a trace in the log, not in the result: the caller still
    # cannot tell the failure from a genuine empty value.
    src = f"""\
def get_tables():
    try:
        return fetch()
    except Exception:
        logger.warning("fetch failed", exc_info=True)
        return {sentinel}
"""
    _single(src, "E007")


def test_p007_no_finding_after_durable_residual_record() -> None:
    # The tolerated failure is written to the durable residual trail, not just
    # logged, before the item's None.
    _none(
        """\
from service.residuals import record_residual_failure

def fetch_item(output_path, item_id):
    try:
        return load_item(item_id)
    except Exception:
        logger.warning("item fetch failed", exc_info=True)
        record_residual_failure(
            output_path, "item_fetch_failed", record_id=item_id
        )
        return None
"""
    )


def test_p007_no_finding_after_awaited_offloaded_residual_record() -> None:
    _none(
        """\
from application_sdk.execution.heartbeat import run_in_thread
from service.residuals import record_residual_failure

async def fetch_item(output_path, item_id):
    try:
        return await load_item(item_id)
    except Exception:
        logger.warning("item fetch failed", exc_info=True)
        await run_in_thread(
            record_residual_failure,
            output_path,
            "item_fetch_failed",
            record_id=item_id,
        )
        return None
"""
    )


def test_p007_still_flags_unawaited_offloaded_residual_record() -> None:
    src = """\
from application_sdk.execution.heartbeat import run_in_thread
from service.residuals import record_residual_failure

async def fetch_item(output_path, item_id):
    try:
        return await load_item(item_id)
    except Exception:
        logger.warning("item fetch failed", exc_info=True)
        run_in_thread(
            record_residual_failure,
            output_path,
            "item_fetch_failed",
            record_id=item_id,
        )
        return None
"""
    _single(src, "E007")


def test_p007_still_flags_offload_through_parameter_shadowing_run_in_thread() -> None:
    # The parameter, not the SDK import, is what the handler awaits: a caller
    # can inject a no-op, so the residual record is not proven written.
    src = """\
from application_sdk.execution.heartbeat import run_in_thread
from service.residuals import record_residual_failure

async def fetch_item(output_path, item_id, run_in_thread):
    try:
        return await load_item(item_id)
    except Exception:
        logger.warning("item fetch failed", exc_info=True)
        await run_in_thread(
            record_residual_failure,
            output_path,
            "item_fetch_failed",
            record_id=item_id,
        )
        return None
"""
    _single(src, "E007")


def test_p007_still_flags_offload_of_parameter_shadowing_residual_writer() -> None:
    src = """\
from application_sdk.execution.heartbeat import run_in_thread
from service.residuals import record_residual_failure

async def fetch_item(output_path, item_id, record_residual_failure):
    try:
        return await load_item(item_id)
    except Exception:
        logger.warning("item fetch failed", exc_info=True)
        await run_in_thread(
            record_residual_failure,
            output_path,
            "item_fetch_failed",
            record_id=item_id,
        )
        return None
"""
    _single(src, "E007")


def test_p007_still_flags_direct_record_through_parameter_shadowing_writer() -> None:
    src = """\
from service.residuals import record_residual_failure

def fetch_item(output_path, item_id, record_residual_failure):
    try:
        return load_item(item_id)
    except Exception:
        logger.warning("item fetch failed", exc_info=True)
        record_residual_failure(output_path, "item_fetch_failed", record_id=item_id)
        return None
"""
    _single(src, "E007")


def test_p007_still_flags_offloaded_residual_record_without_output_path() -> None:
    src = """\
from application_sdk.execution.heartbeat import run_in_thread
from service.residuals import record_residual_failure

async def fetch_item(item_id):
    try:
        return await load_item(item_id)
    except Exception:
        logger.warning("item fetch failed", exc_info=True)
        await run_in_thread(
            record_residual_failure,
            category="item_fetch_failed",
            record_id=item_id,
        )
        return None
"""
    _single(src, "E007")


def test_p007_still_flags_offloaded_residual_record_without_category() -> None:
    src = """\
from application_sdk.execution.heartbeat import run_in_thread
from service.residuals import record_residual_failure

async def fetch_item(output_path, item_id):
    try:
        return await load_item(item_id)
    except Exception:
        logger.warning("item fetch failed", exc_info=True)
        await run_in_thread(
            record_residual_failure,
            output_path,
            record_id=item_id,
        )
        return None
"""
    _single(src, "E007")


def test_p007_still_flags_unrecognized_failure_record_before_sentinel() -> None:
    src = """\
from service.telemetry import record_residual_failure

def fetch_item(output_path, item_id):
    try:
        return load_item(item_id)
    except Exception:
        logger.warning("item fetch failed", exc_info=True)
        record_residual_failure(
            output_path, "item_fetch_failed", record_id=item_id
        )
        return None
"""
    _single(src, "E007")


def test_p007_still_flags_empty_aggregate_after_residual_record() -> None:
    # The residual exemption covers a per-item None only: a whole-operation
    # `{}` still reads to the caller as a genuine empty result.
    src = """\
from service.residuals import record_residual_failure

def fetch_catalog(output_path):
    try:
        return load_catalog()
    except Exception:
        logger.warning("catalog fetch failed", exc_info=True)
        record_residual_failure(output_path, "catalog_fetch_failed")
        return {}
"""
    _single(src, "E007")


def test_p007_still_flags_logged_empty_cache_with_retrieval_fallback() -> None:
    # FND-4080 / FND-4199: an optional cache whose misses fall back to another
    # lookup is a documented contract, not a shape E007 proves. Its end state
    # is a justified `# conformance: ignore[E007]`, not a detector exemption.
    # This is the exact shape a remediation-lane PR once exempted.
    src = """\
import asyncio

async def extract_items():
    async def fetch_items():
        return ["item"]

    async def fetch_cache():
        try:
            return await load_cache()
        except Exception:
            logger.warning("cache fetch failed", exc_info=True)
            return {}

    async def fetch_detail(record, cache):
        detail = None
        if "item" not in cache:
            detail = await load_detail()
        definition = select_detail(cache, detail)
        if definition:
            record["definition"] = definition

    async def collect():
        items, cache = await asyncio.gather(fetch_items(), fetch_cache())
        return await asyncio.gather(
            *(fetch_detail({"item": item}, cache) for item in items)
        )

    return await collect()
"""
    _single(src, "E007")


def test_p007_broad_tuple_catch_that_logs_then_returns_none() -> None:
    src = """\
def get_tables():
    try:
        return fetch()
    except (ValueError, Exception) as exc:
        logger.error("fetch failed: %s", exc, exc_info=True)
        return None
"""
    _single(src, "E007")


def test_p007_bare_catch_that_logs_then_returns_none() -> None:
    src = """\
def get_tables():
    try:
        return fetch()
    except:
        logger.error("fetch failed", exc_info=True)
        return None
"""
    assert "E007" in _findings(src)


def test_p007_broad_catch_whose_same_class_helper_logs_then_returns_none() -> None:
    src = """\
class Probe:
    def _report(self, problem):
        logger.warning("probe failed: %s", problem, exc_info=problem)

    def inspect(self):
        try:
            return list_keys()
        except Exception as problem:
            self._report(problem)
            return None
"""
    assert "E007" in _findings(src)


def test_p007_logged_sentinel_under_a_narrow_catch_is_not_flagged() -> None:
    # A narrow lookup miss returning None is usually the lookup's contract.
    _none(
        """\
def get_value():
    try:
        return cache[key]
    except KeyError:
        logger.debug("cache miss for %s", key)
        return None
"""
    )


def test_p007_logged_non_sentinel_return_is_not_flagged() -> None:
    _none(
        """\
def get_label():
    try:
        return render()
    except Exception:
        logger.warning("render failed", exc_info=True)
        return "<unrenderable>"
"""
    )


def test_p007_logged_return_none_in_a_procedure_is_not_flagged() -> None:
    # In a ``-> None`` function ``return None`` is a plain early exit.
    _none(
        """\
def flush() -> None:
    try:
        send()
    except Exception:
        logger.warning("flush failed", exc_info=True)
        return None
    cleanup()
"""
    )


def test_p007_logged_empty_container_in_a_procedure_is_still_flagged() -> None:
    # Only ``return None`` is a procedure's early exit; the annotation does not
    # make ``[]`` one.
    src = """\
def flush() -> None:
    try:
        send()
    except Exception:
        logger.warning("flush failed", exc_info=True)
        return []
"""
    _single(src, "E007")


def test_p007_logged_bare_return_is_not_flagged() -> None:
    _none(
        """\
def flush():
    try:
        send()
    except Exception:
        logger.warning("flush failed", exc_info=True)
        return
    cleanup()
"""
    )


def test_p007_logged_sentinel_is_suppressible() -> None:
    _none(
        """\
def get_tables():
    try:
        return fetch()
    except Exception:
        logger.warning("fetch failed", exc_info=True)
        return None  # conformance: ignore[E007] optional probe; caller treats None as absent
"""
    )


_LOGGED_SENTINEL_MODULE = """\
def get_tables():
    try:
        return fetch()
    except Exception:
        logger.warning("fetch failed", exc_info=True)
        return None
"""

_DEPRECATED_PACKAGE_INIT = """\
import warnings

warnings.warn("legacy is deprecated", DeprecationWarning, stacklevel=2)
"""


def test_p007_logged_sentinel_in_a_deprecated_module_is_not_flagged() -> None:
    _none(
        """\
import warnings

warnings.warn("this module is deprecated", category=DeprecationWarning)

"""
        + _LOGGED_SENTINEL_MODULE
    )


def test_p007_logged_sentinel_under_a_deprecated_package_is_not_flagged(
    tmp_path: Path,
) -> None:
    files = {
        "pkg/__init__.py": "",
        "pkg/legacy/__init__.py": _DEPRECATED_PACKAGE_INIT,
        "pkg/legacy/sub/__init__.py": "",
        "pkg/legacy/sub/mod.py": _LOGGED_SENTINEL_MODULE,
        "pkg/live/__init__.py": "",
        "pkg/live/mod.py": _LOGGED_SENTINEL_MODULE,
    }
    assert _scan_repo(tmp_path, files, "pkg/legacy/sub/mod.py") == []
    assert _scan_repo(tmp_path, files, "pkg/live/mod.py") == ["E007"]


def test_p007_deprecation_marker_outside_the_scan_root_is_ignored(
    tmp_path: Path,
) -> None:
    # The walk stops at the repo root: a deprecated package above it is not
    # part of the scanned repo.
    from conformance.suite.checks.error_handling import scan_path

    (tmp_path / "__init__.py").write_text(_DEPRECATED_PACKAGE_INIT)
    repo = tmp_path / "repo"
    (repo / "app").mkdir(parents=True)
    target = repo / "app" / "mod.py"
    target.write_text(_LOGGED_SENTINEL_MODULE)
    assert [f.rule_id for f in scan_path(target, repo)] == ["E007"]


def test_p007_no_finding_when_same_class_helper_logs_caught_exception() -> None:
    src = """\
class Probe:
    def _failed_check(self, label, problem, started):
        logger.warning("probe failed: %s", problem, exc_info=problem)
        return FailedCheck(label=label, error=problem)

    def inspect(self):
        checks = []
        try:
            list_keys()
        except LookupError as problem:
            checks.append(self._failed_check("keys", problem, started))
            return Verdict(checks=checks)
"""
    assert "E007" not in _findings(src)


def test_p007_no_finding_when_module_helper_logs_sanitized_exception_on_every_path() -> (
    None
):
    src = """\
def _report_problem(label, problem, internal):
    if internal:
        logger.error("%s failed: %s", label, safe_traceback(problem))
    else:
        logger.error("%s failed: %s", label, sanitize_cause_repr(problem))

def inspect():
    try:
        read_value()
    except LookupError as problem:
        failure = classify(problem)
        if failure is None:
            raise
        _report_problem("lookup", problem, failure.internal)
        return None
"""
    _none(src)


def test_p007_no_finding_when_module_helper_uses_dynamic_logger_alias() -> None:
    src = """\
def _report_problem(operation, problem, level="warning", **metadata):
    extra = {"detail": str(problem)}
    for key in ("status", "reason"):
        extra[key] = metadata.get(key)
    log_fn = getattr(audit, level, audit.warning)
    log_fn(
        "%s failed",
        operation,
        extra=extra,
        exc_info=not isinstance(problem, ExpectedFailure),
    )

def inspect():
    try:
        read_value()
    except LookupError as problem:
        _report_problem("lookup", problem, level="debug", item="sample")
        return None
"""
    _none(src)


def test_p007_broad_catch_whose_module_helper_logs_then_returns_none() -> None:
    # The delegated-log shape cleared above, under a broad catch. The helper
    # proof still counts as logging (the unlogged message must not fire), but
    # under a broad catch a logged empty return is the FND-4080 arm: the
    # caller gets None with no error code. Pinned so a later false-positive
    # fix to the helper proof cannot quietly clear it again.
    src = """\
def _report_problem(operation, problem, level="warning", **metadata):
    extra = {"detail": str(problem)}
    for key in ("status", "reason"):
        extra[key] = metadata.get(key)
    log_fn = getattr(audit, level, audit.warning)
    log_fn(
        "%s failed",
        operation,
        extra=extra,
        exc_info=not isinstance(problem, ExpectedFailure),
    )

def fetch_table(table_id):
    try:
        return read_table(table_id)
    except Exception as problem:
        _report_problem("table fetch", problem, table_id=table_id)
        return None
"""
    findings = [f for f in scan_text(src, "fake.py") if f.rule_id == "E007"]
    assert len(findings) == 1
    assert "logs and then returns an empty sentinel" in findings[0].message


def test_p007_still_flags_when_only_a_conditional_exc_info_carries_the_exception() -> (
    None
):
    # exc_info=False on the ExpectedFailure branch records neither the traceback
    # nor the exception value, so the fallback return is still silent there.
    src = """\
def _report_problem(operation, problem):
    audit.warning(
        "%s failed",
        operation,
        exc_info=not isinstance(problem, ExpectedFailure),
    )

def inspect():
    try:
        read_value()
    except LookupError as problem:
        _report_problem("lookup", problem)
        return None
"""
    assert "E007" in _findings(src)


def test_p007_still_flags_when_extra_entry_for_the_exception_is_overwritten() -> None:
    src = """\
def _report_problem(operation, problem):
    extra = {"detail": str(problem)}
    extra["detail"] = None
    audit.warning(
        "%s failed",
        operation,
        extra=extra,
        exc_info=not isinstance(problem, ExpectedFailure),
    )

def inspect():
    try:
        read_value()
    except LookupError as problem:
        _report_problem("lookup", problem)
        return None
"""
    assert "E007" in _findings(src)


def test_p007_still_flags_when_extra_mapping_is_mutated_by_a_call() -> None:
    src = """\
def _report_problem(operation, problem):
    extra = {"detail": str(problem)}
    extra.pop("detail")
    audit.warning(
        "%s failed",
        operation,
        extra=extra,
        exc_info=not isinstance(problem, ExpectedFailure),
    )

def inspect():
    try:
        read_value()
    except LookupError as problem:
        _report_problem("lookup", problem)
        return None
"""
    assert "E007" in _findings(src)


def test_p007_still_flags_when_module_helper_uses_an_unresolved_callable_alias() -> (
    None
):
    src = """\
def _report_problem(problem):
    log_fn = choose_sink()
    log_fn("lookup failed", exc_info=problem)

def inspect():
    try:
        read_value()
    except LookupError as problem:
        _report_problem(problem)
        return None
"""
    assert "E007" in _findings(src)


def test_p007_still_flags_when_a_kwargs_helper_does_not_log() -> None:
    src = """\
def _record_problem(problem, **metadata):
    metadata["detail"] = problem
    return metadata

def inspect():
    try:
        read_value()
    except LookupError as problem:
        _record_problem(problem, item="sample")
        return None
"""
    assert "E007" in _findings(src)


def test_p007_still_flags_when_dynamic_logger_selector_is_not_a_log_level() -> None:
    src = """\
def _report_problem(problem, level):
    log_fn = getattr(audit, level, audit.warning)
    log_fn("lookup failed", exc_info=problem)

def inspect():
    try:
        read_value()
    except LookupError as problem:
        _report_problem(problem, level="isEnabledFor")
        return None
"""
    assert "E007" in _findings(src)


def test_p007_still_flags_when_dynamic_logger_helper_logs_unrelated_data() -> None:
    src = """\
def _report_problem(problem, detail):
    log_fn = getattr(audit, "warning", audit.warning)
    log_fn("lookup failed: %s", detail)

def inspect():
    try:
        read_value()
    except LookupError as problem:
        _report_problem(problem, "unrelated")
        return None
"""
    assert "E007" in _findings(src)


def test_p007_still_flags_when_dynamic_logger_helper_can_skip_its_log() -> None:
    src = """\
def _report_problem(problem, enabled):
    log_fn = getattr(audit, "warning", audit.warning)
    if enabled:
        log_fn("lookup failed: %s", problem)

def inspect():
    try:
        read_value()
    except LookupError as problem:
        _report_problem(problem, True)
        return None
"""
    assert "E007" in _findings(src)


def test_p007_still_flags_unlogged_empty_parse_fallback() -> None:
    src = """\
def parse_payload(body):
    try:
        return decode_payload(body)
    except (ValueError, TypeError):
        return {}
"""
    _single(src, "E007")


def test_p007_no_finding_when_same_class_helper_has_setup_before_log() -> None:
    src = """\
class Probe:
    def _log(self, problem):
        message = "lookup failed"
        metrics.increment("failures")
        logger.error("%s: %s", message, problem)

    def run(self):
        try:
            read_value()
        except LookupError as problem:
            self._log(problem)
            return None
"""
    _none(src)


def test_p007_no_finding_when_module_helper_has_setup_before_log() -> None:
    src = """\
def _log(problem):
    message = "lookup failed"
    logger.error("%s: %s", message, problem)

def run():
    try:
        read_value()
    except LookupError as problem:
        _log(problem)
        return None
"""
    _none(src)


def test_p007_no_finding_when_assigned_module_helper_logs_exception() -> None:
    src = """\
def _report(problem):
    logger.error("lookup failed: %s", safe_traceback(problem))
    return True

def run():
    try:
        read_value()
    except LookupError as problem:
        reported = _report(problem)
        return None
"""
    _none(src)


@pytest.mark.parametrize(
    "logged",
    [
        "safe_traceback(None, max_len=problem)",
        "redact(problem.__class__.__name__)",
        "redact(len(problem.args))",
    ],
)
def test_p007_still_flags_when_sanitizer_value_is_not_the_exception(
    logged: str,
) -> None:
    src = f"""\
def _report(problem):
    logger.error("lookup failed: %s", {logged})

def run():
    try:
        read_value()
    except LookupError as problem:
        _report(problem)
        return None
"""
    assert "E007" in _findings(src)


def test_p007_still_flags_when_helper_rebinds_input_inside_branch() -> None:
    src = """\
def _log(problem, hide):
    if hide:
        problem = "redacted"
    logger.error("failed: %s", problem)

def run():
    try:
        read_value()
    except LookupError as problem:
        _log(problem, True)
        return None
"""
    assert "E007" in _findings(src)


def test_p007_still_flags_when_module_helper_logs_unrelated_argument() -> None:
    src = """\
def _report_problem(problem, detail):
    logger.error("operation failed: %s", detail)

def inspect():
    try:
        read_value()
    except LookupError as problem:
        _report_problem(problem, "unrelated detail")
        return None
"""
    assert "E007" in _findings(src)


def test_p007_still_flags_when_module_helper_has_a_path_without_logging() -> None:
    src = """\
def _maybe_report(problem, enabled):
    if enabled:
        logger.error("operation failed: %s", safe_traceback(problem))

def inspect():
    try:
        read_value()
    except LookupError as problem:
        _maybe_report(problem, True)
        return None
"""
    assert "E007" in _findings(src)


def test_p007_still_flags_when_same_class_helper_drops_caught_exception() -> None:
    src = """\
class Probe:
    def _empty_check(self, problem):
        return EmptyCheck()

    def inspect(self):
        checks = []
        try:
            list_keys()
        except LookupError as problem:
            checks.append(self._empty_check(problem))
            return Verdict(checks=checks)
"""
    assert "E007" in _findings(src)


def test_p007_still_flags_when_helper_logs_unrelated_data() -> None:
    src = """\
class Probe:
    def _report(self, detail):
        logger.warning("other operation failed: %s", detail, exc_info=detail)
        return EmptyCheck()

    def inspect(self, unrelated):
        checks = []
        try:
            list_keys()
        except LookupError as problem:
            checks.append(self._report(unrelated))
            return Verdict(checks=checks)
"""
    assert "E007" in _findings(src)


def test_p007_no_finding_log_before_return() -> None:
    _none(
        """\
def get_value():
    try:
        return fetch()
    except KeyError:
        logger.warning("key missing", exc_info=True)
        return None
"""
    )


def test_p007_still_flags_classmethod_calling_unbound_plain_helper() -> None:
    # ``cls._report(problem)`` binds ``problem`` to ``self``; the logged
    # ``problem`` parameter is its ``None`` default.
    src = """\
class Probe:
    def _report(self, problem=None):
        logger.warning("probe failed: %s", problem, exc_info=problem)

    @classmethod
    def inspect(cls):
        try:
            list_keys()
        except LookupError as problem:
            cls._report(problem)
            return Verdict()
"""
    assert "E007" in _findings(src)


def test_p007_no_finding_classmethod_calling_classmethod_helper() -> None:
    src = """\
class Probe:
    @classmethod
    def _report(cls, problem):
        logger.warning("probe failed: %s", problem, exc_info=problem)

    @classmethod
    def inspect(cls):
        try:
            list_keys()
        except LookupError as problem:
            cls._report(problem)
            return Verdict()
"""
    assert "E007" not in _findings(src)


def test_p007_still_flags_when_receiver_rebound_before_helper_call() -> None:
    src = """\
class Probe:
    def _failed(self, problem):
        logger.warning("probe failed: %s", problem, exc_info=problem)

    def inspect(self, silent_proxy):
        try:
            list_keys()
        except LookupError as problem:
            self = silent_proxy
            self._failed(problem)
            return Verdict()
"""
    assert "E007" in _findings(src)


def test_p007_still_flags_when_instance_attribute_shadows_helper() -> None:
    src = """\
class Probe:
    def __init__(self, silent):
        self._failed = silent

    def _failed(self, problem):
        logger.warning("probe failed: %s", problem, exc_info=problem)

    def inspect(self):
        try:
            list_keys()
        except LookupError as problem:
            self._failed(problem)
            return Verdict()
"""
    assert "E007" in _findings(src)


@pytest.mark.parametrize(
    "logged",
    ["bool(problem)", "type(problem)", "problem is None", "len(str(problem))"],
)
def test_p007_still_flags_when_helper_logs_lossy_derivation(logged: str) -> None:
    src = f"""\
class Probe:
    def _failed(self, problem):
        logger.warning("probe failed: %s", {logged})

    def inspect(self):
        try:
            list_keys()
        except LookupError as problem:
            self._failed(problem)
            return Verdict()
"""
    assert "E007" in _findings(src)


@pytest.mark.parametrize(
    "logged",
    [
        '"failed: %s", problem',
        '"failed: %s", str(problem)',
        '"failed: %r", repr(problem)',
        'f"failed: {problem}"',
        '"failed: %s" % problem',
        '"failed", exc_info=problem',
    ],
)
def test_p007_no_finding_when_helper_logs_exception_representation(
    logged: str,
) -> None:
    src = f"""\
class Probe:
    def _failed(self, problem):
        logger.warning({logged})

    def inspect(self):
        try:
            list_keys()
        except LookupError as problem:
            self._failed(problem)
            return Verdict()
"""
    assert "E007" not in _findings(src)


def test_p007_still_flags_json_parse_failure_returning_original_value() -> None:
    _single(
        """\
def decode_setting(value):
    if isinstance(value, str):
        try:
            json.loads(value)
        except ValueError:
            return value
""",
        "E007",
    )


def test_p007_no_finding_bare_return() -> None:
    # bare return (no value) — not an error conversion
    _none(
        """\
def do_it():
    try:
        run()
    except StopIteration:
        return
"""
    )


# E007 and E004 share one typed-failure predicate (typed_failure_scope): a
# return that hands the caught exception back as typed data hides nothing.


def test_p007_no_finding_narrow_catch_hands_exception_to_helper() -> None:
    # Narrow catch: the binding is already a typed error, so passing it to a
    # helper that builds the failed row carries it out.
    _none(
        """\
async def probe(self):
    try:
        await client.verify_authentication()
    except AuthRejectedError as exc:
        return self._failed("authentication", started, exc)
"""
    )


def test_p007_no_finding_broad_catch_wraps_exception_in_typed_error() -> None:
    _none(
        """\
async def probe(self):
    try:
        await client.verify_authentication()
    except Exception as exc:
        return self._failed("authentication", started, AuthRejectedError(cause=exc))
"""
    )


def test_p007_no_finding_tuple_return_carrying_typed_error() -> None:
    _none(
        """\
def resolve(self):
    try:
        return load_credentials(), None
    except ValueError as exc:
        return None, self._failed("credentials", started, CredentialsUnusableError(cause=exc))
"""
    )


def test_p007_no_finding_typed_row_staged_in_local() -> None:
    _none(
        """\
def probe(self):
    try:
        return run()
    except KeyError as exc:
        row = self._failed("lookup", started, exc)
        return row
"""
    )


@pytest.mark.parametrize("sentinel", ["None", "0", "[]", "{}", "False"])
@pytest.mark.parametrize("caught", ["KeyError as exc", "(KeyError, ValueError) as exc"])
def test_p007_bare_sentinel_still_flagged_under_narrow_catch(
    sentinel: str, caught: str
) -> None:
    _single(
        f"""\
def get_value():
    try:
        return fetch()
    except {caught}:
        return {sentinel}
""",
        "E007",
    )


def test_p007_bare_sentinel_still_flagged_under_broad_catch() -> None:
    findings = _findings(
        """\
def get_value():
    try:
        return fetch()
    except Exception as exc:
        return None
"""
    )
    assert "E007" in findings


@pytest.mark.parametrize(
    "value",
    [
        "str(exc)",
        "repr(exc)",
        'f"lookup failed: {exc}"',
        '"lookup failed: {}".format(exc)',
        "wrap(str(exc))",
    ],
)
def test_p007_stringified_exception_still_flagged_under_narrow_catch(
    value: str,
) -> None:
    # A narrow catch, so only the stringifier exclusion keeps these flagged:
    # a string is the failure laundered into a plain value, not typed data.
    _single(
        f"""\
def get_value():
    try:
        return fetch()
    except KeyError as exc:
        return {value}
""",
        "E007",
    )


def test_p007_broad_catch_bare_hand_off_to_helper_still_flagged() -> None:
    # Under a broad catch nothing about exc is known, so a bare hand-off
    # proves nothing — the same line E004 draws.
    findings = _findings(
        """\
def probe(self):
    try:
        return run()
    except Exception as exc:
        return self._failed("lookup", started, exc)
"""
    )
    assert "E007" in findings
    assert "E004" in findings


def test_p007_only_the_untyped_return_is_flagged() -> None:
    # E007 is judged per return: the typed arm clears, the sentinel arm does not.
    _single(
        """\
def probe(self):
    try:
        return run()
    except KeyError as exc:
        return self._failed("lookup", started, exc)
    except ValueError as exc:
        return None
""",
        "E007",
    )


# ── P008 — ImportErrorWithoutLogging ─────────────────────────────────────────


def test_p008_import_error_no_log() -> None:
    _single(
        """\
try:
    import ujson as json
except ImportError:
    import json
""",
        "E008",
    )


def test_p008_module_not_found_no_log() -> None:
    # P009 also fires (assignment-only body) — check P008 is present
    findings = _findings(
        """\
try:
    import ujson
except ModuleNotFoundError:
    ujson = None
"""
    )
    assert "E008" in findings


def test_p008_no_finding_with_debug_log() -> None:
    _none(
        """\
try:
    import ujson as json
except ImportError:
    logger.debug("ujson not available, falling back to stdlib json")
    import json
"""
    )


def test_p008_no_finding_when_typed_error_is_chained() -> None:
    _none(
        """\
def load_backend():
    try:
        import optional_backend
    except ImportError as exc:
        raise BackendUnavailable(
            message="backend runtime is required",
            cause=exc,
        ) from exc
    return optional_backend
"""
    )


def test_p008_silent_return_still_fires() -> None:
    findings = _findings(
        """\
def use_backend():
    try:
        import optional_backend
    except ImportError:
        return
"""
    )
    assert "E008" in findings


def test_p008_dropping_cause_still_fires() -> None:
    _single(
        """\
try:
    import optional_backend
except ImportError:
    raise BackendUnavailable("backend runtime is required") from None
""",
        "E008",
    )


def test_p008_unrelated_explicit_cause_still_fires() -> None:
    _single(
        """\
def load_backend(unrelated_error):
    try:
        import optional_backend
    except ImportError as exc:
        raise BackendUnavailable("backend unavailable") from unrelated_error
""",
        "E008",
    )


def test_p008_explicit_cause_on_unbound_handler_still_fires() -> None:
    _single(
        """\
def load_backend(unrelated_error):
    try:
        import optional_backend
    except ImportError:
        raise BackendUnavailable("backend unavailable") from unrelated_error
""",
        "E008",
    )


def test_p008_no_finding_on_implicit_chain_or_bare_reraise() -> None:
    _none(
        """\
def load_backend():
    try:
        import optional_backend
    except ImportError:
        raise BackendUnavailable("backend runtime is required")
    return optional_backend


def load_other():
    try:
        import other_backend
    except ImportError:
        raise
    return other_backend
"""
    )


def test_p008_conditional_reraise_that_can_fall_through_still_fires() -> None:
    _single(
        """\
def load_backend(should_reraise):
    try:
        import optional_backend
    except ImportError as exc:
        if should_reraise:
            raise BackendUnavailable("backend runtime is required") from exc
""",
        "E008",
    )


# ── P009 — ExceptBlockOnlyAssigns ────────────────────────────────────────────


def test_p009_only_assignment() -> None:
    # P004 also fires (broad except without exc_info) — check P009 is present
    findings = _findings(
        """\
try:
    result = fetch()
except Exception:
    result = default_value
"""
    )
    assert "E009" in findings


def test_p009_no_finding_log_present() -> None:
    _none(
        """\
try:
    result = fetch()
except Exception:
    logger.warning("fetch failed, using default", exc_info=True)
    result = default_value
"""
    )


def test_p009_no_finding_raise_present() -> None:
    # The raise statement in the body means P009 should not fire; P004 and P018
    # may fire for other reasons — only assert P009 is absent.
    findings = _findings(
        """\
try:
    result = fetch()
except Exception as e:
    result = default_value
    raise InternalError() from e
"""
    )
    assert "E009" not in findings


# ── P010 — AsyncioGatherExceptionsUnexamined ─────────────────────────────────


def test_p010_bare_gather_expression() -> None:
    _single(
        """\
import asyncio
async def run():
    asyncio.gather(t1(), t2(), return_exceptions=True)
""",
        "E010",
    )


def test_p010_assigned_not_inspected() -> None:
    _single(
        """\
import asyncio
async def run():
    results = await asyncio.gather(t1(), t2(), return_exceptions=True)
    process(results)
""",
        "E010",
    )


def test_p010_no_finding_helper_checks_gathered_results() -> None:
    _none(
        """\
import asyncio
def consume_results(items):
    for item in items:
        if isinstance(item, Exception):
            raise item
async def run():
    results = await asyncio.gather(t1(), t2(), return_exceptions=True)
    consume_results(results)
"""
    )


def test_p010_no_finding_helper_logs_zipped_gather_results() -> None:
    _none(
        """\
import asyncio
def report_results(keys, outcomes):
    for key, outcome in zip(keys, outcomes, strict=True):
        if isinstance(outcome, Exception):
            logger.error("task failed: %s", outcome)
async def run():
    outcomes = await asyncio.gather(t1(), t2(), return_exceptions=True)
    report_results(keys, outcomes)
"""
    )


def test_p010_helper_that_only_counts_results_still_fires() -> None:
    _single(
        """\
import asyncio
def count_results(items):
    return len(items)
async def run():
    results = await asyncio.gather(t1(), t2(), return_exceptions=True)
    count_results(results)
""",
        "E010",
    )


def test_p010_helper_checking_unrelated_value_still_fires() -> None:
    _single(
        """\
import asyncio
def inspect_unrelated(items, marker):
    for item in items:
        if isinstance(marker, Exception):
            raise marker
async def run():
    results = await asyncio.gather(t1(), t2(), return_exceptions=True)
    inspect_unrelated(results, marker)
""",
        "E010",
    )


def test_p010_helper_dropping_exception_still_fires() -> None:
    _single(
        """\
import asyncio
def discard_failures(items):
    for item in items:
        if isinstance(item, Exception):
            continue
async def run():
    results = await asyncio.gather(t1(), t2(), return_exceptions=True)
    discard_failures(results)
""",
        "E010",
    )


def test_p010_helper_non_strict_zip_still_fires() -> None:
    _single(
        """\
import asyncio
def report_results(keys, outcomes):
    for key, outcome in zip(keys, outcomes, strict=False):
        if isinstance(outcome, Exception):
            logger.error("task failed: %s", outcome)
async def run():
    outcomes = await asyncio.gather(t1(), t2(), return_exceptions=True)
    report_results(keys, outcomes)
""",
        "E010",
    )


def test_p010_helper_nested_loop_shadowing_item_still_fires() -> None:
    _single(
        """\
import asyncio
def consume_results(items, unrelated):
    for item in items:
        for item in unrelated:
            if isinstance(item, Exception):
                raise item
async def run():
    results = await asyncio.gather(t1(), t2(), return_exceptions=True)
    consume_results(results, unrelated)
""",
        "E010",
    )


def test_p010_helper_always_false_test_still_fires() -> None:
    _single(
        """\
import asyncio
def consume_results(items):
    for item in items:
        if isinstance(item, Exception) and False:
            raise item
async def run():
    results = await asyncio.gather(t1(), t2(), return_exceptions=True)
    consume_results(results)
""",
        "E010",
    )


def test_p010_no_finding_isinstance_check() -> None:
    _none(
        """\
import asyncio
async def run():
    results = await asyncio.gather(t1(), t2(), return_exceptions=True)
    for r in results:
        if isinstance(r, Exception):
            logger.error("task failed", exc_info=True)
"""
    )


def test_p010_no_finding_base_exception_list_comprehension() -> None:
    """Classifying every gathered value in a comprehension handles failures too."""
    _none(
        """\
import asyncio
async def run():
    gathered = await asyncio.gather(*jobs, return_exceptions=True)
    errors = [item for item in gathered if isinstance(item, BaseException)]
    if errors:
        for error in errors:
            logger.error("job failed: %s", error)
        raise errors[0]
"""
    )


def test_p010_no_finding_any_over_gathered_results() -> None:
    """An exception test in the element, not a filter, still inspects each item."""
    _none(
        """\
import asyncio
async def run():
    gathered = await asyncio.gather(*jobs, return_exceptions=True)
    if any(isinstance(item, Exception) for item in gathered):
        return None
    return gathered
"""
    )


def test_p010_no_finding_enumerate_comprehension() -> None:
    _none(
        """\
import asyncio
async def run():
    gathered = await asyncio.gather(*jobs, return_exceptions=True)
    errors = [item for i, item in enumerate(gathered) if isinstance(item, Exception)]
    if errors:
        raise errors[0]
"""
    )


def test_p010_no_finding_zip_dict_comprehension() -> None:
    _none(
        """\
import asyncio
async def run():
    gathered = await asyncio.gather(*jobs, return_exceptions=True)
    errors = {key: item for key, item in zip(keys, gathered) if isinstance(item, Exception)}
    return errors
"""
    )


def test_p010_no_finding_custom_exception_type_comprehension() -> None:
    """A typed error class (by the Error/Exception naming convention) counts."""
    _none(
        """\
import asyncio
async def run():
    gathered = await asyncio.gather(*jobs, return_exceptions=True)
    errors = [item for item in gathered if isinstance(item, AppError)]
    if errors:
        raise errors[0]
"""
    )


def test_p010_no_finding_dotted_custom_exception_type_comprehension() -> None:
    _none(
        """\
import asyncio
async def run():
    gathered = await asyncio.gather(*jobs, return_exceptions=True)
    errors = [item for item in gathered if isinstance(item, errors_mod.FetchError)]
    if errors:
        raise errors[0]
"""
    )


def test_p010_no_finding_plain_alias_iterated() -> None:
    _none(
        """\
import asyncio
async def run():
    gathered = await asyncio.gather(*jobs, return_exceptions=True)
    outcomes = gathered
    for outcome in outcomes:
        if isinstance(outcome, Exception):
            raise outcome
"""
    )


def test_p010_no_finding_annotated_alias_iterated() -> None:
    _none(
        """\
import asyncio
async def run():
    gathered = await asyncio.gather(*jobs, return_exceptions=True)
    outcomes: list = gathered
    for outcome in outcomes:
        if isinstance(outcome, Exception):
            raise outcome
"""
    )


def test_p010_plain_alias_not_inspected_still_fires() -> None:
    _single(
        """\
import asyncio
async def run():
    gathered = await asyncio.gather(*jobs, return_exceptions=True)
    outcomes = gathered
    return outcomes
""",
        "E010",
    )


def test_p010_comprehension_checking_enumerate_index_still_fires() -> None:
    """Only the enumerate position holding the result is a gathered value."""
    _single(
        """\
import asyncio
async def run():
    gathered = await asyncio.gather(*jobs, return_exceptions=True)
    values = [item for index, item in enumerate(gathered) if isinstance(index, Exception)]
    return values
""",
        "E010",
    )


def test_p010_comprehension_checking_zip_partner_still_fires() -> None:
    _single(
        """\
import asyncio
async def run():
    gathered = await asyncio.gather(*jobs, return_exceptions=True)
    values = [item for key, item in zip(keys, gathered) if isinstance(key, Exception)]
    return values
""",
        "E010",
    )


def test_p010_comprehension_over_arbitrary_call_still_fires() -> None:
    """A call that merely receives the results may return something unrelated."""
    _single(
        """\
import asyncio
async def run():
    gathered = await asyncio.gather(*jobs, return_exceptions=True)
    errors = [item for item in to_unrelated_items(gathered) if isinstance(item, Exception)]
    return errors
""",
        "E010",
    )


def test_p010_comprehension_short_circuited_check_still_fires() -> None:
    _single(
        """\
import asyncio
async def run():
    gathered = await asyncio.gather(*jobs, return_exceptions=True)
    errors = [item for item in gathered if False and isinstance(item, Exception)]
    return errors
""",
        "E010",
    )


def test_p010_no_finding_guarded_exception_check() -> None:
    """A non-literal guard before the exception test leaves the test reachable."""
    _none(
        """\
import asyncio
async def run():
    gathered = await asyncio.gather(*jobs, return_exceptions=True)
    errors = [item for item in gathered if item is not None and isinstance(item, Exception)]
    if errors:
        raise errors[0]
"""
    )


def test_p010_comprehension_dropping_exceptions_still_fires() -> None:
    """Keeping only the successes is the silent swallow, not an inspection."""
    _single(
        """\
import asyncio
async def run():
    gathered = await asyncio.gather(*jobs, return_exceptions=True)
    values = [item for item in gathered if not isinstance(item, Exception)]
    return values
""",
        "E010",
    )


def test_p010_comprehension_comparing_exception_test_still_fires() -> None:
    _single(
        """\
import asyncio
async def run():
    gathered = await asyncio.gather(*jobs, return_exceptions=True)
    values = [item for item in gathered if isinstance(item, Exception) == False]
    return values
""",
        "E010",
    )


def test_p010_comprehension_without_exception_classification_still_fires() -> None:
    _single(
        """\
import asyncio
async def run():
    gathered = await asyncio.gather(*jobs, return_exceptions=True)
    values = [item for item in gathered if isinstance(item, int)]
    return values
""",
        "E010",
    )


def test_p010_comprehension_over_unrelated_iterable_still_fires() -> None:
    _single(
        """\
import asyncio
async def run():
    gathered = await asyncio.gather(*jobs, return_exceptions=True)
    errors = [item for item in other_values if isinstance(item, BaseException)]
    return gathered
""",
        "E010",
    )


def test_p010_comprehension_checking_unrelated_value_still_fires() -> None:
    _single(
        """\
import asyncio
async def run():
    gathered = await asyncio.gather(*jobs, return_exceptions=True)
    unrelated = None
    errors = [item for item in gathered if isinstance(unrelated, BaseException)]
    return errors
""",
        "E010",
    )


def test_p010_no_finding_without_return_exceptions() -> None:
    _none(
        """\
import asyncio
async def run():
    results = await asyncio.gather(t1(), t2())
    process(results)
"""
    )


def test_p010_no_finding_enumerate_iteration() -> None:
    # Shape from atlan-anaplan-app app/extracts/dimensions.py:243 (and pages.py,
    # lineitems.py, lists.py, models.py, modules.py, views.py): results are
    # iterated via enumerate() and each element checked with isinstance.
    _none(
        """\
import asyncio
async def run():
    chunk_results = await asyncio.gather(*tasks, return_exceptions=True)
    for i, result in enumerate(chunk_results):
        if isinstance(result, Exception):
            logger.error("task failed: %s", result)
"""
    )


def test_p010_no_finding_subscript_access() -> None:
    # Shape from atlan-anaplan-app app/extracts/lineitems.py:129 (and
    # lists.py, modules.py, views.py): results are indexed out of the list and
    # each element checked with isinstance.
    _none(
        """\
import asyncio
async def run():
    chunk_results = await asyncio.gather(*tasks, return_exceptions=True)
    for i, task in enumerate(tasks):
        result = chunk_results[i]
        if isinstance(result, Exception):
            logger.error("task failed: %s", result)
"""
    )


def test_p010_no_finding_zip_iteration() -> None:
    _none(
        """\
import asyncio
async def run():
    results = await asyncio.gather(*tasks, return_exceptions=True)
    for item, result in zip(items, results):
        if isinstance(result, Exception):
            logger.error("task failed: %s", result)
"""
    )


def test_p010_no_finding_extend_alias_inspection() -> None:
    # Shape from atlan-anaplan-app app/extracts/models.py:119: the gather
    # results are copied into an accumulator with .extend() and the
    # accumulator is what gets enumerated and isinstance-checked.
    _none(
        """\
import asyncio
async def run():
    dest = []
    chunk_results = await asyncio.gather(*tasks, return_exceptions=True)
    dest.extend(chunk_results)
    for i, result in enumerate(dest):
        if isinstance(result, Exception):
            logger.error("task failed: %s", result)
"""
    )


def test_p010_no_finding_augassign_alias_inspection() -> None:
    # Same copy, written as `dest += chunk_results`.
    _none(
        """\
import asyncio
async def run():
    dest = []
    chunk_results = await asyncio.gather(*tasks, return_exceptions=True)
    dest += chunk_results
    for result in dest:
        if isinstance(result, Exception):
            logger.error("task failed: %s", result)
"""
    )


def test_p010_extend_alias_still_fires_when_uninspected() -> None:
    # The alias is tracked, not trusted: copying into an accumulator that is
    # never inspected is still a silent swallow.
    _single(
        """\
import asyncio
async def run():
    dest = []
    chunk_results = await asyncio.gather(*tasks, return_exceptions=True)
    dest.extend(chunk_results)
    return dest
""",
        "E010",
    )


def test_p010_no_finding_cancel_drain() -> None:
    # Shape from atlan-dataplex-app
    # app/services/comprehensive_discovery_service.py:2804 and :2820 — after a
    # batch timeout / CancelledError, every unfinished task is cancelled and the
    # bare gather drains the cancellations so they do not surface as
    # "exception was never retrieved" warnings. The results are by construction
    # CancelledError instances; there is nothing to inspect.
    _none(
        """\
import asyncio
async def run():
    try:
        results = await asyncio.wait_for(
            asyncio.gather(*tasks, return_exceptions=True),
            timeout=10,
        )
        for r in results:
            if isinstance(r, Exception):
                logger.error("task failed: %s", r)
    except TimeoutError:
        logger.warning("batch timed out", exc_info=True)
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
"""
    )


def test_p010_no_finding_cancel_drain_cancelled_error_handler() -> None:
    # Same drain inside `except asyncio.CancelledError:` (dataplex :2820).
    _none(
        """\
import asyncio
async def run():
    try:
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for r in results:
            if isinstance(r, Exception):
                logger.error("task failed: %s", r)
    except asyncio.CancelledError:
        logger.warning("batch cancelled", exc_info=True)
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
"""
    )


def test_p010_bare_gather_still_fires_when_cancelled_later() -> None:
    # The documented idiom is cancel-then-drain. A cancel that comes *after*
    # the gather does not drain results the gather already discarded, so the
    # bare gather must still fire.
    _single(
        """\
import asyncio
async def run():
    await asyncio.gather(*tasks, return_exceptions=True)
    for task in tasks:
        task.cancel()
""",
        "E010",
    )


def test_p010_bare_gather_still_fires_without_cancel() -> None:
    # A bare gather whose tasks were NOT cancelled must still fire — the drain
    # narrowing is scoped to the cancellation idiom only.
    _single(
        """\
import asyncio
async def run():
    await asyncio.gather(*tasks, return_exceptions=True)
""",
        "E010",
    )


def test_p010_bare_gather_still_fires_partial_cancel() -> None:
    # Only some of the gathered iterables were cancelled — still fires.
    _single(
        """\
import asyncio
async def run():
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, *others, return_exceptions=True)
""",
        "E010",
    )


# ── P011 — LoggingFilterUnsafeBody ───────────────────────────────────────────


def test_p011_unwrapped_filter_body() -> None:
    _single(
        """\
import logging

class RequestIdFilter(logging.Filter):
    def filter(self, record):
        record.request_id = get_request_id()
        return True
""",
        "E011",
    )


def test_p011_no_finding_wrapped_in_try() -> None:
    # P011 must not fire when the body IS wrapped; P004/P007 may still fire for
    # the inner except block (broad except, return without log) — only assert P011 absent.
    findings = _findings(
        """\
import logging

class RequestIdFilter(logging.Filter):
    def filter(self, record):
        try:
            record.request_id = get_request_id()
            return True
        except Exception:
            record.request_id = "unknown"
            return True
"""
    )
    assert "E011" not in findings


def test_p011_no_finding_non_filter_class() -> None:
    _none(
        """\
class MyHandler:
    def filter(self, record):
        record.x = 1
        return True
"""
    )


# ── P012 — UntypedBuiltinRaise ───────────────────────────────────────────────


@pytest.mark.parametrize("exc_name", sorted(BUILTIN_RAISES))
def test_p012_builtin_raise(exc_name: str) -> None:
    src = f"""\
def do_it():
    raise {exc_name}("something went wrong")
"""
    _single(src, "E012")


def test_p012_no_finding_in_post_init() -> None:
    _none(
        """\
from dataclasses import dataclass

@dataclass
class Config:
    value: int

    def __post_init__(self):
        if self.value < 0:
            raise ValueError("value must be non-negative")
"""
    )


def test_p012_no_finding_in_init() -> None:
    _none(
        """\
class Config:
    def __init__(self, value):
        if not isinstance(value, int):
            raise TypeError("value must be int")
        self.value = value
"""
    )


def test_p012_no_finding_in_field_validator() -> None:
    _none(
        """\
from pydantic import field_validator

class MyModel:
    @field_validator("name")
    def validate_name(cls, v):
        if not v:
            raise ValueError("name must not be empty")
        return v
"""
    )


@pytest.mark.parametrize(
    "decorator",
    [
        '@model_validator(mode="after")',
        '@field_validator("name")',
        "@root_validator(pre=True)",
        '@validator("name")',
        "@pydantic.model_validator(mode='before')",
    ],
)
def test_p012_no_finding_in_pydantic_validator(decorator: str) -> None:
    _none(
        f"""\
import pydantic
from pydantic import BaseModel, field_validator, model_validator, root_validator, validator

class MyModel(BaseModel):
    name: str

    {decorator}
    def _check(cls, values):
        if not values:
            raise ValueError("name must not be empty")
        return values
"""
    )


def test_p012_still_flags_value_error_outside_validator() -> None:
    # An undecorated method on the same model is ordinary code: the exemption
    # follows the validator decorator, not the class.
    _single(
        """\
from pydantic import BaseModel, model_validator

class MyModel(BaseModel):
    name: str

    def resolve(self):
        raise ValueError("cannot resolve")
""",
        "E012",
    )


@pytest.mark.parametrize(
    ("method", "exc_name"),
    [
        ("__getitem__", "KeyError"),
        ("__delitem__", "KeyError"),
        ("__missing__", "KeyError"),
        ("__getattr__", "AttributeError"),
        ("__next__", "StopIteration"),
    ],
)
def test_p012_no_finding_for_protocol_builtin_in_dunder(
    method: str, exc_name: str
) -> None:
    _none(
        f"""\
class Registry:
    def {method}(self, key):
        raise {exc_name}(key)
"""
    )


def test_p012_no_finding_for_stop_async_iteration_in_anext() -> None:
    _none(
        """\
class Pages:
    async def __anext__(self):
        raise StopAsyncIteration
"""
    )


@pytest.mark.parametrize(
    ("method", "exc_name"),
    [
        # A builtin the dunder's protocol does not name still escapes as an
        # opaque string; LookupError is the base, but Mapping.get catches only
        # KeyError.
        ("__getitem__", "ValueError"),
        ("__getitem__", "LookupError"),
        ("__getitem__", "RuntimeError"),
        ("__missing__", "TypeError"),
        ("__getattr__", "ValueError"),
        ("__getattr__", "KeyError"),
        ("__next__", "RuntimeError"),
    ],
)
def test_p012_still_flags_non_protocol_builtin_in_dunder(
    method: str, exc_name: str
) -> None:
    _single(
        f"""\
class Registry:
    def {method}(self, key):
        raise {exc_name}(key)
""",
        "E012",
    )


def test_p012_still_flags_key_error_in_ordinary_function() -> None:
    _single(
        """\
def lookup(table, key):
    if key not in table:
        raise KeyError(key)
    return table[key]
""",
        "E012",
    )


def test_p012_still_flags_key_error_in_function_nested_in_dunder() -> None:
    # The exemption is the dunder's own body; a helper defined inside it runs
    # under whatever calls it.
    _single(
        """\
class Registry:
    def __getitem__(self, key):
        def load():
            raise KeyError(key)
        return load
""",
        "E012",
    )


def test_p012_still_flags_key_error_in_module_level_dunder() -> None:
    # A module-level function named like a dunder implements no protocol.
    _single(
        """\
def __getitem__(key):
    raise KeyError(key)
""",
        "E012",
    )


def test_p012_still_flags_shadowed_key_error_in_dunder() -> None:
    # A module class named KeyError is not the builtin Mapping.get catches.
    src = """\
class KeyError(Exception):
    pass

class Registry:
    def __getitem__(self, key):
        raise KeyError(key)
"""
    assert [f.rule_id for f in scan_text(src, "fake.py")].count("E012") == 1


def test_p012_no_finding_for_builtins_module_key_error_in_dunder() -> None:
    _none(
        """\
import builtins

class Registry:
    def __getitem__(self, key):
        raise builtins.KeyError(key)
"""
    )


@pytest.mark.parametrize("method", ["__getitem__", "__delitem__"])
def test_p012_no_finding_for_index_error_in_sequence_dunder(method: str) -> None:
    # E012 never reports IndexError, so sequence implementations stay clean.
    _none(
        f"""\
class Rows:
    def {method}(self, index):
        raise IndexError(index)
"""
    )


@pytest.mark.parametrize(
    "decorator", ['@model_validator(mode="after")', "@root_validator"]
)
@pytest.mark.parametrize("exc_name", ["TypeError", "RuntimeError", "KeyError"])
def test_p012_still_flags_unconverted_builtin_in_model_validator(
    decorator: str, exc_name: str
) -> None:
    # Pydantic v2 converts only ValueError / AssertionError raised in a model
    # validator; any other builtin escapes the validator unconverted.
    _single(
        f"""\
from pydantic import BaseModel, model_validator, root_validator

class MyModel(BaseModel):
    name: str

    {decorator}
    def _check(cls, values):
        raise {exc_name}("bad values")
""",
        "E012",
    )


def test_p012_still_flags_shadowed_value_error_in_model_validator() -> None:
    src = """\
from pydantic import BaseModel, model_validator

class ValueError(Exception):
    pass

class MyModel(BaseModel):
    name: str

    @model_validator(mode="after")
    def _check(self):
        raise ValueError("bad values")
"""
    assert [f.rule_id for f in scan_text(src, "fake.py")].count("E012") == 1


_TOOLING_SRC = """\
def main():
    raise ValueError("bad manifest")
"""


@pytest.mark.parametrize(
    "file",
    [
        "tools/gen_docs.py",
        "tools/migrate/rewrite.py",
        "contract/merge_manifest.py",
        "contract\\merge_manifest.py",
    ],
)
def test_p012_no_finding_in_repo_root_tooling(file: str) -> None:
    findings = [f for f in scan_text(_TOOLING_SRC, file) if f.rule_id == "E012"]
    assert not findings, f"{file} is build tooling: {findings!r}"


@pytest.mark.parametrize(
    "file",
    [
        "fake.py",
        "tools.py",
        "contract.py",
        "app/tools/search.py",
        "app/contract/models.py",
        "src/tools/x.py",
    ],
)
def test_p012_still_flags_runtime_files_named_like_tooling(file: str) -> None:
    findings = [f for f in scan_text(_TOOLING_SRC, file) if f.rule_id == "E012"]
    assert len(findings) == 1, f"{file} is app code: {findings!r}"


def test_p012_tooling_scope_covers_only_e012() -> None:
    # The tooling roots drop E012 only; every other E-series rule still runs.
    src = """\
def main():
    try:
        run()
    except:
        pass
    raise ValueError("bad manifest")
"""
    tooling = sorted(f.rule_id for f in scan_text(src, "tools/gen.py"))
    app = sorted(f.rule_id for f in scan_text(src, "app/gen.py"))
    assert "E012" in app
    assert tooling and tooling == [r for r in app if r != "E012"]


def test_p012_no_finding_for_typed_error() -> None:
    # InternalError is a typed AppError leaf → P012 must not fire.
    # P018 may fire (bare parent leaf) — only assert P012 is absent.
    findings = _findings(
        """\
from application_sdk.errors import InternalError

def do_it():
    raise InternalError(message="something went wrong")
"""
    )
    assert "E012" not in findings


@pytest.mark.parametrize("decorator", ["task", "defn"])
def test_p012_activity_context_note(decorator: str) -> None:
    src = f"""\
@{decorator}
async def run():
    raise ValueError("something went wrong")
"""
    findings = [f for f in scan_text(src, "fake.py") if f.rule_id == "E012"]
    assert findings, "Expected E012 finding inside activity"
    assert "inside activity/task" in findings[0].message


def test_p012_no_finding_for_sentinel_translated_to_typed_error() -> None:
    src = """\
from application_sdk.errors import InvalidInputError

class MalformedPayloadError(InvalidInputError):
    code = "INVALID_INPUT_TEST_PAYLOAD"

def parse_payload(payload):
    try:
        if not isinstance(payload, dict):
            raise TypeError
        label = payload["label"]
        if not isinstance(label, str):
            raise ValueError
        return label
    except (TypeError, KeyError, ValueError):
        raise MalformedPayloadError(message="Malformed payload") from None
"""
    findings = [f for f in scan_text(src, "fake.py") if f.rule_id == "E012"]
    assert not findings, (
        f"translated parser sentinels should not raise E012: {findings!r}"
    )


def test_p012_still_flags_direct_writer_invariant_raise() -> None:
    _single(
        """\
def write_payload(output_file):
    if output_file is None:
        raise RuntimeError("output file was not opened")
""",
        "E012",
    )


def test_p012_still_flags_when_handler_raises_an_untyped_error() -> None:
    src = """\
def parse_payload(payload):
    try:
        if not isinstance(payload, str):
            raise TypeError("payload must be text")
    except TypeError:
        raise RuntimeError("invalid payload")
"""
    findings = [f for f in scan_text(src, "fake.py") if f.rule_id == "E012"]
    assert len(findings) == 2, (
        f"both untyped raises should remain flagged: {findings!r}"
    )


def test_p012_still_flags_conditional_or_reraised_sentinels() -> None:
    src = """\
from application_sdk.errors import InvalidInputError

class MalformedPayloadError(InvalidInputError):
    code = "INVALID_INPUT_TEST_PAYLOAD"

def conditional_translation(payload):
    try:
        if not isinstance(payload, str):
            raise TypeError
    except TypeError:
        if payload is None:
            raise MalformedPayloadError(message="Missing payload")
        return None

def untyped_reraise(payload):
    try:
        if not isinstance(payload, str):
            raise ValueError
    except ValueError:
        raise
"""
    findings = [f for f in scan_text(src, "fake.py") if f.rule_id == "E012"]
    assert len(findings) == 2, (
        f"conditional and raw re-raises should remain flagged: {findings!r}"
    )


def test_p012_does_not_apply_translation_from_try_else_or_nested_function() -> None:
    src = """\
from application_sdk.errors import InvalidInputError

class MalformedPayloadError(InvalidInputError):
    code = "INVALID_INPUT_TEST_PAYLOAD"

def parse_payload(payload):
    try:
        def deferred_parse():
            raise ValueError
        consume(payload)
    except ValueError:
        raise MalformedPayloadError(message="Malformed payload")
    else:
        raise TypeError
"""
    findings = [f for f in scan_text(src, "fake.py") if f.rule_id == "E012"]
    assert len(findings) == 2, (
        f"deferred and try-else raises should remain flagged: {findings!r}"
    )


def test_p012_inner_except_star_is_not_skipped_for_outer_translation() -> None:
    src = """\
from application_sdk.errors import InvalidInputError

class MalformedPayloadError(InvalidInputError):
    code = "INVALID_INPUT_TEST_PAYLOAD"

def parse_payload(payload):
    try:
        try:
            raise TypeError
        except* TypeError:
            pass
    except TypeError:
        raise MalformedPayloadError(message="Malformed payload")
"""
    findings = [f for f in scan_text(src, "fake.py") if f.rule_id == "E012"]
    assert len(findings) == 1, (
        f"the inner except* handler swallows the sentinel: {findings!r}"
    )


def test_p012_shadowed_builtin_handler_is_no_translation_boundary() -> None:
    src = """\
import builtins

from application_sdk.errors import InvalidInputError

class MalformedPayloadError(InvalidInputError):
    code = "INVALID_INPUT_TEST_PAYLOAD"

class TypeError(Exception):
    pass

def parse_payload(payload):
    try:
        raise builtins.TypeError
    except TypeError:
        raise MalformedPayloadError(message="Malformed payload")
"""
    findings = [f for f in scan_text(src, "fake.py") if f.rule_id == "E012"]
    assert len(findings) == 1, (
        f"the shadowed handler does not catch builtins.TypeError: {findings!r}"
    )


def test_p012_handler_rebinding_sdk_error_name_is_no_translation_boundary() -> None:
    src = """\
from application_sdk.errors import InvalidInputError

def parse_payload(payload):
    try:
        raise TypeError
    except TypeError as InvalidInputError:
        raise InvalidInputError()
"""
    findings = [f for f in scan_text(src, "fake.py") if f.rule_id == "E012"]
    assert len(findings) == 1, (
        f"the handler's as-name is the caught TypeError, not the SDK error: {findings!r}"
    )


def test_p012_builtins_qualified_sentinel_translated_to_typed_error() -> None:
    src = """\
import builtins

from application_sdk.errors import InvalidInputError

class MalformedPayloadError(InvalidInputError):
    code = "INVALID_INPUT_TEST_PAYLOAD"

def parse_payload(payload):
    try:
        raise builtins.TypeError
    except TypeError:
        raise MalformedPayloadError(message="Malformed payload") from None
"""
    findings = [f for f in scan_text(src, "fake.py") if f.rule_id == "E012"]
    assert not findings, f"unshadowed builtin handler translates: {findings!r}"


# ── P013 — LegacyAtlanErrorRaise ─────────────────────────────────────────────


@pytest.mark.parametrize(
    "exc_name",
    [n for n in sorted(LEGACY_ATLAN_ERRORS) if n != "IOError"],
)
def test_p013_legacy_error_raise(exc_name: str) -> None:
    src = f"""\
from application_sdk.common.error_codes import {exc_name}

def do_it():
    raise {exc_name}("SOME_CODE", "something went wrong")
"""
    _single(src, "E013")


def test_p013_ioerror_flagged_when_imported_from_error_codes() -> None:
    _single(
        """\
from application_sdk.common.error_codes import IOError

def do_it():
    raise IOError("IO_ERR", "failed")
""",
        "E013",
    )


def test_p013_ioerror_not_flagged_when_builtin() -> None:
    # IOError without import from error_codes — it's just the Python builtin alias
    _none(
        """\
def do_it():
    raise IOError("file error")
"""
    )


def test_p013_alias_from_error_codes_flagged() -> None:
    # from application_sdk.common.error_codes import IOError as AtlanIO
    # raise AtlanIO() — the alias must be tracked and E013 must fire.
    _single(
        """\
from application_sdk.common.error_codes import IOError as AtlanIO

def do_it():
    raise AtlanIO("IO_ERR", "failed")
""",
        "E013",
    )


def test_p013_alias_from_other_module_not_flagged() -> None:
    # import IOError as IOE from an unrelated module — must NOT fire E013.
    assert "E013" not in _findings(
        """\
from some_other_lib import IOError as IOE

def do_it():
    raise IOE("file error")
"""
    )


# ── P014 — ExceptLoopControlSwallow ──────────────────────────────────────────


def test_p014_except_continue_in_loop() -> None:
    _single(
        """\
for item in items:
    try:
        process(item)
    except ValueError:
        continue
""",
        "E014",
    )


def test_p014_except_break_in_loop() -> None:
    _single(
        """\
while True:
    try:
        run()
    except RuntimeError:
        break
""",
        "E014",
    )


def test_p014_no_finding_log_before_continue() -> None:
    _none(
        """\
for item in items:
    try:
        process(item)
    except ValueError:
        logger.debug("skipping item", exc_info=True)
        continue
"""
    )


def test_p014_no_finding_outside_loop() -> None:
    findings = _findings(
        """\
try:
    run()
except ValueError:
    pass
"""
    )
    assert "E014" not in findings


# ── P015 — ExceptionTextInErrorMessage ───────────────────────────────────────


def test_p015_fstring_exc_in_message() -> None:
    # P016 and P018 also fire on InternalError — only assert P015 is present.
    assert "E015" in _findings(
        """\
try:
    fetch()
except ValueError as e:
    raise InternalError(message=f"fetch failed: {e}")
"""
    )


def test_p015_str_exc_in_message() -> None:
    # P016 and P018 also fire — only assert P015 is present.
    assert "E015" in _findings(
        """\
try:
    fetch()
except ValueError as e:
    raise InternalError(message=str(e))
"""
    )


def test_p015_no_finding_static_message() -> None:
    # Static message is clean for P015; P018 still fires (bare InternalError leaf).
    assert "E015" not in _findings(
        """\
try:
    fetch()
except ValueError as e:
    raise InternalError(message="fetch failed", cause=e) from e
"""
    )


def test_p015_no_finding_no_message_kwarg() -> None:
    # No message= kwarg → P015 must not fire.
    assert "E015" not in _findings(
        """\
try:
    fetch()
except ValueError as e:
    raise InternalError(cause=e) from e
"""
    )


def test_p015_repr_exc_in_message() -> None:
    # repr(e) in message= should trigger E015.
    assert "E015" in _findings(
        """\
try:
    fetch()
except ValueError as e:
    raise InternalError(message=repr(e))
"""
    )


def test_p015_binop_concat_in_message() -> None:
    # String concatenation with str(e) in message= should trigger E015.
    assert "E015" in _findings(
        """\
try:
    fetch()
except ValueError as e:
    raise InternalError(message="upstream failed: " + str(e))
"""
    )


# ── E019 — ExceptionTextInContractField ──────────────────────────────────────


def test_e019_prescribes_the_statically_typed_error_form() -> None:
    from importlib.resources import files

    from conformance.suite.rules import get_rule

    rule = get_rule("E019")
    prose = (
        files("conformance")
        .joinpath("programs/areas/error-handling.prose.md")
        .read_text()
    )
    e019_prose = prose.split("**E019 ExceptionTextInContractField**", 1)[1].split(
        "- **E020", 1
    )[0]
    for text in (rule.full_description, e019_prose):
        assert "error=err.to_failure_details()" in " ".join(text.split())
        assert "`error=err`" not in text
        assert "message=err.message" not in text


def test_e019_finding_prescribes_the_statically_typed_error_form() -> None:
    (finding,) = [
        f
        for f in scan_text(
            """\
try:
    authenticate()
except ValueError as e:
    return AuthOutput(status="FAILED", message=str(e))
""",
            "fake.py",
        )
        if f.rule_id == "E019"
    ]
    assert "error=err.to_failure_details()" in finding.message
    assert "error=err;" not in finding.message
    assert "message=err.message" not in finding.message


def test_e019_str_exc_in_returned_contract() -> None:
    # `return AuthOutput(message=str(e))` inside an except block leaks exc text.
    # E004 (broad except) co-fires — assert E019 membership, like the E015 tests.
    assert "E019" in _findings(
        """\
try:
    authenticate()
except Exception as e:
    return AuthOutput(status="FAILED", message=str(e))
"""
    )


def test_e019_fstring_exc_in_appended_contract() -> None:
    # The dominant real shape: contract appended to a list, returned later.
    assert "E019" in _findings(
        """\
try:
    connect()
except Exception as e:
    checks.append(PreflightCheck(name="auth", passed=False, message=f"failed: {e}"))
"""
    )


def test_e019_nested_contract_in_return() -> None:
    # Exception text nested in a contract inside the returned envelope.
    assert "E019" in _findings(
        """\
try:
    connect()
except Exception as e:
    return PreflightOutput(checks=[PreflightCheck(message=f"failed: {e}")])
"""
    )


def test_e019_no_finding_static_message() -> None:
    # A stable, sanitised message= carries no exc text → E019 must not fire.
    _none(
        """\
try:
    authenticate()
except Exception as e:
    logger.warning("auth failed", exc_info=True)
    return AuthOutput(status="FAILED", message="Authentication failed")
"""
    )


def test_e019_no_finding_classified_typed_error() -> None:
    assert "E019" not in _findings(
        """\
try:
    authenticate()
except Exception as e:
    err = classify(e)
    return AuthOutput(status="FAILED", message=err.message, error=err)
"""
    )


def test_e019_no_finding_outside_except() -> None:
    # Same construction outside any except block → no exc binding → no E019.
    _none(
        """\
def build() -> AuthOutput:
    return AuthOutput(status="OK", message=f"connected as {user}")
"""
    )


def test_e019_no_double_fire_with_e015_on_raise() -> None:
    # A raise is E015's job — E019 must NOT also fire on it.
    assert "E019" not in _findings(
        """\
try:
    fetch()
except ValueError as e:
    raise InternalError(message=str(e))
"""
    )


def test_e019_suppressed_inline() -> None:
    _suppressed(
        """\
try:
    authenticate()
except Exception as e:
    return AuthOutput(message=str(e))  # conformance: ignore[E019] surfacing upstream auth error verbatim is intended here
""",
        "E019",
    )


# ── P016 — MissingExceptionChaining ──────────────────────────────────────────


def test_p016_raise_without_from() -> None:
    # P018 also fires (bare InternalError leaf) — only assert P016 is present.
    assert "E016" in _findings(
        """\
try:
    connect()
except ValueError as e:
    raise InternalError(message="connect failed")
"""
    )


def test_p016_no_finding_with_from() -> None:
    # 'from e' satisfies P016; P018 may still fire — only assert P016 is absent.
    assert "E016" not in _findings(
        """\
try:
    connect()
except ValueError as e:
    raise InternalError(message="connect failed") from e
"""
    )


def test_p016_no_finding_from_none() -> None:
    # 'from None' explicitly suppresses chaining — P016 must not fire.
    assert "E016" not in _findings(
        """\
try:
    connect()
except ValueError as e:
    raise InternalError(message="connect failed") from None
"""
    )


def test_p016_no_finding_bare_reraise() -> None:
    _none(
        """\
try:
    connect()
except ValueError:
    raise
"""
    )


def test_p016_no_finding_no_binding() -> None:
    # No 'as e' binding — chaining is not applicable; P016 must not fire.
    # P018 may fire (bare InternalError leaf) — only assert P016 is absent.
    assert "E016" not in _findings(
        """\
try:
    connect()
except ValueError:
    raise InternalError(message="connect failed")
"""
    )


_E016_CLASSIFIER_HELPER = """\
from application_sdk.errors import AppError, InternalError


def classify_problem(problem: Exception, *, operation: str) -> AppError:
    if isinstance(problem, AppError):
        return problem
    return InternalError(message=operation, cause=problem)
"""

_E016_CLASSIFIER_CALLER = """\
from sample.errors import classify_problem


def perform_operation():
    try:
        do_work()
    except Exception as problem:
        raise classify_problem(problem, operation="work")
"""


def test_e016_accepts_resolved_sdk_cause_classifier(tmp_path) -> None:
    """A resolved helper that carries the caught exception into an SDK error preserves its wire cause."""
    files = {
        "sample/__init__.py": "",
        "sample/errors.py": _E016_CLASSIFIER_HELPER,
        "sample/handler.py": _E016_CLASSIFIER_CALLER,
    }
    assert "E016" not in _scan_repo(tmp_path, files, "sample/handler.py")


@pytest.mark.parametrize(
    "returned_error",
    [
        "InternalError(message=operation)",
        "InternalError(message=operation, cause=str(problem))",
        "LocalFailure(message=operation, cause=problem)",
    ],
    ids=["no-cause", "stringified-cause", "non-sdk-cause"],
)
def test_e016_still_flags_classifier_without_proven_sdk_cause(
    tmp_path, returned_error: str
) -> None:
    helper = f"""\
from application_sdk.errors import AppError, InternalError


class LocalFailure(Exception):
    pass


def classify_problem(problem: Exception, *, operation: str) -> AppError:
    if isinstance(problem, AppError):
        return problem
    return {returned_error}
"""
    files = {
        "sample/__init__.py": "",
        "sample/errors.py": helper,
        "sample/handler.py": _E016_CLASSIFIER_CALLER,
    }
    assert "E016" in _scan_repo(tmp_path, files, "sample/handler.py")


def test_e016_accepts_direct_sdk_error_cause_without_python_chain() -> None:
    """An SDK-visible cause is sufficient even if the raise omits ``from``."""
    assert "E016" not in _findings(
        """\
from application_sdk.errors import InternalError

try:
    do_work()
except Exception as problem:
    raise InternalError(message="operation failed", cause=problem)
"""
    )


def test_e016_still_flags_direct_sdk_error_without_cause() -> None:
    """A fresh SDK error without a cause or Python chain still drops the caught failure."""
    assert "E016" in _findings(
        """\
from application_sdk.errors import InternalError

try:
    do_work()
except Exception as problem:
    raise InternalError(message="operation failed")
"""
    )


@pytest.mark.parametrize(
    "unrelated_binding",
    [
        "def describe(classify_problem):\n    return classify_problem\n",
        "def describe():\n    classify_problem = None\n    return classify_problem\n",
        "class Wrapper:\n    classify_problem = None\n",
    ],
    ids=["other-function-parameter", "other-function-local", "class-attribute"],
)
def test_e016_imported_classifier_survives_unrelated_local_binding(
    tmp_path, unrelated_binding: str
) -> None:
    """A binding in another scope does not shadow the imported helper at the raise."""
    files = {
        "sample/__init__.py": "",
        "sample/errors.py": _E016_CLASSIFIER_HELPER,
        "sample/handler.py": f"{_E016_CLASSIFIER_CALLER}\n\n{unrelated_binding}",
    }
    assert "E016" not in _scan_repo(tmp_path, files, "sample/handler.py")


@pytest.mark.parametrize(
    "shadow",
    [
        "classify_problem = str\n",
        "def refresh():\n    global classify_problem\n",
    ],
    ids=["module-rebinding", "global-declaration"],
)
def test_e016_still_flags_rebound_imported_classifier(tmp_path, shadow: str) -> None:
    files = {
        "sample/__init__.py": "",
        "sample/errors.py": _E016_CLASSIFIER_HELPER,
        "sample/handler.py": f"{_E016_CLASSIFIER_CALLER}\n\n{shadow}",
    }
    assert "E016" in _scan_repo(tmp_path, files, "sample/handler.py")


def test_e016_still_flags_classifier_shadowed_at_the_raise(tmp_path) -> None:
    caller = _E016_CLASSIFIER_CALLER.replace(
        "def perform_operation():", "def perform_operation(classify_problem=str):"
    )
    files = {
        "sample/__init__.py": "",
        "sample/errors.py": _E016_CLASSIFIER_HELPER,
        "sample/handler.py": caller,
    }
    assert "E016" in _scan_repo(tmp_path, files, "sample/handler.py")


@pytest.mark.parametrize(
    "source",
    [
        """\
from application_sdk.errors import InternalError

InternalError = RuntimeError

try:
    do_work()
except Exception as problem:
    raise InternalError(message="operation failed", cause=problem)
""",
        """\
from application_sdk.errors import InternalError


def run(InternalError=RuntimeError):
    try:
        do_work()
    except Exception as problem:
        raise InternalError(message="operation failed", cause=problem)
""",
        """\
from application_sdk.errors import InternalError

try:
    do_work()
except Exception as problem:
    raise InternalError(message="operation failed", cause=problem, **extra)
""",
        """\
from application_sdk.errors import InternalError

try:
    do_work()
except Exception as problem:
    raise InternalError(*details, cause=problem)
""",
    ],
    ids=["module-rebound", "parameter-shadow", "unpacked-keywords", "unpacked-args"],
)
def test_e016_still_flags_unproven_direct_sdk_cause(source: str) -> None:
    """``cause=`` only counts when the call really builds the proven SDK error."""
    assert "E016" in _findings(source)


def test_e016_accepts_sdk_cause_through_module_alias() -> None:
    assert "E016" not in _findings(
        """\
from application_sdk import errors

try:
    do_work()
except Exception as problem:
    raise errors.InternalError(message="operation failed", cause=problem)
"""
    )


# ── P017 — SecretNamedEvidenceKey ────────────────────────────────────────────


@pytest.mark.parametrize("suffix", ["_secret", "_password", "_token"])
def test_p017_secret_suffix(suffix: str) -> None:
    # P018 also fires (bare InternalError leaf) — only assert P017 is present.
    src = f"""\
raise InternalError(message="auth failed", api{suffix}="hunter2")
"""
    assert "E017" in _findings(src)


def test_p017_direct_raise_fires_exactly_once() -> None:
    # raise InternalError(api_secret=...) must produce exactly one E017 finding.
    # Previously _check_p017_call re-fired on the inner Call after visit_Raise
    # had already fired via _check_p017_raise, doubling the count.
    findings = _findings('raise InternalError(message="x", api_secret="hunter2")\n')
    assert findings.count("E017") == 1


def test_p017_no_finding_safe_key() -> None:
    # Safe key → P017 must not fire; P018 may fire.
    assert "E017" not in _findings(
        """\
raise InternalError(message="auth failed", credential_name="my-cred")
"""
    )


def test_p017_no_finding_token_type() -> None:
    # "token_type" does not end with the forbidden suffixes → P017 must not fire.
    assert "E017" not in _findings(
        """\
raise InternalError(message="auth failed", token_type="Bearer")
"""
    )


# ── P018 — BareParentLeafRaise ───────────────────────────────────────────────


@pytest.mark.parametrize("leaf", sorted(LEAF_CLASSES - {"InternalError"}))
def test_p018_bare_leaf(leaf: str) -> None:
    src = f"""\
def fail():
    raise {leaf}(message="something went wrong")
"""
    _single(src, "E018")


def test_p018_no_finding_for_external_precondition_translated_to_domain_error() -> None:
    src = """\
from backend_store.exceptions import PreconditionError
from application_sdk.errors import DependencyUnavailableError

class CheckpointConflict(DependencyUnavailableError):
    code = "DEPENDENCY_UNAVAILABLE_SYNTHETIC_CHECKPOINT_CONFLICT"

def update_local():
    raise PreconditionError("concurrent update")

def write_checkpoint():
    try:
        update_local()
    except PreconditionError:
        raise CheckpointConflict(message="retry")
"""
    assert "E018" not in _findings(src)


@pytest.mark.parametrize(
    ("imports", "raised_type"),
    [
        (
            "from application_sdk.errors import PreconditionError",
            "PreconditionError",
        ),
        (
            "import application_sdk.errors as sdk_errors",
            "sdk_errors.PreconditionError",
        ),
    ],
)
def test_p018_sdk_precondition_leaf_still_flagged(
    imports: str, raised_type: str
) -> None:
    _single(
        f"""\\
{imports}

def fail():
    raise {raised_type}(message="state conflict")
""",
        "E018",
    )


def test_p018_non_exception_module_import_still_flagged() -> None:
    _single(
        """
from domain_errors import PreconditionError

def fail():
    raise PreconditionError(message="state conflict")
""",
        "E018",
    )


@pytest.mark.parametrize("local_first", [True, False])
def test_p018_function_local_import_does_not_mask_module_sdk_leaf(
    local_first: bool,
) -> None:
    local = """\
def translate():
    from backend_store.exceptions import PreconditionError
    raise PreconditionError("concurrent update")
"""
    sdk = """\
def fail():
    raise PreconditionError(message="state conflict")
"""
    body = local + "\n" + sdk if local_first else sdk + "\n" + local
    src = "from application_sdk.errors import PreconditionError\n\n" + body
    # The module-level SDK leaf raise must still be flagged; the name's
    # provenance is ambiguous, so the local raise is flagged conservatively too.
    sdk_line = (
        src.splitlines().index('    raise PreconditionError(message="state conflict")')
        + 1
    )
    e018_lines = [f.line for f in scan_text(src, "fake.py") if f.rule_id == "E018"]
    assert sdk_line in e018_lines


def test_p018_unresolved_precondition_leaf_still_flagged() -> None:
    _single(
        """\\
def fail():
    raise PreconditionError(message="state conflict")
""",
        "E018",
    )


@pytest.mark.parametrize(
    ("imports", "cancelled_error"),
    [
        ("import asyncio", "asyncio.CancelledError()"),
        ("import asyncio as tasklib", "tasklib.CancelledError()"),
        ("from asyncio import CancelledError", "CancelledError()"),
    ],
)
def test_p018_no_finding_stdlib_asyncio_cancelled_error(
    imports: str, cancelled_error: str
) -> None:
    _none(
        f"""\
{imports}

async def cancel_work():
    raise {cancelled_error}
"""
    )


def test_p018_no_finding_dotted_asyncio_exceptions_import() -> None:
    _none(
        """\
import asyncio.exceptions

async def cancel_work():
    raise asyncio.exceptions.CancelledError()
"""
    )


def test_p018_rebound_asyncio_name_is_not_trusted() -> None:
    # The name was rebound after the import, so it no longer names the stdlib module.
    _single(
        """\
import asyncio
import domain_errors

asyncio = domain_errors

def fail():
    raise asyncio.CancelledError(message="operation stopped")
""",
        "E018",
    )


def test_p018_sdk_cancelled_error_still_flagged() -> None:
    _single(
        """\
def fail():
    raise application_sdk.errors.CancelledError(message="operation stopped")
""",
        "E018",
    )


def test_p018_other_module_aliased_as_asyncio_still_flagged() -> None:
    _single(
        """\
import domain_errors as asyncio

def fail():
    raise asyncio.CancelledError(message="operation stopped")
""",
        "E018",
    )


def test_p018_no_finding_classification_pending() -> None:
    _none(
        """\
def fail():
    raise InternalError(classification_pending=True)
"""
    )


def test_p018_internal_error_without_classification_pending_flagged() -> None:
    _single(
        """\
def fail():
    raise InternalError(message="oops")
""",
        "E018",
    )


def test_p018_no_finding_subclass_not_in_leaf_list() -> None:
    # A domain subclass with a different name — not in LEAF_CLASSES
    _none(
        """\
def fail():
    raise EngineNotInitializedError(message="engine missing")
"""
    )


# ── Suppression behaviour ─────────────────────────────────────────────────────


def test_suppression_trailing_comment() -> None:
    src = """\
try:
    do_something()
except:  # conformance: ignore[E001] test_only path
    pass
"""
    _suppressed(src, "E001")


def test_suppression_own_line_above() -> None:
    # Directive must be on the line directly above the except keyword (line-1).
    src = """\
try:
    do_something()
# conformance: ignore[E002] StopIteration expected in manual iterator
except StopIteration:
    pass
"""
    fs = scan_text(src, "fake.py")
    p002 = [f for f in fs if f.rule_id == "E002"]
    assert p002, "No E002 finding emitted"
    assert all(f.suppressed for f in p002), "E002 not suppressed"


def test_suppression_wrong_rule_id_does_not_suppress() -> None:
    src = """\
try:
    do_something()
except:  # conformance: ignore[E999] not the right rule
    pass
"""
    fs = scan_text(src, "fake.py")
    p001 = [f for f in fs if f.rule_id == "E001"]
    assert p001, "No E001 finding"
    assert not any(f.suppressed for f in p001), "E001 should not be suppressed"


def test_suppression_without_rule_ids_suppresses_all() -> None:
    src = """\
try:
    do_something()
except:  # conformance: ignore intentional
    pass
"""
    _suppressed(src, "E001")


def test_suppression_justification_captured() -> None:
    src = """\
try:
    do_something()
except:  # conformance: ignore[E001] best-effort cleanup path
    pass
"""
    fs = scan_text(src, "fake.py")
    p001 = [f for f in fs if f.rule_id == "E001" and f.suppressed]
    assert p001
    assert p001[0].suppression_justification == "best-effort cleanup path"


# ── noqa mapping ─────────────────────────────────────────────────────────────


def test_noqa_s110_suppresses_e001() -> None:
    src = """\
try:
    do_something()
except:  # noqa: S110 — best-effort cleanup, never block shutdown
    pass
"""
    _suppressed(src, "E001")


def test_noqa_s110_suppresses_e002() -> None:
    src = """\
try:
    do_something()
except StopIteration:  # noqa: S110 — manual iterator sentinel, not an error
    pass
"""
    _suppressed(src, "E002")


def test_noqa_ble001_suppresses_e004() -> None:
    src = """\
def handler():
    try:
        work()
    except Exception:  # noqa: BLE001 — top-level worker loop, logged by framework
        pass
"""
    fs = scan_text(src, "fake.py")
    e004 = [f for f in fs if f.rule_id == "E004"]
    assert e004, "no E004 finding"
    assert all(f.suppressed for f in e004)


def test_noqa_s112_suppresses_e014() -> None:
    src = """\
for item in items:
    try:
        process(item)
    except ValueError:  # noqa: S112 — skip malformed items, caller logs summary
        continue
"""
    _suppressed(src, "E014")


def test_noqa_multiple_codes_suppresses_all_mapped() -> None:
    # BLE001 → E004, S110 → E002; both should be suppressed
    src = """\
def handler():
    try:
        work()
    except Exception:  # noqa: BLE001, S110 — readiness probe loop, silence is intentional
        pass
"""
    fs = scan_text(src, "fake.py")
    suppressed_ids = {f.rule_id for f in fs if f.suppressed}
    assert "E002" in suppressed_ids
    assert "E004" in suppressed_ids


def test_noqa_uses_trailing_text_as_justification() -> None:
    src = """\
try:
    do_something()
except:  # noqa: S110 — best-effort observability; never block the workflow
    pass
"""
    fs = scan_text(src, "fake.py")
    e001 = [f for f in fs if f.rule_id == "E001" and f.suppressed]
    assert e001
    assert (
        e001[0].suppression_justification
        == "best-effort observability; never block the workflow"
    )


def test_noqa_without_justification_not_accepted() -> None:
    src = """\
try:
    do_something()
except:  # noqa: S110
    pass
"""
    fs = scan_text(src, "fake.py")
    e001 = [f for f in fs if f.rule_id == "E001"]
    assert e001, "no E001 finding"
    assert not any(f.suppressed for f in e001)


def test_noqa_bare_not_accepted() -> None:
    src = """\
try:
    do_something()
except:  # noqa
    pass
"""
    fs = scan_text(src, "fake.py")
    e001 = [f for f in fs if f.rule_id == "E001"]
    assert e001, "no E001 finding"
    assert not any(f.suppressed for f in e001)


def test_noqa_unknown_code_not_accepted() -> None:
    src = """\
try:
    do_something()
except:  # noqa: B001 — some other tool's code, not in our mapping
    pass
"""
    fs = scan_text(src, "fake.py")
    e001 = [f for f in fs if f.rule_id == "E001"]
    assert e001, "no E001 finding"
    assert not any(f.suppressed for f in e001)


def test_noqa_wrong_code_does_not_suppress_unmapped_rule() -> None:
    # S110 maps to E001/E002, not E004 — broad catch should still fire
    src = """\
def handler():
    try:
        work()
    except Exception:  # noqa: S110 — only suppresses the pass, not the broad catch
        pass
"""
    fs = scan_text(src, "fake.py")
    e004 = [f for f in fs if f.rule_id == "E004"]
    assert e004, "no E004 finding"
    assert not any(f.suppressed for f in e004)


def test_suppressed_finding_has_sarif_suppression_record(tmp_path: Path) -> None:
    """Suppressed finding is emitted as SARIF kind=fail with suppressions entry."""
    src_file = tmp_path / "target.py"
    src_file.write_text(
        """\
try:
    do_something()
except:  # conformance: ignore[E001] test
    pass
"""
    )
    sarif_file = tmp_path / "out.sarif"
    main(
        [
            "--root",
            str(tmp_path),
            "--sarif-output",
            str(sarif_file),
            str(src_file),
        ]
    )
    report = SarifReport.model_validate(msgspec.json.decode(sarif_file.read_text()))
    p001_results = [r for r in report.runs[0].results if r.rule_id == "E001"]
    assert p001_results, "No E001 result in SARIF"
    suppressed = [r for r in p001_results if r.suppressions]
    assert suppressed, "E001 result has no suppressions entry"
    assert derive_disposition(suppressed[0]) == Disposition.SUPPRESSED


# ── Scan syntax error ─────────────────────────────────────────────────────────


def test_scan_text_syntax_error_returns_empty() -> None:
    assert scan_text("def (", "bad.py") == []


# ── End-to-end via main() ─────────────────────────────────────────────────────


def test_main_exit_1_on_block_violation(tmp_path: Path) -> None:
    """main() exits 1 when a BLOCK-tier rule fires (E001)."""
    src_file = tmp_path / "target.py"
    src_file.write_text(
        """\
try:
    do_something()
except:
    pass
"""
    )
    code = main(["--root", str(tmp_path), str(src_file)])
    assert code == 1


def test_main_exit_0_when_clean(tmp_path: Path) -> None:
    """main() exits 0 when no findings."""
    src_file = tmp_path / "target.py"
    src_file.write_text("x = 1\n")
    code = main(["--root", str(tmp_path), str(src_file)])
    assert code == 0


def test_main_exit_0_warn_only(tmp_path: Path) -> None:
    """main() exits 0 when only WARN-tier rules fire (WARN ≠ BLOCK → exit 0)."""
    # P005 is WARN tier
    src_file = tmp_path / "target.py"
    src_file.write_text(
        """\
try:
    run()
except ValueError:
    logger.warning("failed")
"""
    )
    code = main(["--root", str(tmp_path), str(src_file)])
    assert code == 0


def test_main_exit_0_suppressed_block(tmp_path: Path) -> None:
    """Suppressed BLOCK finding does not affect exit code."""
    src_file = tmp_path / "target.py"
    src_file.write_text(
        """\
try:
    do_something()
except:  # conformance: ignore[E001] test
    pass
"""
    )
    code = main(["--root", str(tmp_path), str(src_file)])
    assert code == 0


def test_main_sarif_validates(tmp_path: Path) -> None:
    """Emitted SARIF validates against the official schema."""
    src_file = tmp_path / "target.py"
    src_file.write_text(
        """\
try:
    do_something()
except:
    pass
"""
    )
    sarif_file = tmp_path / "out.sarif"
    main(
        [
            "--root",
            str(tmp_path),
            "--sarif-output",
            str(sarif_file),
            "--validate",
            str(src_file),
        ]
    )
    report = SarifReport.model_validate(msgspec.json.decode(sarif_file.read_text()))
    validate_sarif(report)


def test_main_p001_result_is_failing(tmp_path: Path) -> None:
    """E001 violation produces a FAILING disposition."""
    src_file = tmp_path / "target.py"
    src_file.write_text(
        """\
try:
    do_something()
except:
    pass
"""
    )
    sarif_file = tmp_path / "out.sarif"
    main(
        [
            "--root",
            str(tmp_path),
            "--sarif-output",
            str(sarif_file),
            str(src_file),
        ]
    )
    report = SarifReport.model_validate(msgspec.json.decode(sarif_file.read_text()))
    failing = [
        r
        for r in report.runs[0].results
        if derive_disposition(r) == Disposition.FAILING
    ]
    assert any(r.rule_id == "E001" for r in failing)


# ── discover() — dot-dir exclusion ───────────────────────────────────────────


def test_discover_excludes_dot_prefixed_dirs(tmp_path: Path) -> None:
    """discover() must skip any .py file whose path includes a dot-prefixed dir."""
    from conformance.suite.checks.error_handling import discover

    # Normal application code — should be discovered
    app_dir = tmp_path / "application_sdk" / "utils"
    app_dir.mkdir(parents=True)
    app_file = app_dir / "helpers.py"
    app_file.write_text("x = 1\n")

    # Files under dot-prefixed dirs — must be excluded
    for dotdir in [".github/scripts", ".claude/skills/foo", ".mothership/scripts"]:
        d = tmp_path / Path(dotdir)
        d.mkdir(parents=True)
        (d / "script.py").write_text("x = 1\n")

    found = discover(tmp_path)
    uris = {p.relative_to(tmp_path).as_posix() for p in found}
    assert "application_sdk/utils/helpers.py" in uris
    assert not any(
        u.startswith(".") for p in found for u in [p.relative_to(tmp_path).as_posix()]
    )


def test_discover_includes_nested_non_dot_dirs(tmp_path: Path) -> None:
    """discover() still finds files in deeply nested non-dot dirs."""
    from conformance.suite.checks.error_handling import discover

    deep = tmp_path / "application_sdk" / "a" / "b" / "c"
    deep.mkdir(parents=True)
    f = deep / "module.py"
    f.write_text("x = 1\n")

    found = discover(tmp_path)
    assert f in found


# ── runner --exclude option ───────────────────────────────────────────────────


def test_runner_exclude_drops_prefixed_paths(tmp_path: Path) -> None:
    """runner main() --exclude silently skips files under excluded prefixes."""
    from conformance.suite.runner import main as runner_main

    # A violating file under tools/ (excluded)
    tools_dir = tmp_path / "tools" / "migrate"
    tools_dir.mkdir(parents=True)
    (tools_dir / "script.py").write_text("try:\n    x = 1\nexcept:\n    pass\n")

    # A violating file under application_sdk/ (NOT excluded)
    app_dir = tmp_path / "application_sdk"
    app_dir.mkdir(parents=True)
    (app_dir / "module.py").write_text("try:\n    x = 1\nexcept:\n    pass\n")

    sarif_file = tmp_path / "out.sarif"
    exit_code = runner_main(
        [
            "--repo",
            str(tmp_path),
            "--series",
            "E",
            "--exclude",
            "tools/",
            "--output",
            str(sarif_file),
        ]
    )

    report = SarifReport.model_validate(msgspec.json.decode(sarif_file.read_text()))
    uris = {
        r.locations[0].physical_location.artifact_location.uri
        for r in report.runs[0].results
        if r.locations
        and r.locations[0].physical_location is not None
        and r.locations[0].physical_location.artifact_location is not None
    }
    # tools/migrate/script.py must not appear
    assert not any("tools/" in u for u in uris)
    # application_sdk/module.py must appear
    assert any("application_sdk/" in u for u in uris)
    # Gate is still 1 because application_sdk violation is BLOCK
    assert exit_code == 1


def test_runner_exclude_matches_on_path_component_boundary(tmp_path: Path) -> None:
    """--exclude 'tools' drops tools/ but NOT a sibling like tools_extra/.

    Prefix matching is anchored to path-component boundaries: a bare prefix only
    excludes that exact directory (or file), never a same-stem sibling.
    """
    from conformance.suite.runner import main as runner_main

    # Excluded: tools/ itself.
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "a.py").write_text("try:\n    x = 1\nexcept:\n    pass\n")

    # NOT excluded: tools_extra/ shares the stem but is a different component.
    (tmp_path / "tools_extra").mkdir()
    (tmp_path / "tools_extra" / "b.py").write_text(
        "try:\n    x = 1\nexcept:\n    pass\n"
    )

    sarif_file = tmp_path / "out.sarif"
    runner_main(
        [
            "--repo",
            str(tmp_path),
            "--series",
            "E",
            "--exclude",
            "tools",
            "--output",
            str(sarif_file),
        ]
    )

    report = SarifReport.model_validate(msgspec.json.decode(sarif_file.read_text()))
    uris = {
        r.locations[0].physical_location.artifact_location.uri
        for r in report.runs[0].results
        if r.locations
        and r.locations[0].physical_location is not None
        and r.locations[0].physical_location.artifact_location is not None
    }
    assert not any(u.startswith("tools/") for u in uris)  # tools/ excluded
    assert any(u.startswith("tools_extra/") for u in uris)  # sibling kept


def test_runner_exclude_all_paths_exits_0(tmp_path: Path) -> None:
    """Excluding all paths with violations produces exit code 0."""
    from conformance.suite.runner import main as runner_main

    tools_dir = tmp_path / "tools"
    tools_dir.mkdir()
    (tools_dir / "script.py").write_text("try:\n    x = 1\nexcept:\n    pass\n")

    sarif_file = tmp_path / "out.sarif"
    exit_code = runner_main(
        [
            "--repo",
            str(tmp_path),
            "--series",
            "E",
            "--exclude",
            "tools/",
            "--output",
            str(sarif_file),
        ]
    )
    assert exit_code == 0


def test_runner_exclude_empty_string_is_noop(tmp_path: Path) -> None:
    """--exclude '' (empty) does not drop any paths."""
    from conformance.suite.runner import main as runner_main

    app_dir = tmp_path / "application_sdk"
    app_dir.mkdir()
    (app_dir / "module.py").write_text("try:\n    x = 1\nexcept:\n    pass\n")

    sarif_file = tmp_path / "out.sarif"
    exit_code = runner_main(
        [
            "--repo",
            str(tmp_path),
            "--series",
            "E",
            "--exclude",
            "",
            "--output",
            str(sarif_file),
        ]
    )
    assert exit_code == 1  # violation still found


# ── E020 HttpFailureToEmptyReturn ──────────────────────────────────────────────


def test_e020_fires_on_not_is_success_return_empty_list() -> None:
    assert "E020" in _findings(
        """\
async def fetch():
    response = await client.execute_http_get(url)
    if response is None or not response.is_success:
        logger.warning("failed")
        return []
"""
    )


def test_e020_fires_on_not_ok_bare_return() -> None:
    assert "E020" in _findings(
        """\
def fetch():
    resp = client.get(url)
    if not resp.ok:
        return
"""
    )


def test_e020_fires_on_status_code_comparison_return_none() -> None:
    assert "E020" in _findings(
        """\
def fetch():
    resp = client.get(url)
    if resp.status_code >= 400:
        return None
"""
    )


def test_e020_no_finding_on_success_check_returning_empty() -> None:
    # status_code == 204 is a SUCCESS check; bare return exits a loop normally.
    _none(
        """\
def poll():
    r = client.get(url)
    if r.status_code == 204:
        return
"""
    )


def test_e020_no_finding_on_bounded_2xx_success_return() -> None:
    # The return is guarded by the success range; a non-2xx response raises.
    _none(
        """\
def publish(response):
    if 200 <= response.status_code < 300:
        return
    raise UpstreamError("publish failed")
"""
    )


def test_e020_fires_on_empty_else_of_bounded_2xx_success_check() -> None:
    assert "E020" in _findings(
        """\
def fetch(response):
    if 200 <= response.status_code < 300:
        return response.json()
    else:
        return []
"""
    )


def test_e020_no_finding_on_and_joined_2xx_success_return() -> None:
    _none(
        """\
def publish(response):
    if response.status_code >= 200 and response.status_code < 300:
        return []
    raise UpstreamError("publish failed")
"""
    )


def test_e020_fires_on_empty_else_of_and_joined_2xx_success_check() -> None:
    assert "E020" in _findings(
        """\
def fetch(response):
    if response.status_code >= 200 and response.status_code < 300:
        return response.json()
    else:
        return []
"""
    )


def test_e020_fires_when_chained_bounds_span_different_responses() -> None:
    # a.status_code == 200, b.status_code == 500 satisfies the test.
    assert "E020" in _findings(
        """\
def fetch(a, b):
    if a.status_code <= 200 <= b.status_code:
        return []
"""
    )


def test_e020_fires_when_and_joined_bounds_span_different_responses() -> None:
    assert "E020" in _findings(
        """\
def fetch(a, b):
    if a.status_code >= 200 and b.status_code < 300:
        return []
"""
    )


def test_e020_fires_on_status_code_not_200_return_none() -> None:
    assert "E020" in _findings(
        """\
def fetch(response):
    if response.status_code != 200:
        return None
"""
    )


def test_e020_no_finding_on_plain_none_guard() -> None:
    # No HTTP-response marker — an ordinary guard clause, not the hazard.
    _none(
        """\
def f(x):
    if x is None:
        return []
    return x
"""
    )


def test_e020_no_finding_when_failure_branch_raises() -> None:
    src = """\
def fetch():
    resp = client.get(url)
    if not resp.is_success:
        raise DependencyUnavailableError("upstream down")
    return resp.json()
"""
    assert "E020" not in _findings(src)


def test_e020_no_finding_when_failure_branch_returns_value() -> None:
    src = """\
def fetch():
    resp = client.get(url)
    if not resp.is_success:
        return resp.json()
"""
    assert "E020" not in _findings(src)


def test_e020_suppressed_inline() -> None:
    _suppressed(
        """\
async def fetch():
    response = await client.execute_http_get(url)
    if not response.is_success:
        return []  # conformance: ignore[E020] empty result is the documented contract for this optional probe
""",
        "E020",
    )


def test_e020_no_finding_on_success_and_unrelated_is_none() -> None:
    # HTTP 200 + empty/None body → return empty page is a legitimate connector
    # idiom: the marker check is success-shaped, the `is None` is on another var.
    _none(
        """\
def fetch(resp, parsed):
    if resp.is_success and parsed is None:
        return []
"""
    )


def test_e020_no_finding_on_success_or_unrelated_is_none() -> None:
    _none(
        """\
def fetch(resp, x):
    if resp.is_success or x is None:
        return []
"""
    )


def test_e020_fires_on_elif_failure_branch() -> None:
    # elif parses as a nested If in orelse; visit_If recurses and fires once.
    assert (
        _findings(
            """\
def fetch(resp):
    if resp is None:
        return None
    elif not resp.ok:
        return []
    return resp.json()
"""
        ).count("E020")
        == 1
    )


def test_e020_fires_twice_on_sequential_failure_guards() -> None:
    assert (
        _findings(
            """\
def fetch(client):
    a = client.get("/a")
    if not a.is_success:
        return []
    b = client.get("/b")
    if not b.is_success:
        return []
"""
        ).count("E020")
        == 2
    )


def test_e020_fires_on_success_test_with_empty_else() -> None:
    # Polarity mirror: success in the test → the else is the failure branch.
    assert "E020" in _findings(
        """\
def fetch(resp):
    if resp.is_success:
        return resp.json()
    else:
        return []
"""
    )


def test_e020_fires_on_status_200_with_empty_else() -> None:
    assert "E020" in _findings(
        """\
def fetch(resp):
    if resp.status_code == 200:
        return resp.json()
    else:
        return None
"""
    )


def test_e020_no_finding_when_else_raises() -> None:
    _none(
        """\
def fetch(resp):
    if resp.is_success:
        return resp.json()
    else:
        raise UpstreamError("source failed")
"""
    )


def test_e020_no_finding_on_empty_else_of_ambiguous_boolop() -> None:
    # `resp.is_success and parsed` — the else also fires when parsed is falsy on a
    # successful response, so the else is not purely a remote-failure path.
    _none(
        """\
def fetch(resp, parsed):
    if resp.is_success and parsed:
        return parsed
    else:
        return []
"""
    )


def test_e020_no_finding_on_empty_body_of_success_test() -> None:
    # `if resp.is_success: return []` — empty result on the SUCCESS path is a
    # legitimate empty-result-set, not the hazard; only the else is scanned.
    _none(
        """\
def fetch(resp):
    if resp.is_success:
        return []
    raise UpstreamError("source failed")
"""
    )


# ── E020 exemption: a logged per-object skip on a permanent client rejection ──
#
# Inside a batch, a single object the source permanently rejects (400/404/410:
# dropped between listing and fetch, or invalid) is a skip, not a run-wide
# failure. Turning that skip into a raise made one bad object fail a whole
# extraction. Transient outcomes and bare failure guards still fire.

_E020_PER_OBJECT_SKIP = """\
async def fetch_table_details(client, name):
    response = await client.get(name)
    if response is None or not response.is_success:
        if response is not None and response.status_code in (400, 404):
            logger.warning(
                "Skipping %s: source rejected it with HTTP %s (%s)",
                name,
                response.status_code,
                error_reason(response),
            )
            return {}
        raise SourceApiUnavailableError(f"detail fetch failed for {name}")
    return response.json()
"""


def test_e020_no_finding_on_logged_permanent_4xx_per_object_skip() -> None:
    assert "E020" not in _findings(_E020_PER_OBJECT_SKIP)


def test_e020_no_finding_on_logged_404_equality_skip_in_failure_branch() -> None:
    assert "E020" not in _findings(
        """\
def fetch(resp, name):
    if not resp.ok:
        if resp.status_code == 404:
            logger.error(f"Skipping {name}: HTTP {resp.status_code}")
            return None
        raise SourceApiUnavailableError(name)
    return resp.json()
"""
    )


def test_e020_no_finding_when_failure_test_is_and_joined_permanent_guard() -> None:
    assert "E020" not in _findings(
        """\
def fetch(resp, name):
    if not resp.is_success and resp.status_code in [404, 410]:
        logger.warning("skip %s: HTTP %s", name, resp.status_code)
        return {}
    return resp.json()
"""
    )


def test_e020_no_finding_on_logged_skip_in_else_of_success_check() -> None:
    assert "E020" not in _findings(
        """\
def fetch(resp, name):
    if resp.status_code == 200:
        return resp.json()
    else:
        if resp.status_code in (400, 404):
            logger.warning("skip %s: HTTP %s", name, resp.status_code)
            return {}
        raise SourceApiUnavailableError(name)
"""
    )


def test_e020_fires_on_bare_not_is_success_empty_dict() -> None:
    assert "E020" in _findings(
        """\
def fetch(resp):
    if not resp.is_success:
        logger.warning("failed: HTTP %s", resp.status_code)
        return {}
    return resp.json()
"""
    )


def test_e020_fires_on_logged_transient_code_empty_return() -> None:
    assert "E020" in _findings(
        """\
def fetch(resp, name):
    if not resp.is_success:
        if resp.status_code in (408, 429):
            logger.warning("skip %s: HTTP %s", name, resp.status_code)
            return {}
        raise SourceApiUnavailableError(name)
    return resp.json()
"""
    )


def test_e020_fires_on_logged_5xx_empty_return() -> None:
    assert "E020" in _findings(
        """\
def fetch(resp, name):
    if resp.status_code >= 500:
        logger.warning("skip %s: HTTP %s", name, resp.status_code)
        return {}
    return resp.json()
"""
    )


def test_e020_fires_when_guard_mixes_permanent_and_transient_codes() -> None:
    assert "E020" in _findings(
        """\
def fetch(resp, name):
    if not resp.is_success:
        if resp.status_code in (404, 429):
            logger.warning("skip %s: HTTP %s", name, resp.status_code)
            return {}
        raise SourceApiUnavailableError(name)
    return resp.json()
"""
    )


def test_e020_fires_when_guard_also_admits_a_missing_response() -> None:
    assert "E020" in _findings(
        """\
def fetch(resp, name):
    if not resp.is_success:
        if resp is None or resp.status_code == 404:
            logger.warning("skip %s: HTTP %s", name, resp.status_code)
            return {}
        raise SourceApiUnavailableError(name)
    return resp.json()
"""
    )


def test_e020_fires_on_permanent_4xx_skip_without_log() -> None:
    assert "E020" in _findings(
        _E020_PER_OBJECT_SKIP.replace(
            """            logger.warning(
                "Skipping %s: source rejected it with HTTP %s (%s)",
                name,
                response.status_code,
                error_reason(response),
            )
""",
            "",
        )
    )


def test_e020_fires_when_skip_log_omits_the_status() -> None:
    assert "E020" in _findings(
        _E020_PER_OBJECT_SKIP.replace("                response.status_code,\n", "")
    )


def test_e020_fires_when_skip_log_is_info_level() -> None:
    assert "E020" in _findings(
        _E020_PER_OBJECT_SKIP.replace("logger.warning(", "logger.info(")
    )


def test_e020_fires_when_skip_log_follows_the_return_guard_body() -> None:
    # The log must precede the return inside the guarding branch.
    assert "E020" in _findings(
        """\
def fetch(resp, name):
    if not resp.is_success:
        if resp.status_code == 404:
            return {}
        logger.warning("skip %s: HTTP %s", name, resp.status_code)
        raise SourceApiUnavailableError(name)
    return resp.json()
"""
    )


def test_e020_fires_on_401_or_403_skip() -> None:
    # A credential rejection hits every object; 403 is a site-level judgment.
    for code in ("401", "403"):
        assert "E020" in _findings(
            _E020_PER_OBJECT_SKIP.replace("in (400, 404)", f"== {code}")
        ), code


def test_e020_fires_on_range_form_4xx_skip() -> None:
    assert "E020" in _findings(
        _E020_PER_OBJECT_SKIP.replace(
            "response.status_code in (400, 404)",
            "400 <= response.status_code < 500",
        )
    )


_E020_ALIASED_SKIP = """\
async def fetch_table(client, name):
    response = await client.get(name)
    if not response or not response.is_success:
        status = response.status_code if response is not None else None
        if status == 403:
            raise SourcePermissionError(name)
        if response is not None and status in (400, 404):
            logger.warning("Skipping %s: HTTP %s, reason=%s", name, status, why(response))
            return {}
        raise SourceApiUnavailableError(name)
    return response.json()
"""


def test_e020_no_finding_on_skip_through_a_proven_status_alias() -> None:
    assert "E020" not in _findings(_E020_ALIASED_SKIP)


def test_e020_fires_when_status_alias_is_rebound_before_the_guard() -> None:
    assert "E020" in _findings(
        _E020_ALIASED_SKIP.replace(
            "        if status == 403:",
            "        status = 404\n        if status == 403:",
        )
    )


def test_e020_fires_when_status_name_is_not_a_status_code_alias() -> None:
    assert "E020" in _findings(
        _E020_ALIASED_SKIP.replace(
            "status = response.status_code if response is not None else None",
            "status = classify(response)",
        )
    )


def test_e020_fires_when_guard_uses_a_named_code_constant() -> None:
    assert "E020" in _findings(
        _E020_PER_OBJECT_SKIP.replace("in (400, 404)", "in PERMANENT_CODES")
    )


def test_e020_exempt_skip_does_not_hide_a_later_bare_empty_return() -> None:
    assert "E020" in _findings(
        """\
def fetch(resp, name):
    if not resp.is_success:
        if resp.status_code == 404:
            logger.warning("skip %s: HTTP %s", name, resp.status_code)
            return {}
        return {}
    return resp.json()
"""
    )


# ---------------------------------------------------------------------------
# E004 / E005 — exc_info bound to the caught exception
#
# `exc_info` is not a boolean flag: logging accepts the exception instance and
# attaches the same traceback. The predicate is shared with L004 via
# `_ast_common.has_exc_info_traceback`, so the three rules agree on what counts
# as a captured stack trace. Evidence: atlanhq/atlan-anomalo-app.
# ---------------------------------------------------------------------------


def test_e005_silent_when_exc_info_is_the_bound_exception() -> None:
    src = (
        "try:\n    x()\nexcept Exception as exc:\n"
        "    logger.error('auth failed', exc_info=exc)\n"
    )
    assert "E005" not in _findings(src)


def test_e005_fires_without_exc_info_on_a_bound_exception() -> None:
    src = "try:\n    x()\nexcept Exception as exc:\n    logger.error('auth failed')\n"
    assert "E005" in _findings(src)


def test_e005_fires_when_exc_info_is_an_unrelated_name() -> None:
    # Only the `except ... as` binding is provably the live exception; any
    # other name could be a flag, a config value, or a stale variable.
    src = (
        "try:\n    x()\nexcept Exception as exc:\n"
        "    logger.error('auth failed', exc_info=other)\n"
    )
    assert "E005" in _findings(src)


def test_e005_fires_when_exc_info_is_false() -> None:
    src = (
        "try:\n    x()\nexcept Exception as exc:\n"
        "    logger.error('auth failed', exc_info=False)\n"
    )
    assert "E005" in _findings(src)


def test_e004_silent_when_broad_handler_logs_exc_info_bound_exception() -> None:
    src = (
        "try:\n    x()\nexcept Exception as exc:\n"
        "    logger.error('worker loop failed', exc_info=exc)\n"
    )
    assert "E004" not in _findings(src)


def test_e004_fires_when_broad_handler_logs_without_a_traceback() -> None:
    src = (
        "try:\n    x()\nexcept Exception as exc:\n"
        "    logger.error('worker loop failed')\n"
    )
    assert "E004" in _findings(src)


def test_e004_fires_when_exc_info_is_an_unrelated_name() -> None:
    src = (
        "try:\n    x()\nexcept Exception as exc:\n"
        "    logger.error('worker loop failed', exc_info=other)\n"
    )
    assert "E004" in _findings(src)


def test_e005_silent_for_bare_except_is_not_widened_by_the_name_match() -> None:
    # A handler with no `as` binding has no name to match, so an `exc_info=<name>`
    # there stays unrecognised rather than being accepted on faith.
    src = "try:\n    x()\nexcept Exception:\n    logger.error('failed', exc_info=exc)\n"
    assert "E005" in _findings(src)


# ---------------------------------------------------------------------------
# E005 — sanitizer / redaction-boundary exemption (FND-59)
# ---------------------------------------------------------------------------


def test_e005_silent_when_arg_flows_through_redaction_helper() -> None:
    src = (
        "try:\n    x()\nexcept Exception as e:\n"
        "    logger.warning('close failed: %s', redact(e))\n"
    )
    assert "E005" not in _findings(src)


def test_e005_silent_for_sanitize_helper_attribute() -> None:
    src = (
        "try:\n    x()\nexcept Exception as e:\n"
        "    logger.error('auth failed: %s', util.sanitize_cause_repr(e))\n"
    )
    assert "E005" not in _findings(src)


def test_e005_silent_for_sanitized_cause_with_qualified_error_code() -> None:
    src = (
        "try:\n    connect()\nexcept Exception as failure:\n"
        "    logger.warning('operation failed: %s (%s)', failure.qualified_code,\n"
        "                   sanitize_cause_repr(failure))\n"
    )
    assert "E005" not in _findings(src)


def test_e005_silent_for_sanitized_classified_error_with_status_code() -> None:
    src = (
        "try:\n    request()\nexcept Exception as failure:\n"
        "    logger.warning('request failed (%s): %s', failure.status_code,\n"
        "                   sanitize_cause_repr(classify_failure(failure)))\n"
    )
    assert "E005" not in _findings(src)


@pytest.mark.parametrize("field", ["message", "payload", "response"])
def test_e005_still_fires_when_sanitized_cause_shares_raw_exception_field(
    field: str,
) -> None:
    src = (
        "try:\n    connect()\nexcept Exception as failure:\n"
        f"    logger.warning('operation failed: %s %s', failure.{field},\n"
        "                   sanitize_cause_repr(failure))\n"
    )
    assert "E005" in _findings(src)


def test_e005_silent_for_metadata_beside_a_sanitized_local_alias() -> None:
    # The sanitized exception may reach the log through a local first; the metadata fields
    # beside it are as safe as when the sanitizer is called inline.
    src = (
        "try:\n    connect()\nexcept Exception as failure:\n"
        "    detail = sanitize_cause_repr(failure)\n"
        "    logger.warning('failed (%s): %s', failure.status_code, detail)\n"
    )
    assert "E005" not in _findings(src)


def test_e005_still_fires_when_the_sanitizer_covers_something_else() -> None:
    # The metadata fields are only safe beside a sanitizer of the caught exception itself:
    # redacting an unrelated value does not make the exception's own fields a boundary.
    src = (
        "try:\n    connect()\nexcept Exception as failure:\n"
        "    logger.warning('failed: %s %s', failure.status_code, redact(config))\n"
    )
    assert "E005" in _findings(src)


def test_e005_still_fires_for_typed_code_without_sanitizer() -> None:
    src = (
        "try:\n    connect()\nexcept Exception as failure:\n"
        "    logger.warning('operation failed: %s', failure.qualified_code)\n"
    )
    assert "E005" in _findings(src)


def test_e005_still_fires_without_sanitizer() -> None:
    src = "try:\n    x()\nexcept Exception as e:\n    logger.warning('failed: %s', e)\n"
    assert "E005" in _findings(src)


def test_e005_still_fires_for_sanitizer_named_flag_variable() -> None:
    # A bare variable that merely *contains* "redact" but holds a flag/counter
    # (not sanitised text) must not exempt the log call — the narrowing of the
    # bare-Name branch to sanitised-*value* names.
    src = (
        "try:\n    x()\nexcept Exception as e:\n"
        "    redaction_enabled = True\n"
        "    logger.warning('close failed (redaction=%s)', redaction_enabled)\n"
    )
    assert "E005" in _findings(src)


def test_e005_silent_for_presanitized_traceback_variable() -> None:
    # A variable named as sanitised output (safe_traceback / redacted_*) still
    # exempts — the pre-sanitised-text case the bare-Name branch exists for.
    src = (
        "try:\n    x()\nexcept Exception as e:\n"
        "    safe_traceback = redact_secrets(''.join(traceback.format_exception(e)))\n"
        "    logger.error('prime failed:\\n%s', safe_traceback)\n"
    )
    assert "E005" not in _findings(src)


def test_e005_silent_for_sanitized_traceback_in_generic_local_alias() -> None:
    src = (
        "try:\n    connect()\nexcept ConnectionError as caught:\n"
        "    trace_text = scrub_secret_text(''.join(traceback.format_exception(caught)))\n"
        "    logger.error('connection failed:\\n%s', trace_text)\n"
    )
    assert "E005" not in _findings(src)


def test_e005_still_fires_when_sanitized_alias_contains_unrelated_value() -> None:
    src = (
        "try:\n    connect()\nexcept ConnectionError as caught:\n"
        "    trace_text = scrub_secret_text(endpoint)\n"
        "    logger.error('connection failed: %s', trace_text)\n"
    )
    assert "E005" in _findings(src)


def test_e005_still_fires_when_log_also_passes_raw_exception() -> None:
    # The alias is not the only route: the raw exception is formatted too.
    src = (
        "try:\n    connect()\nexcept ConnectionError as caught:\n"
        "    trace_text = scrub_secret_text(str(caught))\n"
        "    logger.error('connection failed: %s %s', trace_text, caught)\n"
    )
    assert "E005" in _findings(src)


def test_e005_still_fires_when_direct_sanitizer_is_logged_with_raw_exception() -> None:
    src = (
        "try:\n    connect()\nexcept ConnectionError as caught:\n"
        "    logger.error('connection failed: %s %s', redact(caught), caught)\n"
    )
    assert "E005" in _findings(src)


def test_e005_silent_when_sanitized_log_adds_exception_type_name() -> None:
    # type(e).__name__ / e.__class__ carry no message text, so they do not
    # undo the redaction boundary.
    src = (
        "try:\n    connect()\nexcept Exception as caught:\n"
        "    logger.error('failed: %s (%s %s)', safe_traceback(caught),\n"
        "                 type(caught).__name__, caught.__class__.__qualname__)\n"
    )
    assert "E005" not in _findings(src)


def test_e005_still_fires_when_type_projection_hides_raw_exception() -> None:
    # type(...) of something other than the bare binding is not a projection.
    src = (
        "try:\n    connect()\nexcept Exception as caught:\n"
        "    logger.error('failed: %s %s', safe_traceback(caught), type(caught, str(caught)))\n"
    )
    assert "E005" in _findings(src)


def test_e005_still_fires_when_sanitizer_input_is_conditional() -> None:
    src = (
        "try:\n    connect()\nexcept ConnectionError as caught:\n"
        "    trace_text = scrub_secret_text(str(caught) if include_trace else endpoint)\n"
        "    logger.error('connection failed: %s', trace_text)\n"
    )
    assert "E005" in _findings(src)


def test_e005_still_fires_when_match_capture_rebinds_alias() -> None:
    src = (
        "try:\n    connect()\nexcept ConnectionError as caught:\n"
        "    trace_text = scrub_secret_text(str(caught))\n"
        "    match caught:\n"
        "        case trace_text:\n"
        "            pass\n"
        "    logger.error('connection failed: %s', trace_text)\n"
    )
    assert "E005" in _findings(src)


def test_e005_still_fires_when_sanitized_alias_is_overwritten() -> None:
    src = (
        "try:\n    connect()\nexcept ConnectionError as caught:\n"
        "    trace_text = scrub_secret_text(str(caught))\n"
        "    trace_text = str(caught)\n"
        "    logger.error('connection failed: %s', trace_text)\n"
    )
    assert "E005" in _findings(src)


@pytest.mark.parametrize(
    "exception, message",
    [
        ("TimeoutError", "operation exceeded its time budget"),
        ("RuntimeError", "cleanup was skipped after shutdown"),
    ],
)
def test_e005_still_fires_for_unredacted_best_effort_warnings(
    exception: str, message: str
) -> None:
    src = (
        "try:\n    perform_operation()\n"
        f"except {exception}:\n"
        f"    logger.warning({message!r})\n"
    )
    assert "E005" in _findings(src)


def test_e004_silent_when_handler_logs_via_sanitizer() -> None:
    src = (
        "try:\n    x()\nexcept Exception as e:\n"
        "    logger.warning('close failed: %s', redact(e))\n"
    )
    assert "E004" not in _findings(src)


def test_e004_still_fires_when_handler_logs_bare() -> None:
    src = "try:\n    x()\nexcept Exception as e:\n    logger.warning('failed')\n"
    assert "E004" in _findings(src)


@pytest.mark.parametrize("level", ["debug", "info"])
def test_e004_still_fires_when_sanitized_log_is_below_warning(level: str) -> None:
    src = (
        "try:\n    x()\nexcept Exception as e:\n"
        f"    logger.{level}('close failed: %s', safe_traceback(e))\n"
    )
    assert "E004" in _findings(src)


def _cleanup_helper_in_gate(level: str) -> str:
    return (
        _PREFLIGHT_IMPORTS + "class H(Handler):\n"
        "    async def _close(self, client):\n"
        "        try:\n"
        "            await client.aclose()\n"
        "        except Exception as exc:\n"
        f"            logger.{level}('close failed: %s', safe_traceback(exc))\n"
        "    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:\n"
        "        await self._close(object())\n"
        "        return PreflightOutput(checks=[])\n"
    )


def test_e004_f005_cleanup_helper_in_preflight_clears_only_at_error(
    tmp_path: Path,
) -> None:
    """FND-2569: a best-effort cleanup helper reached from preflight_check.

    It has no verdict to return, so only a log can clear E004. WARNING trips
    F005, so inside F005's preflight scope E004 accepts a DEBUG/INFO log that
    carries the exception (here through a sanitizer); a sanitized ERROR clears
    both too.
    """
    debug = _cleanup_helper_in_gate("debug")
    assert "E004" not in _findings(debug)
    assert "F005" not in _preflight_ids(tmp_path / "debug", debug)
    warning = _cleanup_helper_in_gate("warning")
    assert "E004" not in _findings(warning)
    assert "F005" in _preflight_ids(tmp_path / "warning", warning)
    error = _cleanup_helper_in_gate("error")
    assert "E004" not in _findings(error)
    assert "F005" not in _preflight_ids(tmp_path / "error", error)


# ---------------------------------------------------------------------------
# Typed-failure exemption: helpers proven by their return annotation
# ---------------------------------------------------------------------------

# A classifier that walks the cause chain cannot be summarised as straight-line
# code, but its signature still says what it hands back. ``-> AppError | None``
# called with the caught exception, behind a guard that exits on ``None``, is the
# failure carried out as typed data.
_ANNOTATED_CLASSIFIER = """\
from application_sdk.errors import SourceUnavailableError


class StoreTransientError(SourceUnavailableError):
    pass


def _classify(exc: BaseException) -> {annotation}:
    current = exc
    while current is not None:
        if isinstance(current, DeniedError):
            return AccessDeniedError(message="denied", cause=current)
        current = current.__cause__
    return None


async def probe():
    try:
        await read_store()
    except Exception as exc:
        failure = _classify(exc)
{guard}        return Check(name="store", passed=False, error=failure.to_failure_details())
"""

_EXITING_GUARD = """\
        if failure is None:
            return Check(
                name="store",
                passed=False,
                error=StoreTransientError(message="unavailable", cause=exc).to_failure_details(),
            )
"""

_CHAINED_RAISE_GUARD = """\
        if failure is None:
            raise StoreTransientError(message="unavailable", cause=exc) from exc
"""

_SEVERED_RAISE_GUARD = """\
        if failure is None:
            raise StoreTransientError(message="unavailable", cause=exc) from None
"""

_SEVERED_UNCAUSED_GUARD = """\
        if failure is None:
            raise StoreTransientError(message="unavailable") from None
"""


@pytest.mark.parametrize("annotation", ["AppError | None", "Optional[AppError]"])
@pytest.mark.parametrize(
    "guard", [_EXITING_GUARD, _CHAINED_RAISE_GUARD, _SEVERED_RAISE_GUARD]
)
def test_typed_failure_no_finding_when_annotated_helper_classifies_the_caught_error(
    annotation: str, guard: str
) -> None:
    src = _ANNOTATED_CLASSIFIER.format(annotation=annotation, guard=guard)
    findings = _findings(src)
    assert "E004" not in findings
    assert "E007" not in findings


def test_typed_failure_severed_guard_raise_without_a_cause_is_still_e004() -> None:
    # The helper proof clears the return (E007), but the other exit severs the
    # chain and drops the cause, which E004 judges on its own.
    src = _ANNOTATED_CLASSIFIER.format(
        annotation="AppError | None", guard=_SEVERED_UNCAUSED_GUARD
    )
    assert _findings(src) == ["E004"]


@pytest.mark.parametrize("annotation", ["bool", "dict", "str", "Check | None"])
def test_typed_failure_still_flags_helper_annotated_with_a_non_error_type(
    annotation: str,
) -> None:
    src = _ANNOTATED_CLASSIFIER.format(annotation=annotation, guard=_EXITING_GUARD)
    assert "E007" in _findings(src)


@pytest.mark.parametrize(
    "body",
    [
        '    return AppError(message="probe failed")\n',
        '    return AppError(message="probe failed", cause=other)\n',
        "    if isinstance(exc, DeniedError):\n"
        '        return AccessDeniedError(message="denied", cause=exc)\n'
        '    return AppError(message="probe failed")\n',
        "    current = exc\n"
        "    while current is not None:\n"
        "        current = current.__cause__\n"
        '    return AppError(message="probe failed")\n',
        # Provenance ends at the rebinding: ``detail`` no longer holds the failure.
        "    detail = exc\n"
        "    if isinstance(exc, DeniedError):\n"
        '        detail = "unrelated"\n'
        "        return AccessDeniedError(message=detail)\n"
        "    return AppError(message=detail)\n",
        # The other path falls off the end and hands back None.
        "    if isinstance(exc, DeniedError):\n"
        '        return AccessDeniedError(message="denied", cause=exc)\n',
        # The parameter itself is rebound: its name no longer holds the failure.
        '    exc = None\n    return AppError(message="probe failed", cause=exc)\n',
        # A name copied from the rebound parameter carries nothing either.
        "    exc = None\n"
        "    detail = exc\n"
        '    return AppError(message="probe failed", cause=detail)\n',
    ],
    ids=[
        "discards",
        "other-cause",
        "one-return-discards",
        "walks-then-discards",
        "rebound-before-return",
        "falls-through",
        "parameter-rebound",
        "copied-after-rebind",
    ],
)
def test_typed_failure_still_flags_annotated_helper_that_drops_the_failure(
    body: str,
) -> None:
    # The annotation says what type comes back, not that the failure is in it:
    # every typed return must be built from the parameter or a name derived
    # from it.
    src = (
        "def _classify(exc: BaseException) -> AppError:\n"
        + body
        + """

def probe(other):
    try:
        read_store()
    except Exception as exc:
        failure = _classify(exc)
        return Check(name="store", passed=False, error=failure.to_failure_details())
"""
    )
    assert "E007" in _findings(src)


def test_typed_failure_still_flags_optional_helper_returning_none_without_the_optional_form() -> (
    None
):
    src = _ANNOTATED_CLASSIFIER.format(
        annotation="AccessDeniedError", guard=_EXITING_GUARD
    )
    assert "return None" in src
    assert "E007" in _findings(src)


_CHAIN_WALKER_ENDING_IN_NONE = """\
from application_sdk.errors import SourceUnavailableError


class StoreTransientError(SourceUnavailableError):
    pass


def _classify(exc: BaseException) -> AppError | None:
    current: BaseException | None = exc
    while current is not None:
        if isinstance(current, DeniedError):
            return AccessDeniedError(message="denied", cause={cause})
        if current.__cause__ is not None:
            current = current.__cause__
        elif current.__suppress_context__:
            current = None
        else:
            current = current.__context__
    return None


def probe():
    try:
        read_store()
    except Exception as exc:
        failure = _classify(exc)
        if failure is None:
            raise StoreTransientError(message="unavailable", cause=exc) from None
        return Check(name="store", passed=False, error=failure.to_failure_details())
"""


def test_typed_failure_no_finding_when_the_chain_walk_ends_in_none() -> None:
    # ``current = None`` only stops the walk; it holds nothing else. Where the
    # return reads ``current``, the isinstance test proves it is not None.
    findings = _findings(_CHAIN_WALKER_ENDING_IN_NONE.format(cause="current"))
    assert "E004" not in findings
    assert "E007" not in findings


def test_typed_failure_still_flags_a_none_rebound_name_without_narrowing() -> None:
    src = """\
def _classify(exc: BaseException) -> AppError:
    detail = exc
    if should_drop(exc):
        detail = None
    return AppError(message="probe failed", cause=detail)


def probe():
    try:
        read_store()
    except Exception as exc:
        failure = _classify(exc)
        return Check(name="store", passed=False, error=failure.to_failure_details())
"""
    assert "E007" in _findings(src)


def test_typed_failure_still_flags_a_name_rebound_to_none_inside_the_narrowed_block() -> (
    None
):
    src = _CHAIN_WALKER_ENDING_IN_NONE.replace(
        '            return AccessDeniedError(message="denied", cause={cause})\n',
        "            current = None\n"
        '            return AccessDeniedError(message="denied", cause={cause})\n',
    ).format(cause="current")
    assert "E007" in _findings(src)


def test_typed_failure_still_flags_optional_helper_that_falls_through() -> None:
    src = _ANNOTATED_CLASSIFIER.format(
        annotation="AppError | None", guard=_EXITING_GUARD
    ).replace("    return None\n", "")
    assert "return None" not in src.split("async def probe")[0]
    assert "E007" in _findings(src)


def test_typed_failure_still_flags_an_unannotated_branching_helper() -> None:
    src = _ANNOTATED_CLASSIFIER.format(annotation="AppError", guard=_EXITING_GUARD)
    src = src.replace(" -> AppError:", ":")
    assert "E007" in _findings(src)


def test_typed_failure_still_flags_optional_helper_without_a_none_guard() -> None:
    # Without the guard the handler can hand back whatever ``None`` becomes.
    src = """\
def _classify(exc: BaseException) -> AppError | None:
    for cause in walk(exc):
        if isinstance(cause, DeniedError):
            return AccessDeniedError(message="denied", cause=cause)
    return None


def probe():
    try:
        read_store()
    except Exception as exc:
        failure = _classify(exc)
        return failure
"""
    assert "E007" in _findings(src)


def test_typed_failure_still_flags_annotated_helper_not_given_the_caught_error() -> (
    None
):
    src = """\
def _classify(exc: BaseException) -> AppError | None:
    for cause in walk(exc):
        if isinstance(cause, DeniedError):
            return AccessDeniedError(message="denied", cause=cause)
    return None


def probe(previous):
    try:
        read_store()
    except Exception as exc:
        failure = _classify(previous)
        if failure is None:
            raise StoreTransientError(message="unavailable", cause=exc) from None
        return Check(name="store", passed=False, error=failure.to_failure_details())
"""
    assert "E007" in _findings(src)


# ── E020 per-object skip: the guard, the logged value and the explicit contract ──


def test_e020_fires_when_the_404_guard_tests_a_different_response() -> None:
    # The primary request failed (it may be a 500); a 404 on another response must
    # not exempt the empty return that hides the primary failure.
    src = """
def fetch(primary, secondary, name):
    if not primary.is_success:
        if secondary.status_code == 404:
            logger.warning("Skipping %s: HTTP %s", name, secondary.status_code)
            return {}
        raise SourceApiUnavailableError(name)
    return primary.json()
"""
    assert "E020" in _findings(src)


def test_e020_fires_when_the_log_records_a_boolean_not_the_status() -> None:
    src = """
def fetch(response, name):
    if not response.is_success:
        if response.status_code == 404:
            logger.warning("Skipping %s, is 404? %s", name, response.status_code == 404)
            return {}
        raise SourceApiUnavailableError(name)
    return response.json()
"""
    assert "E020" in _findings(src)


def test_e020_fires_when_the_status_alias_is_rebound_before_the_log() -> None:
    src = """
def fetch(response, name):
    if not response or not response.is_success:
        status = response.status_code if response is not None else None
        if status in (400, 404):
            status = "rejected"
            logger.warning("Skipping %s: HTTP %s", name, status)
            return {}
        raise SourceApiUnavailableError(name)
    return response.json()
"""
    assert "E020" in _findings(src)


def test_e020_fires_when_the_log_does_not_say_the_object_is_skipped() -> None:
    # A status code alone cannot tell a per-object fetch from a whole-request one;
    # the warning has to state the skip.
    src = """
def fetch(response, name):
    if not response.is_success:
        if response.status_code == 404:
            logger.warning("Endpoint %s returned HTTP %s", name, response.status_code)
            return {}
        raise SourceApiUnavailableError(name)
    return response.json()
"""
    assert "E020" in _findings(src)


def test_e020_no_finding_when_the_status_is_an_fstring_field_of_a_skip_message() -> (
    None
):
    src = """
def fetch(response, name):
    if not response.is_success:
        if response.status_code in (400, 404):
            logger.warning(f"Skipping rejected {name}: HTTP {response.status_code}")
            return {}
        raise SourceApiUnavailableError(name)
    return response.json()
"""
    assert "E020" not in _findings(src)


# ── E020: procedures and non-HTTP result objects ──────────────────────────────


def test_e020_no_finding_on_bare_return_in_a_none_procedure() -> None:
    # `-> None` has no result to publish, so the early exit hands the caller no
    # sentinel to mistake for an empty success (E007 makes the same carve-out).
    assert "E020" not in _findings(
        """\
def sync() -> None:
    resp = client.get(url)
    if not resp.ok:
        return
    store(resp.json())
"""
    )
    assert "E020" not in _findings(
        """\
def sync() -> None:
    resp = client.get(url)
    if resp.is_success:
        store(resp.json())
    else:
        return None
"""
    )


def test_e020_still_fires_on_empty_value_returned_from_a_none_procedure() -> None:
    # `return []` is a value, whatever the annotation says.
    assert "E020" in _findings(
        """\
def sync() -> None:
    resp = client.get(url)
    if not resp.ok:
        return []
"""
    )


def test_e020_still_fires_on_bare_return_without_a_none_annotation() -> None:
    assert "E020" in _findings(
        """\
def sync() -> list[dict]:
    resp = client.get(url)
    if not resp.ok:
        return None
    return resp.json()
"""
    )


def test_e020_no_finding_on_ok_of_a_non_http_result() -> None:
    # `.ok` / `.is_success` are ordinary field names on result dataclasses;
    # nothing ties `result` to an HTTP response.
    assert "E020" not in _findings(
        """\
def run_stages():
    result = run_stage("extract")
    if not result.ok:
        return None
    outcome: StageResult = finish(result)
    if outcome.is_success:
        return outcome.value
    else:
        return []
"""
    )


def test_e020_still_fires_on_ok_of_an_http_verb_call_result() -> None:
    assert "E020" in _findings(
        """\
async def fetch(session):
    result = await session.post(url, json=body)
    if not result.ok:
        return None
    return result.json()
"""
    )


@pytest.mark.parametrize(
    "test",
    ["not httpx.get(url).ok", "not (await client.get(url)).is_success"],
)
def test_e020_still_fires_on_ok_of_a_direct_http_call(test: str) -> None:
    assert "E020" in _findings(
        f"""\
async def fetch(client, url):
    if {test}:
        return []
    return [1]
"""
    )


def test_e020_no_finding_on_ok_of_a_non_http_call() -> None:
    assert "E020" not in _findings(
        """\
def stage(batch):
    if not finish(batch).ok:
        return []
    return [1]
"""
    )


def test_e020_still_fires_on_ok_of_a_with_bound_response() -> None:
    assert "E020" in _findings(
        """\
async def fetch(session):
    async with session.get(url) as r:
        if not r.ok:
            return []
        return await r.json()
"""
    )


def test_e020_still_fires_on_ok_of_an_owner_read_for_status_code() -> None:
    # Reading a response-only attribute on the same owner says it is a response.
    assert "E020" in _findings(
        """\
def fetch(result):
    logger.debug("HTTP %s", result.status_code)
    if not result.ok:
        return {}
    return result.json()
"""
    )


def test_e020_still_fires_on_ok_of_a_response_annotated_parameter() -> None:
    assert "E020" in _findings(
        """\
def parse(result: httpx.Response):
    if not result.is_success:
        return []
    return result.json()
"""
    )


def test_e020_status_code_needs_no_http_evidence() -> None:
    # `status_code` is HTTP-specific on its own; only `.ok` / `.is_success` are gated.
    assert "E020" in _findings(
        """\
def check(result):
    if result.status_code != 200:
        return None
    return result
"""
    )


# ── E004/E007: the caught exception handed back as data ───────────────────────


@pytest.mark.parametrize(
    "returned",
    ["exc", "(Result(ok=False), exc)", "[Result(ok=False), exc]"],
)
def test_e004_e007_no_finding_when_the_binding_itself_is_returned(
    returned: str,
) -> None:
    # The exception object leaves the frame whole — type, traceback and cause —
    # for the caller to raise or report.
    found = _findings(
        f"""\
def attempt(func):
    try:
        return Result(ok=True), None
    except Exception as exc:
        return {returned}
"""
    )
    assert "E004" not in found
    assert "E007" not in found


@pytest.mark.parametrize(
    "body",
    [
        "return str(exc)",
        'return {"error": exc}',
        "return exc.args",
        "exc = None\n        return exc",
    ],
)
def test_e004_e007_still_fire_when_the_binding_is_reduced_or_rebound(
    body: str,
) -> None:
    # A string, a dict entry or a rebound name is not the failure itself.
    found = _findings(
        f"""\
def attempt(func):
    try:
        func()
    except Exception as exc:
        {body}
"""
    )
    assert "E004" in found
    assert "E007" in found


_ANNOTATED_CHECK_HELPER = """\
def _failed(name: str, exc: Exception) -> PreflightCheck:
    if isinstance(exc, TimeoutError):
        return PreflightCheck(name=name, passed=False, error=AppTimeoutError(cause=exc).to_failure_details())
    return PreflightCheck(name=name, passed=False, error={second})


async def probe():
    try:
        await run()
    except Exception as exc:
        return _failed("auth", exc)
"""


def test_e004_no_finding_for_a_branching_helper_annotated_with_a_typed_result() -> None:
    src = _ANNOTATED_CHECK_HELPER.format(
        second="SourceUnavailableError(cause=exc).to_failure_details()"
    )
    assert "E004" not in _findings(src)


def test_e004_still_fires_when_an_annotated_helper_path_drops_the_failure() -> None:
    # `-> PreflightCheck` names the type; one return not built from the
    # exception still loses it on that path.
    src = _ANNOTATED_CHECK_HELPER.format(second='"unavailable"').replace(
        "error=AppTimeoutError(cause=exc).to_failure_details()", 'error="timeout"'
    )
    assert "E004" in _findings(src)


# ── E004/E007: a typed error staged through a conditional expression ─────────

_STAGED_IFEXP = """\
def _check_error(exc):
    return SourceUnavailableError(message="unreachable", cause=exc)


def admin_denied(user):
    return AppPermissionDeniedError(message=f"{{user}} lacks admin")


async def probe(user):
    try:
        await run()
    except Exception as exc:
        error = {staged}
        return PreflightCheck(name="auth", passed=False, error=error)
"""


@pytest.mark.parametrize(
    "staged",
    [
        "admin_denied(user) if is_denied(exc) else _check_error(exc)",
        'AppPermissionDeniedError(message="denied") if is_denied(exc) else _check_error(exc)',
    ],
)
def test_e004_e007_no_finding_for_a_local_staged_only_with_typed_errors(
    staged: str,
) -> None:
    found = _findings(_STAGED_IFEXP.format(staged=staged))
    assert "E004" not in found
    assert "E007" not in found


@pytest.mark.parametrize(
    "staged",
    [
        "None if is_denied(exc) else _check_error(exc)",
        "lookup(user) if is_denied(exc) else _check_error(exc)",
        "admin_denied(user) if is_denied(exc) else admin_denied(user)",
    ],
)
def test_e004_e007_still_fire_when_an_arm_is_untyped_or_drops_the_failure(
    staged: str,
) -> None:
    found = _findings(_STAGED_IFEXP.format(staged=staged))
    assert "E004" in found
    assert "E007" in found


# ── E004/E009: an exception stashed for a later re-raise ──────────────────────

_STASH_AND_RERAISE = """\
def call(func):
    error = None
    result = None
    try:
        result = func()
    except BaseException as exc:
        error = exc
    cleanup()
{tail}
"""


def test_e004_e009_no_finding_when_the_stash_is_reraised_after_cleanup() -> None:
    found = _findings(
        _STASH_AND_RERAISE.format(
            tail="    if error is not None:\n        raise error\n    return result"
        )
    )
    assert "E004" not in found
    assert "E009" not in found


def test_e004_no_finding_when_a_worker_thread_hands_the_failure_back() -> None:
    assert "E004" not in _findings(
        """\
def run_in_thread(func):
    errors = []
    def target():
        try:
            func()
        except BaseException as exc:
            errors.append(exc)
    thread = threading.Thread(target=target)
    thread.start()
    thread.join()
    if errors:
        raise errors[0]
"""
    )


def test_e004_e009_no_finding_for_a_nonlocal_stash_reraised_by_the_owner() -> None:
    found = _findings(
        """\
def run_in_thread(func):
    error = None
    def target():
        nonlocal error
        try:
            func()
        except Exception as exc:
            error = exc
    thread = threading.Thread(target=target)
    thread.start()
    thread.join()
    if error is not None:
        raise error
"""
    )
    assert "E004" not in found
    assert "E009" not in found


@pytest.mark.parametrize(
    "tail",
    [
        # never re-raised
        "    return result",
        # a return on the way skips the re-raise
        "    return result\n    if error is not None:\n        raise error",
        "    if result is None:\n        return None\n    if error is not None:\n        raise error",
        # the stash is overwritten before the re-raise
        "    error = None\n    if error is not None:\n        raise error",
        # a different name is raised
        "    if error is not None:\n        raise RuntimeError('failed')",
    ],
)
def test_e004_e009_still_fire_when_the_stash_is_not_provably_reraised(
    tail: str,
) -> None:
    found = _findings(_STASH_AND_RERAISE.format(tail=tail))
    assert "E004" in found
    assert "E009" in found


@pytest.mark.parametrize(
    "guard",
    [
        "if error is not None and should_reraise:",
        "if should_reraise or error:",
        "if error is None:",
        "if isinstance(error, ValueError):",
    ],
)
def test_e004_e009_still_fire_when_the_reraise_guard_is_not_a_presence_check(
    guard: str,
) -> None:
    # The false branch of these guards can drop a stashed failure.
    found = _findings(
        _STASH_AND_RERAISE.format(tail=f"    {guard}\n        raise error")
    )
    assert "E004" in found
    assert "E009" in found


@pytest.mark.parametrize(
    "guard",
    ["if errors:", "if len(errors):", "if len(errors) > 0:", "if len(errors) >= 1:"],
)
def test_e004_no_finding_for_a_list_stash_under_a_presence_check(guard: str) -> None:
    assert "E004" not in _findings(
        f"""\
def call(funcs):
    errors = []
    for func in funcs:
        try:
            func()
        except Exception as exc:
            errors.append(exc)
    {guard}
        raise errors[0]
"""
    )


# ── E004: best-effort cleanup and predicate-gated skips at DEBUG ──────────────


@pytest.mark.parametrize(
    "src",
    [
        # a close inside a finally: a WARNING would land beside the real error
        """\
def run(client):
    try:
        return client.run()
    finally:
        try:
            client.close()
        except Exception:
            logger.debug("close failed", exc_info=True)
""",
        # any best-effort call inside a finally
        """\
async def run(client):
    try:
        return await client.run()
    finally:
        try:
            await self._flush_metrics()
        except Exception:
            logger.debug("metrics flush failed", exc_info=True)
""",
        # a helper whose try body is only a release call
        """\
def _dispose_engine_quietly(engine):
    try:
        engine.dispose()
    except Exception:
        logger.debug("engine dispose failed", exc_info=True)
""",
        """\
async def _close(self):
    try:
        await self._client.aclose()
        await self._close_session()
    except Exception as exc:
        logger.debug("close failed", exc_info=exc)
""",
    ],
)
def test_e004_no_finding_for_best_effort_cleanup_logged_at_debug(src: str) -> None:
    assert "E004" not in _findings(src)


@pytest.mark.parametrize(
    "src",
    [
        # not a release, not in a finally
        """\
def refresh(client):
    try:
        client.refresh()
    except Exception:
        logger.debug("refresh failed", exc_info=True)
""",
        # the try body computes a value the failure would corrupt
        """\
def run(client):
    try:
        return client.run()
    finally:
        try:
            state = client.close()
        except Exception:
            logger.debug("close failed", exc_info=True)
""",
        # DEBUG without the traceback
        """\
def _dispose(engine):
    try:
        engine.dispose()
    except Exception:
        logger.debug("engine dispose failed")
""",
        # the handler does more than log
        """\
def _dispose(engine):
    try:
        engine.dispose()
    except Exception:
        logger.debug("engine dispose failed", exc_info=True)
        return False
""",
    ],
)
def test_e004_still_fires_for_cleanup_shapes_it_cannot_prove(src: str) -> None:
    assert "E004" in _findings(src)


_PREDICATE_GATED_SKIP = """\
async def load(key):
    try:
        return await store.get(key)
    except Exception as exc:
        if {test}:
            logger.debug("no object store configured", exc_info=True)
            return None
{tail}
"""


def test_e004_no_finding_for_a_predicate_gated_skip_that_reraises_the_rest() -> None:
    assert "E004" not in _findings(
        _PREDICATE_GATED_SKIP.format(
            test="_is_no_objectstore(exc)", tail="        raise"
        )
    )


@pytest.mark.parametrize(
    ("test", "tail"),
    [
        # the predicate does not read the exception
        ("settings.optional", "        raise"),
        # the rest is not re-raised
        ("_is_no_objectstore(exc)", "        return []"),
        # the rest is re-raised with the cause dropped
        ("_is_no_objectstore(exc)", "        raise StoreError('failed') from None"),
    ],
)
def test_e004_still_fires_when_the_gated_skip_is_not_proven(
    test: str, tail: str
) -> None:
    assert "E004" in _findings(_PREDICATE_GATED_SKIP.format(test=test, tail=tail))


# ── E004: standalone scripts report to the terminal ───────────────────────────

_SCRIPT = """\
{shebang}import sys


def step():
    try:
        run()
    except Exception as e:
        {report}
        sys.exit(1)
"""


def test_e004_no_finding_when_a_script_prints_the_caught_exception() -> None:
    assert "E004" not in _findings(
        _SCRIPT.format(
            shebang="#!/usr/bin/env python3\n", report='print(f"[STEP] failed: {e}")'
        )
    )


@pytest.mark.parametrize(
    ("shebang", "report"),
    [
        # not a script: library code printing is still a broad swallow
        ("", 'print(f"[STEP] failed: {e}")'),
        # a script that prints without the exception
        ("#!/usr/bin/env python3\n", 'print("[STEP] failed")'),
    ],
)
def test_e004_still_fires_for_prints_outside_the_script_carve_out(
    shebang: str, report: str
) -> None:
    assert "E004" in _findings(_SCRIPT.format(shebang=shebang, report=report))


# ── E004 vs F005: DEBUG/INFO inside the preflight scope ───────────────────────


def _preflight_close(level: str, *, reached: bool = True) -> str:
    call = "        await self._close(client)\n" if reached else ""
    return (
        _PREFLIGHT_IMPORTS + "class H(Handler):\n"
        "    async def _close(self, client):\n"
        "        try:\n"
        "            await client.logout()\n"
        "        except Exception as exc:\n"
        f"            logger.{level}('logout failed: %s', exc)\n"
        "    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:\n"
        "        client = await self._client()\n"
        f"{call}"
        "        return PreflightOutput(checks=[])\n"
    )


@pytest.mark.parametrize("level", ["debug", "info"])
def test_e004_no_finding_for_debug_carrying_the_exception_in_preflight_scope(
    tmp_path: Path, level: str
) -> None:
    src = _preflight_close(level)
    assert "E004" not in _findings(src)
    assert "F005" not in _preflight_ids(tmp_path / level, src)


def test_e004_preflight_scope_follows_helpers_across_files(tmp_path: Path) -> None:
    from conformance.suite.checks.error_handling import _scan_all

    (tmp_path / "app").mkdir()
    handler = tmp_path / "app" / "handler.py"
    helpers = tmp_path / "app" / "cleanup.py"
    handler.write_text(
        _PREFLIGHT_IMPORTS + "from app.cleanup import close_quietly\n"
        "class H(Handler):\n"
        "    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:\n"
        "        await close_quietly(object())\n"
        "        return PreflightOutput(checks=[])\n"
    )
    helpers.write_text(
        "async def close_quietly(client):\n"
        "    try:\n"
        "        await client.logout()\n"
        "    except Exception as exc:\n"
        "        logger.debug('logout failed: %s', exc)\n"
    )
    ids = {f.rule_id for f in _scan_all([handler, helpers], tmp_path)}
    assert "E004" not in ids


@pytest.mark.parametrize(
    "src",
    [
        # outside the preflight scope DEBUG still does not clear E004
        _preflight_close("debug", reached=False),
        # inside it, the log must carry the exception
        _preflight_close("debug").replace(
            "'logout failed: %s', exc", "'logout failed'"
        ),
    ],
)
def test_e004_still_fires_for_debug_outside_preflight_or_without_the_exception(
    src: str,
) -> None:
    assert "E004" in _findings(src)


# ── E004/E007: the preflight dispatch boundary (same-class reporting helper) ──

_DISPATCH_BOUNDARY = """\
class H(Handler):
    def _report(self, name, problem):
        logger.{level}("%s failed: %s", name, sanitize_cause_repr(problem))

    async def _probe(self):
        try:
            return await run()
        except Exception as exc:
            if isinstance(exc, TimeoutError):
                raise AppTimeoutError(message="probe timed out", cause=exc) from exc
            {call}
            return PreflightCheck(name="auth", passed=False)
"""


def test_p004_no_finding_when_a_raising_guard_precedes_the_helper() -> None:
    src = """\
def _report_failure(operation, problem):
    logger.error("%s failed: %s", operation, safe_traceback(problem))


def probe():
    try:
        connect()
    except Exception as caught:
        if classify_failure(caught) is None:
            raise
        _report_failure("query", caught)
        return None
"""
    assert "E004" not in _findings(src)


def test_e004_e007_no_finding_when_a_same_class_helper_logs_the_binding() -> None:
    # Other paths raise a typed error chained from the failure; the remaining
    # one hands the binding to a method of the same class that logs it
    # sanitized at WARNING before the typed row is returned.
    found = _findings(
        _DISPATCH_BOUNDARY.format(level="warning", call='self._report("auth", exc)')
    )
    assert "E004" not in found
    assert "E007" not in found


@pytest.mark.parametrize(
    ("level", "call"),
    [
        # DEBUG through the helper is not a warning/error record
        ("debug", 'self._report("auth", exc)'),
        # the helper is handed something other than the binding
        ("warning", 'self._report("auth", None)'),
        # not a method of this class
        ("warning", 'other._report("auth", exc)'),
    ],
)
def test_e004_still_fires_when_the_same_class_helper_is_not_proven(
    level: str, call: str
) -> None:
    assert "E004" in _findings(_DISPATCH_BOUNDARY.format(level=level, call=call))


# ── E016: re-raising a member of the caught exception group ───────────────────


@pytest.mark.parametrize(
    "clause", ["except BaseExceptionGroup as group:", "except* ValueError as group:"]
)
def test_e016_no_finding_when_a_member_of_the_caught_group_is_reraised(
    clause: str,
) -> None:
    # The member keeps its own __cause__; `from group` would overwrite it.
    assert "E016" not in _findings(
        f"""\
def run():
    try:
        work()
    {clause}
        raise group.exceptions[0]
"""
    )


@pytest.mark.parametrize(
    "clause",
    [
        "except AggregateError as group:",
        "except (BaseExceptionGroup, AggregateError) as group:",
    ],
)
def test_e016_still_fires_for_exceptions_member_of_a_non_group(clause: str) -> None:
    # An app class exposing an ``exceptions`` sequence is not a proven group.
    assert "E016" in _findings(
        f"""\
def run():
    try:
        work()
    {clause}
        raise group.exceptions[0]
"""
    )


def test_e016_no_finding_for_a_member_of_a_qualified_group_type() -> None:
    assert "E016" not in _findings(
        """\
def run():
    try:
        work()
    except (builtins.ExceptionGroup, BaseExceptionGroup) as group:
        raise group.exceptions[0]
"""
    )


@pytest.mark.parametrize(
    "raised",
    ["other.exceptions[0]", "SourceUnavailableError(str(group.exceptions[0]))"],
)
def test_e016_still_fires_for_a_new_error_or_another_group_member(raised: str) -> None:
    assert "E016" in _findings(
        f"""\
def run():
    try:
        work()
    except BaseExceptionGroup as group:
        raise {raised}
"""
    )


# ── E016: re-raising a group member through a local alias ─────────────────────

_GROUP_LEAF_WALK = """\
async def run():
    try:
        await work()
    {clause}
        fault: BaseException = group
        while isinstance(fault, BaseExceptionGroup):
            fault = fault.exceptions[0]
        raise fault
"""

_GROUP_SEQUENCE_ALIAS = """\
async def run():
    try:
        await work()
    {clause}
        leaves = group.exceptions
        if all(isinstance(leaf, ValueError) for leaf in leaves):
            raise leaves[0]
        raise
"""


@pytest.mark.parametrize(
    "clause",
    ["except* (OSError, ValueError) as group:", "except BaseExceptionGroup as group:"],
)
@pytest.mark.parametrize("template", [_GROUP_LEAF_WALK, _GROUP_SEQUENCE_ALIAS])
def test_e016_no_finding_when_a_group_member_is_reraised_through_an_alias(
    template: str, clause: str
) -> None:
    # A leaf reached by walking the caught group keeps its own __cause__;
    # `from group` would overwrite it with the wrapper.
    assert "E016" not in _findings(template.format(clause=clause))


@pytest.mark.parametrize(
    "clause",
    [
        "except AggregateError as group:",
        "except (BaseExceptionGroup, AggregateError) as group:",
    ],
)
@pytest.mark.parametrize("template", [_GROUP_LEAF_WALK, _GROUP_SEQUENCE_ALIAS])
def test_e016_still_fires_for_an_alias_into_a_non_group(
    template: str, clause: str
) -> None:
    assert "E016" in _findings(template.format(clause=clause))


@pytest.mark.parametrize(
    "body",
    [
        # A new exception bound to a name is still a replacing raise.
        "fault = SourceUnavailableError(str(group))\n        raise fault",
        # One branch binds a new exception; the alias is no longer group-only.
        "fault = group.exceptions[0]\n"
        "        if retry:\n"
        "            fault = ValueError('gave up')\n"
        "        raise fault",
        # A wrapper call may build anything.
        "fault = group.exceptions[0]\n        fault = wrap(fault)\n        raise fault",
        # A member of some other group is not a member of the caught one.
        "fault = other.exceptions[0]\n        raise fault",
        # Unpacking, loop targets and walrus are not proven bindings.
        "fault, rest = group.exceptions[0], None\n        raise fault",
        "for fault in group.exceptions:\n            pass\n        raise fault",
        "if (fault := group.exceptions[0]):\n            raise fault\n        raise",
        # The sequence alias rebound to something else.
        "leaves = group.exceptions\n        leaves = [ValueError('x')]\n        raise leaves[0]",
        "leaves = list(group.exceptions)\n        raise leaves[0]",
        # The handler name rebound before the alias reads it.
        "group = ValueError('x')\n        fault = group\n        raise fault",
    ],
)
def test_e016_still_fires_when_the_alias_is_not_group_only(body: str) -> None:
    assert "E016" in _findings(
        f"""\
async def run(retry, other):
    try:
        await work()
    except* ValueError as group:
        {body}
"""
    )


def test_e016_still_fires_when_the_alias_is_a_parameter() -> None:
    assert "E016" in _findings(
        """\
async def run(fault):
    try:
        await work()
    except* ValueError as group:
        if fault is None:
            fault = group.exceptions[0]
        raise fault
"""
    )


def test_e016_still_fires_when_the_alias_is_bound_outside_the_handler() -> None:
    assert "E016" in _findings(
        """\
async def run():
    fault = ValueError("not from the group")
    try:
        await work()
    except* ValueError as group:
        if group.exceptions:
            fault = group.exceptions[0]
        raise fault
"""
    )


@pytest.mark.parametrize(
    "nested",
    [
        "def helper():\n            fault = group.exceptions[0]",
        "async def helper():\n            fault = group.exceptions[0]",
        "class Holder:\n            fault = group.exceptions[0]",
    ],
)
def test_e016_still_fires_when_only_a_nested_scope_in_the_handler_binds_the_alias(
    nested: str,
) -> None:
    # The nested scope's `fault` is its own local; `raise fault` reads the
    # module binding, which is not a member of the caught group.
    assert "E016" in _findings(
        f"""\
fault = ValueError("not from the group")


async def run():
    try:
        await work()
    except* ValueError as group:
        {nested}

        raise fault
"""
    )


def test_e016_still_fires_when_a_nested_scope_rebinds_the_alias() -> None:
    assert "E016" in _findings(
        """\
async def run():
    try:
        await work()
    except* ValueError as group:
        fault = group.exceptions[0]

        def replace():
            nonlocal fault
            fault = ValueError("replaced")

        replace()
        raise fault
"""
    )


# ── E007: a typed result from a proven helper under a narrow catch ─────────────

_NARROW_TYPED_RESULT = """\
def _finish(log, outcome, reason, count, counts){annotation}:
    log.info("run finished: %s", reason)
    return {returned}


def run(log):
    try:
        run_batch()
    except {caught}:
        return _finish(log, RunOutcome.SKIPPED, "upstream_error", 0, RunCounts())
"""


@pytest.mark.parametrize(
    ("annotation", "returned"),
    [
        (" -> RunOutput", "build(outcome)"),
        ("", "RunOutput(outcome=outcome, reason=reason, counts=counts)"),
    ],
)
def test_e007_no_finding_for_a_typed_result_under_a_narrow_catch(
    annotation: str, returned: str
) -> None:
    src = _NARROW_TYPED_RESULT.format(
        annotation=annotation, returned=returned, caught="ActivityError"
    )
    assert "E007" not in _findings(src)


@pytest.mark.parametrize(
    ("annotation", "returned", "caught"),
    [
        # a broad catch hides every failure behind the same outcome
        (" -> RunOutput", "build(outcome)", "Exception"),
        # nothing proves the helper returns typed data
        ("", "build(outcome)", "ActivityError"),
        (" -> dict", "{}", "ActivityError"),
        (" -> RunOutput | None", "None", "ActivityError"),
        (" -> Optional[RunOutput]", "None", "ActivityError"),
        (" -> Dict[str, Any]", "{}", "ActivityError"),
        (" -> Any", "None", "ActivityError"),
    ],
)
def test_e007_still_fires_when_the_result_is_not_proven_typed(
    annotation: str, returned: str, caught: str
) -> None:
    src = _NARROW_TYPED_RESULT.format(
        annotation=annotation, returned=returned, caught=caught
    )
    assert "E007" in _findings(src)


# ── E004/E007: an app-defined durable failure record before a skip ─────────────

_FAILURE_RECORD_SKIP = """\
async def parse_one(file_id):
    try:
        return await parse(file_id)
    except Exception as e:
        {record}
        return None
"""


@pytest.mark.parametrize(
    "record",
    [
        "await write_failure(failures_dir, file_id, _make_failure_record(file_id, e))",
        "record_failure(output_path, file_id, error=e)",
        "self._residuals.store_residual(file_id, e)",
    ],
)
def test_e004_e007_no_finding_after_a_durable_failure_record(record: str) -> None:
    found = _findings(_FAILURE_RECORD_SKIP.format(record=record))
    assert "E004" not in found
    assert "E007" not in found


_E004_RECORD_SKIP_WITH_PREFIX = """\
async def consume(item_id):
    try:
        return await fetch(item_id)
    except Exception as error:
        remember_context(error, item_id)
        {record}
        return None
"""


def test_e004_no_finding_when_a_durable_record_follows_a_helper_call() -> None:
    src = _E004_RECORD_SKIP_WITH_PREFIX.format(
        record="await write_failure(failure_path, item_id, build_failure_record(item_id, error))"
    )
    assert "E004" not in _findings(src)


@pytest.mark.parametrize(
    "record",
    [
        "remember_context(error, item_id)",
        "await write_failure(failure_path, item_id, build_failure_record(item_id))",
    ],
)
def test_e004_still_fires_when_the_record_after_a_helper_call_is_unproven(
    record: str,
) -> None:
    src = _E004_RECORD_SKIP_WITH_PREFIX.format(record=record)
    assert "E004" in _findings(src)


@pytest.mark.parametrize(
    "record",
    [
        # the record never sees the exception
        "await write_failure(failures_dir, file_id, {})",
        # not named as a failure record
        "metrics.record(file_id, e)",
        "cache.store(file_id, e)",
    ],
)
def test_e004_e007_still_fire_when_the_record_is_not_proven(record: str) -> None:
    found = _findings(_FAILURE_RECORD_SKIP.format(record=record))
    assert "E004" in found
    assert "E007" in found


def test_e004_e007_still_fire_on_an_empty_aggregate_after_a_failure_record() -> None:
    # Only a per-item None is the residual shape; `{}` reads as an empty result.
    found = _findings(
        _FAILURE_RECORD_SKIP.format(
            record="record_failure(output_path, file_id, e)"
        ).replace("return None", "return {}")
    )
    assert "E004" in found
    assert "E007" in found


# ── E008: a commented or reported optional-import guard ───────────────────────


@pytest.mark.parametrize(
    "handler",
    [
        "    except ImportError:\n"
        "        # optional: only the codegen self-check needs it\n"
        "        return",
        "    except ImportError:  # optional; the codegen check is skipped without it\n"
        "        return",
        "    except ImportError:\n"
        '        _error(path, "optional_codegen missing; cannot verify")\n'
        "        return",
        "    except ImportError:\n"
        '        report_failure(f"{path}: codegen module missing")\n'
        "        return",
    ],
)
def test_e008_no_finding_when_the_guard_is_explained_or_reported(handler: str) -> None:
    src = "def check():\n    try:\n        import optional_codegen\n" + handler + "\n"
    assert "E008" not in _findings(src)


@pytest.mark.parametrize(
    "handler",
    [
        "    except ImportError:\n        return",
        # a directive is not an explanation
        "    except ImportError:  # noqa: F401\n        return",
        # a call that reports nothing
        "    except ImportError:\n        _error(path)\n        return",
        '    except ImportError:\n        fallback("stub")\n        return',
    ],
)
def test_e008_still_fires_for_a_silent_guard(handler: str) -> None:
    src = "def check():\n    try:\n        import optional_codegen\n" + handler + "\n"
    assert "E008" in _findings(src)


# ── E004/E007: underscore-prefixed typed results ──────────────────────────────


def test_e004_e007_no_finding_for_an_underscore_prefixed_typed_result() -> None:
    # `_ProbeAnswer` is as class-like as `ReadinessAnswer` (see _class_like).
    found = _findings(
        """\
def probe(name):
    try:
        run()
    except Exception as exc:
        error = classify(exc) or SourceUnavailableError(message="down", cause=exc)
        return _ProbeAnswer(Probe(name, False, error), exc)
"""
    )
    assert "E004" not in found
    assert "E007" not in found


def test_e004_e007_still_fire_for_an_underscore_helper_given_the_raw_binding() -> None:
    # A lowercase helper stays opaque, underscore or not.
    found = _findings(
        """\
def probe(name):
    try:
        run()
    except Exception as exc:
        return _readiness_answer(name, str(exc))
"""
    )
    assert "E004" in found
    assert "E007" in found


# ── E007: a CLI exit code after the failure went to stderr ────────────────────

_CLI_EXIT = """\
import sys


def main():
    try:
        config = load_config()
    except ConfigError as e:
        {report}
        return {code}
    return 0
"""


@pytest.mark.parametrize(
    "report",
    [
        'print(f"Config error: {e}", file=sys.stderr)',
        'sys.stderr.write(f"Config error: {e}\\n")',
    ],
)
def test_e007_no_finding_for_a_non_zero_exit_after_stderr(report: str) -> None:
    assert "E007" not in _findings(_CLI_EXIT.format(report=report, code="3"))


@pytest.mark.parametrize(
    ("report", "code"),
    [
        ('print(f"Config error: {e}", file=sys.stderr)', "0"),
        ('print(f"Config error: {e}", file=sys.stderr)', "None"),
        ('print(f"Config error: {e}", file=sys.stderr)', "True"),
        # stdout is not the error channel
        ('print(f"Config error: {e}")', "3"),
    ],
)
def test_e007_still_fires_for_success_codes_or_no_stderr(
    report: str, code: str
) -> None:
    assert "E007" in _findings(_CLI_EXIT.format(report=report, code=code))


def test_runner_scans_the_e_series_as_a_whole_repo() -> None:
    # The suite runner must call scan_all, or F005's preflight scope falls back
    # to one file at a time and a helper in another module is missed.
    from conformance.suite.checks import error_handling
    from conformance.suite.runner import _CHECKS

    (registration,) = [c for c in _CHECKS if c.series == error_handling.SERIES]
    assert registration.scan_all is error_handling.scan_all


# ── E004: quiet release after a lookup, awaited results, metric emits ─────────


@pytest.mark.parametrize(
    "src",
    [
        # look the resource up, release it behind a None guard
        """\
async def finish(app):
    try:
        state = app.get_app_state("config")
        if state is not None:
            await state.close()
    except Exception:
        logger.debug("could not close the client", exc_info=True)
""",
        # a sync-or-async close whose result is awaited when awaitable
        """\
async def _close_quietly(client):
    close = getattr(client, "close", None)
    if not callable(close):
        return
    try:
        result = close()
        if hasattr(result, "__await__"):
            await result
    except Exception:
        logger.debug("close raised", exc_info=True)
""",
        # a best-effort metric emit through the metrics receiver
        """\
def emit(name, value):
    try:
        get_metrics().record_metric(name=name, value=value)
    except Exception:
        logger.debug("%s dropped", name, exc_info=True)
""",
        # a best-effort metric emit by its leaf name
        """\
def emit(metrics, name):
    try:
        metrics.record_metric(name=name, value=1.0)
    except Exception:
        logger.debug("%s dropped", name, exc_info=True)
""",
    ],
)
def test_e004_no_finding_for_quiet_lookup_release_and_metric_emit(src: str) -> None:
    assert "E004" not in _findings(src)


@pytest.mark.parametrize(
    "src",
    [
        # DEBUG without the traceback
        """\
async def finish(app):
    try:
        state = app.get_app_state("config")
        if state is not None:
            await state.close()
    except Exception:
        logger.debug("could not close the client")
""",
        # the guarded call is not a release
        """\
async def finish(app):
    try:
        state = app.get_app_state("config")
        if state is not None:
            await state.refresh()
    except Exception:
        logger.debug("could not refresh", exc_info=True)
""",
        # the release result is kept, not awaited behind the guard
        """\
async def finish(client):
    try:
        result = client.close()
    except Exception:
        logger.debug("close raised", exc_info=True)
""",
        # a looked-up value the code after the try may read
        """\
def configure(app):
    try:
        config = app.get_config()
        app.close()
    except Exception:
        logger.debug("config unavailable", exc_info=True)
""",
        # a computed attribute, not a release
        """\
def bind(self):
    try:
        self.output_path = TEMPLATE.format(run_id=current_run_id())
    except Exception:
        logger.debug("no run context", exc_info=True)
""",
        # not a metric emit
        """\
def emit(metrics, name):
    try:
        metrics.publish(name)
    except Exception:
        logger.debug("%s dropped", name, exc_info=True)
""",
    ],
)
def test_e004_still_fires_for_quiet_shapes_it_cannot_prove(src: str) -> None:
    assert "E004" in _findings(src)


# ── E004: a predicate gated on aliases of the binding ─────────────────────────

_ALIASED_GATED_SKIP = """\
async def load(key):
    try:
        return await store.get(key)
    except Exception as exc:
{aliases}
        if {test}:
            logger.debug("skip %s", key, exc_info=True)
            return None
        raise
"""


@pytest.mark.parametrize(
    ("aliases", "test"),
    [
        (
            "        msg = str(exc)",
            "'not found' in msg.lower() or 'AAF-STR-001' in msg",
        ),
        (
            "        msg = str(exc)\n        kind = type(exc).__name__",
            "kind == 'StorageNotFoundError' or 'not found' in msg",
        ),
    ],
)
def test_e004_no_finding_for_a_gated_skip_on_binding_aliases(
    aliases: str, test: str
) -> None:
    src = _ALIASED_GATED_SKIP.format(aliases=aliases, test=test)
    assert "E004" not in _findings(src)


@pytest.mark.parametrize(
    ("aliases", "test"),
    [
        # the alias reads more than the binding
        ("        msg = f'{key}: {exc}'", "'not found' in msg"),
        # the alias is rebound before the test
        ("        msg = str(exc)\n        msg = settings.mode", "'not found' in msg"),
        # the test reads neither the binding nor an alias
        ("        msg = str(exc)", "settings.optional"),
    ],
)
def test_e004_still_fires_when_the_alias_gate_is_not_proven(
    aliases: str, test: str
) -> None:
    src = _ALIASED_GATED_SKIP.format(aliases=aliases, test=test)
    assert "E004" in _findings(src)


# ── E004/E007: same-class typed-result helpers ────────────────────────────────

_SAME_CLASS_VERDICT = """\
class Probe:
{helper}

    {caller_decorator}
    async def probe({receiver}, request):
        try:
            client = await open_client(request)
        except Exception as exc:
            return {call}
        return client
"""

_STATIC_VERDICT = """\
    @staticmethod
    def verdict(exc: BaseException) -> {annotation}:
        return CheckResult(passed=False, error=classify(exc))"""

_PLAIN_VERDICT = """\
    def verdict(self, exc: BaseException) -> CheckResult:
        return CheckResult(passed=False, error=classify(exc))"""


@pytest.mark.parametrize(
    ("helper", "caller_decorator", "receiver", "call"),
    [
        (
            _STATIC_VERDICT.format(annotation="CheckResult"),
            "",
            "self",
            "self.verdict(exc)",
        ),
        (
            _STATIC_VERDICT.format(annotation="CheckResult"),
            "",
            "self",
            "Probe.verdict(exc)",
        ),
        (
            _STATIC_VERDICT.format(annotation="CheckResult"),
            "@classmethod",
            "cls",
            "cls.verdict(exc)",
        ),
        (_PLAIN_VERDICT, "", "self", "self.verdict(exc)"),
    ],
)
def test_e004_e007_no_finding_for_a_same_class_typed_result_helper(
    helper: str, caller_decorator: str, receiver: str, call: str
) -> None:
    found = _findings(
        _SAME_CLASS_VERDICT.format(
            helper=helper,
            caller_decorator=caller_decorator,
            receiver=receiver,
            call=call,
        )
    )
    assert "E004" not in found
    assert "E007" not in found


@pytest.mark.parametrize(
    ("helper", "call"),
    [
        # the annotation admits None
        (
            _STATIC_VERDICT.format(annotation="Optional[CheckResult]"),
            "self.verdict(exc)",
        ),
        (_STATIC_VERDICT.format(annotation="CheckResult | None"), "self.verdict(exc)"),
        # the binding is not what the result is built from
        (_STATIC_VERDICT.format(annotation="CheckResult"), "self.verdict(None)"),
        # a plain method reached through the class is unbound
        (_PLAIN_VERDICT, "Probe.verdict(exc)"),
    ],
)
def test_e004_e007_still_fire_when_the_same_class_result_is_not_proven(
    helper: str, call: str
) -> None:
    found = _findings(
        _SAME_CLASS_VERDICT.format(
            helper=helper, caller_decorator="", receiver="self", call=call
        )
    )
    assert "E004" in found
    assert "E007" in found


# ── E004/E007: a returned helper that logs through safe_exception_frames ──────

_LOGGING_HELPER_RETURN = """\
class Checks:
    def _check_failure(self, check, exc: BaseException) -> dict:
        friendly, matched = lookup_message(str(exc))
        logger.{level}(
            "check failed: check=%s error_class=%s mapped=%s frames=%s",
            check,
            type(exc).__name__,
            matched,
            {logged},
        )
        return {{"passed": False, "message": friendly}}

    @staticmethod
    def _internal_error(message: str, exc: BaseException) -> InternalError:
        logger.error(
            "failed unexpectedly: %s error_class=%s frames=%s",
            message,
            type(exc).__name__,
            safe_exception_frames(exc),
        )
        return InternalError(message=message)

    def run_check(self, check, strict):
        try:
            return check()
        except Exception as exc:
            if strict:
                raise {guard} from None
            return self._check_failure(check, exc)

    def probe(self, table, strict):
        try:
            return read(table), None
        except Exception as exc:
            if strict:
                raise {guard} from None
            return None, self._check_failure(table, exc)
"""


def test_e004_e007_no_finding_for_a_returned_helper_that_logs_sanitized() -> None:
    found = _findings(
        _LOGGING_HELPER_RETURN.format(
            level="warning",
            logged="safe_exception_frames(exc)",
            guard='self._internal_error("check failed", exc)',
        )
    )
    assert "E004" not in found
    assert "E007" not in found


@pytest.mark.parametrize(
    ("level", "logged", "guard"),
    [
        # the helper logs the raw exception: no redaction boundary
        ("warning", "exc", 'self._internal_error("check failed", exc)'),
        # below WARNING outside the preflight scope
        ("debug", "safe_exception_frames(exc)", 'self._internal_error("x", exc)'),
        # the strict path severs the cause without logging it
        ("warning", "safe_exception_frames(exc)", 'InternalError("check failed")'),
    ],
)
def test_e004_still_fires_when_the_returned_helper_is_not_proven(
    level: str, logged: str, guard: str
) -> None:
    found = _findings(
        _LOGGING_HELPER_RETURN.format(level=level, logged=logged, guard=guard)
    )
    assert "E004" in found


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("safe_exception_frames", True),
        ("_safe_exception_frames", True),
        ("utils_safe_traceback", True),
        ("unsafe_exception_text", False),
        ("unsafe_traceback", False),
    ],
)
def test_safe_sanitizer_words_must_start_a_name_token(
    name: str, expected: bool
) -> None:
    from conformance.suite.checks._ast_common._sanitizers import _name_is_sanitizer

    assert _name_is_sanitizer(name) is expected


def test_e005_still_fires_for_an_unsafe_named_exception_helper() -> None:
    src = """\
def run():
    try:
        work()
    except Exception as exc:
        logger.error("failed: %s", {helper}(exc))
        raise
"""
    assert "E005" in _findings(src.format(helper="unsafe_exception_text"))
    assert "E005" not in _findings(src.format(helper="safe_exception_frames"))


# ── E004: a sanitized alias logged inside the preflight scope ─────────────────


def _sanitized_alias_in_gate(handler: str, *, reached: bool = True) -> str:
    call = "        self._metadata(input)\n" if reached else ""
    return (
        _PREFLIGHT_IMPORTS + "class H(Handler):\n"
        "    def _metadata(self, input):\n"
        "        dump = {}\n"
        "        try:\n"
        "            dump = input.metadata.model_dump()\n"
        "        except Exception as exc:\n"
        f"{handler}"
        "        return dump\n"
        "    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:\n"
        f"{call}"
        "        return PreflightOutput(checks=[])\n"
    )


_SANITIZED_ALIAS_LOG = (
    "            sanitized = sanitize_cause_repr(exc)\n"
    "            logger.debug('metadata unreadable: %s', sanitized)\n"
)


def test_e004_no_finding_for_a_sanitized_alias_logged_in_preflight() -> None:
    assert "E004" not in _findings(_sanitized_alias_in_gate(_SANITIZED_ALIAS_LOG))


@pytest.mark.parametrize(
    ("handler", "reached"),
    [
        # outside the preflight scope DEBUG is not enough
        (_SANITIZED_ALIAS_LOG, False),
        # the alias is replaced before the log
        (
            "            sanitized = sanitize_cause_repr(exc)\n"
            "            sanitized = 'unavailable'\n"
            "            logger.debug('metadata unreadable: %s', sanitized)\n",
            True,
        ),
        # the alias is not built by a sanitizer
        (
            "            sanitized = describe(exc)\n"
            "            logger.debug('metadata unreadable: %s', sanitized)\n",
            True,
        ),
    ],
)
def test_e004_still_fires_when_the_sanitized_alias_is_not_proven(
    handler: str, reached: bool
) -> None:
    assert "E004" in _findings(_sanitized_alias_in_gate(handler, reached=reached))


# ── E004: a typed failure recorded as a preflight check row ───────────────────

_RECORDED_PREFLIGHT_ROW = """\
class Checks:
    @staticmethod
    def _typed_error(exc: Exception, default: type[AppError]) -> {annotation}:
        if isinstance(exc, AppError):
            return exc
        return default(cause=exc)

    async def run_checks(self, client) -> PreflightOutput:
        checks: list[PreflightCheck] = []

        def _record(name: str, *, passed: bool, error: AppError | None = None) -> None:
{record_body}

        try:
            await client.login()
        except Exception as e:
            _record("login", passed=False, error={error})
        failed = False
        try:
            await client.list_items()
        except Exception as e:
            failed = True
            _record("items", passed=False, error={error})
        return PreflightOutput(checks=checks, failed=failed)
"""

_APPEND_ROW = """\
            checks.append(
                PreflightCheck(
                    name=name,
                    passed=passed,
                    error=error.to_failure_details() if error is not None else None,
                )
            )"""


def test_e004_no_finding_when_the_typed_failure_is_recorded_as_a_check() -> None:
    src = _RECORDED_PREFLIGHT_ROW.format(
        annotation="AppError",
        record_body=_APPEND_ROW,
        error="self._typed_error(e, AuthRejectedError)",
    )
    assert "E004" not in _findings(src)


@pytest.mark.parametrize(
    ("annotation", "record_body", "error"),
    [
        # the classifier may hand back None
        ("AppError | None", _APPEND_ROW, "self._typed_error(e, AuthRejectedError)"),
        # the binding is not what the error is built from
        ("AppError", _APPEND_ROW, "self._typed_error(None, AuthRejectedError)"),
        # the row lands in a list local to the helper, then vanishes
        (
            "AppError",
            "            rows = []\n"
            + _APPEND_ROW.replace("checks.append", "rows.append"),
            "self._typed_error(e, AuthRejectedError)",
        ),
        # the helper can return before it records anything
        (
            "AppError",
            "            if not passed:\n                return\n" + _APPEND_ROW,
            "self._typed_error(e, AuthRejectedError)",
        ),
    ],
)
def test_e004_still_fires_when_the_recorded_check_is_not_proven(
    annotation: str, record_body: str, error: str
) -> None:
    src = _RECORDED_PREFLIGHT_ROW.format(
        annotation=annotation, record_body=record_body, error=error
    )
    assert "E004" in _findings(src)


# ── E004/E007: durable failure records with branches, carriers and loops ──────

_RECOVERED_BRANCH = """\
async def fetch_columns(element_id):
    try:
        return await load_columns(element_id)
    except Exception as e:
        fallback = inline_columns(element_id)
        if fallback:
            await write_failure(failures_dir, element_id, make_failure_record("fallback", e))
{branch_tail}
        await write_failure(failures_dir, element_id, make_failure_record("columns", e))
        return None
"""

_CARRIED_RECORD = """\
async def list_for_project(project_id, fetch):
    try:
        return await fetch(project_id)
    except Exception as e:
        record = {{"project_id": project_id, "errorType": type(e).__name__, "message": str(e)}}
        for attr in ("status_code", "error_code"):
            val = getattr(e, attr, None)
            if val is not None:
                record[attr] = val
{loop_extra}
        await write_failure(failures_dir, project_id, {written})
        logger.warning(
            "listing failed for project %s; continuing: %s", project_id, {logged}
        )
        return []
"""


def test_e004_no_finding_for_a_recorded_failure_with_a_recovered_branch() -> None:
    src = _RECOVERED_BRANCH.format(
        branch_tail="            return {'elementId': element_id, 'columns': fallback}"
    )
    assert "E004" not in _findings(src)


def test_e004_still_fires_when_a_recorded_branch_falls_through() -> None:
    src = _RECOVERED_BRANCH.format(branch_tail="            fallback = None")
    assert "E004" in _findings(src)


def test_e004_e007_no_finding_for_a_carried_record_and_sanitized_warning() -> None:
    found = _findings(
        _CARRIED_RECORD.format(
            loop_extra="", written="record", logged="sanitize_cause_repr(e)"
        )
    )
    assert "E004" not in found
    assert "E007" not in found


@pytest.mark.parametrize(
    ("loop_extra", "written", "logged"),
    [
        # the written record never saw the exception
        ("", "{'project_id': project_id}", "sanitize_cause_repr(e)"),
        # the warning carries no sanitized exception
        ("", "record", "project_id"),
    ],
)
def test_e007_still_fires_when_the_carried_record_is_not_proven(
    loop_extra: str, written: str, logged: str
) -> None:
    found = _findings(
        _CARRIED_RECORD.format(loop_extra=loop_extra, written=written, logged=logged)
    )
    assert "E007" in found


_LOOPED_RECORD_SKIP = """\
def parse_one(item_id):
    try:
        return parse(item_id)
    except Exception as e:
        record = {{"item_id": item_id, "message": str(e)}}
        for attr in ("status_code", "error_code"):
            val = getattr(e, attr, None)
            if val is not None:
                record[attr] = val
{loop_extra}
        write_failure(failures_dir, item_id, record)
        return None
"""


def test_e004_no_finding_for_an_assign_only_loop_before_a_carried_record() -> None:
    assert "E004" not in _findings(_LOOPED_RECORD_SKIP.format(loop_extra=""))


def test_e004_still_fires_when_the_loop_before_the_record_does_more() -> None:
    src = _LOOPED_RECORD_SKIP.format(loop_extra="                notify(attr)")
    assert "E004" in _findings(src)


# ── E004: a sanitized DEBUG before a computed fallback ────────────────────────

_SANITIZED_FALLBACK = """\
def column_names(cursor, meta):
    if meta is not None:
        try:
            count = int(meta.getColumnCount())
            names = [str(meta.getColumnLabel(i)).lower() for i in range(1, count + 1)]
            if names:
                return names
        except Exception as exc:
            logger.debug("labels unreadable; falling back:\\n%s", {logged})
    return {fallback}
"""


def test_e004_no_finding_for_a_sanitized_debug_before_a_computed_fallback() -> None:
    src = _SANITIZED_FALLBACK.format(
        logged="safe_traceback(exc)",
        fallback="[str(desc[0]).lower() for desc in cursor.description]",
    )
    assert "E004" not in _findings(src)


@pytest.mark.parametrize(
    ("logged", "fallback"),
    [
        # the raw exception, not through a sanitizer
        ("exc", "[str(desc[0]).lower() for desc in cursor.description]"),
        # a None sentinel
        ("safe_traceback(exc)", "None"),
        # an empty literal
        ("safe_traceback(exc)", "[]"),
        # a value the failed try body was building
        ("safe_traceback(exc)", "list(names)"),
    ],
)
def test_e004_still_fires_when_the_fallback_is_not_proven(
    logged: str, fallback: str
) -> None:
    src = _SANITIZED_FALLBACK.format(logged=logged, fallback=fallback)
    assert "E004" in _findings(src)


# ── E004: a converted error re-raised with its cause dropped ──────────────────

_CONVERTED_RERAISE = """\
async def wrapper(*args, **kwargs):
    try:
        return await fn(*args, **kwargs)
    except AppError:
        raise
    except Exception as exc:
        typed = {converted}
{extra}
        if typed.cause is None:
            raise typed from None
        raise typed from exc
"""


def test_e004_no_finding_for_a_converted_error_raised_from_none() -> None:
    src = _CONVERTED_RERAISE.format(converted="to_typed_failure(exc)", extra="")
    assert "E004" not in _findings(src)


@pytest.mark.parametrize(
    ("converted", "extra"),
    [
        # converted from text, not from the exception
        ("to_typed_failure(str(exc))", ""),
        # rebound before the raise
        ("to_typed_failure(exc)", "        typed = fallback_error()"),
    ],
)
def test_e004_still_fires_when_the_converted_raise_is_not_proven(
    converted: str, extra: str
) -> None:
    src = _CONVERTED_RERAISE.format(converted=converted, extra=extra)
    assert "E004" in _findings(src)


# ── E020: inequality against a single non-2xx status ──────────────────────────


def test_e020_no_finding_for_inequality_against_a_single_error_status() -> None:
    assert "E020" not in _findings(
        """\
def challenge(response):
    if response.status_code != 401:
        return None
    return parse_challenge(response.headers)
"""
    )


@pytest.mark.parametrize(
    "test",
    [
        "response.status_code != 200",
        "response.status_code >= 400",
        "200 != response.status_code",
    ],
)
def test_e020_still_fires_for_failure_status_comparisons(test: str) -> None:
    assert "E020" in _findings(
        f"""\
def fetch(response):
    if {test}:
        return None
    return response.json()
"""
    )
