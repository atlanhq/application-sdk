"""Tests for K034 WorkerScalingOverride.

K034 reports the main worker's overrides of the platform's defaults in the
rendered ``atlan.yaml``: ``keda.enabled: false``, a ``keda.minReplicaCount``
that keeps workers running, any ``keda.cooldownPeriod``, and
``vpa.enabled: false`` / ``vpa.updateMode: "Off"``. It states no default values. For an app with a contract, the finding anchors on
the contract line that sets the value: the first pool's ``keda`` / ``vpa`` block
or a ``["keda"]`` / ``["vpa"]`` entry of ``overrides`` (the shapes
contract-toolkit's ``DeployConfig`` accepts; it has no ``keda`` or ``vpa`` of
its own).
"""

from __future__ import annotations

from pathlib import Path

from conformance.suite.checks.worker_scaling_override import discover, scan_all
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
    assert rule.name == "WorkerScalingOverride"
    assert rule.tier is EnforcementTier.BLOCK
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
    assert "set to 3600" in findings[0].message
    assert all("Not recommended" in f.message for f in findings)
    assert "Change it in atlan.yaml" in findings[0].message
    assert "set vpa.enabled to true" in findings[1].message


def test_keda_disabled_and_pinned_replicas_are_flagged(tmp_path: Path) -> None:
    atlan = _atlan(keda="  keda:\n    enabled: false\n    minReplicaCount: 2\n")
    assert _discs(_scan(tmp_path, atlan=atlan)) == ["keda-disabled", "min-replicas"]


def test_quoted_update_mode_off_is_flagged(tmp_path: Path) -> None:
    atlan = _atlan(vpa="  vpa:\n    enabled: true\n    updateMode: 'Off'\n")
    assert _discs(_scan(tmp_path, atlan=atlan)) == ["vpa-disabled"]


def test_bare_off_and_quoted_false_are_not_flagged(tmp_path: Path) -> None:
    atlan = _atlan(
        keda='  keda:\n    enabled: "false"\n',
        vpa="  vpa:\n    enabled: true\n    updateMode: Off\n",
    )
    assert _active(_scan(tmp_path, atlan=atlan)) == []


def test_bare_yaml_1_1_n_disables(tmp_path: Path) -> None:
    atlan = _atlan(keda="  keda:\n    enabled: n\n", vpa="  vpa:\n    enabled: N\n")
    assert _discs(_scan(tmp_path, atlan=atlan)) == ["keda-disabled", "vpa-disabled"]


def test_flow_mapping_is_read(tmp_path: Path) -> None:
    atlan = _atlan(keda="  keda: {enabled: false, cooldownPeriod: 90}\n")
    findings = _active(_scan(tmp_path, atlan=atlan))
    assert [(f.discriminator, f.line) for f in findings] == [
        ("keda-disabled", 4),
        ("cooldown", 4),
    ]


def test_settings_that_follow_the_platform_are_not_flagged(tmp_path: Path) -> None:
    atlan = _atlan(
        keda="  keda:\n    enabled: true\n    minReplicaCount: 0\n",
        vpa="  vpa:\n    enabled: true\n    updateMode: Initial\n",
    )
    assert _active(_scan(tmp_path, atlan=atlan)) == []


def test_any_custom_cooldown_is_flagged(tmp_path: Path) -> None:
    for value in ("30", "300", "7200"):
        root = tmp_path / value
        root.mkdir()
        atlan = _atlan(
            keda=f"  keda:\n    enabled: true\n    cooldownPeriod: {value}\n"
        )
        assert _discs(_scan(root, atlan=atlan)) == ["cooldown"]


def test_messages_state_no_default_values(tmp_path: Path) -> None:
    atlan = _atlan(
        keda="  keda:\n    enabled: false\n    minReplicaCount: 1\n    cooldownPeriod: 45\n",
        vpa="  vpa:\n    enabled: false\n",
    )
    findings = _active(_scan(tmp_path, atlan=atlan))
    assert {f.discriminator for f in findings} == {
        "keda-disabled",
        "min-replicas",
        "cooldown",
        "vpa-disabled",
    }
    for f in findings:
        rest = f.message.replace("45", "").replace("is 1", "")
        assert not any(ch.isdigit() for ch in rest), f.message


