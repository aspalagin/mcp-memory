#!/usr/bin/env python3
"""Защита memory_propose_update от дублей и несуществующих целей (28.08.2026)."""
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


SERVER_PATH = Path(__file__).resolve().parents[1] / "src" / "server.py"


def load_server():
    spec = importlib.util.spec_from_file_location("mcp_memory_server_guard_test", SERVER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PAGE = """---
id: synthesis.telegram
claims:
  - {"id":"buttons-hotfix-2026-08-26","text":"Хотфикс telegram-native-buttons-param v2 нормализует плоский параметр buttons; сообщение №62137 получило reply_markup с обеими кнопками.","observed_at":"2026-08-26T13:26:50Z"}
---
## Кнопки
Хотфикс `telegram-native-buttons-param` v2: сообщение №62137 с `buttons` получило `reply_markup` с обеими кнопками после рестарта gateway 26.08.2026.
"""

DUP_CONTENT = """### 26.08.2026 — параметр buttons после хотфикса v2
- Хотфикс telegram-native-buttons-param v2 нормализует плоский параметр buttons. После рестарта gateway контрольное сообщение №62137 получило reply_markup с обеими кнопками.
observed_at: 2026-08-26T13:26:50Z
"""

NEW_CONTENT = """### 27.08.2026 — лимит медиа
- Telegram принимает не больше 20 медиа в одном rich-сообщении; при 21+ хвост теряется (проверено Telethon, rich_message.blocks).
observed_at: 2026-08-27
"""


class ProposalGuardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = load_server()

    def _env(self, tmp):
        root = Path(tmp) / "workspace"
        wiki = Path(tmp) / "wiki"
        (wiki / "syntheses").mkdir(parents=True)
        (wiki / "syntheses" / "telegram.md").write_text(PAGE, encoding="utf-8")
        return patch.multiple(self.server, MEMORY_ROOT=root, WIKI_ROOT=wiki, GIT_REPO=root, git_commit=lambda *a, **k: None)

    def _propose(self, target, content, metadata=None):
        return self.server.tool_memory_propose_update(
            target=target, content=content, rationale="тест", client_id="codex",
            metadata={"source_trust": "agent", **(metadata or {})},
        )

    def test_fact_already_on_page_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp, self._env(tmp):
            result = self._propose("wiki/syntheses/telegram.md", DUP_CONTENT)
            self.assertEqual(result["status"], "already_in_wiki")
            self.assertTrue(result["dateMatch"])
            log = self.server.WIKI_ROOT / "inbox" / "codex" / "rejected-proposals.jsonl"
            self.assertTrue(log.exists())

    def test_new_fact_is_proposed_and_repeat_is_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp, self._env(tmp):
            first = self._propose("wiki/syntheses/telegram.md", NEW_CONTENT)
            self.assertEqual(first["status"], "proposed")
            second = self._propose("wiki/syntheses/telegram.md", NEW_CONTENT + "\n- мелкое уточнение")
            self.assertEqual(second["status"], "duplicate")
            self.assertEqual(second["duplicateOf"], first["file"])

    def test_missing_page_requires_new_page_flag(self):
        with tempfile.TemporaryDirectory() as tmp, self._env(tmp):
            rejected = self._propose("wiki/syntheses/telegram-bot.md", NEW_CONTENT)
            self.assertEqual(rejected["status"], "rejected")
            self.assertIn("syntheses/telegram.md", rejected["suggestions"])
            allowed = self._propose("wiki/syntheses/telegram-bot.md", NEW_CONTENT, {"new_page": True})
            self.assertEqual(allowed["status"], "proposed")

    def test_force_bypasses_guard(self):
        with tempfile.TemporaryDirectory() as tmp, self._env(tmp):
            result = self._propose("wiki/syntheses/telegram.md", DUP_CONTENT, {"force": True})
            self.assertEqual(result["status"], "proposed")

    def test_memory_md_target_without_file_still_allowed(self):
        with tempfile.TemporaryDirectory() as tmp, self._env(tmp):
            result = self._propose("MEMORY.md", NEW_CONTENT)
            self.assertEqual(result["status"], "proposed")


if __name__ == "__main__":
    unittest.main()
