import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from memory_service import MemoryInput, MemoryService, MemoryUpdate


class MemoryServiceTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)
        self.service = MemoryService(self.path)

    def save(self, summary="Passport", content="Passport expires in June", tags=None):
        return self.service.save_memory(MemoryInput(
            summary=summary, content=content, tags=tags or [],
        ))

    def test_save_search_and_touch_access_time(self):
        memory = self.save(tags=[" travel ", "TRAVEL", "documents"])
        self.assertEqual(memory["tags"], ["travel", "documents"])
        match = self.service.search_memories("passport")
        self.assertEqual(match[0]["id"], memory["id"])
        self.assertIn("last_accessed_at", match[0])
        self.assertEqual(self.service.search_memories("not found"), [])

    def test_search_supports_chinese_bigrams_and_ranking(self):
        first = self.save("骑自行车", "周末骑自行车去公园", ["爱好"])
        self.save("旅行计划", "准备购买机票并预订酒店", ["旅行"])
        results = self.service.search_memories("自行车")
        self.assertEqual(results[0]["id"], first["id"])

    def test_list_pagination_and_update_preserves_identity(self):
        first = self.save()
        self.save("Home", "Address is 123 Main Street")
        page = self.service.list_memories(limit=1, offset=1)
        self.assertEqual(page["total"], 2)
        self.assertEqual(len(page["items"]), 1)
        updated = self.service.update_memory(first["id"], MemoryUpdate(
            summary="Passport expiry", tags=["travel"],
        ))
        self.assertEqual(updated["id"], first["id"])
        self.assertEqual(updated["content"], first["content"])
        self.assertEqual(updated["summary"], "Passport expiry")
        with self.assertRaises(ValueError):
            self.service.update_memory("missing", MemoryUpdate(summary="New"))

    def test_delete_and_invalid_requests(self):
        memory = self.save()
        self.assertEqual(self.service.delete_memory(memory["id"]), {"deleted": memory["id"]})
        self.assertEqual(self.service.list_memories()["total"], 0)
        with self.assertRaises(ValueError):
            self.service.delete_memory(memory["id"])
        with self.assertRaises(ValueError):
            self.service.search_memories(" ")
        with self.assertRaises(ValueError):
            self.service.list_memories(offset=-1)
        with self.assertRaises(ValueError):
            MemoryInput(summary=" ", content="not blank")
        with self.assertRaises(ValueError):
            MemoryUpdate()
        with self.assertRaises(ValueError):
            MemoryUpdate(summary=None)
        with self.assertRaises(ValueError):
            MemoryUpdate(summary=" ")

    def test_legacy_import_preserves_source_and_only_imports_once(self):
        self.service.state_path.unlink()
        item = {
            "id": "legacy-id", "summary": "Call Alex", "content": "Alex's number is 555-0100",
            "tags": ["contact"], "source_text": "Remember Alex's number",
            "created_at": "2025-01-01 10:00:00", "updated_at": "2025-01-01 10:00:00",
        }
        source = json.dumps({"items": [item]}, ensure_ascii=False)
        legacy_path = self.path / "memories.json"
        legacy_path.write_text(source, encoding="utf-8")
        imported = MemoryService(self.path)
        self.assertEqual(imported.list_memories()["items"][0]["id"], "legacy-id")
        imported.delete_memory("legacy-id")
        self.assertEqual(MemoryService(self.path).list_memories()["total"], 0)
        self.assertEqual(legacy_path.read_text(encoding="utf-8"), source)

    def test_corrupt_state_is_not_overwritten(self):
        self.service.state_path.write_text("broken json", encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError):
            MemoryService(self.path)
        self.assertEqual(self.service.state_path.read_text(encoding="utf-8"), "broken json")

    def test_failed_atomic_write_does_not_mutate_service_or_storage(self):
        before = self.service.state_path.read_bytes()
        with patch("memory_service.os.replace", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                self.save()
        self.assertEqual(self.service.list_memories()["total"], 0)
        self.assertEqual(self.service.state_path.read_bytes(), before)


class MemoryMCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_stdio_discovery_and_memory_tool_round_trip(self):
        with TemporaryDirectory() as directory:
            parameters = StdioServerParameters(
                command=sys.executable,
                args=[str(Path(__file__).resolve().parents[1] / "memory_mcp_server.py"),
                      "--data-dir", directory],
            )
            async with stdio_client(parameters) as (reader, writer):
                async with ClientSession(reader, writer) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    self.assertEqual({tool.name for tool in tools.tools}, {
                        "save_memory", "search_memories", "list_memories",
                        "update_memory", "delete_memory",
                    })
                    saved = await session.call_tool("save_memory", {"memory": {
                        "summary": "Passport", "content": "Expires in June", "tags": ["travel"],
                    }})
                    self.assertFalse(saved.is_error)
                    memory_id = saved.structured_content["id"]
                    searched = await session.call_tool("search_memories", {"query": "passport"})
                    self.assertEqual(searched.structured_content["items"][0]["id"], memory_id)
                    listed = await session.call_tool("list_memories", {})
                    self.assertEqual(listed.structured_content["total"], 1)
                    updated = await session.call_tool("update_memory", {
                        "memory_id": memory_id,
                        "update": {"summary": "Passport expiry"},
                    })
                    self.assertEqual(updated.structured_content["summary"], "Passport expiry")
                    invalid = await session.call_tool("search_memories", {"query": " "})
                    self.assertTrue(invalid.is_error)
                    deleted = await session.call_tool("delete_memory", {"memory_id": memory_id})
                    self.assertFalse(deleted.is_error)
                    self.assertEqual(deleted.structured_content["deleted"], memory_id)


if __name__ == "__main__":
    unittest.main()