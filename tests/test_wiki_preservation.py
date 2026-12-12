"""Регрессии wiki_update: хронология и границы Markdown / YAML."""
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class WikiPreservationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / "src" / "server.py"
        spec = importlib.util.spec_from_file_location("wiki_preservation", path)
        cls.server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.server)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.page = root / "wiki/syntheses/sample.md"
        self.page.parent.mkdir(parents=True)
        roots = patch.multiple(self.server, MEMORY_ROOT=root, WIKI_ROOT=root / "wiki", GIT_REPO=root)
        roots.start()
        self.addCleanup(roots.stop)
        commit = patch.object(self.server, "git_commit", return_value=None)
        self.commit = commit.start()
        self.addCleanup(commit.stop)

    def update(self, **kwargs):
        result = self.server.tool_wiki_update("syntheses/sample", **kwargs)
        self.assertEqual(result.get("status"), "ok", result)
        return self.page.read_text(encoding="utf-8")

    def test_preserve_crlf_and_abort_bad_encoding_before_write(self):
        self.page.write_bytes(b"# Page\r\nPrevious text\r\n")
        self.update(content="added")
        before = self.page.read_bytes()
        self.assertIn(b"Previous text\r\n", before)
        self.assertNotIn(b"\n", before.replace(b"\r\n", b""))
        result = self.server.tool_wiki_update("syntheses/sample", heading="\ud800", content="error")
        self.assertIn("error", result)
        self.assertEqual(self.page.read_bytes(), before)
        self.assertEqual(self.commit.call_count, 1)

    def test_examples_are_not_state_or_note_targets(self):
        s = self.server
        example = "<!-- openclaw:state:start -->\nпример\n" + s.STATE_END_MARKER
        for start, end in [(s._HUMAN_START, s._HUMAN_END), (s._RELATED_START, s._RELATED_END), ("~~~md", "~~~")]:
            with self.subTest(start=start):
                protected = f"{start}\n{example}\n{end}"
                self.page.write_text(f"# T\n{protected}\n", encoding="utf-8")
                raw = self.update(state="сейчас")
                self.assertIn(protected, raw)
                self.assertIn("## Состояние\n", raw)

    def test_unclosed_state_does_not_pair_with_human_example(self):
        s = self.server
        tail = f"{s._HUMAN_START}\nпрежняя\n{s.STATE_END_MARKER}\n{s._HUMAN_END}\n"
        self.page.write_text("# T\n<!-- openclaw:state:start -->\nархив\n" + tail, encoding="utf-8")
        self.assertTrue(self.update(state="сейчас").endswith("архив\n" + tail))

    def test_frontmatter_comments_are_not_headings(self):
        meta = "---\n# T\n## Состояние\nstatus: active\nupdatedAt: old # UTC\n---\n"
        self.page.write_text(meta + "Текст\n", encoding="utf-8")
        raw = self.update(state="сейчас")
        self.assertIn("## Состояние\nstatus: active\n", raw)
        self.assertIn(" # UTC\n---\n\n## Состояние\n", raw)

    def test_markerless_state_stops_before_history(self):
        s = self.server
        for boundary in [s._HUMAN_START, "# Глава", "  ## Дополнения", "##\tИстория", "### Дата"]:
            with self.subTest(boundary=boundary):
                tail = f"{boundary}\nистория\n"
                if boundary == s._HUMAN_START:
                    tail += s._HUMAN_END + "\n"
                self.page.write_text("## Состояние\nстарое\n" + tail, encoding="utf-8")
                raw = self.update(state="сейчас")
                self.assertNotIn("старое", raw)
                self.assertTrue(raw.endswith(tail), raw)

    def test_note_without_markers_survives_legacy_migration(self):
        for combined in (True, False):
            with self.subTest(combined=combined):
                self.page.write_text("# T\n## Состояние\nстарое\n", encoding="utf-8")
                self.update(content="запись", state="первое" if combined else "")
                raw = self.update(state="второе")
                self.assertEqual(raw.count("запись"), 1)
                self.assertNotIn("старое", raw)

    def test_note_uses_real_marker_and_preserves_line_break_spaces(self):
        s = self.server
        prefix = f"# T\nПример {s._HUMAN_END}\n{s._HUMAN_START}\nпрежняя  \n"
        self.page.write_text(prefix + s._HUMAN_END + "\n", encoding="utf-8")
        raw = self.update(content="новая")
        self.assertIn(prefix + "\nновая\n" + s._HUMAN_END, raw)

    def test_claims_with_missing_or_empty_frontmatter(self):
        for prefix in ["", "---\n---\n", "---\n---", "---\nclaims: [] # комментарий\n---\n"]:
            with self.subTest(prefix=prefix):
                body = "# T\n" if not prefix or prefix.endswith("\n") else ""
                self.page.write_text(prefix + body, encoding="utf-8")
                raw = self.update(claims=[{"text": "факт"}])
                self.assertEqual(raw.count("---"), 2)
                self.assertNotIn("claims: []", raw)
                self.assertIn('"text": "факт"', raw)
                self.assertTrue(raw.endswith(body))
                if "# комментарий" in prefix:
                    self.assertIn("# комментарий", raw)

    def test_claims_keep_indentation_and_following_fields(self):
        for spaces in ("", "    "):
            with self.subTest(spaces=spaces):
                tail = "данные: |\n  текст  \n"
                self.page.write_text(f"---\nclaims:\n{spaces}- text: первый\n{tail}---\n# T\n", encoding="utf-8")
                raw = self.update(claims=[{"text": "второй"}])
                self.assertIn(f"{spaces}- text: первый\n{spaces}- " + "{", raw)
                self.assertIn(tail, raw)
                try:
                    import yaml
                except ImportError:
                    continue
                meta = yaml.safe_load(raw.split("---\n")[1])
                self.assertEqual([x["text"] for x in meta["claims"]], ["первый", "второй"])
                self.assertEqual(meta["данные"], "текст  \n")

    def test_control_characters_in_claim_do_not_break_yaml(self):
        text = "до\x85между\x7fпосле"
        raw = self.update(claims=[{"text": text}])
        self.assertNotIn("\x85", raw)
        self.assertNotIn("\x7f", raw)
        try:
            import yaml
        except ImportError:
            return
        self.assertEqual(yaml.safe_load(raw.split("---\n")[1])["claims"][0]["text"], text)

    def test_unsupported_frontmatter_does_not_partially_write(self):
        for meta in ["claims: [{text: old}]\n---\n", "claims: []\n", "updatedAt:\n  old\n---\n"]:
            with self.subTest(meta=meta):
                original = "---\n" + meta + "# T\n"
                self.page.write_text(original, encoding="utf-8")
                result = self.server.tool_wiki_update("syntheses/sample", content="note", claims=[{"text": "new"}])
                self.assertIn("error", result)
                self.assertEqual(self.page.read_text(encoding="utf-8"), original)
                self.commit.assert_not_called()
