#!/usr/bin/env python3
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch


SERVER_PATH = Path(__file__).resolve().parents[1] / "src" / "server.py"


def load_server():
    spec = importlib.util.spec_from_file_location("mcp_memory_server_under_test", SERVER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class OpenClawMasterGuardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = load_server()

    def test_master_target_detection(self):
        server = self.server
        cases = [
            "MEMORY.md",
            "./MEMORY.md",
            "wiki/syntheses/open-design.md",
            "syntheses/open-design.md",
            str(server.MEMORY_ROOT / "MEMORY.md"),
            str(server.WIKI_ROOT / "syntheses" / "open-design.md"),
        ]
        for target in cases:
            with self.subTest(target=target):
                self.assertTrue(server._is_master_memory_target(target))

        non_master_cases = [
            "",
            "memory/openclaw/2026-06-28.md",
            "wiki/inbox/openclaw/proposals/test.md",
            "projects/open-design.md",
            str(server.WIKI_ROOT / "inbox" / "openclaw" / "proposals" / "test.md"),
        ]
        for target in non_master_cases:
            with self.subTest(target=target):
                self.assertFalse(server._is_master_memory_target(target))

    def test_openclaw_proposal_to_master_is_blocked(self):
        result = self.server.tool_memory_propose_update(
            target="MEMORY.md",
            content="test",
            rationale="unit test",
            client_id="openclaw",
        )

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["client"], "openclaw")
        self.assertIn("master memory curator", result["error"])

    def test_pinned_identity_overrides_call_client_id(self):
        server = self.server
        with patch.object(server, "PINNED_CLIENT_ID", "openclaw"):
            result = server.handle_call_tool({
                "params": {
                    "name": "memory_propose_update",
                    "arguments": {
                        "target": "MEMORY.md",
                        "content": "test",
                        "rationale": "unit test",
                        "client_id": "codex",
                    },
                },
            })

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["client"], "openclaw")

    def test_openclaw_tool_description_warns_against_master_proposals(self):
        server = self.server
        with patch.object(server, "PINNED_CLIENT_ID", "openclaw"):
            tools = server.handle_list_tools({})["tools"]

        propose_tool = next(tool for tool in tools if tool["name"] == "memory_propose_update")
        self.assertIn("OpenClaw НЕ должен", propose_tool["description"])
        self.assertIn("MEMORY.md", propose_tool["description"])
        self.assertIn("wiki/syntheses/*", propose_tool["description"])

    def test_non_openclaw_tool_description_stays_generic(self):
        server = self.server
        with patch.object(server, "PINNED_CLIENT_ID", "codex"):
            tools = server.handle_list_tools({})["tools"]

        propose_tool = next(tool for tool in tools if tool["name"] == "memory_propose_update")
        self.assertTrue(propose_tool["description"].startswith("Создаёт proposal для изменения master-памяти"))
        self.assertNotIn("OpenClaw НЕ должен", propose_tool["description"])


if __name__ == "__main__":
    unittest.main()
