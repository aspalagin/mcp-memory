#!/usr/bin/env python3
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


SERVER_PATH = Path(__file__).resolve().parents[1] / "src" / "server.py"


def load_server():
    spec = importlib.util.spec_from_file_location("mcp_memory_server_under_test", SERVER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ToolMemoryStatusTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = load_server()

    def test_status_reports_identity_and_write_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace"
            wiki = Path(tmp) / "wiki"
            (root / "memory").mkdir(parents=True)
            (root / "memory/one.md").write_text("one", encoding="utf-8")
            with patch.multiple(self.server, MEMORY_ROOT=root, WIKI_ROOT=wiki, GIT_REPO=root):
                openclaw = self.server.tool_memory_status("openclaw")
                codex = self.server.tool_memory_status("codex")
                unknown = self.server.tool_memory_status("stranger")

        self.assertEqual(openclaw["client"], "openclaw")
        self.assertEqual(openclaw["dailyCount"], 1)
        self.assertTrue(openclaw["masterWrite"])
        self.assertIn(str(root / "memory"), openclaw["writeDirs"])
        self.assertEqual(codex["client"], "codex")
        self.assertFalse(codex["masterWrite"])
        self.assertTrue(codex["dailyFile"].startswith(str(root / "memory/codex/")))
        self.assertIn("error", unknown)


if __name__ == "__main__":
    unittest.main()
