"""Shared "read a rendered param back off an on-disk managed file" extractors.

Leaf module: no dependency on ``conformance.suite`` or ``conformance.bootstrap.command``.
Both the C002 drift checker (``conformance.suite.checks.bootstrap_drift``) and the
``bootstrap`` command's re-run autodetection (``conformance.bootstrap.command``)
import from here at module level, so a template format change can't leave one
caller silently out of sync with the other — and neither layer has to reach
into the other's module to share this logic (which previously produced a
``bootstrap.command -> suite.checks.bootstrap_drift -> bootstrap.render``
import cycle, dodged only by making the ``command.py`` side's imports
function-local).
"""

from __future__ import annotations

import re

import msgspec

# conformance.yaml's exit-zero mode is rendered as a GitHub Actions expression
# (`exit-zero: ${{ ... || << exit_zero >> }}`), not a plain `key: "value"` pair
# — the boolean is the last token before the closing `}}`.
EXIT_ZERO_RE = re.compile(r"exit-zero:.*\|\|\s*(true|false)\s*\}\}")

# checks.yml's optional system-deps step is rendered as an apt-get command
# inside a `run: |` block, not a `key: value` pair, so its packages are read
# back off the install line itself. Deliberately tolerant of how the step was
# hand-written before this flag existed (any `apt-get install` line in the
# file, with or without `sudo`, with flags in any order) — the repos this
# needs to detect are exactly the ones carrying a pre-existing hand-added
# step, and failing to detect one means bootstrap deletes it.
# The argument list runs to end-of-line, continuing across any `\`-escaped
# newlines so a multi-line `apt-get install -y \` step is read whole.
_APT_INSTALL_RE = re.compile(
    r"apt-get\s+install\b(?P<args>(?:[^\n\\]|\\[ \t]*\n)*)",
)
# Debian package names allow lowercase letters, digits, '+', '-', '.'; the
# apt-get argument list also legitimately carries a version pin ('pkg=1.2-3')
# or an explicit release ('pkg/bookworm'), and uppercase appears in a few real
# archive names. This doubles as the validator for the ``--system-deps``
# flag (see ``bootstrap.args.normalize_system_deps``): the value is interpolated
# into a `run:` block in a generated workflow, so anything outside this set —
# above all shell metacharacters and `$` expansions — is rejected on input and
# dropped on extraction rather than escaped.
APT_PACKAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+/=:-]*$")

# The narrower grammar the build-and-publish reusable's certify job validates
# its ``apt_packages`` input against (``build-and-publish-app.yaml``'s
# "Install apt packages" step: ``[a-z0-9][a-z0-9+.-]*`` per token). A token
# ``APT_PACKAGE_RE`` accepts but this does not — a version pin
# (``pkg=1.2-3``), a release (``pkg/bookworm``), an arch (``pkg:amd64``),
# uppercase — fails that validation, and with it the certify job, before
# anything is installed. Keep the two in step with that step's ``grep -xE``.
CERTIFY_APT_PACKAGE_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]*$")

# Ends the package list: whatever follows belongs to another command.
_SHELL_OPERATOR_RE = re.compile(r"[;&|]")

# A commented-out install line describes packages the repo decided NOT to
# install, so it must not be extracted: bootstrap would render them into the
# managed step, and the re-rendered file would then never match the on-disk one
# (the comment stays, the step is added) — permanent C002 drift no re-run can
# clear. Dropped before matching rather than inside the loop so a `\`-continued
# comment block can't leak its later lines in either.
_COMMENT_LINE_RE = re.compile(r"^[ \t]*#.*$", re.MULTILINE)


# Matches a pinned SHA (40 lowercase hex chars) and its optional trailing version
# comment. Example: "@df4cb1c069e1874edd31b4311f1884172cec0e10 # v6.0.3" →
# "@<pinned>".
_ACTION_PIN_RE = re.compile(r"@[0-9a-f]{40}(?:[ \t]+#[^\n]*)?")

# tests.yaml's `app-name`, `app-image-name` and `enable-e2e` used to be read by
# regexes anchored on one value spelling (`: "([^"]+)"` / a bare `true|false`).
# They are inputs of the reusable job, so they are now read like
# `force-external-runtime`: `extract_field` scoped to that job's `with:` block.
# An anchored regex only ever recognised the spelling the template emits, so a
# repo that hand-wrote a bare or single-quoted value read as *absent* and could
# never be re-synced — the same "a hand-written spelling defeats the read-back"
# class as the services-script line below, which two real repos hit.
# The *commented-out* line that anchoring was there to exclude is excluded more
# strongly by the new path: `reusable_job_with_block` is built from
# `structural_lines`, which blanks comment lines outright.

# `services-script` is read the same way, and for the same reason. Bare matters:
# the two repos that actually run a services script (atlan-mongodbatlas-app,
# atlan-tableau-app) hand-wrote it unquoted, pre-dating this template, and a
# quoted-only read-back deleted their active line on every --resync. The regex
# that replaced accepted bare and double-quoted values only, and its bare arm
# excluded just `"` and `#` — so a single-quoted value matched *with the quotes
# attached* and was re-rendered into the path. The re-render normalises to the
# quoted form the template has always emitted: one-time C002 drift for those two
# files, against losing or corrupting the value.

# tests-reusable.yaml's `unit-coverage-fail-under` input, bare or either quote.
# Anchored and uncommented-only for the same reason as the lines above. Each quote
# pair is matched as a unit (`"(\d+)"`, `'(\d+)'` or `\d+`, never a lone
# leading/trailing quote) so a half-quoted line — which the YAML parser would
# reject anyway — can't read back as a valid declaration. It keeps a regex rather
# than moving to `extract_field` because the `\d+` is load-bearing: the value is
# passed to `int()` below, and a non-numeric one must read as absent (and so reach
# the guard) rather than raise.
_UNIT_COVERAGE_FAIL_UNDER_RE = re.compile(
    r"^\s+unit-coverage-fail-under:\s+(?:\"(\d+)\"|'(\d+)'|(\d+))\s*$", re.MULTILINE
)

# An *explicit* ``secrets:`` mapping — the caller shape that composes
# ``E2E_SOURCE_ENV_JSON`` out of this repo's per-connector source-credential
# secret NAMES. ``secrets: inherit`` can neither compose nor rename, so
# downgrading an explicit mapping to it leaves the reusable's integration and
# e2e legs with no source credentials at all, failing later with what reads as
# a source-system error (FND-604). Matched in mapping form only: nothing but an
# optional trailing comment may follow the colon. The key may be bare or
# single/double-quoted — a quoted ``"secrets":`` is the same declaration.
_SECRETS_MAPPING_RE = re.compile(
    r"^(?P<indent>[ \t]+)(?:secrets|\"secrets\"|'secrets'):[ \t]*(?:#[^\n]*)?$",
    re.MULTILINE,
)

# A ``secrets:`` line carrying its value *inline* rather than as an indented
# block: a flow mapping (``secrets: {A: ${{ secrets.A }}}``), an alias
# (``secrets: *shared``), or an anchored value. Matched separately from
# ``_SECRETS_MAPPING_RE`` because these forms are preserved by neither half of
# the FND-604 fix: ``extract_secrets_block`` splices block form only, so it
# returns ``""`` and the re-render emits ``secrets: inherit`` — yet ``secrets``
# parses as a key on *both* sides of ``unpreserved_declarations``, so the
# generalised guard reads the shared key name as proof of preservation and does
# not refuse. That combination reproduces the exact silent downgrade this module
# exists to stop, through a different spelling of the same declaration, so the
# form is detected and routed to the refusal instead.
_SECRETS_INLINE_RE = re.compile(
    r"^[ \t]+(?:secrets|\"secrets\"|'secrets'):[ \t]+(?P<value>[^#\s][^\n]*?)[ \t]*$",
    re.MULTILINE,
)

# The ``uses:`` line that identifies the job calling the SDK's reusable test
# workflow. ``force-external-runtime`` is an *input of that job*, so the read for
# it is scoped to that job's ``with:`` block: an unscoped search returns the
# first match anywhere in the file, including one under an unrelated job a repo
# added, and hoists it into the rendered ``jobs.tests.with`` — forcing the
# external runtime on a repo that never asked for it.
#
# Keyed on the reusable's own path rather than on the job being named ``tests``:
# the job name is the branch-protection context string and a repo is free to
# change it, but a job that takes this input is by definition the one calling
# this workflow.
_TESTS_REUSABLE_USES_RE = re.compile(
    r"^(?P<indent>[ \t]+)uses:[ \t]*[^\s#]*tests-reusable\.ya?ml[^\s#]*[ \t]*(?:#[^\n]*)?$",
    re.MULTILINE,
)

# A YAML mapping key as written, with an optional leading sequence dash so a
# list-of-mappings entry counts as a declaration too. The lookahead requires a
# space or end-of-line after the colon, so a bare ``http://x`` inside a value
# cannot read as a key. The key may be bare or single/double-quoted — a quoted
# ``"secrets":`` is the same declaration as ``secrets:``, and a read that only
# knew the bare spelling would be blind to it (the quoted-key class below). The
# quote character is captured so ``_yaml_key`` can strip it; a half-quoted key
# (one the YAML parser would reject) never matches.
_KEY_LINE_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?:-[ \t]+)?"
    r"(?P<key>(?:(?P<quote>[\"'])[A-Za-z0-9_.-]+(?P=quote)|[A-Za-z0-9_.-]+)):(?=[ \t]|$)"
)


