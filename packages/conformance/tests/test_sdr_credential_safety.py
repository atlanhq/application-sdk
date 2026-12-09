"""Tests for the SDR credential-safety rules P074–P077.

P074 — SDR entrypoint forms enable Test Authentication on the agent widget.
P075 — non-miner SDR entrypoint forms require preflight-check in the agent branch.
P076 — secret fields of credential templates render masked.
P077 — SDR apps lock application-sdk at or above the literal-secret guard floor.

All four gate on ``self_deployed_runtime: true`` in atlan.yaml.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conformance.suite.checks.sdr import discover, scan_all
from conformance.suite.rules import get_rule
from conformance.suite.schema.disposition import EnforcementTier, RuleScope
from tests._helpers import uv_lock

_SDR = "self_deployed_runtime: true\nname: my-connector\n"
_NON_SDR = "self_deployed_runtime: false\nname: my-connector\n"


def _form(
    *,
    test_auth: bool | None = True,
    preflight: bool = True,
    agent_required: tuple[str, ...] = ("agent-json", "preflight-check"),
) -> str:
    agent_ui: dict = {"widget": "agent"}
    if test_auth is not None:
        agent_ui["showTestAuthentication"] = test_auth
    properties: dict = {"agent-json": {"type": "object", "ui": agent_ui}}
    if preflight:
        properties["preflight-check"] = {"type": "string", "ui": {"widget": "sageV2"}}
    return json.dumps(
        {
            "config": {
                "properties": properties,
                "anyOf": [
                    {"required": ["credential-guid", "preflight-check"]},
                    {"required": list(agent_required)},
                ],
            }
        }
    )


def _template(fields: dict[str, dict]) -> str:
    return json.dumps(
        {
            "config": {
                "properties": {
                    "basic": {
                        "type": "object",
                        "properties": {
                            "username": {"type": "string", "ui": {"widget": "input"}},
                            "extra": {"type": "object", "properties": fields},
                        },
                    }
                }
            }
        }
    )


def _field(widget: str | None, label: str = "", **extra: object) -> dict:
    ui: dict = {"label": label}
    if widget is not None:
        ui["widget"] = widget
    return {"type": "string", "ui": ui, **extra}


def _write(root: Path, files: dict[str, str]) -> None:
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def _ids(root: Path, rule_id: str) -> list:
    return [f for f in scan_all(discover(root), root) if f.rule_id == rule_id]


@pytest.mark.parametrize(
    ("rule_id", "name"),
    [
        ("P074", "SdrTestAuthenticationDisabled"),
        ("P075", "SdrPreflightNotRequired"),
        ("P076", "SdrSecretFieldNotMarkedSensitive"),
        ("P077", "SdrLiteralSecretGuardMissing"),
    ],
)
def test_rule_metadata(rule_id: str, name: str) -> None:
    rule = get_rule(rule_id)
    assert rule.name == name
    assert rule.tier == EnforcementTier.BLOCK
    assert rule.scope == RuleScope.APP
    assert rule.category == "sdr-readiness"
    assert rule.since == "0.67.0"
    assert "Customer impact:" in rule.rationale


# ── P074 ─────────────────────────────────────────────────────────────────────


def test_p074_fires_when_test_auth_is_not_enabled(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "atlan.yaml": _SDR,
            "app/generated/crawler/x-crawler.json": _form(test_auth=None),
        },
    )
    findings = _ids(tmp_path, "P074")
    assert [f.file for f in findings] == ["app/generated/crawler/x-crawler.json"]


def test_p074_fires_when_test_auth_is_disabled(tmp_path: Path) -> None:
    _write(
        tmp_path, {"atlan.yaml": _SDR, "app/generated/x.json": _form(test_auth=False)}
    )
    assert _ids(tmp_path, "P074")


def test_p074_silent_when_enabled(tmp_path: Path) -> None:
    _write(tmp_path, {"atlan.yaml": _SDR, "app/generated/x.json": _form()})
    assert not _ids(tmp_path, "P074")


def test_p074_silent_on_non_sdr_app(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {"atlan.yaml": _NON_SDR, "app/generated/x.json": _form(test_auth=None)},
    )
    assert not _ids(tmp_path, "P074")


def test_p074_ignores_forms_without_agent_json(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "atlan.yaml": _SDR,
            "app/generated/x.json": json.dumps({"config": {"properties": {}}}),
            "app/generated/manifest.json": json.dumps({"dag": {}}),
        },
    )
    assert not _ids(tmp_path, "P074")


# ── P075 ─────────────────────────────────────────────────────────────────────


def test_p075_fires_when_agent_branch_omits_preflight(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "atlan.yaml": _SDR,
            "app/generated/crawler/x-crawler.json": _form(
                agent_required=("agent-json",)
            ),
        },
    )
    findings = _ids(tmp_path, "P075")
    assert len(findings) == 1
    assert "required set" in findings[0].message


def test_p075_fires_when_preflight_is_not_declared(tmp_path: Path) -> None:
    _write(
        tmp_path, {"atlan.yaml": _SDR, "app/generated/x.json": _form(preflight=False)}
    )
    findings = _ids(tmp_path, "P075")
    assert len(findings) == 1
    assert "declares no preflight-check" in findings[0].message


def test_p075_silent_when_required(tmp_path: Path) -> None:
    _write(tmp_path, {"atlan.yaml": _SDR, "app/generated/x.json": _form()})
    assert not _ids(tmp_path, "P075")


def test_p075_exempts_miner_forms(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "atlan.yaml": _SDR,
            "app/generated/miner/x-miner.json": _form(agent_required=("agent-json",)),
        },
    )
    assert not _ids(tmp_path, "P075")


# ── P076 ─────────────────────────────────────────────────────────────────────


def test_p076_fires_on_unmasked_secret_name(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "atlan.yaml": _SDR,
            "app/generated/atlan-connectors-x.json": _template(
                {"accessTokenSecret": _field(None), "privateKey": _field("TextInput")}
            ),
        },
    )
    findings = _ids(tmp_path, "P076")
    assert len(findings) == 1
    assert "basic.extra.accessTokenSecret" in findings[0].message
    assert "basic.extra.privateKey" in findings[0].message


def test_p076_fires_on_secret_label_with_neutral_name(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "atlan.yaml": _SDR,
            "app/generated/atlan-connectors-x.json": _template(
                {"__gcp_sa": _field("TextInput", label="IAM Service Account key")}
            ),
        },
    )
    assert _ids(tmp_path, "P076")


def test_p076_silent_on_masked_or_sensitive_fields(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "atlan.yaml": _SDR,
            "app/generated/atlan-connectors-x.json": _template(
                {
                    "password": _field("password"),
                    "private_key": _field("TextInput", sensitive=True),
                    "keytab": _field("fileUpload"),
                }
            ),
        },
    )
    assert not _ids(tmp_path, "P076")


@pytest.mark.parametrize(
    ("name", "label"),
    [
        ("private_id", "Secret ID (kid claim)"),
        ("access_key_id", "Access Key ID"),
        ("role", "Role"),
        ("tls_ca_cert", "TLS CA certificate"),
        ("schemaRegistryUsername", "API Key"),
    ],
)
def test_p076_silent_on_identifiers_and_plain_fields(
    tmp_path: Path, name: str, label: str
) -> None:
    _write(
        tmp_path,
        {
            "atlan.yaml": _SDR,
            "app/generated/atlan-connectors-x.json": _template(
                {name: _field("input", label=label)}
            ),
        },
    )
    assert not _ids(tmp_path, "P076")


def test_p076_silent_on_non_sdr_app(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "atlan.yaml": _NON_SDR,
            "app/generated/atlan-connectors-x.json": _template(
                {"token": _field("input")}
            ),
        },
    )
    assert not _ids(tmp_path, "P076")


# ── P077 ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("version", ["3.30.0", "3.64.0"])
def test_p077_fires_below_the_floor(tmp_path: Path, version: str) -> None:
    _write(tmp_path, {"atlan.yaml": _SDR, "uv.lock": uv_lock(version)})
    findings = _ids(tmp_path, "P077")
    assert len(findings) == 1
    assert findings[0].file == "uv.lock"
    assert "3.64.1" in findings[0].message


@pytest.mark.parametrize("version", ["3.64.1", "3.65.0", "4.0.0"])
def test_p077_silent_at_or_above_the_floor(tmp_path: Path, version: str) -> None:
    _write(tmp_path, {"atlan.yaml": _SDR, "uv.lock": uv_lock(version)})
    assert not _ids(tmp_path, "P077")


def test_p077_silent_without_a_lock_or_on_non_sdr(tmp_path: Path) -> None:
    _write(tmp_path, {"atlan.yaml": _SDR})
    assert not _ids(tmp_path, "P077")
    _write(tmp_path, {"atlan.yaml": _NON_SDR, "uv.lock": uv_lock("3.30.0")})
    assert not _ids(tmp_path, "P077")
