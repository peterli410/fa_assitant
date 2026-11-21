import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from pack_assistant import build


class SingleFileBundleTests(unittest.TestCase):
    def test_isolated_imports_and_server_commands(self):
        with TemporaryDirectory() as directory:
            bundle = build(Path(directory) / "agent_manager.py")
            code = """
import importlib
from pathlib import Path
import runpy
import sys

namespace = runpy.run_path(sys.argv[1])
loader = namespace["BundleLoader"]()
sys.meta_path.insert(0, loader)
for name in namespace["SOURCES"]:
    spec = importlib.util.find_spec(name)
    assert spec.loader is loader, name
    compile(loader.get_source(name), spec.origin, "exec")
from agent_orchestrator import MCPToolOrchestrator
from mcp_agent_client import MCPAgentClient, _server_command, default_server_configs
bundle = Path(sys.argv[1])
for config in default_server_configs(bundle.parent).values():
    command, args = _server_command(config)
    assert command == sys.executable
    assert args[:2] == [str(bundle), "--mcp-server"], args
config = {"command": "python", "args": ["nas_dlna_mcp_server.py", "--timezone", "UTC"], "cwd": "."}
assert _server_command(config) == (sys.executable, [
    str(bundle), "--mcp-server", "nas_dlna_mcp_server", "--timezone", "UTC",
])
external = {"command": "custom-server", "args": ["nas_dlna_mcp_server.py"]}
assert _server_command(external) == ("custom-server", external["args"])
external = {"command": "python", "args": ["/external/talk_mcp_server.py"]}
assert _server_command(external) == ("python", external["args"])
client = MCPAgentClient(default_server_configs(bundle.parent), startup_timeout=15, call_timeout=5)
try:
    client.start()
    assert all(item["status"] == "online" for item in client.server_status().values()), client.server_status()
    for server, tool, field in (
        ("reminders", "get_reminder_context", "timezone"),
        ("memories", "list_memories", "items"),
        ("talk", "get_current_context", "now"),
    ):
        response = client.call_tool(server, tool, {})
        assert response["ok"], response
        assert field in response["result"], response
finally:
    client.close()
"""
            result = subprocess.run(
                [sys.executable, "-I", "-c", code, str(bundle)],
                cwd=directory, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_embedded_server_cli_without_source_directory(self):
        with TemporaryDirectory() as directory:
            bundle = build(Path(directory) / "agent_manager.py")
            for server in ("reminder", "memory", "talk"):
                with self.subTest(server=server):
                    result = subprocess.run(
                        [sys.executable, "-I", str(bundle), "--mcp-server",
                         server + "_mcp_server", "--help"],
                        cwd=directory, capture_output=True, text=True, timeout=30,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("--transport", result.stdout)
            self.assertEqual(os.listdir(directory), ["agent_manager.py"])


if __name__ == "__main__":
    unittest.main()
