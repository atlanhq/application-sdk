"""Tests for P074 AppNameNotDerived (FND-6324, ADR-0026).

The registered-App-name half is in ``test_app_name_alignment.py`` (formerly
P025); the frozen ``{app_name}`` literal in ``test_app_name_placeholder.py``
(formerly O005); placeholders in generated artifacts in
``test_generated_freshness.py`` (formerly K009). This file covers the rest: the
marketplace name, the generated manifests (including the K013 cases), the env,
Dockerfile and tests workflow, log calls, and the runner wiring.
"""

from __future__ import annotations

from pathlib import Path
from textwrap import dedent

import msgspec
import pytest

from conformance.suite import runner
from conformance.suite.checks import app_identity
from conformance.suite.checks.app_identity._derivation import (
    SYSTEM_WORKFLOW_TYPES,
    marketplace_name_problem,
    workflow_type_ok,
)
from conformance.suite.rules import get_rule
from conformance.suite.schema.disposition import EnforcementTier, RuleScope

_PKL = dedent("""\
    amends "@app-contract-toolkit/App.pkl"

    name = "{name}"
""")


def _repo(
    tmp_path: Path,
    *,
    name: str = "mysql",
    pkl: str | None = None,
    files: dict[str, str] | None = None,
) -> Path:
    (tmp_path / "atlan.yaml").write_text(f"name: {name}\n", encoding="utf-8")
    contract = tmp_path / "contract"
    contract.mkdir(exist_ok=True)
    (contract / "app.pkl").write_text(
        pkl if pkl is not None else _PKL.format(name=name), encoding="utf-8"
    )
    for rel, content in (files or {}).items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return tmp_path


def _node(
    workflow_type: str | None,
    app_name: str,
    task_queue: str | None,
) -> dict:
    inputs: dict = {"app_name": app_name, "args": {"app_name": app_name}}
    if workflow_type is not None:
        inputs["workflow_type"] = workflow_type
    if task_queue is not None:
        inputs["task_queue"] = task_queue
    return {"app_name": app_name, "inputs": inputs}


def _manifest(root: Path, rel: str, dag: dict) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        msgspec.json.format(msgspec.json.encode({"dag": dag}), indent=2).decode(),
        encoding="utf-8",
    )


def _scan(root: Path) -> list:
    return [
        f
        for f in app_identity.scan_all(app_identity.discover(root), root)
        if f.rule_id == "P074"
    ]


def _active(root: Path) -> list:
    return [f for f in _scan(root) if not f.suppressed]


_PUBLISH = _node("PublishWorkflow", "publish", "atlan-publish-{deployment_name}")


# ---------------------------------------------------------------------------
# Rule and table
# ---------------------------------------------------------------------------


def test_rule_is_blocking_app_scoped_and_replaces_four_rules() -> None:
    rule = get_rule("P074")
    assert rule.tier is EnforcementTier.BLOCK
    assert rule.scope is RuleScope.APP
    for old in ("P025", "K009", "K013", "O005"):
        assert get_rule(old).superseded_by == "P074", old


def test_seven_system_workflow_types_are_the_only_exemptions() -> None:
    assert SYSTEM_WORKFLOW_TYPES == {
        "PublishWorkflow",
        "QueryIntelligenceWorkflow",
        "LineageWorkflow",
        "KeifuWorkflow",
        "NotificationWorkflow",
        "PowerQueryParserApp",
        "PopularityWorkflow",
    }
    assert not workflow_type_ok("x", "FivetranWorkflow")


@pytest.mark.parametrize(
    ("name", "ok"),
    [
        ("mysql", True),
        ("azure-data-factory", True),
        ("s3", True),
        ("atlan-auth", False),
        ("csa-uber-app", False),
        ("Cosmos", False),
        ("my_app", False),
        ("-x", False),
    ],
)
def test_marketplace_name_shape(name: str, ok: bool) -> None:
    assert (marketplace_name_problem(name) is None) is ok


@pytest.mark.parametrize(
    ("workflow_type", "ok"),
    [
        ("mysql", True),
        ("mysql:extract-lineage", True),
        ("PublishWorkflow", True),
        ("power-bi-app:extract", False),
        ("mysql:Extract", False),
        ("mysql:", False),
        ("MysqlWorkflow", False),
        ("mysqlx:extract", False),
    ],
)
def test_workflow_type_formula(workflow_type: str, ok: bool) -> None:
    assert workflow_type_ok("mysql", workflow_type) is ok


