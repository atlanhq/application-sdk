"""P-series SDR-readiness checks (P029, P030, P037, P038, P039, P042, P051, P075).

Cross-artifact checks that gate on ``self_deployed_runtime: true`` in
``atlan.yaml`` and verify eight structural invariants:

* ``P029`` — an agent extraction manifest under ``app/generated/`` must surface
  ``agent_json`` AND ``extraction_method`` at the TOP LEVEL of
  ``dag.extract.inputs.args`` (that is the shape the platform reads to derive the
  agent queue + credential-routing spec at dispatch). Nesting them only under
  ``args.metadata`` strands the agent extraction on the cloud queue
  (atlan-tableau-app / atlan-snowflake-app); omitting them entirely is the
  MSSQL silent-zero-asset regression (atlan-mssql-app#177). Non-agent
  entrypoints (miner/QI, ``clean`` — no ``{{agent-json}}`` placeholder) are exempt.

* ``P030`` — at least one Python source file (outside ``tests/``) must contain
  a ``self.upload(`` or ``self.upload_refs(`` call so the
  ``ENABLE_ATLAN_UPLOAD`` path is reachable.
  Without it extraction "passes" but no assets transfer to the Atlan tenant
  bucket in SDR deployments.  Delegating to SDK ``SqlApp.run()`` does NOT
  satisfy this — ``run()`` persists to the deployment store only, while the
  publish stage reads the tenant bucket.  A custom ``upload_to_atlan`` bridge
  whose body performs no storage/store-transfer call is a **no-op stub** and is
  flagged specifically (the shape fleet remediation found behind a real
  silent-zero-asset publish).  Only applies to apps that actually have a
  publish stage: an app whose ``contract/app.pkl`` sets
  ``pipeline.publish = null`` compiles to a ``manifest.json`` with no
  ``dag.publish`` node, and has nowhere for ``self.upload()`` to hand
  extracted assets off to — P030 is skipped for those apps.

* ``P042`` — a custom ``upload_to_atlan`` bridge that DOES transfer, standing in
  for ``self.upload()`` rather than alongside it.  Split out of P030 because the
  two shapes are not the same failure: P030's is a silent zero-asset publish,
  P042's is a working reimplementation of an SDK contract on a symbol the SDK
  has deprecated for removal in v4.0.  They need separate severities and
  separate remediation text, and P042 retires when that removal lands.  Both are
  computed in :func:`_check_p030`, which is where the "is there any upload path"
  question is answered once.

* ``P037`` — an SDR app that resolves source credentials with a *custom*,
  GUID-only path (a hand-rolled vault read + ``resolve_credential_raw`` or a
  bare ``CredentialRef(credential_guid=...)`` construction) but NEVER routes
  through an agent-aware resolver entry point (``CredentialRef.resolve`` /
  ``CredentialRef.from_workflow_args`` / an ``agent_spec``-carrying ref).  Its
  manifest can be P029-clean and ``agent_json`` forwarded, yet the connector
  code ignores it and resolves strictly by ``credential_guid`` — so in agent
  (SDR) mode credentials never resolve and it writes zero assets
  (observed for a table-format connector in fleet testing).  WARN.

* ``P038`` — an SDR app that roots its object-store output path/prefix
  (``artifacts/apps/<identity>/...``) from a *workflow-input* ``application_name``
  field (contract default ``""``) instead of the SDK app identity
  (``APPLICATION_NAME`` / ``self._app_name``).  Because AE forwards only
  manifest-declared args, that field stays empty and artifacts land under a
  mis-rooted path (``artifacts/apps//workflows/...`` — empty app segment), so
  ``self.upload()`` succeeds but 0 assets publish (observed for a document-store
  connector in fleet testing).
  P030 passes these apps (upload IS called); P038 catches the wrong-root case.
  WARN.

* ``P039`` — an SDR app whose generated manifest declares ``{{agent-json}}`` at
  the extract-args top level (so P029 passes), but whose generated extract-input
  contract model (``AppInputContract`` in a generated ``_input.py``) subclasses
  the bare ``Input`` base, declares no ``agent_json`` field, and rejects extra
  fields — so Pydantic silently DROPS the forwarded ``agent_json`` and the
  extract input resolves no credentials (``PipelineContractError`` / 0 assets;
  observed for a BI connector in fleet testing).  Contracts that subclass the SDK
  ``*ExtractionInput`` family (which declares ``agent_json``) or set
  ``allow_unbounded_fields=True`` / ``extra="allow"`` are exempt.  WARN.

* ``P051`` — an SDR app whose ``uv.lock`` resolves ``atlan-application-sdk``
  *below* ``3.30.0``, the floor at which the SDR interactive setup surfaces —
  test authentication, preflight checks, and metadata browsing (the ``sdr:*``
  worker activities) — become available. heracles rejects interactive dispatch
  to a worker below this floor and the frontend hides the widgets, so onboarding
  such an app in a self-deployed runtime offers none of them. Reads the *locked*
  version (what actually ships), not the pyproject specifier; an unresolvable
  version is left silent (D-series governs a missing/unbounded declaration).
  WARN.

* ``P075`` — an SDR app whose generated setup form (``app/generated/**/*.json``
  with an ``extraction-method: "agent"`` branch) does not expose, in agent mode,
  the three interactive setup widgets that P051's SDK floor makes servable:
  Test Authentication on the agent credential widget
  (``ui.showTestAuthentication``), a preflight widget (``sage`` / ``sageV2``)
  that the agent branch renders, and every metadata filter tree
  (``sqltree`` / ``apitree`` / ...) that a non-agent mode renders, still
  rendered as a tree. Visibility follows the frontend's form rules: a property
  listed in any ``anyOf`` ``required`` set renders only in a branch that lists
  it, and an ``extraction-method: "agent"`` condition replaces its ``ui``.
  Miner forms are exempt from the preflight part until the SDR preflight
  dispatch is proven per entrypoint. WARN for now; to be promoted to BLOCK.


P026–P028 are reserved by a concurrent PR (GetattrOnTypedContractField,
AppStateAsCrossTaskChannel, ManualQualifiedNameFString — PR #2417).

All are APP-scoped: the SDK itself never declares ``self_deployed_runtime``
and is always skipped.

The module defines only ``scan_all`` — SDR checks are cross-artifact and
require the full path list plus the repo root.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

import msgspec

from conformance.suite.checks._ast_common import (
    UNTRUSTED,
    NameResolver,
    _parse_pkl_directives,
    attribute_root,
    base_names,
    contract_files,
    discover,
    is_sdr_app,
    make_cli_main,
    scoped_calls,
)
from conformance.suite.checks._version import (
    SDK_DISTRIBUTION,
    locked_sdk_version,
    parse_version,
    version_reached,
)
from conformance.suite.schema.findings import Finding

SERIES = "P"
RULE_P029 = "P029"
RULE_P030 = "P030"
RULE_P037 = "P037"
RULE_P038 = "P038"
RULE_P039 = "P039"
RULE_P042 = "P042"
RULE_P051 = "P051"
RULE_P075 = "P075"


__all__ = ["SERIES", "discover", "main", "scan_all"]


def _discover_manifests(root: Path) -> list[Path]:
    """All app/generated/manifest.json files: single-entrypoint or per-entrypoint."""
    generated = root / "app" / "generated"
    if not generated.is_dir():
        return []

    manifests: list[Path] = []
    root_manifest = generated / "manifest.json"
    if root_manifest.is_file():
        manifests.append(root_manifest)
    else:
        for child in sorted(generated.iterdir()):
            if child.is_dir():
                m = child / "manifest.json"
                if m.is_file():
                    manifests.append(m)
    return manifests


def _app_has_publish_stage(manifests: list[Path]) -> bool:
    """True unless every manifest structurally opts out of a publish stage.

    ``contract/app.pkl``'s ``pipeline.publish = null`` (an app-level opt-out of
    the publish pipeline stage) compiles to a manifest.json whose ``dag`` has
    no ``publish`` node. An app with no publish stage has nowhere for
    ``self.upload()`` to hand extracted assets off to, so P030 does not apply.

    No manifests at all (not yet generated) or an unparseable manifest means
    we cannot establish the opt-out, so this defaults to True (P030 still
    applies) rather than silently exempting an app we can't actually inspect.
    """
    if not manifests:
        return True
    for manifest_path in manifests:
        try:
            data = msgspec.json.decode(manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, msgspec.DecodeError):
            return True
        if (data.get("dag") or {}).get("publish") is not None:
            return True
    return False


#: Placeholder the Argo/AE template substitutes with the credential-routing spec
#: at dispatch. Its presence anywhere in an extract node's args marks that node as
#: an *agent* extraction (subject to the routing contract) vs. a miner/QI or
#: "clean" entrypoint that never resolves source credentials.
_AGENT_JSON_PLACEHOLDER = "{{agent-json}}"

#: Fields the platform reads at the extract-args TOP LEVEL to derive the agent
#: task queue (atlan-<agent-name>) and fill the credential-routing spec. Nesting
#: them only under args.metadata means the platform can't see them.
_REQUIRED_TOP_LEVEL_AGENT_FIELDS = ("agent_json", "extraction_method")


def _carries_agent_routing(obj: object) -> bool:
    """Whether the ``{{agent-json}}`` routing placeholder appears anywhere in
    ``obj`` (any depth) — the signal that an extract node is an agent extraction.
    """
    if isinstance(obj, dict):
        return any(_carries_agent_routing(v) for v in obj.values())
    if isinstance(obj, list):
        return any(_carries_agent_routing(x) for x in obj)
    return obj == _AGENT_JSON_PLACEHOLDER


def _check_p029(manifests: list[Path], root: Path) -> list[Finding]:
    """P029: an SDR app's agent extraction manifests must surface ``agent_json``
    AND ``extraction_method`` at the TOP LEVEL of ``dag.extract.inputs.args``.

    Two failure modes are caught:

    * *misplaced / partial* — an agent-capable manifest (its extract args carry
      the ``{{agent-json}}`` placeholder) that nests the fields only under
      ``args.metadata`` or omits ``extraction_method``. The platform can't derive
      the agent queue or the credential-routing spec from them, so the agent
      extraction strands on the cloud queue / runs with no credentials
      (atlan-tableau-app, atlan-snowflake-app).
    * *missing entirely* — an SDR app whose generated manifests declare NO agent
      routing at all (the atlan-mssql-app#177 silent-zero-asset regression).

    A non-agent entrypoint (miner/QI, ``clean``) whose extract args carry no
    ``{{agent-json}}`` placeholder is exempt — it never resolves source
    credentials, so the contract does not apply to it.
    """
    findings: list[Finding] = []
    agent_capable_seen = False
    parsed_any = False
    for manifest_path in manifests:
        try:
            data = msgspec.json.decode(manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, msgspec.DecodeError):
            continue
        parsed_any = True

        try:
            rel = manifest_path.relative_to(root)
        except ValueError:
            rel = manifest_path
        rel_str = str(rel)

        dag = data.get("dag", {})
        extract = dag.get("extract", {})
        inputs = extract.get("inputs", {})
        args = inputs.get("args", {})
        if not isinstance(args, dict):
            args = {}

        # Exempt non-agent entrypoints (miner/QI, clean) — no routing placeholder.
        if not _carries_agent_routing(args):
            continue
        agent_capable_seen = True

        missing = [f for f in _REQUIRED_TOP_LEVEL_AGENT_FIELDS if f not in args]
        if missing:
            findings.append(
                Finding(
                    rule_id=RULE_P029,
                    file=rel_str,
                    line=1,
                    column=1,
                    message=(
                        f"{rel_str}: manifest.json must surface {missing} at the TOP "
                        "LEVEL of dag.extract.inputs.args. The platform (Heracles/AE) "
                        "derives the agent task queue and fills the credential-routing "
                        "spec from these top-level fields at dispatch; nesting them "
                        "only under args.metadata (or omitting extraction_method) "
                        "strands the agent extraction on the cloud queue / leaves it "
                        "with no credentials — the workflow reports 'success' but "
                        "writes zero assets. Surface them at the args top level in "
                        "contract/app.pkl (keep under metadata too if the connector "
                        "reads there) and regenerate."
                    ),
                )
            )

    # App-level: an SDR app with at least one parseable manifest but NO
    # agent-capable extraction node declares no agent routing anywhere — the
    # missing-slot regression (#177). Gated on parsed_any so an unparseable
    # manifest (which we skip) doesn't masquerade as "no agent routing".
    if parsed_any and not agent_capable_seen:
        findings.append(
            Finding(
                rule_id=RULE_P029,
                file="app/generated/",
                line=1,
                column=1,
                message=(
                    "No generated manifest.json under app/generated/ declares agent "
                    "routing (the {{agent-json}} slot in dag.extract.inputs.args). "
                    "In SDR mode the extraction agent then receives no credentials "
                    "and writes zero assets — a silent failure invisible to "
                    "status-only pipelines (atlan-mssql-app#177). Add agent_json + "
                    "extraction_method to the extract inputs in contract/app.pkl and "
                    "regenerate."
                ),
            )
        )

    return findings


#: Method names an app uses for a custom deployment-store → tenant-bucket
#: transfer bridge in place of the SDK-standard ``self.upload()``.
_UPLOAD_BRIDGE_METHOD_NAMES = frozenset({"upload_to_atlan"})

#: Verbs that, as a whole ``_``-separated token of the callee name, indicate a
#: real storage/store transfer (ObjectStore/StorageClient uploads, file copies,
#: put-object calls, store-to-store migrations).
#:
#: Matched on token boundaries, never as a bare substring: ``put`` is a
#: substring of ``compute_summary``, ``output_stats`` and ``get_inputs``, and
#: accepting those would let a genuine no-op stub containing any of them clear
#: the finding — the exact silent-zero class this rule exists to catch.
#: Verbs that mean "move bytes to a store" on their own, whatever the receiver.
_UNAMBIGUOUS_TRANSFER_VERBS = frozenset({"upload"})

#: Verbs that are storage-shaped only in context.  ``put_metric_data``,
#: ``migrate_schema``, ``copy_on_write``, ``copy_paste``, ``transfer_encoding``
#: and ``push_job`` are all compound names carrying one of these and none moves
#: bytes anywhere — so a compound name must NOT clear the finding on its own.
#: These require the CALL to name a recognised store (receiver or a keyword
#: argument), at any token count.
_AMBIGUOUS_TRANSFER_VERBS = frozenset(
    {"copy", "transfer", "migrate", "put", "push", "sync", "write", "send"}
)

_STORAGE_TRANSFER_VERBS = _UNAMBIGUOUS_TRANSFER_VERBS | _AMBIGUOUS_TRANSFER_VERBS

#: A *bare* verb (``put``, ``copy``, ``sync``, …) says nothing on its own —
#: ``self._metrics.put(...)``, ``buffer.copy()`` and ``requests.put(url)`` are
#: not transfers.  For those the receiver has to name a recognised store.
_STORE_RECEIVER_MARKERS = (
    "store",
    "storage",
    "bucket",
    "objectstore",
    "s3",
    "gcs",
    "blob",
    "container",
)


def _names_a_store(identifier: str) -> bool:
    """Whether one identifier segment names a store.

    Whole-segment or suffix match, never a bare substring: ``_object_store`` and
    ``upstream_store`` are stores, ``_store_of_names`` is a registry that merely
    starts with the word.
    """
    seg = identifier.strip("_").lower()
    return any(
        seg == marker or seg.endswith(marker) for marker in _STORE_RECEIVER_MARKERS
    )


def _call_names_a_store(node: ast.Call) -> bool:
    """Whether the call references a recognised store — by receiver or argument.

    The receiver chain is the usual signal (``self._object_store.upload_prefix``).
    Keyword arguments matter too, because the SDK's storage helpers are called
    as bare functions: every green fleet bridge does
    ``upload_file(key, tmp, store=upstream_store)`` /
    ``storage_upload_file(..., store=...)``, which has no receiver at all.
    """
    parts: list[str] = []
    cur: ast.AST | None = node.func
    while cur is not None:
        if isinstance(cur, ast.Attribute):
            parts.append(cur.attr)
            cur = cur.value
        elif isinstance(cur, ast.Name):
            parts.append(cur.id)
            cur = None
        elif isinstance(cur, ast.Call):
            cur = cur.func
        else:
            cur = None
    # Drop the callee itself — `upload_file` must not vouch for itself.
    receiver_parts = parts[1:] if len(parts) > 1 else []
    if any(_names_a_store(part) for part in receiver_parts):
        return True

    def arg_names_a_store(value: ast.expr) -> bool:
        if isinstance(value, ast.Name):
            return _names_a_store(value.id)
        if isinstance(value, ast.Attribute):
            return _names_a_store(value.attr)
        return False

    for kw in node.keywords:
        if kw.arg and _names_a_store(kw.arg):
            return True
        if arg_names_a_store(kw.value):
            return True
    # Positional too: the SDK's own callers pass the store positionally
    # (storage/reference.py, storage/batch.py), so a real bridge such as
    # `transfer_directory(src, dst, store)` must not read as moving no bytes.
    return any(arg_names_a_store(arg) for arg in node.args)


def _is_storage_transfer_call(node: ast.Call) -> bool:
    """Whether *node* is a real storage/store-transfer call.

    Only the bare ``upload(...)`` / ``self.upload(...)`` — the SDK-standard
    bridge call — clears on the name alone.  **Every** other name carrying a
    transfer verb, compound or not, must additionally have the call reference a
    store (see :func:`_call_names_a_store`).

    That matters in both directions.  Clearing on any compound name containing a
    verb let ``self._log.upload_metrics(...)``, ``self._telemetry.upload_stats()``,
    ``put_metric_data``, ``migrate_schema``, ``copy_on_write``, ``copy_paste``,
    ``transfer_encoding`` and ``push_job`` all pass a no-op stub.  Requiring a
    *receiver* alone would misreport the green fleet bridges, which call the SDK
    storage helpers as bare functions — ``upload_file(key, tmp, store=...)`` has
    no receiver at all — which is why the keyword arguments count too.
    """
    func = node.func
    if isinstance(func, ast.Attribute):
        name = func.attr
    elif isinstance(func, ast.Name):
        name = func.id
    else:
        return False

    tokens = set(t for t in name.lower().split("_") if t)
    if not (tokens & (_UNAMBIGUOUS_TRANSFER_VERBS | _AMBIGUOUS_TRANSFER_VERBS)):
        return False
    if tokens == _UNAMBIGUOUS_TRANSFER_VERBS:
        return True  # the bare `upload(...)` / `self.upload(...)` SDK call
    # A COMPOUND name carrying `upload` proves nothing on its own either:
    # `self._log.upload_metrics(...)` and `self._telemetry.upload_stats()` are
    # not transfers. Everything but the bare name goes through the receiver.
    # An ambiguous verb says nothing on its own at ANY token count: compound
    # names like `put_metric_data`, `migrate_schema`, `copy_on_write`,
    # `copy_paste`, `transfer_encoding` and `push_job` are not storage. The
    # receiver has to name a store.
    return _call_names_a_store(node)


def _is_abstract_body(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Whether the body is a pure declaration (abstract / placeholder).

    ``raise NotImplementedError``, ``pass`` and ``...`` (with an optional
    docstring) declare the contract for a subclass to implement; grading them as
    no-op stubs puts a permanent spurious finding on every connector using the
    declare-abstract/implement-in-subclass idiom.  They are excluded from the
    bridge list entirely and fall through to the generic absence check, which
    still fires correctly on an app carrying *only* the abstract stub.
    """
    body = list(node.body)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
    ):
        if isinstance(body[0].value.value, str):
            body = body[1:]  # drop the docstring
    if not body:
        return True
    for stmt in body:
        if isinstance(stmt, ast.Pass):
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            if stmt.value.value is Ellipsis:
                continue
        if isinstance(stmt, ast.Raise):
            exc = stmt.exc
            if isinstance(exc, ast.Call):
                exc = exc.func
            if isinstance(exc, ast.Name) and exc.id == "NotImplementedError":
                continue
            if isinstance(exc, ast.Attribute) and exc.attr == "NotImplementedError":
                continue
        return False
    return True


