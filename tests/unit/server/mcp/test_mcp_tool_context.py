"""An MCP tool call runs with an app and task context bound.

A task reads ``self.logger``, ``self.context.run_id``, ``self.task_context`` and
the stores; on a bare ``App`` instance each of those raises ``AppContextError``.
The Temporal activity path binds a context before the task body runs, so the
MCP path has to as well, or most real tasks cannot be tools: the failure shows
only at call time, as an error in the AI client.

Driven like the other MCP tests: a real App registered with the real
registries, a real FastMCP server, fastmcp's in-memory client.
"""

import os
from collections.abc import Iterator
from dataclasses import dataclass, field

import pytest
from fastmcp import Client
from loguru import logger as loguru_logger

from application_sdk.app.base import App
from application_sdk.app.registry import AppRegistry, TaskRegistry
from application_sdk.app.task import task
from application_sdk.contracts.base import Input, Output
from application_sdk.infrastructure.context import (
    InfrastructureContext,
    clear_infrastructure,
    set_infrastructure,
)
from application_sdk.server.mcp import MCPServer
from application_sdk.server.mcp.decorators import mcp_tool
from application_sdk.testing import MockStateStore

APP_NAME = "mcp-context-probe-app"


class CtxInput(Input):
    value: str = ""


class CtxOutput(Output):
    run_id: str = ""
    workflow_id: str = ""
    correlation_id: str = ""
    task_name: str = ""
    app_name: str = ""


@dataclass
class Seen:
    """What the tool bodies observed, for the assertions."""

    instances: list[App] = field(default_factory=list)
    scratch_dirs: list[str] = field(default_factory=list)
    state_stores: list[object] = field(default_factory=list)


@pytest.fixture
def seen(
    clean_app_registry: AppRegistry,
    clean_task_registry: TaskRegistry,
) -> Iterator[Seen]:
    observed = Seen()

    class McpContextProbeApp(App):
        name = APP_NAME

        async def run(self, input: CtxInput) -> CtxOutput:
            return CtxOutput()

        @task
        @mcp_tool(name="uses_context", description="Reads the bound context")
        async def uses_context(self, input: CtxInput) -> CtxOutput:
            observed.instances.append(self)
            self.logger.info("MCP tool body ran for %s", input.value)
            return CtxOutput(
                run_id=self.context.run_id,
                workflow_id=self.context.workflow_id,
                correlation_id=self.correlation_id,
                task_name=self.task_context.task_name,
                app_name=self.context.app_name,
            )

        @task
        @mcp_tool(name="writes_scratch", description="Writes a scratch file")
        async def writes_scratch(self, input: CtxInput) -> CtxOutput:
            path = self.run_scratch_dir
            os.makedirs(path, exist_ok=True)
            with open(os.path.join(path, "probe.txt"), "w") as handle:
                handle.write(input.value)
            observed.scratch_dirs.append(path)
            if input.value == "fail":
                raise RuntimeError("tool failed after writing")
            return CtxOutput(run_id=self.run_id)

        @task
        @mcp_tool(name="reads_store", description="Reads the state store")
        async def reads_store(self, input: CtxInput) -> CtxOutput:
            observed.state_stores.append(self.context._state_store)
            return CtxOutput()

    yield observed


@pytest.fixture
async def mcp_server(seen: Seen) -> MCPServer:
    server = MCPServer(application_name=APP_NAME)
    await server.register_tools_from_registry(APP_NAME)
    return server


class TestContextBound:
    async def test_tool_using_logger_and_context_succeeds(
        self, mcp_server: MCPServer
    ) -> None:
        """The issue's done-when: ``self.logger`` and ``self.context.run_id`` work."""
        async with Client(mcp_server.server) as client:
            result = await client.call_tool(
                "uses_context", {"input": {"value": "a"}}, raise_on_error=False
            )

        assert not result.is_error, result.content
        out = result.structured_content
        assert out is not None
        assert out["run_id"]
        assert out["workflow_id"] == "mcp-uses_context"
        assert out["task_name"] == "uses_context"
        assert out["app_name"] == APP_NAME
        # No correlation context on an in-memory call: falls back to the run id.
        assert out["correlation_id"] == out["run_id"]

    async def test_each_call_gets_its_own_run_id(self, mcp_server: MCPServer) -> None:
        async with Client(mcp_server.server) as client:
            first = await client.call_tool("uses_context", {"input": {"value": "a"}})
            second = await client.call_tool("uses_context", {"input": {"value": "b"}})

        assert first.structured_content is not None
        assert second.structured_content is not None
        assert first.structured_content["run_id"] != second.structured_content["run_id"]

    async def test_context_is_unbound_after_the_call(
        self, mcp_server: MCPServer, seen: Seen
    ) -> None:
        """The instance does not keep the call's context, as on the activity path."""
        async with Client(mcp_server.server) as client:
            await client.call_tool("uses_context", {"input": {"value": "a"}})

        (instance,) = seen.instances
        assert instance._context is None
        assert instance._task_context is None


class TestInfrastructure:
    async def test_process_infrastructure_is_attached(
        self, mcp_server: MCPServer, seen: Seen
    ) -> None:
        store = MockStateStore()
        set_infrastructure(InfrastructureContext(state_store=store))
        try:
            async with Client(mcp_server.server) as client:
                await client.call_tool("reads_store", {"input": {}})
        finally:
            clear_infrastructure()

        assert seen.state_stores == [store]


class TestScratchDir:
    async def test_scratch_dir_removed_after_success(
        self, mcp_server: MCPServer, seen: Seen
    ) -> None:
        async with Client(mcp_server.server) as client:
            result = await client.call_tool("writes_scratch", {"input": {"value": "x"}})

        assert not result.is_error
        (path,) = seen.scratch_dirs
        assert not os.path.exists(path)

    async def test_scratch_dir_removed_after_failure(
        self, mcp_server: MCPServer, seen: Seen
    ) -> None:
        async with Client(mcp_server.server) as client:
            result = await client.call_tool(
                "writes_scratch", {"input": {"value": "fail"}}, raise_on_error=False
            )

        assert result.is_error
        (path,) = seen.scratch_dirs
        assert not os.path.exists(path)


class TestLogRecords:
    async def test_task_log_record_carries_mcp_workflow_id(
        self, mcp_server: MCPServer
    ) -> None:
        """``self.logger`` records carry ``workflow_id=mcp-<tool name>``.

        ``AppContext.logger`` binds only app name, run ID and correlation ID,
        and no Temporal execution context adds the workflow ID on this path,
        so the MCP call binds it, or the ``mcp-`` filter finds nothing.
        """
        records: list[dict[str, object]] = []
        sink_id = loguru_logger.add(
            lambda message: records.append(dict(message.record["extra"])),
            level="INFO",
        )
        try:
            async with Client(mcp_server.server) as client:
                result = await client.call_tool(
                    "uses_context", {"input": {"value": "a"}}
                )
        finally:
            loguru_logger.remove(sink_id)

        assert result.structured_content is not None
        # Found by run ID, not app_name: the SDK logger stamps app_name with the
        # run's value (ADR-0025), which an MCP call outside a workflow doesn't set.
        run_id = result.structured_content["run_id"]
        task_records = [r for r in records if r.get("run_id") == run_id]
        assert task_records, records
        assert {r["workflow_id"] for r in task_records} == {"mcp-uses_context"}
