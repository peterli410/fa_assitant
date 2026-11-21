import asyncio
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory, TemporaryFile
import unittest

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


class MCPHttpTransportTests(unittest.IsolatedAsyncioTestCase):
    async def check_server(self, script, arguments, tool, expected_field):
        with TemporaryDirectory() as directory, TemporaryFile() as errors:
            root = Path(directory)
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
            command = Path(__file__).resolve().parents[1] / script
            process = await asyncio.create_subprocess_exec(
                sys.executable, str(command), "--transport", "streamable-http",
                "--port", str(port), *arguments(root),
                stdout=asyncio.subprocess.DEVNULL, stderr=errors,
            )
            try:
                url = f"http://127.0.0.1:{port}/mcp"
                async with httpx2.AsyncClient(timeout=2, trust_env=False) as http:
                    deadline = asyncio.get_running_loop().time() + 20
                    while True:
                        if process.returncode is not None:
                            errors.seek(0)
                            self.fail(errors.read().decode())
                        try:
                            response = await http.get(url)
                        except httpx2.ConnectError:
                            if asyncio.get_running_loop().time() >= deadline:
                                self.fail(f"{script} did not start its HTTP endpoint")
                            await asyncio.sleep(0.05)
                        else:
                            self.assertLess(response.status_code, 500)
                            break
                    async with streamable_http_client(url, http_client=http) as (reader, writer):
                        async with ClientSession(reader, writer, read_timeout_seconds=10) as session:
                            await session.initialize()
                            tools = await session.list_tools()
                            self.assertIn(tool, {item.name for item in tools.tools})
                            result = await session.call_tool(tool, {})
                            self.assertFalse(result.is_error)
                            self.assertIn(expected_field, result.structured_content)
            finally:
                if process.returncode is None:
                    process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), timeout=10)
                except asyncio.TimeoutError:
                    process.kill()
                    await process.wait()

    async def test_reminder_http(self):
        await self.check_server(
            "reminder_mcp_server.py",
            lambda root: ["--data-dir", str(root), "--timezone", "UTC"],
            "get_reminder_context", "timezone",
        )

    async def test_memory_http(self):
        await self.check_server(
            "memory_mcp_server.py", lambda root: ["--data-dir", str(root)],
            "list_memories", "items",
        )

    async def test_talk_http(self):
        await self.check_server(
            "talk_mcp_server.py", lambda root: ["--timeout", "2"],
            "get_current_context", "now",
        )

    async def test_nas_http(self):
        await self.check_server(
            "nas_dlna_mcp_server.py",
            lambda root: [
                "--nas-root", str(root), "--nas-base-url", "http://127.0.0.1/media/",
                "--database", str(root / "index.db"), "--timezone", "UTC",
            ],
            "get_media_context", "indexed_count",
        )


if __name__ == "__main__":
    unittest.main()
