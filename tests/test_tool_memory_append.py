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


class ToolMemoryAppendTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = load_server()

    def test_append_without_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace"
            wiki = Path(tmp) / "wiki"
            with patch.object(self.server, "MEMORY_ROOT", root), patch.object(self.server, "WIKI_ROOT", wiki), patch.object(self.server, "GIT_REPO", root), patch.object(self.server, "today", lambda: "2026-07-01"), patch.object(self.server, "git_commit", lambda *args, **kwargs: None):
                result = self.server.tool_memory_append("openclaw", "Запись без metadata")

            content = Path(result["file"]).read_text(encoding="utf-8")

        self.assertNotIn("---\nmetadata:", content)
        self.assertIn("Запись без metadata", content)

    def test_append_with_metadata_creates_frontmatter(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace"
            wiki = Path(tmp) / "wiki"
            with patch.object(self.server, "MEMORY_ROOT", root), patch.object(self.server, "WIKI_ROOT", wiki), patch.object(self.server, "GIT_REPO", root), patch.object(self.server, "today", lambda: "2026-07-01"), patch.object(self.server, "git_commit", lambda *args, **kwargs: None):
                result = self.server.tool_memory_append("openclaw", "Запись с metadata", {"topic": "unit", "count": 2})

            content = Path(result["file"]).read_text(encoding="utf-8")

        self.assertIn("---\nmetadata:\n  topic: unit\n  count: 2\n---\n", content)
        self.assertIn("Запись с metadata", content)

    def test_append_with_metadata_merges_existing_frontmatter(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace"
            wiki = Path(tmp) / "wiki"
            target = root / "memory/openclaw/2026-07-01.md"
            target.parent.mkdir(parents=True)
            target.write_text("---\nmetadata:\n  old: yes\n---\n# 2026-07-01 — openclaw\n", encoding="utf-8")
            with patch.object(self.server, "MEMORY_ROOT", root), patch.object(self.server, "WIKI_ROOT", wiki), patch.object(self.server, "GIT_REPO", root), patch.object(self.server, "today", lambda: "2026-07-01"), patch.object(self.server, "git_commit", lambda *args, **kwargs: None):
                self.server.tool_memory_append("openclaw", "Новая запись", {"new": "ok"})

            content = target.read_text(encoding="utf-8")

        self.assertIn("  old: yes", content)
        self.assertIn("  new: ok", content)


if __name__ == "__main__":
    unittest.main()
