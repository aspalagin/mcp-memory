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


class ToolMemorySearchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = load_server()

    def _roots(self, tmp: str) -> tuple[Path, Path]:
        root = Path(tmp) / "workspace"
        wiki = Path(tmp) / "wiki"
        (root / "memory/openclaw").mkdir(parents=True)
        (wiki / "syntheses").mkdir(parents=True)
        (root / "memory/openclaw/day.md").write_text("needle-memory\nneedle-all", encoding="utf-8")
        (wiki / "page.md").write_text("needle-wiki\nneedle-all", encoding="utf-8")
        (root / "MEMORY.md").write_text("needle-master-file", encoding="utf-8")
        (wiki / "syntheses/master.md").write_text("needle-master-dir", encoding="utf-8")
        return root, wiki

    def test_search_memory_corpus(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, wiki = self._roots(tmp)
            with patch.object(self.server, "MEMORY_ROOT", root), patch.object(self.server, "WIKI_ROOT", wiki), patch.object(self.server, "GIT_REPO", root):
                with patch.object(
                    self.server,
                    "_openclaw_semantic_search",
                    lambda query, max_results: self.server._ripgrep_search(query, root / "memory", max_results),
                ):
                    result = self.server.tool_memory_search("needle-memory", corpus="memory", maxResults=10)

        paths = [item["path"] for item in result["results"]]
        self.assertTrue(any(path.endswith("memory/openclaw/day.md") for path in paths))

    def test_search_wiki_corpus(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, wiki = self._roots(tmp)
            with patch.object(self.server, "MEMORY_ROOT", root), patch.object(self.server, "WIKI_ROOT", wiki), patch.object(self.server, "GIT_REPO", root):
                result = self.server.tool_memory_search("needle-wiki", corpus="wiki", maxResults=10)

        paths = [item["path"] for item in result["results"]]
        self.assertTrue(any(path.endswith("page.md") for path in paths))

    def test_search_all_corpus(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, wiki = self._roots(tmp)
            with patch.object(self.server, "MEMORY_ROOT", root), patch.object(self.server, "WIKI_ROOT", wiki), patch.object(self.server, "GIT_REPO", root):
                with patch.object(
                    self.server,
                    "_openclaw_semantic_search",
                    lambda query, max_results: self.server._ripgrep_search(query, root / "memory", max_results),
                ):
                    result = self.server.tool_memory_search("needle-all", corpus="all", maxResults=10)

        paths = [item["path"] for item in result["results"]]
        self.assertTrue(any(path.endswith("memory/openclaw/day.md") for path in paths))
        self.assertTrue(any(path.endswith("page.md") for path in paths))

    def test_search_master_corpus(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, wiki = self._roots(tmp)
            config = {
                **self.server.CONFIG,
                "masterFiles": ["MEMORY.md"],
                "masterDirs": [str(wiki / "syntheses")],
            }
            with patch.object(self.server, "MEMORY_ROOT", root), patch.object(self.server, "WIKI_ROOT", wiki), patch.object(self.server, "GIT_REPO", root), patch.object(self.server, "CONFIG", config):
                result = self.server.tool_memory_search("needle-master", corpus="master", maxResults=10)

        paths = [item["path"] for item in result["results"]]
        self.assertTrue(any(path.endswith("MEMORY.md") for path in paths))
        self.assertTrue(any(path.endswith("syntheses/master.md") for path in paths))
        self.assertFalse(any(path.endswith("page.md") for path in paths))


if __name__ == "__main__":
    unittest.main()
