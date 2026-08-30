#!/usr/bin/env python3
"""Identity клиента — только из env-пина MCP_MEMORY_CLIENT_ID."""
import importlib.util
import inspect
import unittest
from pathlib import Path
from unittest.mock import patch


SERVER_PATH = Path(__file__).resolve().parents[1] / "src" / "server.py"


def load_server():
    spec = importlib.util.spec_from_file_location("mcp_memory_server_pin_test", SERVER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class IdentityPinTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = load_server()

    def test_unpinned_call_is_rejected(self):
        with patch.object(self.server, "PINNED_CLIENT_ID", None):
            result = self.server.handle_call_tool({"params": {"name": "memory_status", "arguments": {}}})
        self.assertIn("MCP_MEMORY_CLIENT_ID", result["error"])

    def test_main_exits_without_or_with_unknown_pin(self):
        for pin in (None, "stranger"):
            with self.subTest(pin=pin), patch.object(self.server, "PINNED_CLIENT_ID", pin):
                with self.assertRaises(SystemExit) as raised:
                    self.server.main()
                self.assertEqual(raised.exception.code, 2)

    def test_client_id_argument_is_dropped_for_read_tools(self):
        with patch.object(self.server, "PINNED_CLIENT_ID", "codex"):
            result = self.server.handle_call_tool({
                "params": {"name": "memory_get", "arguments": {"path": "missing-file.md", "client_id": "openclaw"}},
            })
        self.assertIn("File not found", result["error"])

    def test_status_uses_pinned_identity(self):
        with patch.object(self.server, "PINNED_CLIENT_ID", "codex"):
            result = self.server.handle_call_tool({"params": {"name": "memory_status", "arguments": {"client_id": "openclaw"}}})
        self.assertEqual(result["client"], "codex")

    def test_schemas_have_no_client_id(self):
        for tool in self.server.MCP_TOOLS:
            with self.subTest(tool=tool["name"]):
                self.assertNotIn("client_id", tool["inputSchema"].get("properties", {}))

    def test_identity_tools_match_function_signatures(self):
        for name, func in self.server.TOOLS.items():
            takes_client = "client_id" in inspect.signature(func).parameters
            with self.subTest(tool=name):
                self.assertEqual(takes_client, name in self.server.IDENTITY_TOOLS)


if __name__ == "__main__":
    unittest.main()
