import asyncio
from contextlib import AsyncExitStack
from concurrent.futures import Future
import logging
from pathlib import Path
import sys
import threading
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


logger = logging.getLogger(__name__)


def _server_command(config: dict[str, Any]) -> tuple[str, list[str]]:
    command = str(config["command"])
    args = [str(argument) for argument in config.get("args", [])]
    bundle = getattr(__loader__, "bundle_path", None)
    if bundle is not None and args:
        script = Path(args[0])
        cwd = Path(config.get("cwd") or Path.cwd())
        script = (cwd / script).resolve()
        if (
            script.parent == bundle.parent
            and script.name in {
                "reminder_mcp_server.py", "memory_mcp_server.py",
                "talk_mcp_server.py", "nas_dlna_mcp_server.py",
            }
            and Path(command).name in {
                "python", "python3", Path(sys.executable).name,
            }
        ):
            return sys.executable, [str(bundle), "--mcp-server", script.stem, *args[1:]]
    return command, args


def default_server_configs(project_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    project_dir = Path(project_dir or Path(__file__).resolve().parent)
    python = sys.executable
    return {
        "reminders": {
            "command": python,
            "args": [str(project_dir / "reminder_mcp_server.py"), "--data-dir", str(project_dir)],
            "cwd": str(project_dir),
        },
        "memories": {
            "command": python,
            "args": [str(project_dir / "memory_mcp_server.py"), "--data-dir", str(project_dir)],
            "cwd": str(project_dir),
        },
        "talk": {
            "command": python,
            "args": [str(project_dir / "talk_mcp_server.py")],
            "cwd": str(project_dir),
        },
    }


class MCPAgentClient:
    """Persistent synchronous facade over local MCP stdio client sessions."""

    def __init__(
        self,
        server_configs: dict[str, dict[str, Any]],
        *,
        startup_timeout: float = 120,
        call_timeout: float = 45,
    ):
        if not server_configs:
            raise ValueError("At least one MCP server must be configured.")
        if startup_timeout <= 0 or call_timeout <= 0:
            raise ValueError("MCP client timeouts must be positive.")
        self._server_configs = server_configs
        self._startup_timeout = startup_timeout
        self._call_timeout = call_timeout
        self._sessions: dict[str, ClientSession] = {}
        self._tools: dict[tuple[str, str], dict[str, Any]] = {}
        self._statuses = {name: "offline" for name in server_configs}
        self._errors: dict[str, str] = {}
        self._loop = None
        self._thread = threading.Thread(target=self._run_loop, name="mcp-client-loop", daemon=True)
        self._loop_ready = threading.Event()
        self._startup_result: Future = Future()
        self._serve_future = None
        self._close_event = None
        self._stacks: list[AsyncExitStack] = []
        self._started = False
        self._closed = False

    def _run_loop(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._loop_ready.set()
        loop.run_forever()
        pending = asyncio.all_tasks(loop)
        for task in pending:
            task.cancel()
        if pending:
            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        loop.close()

    def _submit(self, coroutine, timeout: float):
        if self._closed or self._loop is None:
            raise RuntimeError("MCP client is not running.")
        future = asyncio.run_coroutine_threadsafe(coroutine, self._loop)
        try:
            return future.result(timeout=timeout)
        except Exception:
            future.cancel()
            raise

    async def _serve(self):
        self._close_event = asyncio.Event()
        for server_name, config in self._server_configs.items():
            stack = AsyncExitStack()
            try:
                command, args = _server_command(config)
                parameters = StdioServerParameters(
                    command=command,
                    args=args,
                    env=config.get("env"),
                    cwd=str(config["cwd"]) if config.get("cwd") else None,
                )
                read_stream, write_stream = await stack.enter_async_context(stdio_client(parameters))
                session = await stack.enter_async_context(ClientSession(
                    read_stream, write_stream,
                    read_timeout_seconds=self._call_timeout,
                ))
                await session.initialize()
                tools = await session.list_tools()
                self._sessions[server_name] = session
                self._statuses[server_name] = "online"
                for tool in tools.tools:
                    self._tools[(server_name, tool.name)] = {
                        "server": server_name,
                        "name": tool.name,
                        "description": tool.description or "",
                        "input_schema": tool.input_schema,
                    }
                self._stacks.append(stack)
                logger.info("Connected to MCP server %s with %d tools.", server_name, len(tools.tools))
            except Exception as error:
                await stack.aclose()
                self._statuses[server_name] = "offline"
                self._errors[server_name] = str(error)
                logger.exception("Failed to connect to MCP server %s", server_name)
        self._startup_result.set_result(None)
        try:
            await self._close_event.wait()
        finally:
            for stack in reversed(self._stacks):
                await stack.aclose()
            self._stacks.clear()

    def start(self):
        if self._started:
            return
        self._thread.start()
        if not self._loop_ready.wait(self._startup_timeout):
            raise TimeoutError("MCP client event loop did not start.")
        self._serve_future = asyncio.run_coroutine_threadsafe(self._serve(), self._loop)
        try:
            self._startup_result.result(timeout=self._startup_timeout)
        except Exception:
            self.close()
            raise
        self._started = True

    def list_tools(self) -> list[dict[str, Any]]:
        return [dict(tool) for tool in self._tools.values()]

    def server_status(self) -> dict[str, dict[str, str]]:
        return {
            name: {"status": status, **({"error": self._errors[name]} if name in self._errors else {})}
            for name, status in self._statuses.items()
        }

    def has_tool(self, server: str, tool: str) -> bool:
        return (server, tool) in self._tools

    async def _call_tool(self, server: str, tool: str, arguments: dict[str, Any]):
        return await self._sessions[server].call_tool(tool, arguments)

    def call_tool(self, server: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if not self.has_tool(server, tool):
            raise ValueError(f"MCP tool {server}.{tool} is unavailable.")
        result = self._submit(self._call_tool(server, tool, arguments), self._call_timeout + 2)
        structured = result.structured_content
        if structured is not None:
            content: Any = structured
        else:
            content = [
                item.text if hasattr(item, "text") else str(item)
                for item in (getattr(result, "content", None) or [])
            ]
        return {"ok": not result.is_error, "result": content}

    def close(self):
        if self._closed:
            return
        if self._loop is not None and self._loop.is_running():
            try:
                if self._close_event is not None:
                    self._loop.call_soon_threadsafe(self._close_event.set)
                if self._serve_future is not None:
                    self._serve_future.result(timeout=self._call_timeout + 2)
            finally:
                self._closed = True
                self._loop.call_soon_threadsafe(self._loop.stop)
                if self._thread.is_alive():
                    self._thread.join(timeout=5)
        else:
            self._closed = True