def _yaml_key(raw: str) -> str:
    """Return *raw* (a ``_KEY_LINE_RE`` key capture) with any quotes stripped.

    The one normalisation every key comparison goes through, so the guard, the
    scoped readers, and ``declared_keys`` cannot disagree about whether a quoted
    ``"secrets":`` is the same declaration as a bare ``secrets:``.
    """
    return raw.strip("\"'")


# ``key: |`` / ``key: >-`` and friends: every more-indented line that follows is
# opaque scalar content, not structure, so it must not be mined for keys. The
# header may carry an optional YAML tag (``!!str``, ``!custom``, ``!<tag:x>``)
# before the indicator, and the chomping (``-``/``+``) and indent (``\d``)
# indicators may appear in either order — ``|2-`` is as valid as ``|-2``. A
# shape this misses leaves the scalar body visible as structure, so a ``uses:``
# or ``with:`` quoted inside it is mined as a real declaration (the
# scalar-header class below).
_BLOCK_SCALAR_RE = re.compile(
    r":[ \t]*(?:(?:!!?[^\s|>]+|!<[^>\s]*>)[ \t]+)?[|>](?:[+-]?\d*|\d+[+-]?)[ \t]*(?:#[^\n]*)?$"
)

# The floor `tests-reusable.yaml` applies when a caller says nothing — its
# ``unit-coverage-fail-under`` input default. An app may raise its own floor
# above this and keep it (see ``extract_tests_yaml_params``); it may not drop
# below it, because that would use the app's own workflow to opt out of a bar
# the SDK sets for the whole fleet.
#
# Duplicated here rather than read from the workflow because this package ships
# standalone into consumer repos, where application-sdk's workflow files are not
# on disk. ``test_bootstrap`` pins the constant against the real input default in
# the monorepo, so the two cannot drift apart unnoticed.
#
# Note the division of labour: whether the resulting floor is high enough to
# ever fail a run is T014 (CoverageGateDisabled)'s question, not C002's. C002
# only decides whether a per-app value is a preserved choice or drift.
SDK_UNIT_COVERAGE_FLOOR = 0

# ``tests-reusable.yaml``'s ``install-app-to-tenant`` default. Copied here for
# the same reason as the coverage floor above — this package ships standalone —
# and pinned against the real input default by ``test_bootstrap``, which is what
# makes the policy drop below safe: if the SDK ever flips this default, that test
# fails in the monorepo instead of nine repos silently losing their install.
SDK_INSTALL_APP_TO_TENANT_DEFAULT = "true"

# ``tests-reusable.yaml``'s ``enable-e2e`` default, which is also the value the
# template omits the line for. Pinned against the real input default by
# ``test_bootstrap``, same as the install default above.
SDK_ENABLE_E2E_DEFAULT = "true"

# Conditions earlier canonical tests.yaml templates put on the `tests` caller
# job to skip a bump-version PR's own run. They were the template's only `if:`.
# The current template has none: the skip moved inside the reusable
# (`skip-on-bump-pr`, FND-3947). Without this list, `unpreserved_declarations`
# would read `if` as a dropped per-repo key and refuse every repo's resync. The
# carve-out applies only when the `if:` value is exactly one of these strings,
# so a repo's own condition still reaches the refusal.
RETIRED_TESTS_JOB_CONDITIONS = (
    # FND-3839 (#4359): `/gate-check` dispatches the shim instead.
    "!startsWith(github.head_ref, 'bump-version')",
    # FND-3748 (#4306): the `gate-check` / `e2e` label opted the PR run in.
    "!startsWith(github.head_ref, 'bump-version') || "
    "(contains(github.event.pull_request.labels.*.name, 'gate-check') && "
    "(github.event.action != 'labeled' || github.event.label.name == 'gate-check')) || "
    "(contains(github.event.pull_request.labels.*.name, 'e2e') && "
    "(github.event.action != 'labeled' || github.event.label.name == 'e2e'))",
)

# Keys earlier canonical tests.yaml templates declared for an input the reusable
# no longer reads: the ``agent_name_override`` dispatch input and its
# ``agent-name-override`` passthrough. tests-reusable.yaml has ignored that input
# since 2026-07-14, so dropping either key changes nothing a run does, whatever
# its value (FND-5743). Without the carve-out, ``unpreserved_declarations`` would
# read both as dropped per-repo keys and refuse every repo's resync.
#
# Location-conditioned, not name-wide: a key is dropped only when it appears
# nowhere but at its old canonical place (the dispatch input block, and the
# passthrough of exactly ``${{ inputs.agent_name_override }}``). A custom job or
# step key spelled the same still reaches the refusal.
RETIRED_TESTS_YAML_KEYS = ("agent_name_override", "agent-name-override")
_RETIRED_DISPATCH_INPUT_RE = re.compile(r"^ {6}agent_name_override:[ \t]*$")
_RETIRED_PASSTHROUGH_RE = re.compile(
    r"^ {6}agent-name-override:[ \t]*\$\{\{[ \t]*inputs\.agent_name_override[ \t]*\}\}"
    r"[ \t]*(?:#.*)?$"
)

# A single-token value: no whitespace, no quote, no ``#``. The shape every
# path/name/ref-valued input below is checked against before it is read back,
# because the template re-emits these inside double quotes — a value carrying a
# quote would render invalid YAML, and one carrying a ``#`` or a space would
# either truncate or change meaning. A value this rejects reads as *absent*, so
# it reaches ``unpreserved_declarations`` and refuses the resync rather than
# being silently rewritten into something else.
_PLAIN_VALUE_RE = re.compile(r"^[A-Za-z0-9_.,/:@+*=-]+$")

# Every remaining input of ``tests-reusable.yaml`` that the canonical
# ``tests.yaml`` now has a slot for, as ``(render param, input, value shape)``.
#
# FND-1143: an input with no slot is not merely unsupported, it *freezes* any
# repo that passes it — ``--resync`` refuses the whole file rather than delete
# the declaration (FND-604), so every structural update the template carries is
# withheld too. That cost 25 of the fleet's 80 ``tests.yaml`` repos, across 13
# inputs; ``install-app-to-tenant`` is handled by the policy drop below instead,
# and ``test-paths`` / ``pytest-args`` by the block-scalar splice, because both
# are written as folded scalars in the wild.
#
# The shape is what the value must parse as to be read back. Anything else is
# left to the round-trip guard: a bare ``timeout-minutes: soon`` must refuse the
# resync, not be re-rendered as a number nobody wrote.
_TESTS_YAML_VALUE_INPUTS: tuple[tuple[str, str, str], ...] = (
    ("timeout_minutes", "timeout-minutes", "int"),
    ("apt_packages", "apt-packages", "apt"),
    ("private_git_deps", "private-git-deps", "bool"),
    ("git_lfs_skip_smudge", "git-lfs-skip-smudge", "bool"),
    ("lfs", "lfs", "bool"),
    ("test_lfs", "test-lfs", "bool"),
    ("java_version", "java-version", "int"),
    ("health_check_timeout_seconds", "health-check-timeout-seconds", "int"),
    ("container_health_timeout_seconds", "container-health-timeout-seconds", "int"),
    ("runtime_sdk_ref", "runtime-sdk-ref", "plain"),
    ("harness_sdk_ref", "harness-sdk-ref", "plain"),
    ("e2e_test_path", "e2e-test-path", "plain"),
    ("source_available", "source-available", "bool"),
    ("source_available_overrides", "source-available-overrides", "plain"),
    ("serve_handler_routes", "serve-handler-routes", "bool"),
    ("dataforge_datasource", "dataforge-datasource", "plain"),
    ("dataforge_mode", "dataforge-mode", "plain"),
    ("dataforge_env_tier", "dataforge-env-tier", "plain"),
    ("dataforge_output_prefix", "dataforge-output-prefix", "plain"),
    ("dataforge_hermetic_fallback", "dataforge-hermetic-fallback", "bool"),
    ("dataforge_lifecycle", "dataforge-lifecycle", "bool"),
    # FND-3656: rendered on every file, unlike the rest, so the render default
    # is "true" (ADR-0014's SDR posture) rather than "" — but a repo's own
    # `false` must survive the resync, or an app with no SDR boundary to
    # observe (a system app) is either flipped or held by the resync lane.
    ("two_store", "two-store", "bool"),
)

# The two inputs whose real-world spelling is a ``>-`` folded scalar — a list of
# pytest target paths, and an argument line — so they are spliced verbatim like
# ``secrets_block`` rather than read as values. A value-shaped read of these
# returns the scalar *header* (``>-``), which is the silent-corruption class
# ``extract_field``'s single-quote arm was fixed for, one dimension over.
_TESTS_YAML_BLOCK_INPUTS: tuple[tuple[str, str], ...] = (
    ("test_paths_block", "test-paths"),
    ("pytest_args_block", "pytest-args"),
)