# ---------------------------------------------------------------------------
# No-ops
# ---------------------------------------------------------------------------


def test_repo_without_a_contract_or_atlan_yaml_is_a_noop(tmp_path: Path) -> None:
    (tmp_path / ".env.example").write_text("ATLAN_APPLICATION_NAME=other\n")
    assert _scan(tmp_path) == []


def test_conforming_app_is_clean(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        name="metabase",
        files={
            ".env.example": "ATLAN_APPLICATION_NAME=metabase\n",
            "Dockerfile": "FROM x\nENV ATLAN_APPLICATION_NAME=metabase\n",
            ".github/workflows/tests.yaml": (
                "jobs:\n  t:\n    with:\n      app-name: metabase\n"
                "      app-image-name: atlan-metabase-app\n"
            ),
            "app/connector.py": (
                "from application_sdk.app import App\n"
                "class MetabaseApp(App):\n"
                '    name = "metabase"\n'
            ),
        },
    )
    _manifest(
        root,
        "app/generated/manifest.json",
        {
            "extract": _node(
                "metabase:extract-metadata",
                "metabase",
                "atlan-metabase-{deployment_name}",
            ),
            "publish": _PUBLISH,
            "qi": _node(
                "QueryIntelligenceWorkflow",
                "query-intelligence",
                "atlan-query-intelligence-{deployment_name}",
            ),
            "branch": _node(None, "automation-engine", None),
        },
    )
    assert _scan(root) == []


# ---------------------------------------------------------------------------
# Marketplace name
# ---------------------------------------------------------------------------


def test_malformed_marketplace_name_is_one_finding_on_the_contract(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, name="atlan-auth")
    _manifest(
        root,
        "app/generated/manifest.json",
        {"extract": _node("atlan-auth:sync", "atlan-auth", "atlan-atlan-auth-x")},
    )
    findings = _active(root)
    assert len(findings) == 1
    finding = findings[0]
    assert finding.file == "contract/app.pkl"
    assert finding.line == 3
    assert "'auth'" in finding.message


def test_marketplace_name_falls_back_to_atlan_yaml_without_a_contract(
    tmp_path: Path,
) -> None:
    (tmp_path / "atlan.yaml").write_text("# banner\nname: csa-uber-app\n")
    findings = _active(tmp_path)
    assert [(f.file, f.line) for f in findings] == [("atlan.yaml", 2)]


def test_contract_name_wins_over_a_stale_atlan_yaml(tmp_path: Path) -> None:
    """atlan.yaml is generated from the contract: when they disagree, the
    contract's name is the one every other name is compared with."""
    root = _repo(
        tmp_path,
        name="metabase",
        files={
            "app/connector.py": (
                "from application_sdk.app import App\n"
                "class MetabaseApp(App):\n"
                '    name = "metabase"\n'
            )
        },
    )
    (root / "atlan.yaml").write_text("name: powerbi\n")
    _manifest(
        root,
        "app/generated/manifest.json",
        {"extract": _node("metabase", "metabase", "atlan-metabase-x")},
    )
    # Everything follows the contract; only the stale atlan.yaml is reported.
    (finding,) = _active(root)
    assert finding.discriminator == "atlan-yaml-name"
    assert finding.file == "contract/app.pkl"
    assert "'powerbi'" in finding.message
    assert "'metabase'" in finding.message
    (root / "atlan.yaml").write_text("name: metabase\n")
    (root / "contract/app.pkl").write_text(_PKL.format(name="new-metabase"))
    findings = [f for f in _active(root) if f.discriminator != "atlan-yaml-name"]
    assert findings
    assert all("new-metabase" in f.message for f in findings)


def test_contract_only_repo_is_checked(tmp_path: Path) -> None:
    """No atlan.yaml: the contract still declares the name, so the derived
    checks run, the formerly-K013 one included."""
    root = _repo(tmp_path, name="myapp")
    (root / "atlan.yaml").unlink()
    _manifest(
        root,
        "app/generated/manifest.json",
        {"qi": _node("QueryIntelligenceWorkflow", "automation-engine", "q")},
    )
    (finding,) = _active(root)
    assert "'query-intelligence' runs it" in finding.message


