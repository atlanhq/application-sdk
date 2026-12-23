"""Unit tests for MCPServer.register_tools_from_registry() (v3 discovery path).

These tests run against **real fastmcp** — there is no FastMCP mock in this
module. A real ``App`` subclass registers itself with the real ``AppRegistry`` /
``TaskRegistry``, and the server is driven through fastmcp's in-memory client
transport (``fastmcp.Client(server)``), so the advertised JSON schema is the one
fastmcp actually generates and every call goes through fastmcp's own argument
validation and result serialization. Nothing external is involved: no port, no
subprocess, no Temporal server.

Why no mock: mocking FastMCP is what let three breaks ship. A ``MagicMock``
accepts any constructor kwarg (so the fastmcp 2.x ``on_duplicate_tools=``
survived the 3.x bump), auto-creates any method (so the removed ``get_tools()``
still "worked"), and never builds a tool schema (so ``self`` leaking into every
tool's schema was invisible). Each of those is asserted here behaviourally.

Test Case Summary:
+-------------------------------------------+-------------------------------------------+
| Test                                      | Purpose                                   |
+-------------------------------------------+-------------------------------------------+
| test_only_visible_decorated_tasks_exposed | visible @mcp_tool tasks are the only      |
|                                           | tools: hidden, plain and inherited        |
|                                           | @task methods are absent                  |
| test_schema_omits_self                    | tool schema carries `input` only — `self` |
|                                           | must not leak (real fastmcp schema gen)   |
| test_name_and_description_from_decorator  | decorator name/description reach the wire |
| test_call_returns_task_result             | a real MCP call executes the task body    |
| test_each_call_binds_fresh_app_instance   | per-call App instantiation, mirroring the |
|                                           | Temporal activity path                    |
| test_duplicate_tool_name_is_an_error      | on_duplicate="error" is really wired      |
|                                           | (fastmcp's default only warns)            |
| test_http_app_exposes_mcp_route           | http_app() builds on the pinned fastmcp / |
|                                           | starlette pair and serves /mcp            |
| test_app_with_no_tasks_registers_nothing  | unknown app registers no tools            |
+-------------------------------------------+-------------------------------------------+
"""

import asyncio
import os
from collections.abc import AsyncIterator

import msgspec
import pytest
from fastmcp import Client

from application_sdk.app.base import App
from application_sdk.app.registry import AppRegistry, TaskRegistry
from application_sdk.app.task import task
from application_sdk.constants import MCP_METADATA_KEY
from application_sdk.server.mcp import MCPServer
from application_sdk.server.mcp.decorators import mcp_tool
from application_sdk.server.mcp.server import _tool_timeout_seconds
from tests.unit.server.mcp.conftest import APP_NAME, ProbeApp, ProbeInput, ProbeOutput


@pytest.fixture
async def mcp_server(probe: ProbeApp) -> MCPServer:
    """A real MCPServer with the probe app's tools registered."""
    server = MCPServer(application_name=APP_NAME)
    await server.register_tools_from_registry(APP_NAME)
    return server


# ---------------------------------------------------------------------------
# Discovery — what the client actually sees
# ---------------------------------------------------------------------------


class TestToolDiscovery:
    async def test_only_visible_decorated_tasks_exposed(
        self, mcp_server: MCPServer
    ) -> None:
        """visible=True @mcp_tool tasks, and nothing else.

        The probe app also carries a hidden tool, an undecorated @task, and the
        @task methods it inherits from App (cleanup_files, upload, ...) — none
        of which may be advertised.
        """
        async with Client(mcp_server.server) as client:
            names = {tool.name for tool in await client.list_tools()}

        assert names == {"fetch_schemas"}

    async def test_schema_omits_self(self, mcp_server: MCPServer) -> None:
        """The tool schema must carry the task's Input and nothing else.

        TaskMetadata.func is the unbound method; handing it to FastMCP directly
        put ``self`` in the schema as a required argument and every call died
        with "Missing required argument: self". This asserts against the schema
        fastmcp really generates, which is what makes it a regression test.
        """
        async with Client(mcp_server.server) as client:
            tool = next(
                t for t in await client.list_tools() if t.name == "fetch_schemas"
            )

        assert set(tool.input_schema["properties"]) == {"input"}
        assert tool.input_schema["required"] == ["input"]
        assert "self" not in msgspec.json.encode(tool.input_schema).decode()

    async def test_name_and_description_from_decorator(
        self, mcp_server: MCPServer
    ) -> None:
        async with Client(mcp_server.server) as client:
            tool = next(
                t for t in await client.list_tools() if t.name == "fetch_schemas"
            )

        assert tool.description == "Fetch all schemas"


