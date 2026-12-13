# Model Context Protocol (MCP) Integration

The Application SDK provides built-in support for **Model Context Protocol (MCP)**, enabling your applications to work seamlessly with AI assistants like Claude Desktop, Claude Code, Cursor, and other MCP-compatible clients.

## Overview

MCP integration allows you to expose your application's tasks as AI tools that can be discovered and used by AI assistants. This creates a powerful bridge between your Atlan workflows and AI-powered automation.

## Key Features

- **Zero-code AI integration**: Simply add the `@mcp_tool` decorator to existing tasks
- **Typed input**: each tool takes one `input` argument whose JSON Schema is generated from the task's `Input` model
- **FastMCP 4.x compatibility**: Uses the latest MCP server implementation with streamable HTTP transport
- **Hot-pluggable**: Enable/disable MCP without changing your core application logic

## Installation

### Basic Installation

In order to enable MCP support for your existing app, you need to add the `mcp` group to the `atlan-application-sdk` package in your dependencies. You can find an example [here](https://github.com/atlanhq/atlan-sample-apps/blob/main/quickstart/giphy/pyproject.toml#L10).

After that, you need to run the following command to install the relevant dependencies

```bash
uv sync --all-extras --all-groups
```

## How it Works

When you enable MCP support for your application, the SDK will automatically discover all tasks marked with the `@mcp_tool` decorator and expose them as tools.

The MCP server is automatically mounted at the root endpoint (`/mcp`) and can be accessed by AI assistants.

## Quick Start

### 1. Mark Tasks as Tools

Use the `@mcp_tool` decorator to expose tasks as tools:

```python
from application_sdk.app import App, Input, Output, mcp_tool, task

class FetchInput(Input):
    query: str

class FetchOutput(Output):
    result: str

class NotificationInput(Input):
    message: str
    priority: str = "normal"

class NotificationOutput(Output):
    status: str

class MyApp(App):
    @task
    @mcp_tool(description="Fetch data from external API")
    async def fetch_data(self, input: FetchInput) -> FetchOutput:
        # Task code runs as it does on Temporal: self.logger, self.context and
        # self.task_context are bound for the call
        self.logger.info("Fetching %s", input.query)
        return FetchOutput(result=f"Data for {input.query}")

    @task
    @mcp_tool(description="Send notification with custom message")
    async def send_notification(self, input: NotificationInput) -> NotificationOutput:
        # Task implementation
        return NotificationOutput(status=f"Notification sent: {input.message} (priority: {input.priority})")

    async def run(self, input: FetchInput) -> FetchOutput:
        return await self.fetch_data(input)
```

### 2. Enable MCP in Your Application

You can enable MCP support by setting the `ENABLE_MCP` environment variable to `true`.

### 3. Start Your Application

When MCP is enabled, your application will automatically:

- Discover all `@mcp_tool` decorated tasks
- Create MCP-compatible wrappers
- Mount the MCP server at the root endpoint (`/mcp`)
- Log debug information for AI client configuration

```bash
python main.py
```

When the server starts it logs each tool it registers, then the full list:

```
Registering MCP tool fetch_data: Fetch data from external API
Registering MCP tool send_notification: Send notification with custom message
Registered 2 MCP tools from registry: ['fetch_data', 'send_notification']
```

The MCP endpoint is `http://localhost:8000/mcp`, served over streamable HTTP.

## How a Tool Call Runs

A tool call runs the task in the handler process, not on a Temporal worker. Each call gets a fresh App instance with an app and task context bound, as a Temporal activity does, so task code that uses `self.logger`, `self.context`, `self.run_id`, `self.task_context` or the state, secret and object stores works unchanged. What differs from a Temporal run:

- Each call gets its own `run_id`, under the workflow ID `mcp-<tool name>` (for example `mcp-fetch_data`). No workflow owns the call; records a task writes through `self.logger` carry this `workflow_id`, so filter logs on the `mcp-` prefix to find MCP calls.
- The correlation ID is the request's, when one is set, else the call's `run_id`.
- Heartbeats are not sent to Temporal. The local controller keeps the most recent details, so `get_last_heartbeat_details()` returns what this call last sent. No earlier attempt's details exist, because a call is never retried.
- Each call is bounded by the task's own timeout: `timeout_seconds`, capped by `schedule_to_close_seconds` when that is lower, as the Temporal dispatch resolves it. A call that runs longer is cancelled, its context is unbound and its scratch directory removed, and the client gets the error `Tool '<name>' timed out after <N>s`. A tool's own `TimeoutError` (a driver's, say) is a failure, not this bound.
- Retry policies do not apply: a call is one attempt and is never retried.
- The call's `run_scratch_dir` is deleted when the call returns or fails. Do not keep a file there across calls.

## AI Client Configuration

### Claude Desktop

Add your application to Claude Desktop's MCP configuration:

```json
{
  "mcpServers": {
    "My Atlan App": {
      "command": "npx",
      "args": ["mcp-remote", "http://localhost:8000/mcp"]
    }
  }
}
```

### Other MCP Clients

For any MCP-compatible client, use the streamable HTTP transport:

- **Endpoint**: `http://localhost:8000/mcp`
- **Transport**: `streamable_http`

## Advanced Features

### Custom Tool Names and Descriptions

Customize how your tools appear to AI assistants. `@mcp_tool` can appear in either position relative to `@task`
— both decorators only attach metadata to the function without wrapping it, so order does not affect behaviour.
Only `@task`-decorated methods are discovered by the MCP server:

```python
class FetchInput(Input):
    query: str
    filters: dict[str, str] = {}

class FetchOutput(Output):
    result: str

class MyApp(App):
    @task
    @mcp_tool(
        name="data_fetcher",
        description="Retrieve and process data from external APIs with advanced filtering"
    )
    async def fetch_data(self, input: FetchInput) -> FetchOutput:
        return FetchOutput(result=f"Data for {input.query}")
```

### Passing options to FastMCP

Any other keyword argument to `@mcp_tool` is passed to FastMCP's `tool()` when the tool is registered, for example `tags`, `title` or `annotations`. The decorator checks each keyword against `FastMCP.tool()`'s signature when it is applied, so a misspelt keyword raises `TypeError` at import, naming the tool and the task, instead of stopping the handler at startup. `name` and `description` are `@mcp_tool`'s own parameters.

`timeout` is not passed to FastMCP: the SDK enforces it. It can only tighten the task's bound for MCP calls, never loosen or remove it, so the lower of `timeout` and the task's bound applies, and `timeout=None` leaves the task's bound in place. It must be `None` or a positive number of seconds, else the decorator raises `TypeError` at import.

Extra positional arguments (`@mcp_tool("name", "desc", True, "extra")`) are deprecated and ignored: `FastMCP.tool()` takes none, so they used to stop the handler at startup. They warn now and will be removed in v4.0.0; pass keywords instead.

### Conditional Tool Exposure

Control when tools are available:

```python
class ExportInput(Input):
    format: str

class ExportOutput(Output):
    path: str

class MyApp(App):
    @task
    @mcp_tool(
        description="Admin-only data export function",
        visible=False  # Disable this tool
    )
    async def export_sensitive_data(self, input: ExportInput) -> ExportOutput:
        # This tool won't be exposed to AI assistants
        return ExportOutput(path="/exports/data")
```

## Development and Debugging

### MCP Inspector

Use the [MCP Inspector](https://modelcontextprotocol.io/legacy/tools/inspector) to test your tools:

1. Install and start the MCP Inspector
2. Enter your endpoint: `http://localhost:8000/mcp`
3. Select transport: `streamable_http`
4. Test your tools interactively

## Configuration

### Environment Variables

Control MCP behavior via environment variables:

```bash
# Enable MCP
ENABLE_MCP=true
```

## Best Practices

### Tool Design

1. **Clear descriptions**: Write descriptive tool descriptions that explain what the tool does and when to use it
2. **Focused functionality**: Each tool should do one thing well
3. **Meaningful parameters**: Use descriptive parameter names and provide default values where appropriate

### Error Handling

Let a failing tool raise; do not put the exception text into the tool's output. The caller is an AI client outside your pod, and anything a tool returns lands in its transcript. The SDK wraps every tool in an error boundary:

| The tool raises | The MCP client receives |
|---|---|
| a typed `AppError` (e.g. `AuthError`) | its `CATEGORY.CODE` and its `message`, with credentials redacted. The `cause` is not sent. |
| a `fastmcp.exceptions.ToolError` | its text, with credentials redacted |
| anything else | a fixed `Tool '<name>' failed with an internal error`. None of the exception's text is sent. |

The SDK logger records what the caller was answered, plus the type and frames (`file:line in function`) of each exception in the chain. It never records an exception's message, because a secret in free text cannot always be recognised and redacted. To give the caller an actionable message, raise a typed `AppError` with a message that holds no secrets:

```python
from application_sdk.errors import AuthError

class ProcessInput(Input):
    data_id: str

class ProcessOutput(Output):
    message: str

@task
@mcp_tool(description="Process a data item")
async def process_data(self, input: ProcessInput) -> ProcessOutput:
    try:
        result = await process_data_safely(input.data_id)
    except PermissionError as e:
        raise AuthError(message="The source rejected the credentials", cause=e) from e
    return ProcessOutput(message=f"Processed successfully: {result}")
```

### Performance Considerations

1. **Lightweight tools**: Keep tool execution fast for better AI experience
2. **Async operations**: Use async/await for I/O operations
3. **Caching**: Implement caching for frequently accessed data

## Troubleshooting

### Common Issues

**MCP server not starting**:

- Ensure `atlan-application-sdk[mcp]` is installed
- Check that the `ENABLE_MCP` environment variable is set to `true`
- Verify no port conflicts on 8000

**Tools not appearing in AI client**:

- Confirm `@mcp_tool` decorator is applied correctly
- Check MCP client configuration
- Verify endpoint accessibility

**AI getting parameter errors**:

- Ensure Pydantic models have clear field descriptions
- Provide appropriate default values
- Use simple parameter types when possible
