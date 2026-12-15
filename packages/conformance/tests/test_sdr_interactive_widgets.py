"""Meta-tests for P075 — SDR setup forms must render the interactive widgets.

P075 reads every generated setup form under ``app/generated/`` that has an
``extraction-method: "agent"`` branch and asks whether agent mode renders:
Test Authentication on the agent credential widget, a preflight widget, and
every metadata filter tree a non-agent mode renders. Visibility follows the
frontend's form rules (``anyOf`` ``required`` gating, first-match
``conditions`` replacing ``ui``).
"""

from __future__ import annotations

import json
from pathlib import Path

from conformance.suite.checks.sdr import scan_all
from conformance.suite.rules import get_rule
from conformance.suite.schema.disposition import EnforcementTier, RuleScope

_SDR_ATLAN_YAML = "self_deployed_runtime: true\nname: my-connector\n"
_NON_SDR_ATLAN_YAML = "self_deployed_runtime: false\nname: my-connector\n"

_TREE = {"widget": "sqltree", "label": "Include Metadata", "sql": "show atlan schemas"}
_TEXT_OVERRIDE = {
    "property": "extraction-method",
    "value": "agent",
    "ui": {"widget": "input", "label": "Include Metadata"},
}


def _props(
    *,
    test_auth: bool | None = True,
    filter_conditions: list[dict] | None = None,
    preflight: bool = True,
    preflight_conditions: list[dict] | None = None,
    agent_widget: bool = True,
) -> dict:
    agent_ui: dict = {"widget": "agent", "label": ""}
    if test_auth is not None:
        agent_ui["showTestAuthentication"] = test_auth
    props: dict = {
        "extraction-method": {"type": "conditional", "ui": {"widget": "radio"}},
        "credential-guid": {"type": "string", "ui": {"widget": "credential"}},
        "include-filter": {"type": "conditional", "ui": dict(_TREE)},
        "exclude-filter": {"type": "conditional", "ui": dict(_TREE)},
    }
    if agent_widget:
        props["agent-json"] = {"type": "object", "ui": agent_ui}
    if filter_conditions is not None:
        props["include-filter"]["conditions"] = filter_conditions
        props["exclude-filter"]["conditions"] = filter_conditions
    if preflight:
        props["preflight-check"] = {
            "type": "conditional" if preflight_conditions else "string",
            "ui": {"widget": "sageV2", "label": ""},
        }
        if preflight_conditions:
            props["preflight-check"]["conditions"] = preflight_conditions
    return props


_DIRECT_REQUIRED = (
    "credential-guid",
    "include-filter",
    "exclude-filter",
    "preflight-check",
)
_AGENT_REQUIRED = ("agent-json", "include-filter", "exclude-filter", "preflight-check")


def _form(
    properties: dict | None = None,
    *,
    direct_required: tuple[str, ...] | None = _DIRECT_REQUIRED,
    agent_required: tuple[str, ...] | None = _AGENT_REQUIRED,
    extra_branches: list[dict] | None = None,
) -> str:
    branches: list[dict] = []
    if direct_required is not None:
        branches.append(
            {
                "properties": {"extraction-method": {"const": "direct"}},
                "required": list(direct_required),
            }
        )
    if agent_required is not None:
        branches.append(
            {
                "properties": {"extraction-method": {"const": "agent"}},
                "required": list(agent_required),
            }
        )
    branches.extend(extra_branches or [])
    config = {"properties": properties or _props(), "anyOf": branches}
    return json.dumps({"id": "x-crawler", "name": "X", "config": config}, indent=2)


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def _p075(root: Path) -> list:
    return [f for f in scan_all([], root) if f.rule_id == "P075"]


def _app(tmp_path: Path, forms: dict[str, str], *, sdr: bool = True) -> Path:
    _write(
        tmp_path,
        {"atlan.yaml": _SDR_ATLAN_YAML if sdr else _NON_SDR_ATLAN_YAML, **forms},
    )
    return tmp_path


# ── registration ─────────────────────────────────────────────────────────────


def test_p075_registered_as_blocking_app_rule() -> None:
    rule = get_rule("P075")
    assert rule.tier is EnforcementTier.BLOCK
    assert rule.scope is RuleScope.APP
    assert rule.category == "sdr-readiness"
    assert "Customer impact:" in rule.rationale


# ── silent paths ─────────────────────────────────────────────────────────────


def test_p075_silent_on_compliant_form(tmp_path: Path) -> None:
    """The mssql crawler shape: test auth on, trees kept, preflight required."""
    root = _app(tmp_path, {"app/generated/crawler/x-crawler.json": _form()})
    assert _p075(root) == []


