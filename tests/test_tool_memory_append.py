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

    def _patched(self, tmp: str):
        root = Path(tmp) / "workspace"
        wiki = Path(tmp) / "wiki"
        return root, patch.multiple(
            self.server, MEMORY_ROOT=root, WIKI_ROOT=wiki, GIT_REPO=root,
            today=lambda: "2026-07-01", git_commit=lambda *args, **kwargs: None,
        )

    def test_openclaw_appends_to_shared_diary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, patched = self._patched(tmp)
            with patched:
                result = self.server.tool_memory_append("openclaw", "Запись без metadata")
            content = Path(result["file"]).read_text(encoding="utf-8")

        self.assertEqual(Path(result["file"]), root / "memory/2026-07-01.md")
        self.assertTrue(content.startswith("# 2026-07-01\n"))
        self.assertIn("[openclaw]\nЗапись без metadata", content)

    def test_claude_appends_to_own_namespace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, patched = self._patched(tmp)
            with patched:
                result = self.server.tool_memory_append("claude", "Запись claude")

        self.assertEqual(Path(result["file"]), root / "memory/claude/2026-07-01.md")
        self.assertEqual(result["client"], "claude")

    def test_metadata_is_inline_not_frontmatter(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, patched = self._patched(tmp)
            with patched:
                result = self.server.tool_memory_append("openclaw", "Запись с metadata", {"topic": "unit", "count": 2})
            content = Path(result["file"]).read_text(encoding="utf-8")

        self.assertFalse(content.startswith("---"))
        self.assertIn("[openclaw] (topic=unit, count=2)\nЗапись с metadata", content)

    def test_existing_frontmatter_is_left_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, patched = self._patched(tmp)
            target = root / "memory/2026-07-01.md"
            target.parent.mkdir(parents=True)
            original = "---\nmetadata:\n  old: yes\n---\n# 2026-07-01\n"
            target.write_text(original, encoding="utf-8")
            with patched:
                self.server.tool_memory_append("openclaw", "Новая запись", {"new": "ok"})
            content = target.read_text(encoding="utf-8")

        self.assertTrue(content.startswith(original))
        self.assertIn("(new=ok)\nНовая запись", content)

    def test_empty_content_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, patched = self._patched(tmp)
            with patched:
                result = self.server.tool_memory_append("openclaw", "   ")

        self.assertIn("error", result)


if __name__ == "__main__":
    unittest.main()