def test_contract_without_a_literal_name_falls_back_to_atlan_yaml(
    tmp_path: Path,
) -> None:
    """A bundle's ``name = Bundle.name`` is not a literal: the name comes from
    atlan.yaml, but findings stay on the contract's name line, where a
    suppression survives regeneration."""
    root = _repo(
        tmp_path,
        name="csa-uber-app",
        pkl='amends "@app-contract-toolkit/App.pkl"\n\nname = base.name\n',
    )
    (finding,) = _active(root)
    assert (finding.file, finding.line) == ("contract/app.pkl", 3)
    assert finding.discriminator == "marketplace-name"
    assert "'csa-uber-app'" in finding.message


@pytest.mark.parametrize("line", ['name: ""\n', "name:\n", "name: ''  # todo\n"])
def test_empty_marketplace_name_in_atlan_yaml_is_flagged(
    tmp_path: Path, line: str
) -> None:
    (tmp_path / "atlan.yaml").write_text(line)
    (finding,) = _active(tmp_path)
    assert finding.discriminator == "marketplace-name"
    assert "it is empty" in finding.message


def test_empty_marketplace_name_in_the_contract_is_flagged(tmp_path: Path) -> None:
    root = _repo(tmp_path, name="mysql", pkl=_PKL.format(name=""))
    (finding,) = _active(root)
    assert finding.file == "contract/app.pkl"
    assert "it is empty" in finding.message


def test_contract_suppression_naming_the_m5_issue_is_honoured(tmp_path: Path) -> None:
    pkl = dedent("""\
        amends "@app-contract-toolkit/App.pkl"

        // conformance: ignore[P074] FND-6332 switches over in its pinned release
        name = "Cosmos"
    """)
    root = _repo(tmp_path, name="Cosmos", pkl=pkl)
    findings = _scan(root)
    assert len(findings) == 1
    assert findings[0].suppressed
    assert "FND-6332" in (findings[0].suppression_justification or "")


# ---------------------------------------------------------------------------
# Manifests: the app's own nodes
# ---------------------------------------------------------------------------


def test_class_derived_workflow_type_is_flagged_with_the_canonical_value(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, name="powerbi")
    _manifest(
        root,
        "app/generated/manifest.json",
        {
            "extract": _node(
                "power-bi-app:extract", "powerbi", "atlan-powerbi-{deployment_name}"
            )
        },
    )
    (finding,) = _active(root)
    assert finding.file == "contract/app.pkl"
    assert finding.discriminator == "app/generated/manifest.json:extract:workflow-type"
    assert "'powerbi:extract'" in finding.message


def test_pascal_case_own_workflow_type_is_flagged(tmp_path: Path) -> None:
    root = _repo(tmp_path, name="fivetran")
    _manifest(
        root,
        "app/generated/manifest.json",
        {
            "x": _node(
                "FivetranWorkflow", "fivetran", "atlan-fivetran-{deployment_name}"
            )
        },
    )
    (finding,) = _active(root)
    assert "workflow type 'FivetranWorkflow'" in finding.message


def test_system_app_keeps_its_declared_workflow_type(tmp_path: Path) -> None:
    root = _repo(tmp_path, name="lineage")
    _manifest(
        root,
        "app/generated/manifest.json",
        {"extract": _node("LineageWorkflow", "lineage", "atlan-lineage-x")},
    )
    assert _scan(root) == []


def test_one_tile_step_name_is_the_app(tmp_path: Path) -> None:
    root = _repo(tmp_path, name="qlik")
    _manifest(
        root,
        "app/generated/manifest.json",
        {"extract": _node("qlik", "qlik-sense", "atlan-qlik-x")},
    )
    (finding,) = _active(root)
    assert "step name (app_name) 'qlik-sense'" in finding.message
    assert "so 'qlik'" in finding.message


