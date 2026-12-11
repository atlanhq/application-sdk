"""Unit tests for create_store_from_binding.

Covers the binding helpers (metadata resolution, bool coercion), binding
errors, the optional-store entry points, broken-metadata detection and
``is_binding_configured``. Provider-specific bindings live in
``test_binding_s3.py``, ``test_binding_azure.py`` and ``test_binding_gcs.py``.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

from application_sdk.storage.binding import (
    BindingSecretRefs,
    _coerce_bool,
    _create_store_from_binding_optional_with_put_attrs,
    _find_broken_metadata_fields,
    _find_component,
    _nonempty,
    _resolve_metadata_value,
    create_store_from_binding,
    create_store_from_binding_optional,
    is_binding_configured,
    read_binding_secret_refs,
)
from application_sdk.storage.errors import (
    StorageBindingBrokenError,
    StorageBindingNotFoundError,
    StorageConfigError,
)
from tests.unit.storage._binding_support import (
    _isolate_aws_region_env,  # noqa: F401
    _write_component,
)

# ---------------------------------------------------------------------------
# Helper unit tests
# ---------------------------------------------------------------------------


class TestNonempty:
    def test_first_nonempty_wins(self):
        assert _nonempty({"a": "", "b": "val"}, "a", "b") == "val"

    def test_returns_empty_when_all_missing(self):
        assert _nonempty({"a": ""}, "a", "z") == ""

    def test_empty_string_treated_as_missing(self):
        assert _nonempty({"region": ""}, "region") == ""

    def test_first_key_wins_if_nonempty(self):
        assert _nonempty({"a": "first", "b": "second"}, "a", "b") == "first"


class TestCoerceBool:
    @pytest.mark.parametrize("val", ["true", "True", "TRUE", "1", "yes", "YES"])
    def test_truthy_values(self, val):
        assert _coerce_bool(val) is True

    @pytest.mark.parametrize("val", ["false", "False", "0", "no", "", "maybe"])
    def test_falsy_values(self, val):
        assert _coerce_bool(val) is False


# ---------------------------------------------------------------------------
# _resolve_metadata_value
# ---------------------------------------------------------------------------


class TestResolveMetadataValue:
    def test_plain_value(self):
        assert (
            _resolve_metadata_value({"name": "bucket", "value": "my-bucket"})
            == "my-bucket"
        )

    def test_secret_key_ref_from_env(self, monkeypatch):
        monkeypatch.setenv("MY_SECRET", "secret-value")
        item = {
            "name": "accessKey",
            "secretKeyRef": {"name": "MY_SECRET", "key": "MY_SECRET"},
        }
        assert _resolve_metadata_value(item) == "secret-value"

    def test_key_takes_precedence_over_name(self, monkeypatch):
        monkeypatch.setenv("KEY_VAR", "from-key")
        monkeypatch.setenv("NAME_VAR", "from-name")
        item = {"name": "x", "secretKeyRef": {"name": "NAME_VAR", "key": "KEY_VAR"}}
        assert _resolve_metadata_value(item) == "from-key"

    def test_fallback_to_name_when_no_key(self, monkeypatch):
        monkeypatch.setenv("NAME_VAR", "from-name")
        item = {"name": "x", "secretKeyRef": {"name": "NAME_VAR"}}
        assert _resolve_metadata_value(item) == "from-name"

    def test_missing_env_returns_empty(self):
        item = {"name": "x", "secretKeyRef": {"key": "NONEXISTENT_VAR"}}
        assert _resolve_metadata_value(item) == ""

    def test_no_value_no_ref_returns_empty(self):
        assert _resolve_metadata_value({"name": "x"}) == ""

    def test_null_value_resolves_to_empty(self):
        assert _resolve_metadata_value({"name": "accessKey", "value": None}) == ""

    def test_null_value_falls_through_to_secret_ref(self, monkeypatch):
        # Dapr drops a null ``value`` on decode, so ``secretKeyRef`` still applies.
        monkeypatch.setenv("MY_SECRET", "from-env")
        item = {"name": "x", "value": None, "secretKeyRef": {"key": "MY_SECRET"}}
        assert _resolve_metadata_value(item) == "from-env"

    @pytest.mark.parametrize(
        ("value", "expected"),
        [("AKIAEXAMPLE", "AKIAEXAMPLE"), (True, "True"), (5432, "5432")],
    )
    def test_non_null_values_are_stringified(self, value, expected):
        assert _resolve_metadata_value({"name": "x", "value": value}) == expected

    def test_value_takes_precedence_over_secret_ref(self, monkeypatch):
        monkeypatch.setenv("MY_SECRET", "from-env")
        item = {
            "name": "x",
            "value": "from-value",
            "secretKeyRef": {"key": "MY_SECRET"},
        }
        assert _resolve_metadata_value(item) == "from-value"


# ---------------------------------------------------------------------------
# Error cases
# ---------------------------------------------------------------------------


class TestBindingErrors:
    def test_missing_component_raises(self, tmp_path: Path) -> None:
        components_dir = tmp_path / "components"
        components_dir.mkdir()
        (components_dir / "empty.yaml").write_text(
            yaml.dump(
                {
                    "kind": "Component",
                    "metadata": {"name": "other"},
                    "spec": {"type": "bindings.gcs"},
                }
            )
        )
        with pytest.raises(StorageConfigError, match="No Dapr component named"):
            create_store_from_binding("nonexistent", components_dir=components_dir)

    def test_unsupported_type_raises(self, tmp_path: Path) -> None:
        components_dir = _write_component(
            tmp_path, "objectstore", "bindings.unknown", {}
        )
        with pytest.raises(StorageConfigError, match="Unsupported binding type"):
            create_store_from_binding("objectstore", components_dir=components_dir)


class TestCreateStoreFromBindingOptional:
    def test_returns_none_when_component_absent(self, tmp_path: Path) -> None:
        """Returns None when no component with the given name exists."""
        result = create_store_from_binding_optional(
            "nonexistent", components_dir=tmp_path
        )
        assert result is None

    def test_reraises_for_misconfigured_component(self, tmp_path: Path) -> None:
        """Propagates StorageConfigError when the component exists but is misconfigured."""
        (tmp_path / "bad.yaml").write_text(
            "kind: Component\n"
            "metadata:\n"
            "  name: my-store\n"
            "spec:\n"
            "  type: bindings.unsupported.type\n"
            "  metadata: []\n"
        )
        with pytest.raises(StorageConfigError) as exc_info:
            create_store_from_binding_optional("my-store", components_dir=tmp_path)
        assert not isinstance(exc_info.value, StorageBindingNotFoundError)

    def test_binding_not_found_error_carries_binding_name(self, tmp_path: Path) -> None:
        """StorageBindingNotFoundError exposes the queried component name."""
        with pytest.raises(StorageBindingNotFoundError) as exc_info:
            create_store_from_binding("atlan-objectstore", components_dir=tmp_path)
        assert exc_info.value.binding_name == "atlan-objectstore"


# ---------------------------------------------------------------------------
# _create_store_from_binding_optional_with_put_attrs
# ---------------------------------------------------------------------------


class TestCreateStoreFromBindingOptionalWithPutAttrs:
    _PATCHED = (
        "application_sdk.storage.binding.create_store_from_binding_with_put_attrs"
    )

    def test_returns_none_when_component_absent(self, tmp_path: Path) -> None:
        """Returns (None, None) and logs INFO with operator guidance when no component exists."""
        with patch("application_sdk.storage.binding._get_logger") as mock_get_logger:
            mock_logger = MagicMock()
            mock_get_logger.return_value = mock_logger
            store, put_attrs = _create_store_from_binding_optional_with_put_attrs(
                "nonexistent", components_dir=tmp_path
            )
        assert store is None
        assert put_attrs is None
        mock_logger.info.assert_called_once()
        info_args = mock_logger.info.call_args[0]
        assert "Configure this binding" in " ".join(str(a) for a in info_args)

    def test_returns_none_and_warns_when_binding_broken(self, tmp_path: Path) -> None:
        """Returns (None, None) and logs a warning that includes the broken field names."""
        broken = StorageBindingBrokenError(
            "component has unresolvable fields",
            binding_name="my-store",
            broken_fields=["accessKey", "secretKey"],
        )
        with (
            patch(self._PATCHED, side_effect=broken),
            patch("application_sdk.storage.binding._get_logger") as mock_get_logger,
        ):
            mock_logger = MagicMock()
            mock_get_logger.return_value = mock_logger
            store, put_attrs = _create_store_from_binding_optional_with_put_attrs(
                "my-store", components_dir=tmp_path
            )
        assert store is None
        assert put_attrs is None
        mock_logger.warning.assert_called_once()
        warning_args = mock_logger.warning.call_args[0]
        warning_text = " ".join(str(a) for a in warning_args)
        assert "accessKey" in warning_text
        assert "secretKey" in warning_text

    def test_returns_store_and_put_attrs_on_success(self, tmp_path: Path) -> None:
        """Passes through (store, put_attrs) from the underlying factory unchanged."""
        mock_store = MagicMock()
        expected_put_attrs = {"Storage-Class": "STANDARD_IA"}
        with patch(self._PATCHED, return_value=(mock_store, expected_put_attrs)):
            store, put_attrs = _create_store_from_binding_optional_with_put_attrs(
                "my-store", components_dir=tmp_path
            )
        assert store is mock_store
        assert put_attrs == expected_put_attrs


# ---------------------------------------------------------------------------
# _find_broken_metadata_fields
# ---------------------------------------------------------------------------


class TestFindBrokenMetadataFields:
    def test_template_placeholder_flagged(self) -> None:
        items = [{"name": "bucket", "value": "{{tenant}}-data"}]
        assert _find_broken_metadata_fields(items) == ["bucket"]

    def test_clean_value_not_flagged(self) -> None:
        items = [{"name": "bucket", "value": "my-bucket"}]
        assert _find_broken_metadata_fields(items) == []

    def test_unresolved_secret_ref_flagged(self, monkeypatch) -> None:
        monkeypatch.delenv("MISSING_VAR", raising=False)
        items = [
            {
                "name": "accessKey",
                "secretKeyRef": {"name": "MISSING_VAR", "key": "MISSING_VAR"},
            }
        ]
        assert _find_broken_metadata_fields(items) == ["accessKey"]

    def test_null_value_does_not_hide_unresolved_secret_ref(self, monkeypatch) -> None:
        monkeypatch.delenv("MISSING_VAR", raising=False)
        items = [
            {
                "name": "accessKey",
                "value": None,
                "secretKeyRef": {"name": "MISSING_VAR", "key": "MISSING_VAR"},
            }
        ]
        assert _find_broken_metadata_fields(items) == ["accessKey"]

    def test_resolved_secret_ref_not_flagged(self, monkeypatch) -> None:
        monkeypatch.setenv("MY_KEY", "real-value")
        items = [
            {
                "name": "accessKey",
                "secretKeyRef": {"name": "MY_KEY", "key": "MY_KEY"},
            }
        ]
        assert _find_broken_metadata_fields(items) == []

    def test_empty_list_returns_empty(self) -> None:
        assert _find_broken_metadata_fields([]) == []

    def test_multiple_broken_fields_all_returned(self, monkeypatch) -> None:
        monkeypatch.delenv("MISSING_A", raising=False)
        monkeypatch.delenv("MISSING_B", raising=False)
        items = [
            {"name": "bucket", "value": "{{env}}-bucket"},
            {"name": "key", "secretKeyRef": {"key": "MISSING_A"}},
            {"name": "secret", "secretKeyRef": {"key": "MISSING_B"}},
        ]
        broken = _find_broken_metadata_fields(items)
        assert broken == ["bucket", "key", "secret"]


# ---------------------------------------------------------------------------
# StorageBindingBrokenError detection in create_store_from_binding
# ---------------------------------------------------------------------------


class TestStorageBindingBrokenError:
    def test_raises_for_template_placeholder(self, tmp_path: Path) -> None:
        """Non-local binding with {{template}} placeholder raises StorageBindingBrokenError."""
        components_dir = tmp_path / "components"
        components_dir.mkdir()
        doc = {
            "apiVersion": "dapr.io/v1alpha1",
            "kind": "Component",
            "metadata": {"name": "objectstore"},
            "spec": {
                "type": "bindings.aws.s3",
                "metadata": [
                    {"name": "bucket", "value": "{{tenant}}-data"},
                    {"name": "region", "value": "us-east-1"},
                ],
            },
        }
        import yaml

        (components_dir / "objectstore.yaml").write_text(yaml.dump(doc))

        with pytest.raises(StorageBindingBrokenError) as exc_info:
            create_store_from_binding("objectstore", components_dir=components_dir)

        assert "bucket" in exc_info.value.broken_fields
        assert exc_info.value.binding_name == "objectstore"

    def test_raises_for_unresolved_secret_ref(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Non-local binding with unresolved secretKeyRef raises StorageBindingBrokenError."""
        monkeypatch.delenv("UNSET_SECRET_KEY", raising=False)
        components_dir = tmp_path / "components"
        components_dir.mkdir()
        doc = {
            "apiVersion": "dapr.io/v1alpha1",
            "kind": "Component",
            "metadata": {"name": "objectstore"},
            "spec": {
                "type": "bindings.aws.s3",
                "metadata": [
                    {"name": "bucket", "value": "my-bucket"},
                    {
                        "name": "accessKey",
                        "secretKeyRef": {
                            "name": "UNSET_SECRET_KEY",
                            "key": "UNSET_SECRET_KEY",
                        },
                    },
                ],
            },
        }
        import yaml

        (components_dir / "objectstore.yaml").write_text(yaml.dump(doc))

        with pytest.raises(StorageBindingBrokenError) as exc_info:
            create_store_from_binding("objectstore", components_dir=components_dir)

        assert "accessKey" in exc_info.value.broken_fields

    def test_optional_returns_none_for_broken_component(self, tmp_path: Path) -> None:
        """create_store_from_binding_optional returns None for a broken component."""
        components_dir = tmp_path / "components"
        components_dir.mkdir()
        doc = {
            "apiVersion": "dapr.io/v1alpha1",
            "kind": "Component",
            "metadata": {"name": "objectstore"},
            "spec": {
                "type": "bindings.aws.s3",
                "metadata": [
                    {"name": "bucket", "value": "{{tenant}}-data"},
                ],
            },
        }
        import yaml

        (components_dir / "objectstore.yaml").write_text(yaml.dump(doc))

        result = create_store_from_binding_optional(
            "objectstore", components_dir=components_dir
        )
        assert result is None

    @patch("application_sdk.storage.factory.create_local_store")
    def test_local_storage_exempt_from_broken_check(
        self, mock_create_local: MagicMock, tmp_path: Path
    ) -> None:
        """bindings.localstorage with template placeholder is NOT flagged as broken."""
        mock_create_local.return_value = MagicMock()
        components_dir = tmp_path / "components"
        components_dir.mkdir()
        doc = {
            "apiVersion": "dapr.io/v1alpha1",
            "kind": "Component",
            "metadata": {"name": "localstore"},
            "spec": {
                "type": "bindings.localstorage",
                "metadata": [{"name": "rootPath", "value": "/data/{{tenant}}/storage"}],
            },
        }
        import yaml

        (components_dir / "localstore.yaml").write_text(yaml.dump(doc))

        # Must not raise StorageBindingBrokenError — local storage is exempt.
        create_store_from_binding("localstore", components_dir=components_dir)


