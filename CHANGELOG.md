# Changelog

## 0.3.0

- `memory_search`: автоматический разбор вопросов, явные режимы `question` и `regex`, единое ранжирование вопросов по корпусам и фрагменты вокруг совпадения. Убрано отсечение после первых трёх строк файла.

- `wiki_update`: блок «Состояние», создание карточек и псевдонимы, сохранение истории и соседних разделов. Запись через временный файл с атомарной заменой; поддерживаются обычные файлы без ссылок. При ошибке синхронизации каталога после замены возвращается `durabilityWarning`.
- Дневники дописываются без перезаписи. Параллельные операции с Git сериализованы, предложения в одну секунду не затирают друг друга.
- Единый разбор вывода ripgrep/grep, сортировка дневников по дате и фильтрация архивных фактов до лимита. Неверный запрос теперь даёт ошибку, а не пустую выдачу.
- Проверка типов аргументов MCP, поддержка `ping`; уведомления без ID не выполняют запись. Сохранились все семь инструментов.
- Переход: перед обновлением остановите старые процессы MCP штатным способом и подключите новые. Изменять форматы дневников и конфигурацию не требуется.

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