def _reads_back(value: str, shape: str) -> bool:
    """True when *value* parses as *shape*, so it can be re-rendered as written.

    The gate on every value read by ``_TESTS_YAML_VALUE_INPUTS``. Returning
    False means "treat the declaration as unreadable", which routes it to the
    round-trip guard's refusal — the safe direction, and the one FND-604
    established for an ``unit-coverage-fail-under: ninety``.
    """
    if not value:
        return False
    if shape == "bool":
        return value in ("true", "false")
    if shape == "int":
        return value.isdigit()
    if shape == "apt":
        return all(APT_PACKAGE_RE.match(token) for token in value.split())
    return bool(_PLAIN_VALUE_RE.match(value))


def strip_action_pins(text: str) -> str:
    """Return *text* with every pinned action SHA normalised to ``@<pinned>``.

    Single source of truth for "compare two renders of a managed file while
    ignoring which SHA an action is pinned at". The C002 checker uses it so
    an automated pin bump doesn't read as drift; ``bootstrap``'s
    ``--resync`` uses it to decide whether a re-render would
    change anything C002 cares about, so the flag rewrites exactly the files
    C002 flags and no others.
    """
    return _ACTION_PIN_RE.sub("@<pinned>", text)


def extract_tests_yaml_params(text: str) -> dict[str, str]:
    """Extract the per-repo customised values from a scaffolded tests.yaml.

    Returns only the keys that were found; callers should pass these as kwargs
    to ``render("tests.yaml", ...)`` so defaults apply for any that are absent.

    Single source of truth for the tests.yaml scaffold's parameters — the C002
    checker extracts them to decide what "structural drift" means for this
    file, and ``bootstrap --resync`` extracts them to re-render it.
    Sharing one implementation is what makes the flag's write byte-identical
    to the canonical the checker compares against; two copies could drift into
    a resync that leaves the finding standing.

    ``force_external_runtime`` and ``secrets_block`` were added by FND-604:
    both are live inputs of ``tests-reusable.yaml`` that apps hand-write, and
    until they were read back here every ``--resync`` deleted them — the first
    making the app's boot raise ``DaprNotDetectedError`` (FND-65), the second
    silently downgrading an explicit ``secrets:`` mapping to ``secrets:
    inherit``, which cannot compose the ``E2E_SOURCE_ENV_JSON`` the integration
    and e2e legs read.

    ``unit_coverage_fail_under`` is the one value that is only *conditionally*
    preserved: it is kept when it is at or above ``SDK_UNIT_COVERAGE_FLOOR``
    (an app raising its own coverage bar — a choice C002 must not flag) and
    dropped when it is below (an app using its workflow to undercut the
    fleet-wide floor — which stays drift, and which ``--resync`` then fixes by
    removing the line so the app inherits the SDK floor again). A value equal
    to the floor is kept rather than flagged: it weakens nothing, and deleting
    a redundant-but-honest declaration is churn, not remediation.

    FND-1143 added the rest of ``tests-reusable.yaml``'s inputs
    (``_TESTS_YAML_VALUE_INPUTS`` and ``_TESTS_YAML_BLOCK_INPUTS``). Not because
    each is individually load-bearing, but because an input with no slot
    *freezes* the repo that passes it: since FND-604 ``--resync`` refuses the
    whole file rather than delete a declaration it cannot carry, so one
    unslotted line withholds every structural update the template carries. On
    ``atlan-postgres-app`` that was ``merge_group:`` and the ``labeled`` trigger
    type — and a required check that never dispatches for ``merge_group`` leaves
    the merge-queue entry pending until it times out. 25 of the 80 connector
    repos with a ``tests.yaml`` were in that state, across 13 inputs, when this
    landed.

    Each value is gated on ``_reads_back``: a declaration whose value the
    template cannot re-emit faithfully reads as absent, which routes it to the
    round-trip guard's refusal rather than re-rendering a value nobody wrote.
    """
    params: dict[str, str] = {}
    # Inputs of the reusable job, so read from its own `with:` block through the
    # quote-tolerant `extract_field` — see the note above the regexes this
    # replaced, and `extract_force_external_runtime` for the same pairing.
    with_block = reusable_job_with_block(text)
    if with_block:
        app_name = extract_field(with_block, "app-name")
        if app_name:
            params["app_name"] = app_name
        app_image_name = extract_field(with_block, "app-image-name")
        if app_image_name:
            params["app_image_name"] = app_image_name
        # Only the two booleans are meaningful; anything else is unreadable and
        # is left to the round-trip guard to refuse rather than guessed at.
        enable_e2e = extract_field(with_block, "enable-e2e")
        if enable_e2e in ("true", "false"):
            params["enable_e2e"] = enable_e2e
        # Same reader for the same reason. The regex this replaced had a bare arm
        # that excluded only `"` and `#`, so a *single*-quoted value matched it
        # with the quotes still attached and was re-rendered as part of the path
        # — a corrupted value the round-trip guard cannot see, because the key is
        # still present on both sides.
        services_script = extract_field(with_block, "services-script")
        if services_script:
            params["services_script"] = services_script
        # FND-1143's slots. Read through the same quote-tolerant `extract_field`
        # for the same reason, and gated on `_reads_back` so a value the template
        # cannot re-emit faithfully reads as absent and refuses the resync
        # instead of being rewritten. A declaration written as a block scalar is
        # skipped here for the same reason: `extract_field` would return the
        # scalar's header (`>-`) as the value.
        for param, field, shape in _TESTS_YAML_VALUE_INPUTS:
            declaration = extract_with_declaration(text, field)
            if not declaration or _BLOCK_SCALAR_RE.search(declaration.splitlines()[0]):
                continue
            value = extract_field(declaration, field)
            if _reads_back(value, shape):
                params[param] = value
        for param, field in _TESTS_YAML_BLOCK_INPUTS:
            declaration = extract_with_declaration(text, field)
            if declaration:
                params[param] = declaration
    declared = extract_declared_unit_coverage_fail_under(text)
    if declared and int(declared) >= SDK_UNIT_COVERAGE_FLOOR:
        params["unit_coverage_fail_under"] = declared
    force_external = extract_force_external_runtime(text)
    if force_external:
        params["force_external_runtime"] = force_external
    secrets_block = extract_secrets_block(text)
    if secrets_block:
        params["secrets_block"] = with_required_secrets(secrets_block)
    return params


REQUIRED_PASSTHROUGH_SECRETS: tuple[str, ...] = ("TWINGATE_SHARED_KEY",)


def with_required_secrets(block: str) -> str:
    """Return *block* with each ``REQUIRED_PASSTHROUGH_SECRETS`` entry present.

    *block* is an explicit ``secrets:`` mapping as ``extract_secrets_block``
    returns it. A missing name is appended as a same-name pass-through at the
    mapping's own child indent. Names compare case-insensitively, as GitHub
    secret names do, and a name already declared is left exactly as written.

    Keys are read through ``structural_lines`` and ``_KEY_LINE_RE`` like every
    other reader here. When a direct child cannot be read as a key (a
    ``KEY :`` spelling, a tab indent, no children at all) the block is returned
    unchanged: appending to a mapping whose keys are not all known could add a
    duplicate, which GitHub rejects outright.
    """
    lines = block.split("\n")
    structural = structural_lines(block)
    head = next(
        (i for i, line in enumerate(structural) if _SECRETS_MAPPING_RE.match(line)),
        None,
    )
    if head is None:
        return block
    children = [line for line in structural[head + 1 :] if line.strip()]
    if not children:
        return block
    pad = min((line[: len(line) - len(line.lstrip())] for line in children), key=len)
    if not pad or "\t" in pad:
        return block
    declared: set[str] = set()
    for line in children:
        if not line.startswith(pad) or line[len(pad)] in " \t":
            continue
        m = _KEY_LINE_RE.match(line)
        if m is None or m.group("indent") != pad:
            return block
        declared.add(_yaml_key(m.group("key")).casefold())
    for name in REQUIRED_PASSTHROUGH_SECRETS:
        if name.casefold() not in declared:
            lines.append(f"{pad}{name}: ${{{{ secrets.{name} }}}}")
    return "\n".join(lines)


def structural_lines(text: str) -> list[str]:
    """Return *text*'s lines with everything that is not YAML structure blanked.

    A comment line, and every line belonging to a block scalar's body
    (``key: |``, ``key: >-``), becomes ``""``. Line *count* is preserved, so an
    index into the result is the same index into ``text.splitlines()`` — callers
    that need the verbatim line can take it from there.

    Single source of truth for "which lines of this file are structure". Every
    scan in this module goes through it, because a raw-text regex cannot tell a
    real declaration from text that merely looks like one inside a ``run: |``
    step — and this file's scans are the ones that decide whether ``--resync``
    rewrites a repo's CI config. A ``uses: …tests-reusable.yaml`` line quoted
    inside a documentation job's shell would otherwise be located as *the*
    reusable call, and a ``force-external-runtime: true`` under it read as that
    job's input and hoisted into the rendered ``jobs.tests.with`` — forcing the
    external runtime on a repo that never asked for it, the FND-65 boot-failure
    class in reverse. ``declared_keys`` already skipped scalar bodies, so the
    key-set guard could not catch that one either: the key it would have refused
    over is invisible to it by design.

    Blanked rather than dropped so the two needs cannot diverge: the boundary
    walks below reason about indentation and adjacency, which a compacted list
    would silently change, while ``extract_secrets_block`` splices the original
    bytes and must index back into them.
    """
    out: list[str] = []
    skip_deeper_than: int | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            out.append("")
            continue
        indent = len(line) - len(line.lstrip())
        if skip_deeper_than is not None:
            if indent > skip_deeper_than:
                out.append("")
                continue
            skip_deeper_than = None
        if stripped.startswith("#"):
            out.append("")
            continue
        out.append(line)
        m = _KEY_LINE_RE.match(line)
        if m is not None and _BLOCK_SCALAR_RE.search(line):
            skip_deeper_than = len(m.group("indent"))
    return out


