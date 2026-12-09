"""A handler invocation's context names the app it runs for (FND-4116)."""

from __future__ import annotations

from application_sdk.handler.context import AppIdentity, bind_invocation_context


class TestInvocationIdentity:
    def test_an_identity_stamps_the_apps_id_and_version(self) -> None:
        identity = AppIdentity("app-a", app_id="id-a", version="1.0.0")
        with bind_invocation_context(identity, []) as ctx:
            assert (ctx.app_name, ctx.app_id, ctx.app_version) == (
                "app-a",
                "id-a",
                "1.0.0",
            )

    def test_a_bare_name_leaves_id_and_version_unset(self) -> None:
        with bind_invocation_context("app-b", []) as ctx:
            assert (ctx.app_name, ctx.app_id, ctx.app_version) == ("app-b", None, None)

    def test_this_process_reads_the_process_values(self, monkeypatch) -> None:
        monkeypatch.setattr("application_sdk.constants.APP_ID", "proc-id")
        monkeypatch.setattr("application_sdk.constants.APPLICATION_VERSION", "2.0.0")
        assert AppIdentity.of_this_process("app-c") == AppIdentity(
            "app-c", app_id="proc-id", version="2.0.0"
        )

    def test_unset_process_values_read_as_none(self, monkeypatch) -> None:
        monkeypatch.setattr("application_sdk.constants.APP_ID", "")
        monkeypatch.setattr("application_sdk.constants.APPLICATION_VERSION", "")
        assert AppIdentity.of_this_process("app-d") == AppIdentity("app-d")
