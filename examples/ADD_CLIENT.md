# Add a New MCP Memory Client

## 1. Register the identity

Edit `config/server.json` or your custom config:

```json
{
  "allowedClients": ["openclaw", "claude", "codex", "external:*", "my-agent"],
  "namespaces": {
    "my-agent": {
      "write": ["memory/my-agent/", "wiki/inbox/my-agent/"]
    }
  }
}
```

For untrusted or ad-hoc clients, prefer the `external:<name>` convention. The
default config already allows `external:*`.

## 2. Create namespace directories

```bash
mkdir -p /path/to/memory-root/memory/external/my-agent
mkdir -p /path/to/wiki-root/inbox/external/my-agent
```

## 3. Pin the client identity

Run the server with `MCP_MEMORY_CLIENT_ID`. This env value is authoritative and
overrides any `client_id` passed inside tool arguments.

```bash
MCP_MEMORY_CLIENT_ID=external:my-agent \
MCP_MEMORY_ROOT=/path/to/memory-root \
MCP_WIKI_ROOT=/path/to/wiki-root \
python3 /path/to/mcp-memory/src/server.py
```

## 4. Smoke test

```bash
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"memory_status","arguments":{}}}' \
  | MCP_MEMORY_CLIENT_ID=external:my-agent python3 /path/to/mcp-memory/src/server.py
```

## Default external permissions

External clients can:

- Read memory and wiki files through safe tools.
- Write to their own namespace.
- Create proposals for master memory changes.

External clients cannot:

- Write directly to `MEMORY.md`.
- Write directly to `wiki/syntheses/`.
- Write into another client's namespace.
