#!/usr/bin/env python3
"""Блок «Состояние» (state) и создание полноценных страниц entities/concepts/syntheses (08.11.2026)."""
import importlib.util
import re
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch


SERVER_PATH = Path(__file__).resolve().parents[1] / "src" / "server.py"

PAGE_WITH_EVERYTHING = """---
id: person.ivan
pageType: entity
entityType: person
title: "Иван"
status: active
updatedAt: 2026-01-01T00:00:00Z
sourceIds:
  - memory/2026-01-01.md
claims:
  - {"id": "c1", "text": "старый факт", "evidence": [{"path": "memory/2026-01-01.md"}]}
---

# Иван

## Текущее состояние

Раздел внешнего генератора: его не трогаем.

## Notes
<!-- openclaw:human:start -->
Человеческая заметка.
<!-- openclaw:human:end -->

## Related
<!-- openclaw:wiki:related:start -->
- [Пётр](petr.md)
<!-- openclaw:wiki:related:end -->
"""


def load_server():
    spec = importlib.util.spec_from_file_location("mcp_memory_server_state_under_test", SERVER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def frontmatter_lines(raw: str) -> list[str]:
    match = re.match(r"\A---\n(.*?)\n---\n", raw, flags=re.S)
    return match.group(1).splitlines() if match else []


def state_block(raw: str) -> str:
    match = re.search(r"<!-- openclaw:state:start[^>]*-->\n(.*?)\n<!-- openclaw:state:end -->", raw, flags=re.S)
    return match.group(1) if match else ""


class WikiStateAndCreateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = load_server()

    @contextmanager
    def wiki(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace"
            wiki = Path(tmp) / "wiki"
            with patch.object(self.server, "MEMORY_ROOT", root), patch.object(self.server, "WIKI_ROOT", wiki), \
                    patch.object(self.server, "GIT_REPO", root), patch.object(self.server, "git_commit", lambda *args, **kwargs: None):
                yield wiki

    def write_page(self, wiki: Path, relative: str, raw: str) -> Path:
        path = wiki / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(raw, encoding="utf-8")
        return path

    # ── блок «Состояние» ─────────────────────────────────────────────────────

    def test_state_inserted_after_h1_and_other_blocks_untouched(self):
        with self.wiki() as wiki:
            path = self.write_page(wiki, "entities/ivan.md", PAGE_WITH_EVERYTHING)
            result = self.server.tool_wiki_update(slug="entities/ivan", state="Ждём ответа по ТЗ.\nСрок — 10.11.", client_id="openclaw")
            raw = path.read_text(encoding="utf-8")

        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["stateReplaced"])
        self.assertFalse(result["created"])
        lines = raw.split("\n")
        h1 = lines.index("# Иван")
        self.assertEqual(lines[h1 + 1], "")
        self.assertEqual(lines[h1 + 2], "## Состояние")
        self.assertRegex(lines[h1 + 3], r"^<!-- openclaw:state:start updated=\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z -->$")
        self.assertEqual(lines[h1 + 4:h1 + 7], ["Ждём ответа по ТЗ.", "Срок — 10.11.", "<!-- openclaw:state:end -->"])
        self.assertEqual(lines[h1 + 7], "")
        self.assertEqual(lines[h1 + 8], "## Текущее состояние")
        # Раздел генератора, human- и related-блоки, claims — без изменений.
        self.assertIn("## Текущее состояние\n\nРаздел внешнего генератора: его не трогаем.\n", raw)
        self.assertIn("<!-- openclaw:human:start -->\nЧеловеческая заметка.\n<!-- openclaw:human:end -->", raw)
        self.assertIn("<!-- openclaw:wiki:related:start -->\n- [Пётр](petr.md)\n<!-- openclaw:wiki:related:end -->", raw)
        self.assertEqual(raw.count("openclaw:state:start"), 1)
        self.assertEqual(raw.count('"text": "старый факт"'), 1)
        self.assertNotIn("updatedAt: 2026-01-01T00:00:00Z", raw)

    def test_state_replaced_only_between_markers(self):
        with self.wiki() as wiki:
            path = self.write_page(wiki, "entities/ivan.md", PAGE_WITH_EVERYTHING)
            self.server.tool_wiki_update(slug="entities/ivan", state="Первое", client_id="openclaw")
            first = path.read_text(encoding="utf-8")
            self.server.tool_wiki_update(slug="entities/ivan", state="Второе\nс двумя строками", client_id="openclaw")
            second = path.read_text(encoding="utf-8")

        self.assertEqual(state_block(first), "Первое")
        self.assertEqual(state_block(second), "Второе\nс двумя строками")
        self.assertNotIn("Первое", second)
        self.assertEqual(second.count("## Состояние"), 1)
        self.assertEqual(second.count("openclaw:state:start"), 1)
        # Всё, кроме блока состояния и updatedAt, байт-в-байт как после первого вызова.
        strip = lambda raw: re.sub(r"<!-- openclaw:state:start.*?<!-- openclaw:state:end -->", "", re.sub(r"^updatedAt: .*$", "", raw, flags=re.M), flags=re.S)
        self.assertEqual(strip(first), strip(second))

    def test_state_without_h1_goes_right_after_frontmatter(self):
        raw_page = "---\nid: synthesis.foo\npageType: synthesis\ntitle: Foo\nupdatedAt: 2026-01-01T00:00:00Z\n---\n\nПросто абзац.\n"
        with self.wiki() as wiki:
            path = self.write_page(wiki, "syntheses/foo.md", raw_page)
            self.server.tool_wiki_update(slug="syntheses/foo", state="Состояние без H1", client_id="openclaw")
            raw = path.read_text(encoding="utf-8")

        lines = raw.split("\n")
        self.assertEqual(lines[5], "---")
        self.assertEqual(lines[6], "")
        self.assertEqual(lines[7], "## Состояние")
        self.assertEqual(lines[9], "Состояние без H1")
        self.assertEqual(lines[10], "<!-- openclaw:state:end -->")
        self.assertEqual(lines[11], "")
        self.assertEqual(lines[12], "Просто абзац.")

    def test_existing_state_heading_without_markers_gets_markers(self):
        raw_page = (
            "---\nid: synthesis.foo\npageType: synthesis\ntitle: Foo\nupdatedAt: 2026-01-01T00:00:00Z\n---\n\n# Foo\n\n"
            "## Состояние\n\nСтарое тело раздела.\nВторая строка.\n\n## Notes\n<!-- openclaw:human:start -->\n<!-- openclaw:human:end -->\n"
        )
        with self.wiki() as wiki:
            path = self.write_page(wiki, "syntheses/foo.md", raw_page)
            self.server.tool_wiki_update(slug="syntheses/foo", state="Новое тело", client_id="openclaw")
            raw = path.read_text(encoding="utf-8")

        self.assertNotIn("Старое тело раздела.", raw)
        self.assertEqual(raw.count("## Состояние"), 1)
        self.assertRegex(raw, r"# Foo\n\n## Состояние\n<!-- openclaw:state:start updated=[^>]+ -->\nНовое тело\n<!-- openclaw:state:end -->\n\n## Notes\n")

    def test_current_state_section_of_generator_is_not_treated_as_state(self):
        raw_page = (
            "---\nid: person.ivan\npageType: entity\nentityType: person\ntitle: Иван\nupdatedAt: 2026-01-01T00:00:00Z\n---\n\n# Иван\n\n"
            "## Текущее состояние\n\nТекст генератора.\n\n## Notes\n<!-- openclaw:human:start -->\n<!-- openclaw:human:end -->\n"
        )
        with self.wiki() as wiki:
            path = self.write_page(wiki, "entities/ivan.md", raw_page)
            self.server.tool_wiki_update(slug="entities/ivan", state="Наше состояние", client_id="openclaw")
            raw = path.read_text(encoding="utf-8")

        self.assertIn("## Текущее состояние\n\nТекст генератора.\n", raw)
        self.assertRegex(raw, r"# Иван\n\n## Состояние\n<!-- openclaw:state:start updated=[^>]+ -->\nНаше состояние\n<!-- openclaw:state:end -->\n\n## Текущее состояние\n")

    def test_state_combined_with_content_and_claims(self):
        with self.wiki() as wiki:
            path = self.write_page(wiki, "entities/ivan.md", PAGE_WITH_EVERYTHING)
            result = self.server.tool_wiki_update(
                slug="entities/ivan", state="Состояние", content="Новая заметка",
                claims=[{"id": "c2", "text": "новый факт", "evidence": [{"path": "memory/2026-11-08.md"}]}], client_id="openclaw",
            )
            raw = path.read_text(encoding="utf-8")

        self.assertEqual(result["claimsAdded"], 1)
        self.assertTrue(result["contentAppended"])
        self.assertTrue(result["stateReplaced"])
        self.assertEqual(state_block(raw), "Состояние")
        self.assertIn('"text": "старый факт"', raw)
        self.assertIn('"text": "новый факт"', raw)
        self.assertIn("Человеческая заметка.\n\nНовая заметка\n<!-- openclaw:human:end -->", raw)

    def test_empty_state_changes_nothing_and_old_calls_unchanged(self):
        with self.wiki() as wiki:
            path = self.write_page(wiki, "entities/ivan.md", PAGE_WITH_EVERYTHING)
            only_content = self.server.tool_wiki_update(slug="entities/ivan", content="Только заметка", client_id="openclaw")
            only_claims = self.server.tool_wiki_update(slug="entities/ivan", claims=[{"text": "только claim"}], client_id="openclaw")
            nothing = self.server.tool_wiki_update(slug="entities/ivan", state="   ", client_id="openclaw")
            raw = path.read_text(encoding="utf-8")

        self.assertEqual(only_content["status"], "ok")
        self.assertFalse(only_content["stateReplaced"])
        self.assertEqual(only_claims["claimsAdded"], 1)
        self.assertFalse(only_claims["stateReplaced"])
        self.assertEqual(nothing["error"], "content, claims or state is required")
        self.assertNotIn("openclaw:state:start", raw)
        self.assertNotIn("## Состояние", raw)
        self.assertIn("Только заметка", raw)
        self.assertIn('"text": "только claim"', raw)

    # ── создание страниц ─────────────────────────────────────────────────────

    def assert_new_page_frontmatter(self, raw: str, expected: list[str]):
        lines = frontmatter_lines(raw)
        for line in expected:
            self.assertIn(line, lines)
        self.assertTrue(any(re.match(r"^updatedAt: \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", line) for line in lines), lines)
        self.assertEqual(len([line for line in lines if line.startswith("id:")]), 1)

    def test_create_entity_person_project_organization_media(self):
        cases = {
            "person": ("entities/ivan-petrov", "id: person.ivan-petrov"),
            "project": ("entities/afk-what-they-write", "id: project.afk-what-they-write"),
            "organization": ("entities/avito", "id: entity.avito"),
            "media": ("entities/afisha-daily", "id: entity.afisha-daily"),
        }
        with self.wiki() as wiki:
            for entity_type, (slug, expected_id) in cases.items():
                result = self.server.tool_wiki_update(
                    slug=slug, title="Заголовок", entity_type=entity_type, aliases=["Алиас 1", " Алиас 2 ", ""],
                    state="Начальное состояние", client_id="openclaw",
                )
                raw = (wiki / f"{slug}.md").read_text(encoding="utf-8")
                self.assertTrue(result["created"], entity_type)
                self.assertTrue(result["stateReplaced"])
                self.assert_new_page_frontmatter(raw, [
                    expected_id, "pageType: entity", f"entityType: {entity_type}", 'title: "Заголовок"',
                    "aliases:", '  - "Алиас 1"', '  - "Алиас 2"', "status: active", "sourceIds: []", "claims: []",
                ])
                self.assertNotIn('  - ""', raw)
                self.assertRegex(raw, r"\n---\n\n# Заголовок\n\n## Состояние\n<!-- openclaw:state:start updated=[^>]+ -->\nНачальное состояние\n<!-- openclaw:state:end -->\n\n## Notes\n<!-- openclaw:human:start -->\n<!-- openclaw:human:end -->\n\Z")

    def test_create_entity_requires_entity_type(self):
        with self.wiki() as wiki:
            result = self.server.tool_wiki_update(slug="entities/ivan-petrov", title="Иван", content="заметка", client_id="openclaw")
            bad_type = self.server.tool_wiki_update(slug="entities/ivan-petrov", title="Иван", content="заметка", entity_type="company", client_id="openclaw")
            exists = (wiki / "entities" / "ivan-petrov.md").exists()

        self.assertIn("entity_type is required", result["error"])
        self.assertIn("entity_type must be one of", bad_type["error"])
        self.assertFalse(exists)

    def test_existing_entity_page_does_not_need_entity_type(self):
        with self.wiki() as wiki:
            self.write_page(wiki, "entities/ivan.md", PAGE_WITH_EVERYTHING)
            result = self.server.tool_wiki_update(slug="entities/ivan", content="дополнение", client_id="openclaw")
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["created"])

    def test_create_synthesis_and_concept_ids(self):
        with self.wiki() as wiki:
            explicit = self.server.tool_wiki_update(slug="syntheses/openclaw", title="OpenClaw", content="заметка", client_id="openclaw")
            explicit_raw = (wiki / "syntheses" / "openclaw.md").read_text(encoding="utf-8")
            (wiki / "syntheses").mkdir(exist_ok=True)
            bare = self.server.tool_wiki_update(slug="decisions", title="Решения", content="заметка", client_id="openclaw")
            bare_raw = Path(bare["file"]).read_text(encoding="utf-8")
            concept = self.server.tool_wiki_update(slug="concepts/2015", title="2015", content="заметка", client_id="openclaw")
            concept_raw = (wiki / "concepts" / "2015.md").read_text(encoding="utf-8")

        self.assertTrue(explicit["created"])
        self.assert_new_page_frontmatter(explicit_raw, ["id: synthesis.openclaw", "pageType: synthesis", 'title: "OpenClaw"', "status: active", "sourceIds: []", "claims: []"])
        self.assertNotIn("entityType", explicit_raw)
        self.assertNotIn("aliases", explicit_raw)
        self.assert_new_page_frontmatter(bare_raw, ["id: synthesis.decisions", "pageType: synthesis"])
        self.assert_new_page_frontmatter(concept_raw, ["id: concept.2015", "pageType: concept"])
        self.assertTrue(concept["created"])

    def test_create_with_claims_turns_empty_list_into_block_list(self):
        with self.wiki() as wiki:
            self.server.tool_wiki_update(
                slug="syntheses/foo", title="Foo",
                claims=[{"id": "foo-1", "text": "факт", "evidence": [{"path": "memory/2026-11-08.md"}]}], client_id="openclaw",
            )
            raw = (wiki / "syntheses" / "foo.md").read_text(encoding="utf-8")

        lines = frontmatter_lines(raw)
        self.assertIn("claims:", lines)
        self.assertNotIn("claims: []", lines)
        self.assertEqual(lines[lines.index("claims:") + 1][:6], "  - {\"")
        try:
            import yaml  # type: ignore
        except ImportError:
            return
        data = yaml.safe_load("\n".join(lines))
        self.assertEqual(data["id"], "synthesis.foo")
        self.assertEqual(data["pageType"], "synthesis")
        self.assertEqual(data["status"], "active")
        self.assertEqual(data["sourceIds"], [])
        self.assertEqual(data["claims"][0]["id"], "foo-1")
        self.assertEqual(data["claims"][0]["evidence"][0]["path"], "memory/2026-11-08.md")


if __name__ == "__main__":
    unittest.main()
