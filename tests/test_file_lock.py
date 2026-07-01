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


class FileLockTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = load_server()

    def test_file_lock_creates_parent_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "missing" / "nested" / "note.md"
            fd = self.server.file_lock(target)
            try:
                self.assertTrue(target.parent.exists())
                self.assertTrue(target.exists())
            finally:
                self.server.file_unlock(fd)


if __name__ == "__main__":
    unittest.main()