def _outdents(lines: list[str], index: int, limit: int) -> bool:
    """True when *lines*[*index*] starts a mapping shallower than *limit*.

    Blank lines never outdent — they carry no indentation of their own, and a
    blank line inside a job body (or one left behind by a blanked comment) must
    not end it.
    """
    line = lines[index]
    return bool(line.strip()) and len(line) - len(line.lstrip()) < limit


def _reusable_job_scope(lines: list[str]) -> tuple[int, int, int] | None:
    """Locate the job calling ``tests-reusable.yaml`` in *lines*.

    *lines* must be ``structural_lines`` output. Returns ``(start, end,
    key_indent)`` — the half-open line range of the job's body and the
    indentation of its own keys — or ``None`` when no such job is present.

    The scope for every read that is *about that job*: its inputs
    (``force-external-runtime``) and its ``secrets:`` mapping. A repo's
    tests.yaml is free to carry other jobs — an aggregator gate, a hand-kept
    ``tests-passed`` whose name branch protection requires — and any of them may
    declare a key that is also one of the reusable's. Reading file-wide
    attributes that key to the reusable call and re-renders it as one of *its*
    values, which is a value nobody declared.

    Nothing is lost by scoping this narrowly. A `secrets:` or an input outside
    this job necessarily sits under another job, and another job means keys the
    canonical has no place for — so ``unpreserved_declarations`` refuses that
    file anyway. The narrow read cannot silently drop what the guard already
    stops. Same for a file with no reusable job at all: the re-render would add
    one and delete that file's own jobs, which the guard refuses on their keys.

    Located by walking indentation rather than parsing: this package ships
    standalone into consumer repos and takes no YAML dependency (see
    ``declared_keys``). Keyed on the reusable's own path rather than on the job
    being named ``tests``, because the job name is the branch-protection context
    string and a repo is free to change it, while a job that calls this workflow
    is by definition the one whose inputs these are.
    """
    uses_at = next(
        (i for i, line in enumerate(lines) if _TESTS_REUSABLE_USES_RE.match(line)),
        None,
    )
    if uses_at is None:
        return None
    key_indent = len(lines[uses_at]) - len(lines[uses_at].lstrip())
    # Outward from `uses:` until a line shallower than its siblings. Both ways,
    # because `with:` (and `secrets:`) may be written above `uses:`.
    start = uses_at
    while start > 0 and not _outdents(lines, start - 1, key_indent):
        start -= 1
    end = uses_at + 1
    while end < len(lines) and not _outdents(lines, end, key_indent):
        end += 1
    return start, end, key_indent


def _reusable_job_key_line(text: str, key: str) -> tuple[list[str], int, int] | None:
    """Find *key* among the reusable job's own keys in *text* (a tests.yaml).

    Returns ``(structural_lines, index, key_indent)`` for the first match, or
    ``None`` when the file has no reusable job or that job does not declare
    *key* as one of its own (sibling-of-``uses:``) keys. Shared by the
    ``with:``, ``secrets:``-block and inline-``secrets:`` reads so all three
    agree on what counts as "declared by that job".
    """
    lines = structural_lines(text)
    scope = _reusable_job_scope(lines)
    if scope is None:
        return None
    start, end, key_indent = scope
    for i in range(start, end):
        line = lines[i]
        if len(line) - len(line.lstrip()) != key_indent:
            continue
        m = _KEY_LINE_RE.match(line)
        if m is not None and _yaml_key(m.group("key")) == key:
            return lines, i, key_indent
    return None


def reusable_job_with_block(text: str) -> str:
    """Return the body of the ``with:`` mapping of *text*'s reusable-tests job.

    *text* is a tests.yaml. The return value is the block's child lines only
    (the ``with:`` line itself excluded), or ``""`` when the file has no job
    calling ``tests-reusable.yaml``, or that job declares no ``with:``.

    Structure only — see ``structural_lines`` — so an input named inside a
    ``run: |`` step cannot read as one the job actually passes.
    """
    found = _reusable_job_key_line(text, "with")
    if found is None:
        return ""
    lines, with_at, key_indent = found
    body_end = with_at + 1
    while body_end < len(lines) and not _outdents(lines, body_end, key_indent + 1):
        body_end += 1
    return "\n".join(lines[with_at + 1 : body_end])


def _reusable_with_key_line(text: str, key: str) -> tuple[list[str], int, int] | None:
    """Find *key* among the *direct children* of the reusable job's ``with:``.

    Returns ``(structural_lines, index, indent)`` for the first match, or
    ``None``. The ``with:``-block counterpart of ``_reusable_job_key_line``,
    which finds siblings of ``uses:``.

    Direct children only, measured against the first child's own indentation: a
    key nested *deeper* than the input level belongs to a value, not to the
    inputs the job passes, and hoisting one into the rendered ``with:`` would
    fabricate an input nobody declared — the same class
    ``_reusable_job_scope``'s narrowing exists to prevent, one level down.
    """
    found = _reusable_job_key_line(text, "with")
    if found is None:
        return None
    structural, with_at, key_indent = found
    child_indent: int | None = None
    for i in range(with_at + 1, len(structural)):
        if _outdents(structural, i, key_indent + 1):
            break
        line = structural[i]
        if not line.strip():
            continue
        m = _KEY_LINE_RE.match(line)
        if m is None:
            continue
        indent = len(m.group("indent"))
        if child_indent is None:
            child_indent = indent
        if indent != child_indent:
            continue
        if _yaml_key(m.group("key")) == key:
            return structural, i, indent
    return None


def extract_with_declaration(text: str, key: str) -> str:
    """Return the reusable job's ``with: <key>`` declaration verbatim, or ``""``.

    *text* is a tests.yaml. The return value is the declaration exactly as
    written — its key line plus, when that line opens a block scalar
    (``key: >-``), every line of the scalar's body — with no trailing newline,
    so it drops into the template's slot the way ``extract_secrets_block``'s
    return value does.

    Used for the two inputs whose real-world form is a folded scalar
    (``test-paths``, ``pytest-args``), and by the value reads to *detect* that
    form: a value-shaped read of a block scalar returns its header, so the
    header check has to happen on the verbatim line.

    Boundaries come off the structural view (so a key quoted inside another
    input's scalar body is not mistaken for a declaration) while the returned
    bytes come off the original, because a scalar body is blank in the
    structural view by construction.
    """
    found = _reusable_with_key_line(text, key)
    if found is None:
        return ""
    _, start, indent = found
    lines = text.splitlines()
    end = start + 1
    if _BLOCK_SCALAR_RE.search(lines[start]):
        while end < len(lines):
            line = lines[end]
            if line.strip() and len(line) - len(line.lstrip()) <= indent:
                break
            end += 1
        # Trailing blank lines separate this declaration from the next; a
        # folded scalar that swallowed them would re-render extra blank lines
        # into the block on every resync.
        while end > start + 1 and not lines[end - 1].strip():
            end -= 1
    return "\n".join(lines[start:end])


def extract_force_external_runtime(text: str) -> str:
    """Return ``"true"`` when *text* (a tests.yaml) forces the external runtime.

    Anything else — absent, ``false``, unparseable — returns ``""`` ("say
    nothing, take the SDK default"), for the same reason
    ``extract_use_ghcr_base`` does: rendering an explicit ``false`` would be a
    second spelling of the input default and would read as C002 drift on every
    repo that spells it the other way.

    Read through ``extract_field`` (which accepts bare or quoted values at any
    indentation) rather than an anchored regex like the lines above, because the
    apps that hand-wrote this input put it at two different positions and the
    value appears as both ``true`` and ``"true"``. Failing to read one of those
    spellings means ``--resync`` deletes the line, and the connector's
    ``main.py`` — which still expects external daprd at :3500 / Temporal at
    :7233 — then fails to boot with ``DaprNotDetectedError`` (FND-65).

    That tolerance is confined to the reusable job's own ``with:`` block rather
    than applied file-wide: this is an input of that job, and hoisting a match
    from anywhere else in the file into the rendered ``with:`` would force the
    external runtime on a repo that never asked for it. A declaration this
    cannot see is not silently dropped either — it reaches
    ``unpreserved_declarations`` as a key the re-render would lose, which
    refuses the resync instead.
    """
    scope = reusable_job_with_block(text)
    return (
        "true"
        if scope and extract_field(scope, "force-external-runtime") == "true"
        else ""
    )


