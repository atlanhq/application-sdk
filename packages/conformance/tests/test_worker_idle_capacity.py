"""Tests for K034 WorkerIdleCapacityPinned.

The atlan-app chart scales a worker to zero when its queue drains and lets VPA
size its requests. K034 flags the worker's top-level ``deploy.keda`` /
``deploy.vpa`` overrides that turn that off: ``keda.enabled: false``,
``keda.minReplicaCount`` above 0, ``keda.cooldownPeriod`` above 300, and
``vpa.enabled: false`` / ``vpa.updateMode: Off``.
"""

from __future__ import annotations

from pathlib import Path

from conformance.suite.checks.worker_idle_capacity import discover, scan_all
from conformance.suite.rules import get_rule
from conformance.suite.schema.disposition import EnforcementTier, RuleScope
from conformance.suite.schema.findings import Finding

_RULE = "K034"


def _atlan(keda: str = "", vpa: str = "", extra: str = "") -> str:
    return f"name: x\ndeploy:\n  splitDeploymentEnabled: true\n{keda}{vpa}{extra}"


def _scan(
    tmp_path: Path, *, atlan: str | None = None, contract: str | None = None
) -> list[Finding]:
    if contract is not None:
        (tmp_path / "contract").mkdir()
        (tmp_path / "contract" / "app.pkl").write_text(contract, encoding="utf-8")
    if atlan is not None:
        (tmp_path / "atlan.yaml").write_text(atlan, encoding="utf-8")
    return scan_all(discover(tmp_path), tmp_path)


def _active(findings: list[Finding]) -> list[Finding]:
    return [f for f in findings if f.rule_id == _RULE and not f.suppressed]


def _discs(findings: list[Finding]) -> list[str | None]:
    return [f.discriminator for f in _active(findings)]


def test_rule_metadata() -> None:
    rule = get_rule(_RULE)
    assert rule.name == "WorkerIdleCapacityPinned"
    assert rule.tier is EnforcementTier.WARN
    assert rule.scope is RuleScope.APP
    assert rule.category == "contract-toolkit"
    assert rule.autofixable is False


def test_long_cooldown_and_vpa_off_are_flagged_in_hand_written_atlan_yaml(
    tmp_path: Path,
) -> None:
    atlan = _atlan(
        keda="  keda:\n    enabled: true\n    minReplicaCount: 0\n    cooldownPeriod: 3600\n",
        vpa="  vpa:\n    enabled: false\n",
    )
    findings = _active(_scan(tmp_path, atlan=atlan))
    assert [(f.discriminator, f.line) for f in findings] == [
        ("cooldown", 7),
        ("vpa-disabled", 9),
    ]
    assert all(f.file == "atlan.yaml" for f in findings)
    assert "3600 s" in findings[0].message
    assert "generated" not in findings[0].message


def test_keda_disabled_and_pinned_replicas_are_flagged(tmp_path: Path) -> None:
    atlan = _atlan(keda="  keda:\n    enabled: false\n    minReplicaCount: 2\n")
    assert _discs(_scan(tmp_path, atlan=atlan)) == ["keda-disabled", "min-replicas"]


def test_quoted_vpa_update_mode_off_is_flagged(tmp_path: Path) -> None:
    atlan = _atlan(vpa='  vpa:\n    enabled: true\n    updateMode: "Off"\n')
    assert _discs(_scan(tmp_path, atlan=atlan)) == ["vpa-disabled"]


def test_chart_defaults_and_shorter_cooldowns_are_not_flagged(tmp_path: Path) -> None:
    atlan = _atlan(
        keda="  keda:\n    enabled: true\n    minReplicaCount: 0\n    cooldownPeriod: 300\n",
        vpa="  vpa:\n    enabled: true\n    updateMode: Initial\n",
    )
    assert _active(_scan(tmp_path, atlan=atlan)) == []


def test_server_scaling_and_pools_are_out_of_scope(tmp_path: Path) -> None:
    atlan = _atlan(
        extra=(
            "  serverKeda:\n    minReplicaCount: 1\n    cooldownPeriod: 1800\n"
            "  kedaHttpAddOn:\n    enabled: false\n"
            "  workerPools:\n    heavy:\n      keda:\n        minReplicaCount: 1\n"
        )
    )
    assert _active(_scan(tmp_path, atlan=atlan)) == []


