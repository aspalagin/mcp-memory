"""Проверки через stdio с изолированной конфигурацией и пустыми корнями."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SERVER = Path(__file__).resolve().parents[1] / "src" / "server.py"


class StdioTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def exchange(self, *requests):
        env = dict(os.environ, MCP_MEMORY_ROOT=str(self.root), MCP_MEMORY_CLIENT_ID="codex",
                   MCP_MEMORY_CONFIG=str(self.root / "defaults.json"),
                   MCP_MEMORY_WIKI_ROOT=str(self.root / "wiki"), MCP_MEMORY_GIT_REPO=str(self.root))
        payload = "".join(json.dumps({"jsonrpc": "2.0", **req}) + "\n" for req in requests)
        proc = subprocess.run([sys.executable, "-B", str(SERVER)], input=payload, env=env,
                              cwd=self.root, text=True, capture_output=True, check=True, timeout=10)
        return [json.loads(line) for line in proc.stdout.splitlines()]

    def test_notification_cannot_trigger_a_write_or_generate_a_reply(self):
        responses = self.exchange(
            {"method": "initialize", "id": 0},
            {"method": "notifications/initialized"},
            {"method": "tools/call", "params": {"name": "memory_append", "arguments": {"content": "ignored"}}},
            {"method": "ping", "id": 1},
        )
        self.assertEqual(list(self.root.rglob("*.md")), [])
        self.assertEqual([r["id"] for r in responses], [0, 1])
        self.assertEqual(responses[1]["result"], {})

    def test_bad_arguments_are_not_an_internal_error(self):
        malformed, wrong_type, ok = self.exchange(
            {"method": "tools/call", "id": 1, "params": {"name": "memory_status", "arguments": []}},
            {"method": "tools/call", "id": 2, "params": {"name": "wiki_update", "arguments": {
                "slug": "sample", "content": "test", "create": "false"}}},
            {"method": "tools/call", "id": 3, "params": {"name": "memory_status"}},
        )
        self.assertEqual(malformed["error"]["code"], -32602)
        self.assertTrue(wrong_type["result"]["isError"])
        self.assertEqual(list(self.root.rglob("*.md")), [])
        self.assertEqual(json.loads(ok["result"]["content"][0]["text"])["client"], "codex")
