# Подключение нового MCP-клиента

1. **Identity.** Разовые и внешние клиенты — `external:<name>`: настраивать ничего не нужно, они пишут в `memory/external/<name>/` и `wiki/inbox/external/<name>/`. Постоянному клиенту добавить namespace в `config/server.json` (или в файл, указанный в `MCP_MEMORY_CONFIG`):

   ```json
   "my-agent": {"write": ["memory/my-agent/", "wiki/inbox/my-agent/"]}
   ```

   Первый каталог — daily notes, остальные — разрешённые каталоги wiki.

2. **Запуск.** Клиент стартует сервер как subprocess (stdio) с пином:

   ```bash
   MCP_MEMORY_ROOT=/path/to/your/workspace MCP_MEMORY_CLIENT_ID=external:my-agent mcp-memory
   ```

   Удалённый клиент — тот же stdio поверх SSH (`ssh host env MCP_MEMORY_ROOT=… MCP_MEMORY_CLIENT_ID=external:my-agent mcp-memory`); отдельного сетевого транспорта у сервера нет.

3. **Проверка.** `memory_status` должен вернуть `"client": "external:my-agent"` и `writeDirs` внутри своего namespace.

4. **Права.** Чтение — всё (`memory_search`, `memory_get`, `wiki_get`); запись — только свой namespace (`memory_append`, `wiki_update` в свой inbox); master (`MEMORY.md`, `wiki/syntheses/`) — только через `memory_propose_update`.
