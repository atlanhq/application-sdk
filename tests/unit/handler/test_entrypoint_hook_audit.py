"""The startup audit names every per-entry-point hook that shadows or is ignored.

Per request, a sync ``def`` hook falls through at DEBUG and a module hook
silently pre-empts an overridden ``Handler`` method.
``audit_entrypoint_hooks`` resolves the hooks once at service start, on the
worker's handler service and on the consolidated API host, and WARNs about each.
"""

from __future__ import annotations

import sys
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

import msgspec
import pytest

from application_sdk.handler import _dispatch, asgi
from application_sdk.handler import service as service_module
from application_sdk.handler._dispatch import HookFinding, audit_entrypoint_hooks
from application_sdk.handler.base import DefaultHandler, Handler
from application_sdk.handler.contracts import (
    AuthInput,
    AuthOutput,
    AuthStatus,
    ManifestInput,
    MetadataInput,
    MetadataOutput,
    SqlMetadataOutput,
)
from application_sdk.handler.service import create_app_handler_service

_PKG = "hookaudit_pkg"


def _install(
    monkeypatch: pytest.MonkeyPatch,
    package: str,
    segment: str,
    module: str,
    **attrs: Callable[..., Any],
) -> None:
    """Install ``<package>.<segment>.<module>`` with *attrs* in ``sys.modules``."""
    for parent in (package, f"{package}.{segment}"):
        if parent not in sys.modules:
            pkg = types.ModuleType(parent)
            pkg.__path__ = []  # type: ignore[attr-defined]
            monkeypatch.setitem(sys.modules, parent, pkg)
    mod = types.ModuleType(f"{package}.{segment}.{module}")
    for name, value in attrs.items():
        setattr(mod, name, value)
    monkeypatch.setitem(sys.modules, f"{package}.{segment}.{module}", mod)


async def _async_test_auth(input: AuthInput, ctx: object) -> AuthOutput:
    return AuthOutput(status=AuthStatus.SUCCESS)


def _sync_fetch_metadata(input: MetadataInput, ctx: object) -> MetadataOutput:
    return SqlMetadataOutput(objects=[])


async def _async_compute_manifest(manifest: dict, fe_inputs: dict) -> dict:  # type: ignore[type-arg]
    return manifest


def _sync_compute_manifest(manifest: dict, fe_inputs: dict) -> dict:  # type: ignore[type-arg]
    return manifest


class _OverridesAuthAndManifest(Handler):
    async def test_auth(self, input: AuthInput) -> AuthOutput:
        return AuthOutput(status=AuthStatus.SUCCESS)

    async def preflight_check(self, input: Any) -> Any:  # pragma: no cover
        raise NotImplementedError

    async def fetch_metadata(self, input: MetadataInput) -> MetadataOutput:
        return SqlMetadataOutput(objects=[])

    async def compute_manifest(self, input: ManifestInput) -> dict[str, Any] | None:
        return None


def _audit(
    handler: Handler, entrypoints: list[str], *, serves_core_hooks: bool = True
) -> tuple[list[HookFinding], mock.MagicMock]:
    with mock.patch.object(_dispatch, "logger") as log:
        findings = audit_entrypoint_hooks(
            handler,
            entrypoints,
            app_package=_PKG,
            serves_core_hooks=serves_core_hooks,
        )
    return findings, log


