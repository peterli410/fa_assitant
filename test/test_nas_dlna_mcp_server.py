from pathlib import Path
import asyncio
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch

import nas_dlna_mcp_server

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class NasDlnaMCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_stdio_tools_index_search_prompt_and_cast_errors(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / "nas"
            root.mkdir()
            (root / "2026-10-20 Family.jpg").touch()
            (root / "2026-10-20 Movie.mp4").touch()
            chinese_folder = root / "春节旅行"
            chinese_folder.mkdir()
            (chinese_folder / "合影.jpg").touch()
            server = Path(__file__).resolve().parents[1] / "nas_dlna_mcp_server.py"
            parameters = StdioServerParameters(command=sys.executable, args=[str(server),
                "--nas-root", str(root), "--nas-base-url", "http://192.168.1.20/photos/",
                "--database", str(Path(directory) / "index.db"), "--timezone", "UTC"])
            async with stdio_client(parameters) as (read, write):
                async with ClientSession(read, write) as session:
                    initialized = await session.initialize()
                    self.assertIn("TV downloads directly", initialized.instructions)
                    tools = await session.list_tools()
                    self.assertEqual({tool.name for tool in tools.tools}, {"get_media_context", "refresh_media_index",
                                     "discover_tvs", "search_media", "cast_media", "control_tv"})
                    context = await session.call_tool("get_media_context")
                    scan = await session.call_tool("refresh_media_index")
                    self.assertFalse(scan.is_error)
                    self.assertIn(scan.structured_content["refresh_status"], {"running", "completed"})
                    for _ in range(100):
                        context = await session.call_tool("get_media_context")
                        if context.structured_content["refresh_status"] != "running":
                            break
                        await asyncio.sleep(0.02)
                    self.assertEqual(context.structured_content["refresh_status"], "completed")
                    self.assertTrue(context.structured_content["index_ready"])
                    self.assertEqual(context.structured_content["indexed_count"], 3)
                    self.assertIsNotNone(context.structured_content["last_scan"])
                    result = await session.call_tool("search_media", {"filename_prefix": "2026-10-20", "media_type": "image"})
                    self.assertFalse(result.is_error)
                    self.assertEqual(result.structured_content["total"], 1)
                    media = result.structured_content["items"][0]
                    self.assertEqual(media["url"], "http://192.168.1.20/photos/2026-10-20%20Family.jpg")
                    result = await session.call_tool("search_media", {"directory_prefix": "春节"})
                    self.assertFalse(result.is_error)
                    self.assertEqual(result.structured_content["total"], 1)
                    invalid = await session.call_tool("search_media", {"start_date": "not-a-date"})
                    self.assertTrue(invalid.is_error)
                    invalid = await session.call_tool("cast_media", {"tv_id": "unknown", "media_ids": [media["id"]]})
                    self.assertTrue(invalid.is_error)
                    invalid = await session.call_tool("cast_media", {"tv_id": "unknown", "media_ids": ["unknown"]})
                    self.assertTrue(invalid.is_error)
                    prompts = await session.list_prompts()
                    self.assertEqual(prompts.prompts[0].name, "show_media_on_tv")
                    prompt = await session.get_prompt("show_media_on_tv", {"request": "Show yesterday's photos"})
                    self.assertIn("Show yesterday's photos", prompt.messages[0].content.text)

    async def test_startup_requests_background_refresh_and_closes_services(self):
        index = Mock()
        controller = Mock(close=AsyncMock())
        with patch.object(nas_dlna_mcp_server, "NasMediaIndex", return_value=index):
            with patch.object(nas_dlna_mcp_server, "DlnaController", return_value=controller):
                with patch.object(nas_dlna_mcp_server, "MCPServer") as server_factory:
                    nas_dlna_mcp_server.create_server(Path("nas"), "http://nas/photos/", Path("index.db"))
                    lifespan = server_factory.call_args.kwargs["lifespan"]
                    self.assertEqual(server_factory.call_args.kwargs["log_level"], "DEBUG")
                    async with lifespan(server_factory.return_value) as state:
                        index.start_refresh.assert_called_once_with()
                        index.scan.assert_not_called()
                        self.assertIs(state["index"], index)
                        index.close.assert_not_called()
                    controller.close.assert_awaited_once()
                    index.close.assert_called_once()

    async def test_startup_scan_failure_keeps_server_available_and_reports_error(self):
        with TemporaryDirectory() as directory:
            controller = Mock(close=AsyncMock())
            with patch.object(nas_dlna_mcp_server, "DlnaController", return_value=controller):
                with patch.object(nas_dlna_mcp_server, "MCPServer") as server_factory:
                    nas_dlna_mcp_server.create_server(
                        Path(directory) / "offline", "http://nas/photos/", Path(directory) / "index.db",
                    )
                    lifespan = server_factory.call_args.kwargs["lifespan"]
                    with self.assertLogs(level="ERROR"):
                        async with lifespan(server_factory.return_value) as state:
                            index = state["index"]
                            await asyncio.to_thread(index._refresh_thread.join, 3)
                            context = index.context()
                            self.assertFalse(context["index_ready"])
                            self.assertEqual(context["refresh_status"], "failed")
                            self.assertIn("NAS root is unavailable", context["refresh_error"])
                    controller.close.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()