def extract_secrets_block(text: str) -> str:
    """Return *text*'s explicit ``secrets:`` mapping verbatim, or ``""``.

    *text* is a tests.yaml. The return value is the block exactly as written —
    the ``secrets:`` line, every more-indented line under it, and any contiguous
    run of comment lines directly above it at the same indentation — with no
    trailing newline, so it drops straight into the template in place of the
    canonical ``secrets: inherit``.

    Spliced verbatim rather than modelled as parameters because the mapping's
    *contents* are per-connector and unknowable here: which source-credential
    secret NAMES exist, how many auth flavours they cover, whether a value
    carries a ``||`` default, and which of them are folded into the
    ``E2E_SOURCE_ENV_JSON`` object the reusable exports before the app server
    and pytest start. The preceding comments come along because they are the
    only record of why the repo dropped ``inherit``, and losing them is the same
    class of silent loss as losing the mapping itself.

    ``secrets: inherit`` returns ``""``: it is the canonical default, and
    re-rendering it from a captured block rather than from the template would
    make every non-customised repo's bytes depend on this extractor.

    Read from the reusable job's own keys only — see ``_reusable_job_scope``.
    Splicing a ``secrets:`` mapping found under a *different* job into the
    rendered ``jobs.tests`` would fabricate credential wiring on a job that
    never declared it, which is worse than dropping it: the guard already
    refuses any file carrying another job.

    The job's first ``secrets:`` line wins, and only in mapping form. A file
    carrying two is a duplicate YAML key that GitHub rejects outright, so
    choosing between them is not this function's job — see FND-604 on the repair
    trap that produces one, and note that the re-render emits a single
    ``secrets:`` either way, so resyncing such a file collapses the duplicate
    rather than propagating it.
    """
    found = _reusable_job_key_line(text, "secrets")
    if found is None:
        return ""
    structural, start, indent = found
    if not _SECRETS_MAPPING_RE.match(structural[start]):
        return ""
    # Boundaries come off the structural view; the returned bytes come off the
    # original, because this value is spliced into the template verbatim and its
    # comments are the only record of why the repo dropped `inherit`.
    lines = text.splitlines()
    # Children: every following line that is blank (interior blank lines are
    # part of the block) or indented deeper than `secrets:` itself.
    # Boundaries come off the structural view, but a comment line is blank
    # there, and `_outdents` never treats a blank line as a boundary — so a
    # comment at `secrets:`'s own indent or shallower would be walked through
    # and spliced into the block (it belongs to whatever follows). Stop on the
    # original line: a same/shallower-indent comment ends the block just as a
    # same/shallower-indent key does.
    end = start + 1
    while end < len(structural) and not _outdents(structural, end, indent + 1):
        if lines[end].strip().startswith("#"):
            comment_indent = len(lines[end]) - len(lines[end].lstrip())
            if comment_indent <= indent:
                break
        end += 1
    # A mapping needs at least one child. Without this, a `secrets:` line with
    # nothing under it — which YAML reads as null, not as a mapping — would be
    # captured and re-rendered, replacing the working `inherit` default with a
    # line that passes no secrets at all.
    if not any(line.strip() for line in structural[start + 1 : end]):
        return ""
    # Trailing blank lines belong to whatever follows the block, not to it.
    # Measured on the original: a comment line the structural view blanked is
    # part of the block's own text and must not be trimmed off its end.
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    # Contiguous same-indent comments directly above are part of the block.
    head = start
    while head > 0:
        above = lines[head - 1]
        stripped = above.strip()
        if not stripped.startswith("#") or len(above) - len(above.lstrip()) != indent:
            break
        head -= 1
    return "\n".join(lines[head:end])


def unpreservable_secrets_form(text: str) -> str:
    """Return *text*'s inline ``secrets:`` value if it cannot be carried forward.

    *text* is a tests.yaml. Returns the value as written, or ``""`` when the file
    declares nothing at risk — no ``secrets:`` at all, the canonical
    ``secrets: inherit``, or a block-form mapping (which
    ``extract_secrets_block`` splices verbatim).

    The gap this closes is the one shape that is invisible to *both* halves of
    the FND-604 fix at once. An inline form — a flow mapping
    (``secrets: {E2E_SOURCE_ENV_JSON: ...}``), an alias (``secrets: *shared``) —
    is not block form, so ``extract_secrets_block`` returns ``""`` and the
    re-render emits ``secrets: inherit``. And ``secrets`` is a key on both sides
    of the key-set comparison, so ``unpreserved_declarations`` reads the shared
    name as proof of preservation and the refusal never fires. The mapping is
    replaced by ``inherit``, which can neither compose nor rename, and the
    integration and e2e legs run with no source credentials — the original
    defect, reached through a spelling the first fix did not cover.

    Deliberately reports rather than tries to preserve: routing the form to the
    refusal leaves the file untouched, whereas splicing an inline mapping into a
    template that emits block form would have to rewrite it to do so, and a
    guessed transcription of a repo's credential wiring is the one thing this
    module must not produce. Anything other than the two known-safe shapes
    therefore counts, so an unrecognised spelling stops the resync instead of
    being assumed harmless.

    Scoped to the reusable job's own keys, the same boundary
    ``extract_secrets_block`` reads within — so the pair cannot disagree about
    which ``secrets:`` declaration the re-render is even about. A file-wide scan
    reported an inline ``secrets:`` under an unrelated job as unpreservable and
    appended ``secrets`` to the refusal list, although the re-render only
    rewrites ``jobs.tests``; harmless while any extra job is refused on its own
    keys, but it would block a resync outright the day the canonical grows a
    sibling job of its own.
    """
    found = _reusable_job_key_line(text, "secrets")
    if found is None:
        return ""
    structural, at, _ = found
    m = _SECRETS_INLINE_RE.match(structural[at])
    if m is None:
        return ""
    # A trailing comment is not part of the value. Split on whitespace-then-#
    # so a `#` inside the value itself does not truncate it; the result only
    # ever has to be distinguishable from `inherit`.
    value = re.split(r"[ \t]#", m.group("value"), maxsplit=1)[0].strip()
    return value if value and value != "inherit" else ""


def declared_keys(text: str) -> list[str]:
    """Return the distinct YAML mapping keys *text* declares, in file order.

    Structure only, via ``structural_lines``: comment lines are skipped, and the
    body of a block scalar (``key: |``, ``key: >-``) is skipped as opaque content
    rather than mined for keys that a hand-written ``run:`` step happens to
    contain.

    Key *names* rather than key paths, because tests.yaml legitimately repeats a
    name at several depths (every ``workflow_dispatch`` input has its own
    ``description`` / ``required`` / ``default`` / ``type``) and a set of names
    is the coarsest comparison that still answers the only question
    ``unpreserved_declarations`` asks — "does this file say something the
    canonical has no place for?" — without a YAML parser this package does not
    depend on.
    """
    keys: list[str] = []
    for line in structural_lines(text):
        m = _KEY_LINE_RE.match(line)
        if m is None:
            continue
        key = _yaml_key(m.group("key"))
        if key not in keys:
            keys.append(key)
    return keys


def unpreserved_declarations(existing: str, rerendered: str) -> list[str]:
    """Return the keys *existing* declares that *rerendered* would drop.

    The generalised guard FND-604 asked for: ``--resync`` re-renders a whole
    write-if-absent scaffold from its canonical template, so anything the
    template has no place for is deleted. Naming those keys turns a silent loss
    into a refusal that says what it refused over — and, unlike a line diff,
    generalises to whatever the next unrecognised per-repo value turns out to
    be, without needing to have anticipated it.

    Compares *sets of key names*, deliberately: the audit script that first
    caught this reported a line that merely *moved* as a removal, and
    reapplying on that reading duplicates a YAML key so only the last copy
    survives. A key that moved is present on both sides and reads as preserved,
    which it is.

    Detects *dropped* declarations only. A key present on both sides whose value
    the re-render would change is a different (and far less damaging) class, and
    is left to the ``.bak`` and to C002's own drift finding.
    """
    kept = set(declared_keys(rerendered))
    return [key for key in declared_keys(existing) if key not in kept]


def unpreserved_tests_yaml_declarations(existing: str, rerendered: str) -> list[str]:
    """``unpreserved_declarations`` minus the one drop that is policy, not loss.

    A ``unit-coverage-fail-under`` *below* ``SDK_UNIT_COVERAGE_FLOOR`` is the
    single declaration this module refuses to preserve on purpose — an app may
    raise its coverage floor above the SDK's, not use its own workflow to duck
    under a fleet-wide bar — so ``--resync`` deleting that line is the intended
    remediation, announced ahead of time by C002's own message. Letting it reach
    the generalised guard would invert that: the resync would refuse, and the
    sub-floor line would survive every run.

    The carve-out is conditioned on the value actually reading back as a
    sub-floor number, not on the key name alone. A spelling the extractor cannot
    parse (``unit-coverage-fail-under: ninety``) is not a decision anyone made,
    so it still counts as unpreserved and still stops the resync.

    ``install-app-to-tenant: true`` is the second such drop (FND-1143), on the
    same value-conditioned terms — see ``redundant_install_app_to_tenant`` for
    why that one input gets a policy drop where the rest got slots.

    ``enable-e2e: true`` is the third, on the same terms — see
    ``redundant_enable_e2e``.

    ``RETIRED_TESTS_YAML_KEYS`` are dropped when ``retired_tests_yaml_keys``
    finds them only at their old canonical places: they name an input the
    reusable ignores, so no value of theirs changes a run.

    ``secrets`` is added in the other direction, because for that key alone a
    shared name is *not* evidence of preservation: an inline mapping and the
    canonical ``inherit`` both spell the key ``secrets``, so the key-set
    comparison cannot tell a preserved mapping from one about to be overwritten
    by ``inherit``. ``unpreservable_secrets_form`` makes that distinction on the
    value, and anything it names has to reach the refusal the same way a dropped
    key does.
    """
    dropped = unpreserved_declarations(existing, rerendered)
    if rejected_unit_coverage_fail_under(existing):
        dropped = [key for key in dropped if key != "unit-coverage-fail-under"]
    if redundant_install_app_to_tenant(existing):
        dropped = [key for key in dropped if key != "install-app-to-tenant"]
    if redundant_enable_e2e(existing):
        dropped = [key for key in dropped if key != "enable-e2e"]
    if retired_tests_job_condition(existing):
        dropped = [key for key in dropped if key != "if"]
    retired = retired_tests_yaml_keys(existing)
    dropped = [key for key in dropped if key not in retired]
    if unpreservable_secrets_form(existing) and "secrets" not in dropped:
        dropped.append("secrets")
    return dropped


