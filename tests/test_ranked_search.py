"""Synthetic search cases; no access to the user's workspace."""
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class RankedSearchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        src = Path(__file__).resolve().parents[1] / "src" / "server.py"
        spec = importlib.util.spec_from_file_location("ranked_search", src)
        cls.server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.server)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.diary = root / "memory"
        self.wiki = root / "wiki"
        self.wiki.mkdir()
        self.diary.mkdir()
        roots = patch.multiple(self.server, MEMORY_ROOT=root, WIKI_ROOT=self.wiki, GIT_REPO=root)
        roots.start()
        self.addCleanup(roots.stop)

    def search(self, query, **kwargs):
        response = self.server.tool_memory_search(query, **kwargs)
        self.assertNotIn("error", response)
        return response["results"]

    def test_question_finds_late_answer_before_cutoff_in_both_engines(self):
        for path in [self.wiki / "notes.md", self.diary / "2026-03-01.md"]:
            path.write_text("План для Альфы\n" * 10 + "Переезд Альфы назначен на пятницу.\n", encoding="utf-8")
        for engine in (self.server.RG_BIN, None):
            with self.subTest(engine=engine), patch.object(self.server, "RG_BIN", engine):
                for corpus in ("memory", "wiki"):
                    hits = self.search("Когда назначили переезд Альфы?", corpus=corpus, maxResults=1)
                    self.assertEqual([h["line_number"] for h in hits], [11])

    def test_regex_no_longer_drops_late_lines(self):
        (self.diary / "2025-01-02.md").write_text("item\n" * 8)
        hits = self.search("^item$", corpus="memory", maxResults=8)
        self.assertEqual([h["line_number"] for h in hits], list(range(1, 9)))

    def test_relevance_beats_walk_order_and_file_recency(self):
        (self.diary / "2026-05-04.md").write_text("Lime on Monday")
        (self.diary / "2026-04-03.md").write_text("Build time for Lime: 40 seconds")
        (self.wiki / "A.md").write_text("Build the ship")
        hits = self.search("What is the build time for Lime?", maxResults=1)
        self.assertEqual([h["lines"] for h in hits], ["Build time for Lime: 40 seconds"])

    def test_date_can_be_in_daily_filename(self):
        for day in ("2026-01-02", "2026-01-03"):
            (self.diary / (day + ".md")).write_text("Проверили режим Сигма.", encoding="utf-8")
        hits = self.search("Как проверили режим Сигма 2 января?")
        self.assertTrue(hits[0]["path"].endswith("2026-01-02.md"))

    def test_long_line_returns_real_window_with_evidence(self):
        body = "prefix " * 45 + "Northern harbor opens on Sunday." + " suffix" * 45
        (self.wiki / "long.md").write_text(body)
        for q in ("When does the northern harbor open?", "northern harbor"):
            hit = self.search(q)[0]
            self.assertLessEqual(len(hit["lines"]), 200)
            self.assertIn(hit["lines"], body)
            self.assertIn("Northern harbor opens on Sunday.", hit["lines"])

    def test_explicit_mode_and_literal_metacharacters(self):
        (self.wiki / "sample.md").write_text("Quartz color: blue\nother\n")
        self.assertEqual(len(self.search("Quartz [color", mode="question")), 1)
        self.assertIn("error", self.server.tool_memory_search("[", mode="regex"))
        self.assertEqual(self.search("What color is Quartz?", mode="regex"), [])
        self.assertIn("error", self.server.tool_memory_search("Quartz", mode="other"))
        self.assertEqual(self.search("Какой он?", mode="question"), [])

    def test_question_skips_archived_and_hidden_sources(self):
        (self.wiki / "test.md").write_text(
            '---\nclaims:\n  - {"status":"archived","text":"violet density: 5"}\n---\nviolet density: 8')
        (self.wiki / "data.session.md").write_text("violet density: 0")
        hits = self.search("What is the density of violet?")
        self.assertEqual([h["lines"] for h in hits], ["violet density: 8"])

    def test_explicit_and_implicit_date_order(self):
        for day in ("2025-11-01", "2025-11-20"):
            (self.diary / (day + ".md")).write_text("Ruby deployment: done")
        latest = self.search("When was the Ruby deployment?")
        self.assertTrue(latest[0]["path"].endswith("2025-11-20.md"))
        earlier = self.search("What was the Ruby deployment on 2025-11-01?")
        self.assertTrue(earlier[0]["path"].endswith("2025-11-01.md"))

    def test_question_with_only_stop_words_and_an_unknown_term(self):
        (self.wiki / "a.md").write_text("This is a test of the index")
        self.assertEqual(self.search("What is the sizezuk of it?"), [])

    def test_auto_does_not_override_optional_regex_group(self):
        (self.wiki / "a.md").write_text("part one\npart two\npart three\n")
        hits = self.search("part one( two)?")
        self.assertEqual([h["lines"] for h in hits], ["part one"])

    def test_russian_yo_and_dotted_identifier(self):
        (self.wiki / "b.md").write_text("Расчет для batch.26 готов\nРасчёт для batchX26 готов", encoding="utf-8")
        hits = self.search("Когда расчёт batch.26 готов?")
        self.assertEqual(hits[0]["line_number"], 1)

    def test_ties_have_stable_path_and_line_order(self):
        for name in ("z", "b", "a"):
            (self.wiki / (name + ".md")).write_text("cobalt price\ncobalt price\n")
        for query in ("cobalt", "What is the price of cobalt?"):
            hits = self.search(query, maxResults=3)
            self.assertEqual([(Path(h["path"]).stem, h["line_number"]) for h in hits],
                             [("a", 1), ("a", 2), ("b", 1)])