# ---------------------------------------------------------------------------
# Execution — a real MCP call, end to end in-process
# ---------------------------------------------------------------------------


class TestToolExecution:
    async def test_call_returns_task_result(self, mcp_server: MCPServer) -> None:
        async with Client(mcp_server.server) as client:
            result = await client.call_tool("fetch_schemas", {"input": {"value": "a"}})

        assert result.structured_content is not None
        assert result.structured_content["result"] == "schemas:a"

    async def test_each_call_binds_fresh_app_instance(
        self, mcp_server: MCPServer, probe: ProbeApp
    ) -> None:
        """Each call runs against its own App instance, as on the Temporal path."""
        async with Client(mcp_server.server) as client:
            await client.call_tool("fetch_schemas", {"input": {"value": "a"}})
            await client.call_tool("fetch_schemas", {"input": {"value": "b"}})

        assert len(probe.instances) == 2
        assert all(isinstance(i, probe.app_cls) for i in probe.instances)
        assert probe.instances[0] is not probe.instances[1]


# ---------------------------------------------------------------------------
# fastmcp wiring — the API surface the mocks used to hide
# ---------------------------------------------------------------------------


class TestFastMCPWiring:
    async def test_duplicate_tool_name_is_an_error(self, mcp_server: MCPServer) -> None:
        """``on_duplicate="error"`` has to reach the real FastMCP constructor.

        fastmcp's default is to warn and replace, so a second registration
        raising is the observable proof the kwarg landed — the fastmcp 2.x
        spelling (``on_duplicate_tools=``) is a TypeError on 3.x and never gets
        this far.
        """
        with pytest.raises(ValueError, match="already exists"):
            await mcp_server.register_tools_from_registry(APP_NAME)

    async def test_http_app_exposes_mcp_route(self, mcp_server: MCPServer) -> None:
        """http_app() must build against the pinned fastmcp/starlette pair."""
        http_app = await mcp_server.get_http_app()

        assert "/mcp" in {getattr(route, "path", "") for route in http_app.routes}

    async def test_app_with_no_tasks_registers_nothing(self) -> None:
        server = MCPServer(application_name="unregistered-app")

        await server.register_tools_from_registry("unregistered-app")

        assert await server.server.list_tools() == []


# ---------------------------------------------------------------------------
# @mcp_tool extras — what reaches FastMCP.tool at registration
# ---------------------------------------------------------------------------

EXTRAS_APP_NAME = "mcp-extras-app"


class TestDecoratorExtrasAtRegistration:
    async def test_positional_extra_no_longer_stops_registration(
        self,
        clean_app_registry: AppRegistry,
        clean_task_registry: TaskRegistry,
    ) -> None:
        """A deprecated positional extra warns and registers; it used to raise TypeError at startup."""
        with pytest.warns(DeprecationWarning, match=r"mcp_tool\(\*args\)"):

            class ExtrasApp(App):
                name = EXTRAS_APP_NAME

                async def run(self, input: ProbeInput) -> ProbeOutput:
                    return ProbeOutput(result=input.value)

                @task
                @mcp_tool("legacy_tool", "Legacy tool", True, "extra")
                async def legacy_tool(self, input: ProbeInput) -> ProbeOutput:
                    return ProbeOutput(result="legacy")

        server = MCPServer(application_name=EXTRAS_APP_NAME)
        await server.register_tools_from_registry(EXTRAS_APP_NAME)

        assert [t.name for t in await server.server.list_tools()] == ["legacy_tool"]

    async def test_keyword_extras_reach_fastmcp(
        self,
        clean_app_registry: AppRegistry,
        clean_task_registry: TaskRegistry,
    ) -> None:
        """A keyword @mcp_tool accepts is one FastMCP.tool applies to the tool."""

        class TaggedApp(App):
            name = EXTRAS_APP_NAME

            async def run(self, input: ProbeInput) -> ProbeOutput:
                return ProbeOutput(result=input.value)

            @task
            @mcp_tool(name="tagged_tool", tags={"metadata"}, title="Tagged tool")
            async def tagged_tool(self, input: ProbeInput) -> ProbeOutput:
                return ProbeOutput(result="tagged")

        server = MCPServer(application_name=EXTRAS_APP_NAME)
        await server.register_tools_from_registry(EXTRAS_APP_NAME)

        (tool,) = await server.server.list_tools()
        assert tool.tags == {"metadata"}
        assert tool.title == "Tagged tool"