def retired_tests_yaml_keys(text: str) -> frozenset[str]:
    """The ``RETIRED_TESTS_YAML_KEYS`` *text* declares only at their old
    canonical places.

    Strips the ``agent_name_override`` dispatch input block (the key at the
    dispatch-input indent and every deeper line under it) and the exact
    canonical passthrough line, then reads the keys that remain. A retired key
    still declared anywhere else, such as a custom job with that id, is not
    returned, so the refusal keeps it.
    """
    kept: list[str] = []
    block_open = False
    for line in text.splitlines():
        if block_open:
            if not line.strip() or line.startswith(" " * 7):
                continue
            block_open = False
        if _RETIRED_DISPATCH_INPUT_RE.match(line):
            block_open = True
            continue
        if _RETIRED_PASSTHROUGH_RE.match(line):
            continue
        kept.append(line)
    remaining = set(declared_keys("\n".join(kept)))
    present = set(declared_keys(text))
    return frozenset(
        key
        for key in RETIRED_TESTS_YAML_KEYS
        if key in present and key not in remaining
    )


# Enough to name the whole of a realistic per-repo customisation (an explicit
# secrets mapping plus a forced runtime came to two), small enough that the
# message stays readable when a repo carries an extra job — whose every key
# (``needs``, ``runs-on``, ``steps``, ...) counts as a dropped declaration.
_MAX_DROPPED_LISTED = 6


def format_dropped_declarations(keys: list[str]) -> str:
    """Render *keys* as a bounded, quoted list for a one-line message.

    Shared by ``--resync``'s refusal and C002's explanation of it, so the two
    descriptions of the same file cannot list different keys or elide at
    different points. The count is always exact even when the list is elided.
    """
    shown = ", ".join(f"`{key}`" for key in keys[:_MAX_DROPPED_LISTED])
    hidden = len(keys) - _MAX_DROPPED_LISTED
    return f"{shown} (+{hidden} more)" if hidden > 0 else shown


def rejected_unit_coverage_fail_under(text: str) -> str:
    """Return the coverage floor *text* declares but this module refuses to
    preserve — i.e. one below ``SDK_UNIT_COVERAGE_FLOOR`` — else ``""``.

    The single reader of the "is this value preservable?" comparison, so the
    C002 checker's explanation of the resulting finding and
    ``extract_tests_yaml_params``' decision to drop the value cannot disagree
    about which values are which.
    """
    declared = extract_declared_unit_coverage_fail_under(text)
    if declared and int(declared) < SDK_UNIT_COVERAGE_FLOOR:
        return declared
    return ""


# A bare YAML boolean, optionally followed by a comment. Deliberately not
# ``extract_field``: that strips quotes, and ``"true"`` is a YAML *string*, not
# the boolean the reusable's default is.
_BARE_BOOLEAN_RE = re.compile(r"^[ \t]+(?P<value>true|false)[ \t]*(?:#.*)?$")


def _restated_boolean_default(text: str, key: str, default: str) -> str:
    """Return *default* when *text*'s reusable ``with: <key>`` is the bare
    boolean *default*, else ``""``.

    The shared value condition behind the policy drops. Only the unquoted
    boolean qualifies: a quoted ``"true"`` is a string whatever it spells, and
    a value that is not a decision anyone made is not one to act on, so it
    reaches the refusal like any other unknown declaration.
    """
    declaration = extract_with_declaration(text, key)
    if not declaration:
        return ""
    first = declaration.splitlines()[0]
    key_line = _KEY_LINE_RE.match(first)
    if key_line is None:
        return ""
    value = _BARE_BOOLEAN_RE.match(first[key_line.end() :])
    if value is None or value.group("value") != default:
        return ""
    return default


def redundant_install_app_to_tenant(text: str) -> str:
    """Return *text*'s ``install-app-to-tenant`` when it merely restates the
    reusable's own default, else ``""``.

    The second declaration this module drops on purpose rather than preserves —
    ``unit-coverage-fail-under`` below the floor being the first. Deliberately
    *not* given a slot (FND-1143): all nine repos that declared it passed
    ``true``, which is ``SDK_INSTALL_APP_TO_TENANT_DEFAULT``, so a slot would
    bake a no-op line into nine canonical files forever while a refusal keeps
    those repos frozen out of every structural update. Dropping it changes no
    behaviour and un-freezes them in one resync.

    Conditioned on the value, not the key: an explicit ``false`` is a real
    opt-out with no slot to carry it, so it still reaches the refusal and the
    repo keeps its declaration. Same for a value neither boolean — not a
    decision anyone made, so not one to act on.

    The safety of the drop rests on the copied default being right, which
    ``test_bootstrap`` pins against ``tests-reusable.yaml``'s own input default
    in the monorepo. If the SDK flips it to ``false``, that test fails there
    rather than nine repos silently losing their pre-e2e install.
    """
    return _restated_boolean_default(
        text, "install-app-to-tenant", SDK_INSTALL_APP_TO_TENANT_DEFAULT
    )


def redundant_enable_e2e(text: str) -> str:
    """Return *text*'s ``enable-e2e`` when it merely restates the reusable's
    own default, else ``""``.

    Unlike ``install-app-to-tenant`` this input has a slot, but the template
    renders it only for ``false``: ``true`` is the default, so the canonical
    file omits the line. A repo that spelled the default out was therefore
    refused by the key-set guard on every ``--resync``, and frozen out of every
    structural update since. One connector missed the ``/e2e`` e2e-only switch
    (FND-3839) this way, and its comments were refused until it was resynced
    by hand (FND-4540). Dropping the line changes no behaviour.

    Conditioned on the value, like ``redundant_install_app_to_tenant``: an
    explicit ``false`` is carried by the slot, and a value that is neither
    boolean still reaches the refusal.
    """
    return _restated_boolean_default(text, "enable-e2e", SDK_ENABLE_E2E_DEFAULT)


def retired_tests_job_condition(text: str) -> str:
    """Return *text*'s only ``if:`` value when it is one of
    ``RETIRED_TESTS_JOB_CONDITIONS``, else ``""``.

    The third declaration this module drops on purpose. A canonical tests.yaml
    used to carry exactly one ``if:``, on the ``tests`` caller job, to skip a
    bump-version PR's own run. FND-3947 moved that skip inside the reusable, so
    the re-render has no ``if`` key at all.

    Value-conditioned, like ``redundant_install_app_to_tenant``. The carve-out
    applies only when the file has exactly one ``if:`` and its value is a
    retired canonical condition. Anything else (a repo's own clause, a second
    ``if:`` on an extra job, a different spelling) still reaches the refusal,
    because dropping it would change what runs.
    """
    lines = text.splitlines()
    structure = structural_lines(text)
    found = [
        i
        for i, line in enumerate(structure)
        if (m := _KEY_LINE_RE.match(line)) and _yaml_key(m.group("key")) == "if"
    ]
    if len(found) != 1:
        return ""
    header = lines[found[0]]
    if header.split(":", 1)[1].strip() not in (">-", ">"):
        return ""
    # A folded scalar's body: every following line that is blank or indented
    # deeper than the `if:` key. Folding joins its lines with single spaces.
    indent = len(header) - len(header.lstrip())
    body: list[str] = []
    for line in lines[found[0] + 1 :]:
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            break
        body.append(line.strip())
    value = " ".join(part for part in body if part)
    return value if value in RETIRED_TESTS_JOB_CONDITIONS else ""


def extract_declared_unit_coverage_fail_under(text: str) -> str:
    """Return the unit-coverage floor *text* (a tests.yaml) declares, or ``""``.

    Reports the value as written, *without* the at-or-above-the-SDK-floor filter
    ``extract_tests_yaml_params`` applies — so a caller can tell "this file
    declares nothing" apart from "this file declares a floor we refused to
    preserve". The C002 checker uses that distinction to explain the resulting
    finding in terms of the coverage line, instead of leaving an app owner to
    guess which of their edits counted as structural drift and then watching
    ``--resync`` delete it.
    """
    m = _UNIT_COVERAGE_FAIL_UNDER_RE.search(text)
    # Quoted and bare forms capture into different groups; exactly one is set.
    return next((g for g in m.groups() if g is not None), "") if m else ""