def _self_delegate_names(node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Names of ``self.x(...)`` / ``cls.x(...)`` calls made in *node*'s body."""
    out: set[str] = set()
    for inner in ast.walk(node):
        if (
            isinstance(inner, ast.Call)
            and isinstance(inner.func, ast.Attribute)
            and isinstance(inner.func.value, ast.Name)
            and inner.func.value.id in ("self", "cls")
        ):
            out.add(inner.func.attr)
    return out


#: How many ``self.x()`` hops to follow inside one class before giving up.
#: A real bridge that fans out through a couple of private helpers is ordinary;
#: unbounded recursion on a hostile file is not.
_MAX_DELEGATION_DEPTH = 4


def _delegates_to_transfer(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    table: dict[str, ast.FunctionDef | ast.AsyncFunctionDef],
) -> bool:
    """Whether *node* reaches a storage transfer through same-class delegation.

    Resolved transitively (depth-capped, cycle-safe) so a bridge that fans out
    ``upload_to_atlan`` -> ``self._helper1()`` -> ``self._helper2()`` ->
    ``self._object_store.upload_prefix()`` is graded on what it actually does.

    An unresolvable callee — a helper inherited from a base class in another
    file — is deliberately NOT assumed to transfer: treating every
    ``self.x(...)`` as delegation would let ``compute_summary`` /
    ``output_stats`` / ``get_inputs`` clear the finding, reopening the false
    negative the token match exists to close. That limit is documented on
    :func:`_find_upload_bridges`.
    """
    seen: set[str] = {node.name}
    frontier = [(node, 0)]
    while frontier:
        current, depth = frontier.pop()
        if depth >= _MAX_DELEGATION_DEPTH:
            continue
        for helper_name in _self_delegate_names(current):
            if helper_name in seen:
                continue
            seen.add(helper_name)
            helper = table.get(helper_name)
            if helper is None:
                continue
            if any(
                isinstance(inner, ast.Call) and _is_storage_transfer_call(inner)
                for inner in ast.walk(helper)
            ):
                return True
            frontier.append((helper, depth + 1))
    return False


def _find_upload_bridges(
    paths: list[Path], root: Path
) -> list[tuple[str, int, str, bool]]:
    """Locate custom upload-bridge method definitions across the app source.

    Returns ``(rel_file, lineno, name, is_noop)`` per defined bridge method,
    where ``is_noop`` is True when neither the method body nor a same-class
    method it delegates to performs a storage/store-transfer call — the no-op
    stub shape.

    Abstract declarations (``raise NotImplementedError`` / ``pass`` / ``...``)
    are not bridges and are skipped entirely.  Delegation is resolved one level
    into the same class, so a bridge whose body is
    ``await self._relay_to_tenant_bucket(prefix)`` is graded on what the helper
    actually does rather than on whether its *name* happens to contain a verb.

    Known limit: a helper inherited from a base class in another file cannot be
    resolved, and the bridge then reads as a no-op stub.  Assuming the opposite
    would let any ``self.x(...)`` clear the finding — including
    ``self.compute_summary()`` and ``self.get_inputs()`` — which is the false
    negative this rule exists to prevent, and the standard inline directive
    carries the author's justification.
    """
    bridges: list[tuple[str, int, str, bool]] = []
    for path in paths:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, ValueError):
            continue
        try:
            rel = str(path.relative_to(root))
        except ValueError:
            rel = str(path)

        # Method tables per class, for the one-level delegation lookback.
        siblings: dict[int, dict[str, ast.FunctionDef | ast.AsyncFunctionDef]] = {}
        for cls in ast.walk(tree):
            if not isinstance(cls, ast.ClassDef):
                continue
            table: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
            for item in cls.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    table[item.name] = item
            for item in cls.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    siblings[id(item)] = table

        for node in ast.walk(tree):
            if not (
                isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name in _UPLOAD_BRIDGE_METHOD_NAMES
            ):
                continue
            if _is_abstract_body(node):
                continue

            has_transfer = any(
                isinstance(inner, ast.Call) and _is_storage_transfer_call(inner)
                for inner in ast.walk(node)
            )
            if not has_transfer:
                has_transfer = _delegates_to_transfer(node, siblings.get(id(node), {}))

            bridges.append((rel, node.lineno, node.name, not has_transfer))
    return bridges


