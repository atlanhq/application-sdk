"""Workflow-setup route check: the artifact readers and the served-form round trip.

Covers reading entrypoints, declared inputs and app identity from the committed
bundle and flat generated trees, and :class:`TestServedFormRoundTrip`, which
drives the live FastAPI configmap route to prove
:func:`~application_sdk.testing._setup_routes.served_form` really inverts the
envelope the SDK's own endpoint builds (``handler.service`` serves
``raw.get("config", raw)``, one nesting level apart from the generated file).
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from application_sdk.testing._setup_routes import (
    Entrypoint,
    RouteCheckSkipped,
    SetupRouteError,
    _declares_any_entrypoint,
    declared_inputs,
    form_shortfall,
    read_app_identity,
    read_entrypoint_names,
    read_entrypoints,
    served_form,
)
from tests.unit.testing._setup_routes_support import (
    _write_bundle,
    _write_flat,
)

# A real toolkit render, held to its contract by test_rendered_fixtures.py.
_RENDERED_BUNDLE = (
    Path(__file__).resolve().parents[1]
    / "handler"
    / "fixtures"
    / "generated_bigquery_credentials"
)


class TestArtifactReaders:
    def test_reads_a_bundle(self, tmp_path: Path) -> None:
        _write_bundle(tmp_path)

        found = read_entrypoints(tmp_path)

        assert [e.name for e in found] == ["crawler", "miner"]
        assert [e.config_id for e in found] == [
            "clickhouse-crawler",
            "clickhouse-miner",
        ]
        assert found[0].declared == frozenset(
            {"extraction-method", "credential-guid", "connection"}
        )

    def test_a_flat_app_does_not_pick_a_non_form_sibling(self, tmp_path: Path) -> None:
        """Exclusion by stem, not by hoping the sibling lacks a key.

        Both ``artifact_schemas.json`` and ``atlan-connectors-mysql.json``
        sort alphabetically BEFORE ``mysql.json``, so file selection in a flat
        tree has to reject them explicitly rather than relying on ordering.

        Today's credential templates carry a ``config`` and no top-level
        ``id``, so a selector keyed on "has both ``id`` and ``config``" also
        skips them — but only incidentally. Nothing promises a template will
        never gain an ``id``, and if one did, that selector would silently
        start comparing a marketplace card against a credential id.

        ``is_form_configmap`` rejects it by stem, which is the same rule the
        configmap endpoint applies — so the server and this check cannot
        disagree about which file is the form.
        """
        _write_flat(tmp_path)

        found = read_entrypoints(tmp_path)

        assert [e.name for e in found] == ["mysql"]
        assert found[0].config_id == "mysql"
        assert found[0].is_sole is True

    def test_a_flat_app_with_artifact_schemas_reads_its_real_config_id(
        self, tmp_path: Path
    ) -> None:
        """FND-1680, from this module's side of the join.

        ``_generated_tree`` owns the rule that ``artifact_schemas`` is not a
        form, and ``tests/unit/app/test_generated_tree.py`` pins it there. What
        this pins is that ``read_entrypoints`` inherits it: the openapi leg
        died on ``artifact_schemas.json carries no top-level 'id'`` — a
        SetupRouteError about the wrong file, raised right here — so the check
        reading the same authority as the server is the thing under test, not
        the rule itself.
        """
        _write_flat(tmp_path)

        found = read_entrypoints(tmp_path)

        assert [(e.name, e.config_id) for e in found] == [("mysql", "mysql")]
        assert found[0].source is not None
        assert found[0].source.name == "mysql.json"

    def test_skips_when_nothing_is_generated(self, tmp_path: Path) -> None:
        """Skip, not fail: no generated tree means no setup page to check."""
        (tmp_path / "atlan.yaml").write_text("name: nothing\n")
        (tmp_path / "app" / "generated").mkdir(parents=True)

        with pytest.raises(RouteCheckSkipped, match="no generated contract"):
            read_entrypoints(tmp_path)

    def test_skips_when_the_generated_dir_is_absent(self, tmp_path: Path) -> None:
        (tmp_path / "atlan.yaml").write_text("name: nothing\n")

        with pytest.raises(RouteCheckSkipped):
            read_entrypoints(tmp_path)

    def test_fails_when_a_declared_entrypoint_has_no_config(
        self, tmp_path: Path
    ) -> None:
        """Incoherent committed artifacts are a real failure, not a skip."""
        _write_bundle(tmp_path)
        (tmp_path / "app" / "generated" / "miner" / "clickhouse-miner.json").unlink()

        with pytest.raises(SetupRouteError, match="no setup-form configmap"):
            read_entrypoints(tmp_path)

    def test_fails_when_a_config_has_no_id(self, tmp_path: Path) -> None:
        _write_bundle(tmp_path)
        path = tmp_path / "app" / "generated" / "crawler" / "clickhouse-crawler.json"
        path.write_text(json.dumps({"config": {"properties": {"a": {}}}}))

        with pytest.raises(SetupRouteError, match="no top-level 'id'"):
            read_entrypoints(tmp_path)

    def test_fails_when_a_bundle_declares_no_entrypoints(self, tmp_path: Path) -> None:
        """A nested tree with no atlan.yaml entrypoints has uncheckable cards."""
        _write_bundle(tmp_path)
        (tmp_path / "atlan.yaml").write_text("name: clickhouse\n")

        with pytest.raises(SetupRouteError, match="declares no entrypoints"):
            read_entrypoints(tmp_path)

    def test_reads_the_app_name_lowercased(self, tmp_path: Path) -> None:
        (tmp_path / "atlan.yaml").write_text("name: ClickHouse\n")

        assert read_app_identity(tmp_path).name == "clickhouse"

    def test_a_missing_atlan_yaml_is_a_clear_error(self, tmp_path: Path) -> None:
        with pytest.raises(SetupRouteError, match="cannot read"):
            read_app_identity(tmp_path)

    def test_a_nameless_atlan_yaml_is_rejected(self, tmp_path: Path) -> None:
        (tmp_path / "atlan.yaml").write_text("app_id: x\n")

        with pytest.raises(SetupRouteError, match='no top-level "name"'):
            read_app_identity(tmp_path)

    def test_entrypoint_names_are_empty_for_a_flat_app(self, tmp_path: Path) -> None:
        _write_flat(tmp_path)

        assert read_entrypoint_names(tmp_path) == []


class TestArtifactEncoding:
    """Committed artifacts are UTF-8 whatever the platform's locale encoding.

    The valid-file tests catch a locale-dependent read on Windows (cp1252); the
    invalid-file tests catch an escaping UnicodeDecodeError on every platform.
    """

    # U+201D encodes with byte 0x9D, which cp1252 cannot decode.
    _NAME = "café “data”"
    _NOT_UTF8 = b'{"id": "\xff"}'

    def test_reads_non_ascii_names_from_atlan_yaml(self, tmp_path: Path) -> None:
        (tmp_path / "atlan.yaml").write_text(
            f"name: {self._NAME}\nentrypoints:\n- name: {self._NAME}\n",
            encoding="utf-8",
        )

        assert read_app_identity(tmp_path).name == self._NAME
        assert read_entrypoint_names(tmp_path) == [self._NAME]
        assert _declares_any_entrypoint(tmp_path) is True

    def test_reads_a_non_ascii_generated_config(self, tmp_path: Path) -> None:
        # Start from a real toolkit render and change only its id, so the file
        # carries the full generated setup-form structure around the non-ASCII
        # value.
        generated = tmp_path / "app" / "generated"
        shutil.copytree(_RENDERED_BUNDLE, generated)
        (tmp_path / "atlan.yaml").write_text(
            "name: bigquery\nentrypoints:\n- name: crawler\n", encoding="utf-8"
        )
        config_path = generated / "crawler" / "bigquery-crawler.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["id"] = self._NAME
        config_path.write_text(
            json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        found = read_entrypoints(tmp_path)

        assert [e.config_id for e in found] == [self._NAME]
        assert found[0].declared == declared_inputs(config)
        assert found[0].declared

    @pytest.mark.parametrize(
        "read", [read_app_identity, read_entrypoint_names, _declares_any_entrypoint]
    )
    def test_an_atlan_yaml_that_is_not_utf8_is_a_clear_error(
        self, tmp_path: Path, read: Callable[[Path], object]
    ) -> None:
        (tmp_path / "atlan.yaml").write_bytes(self._NOT_UTF8)

        with pytest.raises(SetupRouteError, match="not valid UTF-8"):
            read(tmp_path)

    def test_a_generated_config_that_is_not_utf8_is_a_clear_error(
        self, tmp_path: Path
    ) -> None:
        _write_flat(tmp_path)
        (tmp_path / "app" / "generated" / "mysql.json").write_bytes(self._NOT_UTF8)

        with pytest.raises(SetupRouteError, match="not valid UTF-8"):
            read_entrypoints(tmp_path)


# ---------------------------------------------------------------------------
# The round trip — the two sides of the join, pinned against each other
# ---------------------------------------------------------------------------


class TestServedFormRoundTrip:
    """Does ``served_form`` really invert what the SDK's endpoint serves?

    Every other test here feeds hand-written shapes. These drive the live
    ``GET /workflows/v1/configmap/{id}`` route — the endpoint a tenant's
    ``/api/service/configmaps/<name>`` proxies to — so the committed file and
    the served response are compared through the real code on both sides. The
    committed file is a real toolkit render (``_RENDERED_BUNDLE``), so a change
    in the generated shape reaches these tests instead of a hand-written copy.

    Heracles returns the ConfigMap at the top level while the SDK wraps it in
    its standard ``{"data": ...}`` envelope, so these tests unwrap that one
    layer to stand where the check stands. That unwrapping is Heracles', and
    it is the one part of the path this repo cannot pin.
    """

    @staticmethod
    def _serve(tmp_path: Path, config_id: str) -> dict[str, Any]:
        from application_sdk.handler import service as svc_module
        from tests.unit.handler._service_support import _make_client

        original = svc_module.CONTRACT_GENERATED_DIR
        svc_module.CONTRACT_GENERATED_DIR = tmp_path / "app" / "generated"
        try:
            response = _make_client().get(f"/workflows/v1/configmap/{config_id}")
        finally:
            svc_module.CONTRACT_GENERATED_DIR = original
        assert response.status_code == 200, response.text
        # Peel the SDK's response envelope, which is what Heracles does before
        # handing the bare ConfigMap to the frontend.
        return response.json()["data"]

    @staticmethod
    def _copy_rendered_bundle(tmp_path: Path) -> Path:
        """Lay out a real toolkit render as the app's ``app/generated``.

        The source is ``tests/unit/handler/fixtures/generated_bigquery_credentials``,
        rendered from ``bigquery_contract/app.pkl`` by ``tests/regen_fixtures.py``
        and re-rendered by ``test_rendered_fixtures.py``. Returns the crawler's
        committed workflow config.
        """
        shutil.copytree(_RENDERED_BUNDLE, tmp_path / "app" / "generated")
        return tmp_path / "app" / "generated" / "crawler" / "bigquery-crawler.json"

    def test_the_served_form_declares_everything_the_contract_does(
        self, tmp_path: Path
    ) -> None:
        """The whole check, end to end, through the real endpoint.

        If ``served_form`` read one nesting level too deep or too shallow,
        this fails — which is exactly the mistake the differing depths invite.
        """
        committed = json.loads(self._copy_rendered_bundle(tmp_path).read_text())

        body = self._serve(tmp_path, "bigquery-crawler")

        assert body["metadata"]["name"] == "bigquery-crawler"
        assert (
            form_shortfall(
                Entrypoint(
                    name="crawler",
                    config_id="bigquery-crawler",
                    declared=declared_inputs(committed),
                ),
                served_form(body),
            )
            is None
        )

    def test_a_form_missing_a_contract_input_is_caught(self, tmp_path: Path) -> None:
        """A genuinely stale served schema must fail, not just a version gap.

        The prototype's subset check passed against a tenant one patch version
        behind — but only because that migration produced byte-identical
        configs, so it never demonstrated it could catch a real shortfall. This
        serves a form with an input deleted and proves it does.
        """
        path = self._copy_rendered_bundle(tmp_path)
        committed = json.loads(path.read_text())
        declared = declared_inputs(committed)

        # The deployed image serves a form that predates `extraction-method`
        # being added — i.e. one input short of the committed contract.
        stale = json.loads(path.read_text())
        del stale["config"]["properties"]["extraction-method"]
        path.write_text(json.dumps(stale))

        body = self._serve(tmp_path, "bigquery-crawler")
        reason = form_shortfall(
            Entrypoint(name="crawler", config_id="bigquery-crawler", declared=declared),
            served_form(body),
        )

        assert reason is not None
        assert "extraction-method" in reason

    def test_the_endpoint_rejects_a_name_it_does_not_know(self, tmp_path: Path) -> None:
        """The negative control's premise, pinned against the real endpoint.

        Every 200 the check trusts is worthless if the endpoint answers 200 for
        unknown names. The live check asserts this against the tenant; this
        asserts the SDK server it proxies to behaves that way at all.
        """
        from application_sdk.handler import service as svc_module
        from tests.unit.handler._service_support import _make_client

        self._copy_rendered_bundle(tmp_path)
        original = svc_module.CONTRACT_GENERATED_DIR
        svc_module.CONTRACT_GENERATED_DIR = tmp_path / "app" / "generated"
        try:
            response = _make_client().get(
                "/workflows/v1/configmap/bigquery-nonexistent-setup-route-check"
            )
        finally:
            svc_module.CONTRACT_GENERATED_DIR = original

        assert response.status_code in (400, 403, 404)