def test_multi_tile_step_name_is_app_dash_tile(tmp_path: Path) -> None:
    root = _repo(tmp_path, name="powerbi")
    _manifest(
        root,
        "app/generated/crawler/manifest.json",
        {"extract": _node("powerbi:crawler", "powerbi-crawler", "atlan-powerbi-x")},
    )
    _manifest(
        root,
        "app/generated/miner/manifest.json",
        {
            "extract": _node("powerbi:miner", "powerbi-miner", "atlan-powerbi-x"),
            "lineage": _node("powerbi:miner", "power-bi-app", "atlan-powerbi-x"),
        },
    )
    (finding,) = _active(root)
    assert (
        finding.discriminator == "app/generated/miner/manifest.json:lineage:step-name"
    )
    assert "'powerbi-miner'" in finding.message


def test_tile_named_after_the_app_does_not_repeat_it(tmp_path: Path) -> None:
    root = _repo(tmp_path, name="anomalo")
    _manifest(
        root,
        "app/generated/anomalo/manifest.json",
        {"extract": _node("anomalo:anomalo", "anomalo", "atlan-anomalo-x")},
    )
    _manifest(
        root,
        "app/generated/check-run-sync/manifest.json",
        {
            "extract": _node(
                "anomalo:check-run-sync", "anomalo-anomalo", "atlan-anomalo-x"
            )
        },
    )
    (finding,) = _active(root)
    assert finding.discriminator == (
        "app/generated/check-run-sync/manifest.json:extract:step-name"
    )
    assert "so 'anomalo-check-run-sync'" in finding.message


def test_bundle_with_one_tile_is_a_one_tile_app(tmp_path: Path) -> None:
    root = _repo(tmp_path, name="ssrs")
    _manifest(
        root,
        "app/generated/ssrs/manifest.json",
        {"extract": _node("ssrs", "ssrs", "atlan-ssrs-x")},
    )
    assert _scan(root) == []


@pytest.mark.parametrize("position", ["root", "inputs", "args"])
def test_step_name_is_checked_at_each_position_alone(
    tmp_path: Path, position: str
) -> None:
    root = _repo(tmp_path, name="mysql")
    node = _node("mysql", "mysql", "atlan-mysql-x")
    target = {"root": node, "inputs": node["inputs"], "args": node["inputs"]["args"]}
    target[position]["app_name"] = "my-sql-app"
    _manifest(root, "app/generated/manifest.json", {"extract": node})
    (finding,) = _active(root)
    assert "'my-sql-app'" in finding.message


def test_empty_step_name_is_a_wrong_name_not_a_missing_one(tmp_path: Path) -> None:
    root = _repo(tmp_path, name="mysql")
    node = _node("mysql", "mysql", "atlan-mysql-x")
    node["inputs"]["app_name"] = ""
    _manifest(root, "app/generated/manifest.json", {"extract": node})
    (finding,) = _active(root)
    assert "step name (app_name) ''" in finding.message


@pytest.mark.parametrize(
    ("workflow_type", "task_queue", "kind"),
    [("", "atlan-mysql-x", "workflow-type"), ("mysql", "", "task-queue")],
)
def test_empty_workflow_type_or_task_queue_is_flagged(
    tmp_path: Path, workflow_type: str, task_queue: str, kind: str
) -> None:
    root = _repo(tmp_path, name="mysql")
    _manifest(
        root,
        "app/generated/manifest.json",
        {"extract": _node(workflow_type, "mysql", task_queue)},
    )
    (finding,) = _active(root)
    assert finding.discriminator.endswith(f":{kind}")


def test_task_queue_with_an_empty_deployment_is_flagged(tmp_path: Path) -> None:
    root = _repo(tmp_path, name="mysql")
    _manifest(
        root,
        "app/generated/manifest.json",
        {"extract": _node("mysql", "mysql", "atlan-mysql-")},
    )
    (finding,) = _active(root)
    assert finding.discriminator.endswith(":task-queue")


def test_own_task_queue_must_be_derived(tmp_path: Path) -> None:
    root = _repo(tmp_path, name="azure-data-factory")
    _manifest(
        root,
        "app/generated/manifest.json",
        {
            "extract": _node(
                "azure-data-factory",
                "azure-data-factory",
                "atlan-adf-{deployment_name}",
            )
        },
    )
    (finding,) = _active(root)
    assert "'atlan-azure-data-factory-{deployment_name}'" in finding.message