#: The framework tasks whose presence makes the tenant-bucket transfer
#: reachable.  ``upload`` is ``App.upload``; ``upload_refs`` (SDK 3.33.2)
#: delivers a ``FileReference`` declaration as one outbound tree by looping the
#: *same* ``_upload_impl`` body — so it carries the same ``ENABLE_ATLAN_UPLOAD``
#: gate, the same ADR-0014 dual-write routing and the same transformed-asset
#: validation — and then verifies the delivered tree against the declaration in
#: the upstream store.  It is the shape a fanned-out connector needs, because
#: scanning ``<output>/transformed`` from the calling pod sees only the subset
#: of files that pod happened to write.  Either call clears the absence
#: finding; nothing else does.
_SANCTIONED_UPLOAD_ATTRS = frozenset({"upload", "upload_refs"})


def _has_sanctioned_upload_call(paths: list[Path]) -> bool:
    """Whether app source makes a real ``self.upload``/``upload_refs`` call.

    Detected on the AST, not as text: a raw ``"self.upload(" in text`` search
    cannot tell a call from a *mention*, so a comment or docstring naming
    ``self.upload(`` would clear the absence finding.  The population this rule
    targets is precisely where such a comment is likely — fleet remediation
    found a stub whose comment claimed the publish stage owned the transfer.

    ``super().upload(...)`` counts too: an app that overrides ``upload`` to add
    connector-specific logic and then defers to the SDK's real ``App.upload()``
    has a structurally reachable transfer path — the same ``super()`` shape
    T017 (``e2e_agent_spec``) already treats as first-class.  The same holds for
    ``upload_refs`` (see :data:`_SANCTIONED_UPLOAD_ATTRS`), which is a peer
    framework task over the identical upload body rather than a wrapper around
    it — an app that migrated its store-boundary hand-off to a declaration is
    the *opposite* of the unreachable-gate shape this rule exists to catch.
    """
    for path in paths:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, ValueError):
            continue
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in _SANCTIONED_UPLOAD_ATTRS
            ):
                continue
            receiver = node.func.value
            if isinstance(receiver, ast.Name) and receiver.id == "self":
                return True
            # super().upload(...) — deferring to the SDK's App.upload().
            if (
                isinstance(receiver, ast.Call)
                and isinstance(receiver.func, ast.Name)
                and receiver.func.id == "super"
            ):
                return True
    return False


