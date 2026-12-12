"""Meta-tests for the I-series Dockerfile conformance checks (I001–I005).

Each rule is tested to fire *exactly* on the pattern it targets and to stay
silent for all valid alternatives — including multi-stage builds and inline
suppression.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conformance.suite.checks.dockerfile_conformance import (
    _env_vars,
    _final_stage_start_idx,
    _parse_directives,
    _parse_dockerfile,
    discover,
    scan_text,
)
from conformance.suite.rules import get_rule
from conformance.suite.schema.disposition import EnforcementTier, RuleScope

_FILE = "Dockerfile"

_VALID_DOCKERFILE = """\
FROM registry.atlan.com/public/app-runtime-base:3

COPY --chown=appuser:appuser requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY --chown=appuser:appuser . /app/

ENV ATLAN_APP_MODULE=myapp.app:MyApp
"""


def _ids(src: str) -> list[str]:
    return [f.rule_id for f in scan_text(src, _FILE)]


def _active(src: str) -> list[str]:
    return [f.rule_id for f in scan_text(src, _FILE) if not f.suppressed]


# ── Helper: fully-valid Dockerfile is clean ─────────────────────────────────


def test_valid_dockerfile_produces_no_findings() -> None:
    assert _ids(_VALID_DOCKERFILE) == []


# ── I001 — DockerfileWrongBaseImage ──────────────────────────────────────────


def test_i001_fires_on_wrong_registry() -> None:
    src = "FROM python:3.11\nENV ATLAN_APP_MODULE=myapp:MyApp\n"
    assert "I001" in _ids(src)


def test_i001_fires_on_cgr_image() -> None:
    src = "FROM cgr.dev/atlan.com/app-framework-golden:3.13\nENV ATLAN_APP_MODULE=myapp:MyApp\n"
    assert "I001" in _ids(src)


def test_i001_fires_on_latest_tag() -> None:
    src = "FROM registry.atlan.com/public/app-runtime-base:latest\nENV ATLAN_APP_MODULE=myapp:MyApp\n"
    findings = [f for f in scan_text(src, _FILE) if f.rule_id == "I001"]
    assert len(findings) == 1
    assert ":latest" in findings[0].message


def test_i001_fires_on_dev_branch_tag() -> None:
    src = "FROM registry.atlan.com/public/app-runtime-base:main\nENV ATLAN_APP_MODULE=myapp:MyApp\n"
    assert "I001" in _ids(src)


def test_i001_fires_on_pinned_patch_version() -> None:
    src = "FROM registry.atlan.com/public/app-runtime-base:3.2.1\nENV ATLAN_APP_MODULE=myapp:MyApp\n"
    assert "I001" in _ids(src)


def test_i001_fires_on_v2_major_tag() -> None:
    src = "FROM registry.atlan.com/public/app-runtime-base:2\nENV ATLAN_APP_MODULE=myapp:MyApp\n"
    assert "I001" in _ids(src)


def test_i001_fires_on_no_tag() -> None:
    # No tag implies :latest
    src = "FROM registry.atlan.com/public/app-runtime-base\nENV ATLAN_APP_MODULE=myapp:MyApp\n"
    assert "I001" in _ids(src)


def test_i001_silent_on_correct_base() -> None:
    src = "FROM registry.atlan.com/public/app-runtime-base:3\nENV ATLAN_APP_MODULE=myapp:MyApp\n"
    assert "I001" not in _ids(src)


def test_i001_silent_on_digest_pinned_base() -> None:
    # Digest pinning is strictly stronger than the major tag; must be accepted.
    digest = "a" * 64
    src = (
        f"FROM registry.atlan.com/public/app-runtime-base:3@sha256:{digest}\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
    )
    assert "I001" not in _ids(src)


def test_i001_fires_on_wrong_digest_prefix() -> None:
    # Digest on wrong base image must still fire.
    digest = "a" * 64
    src = (
        f"FROM registry.atlan.com/public/app-runtime-base:2@sha256:{digest}\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
    )
    assert "I001" in _ids(src)


@pytest.mark.parametrize(
    "suffix",
    [
        "latest",
        "sha256:" + "a" * 63,  # one hex digit short
        "sha256:" + "g" * 64,  # not hex
        "md5:" + "a" * 64,  # wrong algorithm
    ],
)
@pytest.mark.parametrize(
    "base",
    [
        "registry.atlan.com/public/app-runtime-base:3",
        "ghcr.io/atlanhq/app-runtime-base:3",
    ],
)
def test_i001_fires_on_approved_base_with_non_digest_suffix(
    base: str, suffix: str
) -> None:
    # The right base followed by '@' and anything other than a sha256 digest
    # is not a digest pin and must not pass as the approved base.
    src = f"FROM {base}@{suffix}\nENV ATLAN_APP_MODULE=myapp:MyApp\n"
    assert "I001" in _ids(src)


def test_i001_silent_on_correct_base_with_as_alias() -> None:
    src = "FROM registry.atlan.com/public/app-runtime-base:3 AS app\nENV ATLAN_APP_MODULE=myapp:MyApp\n"
    assert "I001" not in _ids(src)


def test_i001_silent_on_correct_base_with_platform() -> None:
    src = "FROM --platform=linux/amd64 registry.atlan.com/public/app-runtime-base:3\nENV ATLAN_APP_MODULE=myapp:MyApp\n"
    assert "I001" not in _ids(src)


# ── I001 — the GHCR mirror is equally approved ───────────────────────────────
#
# harbor-release.yaml publishes the base to both registries at one digest, so
# naming the mirror directly is the same image. Before this, a Dockerfile moved
# to GHCR failed I001 and remediation put the Harbor pin back -- the migration
# reverted itself. These pin the acceptance so it cannot regress silently.

_GHCR_BASE = "ghcr.io/atlanhq/app-runtime-base:3"


def test_i001_silent_on_ghcr_mirror_base() -> None:
    src = f"FROM {_GHCR_BASE}\nENV ATLAN_APP_MODULE=myapp:MyApp\n"
    assert "I001" not in _ids(src)


def test_i001_silent_on_ghcr_mirror_digest_pinned() -> None:
    digest = "c" * 64
    src = f"FROM {_GHCR_BASE}@sha256:{digest}\nENV ATLAN_APP_MODULE=myapp:MyApp\n"
    assert "I001" not in _ids(src)


def test_i001_silent_on_ghcr_mirror_with_platform_and_alias() -> None:
    src = f"FROM --platform=linux/arm64 {_GHCR_BASE} AS app\nENV ATLAN_APP_MODULE=myapp:MyApp\n"
    assert "I001" not in _ids(src)


def test_i001_silent_on_arg_base_image_with_ghcr_default() -> None:
    src = (
        f"ARG BASE_IMAGE={_GHCR_BASE}\n"
        "FROM ${BASE_IMAGE}\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
    )
    assert "I001" not in _ids(src)


def test_i001_fires_on_ghcr_mirror_wrong_tag() -> None:
    # Same tag policy as Harbor: v3 major only.
    for tag in ("latest", "3.2.1", "2", "main"):
        src = f"FROM ghcr.io/atlanhq/app-runtime-base:{tag}\nENV ATLAN_APP_MODULE=myapp:MyApp\n"
        findings = [f for f in scan_text(src, _FILE) if f.rule_id == "I001"]
        assert len(findings) == 1, tag
        assert "v3 major" in findings[0].message, tag


def test_i001_fires_on_app_runtime_base_from_unapproved_registry() -> None:
    # Only the two published locations are approved; a lookalike path is not.
    for image in (
        "ghcr.io/someone-else/app-runtime-base:3",
        "docker.io/atlanhq/app-runtime-base:3",
        "ghcr.io/atlanhq/public/app-runtime-base:3",
    ):
        src = f"FROM {image}\nENV ATLAN_APP_MODULE=myapp:MyApp\n"
        findings = [f for f in scan_text(src, _FILE) if f.rule_id == "I001"]
        assert len(findings) == 1, image
        assert "wrong registry or path" in findings[0].message, image


def test_i001_message_names_both_approved_images() -> None:
    # A remediator (human or bot) reads the message to know what to write; it
    # must learn that either registry is acceptable, not just Harbor.
    src = "FROM python:3.11\nENV ATLAN_APP_MODULE=myapp:MyApp\n"
    findings = [f for f in scan_text(src, _FILE) if f.rule_id == "I001"]
    assert len(findings) == 1
    assert "registry.atlan.com/public/app-runtime-base:3" in findings[0].message
    assert _GHCR_BASE in findings[0].message


def test_i001_checks_final_from_in_multistage() -> None:
    # Intermediate builder stage may use any image; final stage must be correct.
    src = (
        "FROM python:3.11 AS builder\n"
        "RUN echo build\n"
        "\n"
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
        "COPY --from=builder /out /app\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
    )
    assert "I001" not in _ids(src)


def test_i001_fires_when_final_from_is_wrong_in_multistage() -> None:
    src = (
        "FROM registry.atlan.com/public/app-runtime-base:3 AS base\n"
        "RUN echo first\n"
        "\n"
        "FROM python:3.11\n"  # wrong final stage
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
    )
    assert "I001" in _ids(src)


def test_i001_pointing_at_from_line() -> None:
    src = "FROM python:3.11\nENV ATLAN_APP_MODULE=myapp:MyApp\n"
    findings = [f for f in scan_text(src, _FILE) if f.rule_id == "I001"]
    assert findings[0].line == 1


def test_i001_suppressed_by_preceding_comment() -> None:
    src = (
        "# conformance: ignore[I001] SDK is the base image builder, not a consumer\n"
        "FROM cgr.dev/atlan.com/app-framework-golden:3.13\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
    )
    findings = [f for f in scan_text(src, _FILE) if f.rule_id == "I001"]
    assert len(findings) == 1
    assert findings[0].suppressed is True
    assert "I001" not in _active(src)


def test_i001_bare_suppress_without_reason_not_accepted() -> None:
    src = (
        "# conformance: ignore[I001]\n"
        "FROM python:3.11\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
    )
    assert "I001" in _active(src)


# ── I001 — build-arg base image (FROM ${BASE_IMAGE}) ─────────────────────────


def test_i001_silent_on_arg_base_image_with_approved_default() -> None:
    # The real metabase shape: ARG default pins the approved base, FROM uses it.
    src = (
        "ARG BASE_IMAGE=registry.atlan.com/public/app-runtime-base:3\n"
        "FROM ${BASE_IMAGE}\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
    )
    assert "I001" not in _ids(src)


def test_i001_silent_on_braceless_arg_base_image_with_approved_default() -> None:
    src = (
        "ARG BASE_IMAGE=registry.atlan.com/public/app-runtime-base:3\n"
        "FROM $BASE_IMAGE\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
    )
    assert "I001" not in _ids(src)


def test_i001_silent_on_arg_base_image_with_digest_pinned_default() -> None:
    digest = "a" * 64
    src = (
        f"ARG BASE_IMAGE=registry.atlan.com/public/app-runtime-base:3@sha256:{digest}\n"
        "FROM ${BASE_IMAGE}\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
    )
    assert "I001" not in _ids(src)


def test_i001_silent_on_arg_base_image_bare_redeclare_keeps_default() -> None:
    # A bare `ARG BASE_IMAGE` (multi-stage re-import) must not clear the default.
    src = (
        "ARG BASE_IMAGE=registry.atlan.com/public/app-runtime-base:3\n"
        "FROM ${BASE_IMAGE} AS builder\n"
        "ARG BASE_IMAGE\n"
        "FROM ${BASE_IMAGE}\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
    )
    assert "I001" not in _ids(src)


def test_i001_fires_on_arg_base_image_without_default() -> None:
    src = "ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nENV ATLAN_APP_MODULE=myapp:MyApp\n"
    findings = [f for f in scan_text(src, _FILE) if f.rule_id == "I001"]
    assert len(findings) == 1
    assert "no resolvable default" in findings[0].message


def test_i001_fires_on_arg_ref_with_no_arg_declared() -> None:
    src = "FROM ${BASE_IMAGE}\nENV ATLAN_APP_MODULE=myapp:MyApp\n"
    findings = [f for f in scan_text(src, _FILE) if f.rule_id == "I001"]
    assert len(findings) == 1
    assert "no resolvable default" in findings[0].message


def test_i001_fires_on_arg_base_image_wrong_default() -> None:
    src = (
        "ARG BASE_IMAGE=python:3.11\n"
        "FROM ${BASE_IMAGE}\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
    )
    assert "I001" in _ids(src)


# ── I002 — DockerfileEntrypointOverride ──────────────────────────────────────


def test_i002_fires_on_cmd() -> None:
    src = _VALID_DOCKERFILE + '\nCMD ["python", "-m", "myapp"]\n'
    findings = [f for f in scan_text(src, _FILE) if f.rule_id == "I002"]
    assert len(findings) == 1
    assert "CMD" in findings[0].message


def test_i002_fires_on_entrypoint() -> None:
    src = _VALID_DOCKERFILE + '\nENTRYPOINT ["/entrypoint.sh"]\n'
    findings = [f for f in scan_text(src, _FILE) if f.rule_id == "I002"]
    assert len(findings) == 1
    assert "ENTRYPOINT" in findings[0].message


def test_i002_fires_on_both_cmd_and_entrypoint() -> None:
    src = _VALID_DOCKERFILE + '\nCMD ["app"]\nENTRYPOINT ["/ep.sh"]\n'
    rule_ids = [f.rule_id for f in scan_text(src, _FILE) if f.rule_id == "I002"]
    assert len(rule_ids) == 2


def test_i002_silent_on_clean_dockerfile() -> None:
    assert "I002" not in _ids(_VALID_DOCKERFILE)


def test_i002_silent_on_builder_stage_cmd_entrypoint() -> None:
    # CMD/ENTRYPOINT in a builder stage are discarded by Docker — must not fire.
    src = (
        "FROM python:3.11 AS builder\n"
        'CMD ["build"]\n'
        'ENTRYPOINT ["/bin/sh"]\n'
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
    )
    assert "I002" not in _ids(src)


def test_i002_pointing_at_instruction_line() -> None:
    src = 'FROM registry.atlan.com/public/app-runtime-base:3\nENV ATLAN_APP_MODULE=myapp:MyApp\nCMD ["x"]\n'
    findings = [f for f in scan_text(src, _FILE) if f.rule_id == "I002"]
    assert findings[0].line == 3


def test_i002_suppressed_by_preceding_comment() -> None:
    src = (
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
        "# conformance: ignore[I002] legacy wrapper requires explicit CMD\n"
        'CMD ["legacy_wrapper"]\n'
    )
    findings = [f for f in scan_text(src, _FILE) if f.rule_id == "I002"]
    assert len(findings) == 1
    assert findings[0].suppressed is True


# ── I003 — DockerfileAppModuleMissing ────────────────────────────────────────


def test_i003_fires_when_env_absent() -> None:
    src = "FROM registry.atlan.com/public/app-runtime-base:3\nRUN echo hi\n"
    assert "I003" in _ids(src)


def test_i003_fires_when_module_only_in_builder_stage() -> None:
    # ENV in the builder stage doesn't carry into the final image — must fire.
    src = (
        "FROM python:3.11 AS builder\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
    )
    assert "I003" in _ids(src)


def test_i003_builder_only_message_mentions_builder_stage() -> None:
    # When the module is set only in a builder stage, the message should say so
    # rather than the generic "is not set" — more actionable for the developer.
    src = (
        "FROM python:3.11 AS builder\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
    )
    findings = [f for f in scan_text(src, _FILE) if f.rule_id == "I003"]
    assert findings
    assert "builder stage" in findings[0].message


def test_i003_fires_when_env_set_empty() -> None:
    src = "FROM registry.atlan.com/public/app-runtime-base:3\nENV ATLAN_APP_MODULE=\n"
    assert "I003" in _ids(src)


def test_i003_fires_on_whitespace_only_value() -> None:
    # "ENV ATLAN_APP_MODULE=\" \"" must not pass — whitespace-only is empty.
    src = (
        'FROM registry.atlan.com/public/app-runtime-base:3\nENV ATLAN_APP_MODULE=" "\n'
    )
    assert "I003" in _ids(src)


def test_i003_fires_on_unresolved_build_arg() -> None:
    # "$UNDEFINED_ARG" is truthy as a Python string but unresolved at runtime.
    src = "FROM registry.atlan.com/public/app-runtime-base:3\nENV ATLAN_APP_MODULE=$UNDEFINED_ARG\n"
    assert "I003" in _ids(src)


def test_i003_fires_on_global_arg_reference_without_default() -> None:
    # Global ARG, no default, no re-import: nothing to expand.
    src = (
        "ARG APP_MODULE\n"
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
        "ENV ATLAN_APP_MODULE=${APP_MODULE}\n"
    )
    assert "I003" in _ids(src)


def test_i003_silent_on_final_stage_arg_default() -> None:
    # The production shape: ARG with a concrete default declared *after* FROM,
    # so Docker bakes it into ATLAN_APP_MODULE at build time.
    src = (
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
        "ARG APP_MODULE=app.connector:MyApp\n"
        "ENV ATLAN_APP_MODULE=${APP_MODULE}\n"
    )
    assert "I003" not in _ids(src)


def test_i003_fires_on_global_arg_default_without_stage_redeclare() -> None:
    # A default declared before the first FROM is a *global* ARG.  Docker does
    # not expose it inside a stage, so the ENV expands to an empty value.
    src = (
        "ARG APP_MODULE=app.connector:MyApp\n"
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
        "ENV ATLAN_APP_MODULE=${APP_MODULE}\n"
    )
    assert "I003" in _ids(src)


def test_i003_silent_on_global_arg_default_with_stage_redeclare() -> None:
    # A bare "ARG APP_MODULE" in the final stage re-imports the global default.
    src = (
        "ARG APP_MODULE=app.connector:MyApp\n"
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
        "ARG APP_MODULE\n"
        "ENV ATLAN_APP_MODULE=${APP_MODULE}\n"
    )
    assert "I003" not in _ids(src)


def test_i003_fires_when_stage_arg_is_declared_below_the_env() -> None:
    # Docker expands in instruction order: the ENV runs before the ARG exists.
    src = (
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
        "ENV ATLAN_APP_MODULE=${APP_MODULE}\n"
        "ARG APP_MODULE=app.connector:MyApp\n"
    )
    assert "I003" in _ids(src)


def test_i003_fires_on_builder_stage_arg_default() -> None:
    # A builder stage's ARG default does not carry into the final stage.
    src = (
        "FROM python:3.12 AS builder\n"
        "ARG APP_MODULE=app.connector:MyApp\n"
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
        "ENV ATLAN_APP_MODULE=${APP_MODULE}\n"
    )
    assert "I003" in _ids(src)


def test_i003_fires_on_arg_reference_with_empty_default() -> None:
    # "ARG APP_MODULE=" resolves to an empty value, not a module:Class.
    src = (
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
        "ARG APP_MODULE=\n"
        "ENV ATLAN_APP_MODULE=${APP_MODULE}\n"
    )
    assert "I003" in _ids(src)


def test_i003_fires_on_bad_shape_no_colon() -> None:
    src = "FROM registry.atlan.com/public/app-runtime-base:3\nENV ATLAN_APP_MODULE=myapp\n"
    assert "I003" in _ids(src)


def test_i003_fires_on_bad_shape_empty_class() -> None:
    src = "FROM registry.atlan.com/public/app-runtime-base:3\nENV ATLAN_APP_MODULE=myapp:\n"
    assert "I003" in _ids(src)


def test_i003_uses_last_write_when_redefined_to_bad() -> None:
    # Docker uses the last assignment; good → $UNDEFINED must fire.
    src = (
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
        "ENV ATLAN_APP_MODULE=$UNDEFINED\n"
    )
    assert "I003" in _ids(src)


def test_i003_silent_when_redefined_to_good() -> None:
    # Docker uses the last assignment; empty → valid must be silent.
    src = (
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
        "ENV ATLAN_APP_MODULE=\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
    )
    assert "I003" not in _ids(src)


def test_i003_uses_last_write_when_same_instruction_multi_pair() -> None:
    # When the same key appears twice in one ENV instruction, dict overwrite in
    # _env_vars means the last pair wins.  good ATLAN_APP_MODULE=bad on one
    # line must fire because bad is the effective value.
    src = (
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp ATLAN_APP_MODULE=$UNDEFINED\n"
    )
    assert "I003" in _ids(src)


def test_i003_silent_on_key_value_form() -> None:
    src = "FROM registry.atlan.com/public/app-runtime-base:3\nENV ATLAN_APP_MODULE=myapp.app:MyApp\n"
    assert "I003" not in _ids(src)


def test_i003_silent_on_space_separated_form() -> None:
    src = "FROM registry.atlan.com/public/app-runtime-base:3\nENV ATLAN_APP_MODULE myapp.app:MyApp\n"
    assert "I003" not in _ids(src)


def test_i003_silent_on_multi_pair_env() -> None:
    src = (
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
        "ENV OTHER=val ATLAN_APP_MODULE=myapp:MyApp\n"
    )
    assert "I003" not in _ids(src)


def test_i003_finding_at_line_1() -> None:
    src = "FROM registry.atlan.com/public/app-runtime-base:3\n"
    findings = [f for f in scan_text(src, _FILE) if f.rule_id == "I003"]
    assert findings[0].line == 1


def test_i003_suppressed_by_first_line_comment() -> None:
    # For a file-level missing finding, a directive at line 1 suppresses it.
    src = (
        "# conformance: ignore[I003] module set via deployment env var injection\n"
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
    )
    findings = [f for f in scan_text(src, _FILE) if f.rule_id == "I003"]
    assert len(findings) == 1
    assert findings[0].suppressed is True
    assert "I003" not in _active(src)


# ── I004 — DockerfileAppModeHardcoded ────────────────────────────────────────


def test_i004_fires_on_hardcoded_mode() -> None:
    src = _VALID_DOCKERFILE + "\nENV ATLAN_APP_MODE=worker\n"
    findings = [f for f in scan_text(src, _FILE) if f.rule_id == "I004"]
    assert len(findings) == 1


def test_i004_fires_on_server_mode() -> None:
    src = _VALID_DOCKERFILE + "\nENV ATLAN_APP_MODE=server\n"
    assert "I004" in _ids(src)


def test_i004_fires_on_mode_in_multi_pair_env() -> None:
    src = _VALID_DOCKERFILE + "\nENV SOME_VAR=val ATLAN_APP_MODE=worker\n"
    assert "I004" in _ids(src)


def test_i004_silent_when_mode_not_set() -> None:
    assert "I004" not in _ids(_VALID_DOCKERFILE)


def test_i004_pointing_at_env_line() -> None:
    src = (
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
        "ENV ATLAN_APP_MODE=worker\n"
    )
    findings = [f for f in scan_text(src, _FILE) if f.rule_id == "I004"]
    assert findings[0].line == 3


def test_i004_suppressed_by_preceding_comment() -> None:
    src = (
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
        "# conformance: ignore[I004] single-mode app, mode is always worker\n"
        "ENV ATLAN_APP_MODE=worker\n"
    )
    findings = [f for f in scan_text(src, _FILE) if f.rule_id == "I004"]
    assert findings[0].suppressed is True
    assert "I004" not in _active(src)


def test_i004_silent_on_builder_stage_mode() -> None:
    # ENV ATLAN_APP_MODE in a builder stage doesn't cross stage boundaries — must not fire.
    src = (
        "FROM python:3.11 AS builder\n"
        "ENV ATLAN_APP_MODE=worker\n"
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
    )
    assert "I004" not in _ids(src)


# ── I005 — DockerfileRootUser ─────────────────────────────────────────────────


def test_i005_fires_on_user_root() -> None:
    src = _VALID_DOCKERFILE + "\nUSER root\n"
    findings = [f for f in scan_text(src, _FILE) if f.rule_id == "I005"]
    assert len(findings) == 1
    assert "root" in findings[0].message


def test_i005_fires_on_user_zero() -> None:
    src = _VALID_DOCKERFILE + "\nUSER 0\n"
    findings = [f for f in scan_text(src, _FILE) if f.rule_id == "I005"]
    assert len(findings) == 1


def test_i005_fires_on_root_case_insensitive() -> None:
    src = _VALID_DOCKERFILE + "\nUSER ROOT\n"
    assert "I005" in _ids(src)


def test_i005_fires_on_user_zero_zero() -> None:
    # USER 0:0 — group-qualified root; user part is still 0.
    src = _VALID_DOCKERFILE + "\nUSER 0:0\n"
    assert "I005" in _ids(src)


def test_i005_fires_on_root_root() -> None:
    # USER root:root — group-qualified; user part is root.
    src = _VALID_DOCKERFILE + "\nUSER root:root\n"
    assert "I005" in _ids(src)


def test_i005_fires_on_root_zero() -> None:
    # USER root:0 — root user with gid 0.
    src = _VALID_DOCKERFILE + "\nUSER root:0\n"
    assert "I005" in _ids(src)


def test_i005_fires_on_zero_with_nonroot_group() -> None:
    # USER 0:1000 — uid 0 (root) even though gid is non-root.
    src = _VALID_DOCKERFILE + "\nUSER 0:1000\n"
    assert "I005" in _ids(src)


def test_i005_silent_on_nonroot_with_group() -> None:
    # USER appuser:appgroup — neither part is root/0.
    src = _VALID_DOCKERFILE + "\nUSER appuser:appgroup\n"
    assert "I005" not in _ids(src)


def test_i005_silent_on_user_appuser() -> None:
    # Explicit USER appuser is fine (base already sets it; no harm in being explicit).
    src = _VALID_DOCKERFILE + "\nUSER appuser\n"
    assert "I005" not in _ids(src)


def test_i005_silent_when_no_user_instruction() -> None:
    assert "I005" not in _ids(_VALID_DOCKERFILE)


def test_i005_ignores_builder_stage_root_user() -> None:
    # USER root in an intermediate builder stage is not flagged.
    src = (
        "FROM python:3.11 AS builder\n"
        "USER root\n"
        "RUN apt-get install -y curl\n"
        "\n"
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
        "COPY --from=builder /usr/bin/curl /usr/bin/curl\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
    )
    assert "I005" not in _ids(src)


def test_i005_fires_on_root_in_final_stage_of_multistage() -> None:
    src = (
        "FROM python:3.11 AS builder\n"
        "USER root\n"
        "\n"
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
        "USER root\n"  # bad — in final stage
    )
    findings = [f for f in scan_text(src, _FILE) if f.rule_id == "I005"]
    assert len(findings) == 1
    assert findings[0].line == 6


def test_i005_fires_when_root_is_final_effective_user() -> None:
    src = (
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
        "USER root\n"
        "RUN install-jdk\n"
    )
    assert "I005" in _ids(src)


def test_i005_silent_when_appuser_restores_runtime_user() -> None:
    src = (
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
        "USER root\n"
        "RUN install-jdk\n"
        "USER appuser\n"
    )
    assert "I005" not in _ids(src)


def test_i005_pointing_at_user_line() -> None:
    src = (
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
        "USER root\n"
    )
    findings = [f for f in scan_text(src, _FILE) if f.rule_id == "I005"]
    assert findings[0].line == 3


def test_i005_suppressed_by_preceding_comment() -> None:
    src = (
        "FROM registry.atlan.com/public/app-runtime-base:3\n"
        "ENV ATLAN_APP_MODULE=myapp:MyApp\n"
        "# conformance: ignore[I005] needs root to bind privileged port\n"
        "USER root\n"
    )
    findings = [f for f in scan_text(src, _FILE) if f.rule_id == "I005"]
    assert findings[0].suppressed is True
    assert "I005" not in _active(src)


# ── _parse_dockerfile internals ──────────────────────────────────────────────


def test_parse_handles_line_continuation() -> None:
    src = "ENV FOO=bar \\\n    BAZ=qux\n"
    instrs = _parse_dockerfile(src)
    assert len(instrs) == 1
    assert instrs[0].keyword == "ENV"
    assert "FOO=bar" in instrs[0].args
    assert "BAZ=qux" in instrs[0].args


def test_parse_skips_comments_and_blank_lines() -> None:
    src = "\n# this is a comment\nFROM python:3.11\n"
    instrs = _parse_dockerfile(src)
    assert len(instrs) == 1
    assert instrs[0].keyword == "FROM"
    assert instrs[0].line == 3


def test_parse_records_correct_start_line() -> None:
    src = "FROM python:3.11\n\nENV ATLAN_APP_MODULE=myapp:MyApp\n"
    instrs = _parse_dockerfile(src)
    assert instrs[0].line == 1
    assert instrs[1].line == 3


# ── _env_vars internals ──────────────────────────────────────────────────────


def test_env_vars_key_value_form() -> None:
    assert _env_vars("ATLAN_APP_MODULE=myapp.app:MyApp") == {
        "ATLAN_APP_MODULE": "myapp.app:MyApp"
    }


def test_env_vars_multiple_pairs() -> None:
    result = _env_vars("FOO=bar BAZ=qux")
    assert result == {"FOO": "bar", "BAZ": "qux"}


def test_env_vars_deprecated_space_form() -> None:
    assert _env_vars("ATLAN_APP_MODULE myapp.app:MyApp") == {
        "ATLAN_APP_MODULE": "myapp.app:MyApp"
    }


def test_env_vars_empty_value() -> None:
    assert _env_vars("ATLAN_APP_MODULE=") == {"ATLAN_APP_MODULE": ""}


# ── BOM and CRLF normalisation ───────────────────────────────────────────────


def test_parser_strips_utf8_bom() -> None:
    # A UTF-8 BOM on the first line must not corrupt the FROM keyword.
    bom = "﻿"
    src = f"{bom}FROM registry.atlan.com/public/app-runtime-base:3\nENV ATLAN_APP_MODULE=myapp:MyApp\n"
    assert _ids(src) == []


def test_parser_normalises_crlf() -> None:
    # Windows CRLF line endings must not leak \r into shlex tokens.
    src = "FROM registry.atlan.com/public/app-runtime-base:3\r\nENV ATLAN_APP_MODULE=myapp:MyApp\r\n"
    assert _ids(src) == []


def test_parser_normalises_bare_cr() -> None:
    src = "FROM registry.atlan.com/public/app-runtime-base:3\rENV ATLAN_APP_MODULE=myapp:MyApp\r"
    assert _ids(src) == []


def test_bom_does_not_bypass_i001() -> None:
    # A BOM before a wrong base image must still produce an I001 finding.
    bom = "﻿"
    src = f"{bom}FROM python:3.11\nENV ATLAN_APP_MODULE=myapp:MyApp\n"
    assert "I001" in _ids(src)


# ── _parse_directives internals ──────────────────────────────────────────────


def test_parse_directives_captures_rule_id_and_reason() -> None:
    src = "# conformance: ignore[I001] this is the base image builder\n"
    d = _parse_directives(src)
    assert 1 in d
    rule_ids, just = d[1]
    assert rule_ids == frozenset({"I001"})
    assert just == "this is the base image builder"


def test_parse_directives_rejects_bare_without_reason() -> None:
    src = "# conformance: ignore[I001]\n"
    assert _parse_directives(src) == {}


def test_parse_directives_multiple_ids() -> None:
    src = "# conformance: ignore[I001,I002] multi-rule suppress\n"
    d = _parse_directives(src)
    rule_ids, _ = d[1]
    assert rule_ids == frozenset({"I001", "I002"})


# ── _final_stage_start_idx internals ─────────────────────────────────────────


def test_final_stage_start_idx_single_stage() -> None:
    instrs = _parse_dockerfile("FROM python:3.11\nRUN echo hi\n")
    assert _final_stage_start_idx(instrs) == 0


def test_final_stage_start_idx_multistage() -> None:
    src = "FROM python:3.11 AS builder\nRUN echo b\nFROM base:3\nRUN echo f\n"
    instrs = _parse_dockerfile(src)
    idx = _final_stage_start_idx(instrs)
    assert instrs[idx].keyword == "FROM"
    assert "base:3" in instrs[idx].args


# ── discover() ───────────────────────────────────────────────────────────────


def test_discover_finds_dockerfile_at_root(tmp_path: Path) -> None:
    (tmp_path / "Dockerfile").write_text("FROM python:3.11\n")
    found = discover(tmp_path)
    assert len(found) == 1
    assert found[0].name == "Dockerfile"


def test_discover_empty_when_no_dockerfile(tmp_path: Path) -> None:
    assert discover(tmp_path) == []


# ── Rule metadata wiring ──────────────────────────────────────────────────────


def test_i001_rule_metadata() -> None:
    rule = get_rule("I001")
    assert rule.name == "DockerfileWrongBaseImage"
    assert rule.tier == EnforcementTier.BLOCK
    assert rule.scope == RuleScope.APP
    assert rule.autofixable is True
    assert rule.rationale.strip()


def test_i002_rule_metadata() -> None:
    rule = get_rule("I002")
    assert rule.name == "DockerfileEntrypointOverride"
    assert rule.tier == EnforcementTier.BLOCK
    assert rule.scope == RuleScope.APP


def test_i003_rule_metadata() -> None:
    rule = get_rule("I003")
    assert rule.name == "DockerfileAppModuleMissing"
    assert rule.tier == EnforcementTier.BLOCK
    assert rule.scope == RuleScope.APP


def test_i004_rule_metadata() -> None:
    rule = get_rule("I004")
    assert rule.name == "DockerfileAppModeHardcoded"
    assert rule.tier == EnforcementTier.BLOCK
    assert rule.scope == RuleScope.APP


def test_i005_rule_metadata() -> None:
    rule = get_rule("I005")
    assert rule.name == "DockerfileRootUser"
    assert rule.tier == EnforcementTier.BLOCK
    assert rule.scope == RuleScope.APP
