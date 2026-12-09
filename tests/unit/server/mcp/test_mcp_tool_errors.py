"""An MCP tool that raises must not hand its raw exception text to the caller.

MCP callers are AI clients outside the pod: whatever a tool failure says lands
in their transcripts. These tests drive a real FastMCP server through the
in-memory client (as ``test_mcp_server_v3.py`` does) with tools that raise
exceptions holding synthetic secrets, and assert on what the client receives
and on what fastmcp's own stdlib logger prints.

Test Case Summary:
+------------------------------------------------+------------------------------------------+
| Test                                           | Purpose                                  |
+------------------------------------------------+------------------------------------------+
| test_unexpected_exception_text_never_reaches.. | a non-AppError answers a fixed message:  |
|                                                | none of its text, secret or not          |
| test_app_error_answers_code_and_message        | an AppError answers CATEGORY.CODE and    |
|                                                | its message; its cause stays server-side |
| test_app_error_message_is_redacted             | a credential in the message is redacted  |
| test_tool_error_text_is_redacted               | a deliberate ToolError keeps its text,   |
|                                                | minus credentials                        |
| test_fastmcp_logger_prints_no_secret           | fastmcp's stdlib logger (outside SDK     |
|                                                | redaction) never sees the exception      |
| test_failure_is_logged_through_sdk_logger      | the SDK log has type + frames, never the |
|                                                | exception message                        |
| test_app_error_log_keeps_code_and_drops_cau..  | an AppError's code/message are logged;   |
|                                                | its cause is logged by type only         |
| test_mask_error_details_is_on                  | the fastmcp backstop is really wired     |
+------------------------------------------------+------------------------------------------+
"""

import logging
from collections.abc import Iterator
from unittest.mock import MagicMock, patch

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from application_sdk.app.base import App
from application_sdk.app.registry import AppRegistry, TaskRegistry
from application_sdk.app.task import task
from application_sdk.errors import AuthError
from application_sdk.server.mcp import MCPServer
from application_sdk.server.mcp.decorators import mcp_tool
from tests.unit.server.mcp.conftest import ProbeInput, ProbeOutput

APP_NAME = "mcp-failing-app"

# Synthetic placeholders only — never a real credential.
DSN_PASSWORD = "SYNTHETIC-PW-7f3a"
DSN = f"postgresql://svc_user:{DSN_PASSWORD}@db.example.invalid:5432/app"
# A bare token with no credential-shaped name around it: redaction cannot
# recognise it, so only dropping the message text keeps it off the wire.
BARE_TOKEN = "SYNTHETIC-BARE-TOKEN-91c2"
CAUSE_SECRET = "SYNTHETIC-CAUSE-SECRET-44d0"


@pytest.fixture
def failing_server(
    clean_app_registry: AppRegistry,
    clean_task_registry: TaskRegistry,
) -> Iterator[None]:
    class McpFailingApp(App):
        name = APP_NAME

        async def run(self, input: ProbeInput) -> ProbeOutput:
            return ProbeOutput(result=input.value)

        @task
        @mcp_tool(name="boom", description="Raises an unexpected error")
        async def boom(self, input: ProbeInput) -> ProbeOutput:
            raise RuntimeError(f"connect failed for {DSN} with token {BARE_TOKEN}")

        @task
        @mcp_tool(name="auth_fail", description="Raises a typed AppError")
        async def auth_fail(self, input: ProbeInput) -> ProbeOutput:
            raise AuthError(
                message="Source rejected the credentials",
                cause=RuntimeError(f"driver said {CAUSE_SECRET}"),
            )

        @task
        @mcp_tool(name="auth_fail_dsn", description="AppError with a DSN")
        async def auth_fail_dsn(self, input: ProbeInput) -> ProbeOutput:
            raise AuthError(message=f"Could not log in to {DSN}")

        @task
        @mcp_tool(name="tool_error", description="Raises a deliberate ToolError")
        async def tool_error(self, input: ProbeInput) -> ProbeOutput:
            raise ToolError(f"Schema 'sales' is not visible to {DSN}")

    yield


@pytest.fixture
async def mcp_server(failing_server: None) -> MCPServer:
    server = MCPServer(application_name=APP_NAME)
    await server.register_tools_from_registry(APP_NAME)
    return server


