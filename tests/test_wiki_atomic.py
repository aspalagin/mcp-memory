"""Atomic publication: preserve old readers and distinguish pre/post-rename errors."""
import importlib.util
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class AtomicWikiTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        src = Path(__file__).resolve().parents[1] / "src" / "server.py"
        spec = importlib.util.spec_from_file_location("atomic_wiki", src)
        self.server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.server)
        self.server.MEMORY_ROOT = self.server.GIT_REPO = root
        self.server.WIKI_ROOT = root / "wiki"
        self.page = root / "wiki/syntheses/sample.md"
        self.page.parent.mkdir(parents=True)
        self.original = b"# Original\n"
        self.page.write_bytes(self.original)
        self.page.chmod(0o640)
        commits = patch.object(self.server, "git_commit", return_value=None)
        self.commit = commits.start()
        self.addCleanup(commits.stop)

    def update(self, **options):
        return self.server.tool_wiki_update("syntheses/sample", content="Added", **options)

    def test_open_reader_keeps_old_version_and_mode_is_preserved(self):
        with self.page.open("rb") as reader:
            reply = self.update()
            self.assertEqual(reader.read(), self.original)
        self.assertEqual(reply["status"], "ok")
        self.assertFalse(reply["created"])
        self.assertIn(b"Added", self.page.read_bytes())
        self.assertEqual(stat.S_IMODE(self.page.stat().st_mode), 0o640)
        self.assertEqual(list(self.page.parent.iterdir()), [self.page])
        self.commit.assert_called_once()

    def test_pre_publish_failure_preserves_existing_page_and_cleans_up(self):
        for step in ("fsync", "replace"):
            with self.subTest(step=step), patch.object(os, step, side_effect=OSError("disk error")):
                self.assertIn("error", self.update())
                self.assertEqual(self.page.read_bytes(), self.original)
                self.assertEqual(list(self.page.parent.iterdir()), [self.page])
                self.commit.assert_not_called()

    def test_failed_creation_leaves_no_placeholder(self):
        self.page.unlink()
        with patch.object(os, "replace", side_effect=OSError("rename failed")):
            self.assertIn("error", self.update())
        self.assertEqual(list(self.page.parent.iterdir()), [])
        self.assertIn("error", self.update(create=False))
        self.assertTrue(self.update()["created"])
        self.assertEqual(stat.S_IMODE(self.page.stat().st_mode) & 0o077, 0)
        self.commit.assert_called_once()

    def test_post_publish_sync_warning_does_not_invite_a_second_append(self):
        calls = []
        def sync(fd):
            directory = stat.S_ISDIR(os.fstat(fd).st_mode)
            calls.append(directory)
            if directory:
                raise OSError("directory sync failed")

        with patch.object(os, "fsync", side_effect=sync):
            reply = self.update()
        self.assertEqual(calls, [False, True])
        self.assertEqual(reply["status"], "ok")
        self.assertIn("durabilityWarning", reply)
        self.assertEqual(self.page.read_bytes().count(b"Added"), 1)
        self.commit.assert_called_once()

    def test_linked_files_fail_closed(self):
        other = self.page.with_name("other.md")
        self.page.rename(other)
        for link in (self.page.symlink_to, self.page.hardlink_to):
            link(other)
            self.assertIn("error", self.update())
            self.assertEqual(other.read_bytes(), self.original)
            self.page.unlink()
        self.commit.assert_not_called()

    def test_detects_an_external_edit_during_rendering(self):
        render = self.server._append_human_note
        def changed(*args):
            self.page.write_text("Changed in another editor\n", encoding="utf-8")
            return render(*args)

        with patch.object(self.server, "_append_human_note", side_effect=changed):
            self.assertIn("error", self.update())
        self.assertEqual(self.page.read_text(), "Changed in another editor\n")
        self.commit.assert_not_called()
