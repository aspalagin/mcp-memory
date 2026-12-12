#!/usr/bin/env python3
"""
MCP Memory Server — общая память для OpenClaw, Codex, Claude Code.

Запуск: mcp-memory
Клиенты подключаются через stdio.

Identity клиента задаётся ТОЛЬКО через MCP_MEMORY_CLIENT_ID при запуске
сервера; без пина сервер не стартует. Параметр client_id в tool-call не
принимается — самопровозгласить другую identity нельзя.
"""

import json
import os
import sys
import fcntl
import logging
import math
import shutil
import stat
import subprocess
import tempfile
import re
from bisect import insort
from collections import Counter
from collections.abc import Iterator
from heapq import nsmallest
from datetime import datetime, timezone
from itertools import zip_longest
from pathlib import Path
from threading import Timer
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
    "namespaces": {
        "openclaw": {"write": ["memory/", "wiki/"]},
        "claude": {"write": ["memory/claude/", "wiki/inbox/claude/"]},
        "codex": {"write": ["memory/codex/", "wiki/inbox/codex/"]},
        "external": {"write": ["memory/external/", "wiki/inbox/external/"]},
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

# Identity клиента задаётся только окружением спавна (MCP_MEMORY_CLIENT_ID) и
# авторитетна для ACL и маршрутизации namespace: параметр client_id из
# tool-call отбрасывается, самопровозгласить другую identity нельзя.
# Без пина main() завершает процесс с ошибкой.
PINNED_CLIENT_ID = os.environ.get("MCP_MEMORY_CLIENT_ID") or None

# Tools, которым нужна identity клиента; остальные — только чтение.
IDENTITY_TOOLS = {"memory_append", "wiki_get", "wiki_update", "memory_propose_update", "memory_status"}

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

def client_id_to_namespace(client_id: str) -> tuple[str, Path, list[Path]]:
    """Возвращает (client_type, namespace_root, write_dirs)."""
    ns = CONFIG["namespaces"]
    # external:<name> резолвим РАНЬШЕ прямого namespace-match, чтобы шаблонный
    # ключ "external" (без :name) нельзя было выбрать как общую identity.
    if client_id.startswith("external:"):
        name = client_id.split(":", 1)[1]
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            raise ValueError(f"Invalid external client_id: {client_id}")
        template = ns.get("external")
        if not template:
            raise ValueError(f"Client not allowed: {client_id}")
        # Шаблон external задаёт родительские каталоги; имя клиента — подкаталог.
        write_dirs = [_resolve_write_dir(d) / name for d in template["write"]]
        return f"external:{name}", MEMORY_ROOT, write_dirs
    if client_id in _NAMED_NAMESPACES:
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
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
    except BaseException:
        os.close(fd)
        raise
    return fd

def file_unlock(fd: int) -> None:
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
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

    repo_fd = None
    try:
        relative_path = path.resolve(strict=False).relative_to(repo.resolve(strict=False))
        # Разные дневники и inbox одного репозитория разделяют индекс Git.
        repo_fd = os.open(repo / ".git", os.O_RDONLY)
        fcntl.flock(repo_fd, fcntl.LOCK_EX)
        # «--» отделяет опции, но не отключает glob в именах внешних клиентов.
        git = ["git", "-C", str(repo), "--literal-pathspecs"]
        for args in (
            ["add"],
            ["diff", "--cached", "--quiet"],
            ["commit", "--only", "-m", f"{message} [{client_id}]"],
        ):
            result = subprocess.run(
                [*git, *args, "--", str(relative_path)], capture_output=True,
                encoding="utf-8", errors="replace", check=False,
            )
            if args[0] == "diff":
                if result.returncode == 0:
                    return None
                if result.returncode == 1:
                    continue
            if result.returncode != 0:
                error = result.stderr.strip() or f"git {args[0]} завершился с кодом {result.returncode}"
                logger.error("git %s завершился ошибкой для %s: %s", args[0], path, error)
                return error
    except Exception as e:
        logger.error("git commit не выполнен для %s: %s", path, e)
        return str(e) or type(e).__name__
    finally:
        if repo_fd is not None:
            os.close(repo_fd)
    return None

def _is_under(path: Path, base: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(base.resolve(strict=False))
        return True
    except ValueError:
        return False

def _is_write_allowed(path: Path, write_dirs: list[Path]) -> bool:
    return _is_read_allowed(path) and any(_is_under(path, directory) for directory in write_dirs)

def _is_read_allowed(path: Path) -> bool:
    """Чтение разрешено только в пределах memory/wiki root."""
    return _is_under(path, MEMORY_ROOT) or _is_under(path, WIKI_ROOT)

def _looks_sensitive(path: Path) -> bool:
    """Грубый фильтр секретов: .env*, *.session*, secrets*.json (запреты CLAUDE.md)."""
    name = path.name
    return name.startswith(".env") or ".session" in name or (name.startswith("secrets") and name.endswith(".json"))

def _is_master_memory_target(target: str) -> bool:
    """True for master-memory targets that OpenClaw must edit directly."""
    resolved = _resolve_proposal_target(target).resolve(strict=False)
    return resolved == (MEMORY_ROOT / "MEMORY.md").resolve() or _is_under(resolved, WIKI_ROOT / "syntheses")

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

def _wiki_candidates(relative: str, ns_type: str) -> list[Path]:
    """Явный путь однозначен; только короткий slug ищем в нескольких местах."""
    if "/" in relative:
        return [WIKI_ROOT / relative]
    return [WIKI_ROOT / "syntheses" / relative, WIKI_ROOT / relative,
            _client_wiki_inbox_dir(ns_type) / relative]


def _resolve_wiki_write_path(slug: str, client_id: str) -> tuple[str, Path]:
    ns_type, _, write_dirs = client_id_to_namespace(client_id)
    relative = _normalize_wiki_slug(slug)
    candidates = _wiki_candidates(relative, ns_type)
    for path in candidates:
        if path.exists() and _is_write_allowed(path, write_dirs):
            return ns_type, path
    # Новая страница: явный путь или прежний приоритет inbox → syntheses.
    for path in (candidates[-1], candidates[0]):
        if _is_write_allowed(path, write_dirs):
            return ns_type, path
    raise PermissionError(f"client {ns_type} cannot write wiki path: {relative}")

# Формат id и pageType согласован с каталогами плагина memory-wiki.

WIKI_ENTITY_TYPES = ("person", "organization", "project", "media")
_WIKI_ENTITY_ID_PREFIX = {"person": "person", "project": "project", "organization": "entity", "media": "entity"}
_WIKI_DIR_KIND = {"entities": "entity", "concepts": "concept", "syntheses": "synthesis"}

def _wiki_page_kind(path: Path) -> str:
    """entity/concept/synthesis по каталогу страницы; вне известных каталогов — synthesis."""
    try:
        relative = path.resolve(strict=False).relative_to(WIKI_ROOT.resolve(strict=False))
    except ValueError:
        return "synthesis"
    top = relative.parts[0] if len(relative.parts) > 1 else ""
    return _WIKI_DIR_KIND.get(top, "synthesis")

def _normalize_aliases(aliases: Any) -> list[str]:
    if aliases is None:
        return []
    if not isinstance(aliases, list):
        raise ValueError("aliases must be an array of strings")
    normalized = []
    for alias in aliases:
        if not isinstance(alias, str):
            raise ValueError("aliases must be an array of strings")
        if alias.strip():
            normalized.append(alias.strip())
    return normalized

def _initial_wiki_page(
    path: Path,
    title: str,
    timestamp: str,
    kind: str = "synthesis",
    entity_type: str = "",
    aliases: Optional[list[str]] = None,
) -> str:
    page_title = title.strip() or path.stem.replace("-", " ")
    if kind == "entity":
        page_id = f"{_WIKI_ENTITY_ID_PREFIX[entity_type]}.{path.stem}"
    else:
        page_id = f"{kind}.{path.stem}"
    lines = [f"id: {page_id}", f"pageType: {kind}"]
    if kind == "entity":
        lines.append(f"entityType: {entity_type}")
    lines.append(f"title: {json.dumps(page_title, ensure_ascii=False)}")
    if aliases:
        lines.append("aliases:")
        lines.extend(f"  - {json.dumps(alias, ensure_ascii=False)}" for alias in aliases)
    lines.extend([
        "status: active",
        "sourceType: mcp-note",
        f"updatedAt: {timestamp}",
        "sourceIds: []",
        "claims: []",
    ])
    return (
        "---\n" + "\n".join(lines) + "\n---\n\n"
        f"# {page_title}\n\n"
        "## Notes\n"
        "<!-- openclaw:human:start -->\n"
        "<!-- openclaw:human:end -->\n"
    )

# Блок «Состояние»: единственный перезаписываемый
# фрагмент страницы; claims и human notes остаются append-only.
STATE_HEADING = "## Состояние"
STATE_END_MARKER = "<!-- openclaw:state:end -->"
_STATE_START_RE = re.compile(r"^<!-- openclaw:state:start(?:\s[^>]*)? -->\s*$")
_STATE_HEADING_RE = re.compile(r"^## Состояние\s*$")
_HUMAN_START, _HUMAN_END = "<!-- openclaw:human:start -->", "<!-- openclaw:human:end -->"
_RELATED_START, _RELATED_END = "<!-- openclaw:wiki:related:start -->", "<!-- openclaw:wiki:related:end -->"

def _unprotected_lines(lines: list[str], *, human_ends: Optional[list[int]] = None) -> list[int]:
    """Строки вне frontmatter, human, related и примеров в fenced code."""
    indexes = []
    protected_end = "---" if lines and lines[0].rstrip() == "---" else None
    fence = ""
    for index, line in enumerate(lines):
        stripped = line.strip()
        if protected_end == "---":
            if index and line.rstrip() == "---":
                protected_end = None
            continue
        if fence:
            if re.fullmatch(r" {0,3}" + fence + r"+\s*", line):
                fence = ""
            continue
        opening = re.match(r"^ {0,3}(~{3,}|`{3,})", line)
        if opening:
            fence = opening.group(1)
            continue
        if protected_end:
            if stripped == protected_end:
                if protected_end == _HUMAN_END and human_ends is not None:
                    human_ends.append(index)
                protected_end = None
            continue
        if stripped in (_HUMAN_START, _RELATED_START):
            protected_end = _HUMAN_END if stripped == _HUMAN_START else _RELATED_END
        elif stripped not in (_HUMAN_END, _RELATED_END):
            indexes.append(index)
    return indexes

def _set_state_block(raw: str, state: str, timestamp: str) -> str:
    text = state.strip("\n")
    if not text.strip():
        return raw
    body = [f"<!-- openclaw:state:start updated={timestamp} -->", *text.split("\n"), STATE_END_MARKER]
    lines = raw.split("\n")
    visible = _unprotected_lines(lines)
    exposed = set(visible)

    # 1. Не ищем пару через границу human/related или через другой start.
    start = next((index for index in visible if _STATE_START_RE.match(lines[index])), None)
    if start is not None:
        end = start  # Без закрывающего маркера сохраняем текст ниже start.
        for index in range(start + 1, len(lines)):
            if lines[index].strip() in (_HUMAN_START, _RELATED_START) or _STATE_START_RE.match(lines[index]):
                break
            if index in exposed and lines[index].strip() == STATE_END_MARKER:
                end = index
                break
        lines[start:end + 1] = body
        return "\n".join(lines)

    # 2. При разметке старого раздела не захватываем соседние заголовки и защищённые блоки.
    heading = next((index for index in visible if _STATE_HEADING_RE.match(lines[index])), None)
    if heading is not None:
        end = heading + 1
        while end in exposed and not re.match(r"^ {0,3}#{1,6}(?:\s|$)", lines[end]):
            end += 1
        lines[heading + 1:end] = body + [""]
        return "\n".join(lines)

    # 3. Нового блока нет: после первой H1 за frontmatter, иначе сразу после frontmatter.
    match = re.match(r"\A---[ \t]*\n.*?^---[ \t]*(?:\n|\Z)", raw, flags=re.M | re.S)
    body_start = len(match.group().splitlines()) if match else 0
    h1 = next((index for index in visible if index >= body_start and lines[index].startswith("# ")), None)
    insert_at = h1 + 1 if h1 is not None else body_start
    block = [STATE_HEADING, *body]
    if insert_at > 0 and lines[insert_at - 1].strip():
        block.insert(0, "")
    if insert_at >= len(lines) or lines[insert_at].strip():
        block.append("")
    lines[insert_at:insert_at] = block
    return "\n".join(lines)

def _frontmatter_field(raw: str, key: str) -> tuple[list[str], int, int | None]:
    """Строки документа, конец frontmatter и индекс единственного поля (если есть)."""
    lines = raw.split("\n")
    if lines[0].rstrip() != "---":
        lines[:0] = ["---", "---", ""]
    stop = next((i for i, line in enumerate(lines) if i and line.rstrip() == "---"), None)
    if stop is None:
        raise ValueError("unclosed wiki frontmatter")
    field = re.compile(rf"^(?:{re.escape(key)}|'{re.escape(key)}'|\"{re.escape(key)}\")\s*:")
    indexes = [i for i in range(1, stop) if field.match(lines[i])]
    if len(indexes) > 1:
        raise ValueError(f"duplicate frontmatter field: {key}")
    return lines, stop, indexes[0] if indexes else None


def _set_frontmatter_field(raw: str, key: str, value: str) -> str:
    lines, stop, index = _frontmatter_field(raw, key)
    if index is not None:
        following = next((line for line in lines[index + 1:stop] if line.strip() and not line.lstrip().startswith("#")), "")
        if following.startswith((" ", "\t", "- ")) or re.search(r":\s*[|>]", lines[index]):
            raise ValueError(f"unsupported multiline frontmatter field: {key}")
        comment = re.search(r"\s+#.*$", lines[index])
        lines[index] = f"{key}: {value}" + (comment.group() if comment else "")
    else:
        lines.insert(stop, f"{key}: {value}")
    return "\n".join(lines)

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
    lines, stop, start = _frontmatter_field(raw, "claims")
    indent = "  "
    if start is None:
        end = next((i for i in range(1, stop) if re.match(r"^(status|updatedAt)\s*:", lines[i])), stop)
        lines.insert(end, "claims:")
        end += 1
    else:
        # Только блочная последовательность или пустой inline-список, включая комментарий.
        if not re.fullmatch(r"[^:]+:\s*(?:\[\s*\])?(?:\s*#.*)?", lines[start]):
            raise ValueError("claims must be a block list or []")
        lines[start] = re.sub(r"^([^:]+:)\s*\[\s*\]", r"\1", lines[start])
        end = start + 1
        for i in range(end, stop):
            line = lines[i]
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            item = re.match(r"^( *)-(?:\s|$)", line)
            if not item and not line.startswith((" ", "\t")):
                break  # Любой следующий ключ, включая Unicode и ключи в кавычках.
            if end == start + 1:
                if not item:
                    raise ValueError("claims must be a block list")
                indent = item.group(1)
            end = i + 1
    claim_lines = []
    for claim in claims:
        encoded = json.dumps(claim, ensure_ascii=False, separators=(",", ": "))
        # JSON допускает C1 в строке, YAML запрещает их или принимает за перенос.
        encoded = re.sub(r"[\x7f-\x9f\u2028\u2029\ufffe\uffff]", lambda m: f"\\u{ord(m[0]):04x}", encoded)
        claim_lines.append(indent + "- " + encoded)
    lines[end:end] = claim_lines
    return "\n".join(lines)

def _append_human_note(raw: str, content: str, heading: str = "") -> str:
    note = content.strip()
    if not note:
        return raw
    if heading.strip():
        note = f"### {heading.strip()}\n\n{note}"
    lines = raw.split("\n")
    ends = []
    _unprotected_lines(lines, human_ends=ends)
    if ends:
        lines[ends[-1]:ends[-1]] = ["", note]
        return "\n".join(lines)
    # Без маркеров заметку в конце страницы может стереть следующая миграция «Состояния».
    separator = "\n" if raw.endswith("\n") else "\n\n"
    return f"{raw}{separator}{_HUMAN_START}\n{note}\n{_HUMAN_END}\n"

# ── Поиск по Markdown ─────────────────────────────────────────────────────────

_CODEX_RG = '/usr/lib/node_modules/@openai/codex/node_modules/@openai/codex-linux-x64/vendor/x86_64-unknown-linux-musl/codex-path/rg'
RG_BIN = shutil.which('rg') or shutil.which(_CODEX_RG)
_HISTORICAL_STATUS = re.compile(r'\bstatus["\']?\s*:\s*["\']?(superseded|archived)\b', re.I)


def _historical_lines(path: Path) -> set[int]:
    """Строки архивных claims: один проход по frontmatter, не по телу страницы."""
    hidden: set[int] = set()
    with path.open(encoding="utf-8", errors="replace") as page:
        if next(page, "").rstrip() != "---":
            return hidden
        in_claims = historical = False
        indent = start = None
        for number, line in enumerate(page, 2):
            if not in_claims:
                if line.rstrip() == "---":
                    break
                in_claims = bool(re.match(r"^(?:claims|'claims'|\"claims\")\s*:\s*(?:#.*)?$", line))
                continue
            item = re.match(r"^( *)-\s+", line)
            if item and indent is None:
                indent = len(item[1])
            # Вложенный список evidence не начинает следующий claim.
            new_claim = item and len(item[1]) == indent
            end = not item and re.match(r"^[^\s#]", line)
            if new_claim or end:
                if historical:
                    hidden.update(range(start, number))
                if end:
                    break
                start, historical = number, False
            if start is not None and _HISTORICAL_STATUS.search(line):
                historical = True
    return hidden


def _matching_lines(pattern: str, root: Path, wiki: bool) -> Iterator[tuple[str, int, str]]:
    """Поток совпадений без ограничения на файл. Оба движка: путь NUL номер:строка."""
    if not root.exists():
        return
    if not _is_under(root, WIKI_ROOT if wiki else MEMORY_ROOT):
        raise PermissionError("Access denied: invalid search root")
    if RG_BIN:
        cmd = [RG_BIN, "--no-config", "--no-heading", "--max-filesize", "2M", "-g", "*.md"]
    else:
        cmd = ["grep", "-rE", "--include=*.md"]
    cmd += ["-inH", "--null", "--color=never", "-e", pattern, "--", str(root)]
    previous = None
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        timer = Timer(15, proc.kill)
        timer.start()
        try:
            for raw in proc.stdout:
                filename, _, match = raw.partition(b"\0")
                number, _, line = match.partition(b":")
                if not number.isdigit():
                    continue
                if filename != previous:
                    previous = filename
                    path = Path(os.fsdecode(filename))
                    skip = _looks_sensitive(path) or (wiki and not _is_under(path, WIKI_ROOT))
                    hidden = _historical_lines(path) if wiki and not skip else set()
                if not skip and int(number) not in hidden:
                    yield str(path), int(number), line.decode("utf-8", errors="replace").strip()
            code = proc.wait()
            if code not in (0, 1):
                reason = "timeout" if code < 0 else "check regex and file access"
                raise RuntimeError(f"{Path(cmd[0]).name} search failed: {reason}")
        finally:
            timer.cancel()
            proc.kill()


_QUESTION = re.compile(
    r"^(?:(?:в|на|под|при|из|с|по|для|у|о|от|к|за)\s+)?"
    r"(?:как(?:о[йеямг][а-я]*|и[ехм][а-я]*|ая|ую)?|где|когда|почему|зачем|кто|что|сколько|"
    r"чем|чей|куда|откуда|назови|напомни|who|what|when|where|why|which|how)\s", re.I)
_STOP_WORDS = set("""
как какой какого какая какую какое каких каким какими какие котором который которой каком где что кто
чем сколько когда почему зачем при после перед без или это для через под над про его она они мне
был была было были есть будет должен должна должны нужен нужна надо нужно можно напомни назови
what which how when where who why the was were are does did has have and for from with about this that
is an of it to on by do at as in if or can its there please tell me could would should
""".split())
_ENDING = re.compile(r"(?:иями|ами|ями|ого|его|ому|ему|ыми|ими|ение|ения|ать|ить|или|лась|лся|"
                     r"ых|их|ым|им|ый|ий|ая|яя|ое|ее|ие|ые|ой|ей|ую|ом|ем|ов|ев|ам|ям|ах|ях|ет|ют|а|я|у|ю|ы|и|е|о|ь)$")
_MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
_DAY = re.compile(r"\b(\d{1,2})\s+(" + "|".join(_MONTHS) + r")\b")


def _question_terms(query: str) -> tuple[list[str], str]:
    """До 12 различных основ. Знаки в именах и версиях не являются операторами regex."""
    text = query.lower().replace("ё", "е")
    date = ""
    if match := re.search(r"\b\d{4}-\d{2}-\d{2}\b", text):
        date = match[0]
        text = text.replace(date, " ")
    elif match := _DAY.search(text):
        date = f"-{_MONTHS.index(match[2]) + 1:02d}-{int(match[1]):02d}"
        text = _DAY.sub(" ", text)
    terms = []
    for word in re.findall(r"[^\W_]+(?:[._-][^\W_]+)*", text):
        if word in _STOP_WORDS or len(word) < 3 and not word.isascii():
            continue
        if len(word) < 2 or word.isdecimal() and len(word) < 3:
            continue
        stem = _ENDING.sub("", word)
        term = stem if len(stem) >= 4 else word
        if term not in terms and len(term) <= 80:
            terms.append(term)
        if len(terms) == 12:
            break
    return terms, date


def _excerpt(line: str, start: int, end: int) -> str:
    # Не теряем совпадение в длинных записях. Показываем непрерывный фрагмент.
    offset = 0 if end <= 200 else max(end - 200, min(start - 50, len(line) - 200))
    return line[offset:offset + 200]


def _window(line: str, matcher: re.Pattern) -> tuple[frozenset[str], int, str] | None:
    """Наиболее плотное окно из 200 символов с максимумом разных терминов."""
    active = {}
    best = None
    for match in matcher.finditer(line.lower().replace("ё", "е")):
        active[match[0]] = match.start()
        active = {k: v for k, v in active.items() if match.end() - v <= 200}
        start = min(active.values())
        span = match.end() - start
        if best is None or (len(active), -span) > (len(best[0]), -best[1]):
            best = frozenset(active), span, _excerpt(line, start, match.end())
    return best


def _line_quality(line: str) -> float:
    if line.startswith(("#", "<!--", "id:", "aliases:", "sourceIds:", "updatedAt:")):
        return -0.75
    if line.startswith(('- {', '{"')) or len(line) > 500:
        return -0.35
    return 0.15 if 15 <= len(line) <= 250 else 0.0


def _date_order(path: str) -> int:
    match = re.match(r"\d{4}-\d{2}-\d{2}", os.path.basename(path))
    return -int(match[0].replace("-", "")) if match else 0


def _rank_questions(query: str, roots: list[tuple[Path, bool]], limit: int) -> list:
    terms, date = _question_terms(query)
    if not terms:
        return []
    # В Python исполняются только экранированные слова, не пользовательский regex.
    alternatives = "|".join(re.escape(term) for term in sorted(terms, key=len, reverse=True))
    matcher = re.compile(r"(?<![а-яa-z0-9])(?:" + alternatives + ")")
    pattern = alternatives.replace("е", "[её]")
    if RG_BIN:  # диапазон а-я в GNU grep зависит от локали; matcher проверит границу сам
        pattern = "(^|[^а-яёa-z0-9])(" + pattern + ")"
    frequencies = Counter()
    groups = {}
    total = 0
    for root, wiki in roots:
        for path, number, line in _matching_lines(pattern, root, wiki):
            found = _window(line, matcher)
            if not found:
                continue
            matched, span, snippet = found
            frequencies.update(matched)
            total += 1
            bonus = _line_quality(line) + 0.5 * (1 - span / 200)
            if date and (date in os.path.basename(path) or date in snippet):
                bonus += 3
            # Одинаковый набор терминов получит одинаковый IDF. Достаточно
            # хранить лучшие k для каждой группы, а не все совпадения корпуса.
            top = groups.setdefault(matched, [])
            item = (-bonus, _date_order(path) if not wiki else 0, path, number, snippet)
            if len(top) < limit or item < top[-1]:
                insort(top, item)
                if len(top) > limit:
                    top.pop()
    weights = {t: 1 + math.log((total + 1) / (n + 1)) for t, n in frequencies.items()}
    ranked = []
    for matched, top in groups.items():
        score = math.fsum(weights[t] for t in matched)
        ranked.extend(((neg_bonus - score, order), path, n, s) for neg_bonus, order, path, n, s in top)
    return nsmallest(limit, ranked)


def _rank_regex(query: str, roots: list[tuple[Path, bool]], limit: int) -> list:
    # Совместимость: MEMORY.md, затем дневники по дате; корпуса чередуются.
    anchors = sorted(re.findall(r"[\w-]{3,}", query.lower()), key=len, reverse=True)[:4]

    def candidates(root, wiki):
        for path, number, line in _matching_lines(query, root, wiki):
            snippet = line[:200]
            if len(line) > 200:
                lower = line.lower()
                for anchor in anchors:
                    start = lower.find(anchor)
                    if start != -1:
                        snippet = _excerpt(line, start, start + min(len(anchor), 200))
                        break
            order = 0 if wiki else _date_order(path)
            yield (order, -_line_quality(line)), path, number, snippet

    memory, wiki_hits = [], []
    for root, wiki in roots:
        dest = wiki_hits if wiki else memory
        if len(dest) < limit:
            dest.extend(nsmallest(limit - len(dest), candidates(root, wiki)))
    return [hit for pair in zip_longest(memory, wiki_hits) for hit in pair if hit is not None]


def tool_memory_search(query: str, corpus: str = "all", maxResults: int = 5, mode: str = "auto") -> dict[str, Any]:
    """Вопросы ранжируются по всем источникам; точные выражения обслуживает rg/grep."""
    reply = {"query": query, "corpus": corpus, "results": []}
    if corpus not in ("all", "memory", "wiki"):
        return {**reply, "error": f"invalid corpus: {corpus}"}
    if mode not in ("auto", "regex", "question"):
        return {**reply, "error": f"invalid mode: {mode}"}
    if not isinstance(query, str) or not query.strip():
        return {**reply, "error": "query is required"}
    roots = []
    if corpus != "wiki":
        roots.extend([(MEMORY_ROOT / "MEMORY.md", False), (MEMORY_ROOT / "memory", False)])
    if corpus != "memory":
        roots.append((WIKI_ROOT, True))
    question = mode == "question" or (
        mode == "auto" and not re.search(r"[\\^$*+|{}()\[\]]", query)
        and (_QUESTION.match(query.strip()) or query.rstrip().endswith("?") and " " in query)
    )
    try:
        limit = max(1, int(maxResults))
        rank = _rank_questions if question else _rank_regex
        seen = set()
        for _, path, number, snippet in rank(query, roots, limit):
            if (path, number) in seen or not _is_read_allowed(Path(path)):
                continue
            seen.add((path, number))
            reply["results"].append({"path": path, "abs_path": path, "line_number": number,
                                     "lines": snippet, "source": "ripgrep" if RG_BIN else "grep"})
            if len(seen) == limit:
                break
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        return {**reply, "error": str(exc)}
    return reply


def tool_memory_get(path: str, from_line: int = 1, lines: int = 100) -> dict[str, Any]:
    """Читает файл памяти. Только в пределах memory/wiki root, без traversal и секретов."""
    raw = str(path).strip()
    src = Path(raw)
    if src.is_absolute():
        candidates = [src]
    elif src.parts[:1] == ("wiki",):
        # В рабочей конфигурации wiki находится вне memoryRoot.
        candidates = [WIKI_ROOT / src.relative_to("wiki")]
    else:
        # относительные пути принимаем от MEMORY_ROOT, от memory/ и от wiki root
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
    """Добавляет запись в daily note клиента: <write_dirs[0]>/YYYY-MM-DD.md."""
    try:
        _source_trust(metadata)
    except ValueError as e:
        return {"error": str(e)}
    try:
        ns_type, _, write_dirs = client_id_to_namespace(client_id)
    except ValueError as e:
        return {"error": str(e)}
    if not str(content).strip():
        return {"error": "content is required"}

    today_str = today()
    target_dir = write_dirs[0]  # daily-note namespace директория
    target_file = target_dir / f"{today_str}.md"
    if not _is_write_allowed(target_file, [target_dir]) or target_file.is_symlink():
        return {"error": "Access denied: invalid daily note path"}

    # Метаданные — только inline в заголовке записи; frontmatter файла не трогаем.
    timestamp = datetime.now().astimezone().strftime("%H:%M %Z")  # с часовым поясом: дневник общий
    meta_str = ", ".join(f"{k}={v}" for k, v in metadata.items()) if metadata else ""
    entry = f"\n## {timestamp} [{ns_type}]" + (f" ({meta_str})" if meta_str else "")
    entry += f"\n{content}"

    fd = file_lock(target_file)
    try:
        # Дописываем в заблокированный inode, не перезаписывая историю дневника.
        header = f"# {today_str}\n" if os.fstat(fd).st_size == 0 else ""
        with os.fdopen(fd, "a", encoding="utf-8", closefd=False) as note:
            note.write(header + entry + "\n")
        git_error = git_commit(target_file, f"memory: append from {ns_type}", ns_type)
    finally:
        file_unlock(fd)

    result: dict[str, Any] = {
        "status": "ok",
        "file": str(target_file),
        "client": ns_type,
        "date": today_str,
    }
    if git_error:
        result["gitError"] = git_error
    return result

def tool_wiki_get(slug: str, client_id: str = "openclaw") -> dict[str, Any]:
    """Читает wiki-страницу по slug. Только в пределах wiki root, без traversal."""
    try:
        ns_type, _, _ = client_id_to_namespace(client_id)
        relative = _normalize_wiki_slug(slug)
    except ValueError as e:
        return {"slug": slug, "path": "", "content": "", "error": str(e)}
    for path in _wiki_candidates(relative, ns_type):
        rp = path.resolve(strict=False)
        if rp.is_file() and _is_under(rp, WIKI_ROOT) and not _looks_sensitive(rp):
            content = rp.read_text(encoding="utf-8")
            return {"slug": slug, "path": str(rp), "content": content}
    return {"slug": slug, "path": "", "content": "", "error": "Not found"}

def _page_stat(path: Path) -> os.stat_result | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("wiki page must be a regular file without symbolic or hard links")
    return info


def _atomic_wiki_write(path: Path, payload: bytes, previous: os.stat_result | None,
                       directory: int) -> str | None:
    """До replace ошибка безопасна для старого файла. После него повторять append нельзя."""
    def revision(info: os.stat_result | None):
        if info is None:
            return None
        # Чтение само по себе может менять atime.
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    tmp = tempfile.NamedTemporaryFile(dir=path.parent, prefix=".mcp-", suffix=".tmp", delete=False)
    try:
        with tmp:
            tmp.write(payload)
            tmp.flush()
            if previous is not None:
                current = os.fstat(tmp.fileno())
                if (current.st_uid, current.st_gid) != (previous.st_uid, previous.st_gid):
                    os.fchown(tmp.fileno(), previous.st_uid, previous.st_gid)
                os.fchmod(tmp.fileno(), stat.S_IMODE(previous.st_mode))
            os.fsync(tmp.fileno())
        # Внешний редактор может не использовать flock. Проверка не заменяет блокировку.
        if revision(_page_stat(path)) != revision(previous):
            raise ValueError("wiki page changed during update; read it again")
        os.replace(tmp.name, path)
    except BaseException:
        Path(tmp.name).unlink(missing_ok=True)
        raise
    try:
        os.fsync(directory)
    except OSError as exc:
        return f"Page replaced but directory sync failed; do not repeat the append: {exc}"
    return None


def tool_wiki_update(
    slug: str,
    content: str = "",
    claims: Optional[list[dict[str, Any]]] = None,
    title: str = "",
    heading: str = "",
    client_id: str = "openclaw",
    create: bool = True,
    state: str = "",
    entity_type: str = "",
    aliases: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Создаёт/обновляет wiki-страницу: human note, structured claims и/или блок «Состояние».

    `state` перезаписывает блок между маркерами openclaw:state:start/end (единственная
    перезаписываемая часть страницы); `content` и `claims` — append-only. Для новой
    страницы в entities/ обязателен `entity_type`; `aliases` — только при создании.
    """
    if not content.strip() and not claims and not state.strip():
        return {"error": "content, claims or state is required"}
    if len(content.encode("utf-8")) > 200_000:
        return {"error": "content is too large; limit is 200KB"}
    if len(state.encode("utf-8")) > 200_000:
        return {"error": "state is too large; limit is 200KB"}
    if entity_type and entity_type not in WIKI_ENTITY_TYPES:
        return {"error": f"entity_type must be one of: {', '.join(WIKI_ENTITY_TYPES)}"}

    try:
        ns_type, path = _resolve_wiki_write_path(slug, client_id)
        normalized_aliases = _normalize_aliases(aliases)
    except (ValueError, PermissionError) as e:
        return {"error": str(e)}

    if not create and not path.parent.is_dir():
        return {"error": f"wiki page does not exist: {path}"}
    try:
        ensure_dir(path.parent)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    except OSError as exc:
        return {"error": str(exc)}
    try:
        # После replace inode страницы меняется. Каталог остаётся одним для всех писателей.
        fcntl.flock(directory, fcntl.LOCK_EX)
        previous = _page_stat(path)
        if previous is None and not create:
            return {"error": f"wiki page does not exist: {path}"}
        kind = _wiki_page_kind(path)
        if previous is None and kind == "entity" and not entity_type:
            return {"error": f"entity_type is required for new entities/ pages ({'|'.join(WIKI_ENTITY_TYPES)}): {path.name}"}
        timestamp = now_iso()
        normalized_claims = _normalize_claims(claims, timestamp)
        original = path.read_bytes() if previous is not None else b""
        crlf = b"\r\n" in original and b"\n" not in original.replace(b"\r\n", b"")
        if original:
            raw = original.decode("utf-8").replace("\r\n", "\n")
        else:
            raw = _initial_wiki_page(path, title, timestamp, kind, entity_type, normalized_aliases)

        updated = _set_frontmatter_field(raw, "updatedAt", timestamp)
        updated = _insert_claims(updated, normalized_claims)
        updated = _set_state_block(updated, state, timestamp)
        updated = _append_human_note(updated, content, heading)
        if crlf:
            updated = updated.replace("\r\n", "\n").replace("\n", "\r\n")
        warning = _atomic_wiki_write(path, updated.encode("utf-8"), previous, directory)
        git_error = git_commit(path, f"wiki: update {path.name}", ns_type)
    except (ValueError, OSError) as exc:
        return {"error": str(exc)}
    finally:
        os.close(directory)

    result: dict[str, Any] = {
        "status": "ok",
        "file": str(path),
        "client": ns_type,
        "created": previous is None,
        "contentAppended": bool(content.strip()),
        "claimsAdded": len(normalized_claims),
        "stateReplaced": bool(state.strip()),
    }
    if warning:
        result["durabilityWarning"] = warning
    if git_error:
        result["gitError"] = git_error
    return result

# ── Защита proposal от дублей (28.08.2026) ────────────────────────────────────
_PROPOSAL_TOKEN_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9_./:-]{4,}")
_PROPOSAL_DATE_RE = re.compile(r"(?<!\d)(20\d{2}-\d{2}-\d{2})(?!\d)")
# Порог совпадения «факт уже на странице» и «такой proposal уже есть».
PROPOSAL_DUP_PAGE_RATIO = 0.75
PROPOSAL_DUP_PAGE_RATIO_WITH_DATE = 0.5
PROPOSAL_DUP_PROPOSAL_RATIO = 0.6


def _proposal_tokens(text: str) -> set[str]:
    """Различительные токены: числа/идентификаторы/длинные слова, без служебных полей."""
    tokens: set[str] = set()
    for raw in _PROPOSAL_TOKEN_RE.findall(text.lower()):
        token = raw.strip("./:-")
        if len(token) < 4:
            continue
        if token in ("source_refs", "observed_at", "source_trust", "markdown", "краткий", "diff", "claim"):
            continue
        has_digit = any(ch.isdigit() for ch in token)
        if has_digit or len(token) >= 7 or "_" in token or "." in token:
            tokens.add(token)
    return tokens


def _proposal_overlap(content: str, other: str) -> float:
    src = _proposal_tokens(content)
    if not src:
        return 0.0
    dst = _proposal_tokens(other)
    return len(src & dst) / len(src)


def _resolve_proposal_target(target: str) -> Path:
    """Путь целевого файла proposal: MEMORY.md, memory/…, wiki/… или относительный путь wiki."""
    normalized = target.strip().replace("\\", "/")
    candidate = Path(normalized)
    if candidate.is_absolute():
        return candidate
    relative = normalized.strip("/").removeprefix("./")
    if relative == "MEMORY.md" or relative.startswith("memory/"):
        return MEMORY_ROOT / relative
    if relative.startswith("wiki/"):
        relative = relative[len("wiki/"):]
    if not relative.endswith(".md"):
        relative += ".md"
    return WIKI_ROOT / relative


def _similar_wiki_pages(target_path: Path, limit: int = 8) -> list[str]:
    """Существующие страницы wiki с похожим slug — подсказка вместо несуществующей цели."""
    stem_parts = {p for p in re.split(r"[-_.]", target_path.stem.lower()) if len(p) >= 3}
    scored: list[tuple[int, str]] = []
    if not WIKI_ROOT.exists():
        return []
    for page in WIKI_ROOT.rglob("*.md"):
        rel = page.relative_to(WIKI_ROOT).as_posix()
        if rel.startswith((".", "inbox/", "reports/")) or ".bak" in rel:
            continue
        parts = {p for p in re.split(r"[-_.]", page.stem.lower()) if len(p) >= 3}
        score = len(stem_parts & parts)
        if score:
            scored.append((score, rel))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [rel for _, rel in scored[:limit]]


def _find_duplicate_proposal(proposals_dir: Path, target: str, content: str) -> dict[str, Any] | None:
    """Ищет в inbox proposal на ту же цель с сильно пересекающимся содержимым."""
    if not proposals_dir.exists():
        return None
    slug = re.sub(r"[^a-z0-9-]", "-", target.lower())
    best: dict[str, Any] | None = None
    for path in sorted(proposals_dir.glob("*.md"), reverse=True):
        if slug not in path.name or path.is_symlink():
            continue
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError:
            continue
        ratio = _proposal_overlap(content, raw)
        if ratio >= PROPOSAL_DUP_PROPOSAL_RATIO and (best is None or ratio > best["overlap"]):
            status_match = re.search(r"^`([a-z_]+)`", raw.split("## Статус", 1)[-1], re.M)
            best = {"file": str(path), "overlap": round(ratio, 2), "status": status_match.group(1) if status_match else "unknown"}
    return best


def _log_rejected_proposal(inbox_dir: Path, record: dict[str, Any]) -> None:
    try:
        ensure_dir(inbox_dir)
        with (inbox_dir / "rejected-proposals.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": now_iso(), **record}, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _proposal_guard(target: str, content: str, metadata: Optional[dict[str, Any]], inbox_dir: Path) -> dict[str, Any] | None:
    """Возвращает отказ, если цель не существует, факт уже на странице или proposal — дубль."""
    meta = metadata if isinstance(metadata, dict) else {}
    target_path = _resolve_proposal_target(target).resolve(strict=False)
    if not _is_read_allowed(target_path) or _looks_sensitive(target_path):
        return {"status": "rejected", "error": "Access denied: invalid proposal target", "target": target}
    if meta.get("force") is True:
        return None
    is_master_file = target_path.name == "MEMORY.md"
    proposals_dir = inbox_dir / "proposals"

    duplicate = _find_duplicate_proposal(proposals_dir, target, content)
    if duplicate:
        record = {
            "status": "duplicate",
            "error": (
                f"Proposal на «{target}» с тем же содержимым уже есть: {duplicate['file']} "
                f"(статус {duplicate['status']}, совпадение {duplicate['overlap']}). Не создавай повторно; "
                "если факт действительно новый — добавь новые наблюдения или metadata.force=true."
            ),
            "target": target,
            "duplicateOf": duplicate["file"],
            "overlap": duplicate["overlap"],
        }
        _log_rejected_proposal(inbox_dir, record)
        return record

    if not target_path.exists():
        if is_master_file or meta.get("new_page") is True:
            return None
        suggestions = _similar_wiki_pages(target_path)
        record = {
            "status": "rejected",
            "error": (
                f"Целевая страница не существует: {target_path}. Выбери существующую страницу wiki "
                "(см. suggestions) или явно создай новую: укажи полный путь с каталогом "
                "(syntheses/, entities/ — люди и проекты в v2, concepts/, projects/<папка>/…) и metadata.new_page=true."
            ),
            "target": target,
            "suggestions": suggestions,
        }
        _log_rejected_proposal(inbox_dir, record)
        return record

    try:
        page = target_path.read_text(encoding="utf-8")
    except OSError:
        return None
    ratio = _proposal_overlap(content, page)
    dates = set(_PROPOSAL_DATE_RE.findall(content))
    date_hit = any(d in page for d in dates)
    if ratio >= PROPOSAL_DUP_PAGE_RATIO or (date_hit and ratio >= PROPOSAL_DUP_PAGE_RATIO_WITH_DATE):
        record = {
            "status": "already_in_wiki",
            "error": (
                f"Факт уже отражён на странице {target_path} (совпадение токенов {ratio:.2f}"
                f"{', та же дата наблюдения' if date_hit else ''}). Proposal не создан. "
                "Перечитай страницу (memory_get) — предлагай только то, чего на ней нет; "
                "при уверенности в новизне передай metadata.force=true."
            ),
            "target": target,
            "overlap": round(ratio, 2),
            "dateMatch": date_hit,
        }
        _log_rejected_proposal(inbox_dir, record)
        return record
    return None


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
    for child in ("proposals", "rejected-proposals.jsonl"):
        location = inbox_dir / child
        if location.is_symlink() or not _is_under(location, WIKI_ROOT) or not _is_write_allowed(location, write_dirs):
            return {"error": "Access denied: invalid proposal inbox", "status": "rejected"}
    slug = re.sub(r"[^a-z0-9-]", "-", target.lower())
    stem = f"{today_str}-{timestamp}-{slug}"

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
    # Проверка дублей и создание файла — одна критическая секция на inbox.
    ensure_dir(inbox_dir)
    fd = os.open(inbox_dir, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        guard = _proposal_guard(target, content, metadata, inbox_dir)
        if guard:
            guard["client"] = ns_type
            return guard
        proposals_dir = inbox_dir / "proposals"
        ensure_dir(proposals_dir)
        payload = body.encode("utf-8")
        path = proposals_dir / f"{stem}.md"
        number = 1
        while True:
            try:
                proposal = path.open("xb")
                break
            except FileExistsError:
                number += 1
                path = proposals_dir / f"{stem}-{number}.md"
        with proposal:
            proposal.write(payload)
        git_error = git_commit(path, f"proposal: {target}", ns_type)
    finally:
        os.close(fd)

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
    """Статус: identity клиента, корни памяти, его write-каталоги и daily-файл."""
    status: dict[str, Any] = {
        "timestamp": now_iso(),
        "memoryRoot": str(MEMORY_ROOT),
        "wikiRoot": str(WIKI_ROOT),
    }
    try:
        ns_type, _, write_dirs = client_id_to_namespace(client_id)
    except ValueError as e:
        return {**status, "error": str(e)}
    daily_dir = write_dirs[0]
    status.update({
        "client": ns_type,
        "writeDirs": [str(d) for d in write_dirs],
        "dailyFile": str(daily_dir / f"{today()}.md"),
        "dailyCount": sum(1 for _ in daily_dir.glob("*.md")),
        "masterWrite": _is_write_allowed(WIKI_ROOT / "syntheses" / "page.md", write_dirs),
    })
    return status

# ── Tool dispatcher ───────────────────────────────────────────────────────────

TOOLS = {
    "memory_search": tool_memory_search,
    "memory_get": tool_memory_get,
    "memory_append": tool_memory_append,
    "wiki_get": tool_wiki_get,
    "wiki_update": tool_wiki_update,
    "memory_propose_update": tool_memory_propose_update,
    "memory_status": tool_memory_status,
}

# MCP tool definitions (для initialize). Identity клиента приходит из env-пина,
# поэтому параметра client_id в схемах нет.
MCP_TOOLS = [
    {
        "name": "memory_search",
        "description": "Локальный поиск по памяти и wiki. Вопросы ранжируются по совпадениям в строке, запросы regex чередуют корпуса. Архивные claims скрыты.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Вопрос или регулярное выражение, без учёта регистра"},
                "corpus": {"type": "string", "enum": ["all", "memory", "wiki"], "default": "all"},
                "maxResults": {"type": "integer", "default": 5},
                "mode": {"type": "string", "enum": ["auto", "regex", "question"], "default": "auto",
                         "description": "auto распознаёт вопросы, regex сохраняет синтаксис rg, question ищет по словам"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "memory_get",
        "description": "Читает файл памяти или wiki с возможностью slice по строкам",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Путь к файлу: абсолютный или относительный (от корня памяти, memory/ или wiki)"},
                "from": {"type": "integer", "default": 1},
                "lines": {"type": "integer", "default": 100},
            },
            "required": ["path"],
        },
    },
    {
        "name": "memory_append",
        "description": "Добавляет запись в daily note клиента (<namespace>/YYYY-MM-DD.md) и коммитит её",
        "inputSchema": {
            "type": "object",
            "properties": {
                "content": {"type": "string", "description": "Текст записи (markdown)"},
                "metadata": {"type": "object", "description": "Метаданные записи, пишутся в её заголовок: source_trust (user|agent|external), topic, session, observed_at, source_refs"},
            },
            "required": ["content"],
        },
    },
    {
        "name": "wiki_get",
        "description": "Читает wiki-страницу по slug (syntheses/, корень wiki, inbox клиента)",
        "inputSchema": {
            "type": "object",
            "properties": {
                "slug": {"type": "string", "description": "Slug страницы (без .md) или относительный wiki path"},
            },
            "required": ["slug"],
        },
    },
    {
        "name": "wiki_update",
        "description": "Создаёт/обновляет wiki-страницу: добавляет human note и/или structured claims (append-only), перезаписывает блок «Состояние» (state) и коммитит страницу. Новая страница в entities/ требует entity_type",
        "inputSchema": {
            "type": "object",
            "properties": {
                "slug": {"type": "string", "description": "Slug или относительный wiki path, например openclaw, syntheses/openclaw или entities/ivan-petrov"},
                "content": {"type": "string", "default": "", "description": "Markdown, который будет добавлен в human notes block"},
                "state": {"type": "string", "default": "", "description": "Текущее состояние страницы целиком: заменяет содержимое блока «## Состояние» между маркерами openclaw:state:start/end; пустая строка ничего не меняет"},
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
                "create": {"type": "boolean", "default": True},
                "entity_type": {
                    "type": "string",
                    "enum": ["person", "organization", "project", "media"],
                    "description": "Тип карточки для новой страницы в entities/ (обязателен при создании там): задаёт entityType и префикс id (person.*, project.*, entity.*)",
                },
                "aliases": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Альтернативные названия для frontmatter новой страницы (aliases); для существующей страницы игнорируется",
                },
            },
            "required": ["slug"],
        },
    },
    {
        "name": "memory_propose_update",
        "description": "Создаёт proposal для изменения master-памяти. Отказывает, если целевая страница не существует (нужен полный путь + metadata.new_page=true), факт уже отражён на странице или такой proposal уже есть в inbox; metadata.force=true обходит проверку.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Путь к целевому файлу"},
                "content": {"type": "string", "description": "Предлагаемый контент"},
                "rationale": {"type": "string", "description": "Обоснование изменения"},
                "metadata": {"type": "object", "description": "Метаданные: source_trust (user|agent|external); new_page=true — разрешить новую страницу; force=true — обойти проверку дублей"},
            },
            "required": ["target", "content", "rationale"],
        },
    },
    {
        "name": "memory_status",
        "description": "Статус: identity клиента, корни памяти, его write-каталоги и daily-файл",
        "inputSchema": {"type": "object", "properties": {}},
    },
]

# Сверяем типы верхнего уровня по опубликованной схеме до любых побочных эффектов.
_INPUTS = {tool["name"]: tool["inputSchema"]["properties"] for tool in MCP_TOOLS}
_JSON_TYPES = {"integer": int, "boolean": bool, "string": str, "array": list, "object": dict}

# ── MCP Protocol ───────────────────────────────────────────────────────────────

def handle_initialize(req: dict[str, Any]) -> dict[str, Any]:
    """Обрабатывает initialize request (JSON-RPC)."""
    return {
        "protocolVersion": "2024-11-05",
        "capabilities": {"tools": {}},
        "serverInfo": {"name": "mcp-memory", "version": "0.3.0"},
    }

def handle_list_tools(req: dict[str, Any]) -> dict[str, Any]:
    if PINNED_CLIENT_ID != "openclaw":
        return {"tools": MCP_TOOLS}

    tools = []
    for tool in MCP_TOOLS:
        if tool.get("name") != "memory_propose_update":
            tools.append(tool)
            continue
        openclaw_tool = tool.copy()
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

    if name not in TOOLS:
        return {"error": f"Unknown tool: {name}"}
    if PINNED_CLIENT_ID is None:
        return {"error": "MCP_MEMORY_CLIENT_ID is not set: client identity is required"}

    # Identity берётся только из env-пина: client_id из запроса отбрасывается,
    # чтобы клиент не мог самопровозгласить другую (например, openclaw).
    arguments = {key: value for key, value in arguments.items() if key != "client_id"}
    for key, value in arguments.items():
        spec = _INPUTS[name].get(key)
        if spec and type(value) is not _JSON_TYPES[spec["type"]]:
            return {"error": f"{key} must be of type {spec['type']}"}
    if name in IDENTITY_TOOLS:
        arguments["client_id"] = PINNED_CLIENT_ID

    try:
        if name == "memory_get" and "from" in arguments and "from_line" not in arguments:
            # JSON Schema оставляет историческое имя `from`, а Python-функция
            # принимает `from_line`, потому что `from` — ключевое слово языка.
            arguments["from_line"] = arguments.pop("from")
        return TOOLS[name](**arguments)
    except Exception as e:
        return {"error": str(e)}

def handle_request(req: dict[str, Any]) -> None:
    """Выполняем только запросы MCP с id, но не уведомления."""
    if not isinstance(req, dict) or req.get("jsonrpc") != "2.0" or not isinstance(req.get("method"), str):
        send_error(None, -32600, "Invalid Request")
        return
    req_id = req.get("id")
    if req_id is None:
        return
    if type(req_id) not in (str, int):
        send_error(None, -32600, "Invalid Request")
        return
    method = req["method"]
    if method == "initialize":
        send_response(req_id, handle_initialize(req))
    elif method == "ping":
        send_response(req_id, {})
    elif method == "tools/list":
        send_response(req_id, handle_list_tools(req))
    elif method == "tools/call":
        params = req.get("params")
        if (not isinstance(params, dict) or not isinstance(params.get("name"), str)
                or not isinstance(params.get("arguments", {}), dict)):
            send_error(req_id, -32602, "Expected a tool name and an arguments object")
            return
        result = handle_call_tool(req)
        send_response(req_id, {
            "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
            "isError": "error" in result,
        })
    else:
        send_error(req_id, -32601, f"Method not found: {method}")

# ── Main loop ──────────────────────────────────────────────────────────────────

def main() -> None:
    if PINNED_CLIENT_ID is None:
        logger.error("MCP_MEMORY_CLIENT_ID не задан: identity клиента обязательна (openclaw, claude, codex, external:<name>)")
        sys.exit(2)
    try:
        client_id_to_namespace(PINNED_CLIENT_ID)
    except ValueError as e:
        logger.error("MCP_MEMORY_CLIENT_ID=%s отклонён: %s", PINNED_CLIENT_ID, e)
        sys.exit(2)
    # Устанавливаем stdout на unbuffered
    sys.stdout.reconfigure(line_buffering=True)

    for line in sys.stdin:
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