# ---------------------------------------------------------------------------
# Time bound — a call is bounded by the task's own timeout
# ---------------------------------------------------------------------------

TIMEOUT_APP_NAME = "mcp-timeout-app"
#: How long a hung call may take before the test fails; well above the 1 s
#: task bound, so a loaded runner does not trip it.
REGRESSION_BOUND_SECONDS = 30.0


@pytest.fixture
async def timeout_server(
    clean_app_registry: AppRegistry,
    clean_task_registry: TaskRegistry,
) -> AsyncIterator[tuple[MCPServer, list[str]]]:
    """A server whose tools declare every source of a call's time bound."""
    scratch_dirs: list[str] = []

    class TimeoutApp(App):
        name = TIMEOUT_APP_NAME

        async def run(self, input: ProbeInput) -> ProbeOutput:
            return ProbeOutput(result=input.value)

        @task(timeout_seconds=1)
        @mcp_tool(name="slow_tool", description="Outlives its task timeout")
        async def slow_tool(self, input: ProbeInput) -> ProbeOutput:
            path = self.run_scratch_dir
            os.makedirs(path, exist_ok=True)
            scratch_dirs.append(path)
            await asyncio.Event().wait()  # hangs, as on a dead source socket
            return ProbeOutput(result="finished")

        @task(timeout_seconds=1)
        @mcp_tool(name="swallowing_tool", description="Swallows its cancellation")
        async def swallowing_tool(self, input: ProbeInput) -> ProbeOutput:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                pass  # deliberately swallowed: the bound must still hold
            return ProbeOutput(result="late")

        @task(timeout_seconds=60)
        @mcp_tool(name="fast_tool", description="Finishes inside its timeout")
        async def fast_tool(self, input: ProbeInput) -> ProbeOutput:
            return ProbeOutput(result="fast")

        @task(timeout_seconds=600, schedule_to_close_seconds=30)
        @mcp_tool(name="capped_tool", description="Total ceiling below attempt")
        async def capped_tool(self, input: ProbeInput) -> ProbeOutput:
            return ProbeOutput(result="capped")

        @task(timeout_seconds=600)
        @mcp_tool(name="tightened_tool", description="Tighter MCP timeout", timeout=5)
        async def tightened_tool(self, input: ProbeInput) -> ProbeOutput:
            return ProbeOutput(result="tightened")

        @task(timeout_seconds=20)
        @mcp_tool(name="loosened_tool", description="Looser MCP timeout", timeout=900)
        async def loosened_tool(self, input: ProbeInput) -> ProbeOutput:
            return ProbeOutput(result="loosened")

        @task(timeout_seconds=40)
        @mcp_tool(name="unbounded_tool", description="MCP timeout=None", timeout=None)
        async def unbounded_tool(self, input: ProbeInput) -> ProbeOutput:
            return ProbeOutput(result="unbounded")

        @task(timeout_seconds=60)
        @mcp_tool(name="driver_timeout_tool", description="Raises TimeoutError")
        async def driver_timeout_tool(self, input: ProbeInput) -> ProbeOutput:
            raise TimeoutError("socket read timed out")

    server = MCPServer(application_name=TIMEOUT_APP_NAME)
    await server.register_tools_from_registry(TIMEOUT_APP_NAME)
    yield server, scratch_dirs


