#!/usr/bin/env python3
import importlib.util
import tempfile
import unittest
from pathlib import Path


SERVER_PATH = Path(__file__).resolve().parents[1] / "src" / "server.py"


def load_server():
    spec = importlib.util.spec_from_file_location("mcp_memory_server_under_test", SERVER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PathSafetyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = load_server()

    def test_is_under_accepts_regular_child(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "base"
            child = base / "note.md"
            child.parent.mkdir(parents=True)
            child.write_text("ok", encoding="utf-8")

            self.assertTrue(self.server._is_under(child, base))

    def test_is_under_rejects_parent_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / "base"
            base.mkdir()
            outside = root / "outside.md"
            outside.write_text("bad", encoding="utf-8")

            self.assertFalse(self.server._is_under(base / ".." / "outside.md", base))

    def test_is_under_rejects_absolute_outside_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / "base"
            outside = root / "outside.md"
            base.mkdir()
            outside.write_text("bad", encoding="utf-8")

            self.assertFalse(self.server._is_under(outside.resolve(), base))

    def test_is_under_rejects_symlink_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / "base"
            outside = root / "outside"
            base.mkdir()
            outside.mkdir()
            target = outside / "secret.md"
            target.write_text("secret", encoding="utf-8")
            link = base / "linked.md"
            link.symlink_to(target)

            self.assertFalse(self.server._is_under(link, base))


if __name__ == "__main__":
    unittest.main()