def test_app_owned_node_on_its_own_queue_under_automation_engine_is_flagged(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, name="connection-delete")
    _manifest(
        root,
        "app/generated/manifest.json",
        {
            "delete": _node(
                "connection-delete", "automation-engine", "atlan-connection-delete-x"
            )
        },
    )
    (finding,) = _active(root)
    assert "so 'connection-delete'" in finding.message


def test_automation_engine_hosted_node_is_another_apps(tmp_path: Path) -> None:
    root = _repo(tmp_path, name="mysql")
    _manifest(
        root,
        "app/generated/manifest.json",
        {
            "branch": _node(None, "automation-engine", None),
            "custom": _node("SomeAeHostedWorkflow", "automation-engine", "some-queue"),
        },
    )
    assert _scan(root) == []


def test_stale_contract_generated_beside_app_generated_is_read(tmp_path: Path) -> None:
    """An app that moved to app/generated/ and left contract/generated/ behind
    still commits the old names there."""
    root = _repo(tmp_path, name="domo")
    _manifest(
        root,
        "app/generated/manifest.json",
        {"extract": _node("domo:extract", "domo", "atlan-domo-x")},
    )
    _manifest(
        root,
        "contract/generated/manifest.json",
        {"extract": _node("domo-app:extract", "domo", "atlan-domo-x")},
    )
    (finding,) = _active(root)
    assert finding.discriminator == (
        "contract/generated/manifest.json:extract:workflow-type"
    )


@pytest.mark.parametrize(
    "content",
    [
        "{not json",
        msgspec.json.encode({"no": "dag"}).decode(),
        msgspec.json.encode({"dag": {"x": 1}}).decode(),
    ],
)
def test_unreadable_manifest_shapes_are_skipped(tmp_path: Path, content: str) -> None:
    root = _repo(tmp_path, name="mysql")
    (root / "app/generated").mkdir(parents=True)
    (root / "app/generated/manifest.json").write_text(content)
    assert _scan(root) == []


# ---------------------------------------------------------------------------
# Manifests: another app's node (formerly K013)
# ---------------------------------------------------------------------------


def test_qi_node_defaulted_to_automation_engine_is_flagged(tmp_path: Path) -> None:
    root = _repo(tmp_path, name="myapp")
    _manifest(
        root,
        "app/generated/manifest.json",
        {
            "extract": _node("myapp:extract", "myapp", "atlan-myapp-x"),
            "qi": _node("QueryIntelligenceWorkflow", "automation-engine", "q"),
        },
    )
    (finding,) = _active(root)
    assert "'qi'" in finding.message
    assert "'query-intelligence' runs it" in finding.message
    assert "QueryIntelligenceNode" in finding.message


def test_every_toolkit_owned_workflow_type_is_covered(tmp_path: Path) -> None:
    expected = {
        "QueryIntelligenceWorkflow": "query-intelligence",
        "PublishWorkflow": "publish",
        "LineageWorkflow": "lineage",
        "PopularityWorkflow": "popularity",
        "NotificationWorkflow": "notification-app",
    }
    root = _repo(tmp_path, name="myapp")
    _manifest(
        root,
        "app/generated/manifest.json",
        {f"n{i}": _node(wt, "automation-engine", "q") for i, wt in enumerate(expected)},
    )
    findings = _active(root)
    assert len(findings) == len(expected)
    for app in expected.values():
        assert any(f"'{app}' runs it" in f.message for f in findings), app


def test_system_queue_disagreeing_with_step_name_is_flagged(tmp_path: Path) -> None:
    root = _repo(tmp_path, name="powercenter")
    _manifest(
        root,
        "app/generated/manifest.json",
        {
            "qi_etl": _node(
                "KeifuWorkflow",
                "atlan-query-intelligence-app",
                "atlan-query-intelligence-production-us-east-1",
            )
        },
    )
    (finding,) = _active(root)
    assert "'query-intelligence' runs it" in finding.message


def test_power_query_parser_queue_maps_to_its_step_name(tmp_path: Path) -> None:
    root = _repo(tmp_path, name="fabric")
    _manifest(
        root,
        "app/generated/manifest.json",
        {
            "parse": _node(
                "PowerQueryParserApp",
                "power-query-parser",
                "atlan-powerquery-parser-{deployment_name}",
            )
        },
    )
    assert _scan(root) == []


