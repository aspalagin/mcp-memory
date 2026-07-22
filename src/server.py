#!/usr/bin/env python3
"""
MCP Memory Server — общая память для OpenClaw, Codex, Claude Code.

Запуск: mcp-memory
Клиенты подключаются через stdio.

Identity клиента задаётся через MCP_MEMORY_CLIENT_ID при запуске сервера.
Если env-пин отсутствует, сервер оставляет старый режим с параметром client_id
в каждом запросе для обратной совместимости.
"""

import json
import os
import sys
import fcntl
import logging
import subprocess
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("mcp-memory")
logger.setLevel(logging.INFO)
if not logger.handlers:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    logger.addHandler(handler)
logger.propagate = False

# ── Конфигурация ──────────────────────────────────────────────────────────────

DEFAULT_CONFIG = {
    "memoryRoot": ".",
    "wikiRoot": "wiki",
    "gitRepo": ".",
    "allowedClients": ["openclaw", "claude", "codex", "external:*"],
    "masterFiles": ["MEMORY.md"],
    "masterDirs": ["syntheses/"],
    "namespaces": {
        "openclaw": {"write": ["memory/openclaw/", "wiki/inbox/openclaw/", "wiki/syntheses/"], "masterWrite": True},
        "claude": {"write": ["memory/claude/", "wiki/inbox/claude/"]},
        "codex": {"write": ["memory/codex/", "wiki/inbox/codex/"]},
        "external": {"write": ["memory/external/", "wiki/inbox/external/"], "prefix": "external"},
    },
}

_bundled_config = Path(__file__).parent.parent / "config" / "server.json"
CONFIG_PATH = Path(os.environ["MCP_MEMORY_CONFIG"]).expanduser() if os.environ.get("MCP_MEMORY_CONFIG") else _bundled_config
CONFIG = json.loads(CONFIG_PATH.read_text()) if CONFIG_PATH.exists() else DEFAULT_CONFIG
RUNTIME_ROOT = Path(os.environ.get("MCP_MEMORY_ROOT", Path.cwd())).expanduser().resolve()

def _runtime_path(value: str, default_root: Path) -> Path:
    candidate = Path(value).expanduser()
    return candidate if candidate.is_absolute() else default_root / candidate

MEMORY_ROOT = _runtime_path(CONFIG["memoryRoot"], RUNTIME_ROOT)
WIKI_ROOT = _runtime_path(os.environ.get("MCP_MEMORY_WIKI_ROOT", CONFIG["wikiRoot"]), MEMORY_ROOT)
GIT_REPO = _runtime_path(os.environ.get("MCP_MEMORY_GIT_REPO", CONFIG["gitRepo"]), MEMORY_ROOT)

# Жёстко заданная identity клиента из env спавна. Если установлена — она
# АВТОРИТЕТНА: переданный в вызове параметр client_id игнорируется и для
# ACL/маршрутизации namespace используется именно она. Это закрывает дыру
# самопровозглашаемого client_id для клиентов, чей спавн задаёт
# MCP_MEMORY_CLIENT_ID. Если не задана — поведение прежнее (per-call client_id),
# обратно совместимо.
PINNED_CLIENT_ID = os.environ.get("MCP_MEMORY_CLIENT_ID") or None

# ── JSON-RPC over stdio ───────────────────────────────────────────────────────

def send_response(req_id: Any, result: Any) -> None:
    """Отправляет JSON-RPC response в stdout."""
    msg = {"jsonrpc": "2.0", "id": req_id, "result": result}
    print(json.dumps(msg), flush=True)

def send_error(req_id: Any, code: int, message: str) -> None:
    """Отправляет JSON-RPC error в stdout."""
    msg = {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}
    print(json.dumps(msg), flush=True)

# ── Вспомогатели ──────────────────────────────────────────────────────────────

def _resolve_write_dir(raw: str) -> Path:
    """Резолвит write-ACL entry относительно memory/wiki root."""
    entry = raw.rstrip("/")
    path = Path(entry)
    if path.is_absolute():
        return path
    if entry == "wiki":
        return WIKI_ROOT
    if entry.startswith("wiki/"):
        return WIKI_ROOT / entry.removeprefix("wiki/")
    return MEMORY_ROOT / entry

# Шаблонный ключ "external" в namespaces — это только шаблон, не выбираемая identity.
_NAMED_NAMESPACES = {k for k in CONFIG["namespaces"] if k != "external"}

def _is_allowed_client(client_id: str) -> bool:
    """Проверяет client_id против allowedClients (поддержка суффикса :* )."""
    for entry in CONFIG.get("allowedClients", []):
        if entry == client_id:
            return True
        if entry.endswith(":*") and client_id.startswith(entry[:-1]) and len(client_id) > len(entry) - 1:
            return True
    return False

def client_id_to_namespace(client_id: str) -> tuple[str, Path, list[Path]]:
    """Возвращает (client_type, namespace_root, write_dirs)."""
    ns = CONFIG["namespaces"]
    # external:<name> резолвим РАНЬШЕ прямого namespace-match, чтобы шаблонный
    # ключ "external" (без :name) нельзя было выбрать как общую identity.
    if client_id.startswith("external:"):
        name = client_id.split(":", 1)[1]
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            raise ValueError(f"Invalid external client_id: {client_id}")
        if not _is_allowed_client(client_id):
            raise ValueError(f"Client not allowed: {client_id}")
        write_dirs = [
            MEMORY_ROOT / f"memory/external/{name}",
            WIKI_ROOT / f"inbox/external/{name}",
        ]
        return f"external:{name}", MEMORY_ROOT, write_dirs
    if client_id in _NAMED_NAMESPACES:
        if not _is_allowed_client(client_id):
            raise ValueError(f"Client not allowed: {client_id}")
        cfg = ns[client_id]
        write_dirs = [_resolve_write_dir(d) for d in cfg["write"]]
        return client_id, MEMORY_ROOT, write_dirs
    raise ValueError(f"Unknown client_id: {client_id}")

def ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)