def test_p075_skips_non_sdr_app(tmp_path: Path) -> None:
    bad = _form(_props(test_auth=None), agent_required=("agent-json",))
    root = _app(tmp_path, {"app/generated/x.json": bad}, sdr=False)
    assert _p075(root) == []


def test_p075_skips_form_without_agent_branch(tmp_path: Path) -> None:
    root = _app(
        tmp_path,
        {"app/generated/x.json": _form(_props(test_auth=None), agent_required=None)},
    )
    assert _p075(root) == []


def test_p075_ignores_manifests_templates_and_bad_json(tmp_path: Path) -> None:
    root = _app(
        tmp_path,
        {
            "app/generated/crawler/x-crawler.json": _form(),
            "app/generated/crawler/manifest.json": json.dumps({"dag": {}}),
            "app/generated/atlan-connectors-x.json": json.dumps(
                {"config": {"properties": {"host": {"ui": {"widget": "input"}}}}}
            ),
            "app/generated/broken.json": "{not json",
        },
    )
    assert _p075(root) == []


def test_p075_silent_when_widgets_are_ungated(tmp_path: Path) -> None:
    """A form whose only extraction-method branch is the agent one renders every
    property no branch gates, in both modes."""
    root = _app(
        tmp_path,
        {
            "app/generated/x.json": _form(
                direct_required=None, agent_required=("agent-json",)
            )
        },
    )
    assert _p075(root) == []


# ── Test Authentication ──────────────────────────────────────────────────────


def test_p075_fires_when_test_authentication_unset(tmp_path: Path) -> None:
    root = _app(tmp_path, {"app/generated/x.json": _form(_props(test_auth=None))})
    findings = _p075(root)
    assert len(findings) == 1
    assert "has no Test Authentication" in findings[0].message
    assert "allowTestAuthentication = true" in findings[0].message
    assert findings[0].file == "app/generated/x.json"


def test_p075_fires_when_test_authentication_false(tmp_path: Path) -> None:
    root = _app(tmp_path, {"app/generated/x.json": _form(_props(test_auth=False))})
    assert ["has no Test Authentication" in f.message for f in _p075(root)] == [True]


def test_p075_fires_when_agent_widget_not_rendered_in_agent_mode(
    tmp_path: Path,
) -> None:
    root = _app(
        tmp_path,
        {
            "app/generated/x.json": _form(
                agent_required=("include-filter", "exclude-filter", "preflight-check"),
                direct_required=(*_DIRECT_REQUIRED, "agent-json"),
            )
        },
    )
    findings = _p075(root)
    assert len(findings) == 1
    assert "is not rendered in agent mode" in findings[0].message


def test_p075_fires_when_agent_branch_has_no_agent_widget(tmp_path: Path) -> None:
    root = _app(
        tmp_path,
        {
            "app/generated/x.json": _form(
                _props(agent_widget=False),
                agent_required=("include-filter", "exclude-filter", "preflight-check"),
            )
        },
    )
    findings = _p075(root)
    assert len(findings) == 1
    assert "no agent credential widget" in findings[0].message


def test_p075_anchors_finding_at_the_property(tmp_path: Path) -> None:
    text = _form(_props(test_auth=None))
    root = _app(tmp_path, {"app/generated/x.json": text})
    (finding,) = _p075(root)
    line = text.splitlines()[finding.line - 1]
    assert line.strip().startswith('"agent-json": {')


# ── preflight ────────────────────────────────────────────────────────────────


def test_p075_fires_when_preflight_missing_from_agent_branch(tmp_path: Path) -> None:
    """The postgres shape: preflight required for direct, not for agent."""
    root = _app(
        tmp_path,
        {
            "app/generated/x.json": _form(
                agent_required=("agent-json", "include-filter", "exclude-filter")
            )
        },
    )
    findings = _p075(root)
    assert len(findings) == 1
    msg = findings[0].message
    assert "has no preflight check" in msg
    assert "add 'preflight-check' to the required list" in msg
    assert '["extraction-method"] = "agent"' in msg


def test_p075_fires_when_agent_condition_swaps_preflight_widget(tmp_path: Path) -> None:
    swap = [
        {"property": "extraction-method", "value": "agent", "ui": {"widget": "input"}}
    ]
    root = _app(
        tmp_path,
        {"app/generated/x.json": _form(_props(preflight_conditions=swap))},
    )
    findings = _p075(root)
    assert len(findings) == 1
    assert "delete the Condition" in findings[0].message
    assert "'input'" in findings[0].message


def test_p075_silent_when_agent_condition_keeps_preflight_widget(
    tmp_path: Path,
) -> None:
    keep = [
        {"property": "extraction-method", "value": "agent", "ui": {"widget": "sageV2"}}
    ]
    root = _app(
        tmp_path, {"app/generated/x.json": _form(_props(preflight_conditions=keep))}
    )
    assert _p075(root) == []


