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
        (root / "memory/claude").mkdir(parents=True)
        (wiki / "syntheses").mkdir(parents=True)
        (root / "MEMORY.md").write_text("needle-memory master-file", encoding="utf-8")
        (root / "memory/2026-05-01.md").write_text("needle-memory old\nneedle-all", encoding="utf-8")
        (root / "memory/2026-08-30.md").write_text("needle-memory new", encoding="utf-8")
        (root / "memory/claude/2026-08-01.md").write_text("needle-memory claude", encoding="utf-8")
        (wiki / "page.md").write_text("needle-wiki\nneedle-all", encoding="utf-8")
        (wiki / "syntheses/master.md").write_text("needle-wiki synth", encoding="utf-8")
        (wiki / "attachment.txt").write_text("needle-wiki not-markdown", encoding="utf-8")
        return root, wiki

    def _patched(self, root: Path, wiki: Path):
        return patch.multiple(self.server, MEMORY_ROOT=root, WIKI_ROOT=wiki, GIT_REPO=root)

    def test_memory_corpus_master_file_first_then_newest_diary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, wiki = self._roots(tmp)
            with self._patched(root, wiki):
                result = self.server.tool_memory_search("needle-memory", corpus="memory", maxResults=10)

        paths = [item["path"] for item in result["results"]]
        self.assertTrue(paths[0].endswith("MEMORY.md"))
        newest = next(i for i, p in enumerate(paths) if p.endswith("memory/2026-08-30.md"))
        oldest = next(i for i, p in enumerate(paths) if p.endswith("memory/2026-05-01.md"))
        self.assertLess(newest, oldest)
        self.assertFalse(any(path.endswith("page.md") for path in paths))

    def test_wiki_corpus_searches_only_markdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, wiki = self._roots(tmp)
            with self._patched(root, wiki):
                result = self.server.tool_memory_search("needle-wiki", corpus="wiki", maxResults=10)

        paths = [item["path"] for item in result["results"]]
        self.assertTrue(any(path.endswith("page.md") for path in paths))
        self.assertTrue(any(path.endswith("syntheses/master.md") for path in paths))
        self.assertFalse(any(path.endswith("attachment.txt") for path in paths))
        self.assertFalse(any(path.endswith("MEMORY.md") for path in paths))

    def test_all_corpus_keeps_both_corpora_within_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, wiki = self._roots(tmp)
            with self._patched(root, wiki):
                result = self.server.tool_memory_search("needle", corpus="all", maxResults=2)

        paths = [item["path"] for item in result["results"]]
        self.assertEqual(len(paths), 2)
        self.assertTrue(any("/memory" in path or path.endswith("MEMORY.md") for path in paths))
        self.assertTrue(any("/wiki/" in path for path in paths))

    def test_invalid_corpus_is_an_error(self):
        result = self.server.tool_memory_search("needle", corpus="master")
        self.assertIn("error", result)
        self.assertEqual(result["results"], [])


if __name__ == "__main__":
    unittest.main()
