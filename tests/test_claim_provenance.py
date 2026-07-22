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


class ClaimProvenanceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = load_server()

    def test_wiki_update_preserves_claim_provenance_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace"
            wiki = Path(tmp) / "wiki"
            with patch.object(self.server, "MEMORY_ROOT", root), patch.object(self.server, "WIKI_ROOT", wiki), patch.object(self.server, "GIT_REPO", root), patch.object(self.server, "git_commit_tree", lambda *args, **kwargs: None):
                result = self.server.tool_wiki_update(
                    slug="provenance",
                    title="Проверка provenance",
                    claims=[{
                        "text": "Проверяемый факт",
                        "source_refs": ["memory/openclaw/2026-07-21.md"],
                        "observed_at": "2026-07-21",
                    }],
                    client_id="openclaw",
                    refresh=False,
                )
                content = Path(result["file"]).read_text(encoding="utf-8")

        self.assertEqual(result["status"], "ok")
        self.assertIn("source_refs", content)
        self.assertIn("memory/openclaw/2026-07-21.md", content)
        self.assertIn("observed_at", content)


if __name__ == "__main__":
    unittest.main()