# ---------------------------------------------------------------------------
# is_binding_configured
# ---------------------------------------------------------------------------


class TestIsBindingConfigured:
    def test_returns_false_when_absent(self, tmp_path: Path) -> None:
        assert is_binding_configured("nonexistent", components_dir=tmp_path) is False

    def test_returns_true_for_valid_s3_component(self, tmp_path: Path) -> None:
        components_dir = _write_component(
            tmp_path, "objectstore", "bindings.aws.s3", {"bucket": "b"}
        )
        assert (
            is_binding_configured("objectstore", components_dir=components_dir) is True
        )

    def test_returns_false_for_broken_component(self, tmp_path: Path) -> None:
        components_dir = tmp_path / "components"
        components_dir.mkdir()
        doc = {
            "apiVersion": "dapr.io/v1alpha1",
            "kind": "Component",
            "metadata": {"name": "objectstore"},
            "spec": {
                "type": "bindings.aws.s3",
                "metadata": [{"name": "bucket", "value": "{{tenant}}-data"}],
            },
        }
        import yaml

        (components_dir / "objectstore.yaml").write_text(yaml.dump(doc))
        assert (
            is_binding_configured("objectstore", components_dir=components_dir) is False
        )

    def test_returns_false_for_unsupported_type(self, tmp_path: Path) -> None:
        components_dir = _write_component(
            tmp_path, "objectstore", "bindings.unknown", {}
        )
        assert (
            is_binding_configured("objectstore", components_dir=components_dir) is False
        )

    def test_local_storage_with_placeholder_returns_true(self, tmp_path: Path) -> None:
        """Local storage is exempt from broken-field checks."""
        components_dir = tmp_path / "components"
        components_dir.mkdir()
        doc = {
            "apiVersion": "dapr.io/v1alpha1",
            "kind": "Component",
            "metadata": {"name": "localstore"},
            "spec": {
                "type": "bindings.localstorage",
                "metadata": [{"name": "rootPath", "value": "/data/{{tenant}}"}],
            },
        }
        import yaml

        (components_dir / "localstore.yaml").write_text(yaml.dump(doc))
        assert (
            is_binding_configured("localstore", components_dir=components_dir) is True
        )