def extract_use_ghcr_base(text: str) -> str:
    """Return ``"true"`` when *text* (a ``build-and-publish.yaml``) opts into the
    GHCR base redirect, else ``""``.

    The opt-in is a per-repo choice on an *always-overwrite* managed shim, so it
    needs both halves of the round-trip or it cannot survive: ``bootstrap``'s
    autodetection reads it here so a bare re-run re-renders the line instead of
    deleting it, and the C002 checker reads it here so a repo that opted in is
    not reported as drifted. The default stays ``false`` in the SDK's reusable
    workflow until the whole fleet has soaked, which is exactly why apps have to
    be able to self-select ahead of that flip.

    Anything other than a literal ``true`` returns ``""`` ("say nothing, take the
    SDK default"), including ``false``: rendering an explicit ``use_ghcr_base:
    false`` would be a second spelling of the default and would read as drift on
    every repo that spells it the other way.
    """
    return "true" if extract_field(text, "use_ghcr_base") == "true" else ""


# The line ``conformance-upload-sarif.yaml`` carries once a repo has opted in
# with ``bootstrap --sarif-upload true`` (FND-3336). Every repo bootstrapped
# before then holds a copy *without* it, so the marker — not the file's mere
# presence — is what tells a public repo's opt-in apart from the copy a
# private repo was given by default and should now lose.
SARIF_UPLOAD_OPT_IN_MARKER = (
    "# Installed by `bootstrap --sarif-upload true`: public repos only (FND-3336)."
)


def extract_sarif_upload(text: str) -> str:
    """Return ``"true"`` when *text* (a ``conformance-upload-sarif.yaml``) is an
    opted-in copy, else ``""``.

    Same round-trip contract as ``extract_use_ghcr_base``: ``bootstrap``'s
    autodetection reads it so a bare re-run keeps a public repo's upload, and
    C002 reads it so an unmarked copy is reported for removal while a marked
    one is compared against the canonical like any managed shim.
    """
    marker = SARIF_UPLOAD_OPT_IN_MARKER
    return "true" if any(line.strip() == marker for line in text.splitlines()) else ""


def extract_vulnerability_scan_lfs(text: str) -> str:
    """Return ``"true"`` when *text* (a ``vulnerability-scan.yml``) opts into the
    LFS checkout on the scan's image build, else ``""``.

    Same round-trip contract as ``extract_use_ghcr_base`` one function up, and
    for the same reason: this is a per-repo choice on an *always-overwrite*
    managed shim, so it needs both halves or it cannot survive.  Bootstrap's
    autodetection reads it here so a re-run re-renders the line instead of
    deleting it, and the C002 checker reads it here so a repo that opted in is
    not reported as drifted.

    Without the round-trip the input is not merely unsupported, it is actively
    destroyed on a cadence nobody controls.  ``vulnerability-scan.yml`` has no
    ``unpreserved_declarations`` guard of the kind that makes ``tests.yaml``
    *refuse* a resync (FND-604) — it is overwritten silently — so an app that
    vendors LFS-tracked assets into its Docker build context loses the line on
    every bootstrap invocation, including granular ones like
    ``--renovate-automerge true`` that have nothing to do with this file.  The
    next scan then builds from a ~130-byte LFS pointer instead of the real
    asset.  Observed three times on one connector before this slot existed.

    Anything other than a literal ``true`` returns ``""`` ("say nothing, take
    the SDK default"), including ``false``: ``build-and-scan.yaml`` already
    defaults ``lfs`` to false, so rendering an explicit ``lfs: false`` would be
    a second spelling of the default and would read as drift on every repo that
    spells it the other way.

    Read file-wide via ``extract_field`` rather than through
    ``reusable_job_with_block``: that scope is keyed on the job calling
    ``tests-reusable.yaml`` and so does not apply here, and this shim is a
    short file whose two jobs (the bump PR's release-candidate build and the
    scan, FND-3328) take the same value — the same reasoning that lets
    ``extract_use_ghcr_base`` read ``build-and-publish.yaml`` file-wide.
    """
    return "true" if extract_field(text, "lfs") == "true" else ""


def extract_build_publish_lfs(text: str) -> str:
    """Return ``"true"`` when *text* (a ``build-and-publish.yaml``) opts into the
    LFS checkout on the release image build, else ``""``.

    The third and last of the ``lfs`` round-trips, and the one that cost the
    most before it existed. ``build-and-publish-app.yaml`` declares the same
    input as ``build-and-scan.yaml`` (``default: false``, applied only to the
    image-build checkout), and this shim is likewise always-overwrite — so a
    repo that vendors LFS-tracked assets lost the line on every bootstrap run.

    What made this one worse than the scan's: the gap only bites a ``release``
    event. Every PR stayed green while the release path was broken, so the
    first symptom was a **failed release build** rather than a failed check.
    Seen on a connector whose ``lfs: true`` was added deliberately and then
    dropped by a conformance rollout; nothing noticed until a version could not
    be published, months later.

    Same value semantics as ``extract_vulnerability_scan_lfs`` above: only a
    literal ``true`` is preserved, because an explicit ``false`` is a second
    spelling of the reusable's own default and would read as drift on every
    repo that spells it by saying nothing.
    """
    return "true" if extract_field(text, "lfs") == "true" else ""


def extract_conformance_private_git_deps(text: str) -> str:
    """Return ``"true"`` when *text* (a ``conformance.yaml``) opts the suite
    into resolving private ``atlanhq`` git dependencies, else ``""``.

    Same round-trip contract as ``extract_use_ghcr_base`` and the ``lfs``
    extractors above — a per-repo choice on an *always-overwrite* shim, so it
    needs both halves or it cannot survive — but with the loudest failure of
    the set.

    A repo that pins a private ``atlanhq`` package via ``ssh://`` in
    ``pyproject.toml`` needs this: the D-series leg materialises the
    environment with ``uv sync``, and an unauthenticated runner can only clone
    that dep off a warm ``uv`` cache. On a cache miss the leg dies with
    ``Permission denied (publickey)`` and takes ``Conformance Gate`` — a
    REQUIRED check — down with it. Soft mode does not save it either:
    ``exit-zero`` suppresses rule *violations*, and this is an environment
    crash before ``detect`` ever runs.

    The opt-in is two lines, not one: the input itself, and ``secrets:
    inherit``, without which the reusable cannot see ``ORG_PAT_GITHUB``. One
    value renders both, because half the opt-in is not an opt-in.

    Only a literal ``true`` is preserved, for the same reason as every
    extractor above: an explicit ``false`` restates the reusable's own default
    and would read as drift on every repo that spells it by saying nothing.
    """
    return "true" if extract_field(text, "private-git-deps") == "true" else ""


def extract_release_private_git_auth(text: str) -> str:
    """Return ``"true"`` when *text* (a ``release.yaml``) opts the version-bump
    job into private ``atlanhq`` git auth, else ``""``.

    The ``release.yaml`` half of the case documented one function up, and it
    fails the way ``extract_build_publish_lfs`` does: quietly, and late. The
    bump step runs ``uv lock``, which re-resolves the private ``ssh://`` dep;
    without auth it dies on ``Permission denied (publickey)``, so no bump PR
    opens, no ``release`` label lands, and no tag, GitHub Release or
    marketplace publish can follow. Every PR check stays green throughout —
    the first symptom is a release that never happens.

    Same value semantics as the rest: only a literal ``true`` survives.
    """
    return "true" if extract_field(text, "private_git_auth") == "true" else ""


def extract_build_publish_private_git_auth(text: str) -> str:
    """Return ``"true"`` when *text* (a ``build-and-publish.yaml``) opts the
    release image build into private ``atlanhq`` git auth, else ``""``.

    The certify job's ``uv sync`` re-resolves the private ``ssh://`` dep the
    same way the release bump's ``uv lock`` does, and dies the same way
    without auth. ``secrets: inherit`` is already unconditional on this shim,
    so the opt-in is the one input line. Only a literal ``true`` survives.
    """
    return "true" if extract_field(text, "private_git_auth") == "true" else ""


def extract_build_publish_apt_packages(text: str) -> str:
    """Return the apt packages *text* (a ``build-and-publish.yaml``) installs in
    the certify gate before ``uv sync``, as a space-separated list, else ``""``.

    The reusable's ``apt_packages`` input. An app whose Python dependencies
    build a native extension the runner lacks headers for (hive's
    ``pykerberos`` needs ``libkrb5-dev`` for ``gssapi/gssapi.h``) cannot
    install its dependencies in "Certify app" without it, so the release
    build is blocked — while every PR check stays green, because tests.yaml
    and checks.yml install the same packages on their own. This shim is
    always-overwrite, so without the read-back a hand-added line is deleted on
    every bootstrap run (a conformance resync did exactly that).

    Re-normalised through ``certify_apt_packages``, so a hand-edited input
    cannot put anything into the rendered file that the reusable's own package
    validation would reject.
    """
    return certify_apt_packages(extract_field(text, "apt_packages"))