class TestAuditEntrypointHooks:
    def test_a_sync_handler_hook_is_named_as_ignored(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install(
            monkeypatch, _PKG, "crawler", "handler", fetch_metadata=_sync_fetch_metadata
        )
        findings, log = _audit(DefaultHandler(), ["crawler"])
        assert findings == [
            HookFinding(
                "crawler", f"{_PKG}.crawler.handler.fetch_metadata", "not_async"
            )
        ]
        (call,) = log.warning.call_args_list
        assert "sync def" in call.args[0]
        assert call.args[1:] == (
            f"{_PKG}.crawler.handler.fetch_metadata",
            "crawler",
            "DefaultHandler.fetch_metadata",
        )

    def test_a_hook_shadowing_an_overridden_method_is_named(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install(monkeypatch, _PKG, "crawler", "handler", test_auth=_async_test_auth)
        findings, log = _audit(_OverridesAuthAndManifest(), ["crawler"])
        assert findings == [
            HookFinding(
                "crawler", f"{_PKG}.crawler.handler.test_auth", "shadows_handler"
            )
        ]
        (call,) = log.warning.call_args_list
        assert "pre-empts" in call.args[0]
        assert call.args[2] == "_OverridesAuthAndManifest.test_auth"

    def test_a_hook_over_default_handler_or_an_unoverridden_op_is_fine(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``DefaultHandler``'s pass-through and ``Handler.warmup`` are not app
        code, so a hook replacing them shadows nothing."""

        async def warmup(input: object, ctx: object) -> object:  # pragma: no cover
            raise NotImplementedError

        _install(
            monkeypatch,
            _PKG,
            "crawler",
            "handler",
            test_auth=_async_test_auth,
            warmup=warmup,
        )
        findings, log = _audit(DefaultHandler(), ["crawler"])
        assert findings == []
        findings, log = _audit(_OverridesAuthAndManifest(), ["crawler"])
        assert [f.hook.rsplit(".", 1)[1] for f in findings] == ["test_auth"]

    def test_core_compute_manifest_on_the_worker(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install(
            monkeypatch, _PKG, "a", "core", compute_manifest=_sync_compute_manifest
        )
        _install(
            monkeypatch, _PKG, "b", "core", compute_manifest=_async_compute_manifest
        )
        with pytest.warns(DeprecationWarning):
            findings, _ = _audit(DefaultHandler(), ["a", "b"])
        assert findings == [
            HookFinding("a", f"{_PKG}.a.core.compute_manifest", "not_async")
        ]
        with pytest.warns(DeprecationWarning):
            findings, _ = _audit(_OverridesAuthAndManifest(), ["b"])
        assert findings == [
            HookFinding("b", f"{_PKG}.b.core.compute_manifest", "shadows_handler")
        ]

    def test_core_compute_manifest_is_deprecated_on_the_worker(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Every worker-served ``core.compute_manifest`` gets a notice naming the
        replacement and the removal version, and a WARNING naming the hook."""
        _install(
            monkeypatch, _PKG, "b", "core", compute_manifest=_async_compute_manifest
        )
        with pytest.warns(DeprecationWarning) as caught:
            findings, log = _audit(DefaultHandler(), ["b"])
        assert findings == []
        (notice,) = [str(w.message) for w in caught]
        assert "Handler.compute_manifest" in notice
        assert "v4.0.0" in notice
        (call,) = log.warning.call_args_list
        assert call.args[1] == f"{_PKG}.b.core.compute_manifest"
        assert "deprecated" in call.args[0]

    def test_core_compute_manifest_is_not_served_on_the_api_host(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install(
            monkeypatch, _PKG, "b", "core", compute_manifest=_async_compute_manifest
        )
        findings, log = _audit(DefaultHandler(), ["b"], serves_core_hooks=False)
        assert findings == [
            HookFinding("b", f"{_PKG}.b.core.compute_manifest", "not_served")
        ]
        (call,) = log.warning.call_args_list
        assert "never runs on the consolidated API host" in call.args[0]
        assert call.args[3] == "the generated manifest"

    def test_kebab_entry_points_resolve_to_their_snake_segment(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install(
            monkeypatch,
            _PKG,
            "asset_export",
            "handler",
            fetch_metadata=_sync_fetch_metadata,
        )
        findings, _ = _audit(DefaultHandler(), ["asset-export"])
        assert [f.entrypoint for f in findings] == ["asset-export"]

    def test_empty_malformed_and_hookless_entry_points_are_skipped(self) -> None:
        findings, log = _audit(DefaultHandler(), ["", "../evil", "no-such-ep"])
        assert findings == []
        log.warning.assert_not_called()

    def test_a_broken_hook_module_is_reported_and_the_rest_still_checked(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install(
            monkeypatch, _PKG, "good", "handler", fetch_metadata=_sync_fetch_metadata
        )
        real_import = _dispatch._import_optional_app_module

        def _import(dotted: str) -> types.ModuleType | None:
            if dotted == f"{_PKG}.broken.handler":
                raise ModuleNotFoundError("No module named 'somedep'", name="somedep")
            return real_import(dotted)

        monkeypatch.setattr(_dispatch, "_import_optional_app_module", _import)
        findings, log = _audit(DefaultHandler(), ["broken", "good"])
        assert [f.entrypoint for f in findings] == ["good"]
        assert log.warning.call_args_list[0].args[1] == f"{_PKG}.broken.handler"


def _write_form(generated: Path, entrypoint: str) -> None:
    directory = generated / entrypoint
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{entrypoint}.json").write_bytes(msgspec.json.encode({"config": {}}))


class TestStartup:
    def test_the_worker_service_audits_at_creation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(service_module, "CONTRACT_GENERATED_DIR", tmp_path)
        _write_form(tmp_path, "crawler")
        _install(
            monkeypatch,
            "app",
            "crawler",
            "core",
            compute_manifest=_sync_compute_manifest,
        )
        with (
            mock.patch.object(_dispatch, "logger") as log,
            pytest.warns(DeprecationWarning),
        ):
            create_app_handler_service(DefaultHandler(), app_name="hook-audit")
        calls = log.warning.call_args_list
        assert [c.args[1] for c in calls] == ["app.crawler.core.compute_manifest"] * 2
        assert "deprecated" in calls[0].args[0]
        assert "sync def" in calls[1].args[0]

    def test_the_api_host_audits_at_build(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_form(tmp_path, "crawler")
        _install(
            monkeypatch,
            _PKG,
            "crawler",
            "core",
            compute_manifest=_async_compute_manifest,
        )
        with mock.patch.object(_dispatch, "logger") as log:
            asgi.build_asgi_app(
                DefaultHandler(),
                app_name="hook-audit",
                app_package=_PKG,
                generated_dir=tmp_path,
                object_store=None,
            )
        (call,) = log.warning.call_args_list
        assert call.args[1] == f"{_PKG}.crawler.core.compute_manifest"
        assert "consolidated API host" in call.args[0]
