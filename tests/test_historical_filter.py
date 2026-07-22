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

    def _roots(self, tmp: str) -> tuple[Path, Path]:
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
        return root, wiki

    def test_historical_claim_is_hidden_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, wiki = self._roots(tmp)
            with patch.object(self.server, "MEMORY_ROOT", root), patch.object(self.server, "WIKI_ROOT", wiki), patch.object(self.server, "GIT_REPO", root):
                result = self.server.tool_memory_search("needle", corpus="wiki", maxResults=10)

        self.assertEqual(len(result["results"]), 1)
        self.assertIn("needle current", result["results"][0]["lines"])

    def test_include_historical_returns_both_claims(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, wiki = self._roots(tmp)
            with patch.object(self.server, "MEMORY_ROOT", root), patch.object(self.server, "WIKI_ROOT", wiki), patch.object(self.server, "GIT_REPO", root):
                result = self.server.tool_memory_search("needle", corpus="wiki", maxResults=10, include_historical=True)

        lines = "\n".join(item["lines"] for item in result["results"])
        self.assertIn("needle historical", lines)
        self.assertIn("needle current", lines)


if __name__ == "__main__":
    unittest.main()
