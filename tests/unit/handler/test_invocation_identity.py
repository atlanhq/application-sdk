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