def _check_p030(paths: list[Path], root: Path) -> list[Finding]:
    """P030 / P042: the tenant-bucket upload path must be reachable, and be ours.

    ``self.upload()`` — or its peer framework task ``self.upload_refs()``, which
    delivers a ``FileReference`` declaration through the same upload body — is
    the shape that clears both rules.  Everything else
    falls into one of three findings, and the split into two rule IDs is what
    keeps them from sharing a severity and a remediation:

    * **P030, no upload at all** — no source file makes a real
      ``self.upload(...)`` / ``self.upload_refs(...)`` call (matched on the AST,
      so a comment or docstring
      mentioning it does not count) and no custom upload-bridge method
      (``upload_to_atlan``) is defined.  The ENABLE_ATLAN_UPLOAD path is
      unreachable; delegating to SDK ``SqlApp.run()`` does NOT count (it
      persists to the deployment store only — publish reads the tenant bucket).
    * **P030, no-op bridge stub** — an ``upload_to_atlan`` method IS defined but
      neither its body nor a same-class method it delegates to performs a
      storage/store-transfer call.  The stub looks like a bridge at review time
      but moves no bytes; fleet remediation found one whose comment claimed the
      publish stage owned the transfer.  Abstract declarations
      (``raise NotImplementedError``/``pass``/``...``) are not stubs and are
      excluded — a subclass may well implement the real thing.
    * **P042, hand-rolled bridge in place of ``App.upload()``** — a
      ``upload_to_atlan`` that DOES transfer, with no ``self.upload(`` /
      ``self.upload_refs(`` anywhere.
      Bytes move, so this is not the silent-zero-asset shape P030 describes; it
      is a reimplementation of an SDK contract, on a symbol the SDK has
      deprecated for removal in v4.0.

    Why a working bridge does not buy silence: ``upload_to_atlan`` is the SDK's
    own ``@deprecated`` symbol (``removal_version: 4.0.0``), so B001 already
    flags call sites of it — leaving the P-series silent on the same repo would
    make the suite contradict itself.  And a bridge cannot be equivalent:
    ``App.upload()`` carries ADR-0014 dual-write routing, transformed-asset
    validation, the canonical artifact prefix, ``@task`` retry/replay, and
    underneath it the cross-pod deployment-store fallback, partial-local
    reconcile, and SHA-256 sidecar dedup.  A green full-DAG e2e proves bytes
    moved on that run, not that the app tracks the contract.

    An app with ``self.upload(`` / ``self.upload_refs(`` somewhere is flagged
    for neither absence nor
    P042, but a no-op stub alongside it is still flagged (the stub is dead
    weight that masks the real transfer path).
    """
    has_self_upload = _has_sanctioned_upload_call(paths)
    bridges = _find_upload_bridges(paths, root)
    findings: list[Finding] = []

    # No-op stubs are flagged regardless of self.upload presence: a stub that
    # moves no bytes is either the (real) silent-zero-asset bug or dead code
    # masking the real transfer path.
    for rel, lineno, name, is_noop in bridges:
        if not is_noop:
            continue
        findings.append(
            Finding(
                rule_id=RULE_P030,
                file=rel,
                line=lineno,
                column=1,
                message=(
                    f"{rel}:{lineno}: '{name}' is defined but its body performs no "
                    "storage/store-transfer call — a no-op stub. In SDR mode the "
                    "extracted assets never reach the Atlan tenant bucket, so the "
                    "workflow reports 'success' with 0 assets published. Implement a "
                    "key-preserving deployment-store→tenant-bucket transfer (preserve "
                    "the workflows/{workflow_id}/{run_id}/ key layout) or call "
                    "self.upload(...) / self.upload_refs(...), and verify with a "
                    "green full-DAG e2e proving "
                    "assets land in Atlas."
                ),
            )
        )

    if has_self_upload:
        # A sanctioned path is present, so there is no absence and no
        # hand-rolled substitution — a bridge alongside it is redundant, not a
        # replacement.  Any no-op stub keeps its own finding above.
        return findings

    # A transferring bridge with no sanctioned upload call is the substitution
    # shape.
    # Reported per bridge and at the bridge, so the finding lands on the code
    # that has to change rather than on atlan.yaml.  A no-op stub is NOT
    # reported here — it already carries its own, sharper P030 above, and
    # reporting both would double-count one method.
    for rel, lineno, name, is_noop in bridges:
        if is_noop:
            continue
        findings.append(
            Finding(
                rule_id=RULE_P042,
                file=rel,
                line=lineno,
                column=1,
                message=(
                    f"{rel}:{lineno}: '{name}' performs the deployment-store→tenant-"
                    "bucket transfer by hand and neither self.upload(...) nor "
                    "self.upload_refs(...) is called in "
                    "the app. Bytes do move, so this is not the silent-zero-asset "
                    "shape P030 reports — it is a reimplementation of a contract the "
                    "SDK owns, on a symbol the SDK has deprecated for removal in "
                    "v4.0.0. App.upload() additionally does dual-write routing, "
                    "transformed-asset validation, the canonical "
                    "artifacts/apps/{app}/workflows/{workflow_id}/{run_id} prefix, "
                    "@task retry/replay, the cross-pod deployment-store fallback for "
                    "KEDA-scaled workers, partial-local reconcile, and SHA-256 "
                    "sidecar dedup for idempotent replay. Migrate to "
                    "await self.upload_refs(...) where the hand-off is a "
                    "FileReference declaration a fanned-out step produced — it "
                    "lands every declared ref under one prefix by reference and "
                    "verifies the delivered tree, so it does not regress on a "
                    "distributed run the way a directory scan does — and to "
                    "await self.upload(...) otherwise. A green full-DAG e2e shows "
                    "the bridge "
                    "worked on that run; it does not show the bridge tracks the "
                    "contract, and it will not survive the v4.0 removal."
                ),
            )
        )

    if bridges:
        # A bridge of either kind has already been reported at its definition —
        # a second app-level absence finding would double-report it.
        return findings

    findings.append(
        Finding(
            rule_id=RULE_P030,
            file="atlan.yaml",
            line=1,
            column=1,
            message=(
                "No self.upload() or self.upload_refs() call (and no custom "
                "upload_to_atlan transfer bridge) found in any app source file. "
                "In SDR mode "
                "ENABLE_ATLAN_UPLOAD gates whether extracted assets are transferred "
                "to the Atlan tenant bucket — if the gate is structurally unreachable "
                "the workflow completes with status 'success' but no assets land in "
                "the bucket. Delegating to SDK SqlApp.run() does NOT satisfy this: "
                "run() persists to the deployment store only, while publish reads "
                "the tenant bucket. Add await self.upload(...) to the entrypoint or "
                "run() method — or await self.upload_refs(...) to deliver a "
                "FileReference declaration as one tree, which is the shape a "
                "fanned-out connector needs — and never mark this finding a false "
                "positive without "
                "a green full-DAG e2e proving assets land in Atlas. Bytes may "
                "already move through a path this check does not recognise: an app "
                "task calling storage.transfer.upload, or the inherited "
                "upload_to_atlan shim. Run the full-DAG e2e on main first as a "
                "baseline, then convert keeping keys identical (pin storage_path, "
                "or declare refs with labels) and compare the Atlas inventory."
            ),
        )
    )
    return findings


# ── P037: agent_json ignored by a custom GUID-only credential path ──────────

#: SDK entry points that consume the full workflow input/args and therefore pick
#: up ``agent_json`` (the agent-mode credential-routing spec).  ``resolve`` is
#: additionally gated on the ``CredentialRef`` receiver; the others are
#: distinctive enough on the method name alone.
_AGENT_AWARE_RESOLVER_ATTRS = frozenset(
    {"from_workflow_args", "resolve_agent_credential", "resolve_agent_json"}
)

#: ``application_sdk.credentials.route_credentials`` (SDK >= 3.40.0) routes
#: through ``CredentialRef.resolve`` — agent-aware by construction — and is what
#: P053 prescribes in place of a hand-rolled ``CredentialRef.resolve`` call, so
#: an app that has migrated onto it must not read to P037 as GUID-only.
_ROUTE_CREDENTIALS = "route_credentials"


_SDK_CALLABLE = "sdk-callable"
_SDK_MODULE = "sdk-module"


def _import_binding(node: ast.Import | ast.ImportFrom) -> dict[str, str]:
    """What each name an import binds is, as far as the SDK router goes."""
    bound: dict[str, str] = {}
    if isinstance(node, ast.ImportFrom):
        from_sdk = (
            node.level == 0
            and bool(node.module)
            and node.module.split(".")[0] == "application_sdk"
        )
        for alias in node.names:
            name = alias.asname or alias.name
            if not from_sdk:
                bound[name] = UNTRUSTED
            elif alias.name == _ROUTE_CREDENTIALS:
                bound[name] = _SDK_CALLABLE
            else:
                bound[name] = _SDK_MODULE
    else:
        for alias in node.names:
            name = alias.asname or alias.name.split(".")[0]
            is_sdk = alias.name.split(".")[0] == "application_sdk"
            bound[name] = _SDK_MODULE if is_sdk else UNTRUSTED
    return bound


def _is_router_call(call: ast.Call, resolve: NameResolver) -> bool | None:
    """True if *call* reaches the SDK's ``route_credentials`` in its scope.

    So ``from application_sdk.credentials import route_credentials as route``
    does not make a helper's own ``route`` parameter the SDK router.
    """
    func = call.func
    if isinstance(func, ast.Name):
        return True if resolve(func.id) == _SDK_CALLABLE else None
    if isinstance(func, ast.Attribute) and func.attr == _ROUTE_CREDENTIALS:
        root = attribute_root(func.value)
        if root is not None and resolve(root) == _SDK_MODULE:
            return True
    return None


def _sdk_router_calls(tree: ast.AST) -> set[int]:
    """``id()`` of every call in *tree* that is the SDK's ``route_credentials``."""
    return {
        id(call) for call, _ in scoped_calls(tree, _import_binding, _is_router_call)
    }