class TestTaskTimeoutBoundsTheCall:
    async def test_call_outliving_task_timeout_errors_at_the_timeout(
        self, timeout_server: tuple[MCPServer, list[str]]
    ) -> None:
        """A hung tool declared @task(timeout_seconds=1) is answered with a timeout; it used to run forever."""
        server, _ = timeout_server
        async with Client(server.server) as client:
            # The tool never returns on its own, so only the 1 s task bound
            # can end the call. The wait_for bound only decides how long a
            # regression takes to fail.
            result = await asyncio.wait_for(
                client.call_tool(
                    "slow_tool", {"input": {"value": "a"}}, raise_on_error=False
                ),
                timeout=REGRESSION_BOUND_SECONDS,
            )

        assert result.is_error
        text = "".join(getattr(block, "text", "") for block in result.content)
        assert text == "Tool 'slow_tool' timed out after 1s"

    async def test_tool_swallowing_cancellation_still_times_out(
        self, timeout_server: tuple[MCPServer, list[str]]
    ) -> None:
        """A tool that catches the cancellation and returns is not answered with success."""
        server, _ = timeout_server
        async with Client(server.server) as client:
            result = await asyncio.wait_for(
                client.call_tool(
                    "swallowing_tool", {"input": {"value": "a"}}, raise_on_error=False
                ),
                timeout=REGRESSION_BOUND_SECONDS,
            )

        assert result.is_error
        text = "".join(getattr(block, "text", "") for block in result.content)
        assert text == "Tool 'swallowing_tool' timed out after 1s"

    async def test_timed_out_call_removes_its_scratch_dir(
        self, timeout_server: tuple[MCPServer, list[str]]
    ) -> None:
        """Cancellation still runs the call's cleanup: its scratch directory is gone."""
        server, scratch_dirs = timeout_server
        async with Client(server.server) as client:
            await asyncio.wait_for(
                client.call_tool(
                    "slow_tool", {"input": {"value": "a"}}, raise_on_error=False
                ),
                timeout=REGRESSION_BOUND_SECONDS,
            )

        (path,) = scratch_dirs
        assert not os.path.exists(path)

    async def test_call_inside_timeout_succeeds(
        self, timeout_server: tuple[MCPServer, list[str]]
    ) -> None:
        server, _ = timeout_server
        async with Client(server.server) as client:
            result = await client.call_tool("fast_tool", {"input": {"value": "a"}})

        assert result.structured_content is not None
        assert result.structured_content["result"] == "fast"

    @pytest.mark.parametrize(
        ("tool_name", "expected_timeout"),
        [
            pytest.param("fast_tool", 60.0, id="task-timeout"),
            pytest.param("capped_tool", 30.0, id="schedule-to-close-caps-it"),
            pytest.param("tightened_tool", 5.0, id="mcp-timeout-tightens"),
            pytest.param("loosened_tool", 20.0, id="mcp-timeout-cannot-loosen"),
            pytest.param("unbounded_tool", 40.0, id="mcp-timeout-none-keeps-bound"),
        ],
    )
    async def test_bound_resolution(
        self,
        timeout_server: tuple[MCPServer, list[str]],
        tool_name: str,
        expected_timeout: float,
    ) -> None:
        """The bound is the task's, never wider and never absent."""
        (task_meta,) = [
            meta
            for meta in TaskRegistry.get_instance().get_tasks_for_app(TIMEOUT_APP_NAME)
            if meta.name == tool_name
        ]
        mcp_metadata = getattr(task_meta.func, MCP_METADATA_KEY)

        assert _tool_timeout_seconds(task_meta, mcp_metadata) == expected_timeout

    async def test_bound_is_not_handed_to_fastmcp(
        self, timeout_server: tuple[MCPServer, list[str]]
    ) -> None:
        """The SDK wrapper enforces the bound, so fastmcp's own timeout stays off.

        fastmcp's timeout answers a masked "Error calling tool" and logs a
        traceback through its stdlib logger; two timers would also race.
        """
        server, _ = timeout_server
        tool = await server.server.get_tool("tightened_tool")

        assert tool is not None
        assert tool.timeout is None

    async def test_tool_raising_timeout_error_is_a_failure_not_a_timeout(
        self, timeout_server: tuple[MCPServer, list[str]]
    ) -> None:
        """A TimeoutError the tool raises itself is answered as an internal error."""
        server, _ = timeout_server
        async with Client(server.server) as client:
            result = await client.call_tool(
                "driver_timeout_tool", {"input": {"value": "a"}}, raise_on_error=False
            )

        assert result.is_error
        text = "".join(getattr(block, "text", "") for block in result.content)
        assert text == "Tool 'driver_timeout_tool' failed with an internal error"