def test_server_scaling_and_other_pools_are_out_of_scope(tmp_path: Path) -> None:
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


def test_atlan_yaml_suppression_without_a_setting_covers_the_line(
    tmp_path: Path,
) -> None:
    atlan = _atlan(
        keda=(
            "  keda:\n"
            "    # conformance: ignore[K034] always-on host serving interactive calls\n"
            "    enabled: false\n"
        )
    )
    findings = [f for f in _scan(tmp_path, atlan=atlan) if f.rule_id == _RULE]
    assert len(findings) == 1 and findings[0].suppressed


_HEAD = 'amends "@app-contract-toolkit/App.pkl"\n\nname = "x"\n\n'


def test_first_pool_keda_is_the_anchor(tmp_path: Path) -> None:
    contract = (
        _HEAD + "deploy = new DeployConfig {\n"
        "  pools {\n"
        '    ["default"] = new Pool {\n'
        "      keda {\n"
        "        cooldownPeriod = 3600 // one hour\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "}\n"
    )
    atlan = _atlan(keda="  keda:\n    enabled: true\n    cooldownPeriod: 3600\n")
    findings = _active(_scan(tmp_path, atlan=atlan, contract=contract))
    assert [(f.file, f.line, f.discriminator) for f in findings] == [
        ("contract/app.pkl", 9, "cooldown")
    ]
    assert "regenerate" in findings[0].message


def test_one_line_pool_block_with_space_separated_members(tmp_path: Path) -> None:
    contract = (
        _HEAD + "deploy = new DeployConfig {\n"
        "  pools {\n"
        '    ["default"] = new Pool { keda { enabled = false minReplicaCount = 2 } }\n'
        "  }\n"
        "}\n"
    )
    atlan = _atlan(keda="  keda:\n    enabled: false\n    minReplicaCount: 2\n")
    findings = _active(_scan(tmp_path, atlan=atlan, contract=contract))
    assert [(f.line, f.discriminator) for f in findings] == [
        (7, "keda-disabled"),
        (7, "min-replicas"),
    ]


def test_overrides_vpa_entry_is_the_anchor(tmp_path: Path) -> None:
    contract = (
        _HEAD + "deploy = new DeployConfig {\n"
        "  overrides {\n"
        '    ["vpa"] = new Mapping {\n'
        '      ["enabled"] = true\n'
        '      ["updateMode"] = "Off"\n'
        "    }\n"
        "  }\n"
        "}\n"
    )
    atlan = _atlan(vpa="  vpa:\n    enabled: true\n    updateMode: 'Off'\n")
    findings = _active(_scan(tmp_path, atlan=atlan, contract=contract))
    assert [(f.file, f.line, f.discriminator) for f in findings] == [
        ("contract/app.pkl", 9, "vpa-disabled")
    ]


def test_two_vpa_settings_from_one_contract_line_report_once(tmp_path: Path) -> None:
    contract = (
        _HEAD + "deploy = new DeployConfig {\n"
        "  overrides {\n"
        '    ["vpa"] = new Mapping { ["enabled"] = false; ["updateMode"] = "Off" }\n'
        "  }\n"
        "}\n"
    )
    atlan = _atlan(vpa="  vpa:\n    enabled: false\n    updateMode: 'Off'\n")
    findings = _active(_scan(tmp_path, atlan=atlan, contract=contract))
    assert [(f.file, f.line, f.discriminator) for f in findings] == [
        ("contract/app.pkl", 7, "vpa-disabled")
    ]


def test_typed_vpa_without_enabled_anchors_on_its_block(tmp_path: Path) -> None:
    contract = (
        _HEAD + "deploy = new DeployConfig {\n"
        "  pools {\n"
        '    ["default"] = new Pool {\n'
        "      vpa = new VpaConfig {\n"
        '        minAllowed { ["cpu"] = "250m" }\n'
        "      }\n"
        "    }\n"
        "  }\n"
        "}\n"
    )
    atlan = _atlan(vpa="  vpa:\n    enabled: false\n    minAllowed:\n      cpu: 250m\n")
    findings = _active(_scan(tmp_path, atlan=atlan, contract=contract))
    assert [(f.file, f.line, f.discriminator) for f in findings] == [
        ("contract/app.pkl", 8, "vpa-disabled")
    ]