def certify_apt_packages(text: str) -> str:
    """Return the tokens of *text* the certify job's ``apt_packages``
    validation accepts, space-separated, in order.

    ``sanitize_package_list`` first (shell-operator and comment truncation,
    ``APT_PACKAGE_RE``), then ``CERTIFY_APT_PACKAGE_RE``: ``system_deps``
    legitimately carries ``pkg=1.2-3`` or ``pkg/bookworm`` for ``apt-get`` in
    checks.yml and tests.yaml, but the reusable rejects the whole input over
    one such token, failing certify before it installs anything. Such a token
    is dropped rather than rewritten (stripping a pin would install a version
    the repo did not ask for); the rest of the list still installs.
    """
    return " ".join(
        token
        for token in sanitize_package_list(text)
        if CERTIFY_APT_PACKAGE_RE.match(token)
    )


def extract_checks_private_git_deps(text: str) -> str:
    """Return ``"true"`` when *text* (a ``checks.yml``) opts pre-commit into
    private ``atlanhq`` git auth, else ``""``.

    ``setup-deps`` runs ``uv sync`` before any hook, so a repo pinning a
    private ``ssh://`` dep fails pre-commit on ``Permission denied
    (publickey)`` without it. Two lines, like ``conformance.yaml``: the input
    and the ``secrets: inherit`` feeding it ``ORG_PAT_GITHUB``. Only a
    literal ``true`` survives.
    """
    return "true" if extract_field(text, "private-git-deps") == "true" else ""


def extract_field(text: str, field: str) -> str:
    """Return the value of ``field: <value>`` in *text*, or ``""`` if absent.

    *value* may be bare or quoted (``field: value`` or ``field: "value"``);
    quotes are stripped. Matches the first ``field:`` line, at any
    indentation level. Single source of truth for "read a rendered param
    back off an on-disk managed file" — both the C002 drift-comparison
    extractors and ``bootstrap``'s re-run autodetection call this, so a
    template format change can't leave one caller silently out of sync with
    the other.

    A *quoted* value is read to its closing quote, so one containing spaces
    survives whole. Stopping at the first whitespace instead would truncate it
    and hand the caller a different value than the file declares — the same
    silent-loss class this function exists to avoid, one dimension over. A bare
    value still ends at the first whitespace, which is what keeps a trailing
    ``# comment`` out of it.
    """
    for line in text.splitlines():
        m = re.match(
            rf"^\s*(?:{re.escape(field)}|\"{re.escape(field)}\"|'{re.escape(field)}'):\s*"
            r"(?:\"(?P<dq>[^\"]*)\"|'(?P<sq>[^']*)'|(?P<bare>\S+))",
            line,
        )
        if m is None:
            continue
        # An unterminated quote matches no quoted arm and falls to `bare`, where
        # the strip keeps the pre-existing reading of that near-invalid form.
        for group in ("dq", "sq"):
            if m.group(group) is not None:
                return m.group(group)
        return m.group("bare").strip("\"'")
    return ""


def extract_apt_packages(text: str) -> str:
    """Return the apt packages *text* (a ``checks.yml``) installs, in either shape.

    Two shapes are read, because both are live at once across the fleet while
    FND-1994 rolls out repo by repo:

    1. ``system_deps: "<packages>"`` — the ``with:`` input of the thin caller
       that ``checks.yml`` is now rendered as. Read first: it is the canonical
       form, so a file carrying both (a hand-edit mid-migration) is read as
       what it declares to the reusable, which is what actually runs.
    2. An inline ``apt-get install`` step — every repo that has not yet been
       re-synced onto the caller, plus any hand-written step pre-dating the
       ``--system-deps`` flag.

    Reading both is what lets a repo migrate by a plain ``bootstrap`` re-run
    rather than by a fleet-wide edit: the old shape is read off disk and
    re-rendered as the new one with the value intact. Dropping arm 2 would make
    the first re-sync of an un-migrated repo silently delete its apt step —
    exactly the failure ``_read_apt_packages``'s tolerance exists to prevent.

    *text* is a rendered (or hand-written) ``checks.yml``. Returns a single
    space-separated package list, or ``""`` when the file installs nothing.
    Anything that isn't a plausible package name per ``APT_PACKAGE_RE`` is
    dropped — flags (``-y``, ``--no-install-recommends``, ...), line
    continuations, and any shell construct a hand-written step may carry
    (``$VAR``, ``&&``, a pipe). Dropping rather than raising matters: this runs
    during ``bootstrap``'s autodetection over whatever a consumer repo happens
    to have on disk, and aborting a whole re-sync over one odd token would be
    worse than rendering the packages it could read.
    Single source of truth for reading this step back off disk —
    both ``bootstrap``'s re-run autodetection (which must preserve an existing
    step across an always-overwrite re-sync) and the C002 drift checker (which
    must not report a preserved step as drift) call it, so the two cannot
    diverge on what counts as "this repo installs these packages".

    Package order is preserved as written rather than sorted: the value round-
    trips through ``normalize_system_deps`` into the same rendered line, and
    re-ordering it would make every already-bootstrapped repo report C002
    drift once.

    Every *uncommented* ``apt-get install`` occurrence contributes
    (deduplicated, first occurrence wins), so a repo that hand-wrote two
    separate install steps has both preserved — bootstrap then consolidates
    them into the one managed step, and C002 flags the pre-consolidation file
    as drift until it does. Commented-out install lines are excluded: they name
    packages the repo chose not to install, and extracting them would render a
    step the on-disk file doesn't have, leaving C002 drift that no re-run clears.
    """
    # Dropping a comment line leaves its trailing newline behind. If the comment
    # sat *between* two `\`-continuation lines, that stray blank line is a bare
    # newline `_APT_INSTALL_RE`'s continuation arm cannot cross, so every package
    # after it would be lost. Collapse runs of blank lines back to one so the
    # continuation stays whole; the canonical render never uses `\`-continuation,
    # so this only rescues a near-invalid hand-written form and leaves the
    # C002 round-trip untouched.
    # Arm 1: the caller's `system_deps:` input. `extract_field` ignores comment
    # lines (its pattern anchors on optional whitespace, which `#` is not), so a
    # commented-out input is excluded for the same reason a commented-out
    # install line is below. Re-normalised through the same package filter, so a
    # hand-edited caller cannot put anything into the rendered file that a
    # hand-edited install line could not.
    declared = sanitize_package_list(extract_field(text, "system_deps"))
    if declared:
        return " ".join(declared)

    # Arm 2: an inline `apt-get install` step.
    cleaned = re.sub(r"\n{2,}", "\n", _COMMENT_LINE_RE.sub("", text))
    packages: list[str] = []
    for m in _APT_INSTALL_RE.finditer(cleaned):
        for token in sanitize_package_list(m.group("args")):
            if token not in packages:
                packages.append(token)
    return " ".join(packages)


def sanitize_package_list(text: str) -> list[str]:
    """Return the plausible apt package names in *text*, in order.

    Truncates at the first shell operator — everything after ``&&``, ``||``,
    ``|`` or ``;`` belongs to another command, and no package name may contain
    those characters, so the split can never cut a real one short — and at the
    first ``#`` — an inline trailing comment (``libkrb5-dev  # build deps``)
    describes the line, not more packages, and its words are otherwise valid
    ``APT_PACKAGE_RE`` tokens that would leak into the list. ``APT_PACKAGE_RE``
    forbids ``#`` too, so this can't cut a real name short either. Then keeps
    only tokens matching ``APT_PACKAGE_RE`` (dropping flags and anything else).

    Shared by the ``checks.yml`` extraction above and the
    ``.github/ci-system-deps.txt`` reader in ``bootstrap.autodetect``, so a
    hand-edited value cannot reach a generated workflow's ``run:`` block by
    whichever of the two paths happens to read it.
    """
    args = _SHELL_OPERATOR_RE.split(text)[0].split("#", 1)[0]
    return [token for token in args.split() if APT_PACKAGE_RE.match(token)]


def extract_renovate_automerge(text: str) -> str:
    """Return renovate.json's automerge mode (``"true"``/``"false"``) from *text*.

    renovate.json's soft-mode block (rendered only when ``automerge ==
    "false"``) is a Jinja ``<% if %>`` block, not a substitutable value —
    detected structurally via the ``lockFileMaintenance`` key that block's
    canonical content always adds, not by matching the human-readable
    ``description`` prose inside it, so wording edits to that prose can't
    silently break mode detection.
    """
    try:
        data = msgspec.json.decode(text)
    except (msgspec.DecodeError, TypeError):
        return "true"
    return (
        "false" if isinstance(data, dict) and "lockFileMaintenance" in data else "true"
    )


def resolve_renovate_fallback_exit_zero(renovate_text: str) -> str:
    """Return the raw ``exit-zero`` fallback signal (``"true"``/``"false"``)
    implied by *renovate_text* (an already-read ``renovate.json``'s contents).

    Single source of truth for "derive exit-zero from renovate.json's
    automerge signal when the primary ``conformance.yaml`` exit-zero line
    can't be read" — both ``bootstrap.autodetect``'s ``--enforce``
    autodetection and the C002 checker's exit-zero drift extraction call
    this (each converting the result to its own required polarity), so the
    two can't silently diverge on how the fallback is derived. Callers own
    the "renovate.json is absent/unreadable" case themselves, since each has
    a different sentinel for "no signal at all" (``""`` vs ``"false"``).
    """
    automerge = extract_renovate_automerge(renovate_text)
    return "true" if automerge == "false" else "false"