def test_bridge_node_in_a_partner_app_is_bridges(tmp_path: Path) -> None:
    """ADR-0026 rule 5: a partner app (altr, bigid) is an app of its own, and
    the ``bridge:bridge`` node in its DAG is bridge's, like a publish node."""
    root = _repo(tmp_path, name="altr")
    _manifest(
        root,
        "app/generated/manifest.json",
        {
            "extract": _node("altr", "altr", "atlan-altr-{deployment_name}"),
            "bridge": _node(
                "bridge:bridge", "bridge", "atlan-bridge-{deployment_name}"
            ),
        },
    )
    assert _scan(root) == []


def test_bridge_node_with_the_partner_step_name_is_misattributed(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, name="altr")
    _manifest(
        root,
        "app/generated/manifest.json",
        {"bridge": _node("bridge:bridge", "altr", "atlan-bridge-{deployment_name}")},
    )
    (finding,) = _active(root)
    assert "'bridge' runs it" in finding.message


def test_lineage_card_step_is_the_app_name(tmp_path: Path) -> None:
    """ADR-0026 rule 4: lineage is a one-tile app (its ``lineage`` entrypoint is
    a UI-less system sub-contract), so its card's step is ``lineage``."""
    root = _repo(tmp_path, name="lineage")
    _manifest(
        root,
        "app/generated/standard-lineage/manifest.json",
        {
            "extract": _node(
                "LineageWorkflow", "standard-lineage", "atlan-lineage-{deployment_name}"
            )
        },
    )
    (finding,) = _active(root)
    assert "so 'lineage'" in finding.message


def test_explicit_step_name_on_a_toolkit_workflow_elsewhere_is_left_alone(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, name="myapp")
    _manifest(
        root,
        "app/generated/manifest.json",
        {"qi": _node("QueryIntelligenceWorkflow", "bespoke-worker", "bespoke-queue")},
    )
    assert _scan(root) == []


# ---------------------------------------------------------------------------
# Env, Dockerfile, tests workflow
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rel", "content", "line"),
    [
        (".env.example", "X=1\nATLAN_APPLICATION_NAME=mongodb\n", 2),
        (".env.example", 'export ATLAN_APPLICATION_NAME="mongodb"  # x\n', 1),
        (".env.example", "APPLICATION_NAME=mongodb\n", 1),
        ("Dockerfile", "FROM x\nENV ATLAN_APPLICATION_NAME=mongodb\n", 2),
        (
            "Dockerfile",
            "FROM x\nENV A=1 \\\n    ATLAN_APPLICATION_NAME=mongodb \\\n",
            3,
        ),
        ("Dockerfile", "FROM x\nENV ATLAN_APPLICATION_NAME mongodb\n", 2),
        (
            ".github/workflows/tests.yaml",
            "jobs:\n  t:\n    env:\n      ATLAN_APPLICATION_NAME: mongodb\n",
            4,
        ),
        (
            ".github/workflows/tests.yaml",
            'jobs:\n  t:\n    with:\n      app-name: "mongodb"  # e2e\n',
            4,
        ),
    ],
)
def test_set_name_other_than_the_app_is_flagged(
    tmp_path: Path, rel: str, content: str, line: int
) -> None:
    root = _repo(tmp_path, name="mongodbatlas", files={rel: content})
    (finding,) = _active(root)
    assert (finding.file, finding.line) == (rel, line)
    assert "'mongodb'" in finding.message
    assert "'mongodbatlas'" in finding.message


@pytest.mark.parametrize(
    ("rel", "content"),
    [
        (".env.example", "ATLAN_APPLICATION_NAME=\n"),
        (".env.example", "# ATLAN_APPLICATION_NAME=other\n"),
        (".env.example", "ATLAN_APPLICATION_NAME=${APP}\n"),
        ("Dockerfile", "ARG ATLAN_APPLICATION_NAME\nENV X=${ATLAN_APPLICATION_NAME}\n"),
        (
            ".github/workflows/tests.yaml",
            "      app-name: ${{ inputs.app }}\n      app-image-name: atlan-x-app\n",
        ),
        ("scripts/local.sh", "ATLAN_APPLICATION_NAME=publish ./run\n"),
    ],
)
def test_unset_references_and_other_files_are_clean(
    tmp_path: Path, rel: str, content: str
) -> None:
    root = _repo(tmp_path, name="dbt", files={rel: content})
    assert _scan(root) == []