# ---------------------------------------------------------------------------
# _find_component reads the components directory the way Dapr does
# ---------------------------------------------------------------------------


def _component_doc(name: str, binding_type: str = "bindings.aws.s3") -> dict:
    return {
        "apiVersion": "dapr.io/v1alpha1",
        "kind": "Component",
        "metadata": {"name": name},
        "spec": {
            "type": binding_type,
            "metadata": [{"name": "bucket", "value": f"{name}-bucket"}],
        },
    }


class TestFindComponentReadsWhatDaprReads:
    """The resolver must see the components the sidecar registered."""

    def test_finds_a_component_in_a_multi_document_file(self, tmp_path: Path):
        (tmp_path / "components.yaml").write_text(
            yaml.safe_dump_all(
                [
                    _component_doc("statestore", "state.redis"),
                    _component_doc("objectstore"),
                ]
            )
        )
        found = _find_component("objectstore", tmp_path)
        assert found is not None
        assert found["spec"]["type"] == "bindings.aws.s3"

    def test_finds_a_component_in_a_yml_file(self, tmp_path: Path):
        (tmp_path / "objectstore.yml").write_text(
            yaml.safe_dump(_component_doc("objectstore"))
        )
        found = _find_component("objectstore", tmp_path)
        assert found is not None
        assert found["metadata"]["name"] == "objectstore"

    def test_skips_a_malformed_sibling_with_a_warning(self, tmp_path: Path):
        bad = tmp_path / "aaa-unrelated.yaml"  # sorts before objectstore.yaml
        bad.write_text("this: [is: not: yaml")
        (tmp_path / "objectstore.yaml").write_text(
            yaml.safe_dump(_component_doc("objectstore"))
        )
        with patch("application_sdk.infrastructure._components._log") as log:
            found = _find_component("objectstore", tmp_path)
        assert found is not None
        warning = log.return_value.warning
        assert warning.call_count == 1
        assert warning.call_args.args[1] == bad

    def test_malformed_sibling_warning_does_not_quote_file_content(
        self, tmp_path: Path
    ):
        """A YAML error message quotes the bad line; the warning must not."""
        (tmp_path / "aaa-bad.yaml").write_text("password: [hunter2: : :\n")
        with patch("application_sdk.infrastructure._components._log") as log:
            assert _find_component("objectstore", tmp_path) is None
        rendered = " ".join(str(a) for a in log.return_value.warning.call_args.args)
        assert "hunter2" not in rendered

    def test_later_parse_error_skips_the_whole_file(self, tmp_path: Path):
        """A file whose second document is broken does not half-register."""
        (tmp_path / "mixed.yaml").write_text(
            yaml.safe_dump(_component_doc("objectstore"))
            + "---\nthis: [is: not: yaml\n"
        )
        with patch("application_sdk.infrastructure._components._log"):
            assert _find_component("objectstore", tmp_path) is None

    def test_is_binding_configured_sees_a_yml_component(self, tmp_path: Path):
        (tmp_path / "objectstore.yml").write_text(
            yaml.safe_dump(_component_doc("objectstore", "bindings.localstorage"))
        )
        assert is_binding_configured("objectstore", components_dir=tmp_path)

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("spec", "bindings.aws.s3"),
            ("spec", None),
            ("spec.metadata", "bucket=b"),
            ("spec.metadata", ["bucket"]),
            ("auth", "secretstore"),
        ],
        ids=[
            "scalar-spec",
            "null-spec",
            "scalar-metadata",
            "metadata-of-scalars",
            "scalar-auth",
        ],
    )
    def test_misshapen_component_is_skipped_with_a_warning(
        self, tmp_path: Path, field: str, value: object
    ):
        """Every consumer ``.get``s these fields; a wrong shape must not crash them."""
        doc = _component_doc("objectstore")
        if field == "spec.metadata":
            doc["spec"]["metadata"] = value
        else:
            doc[field] = value
        (tmp_path / "objectstore.yml").write_text(yaml.safe_dump(doc))
        with patch("application_sdk.infrastructure._components._log") as log:
            assert _find_component("objectstore", tmp_path) is None
            assert not is_binding_configured("objectstore", components_dir=tmp_path)
            assert (
                read_binding_secret_refs("objectstore", components_dir=tmp_path)
                == BindingSecretRefs()
            )
        warning = log.return_value.warning
        assert warning.called
        assert warning.call_args.args[1] == "objectstore"

    def test_component_without_metadata_or_auth_is_still_found(self, tmp_path: Path):
        """Absent optional sections are not a wrong shape."""
        doc = _component_doc("objectstore")
        del doc["spec"]["metadata"]
        (tmp_path / "objectstore.yaml").write_text(yaml.safe_dump(doc))
        assert _find_component("objectstore", tmp_path) is not None

    def test_missing_directory_finds_nothing(self, tmp_path: Path):
        assert _find_component("objectstore", tmp_path / "absent") is None
