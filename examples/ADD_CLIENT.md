# Подключение нового MCP-клиента

## Шаг 1: Регистрация в server.json

Добавить identity в `/path/to/mcp-memory/config/server.json`:

```json
{
  "allowedClients": ["openclaw", "claude", "codex", "external:*", "ваш-клиент"],
  "namespaces": {
    "ваш-клиент": {
      "write": ["memory/external/ваш-клиент/", "wiki/inbox/external/ваш-клиент/"]
    }
  }
}
```

Если это долгосрочный клиент (не external), добавить его как ключ верхнего уровня:

```json
{
  "namespaces": {
    "my-agent": {
      "write": ["memory/my-agent/", "wiki/inbox/my-agent/"]
    }
  }
}
```

## Шаг 2: Создать namespace-директории

```bash
mkdir -p /path/to/your/workspace/memory/external/ваш-клиент
mkdir -p /path/to/your/wiki/inbox/external/ваш-клиент
```

## Шаг 3: Подключить клиента

### Вариант A: stdio (локально)

```bash
python3 /path/to/mcp-memory/src/server.py
```

Клиент запускает сервер как subprocess и общается через stdin/stdout.

### Вариант B: Unix socket + SSH tunnel (удалённо)

На сервере:
```bash
python3 /path/to/mcp-memory/src/server.py --socket /path/to/mcp-memory/mcp-memory.sock
```

На клиенте — SSH tunnel:
```bash
ssh -L /tmp/mcp-memory.sock:localhost:/path/to/mcp-memory/mcp-memory.sock user@server
```

Или через Tailscale:
```bash
# Tailscale serve на сервере
tailscale serve --bg /path/to/mcp-memory/mcp-memory.sock
```

## Шаг 4: Проверка

```bash
echo '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"memory_status","arguments":{"client_id":"ваш-клиент"}}}' | python3 /path/to/mcp-memory/src/server.py
```

Ожидаемый ответ: `{"status": "ok", "client": "external:ваш-клиент", ...}` или namespace-статистика.

## Права по умолчанию для external

External-клиенты могут:
- Читать всё (через `memory_search`, `memory_get`, `wiki_get`)
- Писать только в свой namespace (`memory/external/<name>/`, `wiki/inbox/external/<name>/`)
- Создавать proposals (`memory_propose_update`)

External-клиенты НЕ могут:
- Писать в `MEMORY.md`
- Писать в `wiki/syntheses/`
- Писать в чужие namespace