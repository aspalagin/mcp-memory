# MCP Memory Server

Shared Markdown memory for agent systems over the Model Context Protocol.

The server treats plain files as the source of truth:

- `MEMORY.md` for hot memory and durable operating rules.
- `memory/<client>/YYYY-MM-DD.md` for daily notes.
- `wiki/syntheses/` for curated long-term knowledge.
- `wiki/inbox/<client>/` for drafts and review proposals.
- Git commits after writes, when the configured roots are git repositories.

It is designed for OpenClaw, Codex, Claude Code, and external local agents, but
the protocol is just MCP over stdio.

## Features

- MCP tools for search, read, append, list, wiki get/update, proposals, status.
- Namespace-based write ACLs for `openclaw`, `claude`, `codex`, and
  `external:<name>` clients.
- Pinned identity through `MCP_MEMORY_CLIENT_ID`, so clients cannot self-assert a
  more privileged `client_id` in tool arguments.
- Read guardrails for path traversal and sensitive files such as `.env`,
  `*.session`, and `secrets*.json`.
- File locking around writes.
- Optional OpenClaw semantic search and wiki compile integration when the
  `openclaw` CLI is installed.

## Quick Start

```bash
git clone https://github.com/aspalagin/mcp-memory.git
cd mcp-memory

mkdir -p example-vault/memory/memory/{openclaw,claude,codex}
mkdir -p example-vault/wiki/{syntheses,inbox/openclaw,inbox/claude,inbox/codex}
printf '# Hot Memory\n' > example-vault/memory/MEMORY.md

MCP_MEMORY_CLIENT_ID=codex python3 src/server.py
```

Smoke test:

```bash
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}' \
  | MCP_MEMORY_CLIENT_ID=codex python3 src/server.py
```

## Configuration

The default config is `config/server.json`. Use `MCP_MEMORY_CONFIG` to point to a
different file.

Paths in config may be absolute or relative to the config file directory. These
environment variables override config paths:

- `MCP_MEMORY_ROOT`
- `MCP_WIKI_ROOT`
- `MCP_MEMORY_GIT_REPO`

Example:

```bash
MCP_MEMORY_ROOT=/srv/agent-memory \
MCP_WIKI_ROOT=/srv/agent-wiki \
MCP_MEMORY_GIT_REPO=/srv/agent-memory \
MCP_MEMORY_CLIENT_ID=openclaw \
python3 src/server.py
```

## Client Setup

### Claude Code

```json
{
  "mcpServers": {
    "memory": {
      "command": "python3",
      "args": ["/path/to/mcp-memory/src/server.py"],
      "env": {
        "MCP_MEMORY_CLIENT_ID": "claude",
        "MCP_MEMORY_ROOT": "/path/to/memory-root",
        "MCP_WIKI_ROOT": "/path/to/wiki-root"
      }
    }
  }
}
```

### Codex

```json
{
  "mcpServers": {
    "memory": {
      "command": "python3",
      "args": ["/path/to/mcp-memory/src/server.py"],
      "env": {
        "MCP_MEMORY_CLIENT_ID": "codex",
        "MCP_MEMORY_ROOT": "/path/to/memory-root",
        "MCP_WIKI_ROOT": "/path/to/wiki-root"
      }
    }
  }
}
```

## Tools

| Tool | Purpose |
| --- | --- |
| `memory_search` | Search memory/wiki with ripgrep and optional OpenClaw semantic search |
| `memory_get` | Read a safe slice of a memory/wiki file |
| `memory_append` | Append to the client's daily note |
| `memory_list` | List Markdown files |
| `wiki_get` | Read a wiki page by slug |
| `wiki_update` | Append human notes and structured claims to a wiki page |
| `memory_propose_update` | Create a review proposal for master memory |
| `memory_status` | Return namespace and root status |

## Namespace Rules

| Client id | Write scope |
| --- | --- |
| `openclaw` | `memory/openclaw/`, `wiki/inbox/openclaw/`, `wiki/syntheses/` |
| `claude` | `memory/claude/`, `wiki/inbox/claude/` |
| `codex` | `memory/codex/`, `wiki/inbox/codex/` |
| `external:<name>` | `memory/external/<name>/`, `wiki/inbox/external/<name>/` |

`openclaw` is treated as the master curator. Other clients should write drafts
or use `memory_propose_update` for master-memory changes.

## Tests

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest tests/test_openclaw_master_guard.py -v
```

## License

MIT
