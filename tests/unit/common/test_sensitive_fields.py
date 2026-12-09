"""Unit tests for :mod:`application_sdk.common.sensitive_fields`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from application_sdk.common.sensitive_fields import (
    app_sensitive_fields,
    is_sensitive_field,
    literal_sensitive_fields,
)


def _write_template(directory: Path, name: str, config: dict) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(json.dumps({"config": config}), encoding="utf-8")


def _prop(widget: str | None = None, **extra: object) -> dict:
    node: dict = {"type": "string", "ui": {}}
    if widget is not None:
        node["ui"]["widget"] = widget
    node.update(extra)
    return node


class TestNameRule:
    @pytest.mark.parametrize(
        "key",
        [
            "basic.password",
            "iam_user.password",
            "basic.extra.wallet_password",
            "basic.extra.walletPassword",
            "keypair.extra.private_key",
            "keypair.extra.private_key_password",
            "keypair.extra.passphrase",
            "custom_oauth.extra.accessTokenSecret",
            "custom_oauth.extra.clientSecret",
            "custom_oauth.extra.refreshToken",
            "api.extra.apiToken",
            "basic.extra.sas_token",
            "service_account.extra.service_account_json",
            "kerberos.extra.keytab-file",
            "basic.extra.connection_string",
            "jwt.extra.privateKey",
            "basic.extra.clientApiKey",
            "basic.extra.storageAccountKey",
            "password",
        ],
    )
    def test_secret_names_are_sensitive(self, key: str) -> None:
        assert is_sensitive_field(key)

    @pytest.mark.parametrize(
        "key",
        [
            "basic.username",
            "iam_user.username",
            "host",
            "port",
            "extra.database",
            "extra.compiled_url",
            "iam_role.extra.aws_role_arn",
            "basic.extra.access_key_id",
            "gcp.extra.private_key_id",
            "entra_id.extra.tenantId",
        ],
    )
    def test_plain_names_are_not(self, key: str) -> None:
        assert not is_sensitive_field(key)


class TestTemplateRule:
    def test_password_widget_marks_a_neutrally_named_field(
        self, tmp_path: Path
    ) -> None:
        directory = tmp_path / "widget"
        _write_template(
            directory,
            "atlan-connectors-demo.json",
            {
                "properties": {
                    "basic": {
                        "type": "object",
                        "properties": {
                            "username": _prop("input"),
                            "extra": {
                                "type": "object",
                                "properties": {"vault_blob": _prop("password")},
                            },
                        },
                    }
                }
            },
        )
        paths = app_sensitive_fields(str(directory))
        assert paths == frozenset({"basic.extra.vault_blob"})
        assert is_sensitive_field("basic.extra.vault_blob", paths)
        assert not is_sensitive_field("basic.username", paths)

    def test_group_prefix_matches_on_suffix(self, tmp_path: Path) -> None:
        """Form paths can carry a UI group the agent_json keys do not."""
        directory = tmp_path / "grouped"
        _write_template(
            directory,
            "atlan-connectors-demo.json",
            {
                "properties": {
                    "jdbcUrl": {
                        "type": "object",
                        "properties": {
                            "iam_service_account": {
                                "type": "object",
                                "properties": {
                                    "extra": {
                                        "type": "object",
                                        "properties": {
                                            "gcp_key": _prop(
                                                "TextInput", sensitive=True
                                            )
                                        },
                                    }
                                },
                            }
                        },
                    }
                }
            },
        )
        paths = app_sensitive_fields(str(directory))
        assert is_sensitive_field("iam_service_account.extra.gcp_key", paths)

    def test_non_credential_files_are_ignored(self, tmp_path: Path) -> None:
        directory = tmp_path / "forms"
        _write_template(
            directory,
            "demo-crawler.json",
            {
                "properties": {
                    "basic": {"type": "object", "properties": {"x": _prop("password")}}
                }
            },
        )
        assert app_sensitive_fields(str(directory)) == frozenset()

    def test_missing_directory_means_name_rule_only(self, tmp_path: Path) -> None:
        assert app_sensitive_fields(str(tmp_path / "absent")) == frozenset()

    def test_unreadable_template_is_skipped(self, tmp_path: Path) -> None:
        directory = tmp_path / "broken"
        directory.mkdir()
        (directory / "atlan-connectors-demo.json").write_text(
            "{not json", encoding="utf-8"
        )
        assert app_sensitive_fields(str(directory)) == frozenset()


class TestLiteralSensitiveFields:
    def test_reports_unresolved_sensitive_fields_only(self) -> None:
        credential = {
            "auth-type": "basic",
            "host": "db.example.com",
            "basic.username": "plain-user",
            "basic.password": "typed-in",
            "basic.extra.private_key": "resolved-ref",
        }
        fields = literal_sensitive_fields(
            credential,
            {"basic.extra.private_key"},
            auth_type="basic",
            skip=frozenset({"auth-type", "host"}),
            template_paths=frozenset(),
        )
        assert fields == ["basic.password"]

    def test_other_auth_tabs_are_ignored(self) -> None:
        credential = {
            "auth-type": "basic",
            "basic.password": "ref",
            "iam_user.password": "left-over",
            "extra.password": "typed-in",
        }
        fields = literal_sensitive_fields(
            credential,
            {"basic.password"},
            auth_type="basic",
            template_paths=frozenset(),
        )
        assert fields == ["extra.password"]

    def test_empty_and_non_string_values_are_not_literals(self) -> None:
        credential = {"basic.password": "", "basic.extra.token": None, "port": 5432}
        assert (
            literal_sensitive_fields(
                credential, set(), auth_type="basic", template_paths=frozenset()
            )
            == []
        )

    def test_nested_dicts_are_read_as_dotted_keys(self) -> None:
        credential = {"password": "ref", "extra": {"client_secret": "typed-in"}}
        fields = literal_sensitive_fields(
            credential, {"password"}, auth_type=None, template_paths=frozenset()
        )
        assert fields == ["extra.client_secret"]