def _classify_credential_calls(tree: ast.AST) -> tuple[tuple[int, str] | None, bool]:
    """Scan one module AST for the two P037 signals.

    Returns ``(custom_site, agent_aware)`` where:

    * ``custom_site`` is the ``(lineno, callee)`` of the first *custom* credential
      resolution call — a bare ``CredentialRef(...)`` construction or a
      ``resolve_credential_raw(...)`` call — or ``None`` if there is none.
    * ``agent_aware`` is True if any *agent-aware* resolver entry point is called
      (``CredentialRef.resolve`` / ``CredentialRef.from_workflow_args`` /
      ``resolve_agent_credential`` / ``resolve_agent_json`` /
      ``route_credentials``) or a
      ``CredentialRef(...)`` is built with an ``agent_spec``/``agent_json`` kwarg.

    Using the AST (not text) keeps docstring/comment mentions of
    ``CredentialRef(...)`` from registering as real resolution calls.
    """
    custom_site: tuple[int, str] | None = None
    agent_aware = False
    router_calls = _sdk_router_calls(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        # The SDK's credential seam, reached through a name that — in the
        # scope of the call — is bound to the SDK import (bare, aliased, or a
        # module-qualified attribute); see _is_router_call.
        if id(node) in router_calls:
            agent_aware = True
        # Direct constructor: CredentialRef(...)
        elif isinstance(func, ast.Name) and func.id == "CredentialRef":
            if custom_site is None:
                custom_site = (node.lineno, "CredentialRef(...)")
            if any(kw.arg in ("agent_spec", "agent_json") for kw in node.keywords):
                agent_aware = True
        elif isinstance(func, ast.Attribute):
            attr = func.attr
            if attr == "resolve_credential_raw":
                if custom_site is None:
                    custom_site = (node.lineno, "resolve_credential_raw(...)")
            elif attr in _AGENT_AWARE_RESOLVER_ATTRS:
                agent_aware = True
            elif (
                attr == "resolve"
                and isinstance(func.value, ast.Name)
                and func.value.id == "CredentialRef"
            ):
                agent_aware = True
    return custom_site, agent_aware


def _check_p037(paths: list[Path], root: Path) -> list[Finding]:
    """P037: custom GUID-only credential resolution that bypasses agent routing.

    App-level (a single finding).  Fires when the app performs custom credential
    resolution somewhere (a bare ``CredentialRef(...)`` construction or a
    ``resolve_credential_raw`` call) but NEVER routes through an agent-aware
    resolver entry point.  Such an app resolves strictly by ``credential_guid``,
    so ``agent_json`` is ignored and agent-mediated credentials never resolve in
    SDR mode — a silent zero-asset failure.

    Apps that rely on the SDK's transparent resolution (they build no
    ``CredentialRef`` and call no ``resolve_credential_raw``) are not gated in.
    Apps that DO call an agent-aware resolver (via ``CredentialRef.resolve`` or
    ``CredentialRef.from_workflow_args``) are exempt even when they also keep a
    GUID fallback.
    """
    first_custom: tuple[str, int, str] | None = None
    agent_aware_anywhere = False
    for path in paths:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, ValueError):
            continue
        custom_site, agent_aware = _classify_credential_calls(tree)
        if agent_aware:
            agent_aware_anywhere = True
        if custom_site is not None and first_custom is None:
            try:
                rel = str(path.relative_to(root))
            except ValueError:
                rel = str(path)
            first_custom = (rel, custom_site[0], custom_site[1])

    if first_custom is None or agent_aware_anywhere:
        return []

    rel, line, callee = first_custom
    return [
        Finding(
            rule_id=RULE_P037,
            file=rel,
            line=line,
            column=1,
            message=(
                f"{rel}:{line}: credentials are resolved via a custom GUID-only path "
                f"({callee}) and no agent-aware resolver "
                "(CredentialRef.resolve / CredentialRef.from_workflow_args) is called "
                "anywhere in the app. The manifest may forward agent_json, but code "
                "that resolves strictly by credential_guid ignores it, so in SDR "
                "(agent) mode credentials never resolve and the workflow writes zero "
                "assets while reporting 'success'. Route "
                "credential resolution through CredentialRef.resolve(input) or "
                "CredentialRef.from_workflow_args(workflow_args) — which consume "
                "agent_json and pick the agent vs. GUID route — keeping the direct "
                "credential_guid path only as a fallback."
            ),
        )
    ]


# ── P038: object-store prefix mis-rooted from an empty-defaulting input ──────

#: Object-store root convention. An ``artifacts/apps/{identity}/...`` prefix
#: whose ``{identity}`` segment comes from a workflow-input ``application_name``
#: field (contract default ``""``) mis-roots to ``artifacts/apps//...``.
_OBJECT_STORE_ROOT_LITERAL = "artifacts/apps"

#: The workflow-input field whose empty default causes the mis-rooting.
_APP_IDENTITY_INPUT_FIELD = "application_name"


def _is_app_name_input_read(node: ast.AST) -> bool:
    """Whether *node* reads the ``application_name`` field off a workflow input.

    Matches the three shapes an app uses to pull the field off ``input`` /
    ``input_data`` / ``workflow_args``:

    * ``<obj>.get("application_name", ...)``  (dict access with a default)
    * ``<obj>["application_name"]``           (dict subscript)
    * ``<name>.application_name``             (attribute access)

    The SDK app-identity constant is the bare ``Name`` ``APPLICATION_NAME`` — it
    is never spelled ``.application_name`` — so this never matches the correct
    rooting source.
    """
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == _APP_IDENTITY_INPUT_FIELD
    ):
        return True
    if isinstance(node, ast.Subscript):
        sl = node.slice
        if isinstance(sl, ast.Constant) and sl.value == _APP_IDENTITY_INPUT_FIELD:
            return True
    return bool(
        isinstance(node, ast.Attribute)
        and node.attr == _APP_IDENTITY_INPUT_FIELD
        and isinstance(node.value, ast.Name)
    )


def _joinedstr_literal(js: ast.JoinedStr) -> str:
    """The concatenation of the constant (literal) segments of an f-string."""
    return "".join(
        v.value
        for v in js.values
        if isinstance(v, ast.Constant) and isinstance(v.value, str)
    )


def _check_p038(paths: list[Path], root: Path) -> list[Finding]:
    """P038: object-store prefix rooted from an empty-defaulting input field.

    Flags an object-store path f-string (its literal segments contain
    ``artifacts/apps``) whose interpolated app-identity segment is derived from a
    workflow-input ``application_name`` read — directly, or via a local variable
    bound to one within the same function — rather than the SDK ``APPLICATION_NAME``
    constant / ``self._app_name``.

    Scope is per-function so taint does not leak between unrelated defs. Findings
    are de-duplicated by ``(file, line)``.
    """
    findings: list[Finding] = []
    seen: set[tuple[str, int]] = set()
    for path in paths:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, ValueError):
            continue
        try:
            rel = str(path.relative_to(root))
        except ValueError:
            rel = str(path)

        for fn in [
            n
            for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        ]:
            # Locals bound to an application_name input read.
            tainted: set[str] = set()
            for n in ast.walk(fn):
                if (
                    isinstance(n, ast.Assign)
                    and len(n.targets) == 1
                    and isinstance(n.targets[0], ast.Name)
                    and _is_app_name_input_read(n.value)
                ):
                    tainted.add(n.targets[0].id)

            for js in [n for n in ast.walk(fn) if isinstance(n, ast.JoinedStr)]:
                if _OBJECT_STORE_ROOT_LITERAL not in _joinedstr_literal(js):
                    continue
                for fv in js.values:
                    if not isinstance(fv, ast.FormattedValue):
                        continue
                    val = fv.value
                    if (
                        isinstance(val, ast.Name) and val.id in tainted
                    ) or _is_app_name_input_read(val):
                        key = (rel, js.lineno)
                        if key in seen:
                            continue
                        seen.add(key)
                        findings.append(
                            Finding(
                                rule_id=RULE_P038,
                                file=rel,
                                line=js.lineno,
                                column=1,
                                message=(
                                    f"{rel}:{js.lineno}: object-store output path "
                                    "('artifacts/apps/...') is rooted from the "
                                    "workflow-input 'application_name' field, whose "
                                    "contract default is '' — AE forwards only "
                                    "manifest-declared args, so it stays empty and "
                                    "artifacts land under a mis-rooted path "
                                    "('artifacts/apps//workflows/...', empty app "
                                    "segment). self.upload() then succeeds but 0 "
                                    "assets publish. Root the "
                                    "prefix from the SDK app identity — APPLICATION_NAME "
                                    "/ self._app_name (or WORKFLOW_OUTPUT_PATH_TEMPLATE) "
                                    "— not from an empty-defaulting workflow arg."
                                ),
                            )
                        )
    return findings


# ── P039: agent_json silently dropped by the generated input contract ───────

#: The class name the Pkl generator emits for the extract-input contract model.
_GENERATED_INPUT_CLASS = "AppInputContract"
_GENERATED_BUNDLE_INPUT_CLASS = re.compile(r"[A-Z][A-Za-z0-9]*AppInputContract")


