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


class ToolWikiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = load_server()

    def test_wiki_update_and_get(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace"
            wiki = Path(tmp) / "wiki"
            with patch.object(self.server, "MEMORY_ROOT", root), patch.object(self.server, "WIKI_ROOT", wiki), patch.object(self.server, "GIT_REPO", root), patch.object(self.server, "git_commit", lambda *args, **kwargs: None):
                update = self.server.tool_wiki_update(
                    slug="test-page",
                    title="Тестовая страница",
                    content="Тестовая заметка",
                    client_id="openclaw",
                )
                get = self.server.tool_wiki_get("test-page", client_id="openclaw")

        self.assertEqual(update["status"], "ok")
        self.assertTrue(update["created"])
        self.assertNotIn("compiled", update)
        self.assertIn("Тестовая заметка", get["content"])
        self.assertTrue(get["path"].endswith("inbox/openclaw/test-page.md"))

    def test_wiki_get_missing_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace"
            wiki = Path(tmp) / "wiki"
            with patch.object(self.server, "MEMORY_ROOT", root), patch.object(self.server, "WIKI_ROOT", wiki), patch.object(self.server, "GIT_REPO", root):
                result = self.server.tool_wiki_get("missing", client_id="openclaw")

        self.assertEqual(result["error"], "Not found")


if __name__ == "__main__":
    unittest.main()