def test_vpa_disabled_does_not_anchor_on_an_overridden_update_mode(
    tmp_path: Path,
) -> None:
    contract = (
        _HEAD + "deploy = new DeployConfig {\n"
        "  pools {\n"
        '    ["default"] = new Pool {\n'
        "      vpa = new VpaConfig {\n"
        '        updateMode = "Off"\n'
        "      }\n"
        "    }\n"
        "  }\n"
        '  overrides { ["vpa"] { updateMode = "Auto" } }\n'
        "}\n"
    )
    atlan = _atlan(vpa="  vpa:\n    enabled: false\n    updateMode: Auto\n")
    findings = _active(_scan(tmp_path, atlan=atlan, contract=contract))
    assert [(f.file, f.line, f.discriminator) for f in findings] == [
        ("contract/app.pkl", 8, "vpa-disabled")
    ]
    assert "enabled: false" in findings[0].message


def test_a_later_pool_is_not_the_anchor(tmp_path: Path) -> None:
    contract = (
        _HEAD + "deploy = new DeployConfig {\n"
        "  pools {\n"
        '    ["default"] = new Pool { env { ["A"] = "b" } }\n'
        '    ["heavy"] = new Pool { keda { minReplicaCount = 1 } }\n'
        "  }\n"
        "}\n"
    )
    atlan = _atlan(keda="  keda:\n    enabled: true\n    minReplicaCount: 1\n")
    findings = _active(_scan(tmp_path, atlan=atlan, contract=contract))
    assert [(f.file, f.discriminator) for f in findings] == [
        ("atlan.yaml", "min-replicas")
    ]


def test_a_commented_out_member_is_not_the_anchor(tmp_path: Path) -> None:
    contract = (
        _HEAD + "deploy = new DeployConfig {\n"
        "  pools {\n"
        '    ["default"] = new Pool {\n'
        "      keda {\n"
        "        // cooldownPeriod = 3600\n"
        "        cooldownPeriod = 3600\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "}\n"
    )
    atlan = _atlan(keda="  keda:\n    cooldownPeriod: 3600\n")
    findings = _active(_scan(tmp_path, atlan=atlan, contract=contract))
    assert [(f.file, f.line) for f in findings] == [("contract/app.pkl", 10)]


def test_contract_finding_can_be_suppressed(tmp_path: Path) -> None:
    contract = (
        _HEAD + "deploy = new DeployConfig {\n"
        "  pools {\n"
        '    ["default"] = new Pool {\n'
        "      keda {\n"
        "        // conformance: ignore[K034] always-on host serving interactive calls\n"
        "        enabled = false\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "}\n"
    )
    atlan = _atlan(keda="  keda:\n    enabled: false\n")
    findings = [
        f for f in _scan(tmp_path, atlan=atlan, contract=contract) if f.rule_id == _RULE
    ]
    assert len(findings) == 1
    assert findings[0].file == "contract/app.pkl" and findings[0].suppressed


def test_generated_atlan_yaml_finding_without_a_contract_source(tmp_path: Path) -> None:
    atlan = _atlan(keda="  keda:\n    minReplicaCount: 1\n")
    findings = _active(_scan(tmp_path, atlan=atlan, contract=_HEAD))
    assert [f.file for f in findings] == ["atlan.yaml"]
    assert "atlan.yaml is generated" in findings[0].message


def test_contract_that_does_not_emit_atlan_yaml_keeps_it_hand_edited(
    tmp_path: Path,
) -> None:
    contract = (
        _HEAD + "/// emitAtlanYaml = false keeps atlan.yaml hand-edited.\n"
        "emitAtlanYaml = false\n"
    )
    atlan = _atlan(vpa='  vpa:\n    enabled: true\n    updateMode: "Off"\n')
    findings = _active(_scan(tmp_path, atlan=atlan, contract=contract))
    assert [f.file for f in findings] == ["atlan.yaml"]
    assert "Change it in atlan.yaml" in findings[0].message


def test_repo_without_atlan_yaml_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "contract").mkdir()
    assert discover(tmp_path) == []
    assert scan_all([], tmp_path) == []