def _manifest_carries_agent_routing(manifest_path: Path) -> bool:
    """Whether a manifest's extract args carry the ``{{agent-json}}`` placeholder."""
    try:
        data = msgspec.json.decode(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, msgspec.DecodeError):
        return False
    dag = data.get("dag", {})
    args = dag.get("extract", {}).get("inputs", {}).get("args", {})
    return isinstance(args, dict) and _carries_agent_routing(args)


def _class_allows_extra_fields(node: ast.ClassDef) -> bool:
    """Whether the model opts out of Pydantic payload-safety (accepts extra keys).

    Recognises the three shapes an app uses: the ``allow_unbounded_fields=True``
    class keyword (the SDK's opt-out), a Pydantic ``extra="allow"`` class keyword,
    a ``model_config`` set to ``ConfigDict(extra="allow")`` / ``{"extra": "allow"}``,
    or a nested ``class Config: extra = "allow"``.
    """
    for kw in node.keywords:
        if (
            kw.arg == "allow_unbounded_fields"
            and isinstance(kw.value, ast.Constant)
            and kw.value.value is True
        ):
            return True
        if (
            kw.arg == "extra"
            and isinstance(kw.value, ast.Constant)
            and kw.value.value == "allow"
        ):
            return True
    for stmt in node.body:
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            target = stmt.targets[0] if isinstance(stmt, ast.Assign) else stmt.target
            if (
                isinstance(target, ast.Name)
                and target.id == "model_config"
                and stmt.value is not None
            ):
                value = stmt.value
                if isinstance(value, ast.Call):
                    for kw in value.keywords:
                        if (
                            kw.arg == "extra"
                            and isinstance(kw.value, ast.Constant)
                            and kw.value.value == "allow"
                        ):
                            return True
                if isinstance(value, ast.Dict):
                    for key, val in zip(value.keys, value.values, strict=True):
                        if (
                            isinstance(key, ast.Constant)
                            and key.value == "extra"
                            and isinstance(val, ast.Constant)
                            and val.value == "allow"
                        ):
                            return True
        if isinstance(stmt, ast.ClassDef) and stmt.name == "Config":
            for inner in stmt.body:
                if isinstance(inner, ast.Assign):
                    for t in inner.targets:
                        if (
                            isinstance(t, ast.Name)
                            and t.id == "extra"
                            and isinstance(inner.value, ast.Constant)
                            and inner.value.value == "allow"
                        ):
                            return True
    return False


def _class_declares_agent_json(node: ast.ClassDef) -> bool:
    """Whether the class body declares an ``agent_json`` field."""
    for stmt in node.body:
        if (
            isinstance(stmt, ast.AnnAssign)
            and isinstance(stmt.target, ast.Name)
            and stmt.target.id == "agent_json"
        ):
            return True
        if isinstance(stmt, ast.Assign):
            for t in stmt.targets:
                if isinstance(t, ast.Name) and t.id == "agent_json":
                    return True
    return False