def test_p075_fires_when_form_declares_no_preflight(tmp_path: Path) -> None:
    root = _app(
        tmp_path,
        {
            "app/generated/x.json": _form(
                _props(preflight=False),
                direct_required=("credential-guid", "include-filter", "exclude-filter"),
                agent_required=("agent-json", "include-filter", "exclude-filter"),
            )
        },
    )
    findings = _p075(root)
    assert len(findings) == 1
    assert "declares no preflight widget" in findings[0].message
    assert "new SageV2" in findings[0].message


def test_p075_accepts_legacy_sage_widget(tmp_path: Path) -> None:
    props = _props()
    props["preflight-check"]["ui"]["widget"] = "sage"
    root = _app(tmp_path, {"app/generated/x.json": _form(props)})
    assert _p075(root) == []


def test_p075_miner_form_exempt_from_preflight_not_test_auth(tmp_path: Path) -> None:
    miner = _form(
        _props(test_auth=None),
        direct_required=("preflight-check",),
        agent_required=("agent-json",),
    )
    root = _app(tmp_path, {"app/generated/miner/x-miner.json": miner})
    findings = _p075(root)
    assert len(findings) == 1
    assert "has no Test Authentication" in findings[0].message


# ── metadata filter trees ────────────────────────────────────────────────────


def test_p075_fires_when_agent_condition_swaps_filter_tree(tmp_path: Path) -> None:
    """The postgres shape: an extraction-method "agent" Condition replaces the
    sqltree with a text input."""
    root = _app(
        tmp_path,
        {"app/generated/x.json": _form(_props(filter_conditions=[_TEXT_OVERRIDE]))},
    )
    findings = _p075(root)
    assert len(findings) == 1
    msg = findings[0].message
    assert "has no metadata filter tree" in msg
    assert "'include-filter' (sqltree -> input)" in msg
    assert "'exclude-filter' (sqltree -> input)" in msg
    assert "delete the Condition" in msg


def test_p075_fires_when_filter_tree_not_rendered_in_agent_mode(tmp_path: Path) -> None:
    root = _app(
        tmp_path,
        {
            "app/generated/x.json": _form(
                agent_required=("agent-json", "preflight-check")
            )
        },
    )
    findings = _p075(root)
    assert len(findings) == 1
    assert "does not render the filter tree 'include-filter', 'exclude-filter'" in (
        findings[0].message
    )


def test_p075_silent_when_no_mode_renders_a_filter_tree(tmp_path: Path) -> None:
    props = _props()
    props["include-filter"]["ui"] = {"widget": "input"}
    props["exclude-filter"]["ui"] = {"widget": "input"}
    root = _app(
        tmp_path,
        {
            "app/generated/x.json": _form(
                props, agent_required=("agent-json", "preflight-check")
            )
        },
    )
    assert _p075(root) == []


def test_p075_counts_tree_rendered_through_another_condition(tmp_path: Path) -> None:
    """Base ui hidden, the tree comes from a condition on another property: the
    direct mode can still render it, and the agent override still swaps it."""
    props = _props(
        filter_conditions=[
            _TEXT_OVERRIDE,
            {
                "property": "extract-strategy",
                "value": "information-schema",
                "ui": dict(_TREE),
            },
        ]
    )
    props["include-filter"]["ui"] = {**_TREE, "hidden": True}
    props["exclude-filter"]["ui"] = {**_TREE, "hidden": True}
    root = _app(tmp_path, {"app/generated/x.json": _form(props)})
    findings = _p075(root)
    assert len(findings) == 1
    assert "has no metadata filter tree" in findings[0].message


def test_p075_ignores_filter_conditions(tmp_path: Path) -> None:
    """A $and / $or filter condition cannot be evaluated; it may match, so the
    tree it renders keeps agent mode compliant."""
    cond = {"filter": {"$and": [{"extraction-method": "agent"}]}, "ui": dict(_TREE)}
    root = _app(
        tmp_path, {"app/generated/x.json": _form(_props(filter_conditions=[cond]))}
    )
    assert _p075(root) == []


def test_p075_reports_each_missing_widget_separately(tmp_path: Path) -> None:
    root = _app(
        tmp_path,
        {
            "app/generated/crawler/x-crawler.json": _form(
                _props(test_auth=None, filter_conditions=[_TEXT_OVERRIDE]),
                agent_required=("agent-json", "include-filter", "exclude-filter"),
            )
        },
    )
    messages = [f.message for f in _p075(root)]
    assert len(messages) == 3
    assert any("has no Test Authentication" in m for m in messages)
    assert any("has no preflight check" in m for m in messages)
    assert any("has no metadata filter tree" in m for m in messages)
