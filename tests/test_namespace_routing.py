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


class NamespaceRoutingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = load_server()

    def test_named_namespaces(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "memory-root"
            wiki = Path(tmp) / "wiki-root"
            with patch.object(self.server, "MEMORY_ROOT", root), patch.object(self.server, "WIKI_ROOT", wiki), patch.object(self.server, "GIT_REPO", root):
                for client_id in ("openclaw", "claude", "codex"):
                    with self.subTest(client_id=client_id):
                        ns_type, namespace_root, write_dirs = self.server.client_id_to_namespace(client_id)
                        self.assertEqual(ns_type, client_id)
                        self.assertEqual(namespace_root, root)
                        self.assertTrue(write_dirs)

    def test_external_namespace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "memory-root"
            wiki = Path(tmp) / "wiki-root"
            with patch.object(self.server, "MEMORY_ROOT", root), patch.object(self.server, "WIKI_ROOT", wiki), patch.object(self.server, "GIT_REPO", root):
                ns_type, namespace_root, write_dirs = self.server.client_id_to_namespace("external:foo")

            self.assertEqual(ns_type, "external:foo")
            self.assertEqual(namespace_root, root)
            self.assertIn(root / "memory/external/foo", write_dirs)
            self.assertIn(wiki / "inbox/external/foo", write_dirs)

    def test_unknown_namespace_is_rejected(self):
        with self.assertRaises(ValueError):
            self.server.client_id_to_namespace("unknown")


if __name__ == "__main__":
    unittest.main()
