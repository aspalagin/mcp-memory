# Changelog

## 0.2.0 - 2026-08-30

Упрощение по фактам использования. Несовместимые изменения:

- `MCP_MEMORY_CLIENT_ID` обязателен (без пина — exit 2); параметр `client_id` убран из всех tools, из запроса отбрасывается.
- Удалены `memory_list`, `memory_search(corpus="master")` и `include_historical`; поиск — только ripgrep по `*.md` (semantic-обёртка над `openclaw memory search` убрана); при `corpus=all` результаты memory и wiki чередуются, `MEMORY.md` и свежие дневники первыми.
- `wiki_update` не запускает `openclaw wiki compile` и коммитит только страницу (параметр `refresh` убран).
- `memory_append` не пишет frontmatter в daily note: `metadata` — в заголовок записи; новый файл начинается с `# YYYY-MM-DD`; пустой `content` отклоняется.
- Конфиг: убраны `allowedClients`, `masterFiles`, `masterDirs`, `masterWrite`, `prefix`; клиент допускается, если есть в `namespaces` (или `external:<name>` при шаблоне `external`); `external.write` — шаблон каталогов, к которым добавляется `<name>`.
- Namespace `openclaw` по умолчанию пишет daily notes в `memory/` (общий дневник) и имеет ACL на всю `wiki/`.
- `memory_status` возвращает identity, write-каталоги, daily-файл и `masterWrite` вместо сканирования каталогов.

Новое:

- Guard `memory_propose_update` от дублей и несуществующих целей: `already_in_wiki`, `duplicate`, `rejected`; `metadata.new_page=true` и `metadata.force=true`; лог `wiki/inbox/<client>/rejected-proposals.jsonl`.
- Примеры: `examples/claude-code.mcp.json` (формат `.mcp.json`) и `examples/codex-config.toml` вместо прежних JSON.
- Тесты: 42.

## 0.1.0 - 2026-07-14

- First public, installable release.
- Added configurable workspace roots and a Python command-line entry point.
- Documented contribution and security reporting paths.