def test_keda_outside_deploy_is_not_flagged(tmp_path: Path) -> None:
    atlan = (
        "name: x\nkeda:\n  enabled: false\ndeploy:\n  splitDeploymentEnabled: true\n"
    )
    assert _active(_scan(tmp_path, atlan=atlan)) == []


def test_commented_out_override_is_not_flagged(tmp_path: Path) -> None:
    atlan = _atlan(keda="  keda:\n    # cooldownPeriod: 3600\n    enabled: true\n")
    assert _active(_scan(tmp_path, atlan=atlan)) == []


def test_atlan_yaml_suppression_can_name_one_setting(tmp_path: Path) -> None:
    atlan = _atlan(
        keda=(
            "  keda:\n"
            "    # conformance: ignore[K034:cooldown] long-lived session cache\n"
            "    cooldownPeriod: 3600\n"
        ),
        vpa="  vpa:\n    enabled: false\n",
    )
    findings = [f for f in _scan(tmp_path, atlan=atlan) if f.rule_id == _RULE]
    by_disc = {f.discriminator: f for f in findings}
    assert by_disc["cooldown"].suppressed
    assert by_disc["cooldown"].suppression_justification
    assert not by_disc["vpa-disabled"].suppressed


_CONTRACT_HEAD = 'amends "@app-contract-toolkit/App.pkl"\n\nname = "x"\n\n'


def test_contract_override_is_flagged_at_the_source(tmp_path: Path) -> None:
    contract = (
        _CONTRACT_HEAD + "deploy = new DeployConfig {\n"
        "  keda {\n"
        "    cooldownPeriod = 3600\n"
        "  }\n"
        "}\n"
    )
    atlan = _atlan(keda="  keda:\n    cooldownPeriod: 3600\n")
    findings = _active(_scan(tmp_path, atlan=atlan, contract=contract))
    assert [(f.file, f.line, f.discriminator) for f in findings] == [
        ("contract/app.pkl", 7, "cooldown")
    ]


def test_contract_one_line_block_flags_only_the_override(tmp_path: Path) -> None:
    contract = (
        _CONTRACT_HEAD + "deploy = new DeployConfig {\n"
        "  keda { minReplicaCount = 1; cooldownPeriod = 300 }\n"
        '  vpa { enabled = true; updateMode = "Off" }\n'
        "}\n"
    )
    findings = _active(_scan(tmp_path, contract=contract))
    assert [(f.line, f.discriminator) for f in findings] == [
        (6, "min-replicas"),
        (7, "vpa-disabled"),
    ]


def test_contract_pool_keda_is_out_of_scope(tmp_path: Path) -> None:
    contract = (
        _CONTRACT_HEAD + "deploy = new DeployConfig {\n"
        "  pools {\n"
        '    ["heavy"] = new Pool {\n'
        "      keda { minReplicaCount = 1 }\n"
        "    }\n"
        "  }\n"
        "}\n"
    )
    assert _active(_scan(tmp_path, contract=contract)) == []


def test_generated_atlan_yaml_finding_points_back_to_the_contract(
    tmp_path: Path,
) -> None:
    atlan = _atlan(keda="  keda:\n    minReplicaCount: 1\n")
    findings = _active(_scan(tmp_path, atlan=atlan, contract=_CONTRACT_HEAD))
    assert len(findings) == 1
    assert "atlan.yaml is generated" in findings[0].message


def test_contract_finding_can_be_suppressed(tmp_path: Path) -> None:
    contract = (
        _CONTRACT_HEAD + "deploy = new DeployConfig {\n"
        "  keda {\n"
        "    // conformance: ignore[K034] always-on host serving interactive calls\n"
        "    enabled = false\n"
        "  }\n"
        "}\n"
    )
    findings = [f for f in _scan(tmp_path, contract=contract) if f.rule_id == _RULE]
    assert len(findings) == 1 and findings[0].suppressed


def test_repo_without_atlan_yaml_or_contract_is_skipped(tmp_path: Path) -> None:
    assert discover(tmp_path) == []
    assert scan_all([], tmp_path) == []
