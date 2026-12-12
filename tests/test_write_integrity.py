"""Изолированные проверки записи и локальных git-коммитов; нет обращения к рабочему git."""
import fcntl
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from unittest.mock import patch


SERVER_PATH = Path(__file__).resolve().parents[1] / "src" / "server.py"


class WriteIntegrityTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.wiki = self.root / "wiki"
        self.wiki.mkdir()
        config = self.root / "isolated.json"
        config.write_text(json.dumps({
            "memoryRoot": str(self.root), "wikiRoot": str(self.wiki), "gitRepo": str(self.root),
            "namespaces": {
                "openclaw": {"write": ["memory/"]},
                "codex": {"write": ["memory/codex/", "wiki/inbox/codex/"]},
                "external": {"write": ["memory/external/", "wiki/inbox/external/"]},
            },
        }))
        env = patch.dict(os.environ, {
            "PATH": os.environ.get("PATH", os.defpath), "HOME": str(self.root),
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CEILING_DIRECTORIES": str(self.root.parent),
            "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid",
            "MCP_MEMORY_CONFIG": str(config),
            "MCP_MEMORY_ROOT": str(self.root), "MCP_MEMORY_WIKI_ROOT": str(self.wiki),
            "MCP_MEMORY_GIT_REPO": str(self.root),
        }, clear=True)
        env.start()
        self.addCleanup(env.stop)
        spec = importlib.util.spec_from_file_location("write_server", SERVER_PATH)
        self.server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.server)
        self.server.today = lambda: "2026-07-01"
        self.daily = self.root / "memory/2026-07-01.md"

    def git(self, *args, repo=None):
        return subprocess.check_output(["git", "-C", str(repo or self.root), *args], text=True).strip()

    def init_repo(self, repo):
        self.git("init", "-q", repo=repo)
        self.git("commit", "-qm", "initial", "--allow-empty", repo=repo)
        (repo / "other.md").write_text("staged")
        self.git("add", "other.md", repo=repo)
        (repo / "other.md").write_text("unstaged")

    def propose(self, content):
        return self.server.tool_memory_propose_update(
            "concepts/test", content, "reason", "codex", {"force": True})

    def test_literal_path_cannot_commit_other_clients_staged_notes(self):
        self.init_repo(self.root)
        other = self.root / "memory/external/peer/2026-07-01.md"
        other.parent.mkdir(parents=True)
        other.write_text("peer staged")
        self.git("add", str(other))
        other.write_text("peer unstaged")
        result = self.server.tool_memory_append("external:*", "entry")
        self.assertNotIn("gitError", result)
        target = Path(result["file"]).relative_to(self.root)
        self.assertEqual(self.git("diff", "--name-only", "HEAD^", "HEAD"), str(target))
        self.assertEqual(self.git("show", f":{other.relative_to(self.root)}"), "peer staged")
        self.assertEqual(self.git("show", ":other.md"), "staged")

    def test_same_second_proposals_in_nested_wiki_keep_both_commits(self):
        self.init_repo(self.root)
        self.init_repo(self.wiki)
        with patch.object(self.server, "datetime") as clock:
            clock.now.return_value = datetime(2026, 7, 1, 12, 0, 0)
            first, second = self.propose("first"), self.propose("second")
        self.assertNotEqual(first["file"], second["file"])
        for result, value in ((first, "first"), (second, "second")):
            self.assertNotIn("gitError", result)
            path = Path(result["file"])
            self.assertIn(value, path.read_text())
            self.assertIn(value, self.git("show", f"HEAD:{path.relative_to(self.wiki)}", repo=self.wiki))
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1")
        self.assertEqual(self.git("rev-list", "--count", "HEAD", repo=self.wiki), "3")
        self.assertEqual(self.git("diff", "--cached", "--name-only", repo=self.wiki), "other.md")

    def test_concurrent_duplicate_check_and_create(self):
        self.init_repo(self.wiki)
        def submit(_):
            return self.server.tool_memory_propose_update(
                "concepts/test", "unique_test_2026 fresh_example_123", "reason", "codex", {"new_page": True})

        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(submit, range(3)))
        self.assertCountEqual([r["status"] for r in results], ["proposed", "duplicate", "duplicate"])
        self.assertEqual(self.git("rev-list", "--count", "HEAD", repo=self.wiki), "2")

    def test_failed_proposal_encoding_leaves_no_empty_file(self):
        with self.assertRaises(UnicodeEncodeError):
            self.propose("\ud800")
        self.assertEqual(list(self.wiki.rglob("*.md")), [])

    def test_ignored_target_reports_add_failure_without_commit(self):
        self.init_repo(self.root)
        (self.root / ".gitignore").write_text("memory/\n")
        result = self.server.tool_memory_append("openclaw", "saved")
        self.assertTrue(result["gitError"])
        self.assertIn("saved", self.daily.read_text())
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "other.md")

    def test_rejected_commits_report_git_error_without_losing_writes(self):
        self.init_repo(self.root)
        head = self.git("rev-parse", "HEAD")
        hook = self.root / ".git/hooks/pre-commit"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o700)
        for result, status in ((self.server.tool_memory_append("openclaw", "saved"), "ok"),
                               (self.propose("saved"), "proposed")):
            self.assertEqual(result["status"], status)
            self.assertTrue(result["gitError"])
            self.assertIn("saved", Path(result["file"]).read_text())
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("show", ":other.md"), "staged")

    def test_diff_failure_stops_before_commit(self):
        self.init_repo(self.root)
        run = subprocess.run

        def fail_diff(args, **kwargs):
            if "diff" in args:
                return subprocess.CompletedProcess(args, 128, stderr="diff failed")
            return run(args, **kwargs)

        with patch.object(subprocess, "run", side_effect=fail_diff):
            result = self.server.tool_memory_append("openclaw", "saved")
        self.assertIn("diff failed", result.get("gitError", ""))
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1")

    def test_encoding_error_does_not_truncate_existing_diary(self):
        self.daily.parent.mkdir()
        self.daily.write_bytes(b"old note\r\n")
        with self.assertRaises(UnicodeEncodeError):
            self.server.tool_memory_append("openclaw", "\ud800")
        self.assertEqual(self.daily.read_bytes(), b"old note\r\n")

    def test_append_preserves_original_bytes(self):
        self.daily.parent.mkdir()
        self.daily.write_bytes(b"old note\r\n")
        self.server.tool_memory_append("openclaw", "entry")
        self.assertTrue(self.daily.read_bytes().startswith(b"old note\r\n"))

    def test_parallel_wiki_writes_preserve_each_note_and_commit(self):
        self.init_repo(self.wiki)
        def update(i):
            return self.server.tool_wiki_update("inbox/codex/thread", client_id="codex", content=f"item-{i}")

        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(update, range(5)))
        self.assertFalse([r for r in results if "gitError" in r or "error" in r])
        self.assertEqual(self.git("rev-list", "--count", "HEAD", repo=self.wiki), "6")
        body = self.git("show", "HEAD:inbox/codex/thread.md", repo=self.wiki)
        for i in range(5):
            self.assertEqual(body.count(f"item-{i}"), 1)

    def test_force_does_not_change_allowed_proposal_roots(self):
        with tempfile.TemporaryDirectory() as elsewhere:
            result = self.server.tool_memory_propose_update(
                str(Path(elsewhere) / "other.md"), "fact", "reason", "codex", {"force": True})
        self.assertIn("error", result)
        self.assertEqual(list(self.wiki.rglob("*.md")), [])

    def test_append_wont_follow_a_redirected_daily_file(self):
        self.daily.parent.mkdir()
        other = self.root / "unrelated.md"
        other.write_text("unchanged")
        self.daily.symlink_to(other)
        result = self.server.tool_memory_append("openclaw", "entry")
        self.assertIn("error", result)
        self.assertEqual(other.read_text(), "unchanged")

    def test_concurrent_append_keeps_one_commit_per_entry(self):
        self.init_repo(self.root)
        items = [f"entry_{i}" for i in range(6)]
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(lambda item: self.server.tool_memory_append("openclaw", item), items))
        self.assertFalse([r["gitError"] for r in results if "gitError" in r])
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "7")
        body = self.daily.read_text()
        self.assertEqual(body.count("# 2026-07-01"), 1)
        for item in items:
            self.assertEqual(body.count(item), 1)

    def test_parallel_clients_share_repo_but_not_index_changes(self):
        self.init_repo(self.root)
        clients = [f"external:client-{i}" for i in range(5)]
        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(lambda name: self.server.tool_memory_append(name, name), clients))
        for result in results:
            self.assertNotIn("gitError", result)
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "6")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "other.md")
        self.assertEqual(self.git("show", ":other.md"), "staged")

    def test_unchanged_target_does_not_commit_unrelated_staged_change(self):
        self.init_repo(self.root)
        self.server.tool_memory_append("openclaw", "saved")
        head = self.git("rev-parse", "HEAD")
        self.assertIsNone(self.server.git_commit(self.daily, "no change", "openclaw"))
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "other.md")

    def test_new_note_is_not_executable(self):
        fd = self.server.file_lock(self.daily)
        self.server.file_unlock(fd)
        self.assertEqual(self.daily.stat().st_mode & 0o111, 0)

    def test_failed_lock_and_unlock_close_descriptor(self):
        for action in (fcntl.LOCK_EX, fcntl.LOCK_UN):
            with self.subTest(action=action):
                fd = os.open(self.root / "note", os.O_RDWR | os.O_CREAT, 0o600)
                try:
                    with patch.object(os, "open", return_value=fd), patch.object(fcntl, "flock", side_effect=OSError):
                        with self.assertRaises(OSError):
                            if action == fcntl.LOCK_EX:
                                self.server.file_lock(self.root / "note")
                            else:
                                self.server.file_unlock(fd)
                    with self.assertRaises(OSError):
                        os.fstat(fd)
                finally:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