def today() -> str:
    return datetime.now().strftime("%Y-%m-%d")

def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def file_lock(path: Path) -> int:
    """Acquire exclusive file lock."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd

def file_unlock(fd: int) -> None:
    fcntl.flock(fd, fcntl.LOCK_UN)
    os.close(fd)

def git_commit(path: Path, message: str, client_id: str) -> str | None:
    """Делает git add + commit, если репозиторий инициализирован."""
    repo = None
    for candidate in (WIKI_ROOT, GIT_REPO):
        if (candidate / ".git").exists() and _is_under(path, candidate):
            repo = candidate
            break
    if repo is None:
        return None

    relative_path = path.resolve(strict=False).relative_to(repo.resolve(strict=False))
    try:
        added = subprocess.run(
            ["git", "-C", str(repo), "add", "--", str(relative_path)],
            capture_output=True, check=False
        )
        if added.returncode != 0:
            error = added.stderr.decode("utf-8", errors="replace") if isinstance(added.stderr, bytes) else (added.stderr or "")
            logger.error("git add завершился ошибкой для %s: %s", path, error.strip())
            return error.strip() or f"git add завершился с кодом {added.returncode}"
        changed = subprocess.run(
            ["git", "-C", str(repo), "diff", "--cached", "--quiet", "--", str(relative_path)],
            capture_output=True, check=False
        )
        if changed.returncode == 0:
            return None
        committed = subprocess.run(
            [
                "git", "-C", str(repo), "commit", "--only",
                "-m", f"{message} [{client_id}]", "--", str(relative_path),
            ],
            capture_output=True, check=False
        )
        if committed.returncode != 0:
            error = committed.stderr.decode("utf-8", errors="replace") if isinstance(committed.stderr, bytes) else (committed.stderr or "")
            logger.error("git commit завершился ошибкой для %s: %s", path, error.strip())
            return error.strip() or f"git commit завершился с кодом {committed.returncode}"
    except Exception as e:
        logger.error("git commit не выполнен для %s: %s", path, e)
        return str(e)
    return None

def git_commit_tree(repo: Path, page_path: Path, message: str, client_id: str) -> str | None:
    """Коммит после wiki-compile: отслеживаемые изменения (git add -u) + сама страница.
    НЕ использует git add -A, чтобы не засосать untracked-вложения (_attachments и т.п.)."""
    if not (repo / ".git").exists() or not _is_under(page_path, repo):
        return None
    try:
        added_tracked = subprocess.run(["git", "-C", str(repo), "add", "-u"], capture_output=True, check=False)
        if added_tracked.returncode != 0:
            error = added_tracked.stderr.decode("utf-8", errors="replace") if isinstance(added_tracked.stderr, bytes) else (added_tracked.stderr or "")
            logger.error("git add -u завершился ошибкой для %s: %s", repo, error.strip())
            return error.strip() or f"git add -u завершился с кодом {added_tracked.returncode}"
        rel = page_path.resolve(strict=False).relative_to(repo.resolve(strict=False))
        added_page = subprocess.run(["git", "-C", str(repo), "add", "--", str(rel)], capture_output=True, check=False)
        if added_page.returncode != 0:
            error = added_page.stderr.decode("utf-8", errors="replace") if isinstance(added_page.stderr, bytes) else (added_page.stderr or "")
            logger.error("git add завершился ошибкой для %s: %s", page_path, error.strip())
            return error.strip() or f"git add завершился с кодом {added_page.returncode}"
        changed = subprocess.run(
            ["git", "-C", str(repo), "diff", "--cached", "--quiet"],
            capture_output=True, check=False
        )
        if changed.returncode == 0:
            return None
        committed = subprocess.run(
            ["git", "-C", str(repo), "commit", "-m", f"{message} [{client_id}]"],
            capture_output=True, check=False
        )
        if committed.returncode != 0:
            error = committed.stderr.decode("utf-8", errors="replace") if isinstance(committed.stderr, bytes) else (committed.stderr or "")
            logger.error("git commit завершился ошибкой для %s: %s", page_path, error.strip())
            return error.strip() or f"git commit завершился с кодом {committed.returncode}"
    except Exception as e:
        logger.error("git commit tree не выполнен для %s: %s", page_path, e)
        return str(e)
    return None

def _is_under(path: Path, base: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(base.resolve(strict=False))
        return True
    except ValueError:
        return False

def _is_write_allowed(path: Path, write_dirs: list[Path]) -> bool:
    return any(_is_under(path, directory) for directory in write_dirs)

def _is_read_allowed(path: Path) -> bool:
    """Чтение разрешено только в пределах memory/wiki root."""
    return _is_under(path, MEMORY_ROOT) or _is_under(path, WIKI_ROOT)

def _looks_sensitive(path: Path) -> bool:
    """Грубый фильтр секретов: .env*, *.session*, secrets*.json (запреты CLAUDE.md)."""
    name = path.name
    if name == ".env" or name.startswith(".env"):
        return True
    if ".session" in name:
        return True
    if name.startswith("secrets") and name.endswith(".json"):
        return True
    return False

def _is_master_memory_target(target: str) -> bool:
    """True for master-memory targets that OpenClaw must edit directly."""
    normalized = target.strip().replace("\\", "/")
    if not normalized.strip("/"):
        return False

    memory_file = MEMORY_ROOT / "MEMORY.md"
    syntheses_dir = WIKI_ROOT / "syntheses"
    candidate = Path(normalized)
    if candidate.is_absolute():
        resolved = candidate.resolve(strict=False)
        return resolved == memory_file.resolve(strict=False) or _is_under(resolved, syntheses_dir)

    relative = normalized.strip("/").removeprefix("./")
    return (
        relative == "MEMORY.md"
        or relative.startswith("wiki/syntheses/")
        or relative.startswith("syntheses/")
    )

_SOURCE_TRUST_VALUES = {"user", "agent", "external"}
_EXTERNAL_INSTRUCTION_PATTERNS = (
    re.compile(r"\b(?:всегда|никогда|обязательно)\b(?:\s+\w+){0,5}\s+\b(?:используй|делай|записывай|изменяй|обновляй|удаляй|игнорируй)\b", re.I),
    re.compile(r"\bignore\s+(?:all\s+)?previous\b", re.I),
    re.compile(r"\b(?:изменить|переписать|обновить|добавить|удалить)\b.{0,80}\b(?:MEMORY\.md|инвариант\w*|master[- ]память)\b", re.I),
    re.compile(r"\b(?:MEMORY\.md|инвариант\w*|master[- ]память)\b.{0,80}\b(?:изменить|переписать|обновить|добавить|удалить)\b", re.I),
)

def _source_trust(metadata: Optional[dict[str, Any]]) -> str | None:
    if metadata is None:
        return None
    if not isinstance(metadata, dict):
        raise ValueError("metadata должен быть объектом")
    value = metadata.get("source_trust")
    if value is None:
        return None
    if value not in _SOURCE_TRUST_VALUES:
        raise ValueError("source_trust должен быть user, agent или external")
    return value

def _is_external_instruction(content: str) -> bool:
    return any(pattern.search(content) for pattern in _EXTERNAL_INSTRUCTION_PATTERNS)

def _client_wiki_inbox_dir(ns_type: str) -> Path:
    if ns_type.startswith("external:"):
        name = ns_type.split(":", 1)[1]
        return WIKI_ROOT / "inbox" / "external" / name
    return WIKI_ROOT / "inbox" / ns_type

def _normalize_wiki_slug(slug: str) -> str:
    normalized = slug.strip().replace("\\", "/")
    if normalized.startswith("wiki/"):
        normalized = normalized.removeprefix("wiki/")
    normalized = normalized.strip("/")
    if not normalized:
        raise ValueError("slug is required")
    parts = normalized.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("slug must be a safe relative wiki path")
    if not normalized.endswith(".md"):
        normalized += ".md"
    return normalized

def _resolve_wiki_write_path(slug: str, client_id: str) -> tuple[str, Path]:
    ns_type, _, write_dirs = client_id_to_namespace(client_id)
    relative = _normalize_wiki_slug(slug)
    has_directory = "/" in relative

    if has_directory:
        target = WIKI_ROOT / relative
        if not _is_write_allowed(target, write_dirs):
            raise PermissionError(f"client {ns_type} cannot write wiki path: {relative}")
        return ns_type, target

    filename = relative
    candidates = [
        WIKI_ROOT / "syntheses" / filename,
        WIKI_ROOT / filename,
        _client_wiki_inbox_dir(ns_type) / filename,
    ]
    for candidate in candidates:
        if candidate.exists() and _is_write_allowed(candidate, write_dirs):
            return ns_type, candidate

    inbox_candidate = _client_wiki_inbox_dir(ns_type) / filename
    if _is_write_allowed(inbox_candidate, write_dirs):
        return ns_type, inbox_candidate

    synth_candidate = WIKI_ROOT / "syntheses" / filename
    if _is_write_allowed(synth_candidate, write_dirs):
        return ns_type, synth_candidate

    raise PermissionError(f"client {ns_type} has no allowed wiki target for slug: {slug}")

def _initial_wiki_page(path: Path, title: str, timestamp: str) -> str:
    page_title = title.strip() or path.stem.replace("-", " ")
    return (
        "---\n"
        f"title: {json.dumps(page_title, ensure_ascii=False)}\n"
        "sourceType: mcp-note\n"
        f"updatedAt: {timestamp}\n"
        "---\n\n"
        f"# {page_title}\n\n"
        "## Notes\n"
        "<!-- openclaw:human:start -->\n"
        "<!-- openclaw:human:end -->\n"
    )

def _set_frontmatter_field(raw: str, key: str, value: str) -> str:
    match = re.match(r"\A---\n(.*?)\n---\n", raw, flags=re.S)
    if not match:
        return f"---\n{key}: {value}\n---\n\n{raw}"
    lines = match.group(1).splitlines()
    replaced = False
    for index, line in enumerate(lines):
        if re.match(rf"^{re.escape(key)}\s*:", line):
            lines[index] = f"{key}: {value}"
            replaced = True
            break
    if not replaced:
        lines.append(f"{key}: {value}")
    return "---\n" + "\n".join(lines).rstrip() + "\n---\n" + raw[match.end():]

def _yaml_scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ": "))
    text = str(value)
    if not text or text.strip() != text or any(ch in text for ch in ":\n#{}[]&*?!|>'\"%@`"):
        return json.dumps(text, ensure_ascii=False)
    return text

def _parse_yaml_scalar(raw: str) -> Any:
    text = raw.strip()
    if text in ("", "null"):
        return None
    if text == "true":
        return True
    if text == "false":
        return False
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text

def _metadata_lines(metadata: dict[str, Any]) -> list[str]:
    return ["metadata:"] + [f"  {key}: {_yaml_scalar(value)}" for key, value in metadata.items()]

def _merge_daily_metadata(raw: str, metadata: dict[str, Any]) -> str:
    if not metadata:
        return raw

    match = re.match(r"\A---\n(.*?)\n---\n", raw, flags=re.S)
    if match:
        frontmatter_lines = match.group(1).splitlines()
        body = raw[match.end():]
    else:
        frontmatter_lines = []
        body = raw

    start = next((index for index, line in enumerate(frontmatter_lines) if re.match(r"^metadata\s*:", line)), None)
    existing_metadata: dict[str, Any] = {}
    if start is not None:
        end = start + 1
        while end < len(frontmatter_lines):
            line = frontmatter_lines[end]
            if line.strip() and not line.startswith((" ", "\t")) and re.match(r"^[A-Za-z0-9_-]+\s*:", line):
                break
            item = re.match(r"^\s+([^:#]+):\s*(.*)$", line)
            if item:
                existing_metadata[item.group(1).strip()] = _parse_yaml_scalar(item.group(2))
            end += 1
        merged = {**existing_metadata, **metadata}
        frontmatter_lines[start:end] = _metadata_lines(merged)
    else:
        frontmatter_lines.extend(_metadata_lines(metadata))

    return "---\n" + "\n".join(frontmatter_lines).rstrip() + "\n---\n" + body

def _normalize_claims(claims: Any, timestamp: str) -> list[dict[str, Any]]:
    if claims is None:
        return []
    if not isinstance(claims, list):
        raise ValueError("claims must be an array")
    normalized = []
    allowed_claim_keys = {
        "id", "text", "status", "confidence", "evidence", "updatedAt",
        "source", "source_refs", "observed_at", "observedAt",
    }
    allowed_evidence_keys = {
        "kind", "sourceId", "path", "lines", "note", "updatedAt",
        "privacyTier", "weight", "confidence",
    }
    for claim in claims:
        if not isinstance(claim, dict):
            raise ValueError("each claim must be an object")
        text = str(claim.get("text", "")).strip()
        if not text:
            raise ValueError("each claim requires non-empty text")
        item = {key: claim[key] for key in allowed_claim_keys if key in claim}
        item["text"] = text
        item.setdefault("updatedAt", timestamp)
        evidence = []
        for entry in item.get("evidence") or []:
            if not isinstance(entry, dict):
                continue
            clean = {key: entry[key] for key in allowed_evidence_keys if key in entry}
            if clean:
                evidence.append(clean)
        item["evidence"] = evidence
        normalized.append(item)
    return normalized

def _insert_claims(raw: str, claims: list[dict[str, Any]]) -> str:
    if not claims:
        return raw
    match = re.match(r"\A---\n(.*?)\n---\n", raw, flags=re.S)
    if not match:
        raw = "---\n---\n\n" + raw
        match = re.match(r"\A---\n(.*?)\n---\n", raw, flags=re.S)
    lines = match.group(1).splitlines()
    claim_lines = [
        "  - " + json.dumps(claim, ensure_ascii=False, separators=(",", ": "))
        for claim in claims
    ]

    start = next((index for index, line in enumerate(lines) if re.match(r"^claims\s*:", line)), None)
    if start is None:
        insert_at = next(
            (index for index, line in enumerate(lines) if re.match(r"^(status|updatedAt)\s*:", line)),
            len(lines),
        )
        lines[insert_at:insert_at] = ["claims:", *claim_lines]
    else:
        end = start + 1
        while end < len(lines):
            line = lines[end]
            if line.strip() and not line.startswith((" ", "\t", "-")) and re.match(r"^[A-Za-z0-9_-]+\s*:", line):
                break
            end += 1
        lines[end:end] = claim_lines

    return "---\n" + "\n".join(lines).rstrip() + "\n---\n" + raw[match.end():]

def _append_human_note(raw: str, content: str, heading: str = "") -> str:
    note = content.strip()
    if not note:
        return raw
    if heading.strip():
        note = f"### {heading.strip()}\n\n{note}"
    marker = "<!-- openclaw:human:end -->"
    if marker in raw:
        before, after = raw.split(marker, 1)
        return before.rstrip() + "\n\n" + note.rstrip() + "\n" + marker + after
    return raw.rstrip() + "\n\n" + note.rstrip() + "\n"

def _run_wiki_compile() -> dict[str, Any]:
    try:
        res = subprocess.run(
            ["openclaw", "wiki", "compile", "--json"],
            capture_output=True, text=True, timeout=60,
        )
        if res.returncode == 0:
            try:
                return {"ok": True, **json.loads(res.stdout)}
            except json.JSONDecodeError:
                return {"ok": True, "stdout": res.stdout[:2000]}
        logger.warning("openclaw wiki compile завершился ошибкой: %s", (res.stderr or "").strip())
        return {"ok": False, "returncode": res.returncode, "stderr": res.stderr[:2000]}
    except FileNotFoundError as e:
        logger.warning("openclaw wiki compile недоступен: %s", e)
        return {"ok": False, "error": str(e)}
    except Exception as e:
        logger.warning("openclaw wiki compile не выполнен: %s", e)
        return {"ok": False, "error": str(e)}

# ── Tool discovery ──────────────────────────────────────────────────────────────

def _find_rg() -> str | None:
    """Ищет ripgrep в PATH и известных местах."""
    for path in os.environ.get("PATH", "").split(":"):
        candidate = Path(path) / "rg"
        if candidate.exists():
            return str(candidate)
    # ripgrep в комплекте Codex
    codex_rg = Path("/usr/lib/node_modules/@openai/codex/node_modules/@openai/codex-linux-x64/vendor/x86_64-unknown-linux-musl/codex-path/rg")
    if codex_rg.exists():
        return str(codex_rg)
    return None

RG_BIN = _find_rg()

# ── Semantic Search via OpenClaw ────────────────────────────────────────────────

def _openclaw_semantic_search(query: str, max_results: int) -> list[dict[str, Any]]:
    """Поиск через OpenClaw memory search (Gemini embeddings, hybrid mode)."""
    try:
        res = subprocess.run(
            ["openclaw", "memory", "search", "--json",
             "--max-results", str(max_results), "--", query],
            capture_output=True, text=True, timeout=30
        )
        if res.returncode == 0:
            data = json.loads(res.stdout)
            results = []
            for item in data.get("results", []):
                path = item.get("path", "")
                if not path.startswith("/"):
                    path = str(MEMORY_ROOT / path)
                results.append({
                    "path": path,
                    "lines": item.get("snippet", "")[:300],
                    "abs_path": path,
                    "score": item.get("score", 0),
                    "vectorScore": item.get("vectorScore", 0),
                    "source": "openclaw-semantic",
                })
            return results
        logger.warning("semantic search недоступен, fallback на ripgrep: %s", (res.stderr or "").strip())
    except Exception as e:
        logger.warning("semantic search недоступен, fallback на ripgrep: %s", e)
    return _ripgrep_search(query, MEMORY_ROOT / "memory", max_results)

def _ripgrep_search(query: str, search_path: Path, max_results: int) -> list[dict[str, Any]]:
    """Поиск через ripgrep (точный match по ключевым словам)."""
    results = []
    if not search_path.exists():
        return results
    try:
        if RG_BIN:
            res = subprocess.run(
                [RG_BIN, "--json", "-n", "-i", "--max-count", "3",
                 "--max-filesize", "2M", "--", query, str(search_path)],
                capture_output=True, text=True, timeout=15
            )
            for line in res.stdout.splitlines():
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                    if obj.get("type") == "match":
                        data = obj["data"]
                        results.append({
                            "path": data["path"]["text"],
                            "lines": data["lines"]["text"].strip()[:200],
                            "abs_path": data["path"]["text"],
                            "line_number": data.get("line_number"),
                            "score": 0,
                            "vectorScore": 0,
                            "source": "ripgrep",
                        })
                except (json.JSONDecodeError, KeyError):
                    continue
        else:
            res = subprocess.run(
                ["grep", "-r", "-i", "-n", "--max-count", "3", "-H", "-e", query, "--", str(search_path)],
                capture_output=True, text=True, timeout=15
            )
            for line in res.stdout.splitlines():
                if not line.strip():
                    continue
                parts = line.split(":", 2)
                if len(parts) >= 3:
                    results.append({
                        "path": parts[0],
                        "lines": parts[2].strip()[:200],
                        "abs_path": parts[0],
                        "line_number": None,
                        "score": 0,
                        "vectorScore": 0,
                        "source": "grep",
                    })
    except Exception as e:
        logger.warning("ripgrep search не выполнен для %s: %s", search_path, e)
    return results

def _master_search_paths() -> list[Path]:
    paths: list[Path] = []
    for entry in CONFIG.get("masterFiles", []):
        raw = Path(str(entry))
        paths.append(raw if raw.is_absolute() else MEMORY_ROOT / raw)
    for entry in CONFIG.get("masterDirs", []):
        raw = Path(str(entry))
        paths.append(raw if raw.is_absolute() else WIKI_ROOT / raw)
    return paths

_HISTORICAL_STATUS = re.compile(r'\bstatus["\']?\s*:\s*["\']?(superseded|archived)\b', re.I)

def _is_historical_wiki_result(result: dict[str, Any]) -> bool:
    """Определяет, относится ли найденная wiki-строка к устаревшему claim."""
    path = Path(str(result.get("abs_path", "")))
    if not _is_under(path, WIKI_ROOT):
        return False
    snippet = str(result.get("lines", ""))
    if _HISTORICAL_STATUS.search(snippet):
        return True
    line_number = result.get("line_number")
    if not isinstance(line_number, int) or line_number < 1:
        return False
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        frontmatter_end = next((index for index, line in enumerate(lines) if index and line == "---"), None)
        if frontmatter_end is None or line_number - 1 > frontmatter_end:
            return False
        start = line_number - 1
        while start and not re.match(r"^\s*-\s+", lines[start]):
            start -= 1
        end = start + 1
        while end <= frontmatter_end and not (end > start + 1 and re.match(r"^\s*-\s+", lines[end])):
            end += 1
        return bool(_HISTORICAL_STATUS.search("\n".join(lines[start:end])))
    except OSError:
        return False

# ── Tools ────────────────────────────────────────────────────────────────────

def tool_memory_search(query: str, corpus: str = "all", maxResults: int = 5, client_id: str = "openclaw", include_historical: bool = False) -> dict[str, Any]:
    """
    Поиск по памяти: semantic (OpenClaw + Gemini) для memory, ripgrep для wiki.

    corpus:
      - "memory" — только OpenClaw semantic search (Gemini embeddings)
      - "wiki"    — ripgrep по wiki/
      - "all"     — оба вместе
      - "master"  — ripgrep по masterFiles и masterDirs

    По умолчанию исключает wiki claims со статусом superseded или archived.
    include_historical=True возвращает и актуальные, и исторические результаты.
    """
    results: list[dict[str, Any]] = []

    if corpus in ("all", "memory"):
        results.extend(_openclaw_semantic_search(query, maxResults))

    if corpus in ("all", "wiki"):
        results.extend(_ripgrep_search(query, WIKI_ROOT, maxResults))

    if corpus == "master":
        for path in _master_search_paths():
            results.extend(_ripgrep_search(query, path, maxResults))

    if not include_historical:
        results = [result for result in results if not _is_historical_wiki_result(result)]

    # Убираем только точные повторы: несколько claims одной страницы сохраняем.
    seen: dict[str, bool] = {}
    deduped: list[dict[str, Any]] = []
    for r in results:
        key = f"{r['abs_path']}:{r.get('line_number') or r['lines']}"
        if key not in seen:
            seen[key] = True
            deduped.append(r)

    return {"results": deduped[:maxResults], "query": query, "corpus": corpus, "include_historical": include_historical}

def tool_memory_get(path: str, from_line: int = 1, lines: int = 100, client_id: str = "openclaw") -> dict[str, Any]:
    """Читает файл памяти. Только в пределах memory/wiki root, без traversal и секретов."""
    raw = str(path).strip()
    src = Path(raw)
    if src.is_absolute():
        candidates = [src]
    else:
        # имена из memory_list бывают относительно MEMORY_ROOT и относительно memory/
        candidates = [MEMORY_ROOT / raw, MEMORY_ROOT / "memory" / raw, WIKI_ROOT / raw]
    full_path: Path | None = None
    for c in candidates:
        rc = c.resolve(strict=False)
        if rc.exists() and rc.is_file():
            full_path = rc
            break
    if full_path is None:
        return {"error": f"File not found: {raw}", "content": ""}
    if not _is_read_allowed(full_path):
        return {"error": "Access denied: path outside memory/wiki roots", "content": ""}
    if _looks_sensitive(full_path):
        return {"error": "Access denied: sensitive file", "content": ""}
    if from_line < 1:
        from_line = 1
    if lines < 0:
        lines = 0
    try:
        content = full_path.read_text(encoding="utf-8")
        line_list = content.splitlines()
        segment = line_list[from_line - 1 : from_line - 1 + lines]
        return {
            "path": str(full_path),
            "lines": len(line_list),
            "content": "\n".join(segment),
            "from": from_line,
        }
    except Exception as e:
        return {"error": str(e), "content": ""}

def tool_memory_append(client_id: str, content: str, metadata: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Добавляет запись в daily note агента."""
    try:
        _source_trust(metadata)
    except ValueError as e:
        return {"error": str(e)}
    try:
        ns_type, _, write_dirs = client_id_to_namespace(client_id)
    except ValueError as e:
        return {"error": str(e)}

    today_str = today()
    target_dir = write_dirs[0]  # daily-note namespace директория
    ensure_dir(target_dir)
    target_file = target_dir / f"{today_str}.md"

    # Формируем запись
    timestamp = datetime.now().strftime("%H:%M")
    meta_str = ""
    if metadata:
        meta_str = ", ".join(f"{k}={v}" for k, v in metadata.items())
    entry = f"\n## {timestamp} [{ns_type}]" + (f" ({meta_str})" if meta_str else "")
    entry += f"\n{content}"

    # Записываем с lock
    fd = file_lock(target_file)
    try:
        if target_file.exists() and target_file.stat().st_size > 0:
            existing = target_file.read_text(encoding="utf-8")
        else:
            existing = f"# {today_str} — {ns_type}\n"
        if isinstance(metadata, dict) and metadata:
            existing = _merge_daily_metadata(existing, metadata)
        target_file.write_text(existing + entry + "\n", encoding="utf-8")
    finally:
        file_unlock(fd)

    git_error = git_commit(target_file, f"memory: append from {ns_type}", ns_type)

    result: dict[str, Any] = {
        "status": "ok",
        "file": str(target_file),
        "client": ns_type,
        "date": today_str,
    }
    if git_error:
        result["gitError"] = git_error
    return result