@pytest.mark.parametrize("value", ['""', "''"])
def test_empty_tests_app_name_is_flagged(tmp_path: Path, value: str) -> None:
    """An empty env value means unset; an empty app-name input is a wrong one."""
    root = _repo(
        tmp_path,
        name="dbt",
        files={".github/workflows/tests.yaml": f"      app-name: {value}\n"},
    )
    (finding,) = _active(root)
    assert finding.discriminator == ".github/workflows/tests.yaml:app-name"


def test_env_suppression_is_honoured(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        name="generic-miner",
        files={
            ".env.example": (
                "# conformance: ignore[P074] FND-6332 template value, switches over\n"
                "ATLAN_APPLICATION_NAME=your-connector-name\n"
            )
        },
    )
    (finding,) = _scan(root)
    assert finding.suppressed


# ---------------------------------------------------------------------------
# Log calls
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "call",
    [
        'logger.info("x", app_name="other")',
        'self.logger.warning("x", extra={"app_name": "other"})',
        'log.bind(app_name="other").info("x")',
        'logging.error("x", extra={"app_name": "other", "k": 1})',
    ],
)
def test_log_call_passing_app_name_is_flagged(tmp_path: Path, call: str) -> None:
    root = _repo(tmp_path, name="mysql", files={"app/x.py": call + "\n"})
    (finding,) = _active(root)
    assert finding.file == "app/x.py"
    assert "ADR-0026 rule 3" in finding.message


def test_log_call_in_tests_is_checked_too(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        name="mysql",
        files={"tests/test_x.py": 'logger.info("x", app_name="y")\n'},
    )
    assert len(_active(root)) == 1


@pytest.mark.parametrize(
    "call",
    [
        'logger.info("x", app="mysql")',
        'client.info("x", app_name="other")',
        'build(app_name="other")',
        'logger.info("x", extra={"source_app_name": "other"})',
    ],
)
def test_other_calls_are_clean(tmp_path: Path, call: str) -> None:
    root = _repo(tmp_path, name="mysql", files={"app/x.py": call + "\n"})
    assert _scan(root) == []


def test_log_call_suppression_is_honoured(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        name="mysql",
        files={
            "app/x.py": (
                "# conformance: ignore[P074] FND-6332 removed in the switch-over\n"
                'logger.info("x", app_name="other")\n'
            )
        },
    )
    (finding,) = _scan(root)
    assert finding.suppressed


# ---------------------------------------------------------------------------
# System apps' registered names
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("app", "registered", "flagged"),
    [
        ("publish", "PublishWorkflow", False),
        ("query-intelligence", "KeifuWorkflow", False),
        ("popularity", "PopularityWorkflow", False),
        ("snowflake", "PopularityWorkflow", True),
        # The exemption belongs to the type's owner, not to anyone who uses it.
        ("mysql", "PublishWorkflow", True),
        ("lineage", "PublishWorkflow", True),
    ],
)
def test_system_app_may_register_its_exempt_workflow_type(
    tmp_path: Path, app: str, registered: str, flagged: bool
) -> None:
    src = f'from application_sdk.app import App\nclass X(App):\n    name = "{registered}"\n'
    root = _repo(tmp_path, name=app, files={"app/x.py": src})
    assert bool(_active(root)) is flagged


# ---------------------------------------------------------------------------
# Runner wiring
# ---------------------------------------------------------------------------


def test_excluding_contract_turns_the_placeholder_scan_off(tmp_path: Path) -> None:
    """The runner drops excluded paths before the check sees them; without
    ``contract/app.pkl`` among them the placeholder scan does not run, as under
    K009."""
    root = _repo(
        tmp_path, name="mysql", files={"app/generated/x.yaml": "q: {app_name}\n"}
    )
    found = app_identity.scan_all(app_identity.discover(root), root)
    assert [f.file for f in found] == ["app/generated/x.yaml"]
    kept = runner._drop_excluded(app_identity.discover(root), root, ("contract",))
    assert app_identity.scan_all(kept, root) == []


def test_runner_dispatches_p074_from_the_p_series() -> None:
    checks = runner._checks_for_rules({"P074"})
    assert any(c.scan_all is app_identity.scan_all for c in checks)
