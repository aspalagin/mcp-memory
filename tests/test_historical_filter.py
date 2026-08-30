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


class HistoricalFilterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = load_server()

    def test_historical_claim_is_hidden(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace"
            wiki = Path(tmp) / "wiki"
            page = wiki / "syntheses" / "history.md"
            page.parent.mkdir(parents=True)
            page.write_text(
                "---\nclaims:\n"
                "  - {\"text\": \"needle historical\", \"status\": \"superseded\"}\n"
                "  - {\"text\": \"needle current\", \"status\": \"current\"}\n"
                "---\n",
                encoding="utf-8",
            )
            with patch.multiple(self.server, MEMORY_ROOT=root, WIKI_ROOT=wiki, GIT_REPO=root):
                result = self.server.tool_memory_search("needle", corpus="wiki", maxResults=10)

        self.assertEqual(len(result["results"]), 1)
        self.assertIn("needle current", result["results"][0]["lines"])


if __name__ == "__main__":
    unittest.main()