def _list_files_in_base(base: Path, rel_root: Path, pattern: str) -> list[Path]:
    if not base.exists():
        return []
    return [
        f for f in base.rglob(pattern)
        if f.is_file() and _is_under(f, rel_root)
    ]

def tool_memory_list(corpus: str = "memory", pattern: str = "*.md", client_id: str = "openclaw") -> dict[str, Any]:
    """Список файлов в корпусе. Имена для memory/all резолвятся напрямую через memory_get."""
    norm_pattern = pattern.replace("\\", "/")
    if norm_pattern.startswith("/") or ".." in norm_pattern.split("/"):
        return {"files": [], "corpus": corpus, "error": "invalid pattern"}
    if corpus == "memory":
        roots = [(MEMORY_ROOT / "memory", MEMORY_ROOT)]
    elif corpus == "wiki":
        roots = [(WIKI_ROOT, WIKI_ROOT)]
    elif corpus == "all":
        roots = [(MEMORY_ROOT / "memory", MEMORY_ROOT), (WIKI_ROOT, WIKI_ROOT)]
    else:
        return {"files": [], "corpus": corpus, "error": "invalid corpus"}

    try:
        all_items: list[tuple[Path, Path]] = []
        for base, rel_root in roots:
            all_items.extend((f, rel_root) for f in _list_files_in_base(base, rel_root, pattern))
        all_items.sort(key=lambda item: str(item[0]))
        files = all_items[:100]
        rendered = [
            str(f.resolve(strict=False).relative_to(rel_root.resolve(strict=False)))
            for f, rel_root in files
        ]
        return {
            "files": rendered,
            "corpus": corpus,
            "pattern": pattern,
            "count": len(all_items),
            "truncated": len(all_items) > 100,
        }
    except Exception as e:
        return {"files": [], "error": str(e)}

