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

    def test_status_scans_dynamic_and_external_namespaces(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace"
            wiki = Path(tmp) / "wiki"
            (root / "memory/openclaw").mkdir(parents=True)
            (root / "memory/custom").mkdir(parents=True)
            (root / "memory/external/foo").mkdir(parents=True)
            (root / "memory/openclaw/one.md").write_text("one", encoding="utf-8")
            (root / "memory/custom/two.md").write_text("two", encoding="utf-8")
            (root / "memory/external/foo/three.md").write_text("three", encoding="utf-8")

            with patch.object(self.server, "MEMORY_ROOT", root), patch.object(self.server, "WIKI_ROOT", wiki), patch.object(self.server, "GIT_REPO", root):
                result = self.server.tool_memory_status()

        self.assertEqual(result["namespaces"]["openclaw"]["dailyCount"], 1)
        self.assertEqual(result["namespaces"]["custom"]["dailyCount"], 1)
        self.assertEqual(result["namespaces"]["external:foo"]["dailyCount"], 1)


if __name__ == "__main__":
    unittest.main()