async def _error_text(server: MCPServer, tool: str) -> str:
    async with Client(server.server) as client:
        result = await client.call_tool(
            tool, {"input": {"value": "a"}}, raise_on_error=False
        )
    assert result.is_error
    return "".join(getattr(block, "text", "") for block in result.content)


class TestToolErrorText:
    async def test_unexpected_exception_text_never_reaches_caller(
        self, mcp_server: MCPServer
    ) -> None:
        text = await _error_text(mcp_server, "boom")

        assert DSN_PASSWORD not in text
        assert BARE_TOKEN not in text
        assert "connect failed" not in text
        assert "RuntimeError" not in text
        assert text == "Tool 'boom' failed with an internal error"

    async def test_app_error_answers_code_and_message(
        self, mcp_server: MCPServer
    ) -> None:
        text = await _error_text(mcp_server, "auth_fail")

        assert text == "AUTH.AUTH: Source rejected the credentials"
        assert CAUSE_SECRET not in text

    async def test_app_error_message_is_redacted(self, mcp_server: MCPServer) -> None:
        text = await _error_text(mcp_server, "auth_fail_dsn")

        assert text.startswith("AUTH.AUTH: Could not log in to postgresql://")
        assert DSN_PASSWORD not in text

    async def test_tool_error_text_is_redacted(self, mcp_server: MCPServer) -> None:
        text = await _error_text(mcp_server, "tool_error")

        assert text.startswith("Schema 'sales' is not visible to postgresql://")
        assert DSN_PASSWORD not in text


class _ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(logging.Formatter().format(record))


class TestToolErrorLogging:
    async def test_fastmcp_logger_prints_no_secret(self, mcp_server: MCPServer) -> None:
        """fastmcp logs through its own stdlib logger, outside SDK redaction.

        Before the fix it printed the exception with a full traceback there.
        The ``fastmcp`` logger does not propagate, so caplog cannot see it; a
        handler on it does, with tracebacks formatted in.
        """
        handler = _ListHandler()
        fastmcp_logger = logging.getLogger("fastmcp")
        fastmcp_logger.addHandler(handler)
        try:
            for tool in ("boom", "auth_fail", "auth_fail_dsn", "tool_error"):
                await _error_text(mcp_server, tool)
        finally:
            fastmcp_logger.removeHandler(handler)

        logged = "\n".join(handler.lines)
        assert handler.lines, "fastmcp logged nothing: the probe is not wired"
        for secret in (DSN_PASSWORD, BARE_TOKEN, CAUSE_SECRET):
            assert secret not in logged

    @staticmethod
    async def _sdk_log_line(mcp_server: MCPServer, tool: str) -> str:
        sdk_logger = MagicMock()
        with patch("application_sdk.server.mcp.server.logger", sdk_logger):
            await _error_text(mcp_server, tool)

        sdk_logger.error.assert_called_once()
        args = sdk_logger.error.call_args.args
        assert args[1:3] == (tool, APP_NAME)
        return args[0] % args[1:]

    async def test_failure_is_logged_through_sdk_logger(
        self, mcp_server: MCPServer
    ) -> None:
        """The log names the exception type and the frame it was raised in.

        It never carries the exception's message: a bare token cannot be
        recognised by redaction, so dropping the text is what keeps it out.
        """
        rendered = await self._sdk_log_line(mcp_server, "boom")

        assert "builtins.RuntimeError" in rendered
        assert "in boom" in rendered
        assert "failed with an internal error" in rendered
        for leaked in (DSN_PASSWORD, BARE_TOKEN, "connect failed", "token"):
            assert leaked not in rendered

    async def test_app_error_log_keeps_code_and_drops_cause_text(
        self, mcp_server: MCPServer
    ) -> None:
        rendered = await self._sdk_log_line(mcp_server, "auth_fail")

        assert "AUTH.AUTH: Source rejected the credentials" in rendered
        assert "caused by builtins.RuntimeError" in rendered
        assert CAUSE_SECRET not in rendered
        assert "driver said" not in rendered


class TestFastMCPWiring:
    async def test_mask_error_details_is_on(self, mcp_server: MCPServer) -> None:
        assert mcp_server.server._mask_error_details is True