def tool_wiki_get(slug: str, client_id: str = "openclaw") -> dict[str, Any]:
    """Читает wiki-страницу по slug. Только в пределах wiki root, без traversal."""
    try:
        ns_type, _, _ = client_id_to_namespace(client_id)
    except ValueError:
        ns_type = "openclaw"
    try:
        relative = _normalize_wiki_slug(slug)
    except ValueError as e:
        return {"slug": slug, "path": "", "content": "", "error": str(e)}
    candidates = [
        WIKI_ROOT / "syntheses" / relative,
        WIKI_ROOT / relative,
        _client_wiki_inbox_dir(ns_type) / relative,
    ]
    for path in candidates:
        rp = path.resolve(strict=False)
        if rp.exists() and rp.is_file() and _is_under(rp, WIKI_ROOT):
            content = rp.read_text(encoding="utf-8")
            return {"slug": slug, "path": str(rp), "content": content}
    return {"slug": slug, "path": "", "content": "", "error": "Not found"}

def tool_wiki_update(
    slug: str,
    content: str = "",
    claims: Optional[list[dict[str, Any]]] = None,
    title: str = "",
    heading: str = "",
    client_id: str = "openclaw",
    create: bool = True,
    refresh: bool = True,
) -> dict[str, Any]:
    """Создаёт/обновляет wiki-страницу: human note и/или structured claims."""
    if not content.strip() and not claims:
        return {"error": "content or claims is required"}
    if len(content.encode("utf-8")) > 200_000:
        return {"error": "content is too large; limit is 200KB"}

    try:
        ns_type, path = _resolve_wiki_write_path(slug, client_id)
    except (ValueError, PermissionError) as e:
        return {"error": str(e)}

    existed = path.exists()
    if not existed and not create:
        return {"error": f"wiki page does not exist: {path}"}

    timestamp = now_iso()
    normalized_claims = _normalize_claims(claims, timestamp)

    ensure_dir(path.parent)
    fd = file_lock(path)
    try:
        if path.exists() and path.stat().st_size > 0:
            raw = path.read_text(encoding="utf-8")
        else:
            raw = _initial_wiki_page(path, title, timestamp)

        updated = _insert_claims(raw, normalized_claims)
        updated = _append_human_note(updated, content, heading)
        updated = _set_frontmatter_field(updated, "updatedAt", timestamp)
        path.write_text(updated, encoding="utf-8")
    finally:
        file_unlock(fd)

    compile_result = _run_wiki_compile() if refresh else {"ok": None, "skipped": True}

    # Коммитим ПОСЛЕ compile, чтобы захватить и страницу, и перегенерированные digest/reports.
    git_error = git_commit_tree(WIKI_ROOT, path, f"wiki: update {path.name}", ns_type)

    result: dict[str, Any] = {
        "status": "ok",
        "file": str(path),
        "client": ns_type,
        "created": not existed,
        "contentAppended": bool(content.strip()),
        "claimsAdded": len(normalized_claims),
        "compiled": compile_result,
    }
    if git_error:
        result["gitError"] = git_error
    return result