def _generated_input_contract_findings(
    path: Path, rel: str
) -> list[tuple[int, bool, str]]:
    """Analyse the generated input contract class in a generated ``_input.py``.

    That class is ``AppInputContract``, or ``<Entrypoint>AppInputContract`` in a
    bundle. Returns ``(lineno, unsafe, name)`` for each such definition, where
    ``unsafe`` is True iff the model subclasses the bare ``Input`` base (not the
    ``*ExtractionInput`` family, which declares ``agent_json``), declares no
    ``agent_json`` field of its own, and does not accept extra fields — the shape
    that silently drops a forwarded ``agent_json``.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return []
    results: list[tuple[int, bool, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef) or not (
            node.name == _GENERATED_INPUT_CLASS
            or _GENERATED_BUNDLE_INPUT_CLASS.fullmatch(node.name)
        ):
            continue
        bases = base_names(node)
        # The *ExtractionInput family (SDK templates) declares agent_json → safe.
        in_extraction_family = any(b.endswith("ExtractionInput") for b in bases)
        extends_bare_input = "Input" in bases
        safe = (
            in_extraction_family
            or _class_declares_agent_json(node)
            or _class_allows_extra_fields(node)
        )
        unsafe = extends_bare_input and not safe
        results.append((node.lineno, unsafe, node.name))
    return results


def _check_p039(manifests: list[Path], root: Path) -> list[Finding]:
    """P039: agent_json dropped by a closed generated extract-input contract.

    Precondition: at least one generated manifest declares agent routing (the
    ``{{agent-json}}`` placeholder in the extract args) — i.e. it is P029-clean on
    the manifest side. Fires when the generated extract-input contract model
    (``AppInputContract`` in a generated ``_input.py``) subclasses the bare
    ``Input`` base, declares no ``agent_json`` field, and rejects extra fields:
    Pydantic then silently drops the forwarded ``agent_json`` and the extract
    input resolves no credentials (``PipelineContractError`` / 0 assets;
    observed for a BI connector in fleet testing).

    Apps whose contract subclasses the SDK ``*ExtractionInput`` family (which
    declares ``agent_json``) or that set ``allow_unbounded_fields=True`` /
    ``extra="allow"`` are not flagged.
    """
    agent_manifests = [m for m in manifests if _manifest_carries_agent_routing(m)]
    if not agent_manifests:
        return []

    findings: list[Finding] = []
    inspected: set[Path] = set()
    for manifest_path in agent_manifests:
        # The manifest's own contract: beside it, or, for a hyphenated bundle
        # entrypoint, in the snake_case input package dir next to its wire-name
        # dir (``app/generated/usage-stats/manifest.json`` →
        # ``app/generated/usage_stats/_input.py``).  Without the second lookup
        # such an entrypoint fell through to every ``_input.py`` in the app,
        # including other entrypoints' and hand-written ones.  When both exist
        # (an app part-way through regenerating), both are inspected: the
        # snake_case one is what imports, and a stale wire-name copy must not
        # hide it.  For a hyphen-free name the two paths are the same file,
        # which ``inspected`` deduplicates.
        entry_dir = manifest_path.parent
        own = [
            p
            for p in (
                entry_dir / "_input.py",
                entry_dir.parent / entry_dir.name.replace("-", "_") / "_input.py",
            )
            if p.is_file()
        ]
        candidates = own or sorted((root / "app").rglob("_input.py"))
        for input_py in candidates:
            if input_py in inspected:
                continue
            inspected.add(input_py)
            try:
                rel = str(input_py.relative_to(root))
            except ValueError:
                rel = str(input_py)
            for lineno, unsafe, name in _generated_input_contract_findings(
                input_py, rel
            ):
                if not unsafe:
                    continue
                findings.append(
                    Finding(
                        rule_id=RULE_P039,
                        file=rel,
                        line=lineno,
                        column=1,
                        message=(
                            f"{rel}:{lineno}: the generated extract-input contract "
                            f"'{name}' subclasses the bare Input base, "
                            "declares no agent_json field, and rejects extra fields — "
                            "so the agent_json the platform forwards in SDR (agent) "
                            "mode is silently dropped by Pydantic. The extract input's "
                            "credential_ref is then None and extraction fails with "
                            "PipelineContractError / 0 assets, even though the manifest "
                            "declares {{agent-json}}. Declare "
                            "agent_json on the contract (in contract/app.pkl, "
                            "regenerated), subclass the SDK ExtractionInput family "
                            "(which declares it), or set allow_unbounded_fields=True."
                        ),
                    )
                )
    return findings


# ── P051: SDR app below the interactive-setup SDK floor ─────────────────────

#: application-sdk floor at which the SDR interactive setup surfaces —
#: ``sdr:test_auth`` / ``sdr:preflight_check`` / ``sdr:fetch_metadata`` — are
#: available on the worker. heracles rejects interactive dispatch below this
#: (its BelowFloorError guard) and the frontend hides the widgets, so an SDR app
#: pinned lower can offer no preflight, test-authentication, or metadata browsing
#: during onboarding.
_SDR_INTERACTIVE_SDK_FLOOR = (3, 30, 0)
_SDR_INTERACTIVE_SDK_FLOOR_STR = "3.30.0"

_SDK_PACKAGE = SDK_DISTRIBUTION


def _check_p051(root: Path) -> list[Finding]:
    """P051: an SDR app must pin application-sdk >= 3.30.0 for interactive setup.

    The SDR interactive surfaces — test authentication, preflight checks, and
    metadata browsing (the ``sdr:*`` worker activities) — first ship in
    application-sdk 3.30.0. heracles rejects interactive dispatch to a worker
    below that floor and the frontend hides the widgets, so an SDR app whose
    ``uv.lock`` resolves application-sdk below 3.30.0 offers none of the
    onboarding experience the customer expects.

    Reads the *locked* version from ``uv.lock`` — the version that actually
    ships — not the pyproject specifier. An unresolvable version (no lock, not in
    it, or unparseable) is left silent: it can't be confirmed below the floor,
    and D-series already governs a missing / unbounded SDK declaration.
    """
    locked = locked_sdk_version(root)
    if locked is None:
        return []
    parsed = parse_version(locked)
    if parsed is None or version_reached(_SDR_INTERACTIVE_SDK_FLOOR, parsed):
        return []
    return [
        Finding(
            rule_id=RULE_P051,
            file="uv.lock",
            line=1,
            column=1,
            message=(
                f"uv.lock resolves {_SDK_PACKAGE} to {locked}, below the "
                f"{_SDR_INTERACTIVE_SDK_FLOOR_STR} floor at which the SDR interactive "
                "setup surfaces — test authentication, preflight checks, and metadata "
                "browsing (the sdr:* worker activities) — are available. Heracles "
                "rejects interactive dispatch to a worker below this floor and the "
                "frontend hides the widgets, so onboarding this app in a self-deployed "
                "runtime offers none of them. Raise the "
                f"{_SDK_PACKAGE} pin to >= {_SDR_INTERACTIVE_SDK_FLOOR_STR} in "
                "pyproject.toml and re-lock (uv lock), then redeploy the SDR worker on "
                "the new image."
            ),
        )
    ]


# ── P075: SDR setup form hides the interactive widgets in agent mode ────────

#: The radio whose ``"agent"`` value selects SDR extraction in a setup form, and
#: the value itself. A form carries an SDR branch when one of its ``anyOf``
#: entries pins this property to this value.
_EXTRACTION_METHOD = "extraction-method"
_AGENT_MODE = "agent"

#: Stand-in mode for a form whose only extraction-method branch is the agent
#: one: no ``anyOf`` entry carries it, so it sees exactly the ungated properties.
_NO_BRANCH_MODE = "\x00no-branch"

#: ``ui.widget`` of the SDR credential collector (contract ``AgentSelector``).
_AGENT_WIDGET = "agent"

#: ``ui.widget`` values of the preflight widget (contract ``SageV2`` / legacy
#: ``Sage``), lower-cased.
_PREFLIGHT_WIDGETS = frozenset({"sage", "sagev2"})

#: ``ui.widget`` values (lower-cased) of the interactive metadata filter trees
#: the frontend fills by browsing the source (``/workflows/v1/metadata``). An
#: allowlist, not a ``"tree" in widget`` match: a widget not named here is never
#: treated as a filter tree, so an unknown widget can only make P075 quieter.
#: The composite ``AssetSelection`` widget is deliberately absent: it carries
#: its filters as nested per-condition ``properties`` whose default rendering
#: lives in the frontend component, so the form alone cannot say whether agent
#: mode keeps a tree there.
_FILTER_TREE_WIDGETS = frozenset(
    {"sqltree", "apitree", "apitreeselect", "tableautreeselector"}
)


def _branch_mode(branch: object) -> str | None:
    """The ``extraction-method`` value an ``anyOf`` entry pins, if any."""
    if not isinstance(branch, dict):
        return None
    pinned = branch.get("properties")
    if not isinstance(pinned, dict):
        return None
    method = pinned.get(_EXTRACTION_METHOD)
    if isinstance(method, dict) and "const" in method:
        return str(method["const"])
    return None


def _branch_required(branch: object) -> list[str]:
    if not isinstance(branch, dict):
        return []
    required = branch.get("required")
    if not isinstance(required, list):
        return []
    return [name for name in required if isinstance(name, str)]


def _widget(ui: dict) -> str:
    widget = ui.get("widget")
    return widget if isinstance(widget, str) else ""


class _SetupForm:
    """One generated setup form, read the way the frontend renders it.

    Mirrors the frontend's form rules (``formBlock.vue`` ``isImplied`` and
    ``getMatchingCondition``):

    * a property listed in ANY ``anyOf`` ``required`` set is hidden unless a
      branch matching the form state lists it; and
    * a ``type: "conditional"`` property takes the FIRST condition that matches
      the form state, and that condition's ``ui`` replaces its own.

    Only the ``extraction-method`` value is known statically. A condition on any
    other property (or a ``filter`` / lab-flag condition) *may* match, so every
    rendering it allows is kept; an ``extraction-method`` condition for the mode
    under test always matches and ends the search. A widget therefore counts as
    rendered in a mode when SOME form state renders it there — the lenient
    reading, so a state the rule cannot evaluate can only keep it quiet.
    """

    def __init__(self, properties: dict, branches: list) -> None:
        self.properties = properties
        self.branches = branches
        self.gated = {name for b in branches for name in _branch_required(b)}
        modes = {_branch_mode(b) for b in branches}
        non_agent = sorted(m for m in modes if m is not None and m != _AGENT_MODE)
        self.non_agent_modes = non_agent or [_NO_BRANCH_MODE]

    def uis(self, name: str, mode: str | None) -> list[dict]:
        """Every ``ui`` block the frontend may render for *name* in *mode*.

        *mode* ``None`` returns the declared (base) ``ui`` only.
        """
        prop = self.properties.get(name)
        if not isinstance(prop, dict):
            return []
        declared = prop.get("ui")
        base: dict = declared if isinstance(declared, dict) else {}
        conditions = prop.get("conditions")
        if (
            mode is None
            or prop.get("type") != "conditional"
            or not isinstance(conditions, list)
        ):
            return [base]
        possible: list[dict] = []
        for cond in conditions:
            if not isinstance(cond, dict):
                continue
            cond_ui = cond.get("ui")
            override: dict = cond_ui if isinstance(cond_ui, dict) else base
            if "filter" not in cond and cond.get("property") == _EXTRACTION_METHOD:
                if str(cond.get("value")) == mode:
                    possible.append(override)
                    return possible
                continue
            possible.append(override)
        possible.append(base)
        return possible

    def renderings(self, name: str, mode: str) -> list[dict]:
        """The ``ui`` blocks *name* may be rendered with when ``extraction-method``
        is *mode*; empty when the frontend never renders it in that mode.

        A gated property renders when a branch for *mode* lists it, or a branch
        that pins no ``extraction-method`` at all (one keyed on another input,
        such as ``enable-lineage``), which may match in any mode.
        """
        if name in self.gated and not any(
            name in _branch_required(b)
            for b in self.branches
            if _branch_mode(b) in (None, mode)
        ):
            return []
        return [ui for ui in self.uis(name, mode) if ui.get("hidden") is not True]

    def renders_as(self, name: str, mode: str, widgets: frozenset[str]) -> bool:
        """Whether *name* may be rendered in *mode* with one of *widgets*."""
        return any(_widget(ui).lower() in widgets for ui in self.renderings(name, mode))


def _sdr_setup_forms(root: Path) -> list[tuple[Path, _SetupForm]]:
    """Every generated setup form under ``app/generated/`` with an agent branch.

    These are the files the app serves as its setup form and the frontend
    renders. Manifests, credential templates and any form without an
    ``extraction-method: "agent"`` branch are skipped: the rule asks what the
    agent branch renders, so a form without one has nothing to check.
    """
    generated = root / "app" / "generated"
    if not generated.is_dir():
        return []
    forms: list[tuple[Path, _SetupForm]] = []
    for path in sorted(generated.rglob("*.json")):
        if path.name == "manifest.json":
            continue
        try:
            data = msgspec.json.decode(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, msgspec.DecodeError):
            continue
        config = data.get("config") if isinstance(data, dict) else None
        if not isinstance(config, dict):
            continue
        properties = config.get("properties")
        branches = config.get("anyOf")
        if not isinstance(properties, dict) or not isinstance(branches, list):
            continue
        if not any(_branch_mode(b) == _AGENT_MODE for b in branches):
            continue
        forms.append((path, _SetupForm(properties, branches)))
    return forms


def _is_miner_form(path: Path, root: Path) -> bool:
    """A query-history (miner) form: its path under app/generated names a miner."""
    try:
        rel = path.relative_to(root / "app" / "generated")
    except ValueError:
        rel = path
    return "miner" in rel.as_posix().lower()


def _property_line(path: Path, name: str) -> int:
    """1-based line of ``"<name>": {`` in the form, or 1 if it is not found."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return 1
    needle = f'"{name}": {{'
    for index, line in enumerate(lines, start=1):
        if line.strip().startswith(needle):
            return index
    return 1


_AGENT_RULE_HINT = (
    'the UIRule whose whenInputs is { ["extraction-method"] = "agent" } in the '
    "contract's uiConfig.rules"
)
_REGENERATE_HINT = (
    "then regenerate app/generated/ with the repo's own generate task (never "
    "hand-edit the generated JSON) and ship the regenerated form in the app image."
)


def _p075_test_auth(form: _SetupForm) -> tuple[str, str] | None:
    # The base ui, and every ui an agent-mode condition may swap in: a
    # conditional input whose agent condition supplies the agent widget is
    # still the agent credential widget.
    agents = [
        n
        for n in form.properties
        if any(
            _widget(ui) == _AGENT_WIDGET
            for ui in (*form.uis(n, None), *form.uis(n, _AGENT_MODE))
        )
    ]
    shown = [n for n in agents if form.renderings(n, _AGENT_MODE)]
    if not shown:
        if agents:
            names = ", ".join(f"'{n}'" for n in agents)
            return (
                agents[0],
                f"the agent credential widget ({names}) is not rendered in agent mode, "
                "so there is nothing to test credentials from. Add it to the required "
                f"list of {_AGENT_RULE_HINT}",
            )
        return (
            _EXTRACTION_METHOD,
            "the form has an agent branch but no agent credential widget "
            '(ui.widget: "agent"). Declare an AgentSelector input (for example '
            '["agent-json"] = new AgentSelector { allowTestAuthentication = true ... }) '
            f"and add it to the required list of {_AGENT_RULE_HINT}",
        )
    missing = [
        n
        for n in shown
        if not any(
            ui.get("showTestAuthentication") is True
            for ui in form.renderings(n, _AGENT_MODE)
        )
    ]
    if not missing:
        return None
    names = ", ".join(f"'{n}'" for n in missing)
    return (
        missing[0],
        f"the agent credential widget {names} does not set "
        "ui.showTestAuthentication: true, so the frontend shows no Test Authentication "
        "button and the customer saves SDR credentials untested. Set "
        f"allowTestAuthentication = true on the {names} AgentSelector in the contract",
    )


def _p075_preflight(form: _SetupForm) -> tuple[str, str] | None:
    if any(
        form.renders_as(n, _AGENT_MODE, _PREFLIGHT_WIDGETS) for n in form.properties
    ):
        return None
    declared = [
        n
        for n in form.properties
        if any(
            _widget(ui).lower() in _PREFLIGHT_WIDGETS
            for mode in (None, *form.non_agent_modes)
            for ui in form.uis(n, mode)
        )
    ]
    if not declared:
        return (
            _EXTRACTION_METHOD,
            "the form declares no preflight widget (SageV2), so agent mode runs no "
            "preflight check before the customer saves the workflow. Declare one (for "
            'example ["preflight-check"] = new SageV2 { checks { ... } }) and add it to '
            f"the required list of {_AGENT_RULE_HINT}",
        )
    name = declared[0]
    agent_uis = form.uis(name, _AGENT_MODE)
    if form.renderings(name, _AGENT_MODE) or not any(
        _widget(ui).lower() in _PREFLIGHT_WIDGETS for ui in agent_uis
    ):
        agent_widget = _widget(agent_uis[0]) if agent_uis else ""
        how = (
            'delete the Condition { property = "extraction-method"; value = '
            f"\"agent\" ... }} on '{name}' that renders it as "
            f"'{agent_widget or 'a text input'}' instead of the preflight widget"
        )
    else:
        how = f"add '{name}' to the required list of {_AGENT_RULE_HINT}"
    return (
        name,
        f"the preflight widget '{name}' is declared but not rendered in agent mode, so "
        "the customer gets no preflight result before saving an SDR workflow. To fix, "
        f"{how}",
    )


def _non_agent_filter_trees(form: _SetupForm) -> dict[str, str]:
    """Filter-tree properties some non-agent mode renders, with the tree widget."""
    trees: dict[str, str] = {}
    for mode in form.non_agent_modes:
        for name in form.properties:
            for ui in form.renderings(name, mode):
                if _widget(ui).lower() in _FILTER_TREE_WIDGETS:
                    trees.setdefault(name, _widget(ui))
    return trees


def _p075_metadata_fix(
    hidden: list[str], downgraded: list[tuple[str, str, str]]
) -> str:
    parts: list[str] = []
    if downgraded:
        listed = "; ".join(
            f"'{n}' ({w} -> {aw or 'text input'})" for n, w, aw in downgraded
        )
        parts.append(
            f"agent mode swaps the filter tree for a plain input: {listed}. In the "
            'contract, delete the Condition { property = "extraction-method"; '
            'value = "agent" ... } from each ConditionalInput\'s conditions so the tree '
            "widget renders in agent mode too"
        )
    if hidden:
        names = ", ".join(f"'{n}'" for n in hidden)
        parts.append(
            f"agent mode does not render the filter tree {names}. Add it to the "
            f"required list of {_AGENT_RULE_HINT}"
        )
    return "; ".join(parts)


def _p075_metadata(form: _SetupForm) -> tuple[str, str] | None:
    hidden: list[str] = []
    downgraded: list[tuple[str, str, str]] = []
    for name, widget in _non_agent_filter_trees(form).items():
        shown = form.renderings(name, _AGENT_MODE)
        if not shown:
            hidden.append(name)
        elif not form.renders_as(name, _AGENT_MODE, _FILTER_TREE_WIDGETS):
            downgraded.append((name, widget, _widget(shown[0])))
    if not hidden and not downgraded:
        return None
    anchor = downgraded[0][0] if downgraded else hidden[0]
    return (
        anchor,
        "the include/exclude metadata filter that non-agent modes offer as a browsable "
        "tree is not offered in agent mode, so the customer hand-types a regex filter "
        "with no way to see what it selects. " + _p075_metadata_fix(hidden, downgraded),
    )


def _p075_contract_suppression(root: Path) -> str | None:
    """The justification of a ``// conformance: ignore[P075] <reason>`` directive
    in the app's contract, or ``None``.

    P075 anchors on generated JSON, which can hold no comment, and the generated
    line does not map back to a contract line. So the directive lives in the
    contract (any ``contract/**/*.pkl``, on a line of its own) and covers every
    P075 finding of the app. It must name P075 explicitly: a bare
    ``ignore`` with no rule list is a line-level directive for other rules and
    is not read as an app-wide P075 exemption.
    """
    for path in contract_files(root):
        try:
            source = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for directive in _parse_pkl_directives(source).values():
            if (
                directive.comment_only
                and directive.rule_ids is not None
                and RULE_P075 in directive.rule_ids
            ):
                return directive.justification
    return None


_P075_SUPPRESS_HINT = (
    "Suppress, for a deliberate exception only, with a line "
    f"'// conformance: ignore[{RULE_P075}] <reason>' in the contract "
    "(contract/*.pkl): it covers every P075 finding of the app"
)


_P075_WIDGET_LABELS = (
    ("Test Authentication", _p075_test_auth),
    ("preflight check", _p075_preflight),
    ("metadata filter tree", _p075_metadata),
)


def _check_p075(root: Path) -> list[Finding]:
    """P075: an SDR setup form must expose the interactive widgets in agent mode.

    For every generated setup form with an ``extraction-method: "agent"``
    branch, agent mode must render:

    * **Test Authentication** — the agent credential widget
      (``ui.widget: "agent"``, contract ``AgentSelector``) sets
      ``ui.showTestAuthentication: true`` (``allowTestAuthentication = true``).
    * **a preflight check** — a ``sage`` / ``sageV2`` widget the agent branch
      renders. Miner (query-history) forms are exempt: the agent miner's
      preflight is not yet proven to run the miner's checks rather than the
      crawler's over the SDR dispatch.
    * **the metadata filter trees** — every ``sqltree`` / ``apitree`` / ...
      filter a non-agent mode renders is rendered in agent mode, still as a
      tree. A form whose non-agent modes render no filter tree (miners, a
      connector filtered by text inputs) has nothing to keep and passes; the
      composite ``AssetSelection`` widget is not evaluated (see
      ``_FILTER_TREE_WIDGETS``).

    One finding per form per missing widget, anchored at the property it names.
    """
    findings: list[Finding] = []
    forms = _sdr_setup_forms(root)
    justification = _p075_contract_suppression(root) if forms else None
    for path, form in forms:
        try:
            rel_str = str(path.relative_to(root))
        except ValueError:
            rel_str = str(path)
        miner = _is_miner_form(path, root)
        for label, check in _P075_WIDGET_LABELS:
            if miner and check is _p075_preflight:
                continue
            problem = check(form)
            if problem is None:
                continue
            anchor, detail = problem
            findings.append(
                Finding(
                    rule_id=RULE_P075,
                    file=rel_str,
                    line=_property_line(path, anchor),
                    column=1,
                    message=(
                        f'{rel_str}: the SDR (extraction-method "agent") setup form '
                        f"has no {label} — {detail}; {_REGENERATE_HINT} "
                        f"{_P075_SUPPRESS_HINT}."
                    ),
                    suppressed=justification is not None,
                    suppression_justification=justification,
                )
            )
    return findings


def scan_all(paths: list[Path], root: Path) -> list[Finding]:
    """Check the SDR-readiness rules (P029, P030, P037–P039, P042, P051, P075).

    Parameters
    ----------
    paths:
        Python source files to inspect (as returned by :func:`discover`).
        These are the files checked by P030/P042 for a ``self.upload(`` or
        ``self.upload_refs(`` call /
        upload-bridge shape, by P037 for the credential-resolution shape, by
        P038 for the object-store prefix rooting.
    root:
        Repo root — used to locate ``atlan.yaml`` and ``app/generated/`` (P039
        also inspects the generated ``_input.py`` contract models; P075 reads
        the generated setup forms).
    """
    if not is_sdr_app(root):
        return []

    manifests = _discover_manifests(root)

    findings: list[Finding] = []
    findings.extend(_check_p029(manifests, root))
    if _app_has_publish_stage(manifests):
        findings.extend(_check_p030(paths, root))
    findings.extend(_check_p037(paths, root))
    findings.extend(_check_p038(paths, root))
    findings.extend(_check_p039(manifests, root))
    findings.extend(_check_p051(root))
    findings.extend(_check_p075(root))
    return findings


main = make_cli_main(
    scan_all=scan_all,
    description=(
        "SDR-readiness checks — manifest agent_json slot (P029), "
        "upload call presence / no-op bridge stubs (P030), agent-aware "
        "credential resolution (P037), object-store prefix rooting (P038), "
        "agent_json input-contract consumption (P039), interactive-setup "
        "SDK floor (P051), and agent-mode interactive setup widgets (P075)."
    ),
)

if __name__ == "__main__":
    sys.exit(main())
