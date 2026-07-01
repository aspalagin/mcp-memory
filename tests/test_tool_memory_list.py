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


class ToolMemoryListTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = load_server()

    def _roots(self, tmp: str) -> tuple[Path, Path]:
        root = Path(tmp) / "workspace"
        wiki = Path(tmp) / "wiki"
        (root / "memory/openclaw").mkdir(parents=True)
        (wiki / "syntheses").mkdir(parents=True)
        (root / "memory/openclaw/day.md").write_text("memory", encoding="utf-8")
        (wiki / "syntheses/page.md").write_text("wiki", encoding="utf-8")
        (root / "README.md").write_text("root file", encoding="utf-8")
        return root, wiki

    def test_lists_memory_corpus(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, wiki = self._roots(tmp)
            with patch.object(self.server, "MEMORY_ROOT", root), patch.object(self.server, "WIKI_ROOT", wiki), patch.object(self.server, "GIT_REPO", root):
                result = self.server.tool_memory_list(corpus="memory")

        self.assertEqual(result["files"], ["memory/openclaw/day.md"])

    def test_lists_wiki_corpus(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, wiki = self._roots(tmp)
            with patch.object(self.server, "MEMORY_ROOT", root), patch.object(self.server, "WIKI_ROOT", wiki), patch.object(self.server, "GIT_REPO", root):
                result = self.server.tool_memory_list(corpus="wiki")

        self.assertEqual(result["files"], ["syntheses/page.md"])

    def test_all_does_not_list_workspace_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, wiki = self._roots(tmp)
            with patch.object(self.server, "MEMORY_ROOT", root), patch.object(self.server, "WIKI_ROOT", wiki), patch.object(self.server, "GIT_REPO", root):
                result = self.server.tool_memory_list(corpus="all")

        self.assertIn("memory/openclaw/day.md", result["files"])
        self.assertIn("syntheses/page.md", result["files"])
        self.assertNotIn("README.md", result["files"])


if __name__ == "__main__":
    unittest.main()