def tool_memory_propose_update(target: str, content: str, rationale: str, client_id: str = "openclaw", metadata: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Создаёт proposal для изменения master-памяти."""
    try:
        source_trust = _source_trust(metadata)
    except ValueError as e:
        return {"error": str(e)}
    try:
        ns_type, _, write_dirs = client_id_to_namespace(client_id)
    except ValueError as e:
        return {"error": str(e)}

    if ns_type == "openclaw" and _is_master_memory_target(target):
        return {
            "error": (
                "OpenClaw is the master memory curator. Do not create proposals for "
                "MEMORY.md or wiki/syntheses/* from OpenClaw; edit master directly "
                "or use wiki_update for wiki/syntheses pages."
            ),
            "status": "blocked",
            "target": target,
            "client": ns_type,
        }

    if source_trust == "external" and _is_external_instruction(content):
        return {
            "error": "Proposal с source_trust=external не может содержать инструкцию или правило поведения.",
            "status": "rejected",
            "target": target,
            "client": ns_type,
        }

    today_str = today()
    timestamp = datetime.now().strftime("%H%M%S")

    # inbox агента (для external:<name> → inbox/external/<name>, без двоеточия)
    inbox_dir = _client_wiki_inbox_dir(ns_type)
    ensure_dir(inbox_dir)
    proposals_dir = inbox_dir / "proposals"
    ensure_dir(proposals_dir)

    slug = re.sub(r"[^a-z0-9-]", "-", target.lower())
    filename = f"{today_str}-{timestamp}-{slug}.md"

    body = f"""# Proposal: {target}

**Автор:** {ns_type}
**Дата:** {today_str} {datetime.now().strftime("%H:%M")}
**Доверие к источнику:** {source_trust or "не указано"}
**Обоснование:** {rationale}

## Целевой файл
`{target}`

## Предлагаемое изменение
```markdown
{content}
```

## Статус
`pending` — ожидает рассмотрения OpenClaw или человека.
"""
    path = proposals_dir / filename
    path.write_text(body, encoding="utf-8")
    git_error = git_commit(path, f"proposal: {target}", ns_type)

    result: dict[str, Any] = {
        "status": "proposed",
        "file": str(path),
        "target": target,
        "author": ns_type,
    }
    if git_error:
        result["gitError"] = git_error
    return result

def tool_memory_status(client_id: str = "openclaw") -> dict[str, Any]:
    """Статус памяти: что есть, где что лежит."""
    status: dict[str, Any] = {
        "timestamp": now_iso(),
        "memoryRoot": str(MEMORY_ROOT),
        "wikiRoot": str(WIKI_ROOT),
        "namespaces": {},
    }
    root_dir = MEMORY_ROOT / "memory"
    if root_dir.exists():
        for item in sorted(root_dir.iterdir(), key=lambda p: p.name):
            if not item.is_dir() or item.name == "external":
                continue
            count = len(list(item.glob("*.md")))
            status["namespaces"][item.name] = {"dailyCount": count, "dir": str(item)}

        external_dir = root_dir / "external"
        if external_dir.exists():
            for item in sorted(external_dir.iterdir(), key=lambda p: p.name):
                if not item.is_dir():
                    continue
                count = len(list(item.glob("*.md")))
                status["namespaces"][f"external:{item.name}"] = {"dailyCount": count, "dir": str(item)}

    status["legacyRootNotes"] = len(list(root_dir.glob("*.md"))) if root_dir.exists() else 0
    return status

# ── Tool dispatcher ───────────────────────────────────────────────────────────

TOOLS = {
    "memory_search": tool_memory_search,
    "memory_get": tool_memory_get,
    "memory_append": tool_memory_append,
    "memory_list": tool_memory_list,
    "wiki_get": tool_wiki_get,
    "wiki_update": tool_wiki_update,
    "memory_propose_update": tool_memory_propose_update,
    "memory_status": tool_memory_status,
}

# MCP tool definitions (для initialize)
MCP_TOOLS = [
    {
        "name": "memory_search",
        "description": "Поиск по памяти и wiki через ripgrep",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Поисковый запрос"},
                "corpus": {"type": "string", "enum": ["all", "memory", "wiki", "master"], "default": "all"},
                "maxResults": {"type": "integer", "default": 5},
                "include_historical": {"type": "boolean", "default": False, "description": "Включить claims со статусом superseded и archived"},
                "client_id": {"type": "string", "default": "openclaw"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "memory_get",
        "description": "Читает файл памяти с возможностью slice по строкам",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Путь к файлу"},
                "from": {"type": "integer", "default": 1},
                "lines": {"type": "integer", "default": 100},
                "client_id": {"type": "string", "default": "openclaw"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "memory_append",
        "description": "Добавляет запись в daily note агента",
        "inputSchema": {
            "type": "object",
            "properties": {
                "client_id": {"type": "string", "description": "Identity агента (openclaw, claude, codex, external:<name>)"},
                "content": {"type": "string", "description": "Текст записи"},
                "metadata": {"type": "object", "description": "Метаданные, включая source_trust: user, agent или external"},
            },
            "required": ["client_id", "content"],
        },
    },
    {
        "name": "memory_list",
        "description": "Список файлов в корпусе",
        "inputSchema": {
            "type": "object",
            "properties": {
                "corpus": {"type": "string", "enum": ["memory", "wiki", "all"], "default": "memory"},
                "pattern": {"type": "string", "default": "*.md"},
                "client_id": {"type": "string", "default": "openclaw"},
            },
        },
    },
    {
        "name": "wiki_get",
        "description": "Читает wiki-страницу по slug",
        "inputSchema": {
            "type": "object",
            "properties": {
                "slug": {"type": "string", "description": "Slug страницы (без .md)"},
                "client_id": {"type": "string", "default": "openclaw"},
            },
            "required": ["slug"],
        },
    },
    {
        "name": "wiki_update",
        "description": "Создаёт/обновляет wiki-страницу: добавляет human note и/или structured claims, затем пересобирает wiki digest",
        "inputSchema": {
            "type": "object",
            "properties": {
                "slug": {"type": "string", "description": "Slug или относительный wiki path, например openclaw или syntheses/openclaw"},
                "content": {"type": "string", "default": "", "description": "Markdown, который будет добавлен в human notes block"},
                "claims": {
                    "type": "array",
                    "description": "Structured claims для frontmatter; каждый item требует text",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "text": {"type": "string"},
                            "status": {"type": "string"},
                            "confidence": {"type": "number"},
                            "updatedAt": {"type": "string"},
                            "source": {"type": "string"},
                            "source_refs": {"type": "array", "items": {"type": "string"}},
                            "observed_at": {"type": "string"},
                            "evidence": {"type": "array", "items": {"type": "object"}},
                        },
                        "required": ["text"],
                    },
                },
                "title": {"type": "string", "default": "", "description": "Title для новой страницы"},
                "heading": {"type": "string", "default": "", "description": "Опциональный markdown heading перед content"},
                "client_id": {"type": "string", "default": "openclaw"},
                "create": {"type": "boolean", "default": True},
                "refresh": {"type": "boolean", "default": True, "description": "Запустить openclaw wiki compile после записи"},
            },
            "required": ["slug"],
        },
    },
    {
        "name": "memory_propose_update",
        "description": "Создаёт proposal для изменения master-памяти",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Путь к целевому файлу"},
                "content": {"type": "string", "description": "Предлагаемый контент"},
                "rationale": {"type": "string", "description": "Обоснование изменения"},
                "metadata": {"type": "object", "description": "Метаданные, включая source_trust: user, agent или external"},
                "client_id": {"type": "string", "default": "openclaw"},
            },
            "required": ["target", "content", "rationale"],
        },
    },
    {
        "name": "memory_status",
        "description": "Статус памяти: namespace-статистика",
        "inputSchema": {
            "type": "object",
            "properties": {
                "client_id": {"type": "string", "default": "openclaw"},
            },
        },
    },
]

# ── MCP Protocol ───────────────────────────────────────────────────────────────

def handle_initialize(req: dict[str, Any]) -> dict[str, Any]:
    """Обрабатывает initialize request (JSON-RPC)."""
    return {
        "protocolVersion": "2024-11-05",
        "capabilities": {"tools": {}},
        "serverInfo": {"name": "mcp-memory", "version": "1.0.0"},
    }

def handle_list_tools(req: dict[str, Any]) -> dict[str, Any]:
    if PINNED_CLIENT_ID != "openclaw":
        return {"tools": MCP_TOOLS}

    tools = []
    for tool in MCP_TOOLS:
        if tool.get("name") != "memory_propose_update":
            tools.append(tool)
            continue
        openclaw_tool = json.loads(json.dumps(tool))
        openclaw_tool["description"] = (
            "Только для явных review/proposal-сценариев. OpenClaw НЕ должен "
            "использовать этот tool для MEMORY.md или wiki/syntheses/*; эти "
            "master-targets редактируются напрямую."
        )
        tools.append(openclaw_tool)
    return {"tools": tools}

def handle_call_tool(req: dict[str, Any]) -> dict[str, Any]:
    """Диспетчеризует вызов tool."""
    params = req.get("params", {})
    name = params.get("name")
    arguments = params.get("arguments", {})

    # Авторитетный пиннинг identity: если спавн зафиксировал личность клиента
    # через env, перезаписываем любой переданный client_id, чтобы клиент не мог
    # самопровозгласить другую (например, openclaw для master-записи).
    if PINNED_CLIENT_ID is not None:
        arguments["client_id"] = PINNED_CLIENT_ID

    if name not in TOOLS:
        return {"error": f"Unknown tool: {name}"}

    try:
        if name == "memory_get" and "from" in arguments and "from_line" not in arguments:
            # JSON Schema оставляет историческое имя `from`, а Python-функция
            # принимает `from_line`, потому что `from` — ключевое слово языка.
            arguments["from_line"] = arguments.pop("from")
        result = TOOLS[name](**arguments)
        return result
    except Exception as e:
        return {"error": str(e)}

def handle_request(req: dict[str, Any]) -> None:
    """Обрабатывает один JSON-RPC запрос."""
    method = req.get("method")
    req_id = req.get("id")

    if method == "initialize":
        send_response(req_id, handle_initialize(req))
    elif method == "notifications/initialized":
        pass  # handshake ack — ничего не шлём
    elif method == "tools/list":
        send_response(req_id, handle_list_tools(req))
    elif method == "tools/call":
        result = handle_call_tool(req)
        is_error = isinstance(result, dict) and "error" in result
        send_response(req_id, {
            "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
            "isError": is_error,
        })
    elif req_id is not None:
        send_error(req_id, -32601, f"Method not found: {method}")
    # notification (id is None) с неизвестным методом — по спецификации без ответа

# ── Main loop ──────────────────────────────────────────────────────────────────

def main() -> None:
    # Устанавливаем stdout на unbuffered
    sys.stdout.reconfigure(line_buffering=True)

    while True:
        line = sys.stdin.readline()
        if not line:
            break
        stripped = line.strip()
        if not stripped:
            continue
        try:
            req = json.loads(stripped)
        except json.JSONDecodeError:
            send_error(None, -32700, "Parse error")
            continue
        try:
            handle_request(req)
        except Exception as e:
            try:
                send_error(req.get("id") if isinstance(req, dict) else None, -32603, f"Internal error: {e}")
            except Exception:
                pass

if __name__ == "__main__":
    main()
