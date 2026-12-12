"""Hybrid RAG server (dense Ollama embeddings + BM25 RRF) for Thistle Notebook's Lab Wiki AI drawer.

Exposes:
- GET  /api/health   — liveness and indexed chunk count
- POST /api/chat     — SSE stream of sources, tokens, error, and done events
- POST /api/reindex  — atomically rebuilds the hybrid index from WIKI_EXPORT_DIR
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import time
import unicodedata
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Iterable, Literal, Sequence
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from wiki_inventory import (
    INVENTORY_SECTION,
    ITEM_ID,
    STORAGE_QUERY,
    _chunk_workbook_id,
    boxes_for_query,
    build_retrieval_query,
    has_explicit_workbook_request,
    in_inventory_scope,
    indexed_inventory_entities,
    inventory_hits,
    inventory_scope,
    matching_location_chunks,
    resolve_inventory_context,
    workbook_scope,
)
from wiki_owner import WIKI_ORIGIN, open_wiki, require_owner_enabled
from wiki_protocols import (
    ProtocolContext,
    ProtocolIndex,
    SOLUTION_PREP_QUERY,
    _in_protocol_scope,
    build_protocol_index,
    is_solution_prep_query,
    protocol_hits,
    resolve_protocol_context,
)
from wiki_sync_status import crawler_login_marker

try:
    import httpx
except ImportError:  # pragma: no cover - optional in pure-stdlib unit test environments
    httpx = None  # type: ignore[assignment]

try:
    import numpy as np
except ImportError:  # pragma: no cover - optional in pure-stdlib unit test environments
    np = None  # type: ignore[assignment]

try:
    from rank_bm25 import BM25Okapi
except ImportError:  # pragma: no cover - optional in pure-stdlib unit test environments
    BM25Okapi = None  # type: ignore[assignment]

logger = logging.getLogger("lab_wiki_rag")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

BASE_DIR = Path(__file__).resolve().parent


def _load_dotenv_file(path: Path) -> None:
    """Load KEY=VALUE pairs from a .env file without overriding existing environment variables."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def resolve_env_file(base_dir: Path = BASE_DIR) -> Path:
    custom = os.getenv("RAG_ENV_FILE", "").strip()
    return Path(custom) if custom else (base_dir / ".env")


_load_dotenv_file(resolve_env_file())

WIKI_BASE_URL = os.getenv("WIKI_BASE_URL", "https://www.wiki.ed.ac.uk").rstrip("/")
WIKI_EXPORT_DIR = Path(os.getenv("WIKI_EXPORT_DIR", str(BASE_DIR / "wiki_export")))
RAG_INDEX_DIR = Path(os.getenv("RAG_INDEX_DIR", str(BASE_DIR / "rag_index")))
LAB_TOKEN_FILE = Path(os.getenv("LAB_TOKEN_FILE", str(BASE_DIR / "lab_token.txt")))
WIKI_PAT_OWNER_USER_KEY = os.getenv("WIKI_PAT_OWNER_USER_KEY", "").strip()
CRAWLER_LOGIN_MARKER = crawler_login_marker(BASE_DIR)

OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
EMBED_MODEL = os.getenv("EMBED_MODEL", "bge-m3")
DEFAULT_LOCAL_MODEL = os.getenv("DEFAULT_LOCAL_MODEL", "qwen2.5:7b")
AUTO_COMPLEX_MODEL = os.getenv("OLLAMA_AUTO_COMPLEX_MODEL", "").strip()
AUTO_MODEL = "auto"
_SYNTHESIS_REQUEST = re.compile(
    r"\b(?:compare|contrast|reconcile|synthesi[sz]e|calculate|quantify|cross[- ]reference|trade[- ]offs?)\b",
    re.IGNORECASE,
)


def _parse_bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    low = raw.strip().lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off"):
        return False
    return default


try:
    OLLAMA_NUM_CTX = max(0, int(os.getenv("OLLAMA_NUM_CTX", "16384")))
except ValueError:
    OLLAMA_NUM_CTX = 16384
OLLAMA_THINK = _parse_bool_env("OLLAMA_THINK", False)


def _parse_optional_float_env(name: str) -> float | None:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return None
    try:
        value = float(raw.strip())
    except ValueError:
        return None
    return value if (value == value and value not in (float("inf"), float("-inf"))) else None


def _parse_optional_int_env(name: str) -> int | None:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return None
    try:
        return int(raw.strip())
    except ValueError:
        return None


OLLAMA_TEMPERATURE: float | None = _parse_optional_float_env("OLLAMA_TEMPERATURE")
OLLAMA_SEED: int | None = _parse_optional_int_env("OLLAMA_SEED")

try:
    MAX_CONCURRENT_LOCAL_CHATS = max(1, int(os.getenv("MAX_CONCURRENT_LOCAL_CHATS", "2")))
except ValueError:
    MAX_CONCURRENT_LOCAL_CHATS = 2
local_chat_semaphore = asyncio.Semaphore(MAX_CONCURRENT_LOCAL_CHATS)

try:
    SSE_KEEPALIVE_SECONDS = max(1.0, float(os.getenv("SSE_KEEPALIVE_SECONDS", "15")))
except ValueError:
    SSE_KEEPALIVE_SECONDS = 15.0

ELM_BASE_URL = os.getenv("ELM_BASE_URL", "https://elm.edina.ac.uk/api/v1").rstrip("/")
DEFAULT_ELM_MODEL = os.getenv("DEFAULT_ELM_MODEL", "Qwen/Qwen3.5-397B-A17B-FP8")

DEFAULT_ALLOWED_ORIGINS = (
    "https://actinomycetes.github.io,"
    "https://lab-wiki-rag.tagawa-lab.org,"
    "http://localhost:8000,"
    "http://127.0.0.1:8000,"
    "http://localhost:8765,"
    "http://127.0.0.1:8765"
)
ALLOWED_ORIGINS = [
    o.strip()
    for o in os.getenv("ALLOWED_ORIGINS", DEFAULT_ALLOWED_ORIGINS).split(",")
    if o.strip()
]

PLACEHOLDER_TOKENS = {
    "",
    "replace-with-strong-lab-secret",
    "changeme",
    "change-me",
    "your-token-here",
    "secret",
    "token",
}

SYSTEM_PROMPT_TEMPLATE = """You are the Lab Wiki Assistant for a biological research group.
Answer the researcher's question strictly using the Lab Wiki excerpts provided below.
- Preserve exact plasmid IDs, cell line names, strain identifiers, storage boxes, liquid nitrogen/freezer locations, concentrations, and protocol steps verbatim.
- Cite the relevant wiki page titles in your answer.
- For storage and orders, use inventory rows as evidence and cite the worksheet or page containing them. A storage entry alone does not establish experimental use or performance.
- When citing a cell line, plasmid, or strain database entry, include all relevant recorded fields from that row (such as ID, name, description/modifications, selection/medium, date/passage, storage locations, and notes/restrictions), not only the location codes.
- Keep batches and their recorded dates separate and preserve explicit restrictions on use.
- When asked to prepare stock or working solutions for multiple chemicals or for reagents from a previously discussed protocol, provide the preparation details (solvent, stock concentration, dilution/working concentration, and storage) for every referenced chemical found in the excerpts, and explicitly state if any chemical is not covered in the provided excerpts.
- Use the conversation history to resolve follow-up questions (such as continuing a stock database lookup or protocol/solution preparation). If a follow-up request is still ambiguous, ask a brief clarifying question rather than guessing from an unrelated document.
- If the provided excerpts do not contain the answer, say which information is missing from the retrieved excerpts. Do not infer that a record is absent from a worksheet, workbook, or the whole wiki.

Lab Wiki excerpts:
{context}
"""


# ---------------------------------------------------------------------------
# Authentication (fail-closed + constant-time comparison)
# ---------------------------------------------------------------------------

def is_placeholder_token(token: str) -> bool:
    return token.strip().lower() in PLACEHOLDER_TOKENS


def load_expected_token(
    env_token: str | None = None,
    token_file: Path | None = None,
) -> str:
    candidate = (os.getenv("LAB_ACCESS_TOKEN", "") if env_token is None else env_token).lstrip("\ufeff").strip()
    if not candidate:
        path = LAB_TOKEN_FILE if token_file is None else token_file
        if path.is_file():
            candidate = path.read_text(encoding="utf-8-sig").strip()
    if is_placeholder_token(candidate):
        return ""
    return candidate


def verify_bearer_token(authorization: str | None, expected_token: str) -> None:
    if is_placeholder_token(expected_token):
        raise HTTPException(
            status_code=503,
            detail="Server authentication token is not configured (set LAB_ACCESS_TOKEN or lab_token.txt).",
        )
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer authorization token.")
    provided = authorization[7:].strip()
    if not provided or not hmac.compare_digest(provided, expected_token):
        raise HTTPException(status_code=401, detail="Invalid lab access token.")


def verify_token(authorization: str | None = Header(default=None)) -> None:
    verify_bearer_token(authorization, load_expected_token())


# ---------------------------------------------------------------------------
# Text tokenization, frontmatter parsing, chunking, and prompt assembly
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(r"[^\W_](?:[^\W_]|[_.-])*")
_BM25_DASH_RE = re.compile(r"[\u2010-\u2015\u2212]")
_BM25_MICRO_RE = re.compile(r"[\u00b5\u03bc](?=(?:m|l|g|mol)\b)", re.I)
_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")


def tokenize_for_bm25(text: str) -> list[str]:
    """Tokenize text while keeping hyphenated/dotted biological & chemical IDs (e.g. pLV-123, MgCl₂, IFN-β, 10 µM) intact."""
    normalized = unicodedata.normalize("NFKC", text or "")
    normalized = _BM25_DASH_RE.sub("-", normalized)
    normalized = _BM25_MICRO_RE.sub("u", normalized).casefold()
    tokens: list[str] = []
    for tok in _TOKEN_RE.findall(normalized):
        clean = tok.strip("._-")
        if not clean:
            continue
        tokens.append(clean)
        if any(sep in clean for sep in ("-", "_", ".")):
            for part in re.split(r"[-_.]+", clean):
                if part and part != clean:
                    tokens.append(part)
            if "-" in clean:
                compact = clean.replace("-", "")
                if compact and compact != clean:
                    tokens.append(compact)
    return tokens


def parse_frontmatter(md_text: str) -> tuple[dict[str, str], str]:
    text = (md_text or "").lstrip("\ufeff")
    if not text.startswith("---"):
        return {}, text
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, text
    meta: dict[str, str] = {}
    end_idx = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end_idx = i
            break
        if ":" in lines[i]:
            k, v = lines[i].split(":", 1)
            meta[k.strip().lower()] = v.strip().strip('"').strip("'")
    if end_idx is None:
        return {}, text
    return meta, "\n".join(lines[end_idx + 1 :]).strip()


def _split_long_block(block: str, max_chars: int) -> list[str]:
    if len(block) <= max_chars:
        return [block]
    parts: list[str] = []
    cur_lines: list[str] = []
    cur_len = 0
    for line in block.splitlines():
        if len(line) > max_chars:
            if cur_lines:
                parts.append("\n".join(cur_lines))
                cur_lines, cur_len = [], 0
            for start in range(0, len(line), max_chars):
                parts.append(line[start : start + max_chars])
            continue
        added = len(line) + (1 if cur_lines else 0)
        if cur_lines and cur_len + added > max_chars:
            parts.append("\n".join(cur_lines))
            cur_lines = [line]
            cur_len = len(line)
        else:
            cur_lines.append(line)
            cur_len += added
    if cur_lines:
        parts.append("\n".join(cur_lines))
    return parts


_LEGACY_ID_PREFIX_RE = re.compile(r"^(\d+)_(.+)$")


def resolve_source_metadata(
    title: str,
    url: str,
    page_id: str = "",
    fallback_title: str = "",
    wiki_base_url: str | None = None,
) -> tuple[str, str, str]:
    """Normalize display title and synthesize a Confluence viewpage.action URL from numeric page IDs.

    ID precedence:
      1. Explicit `page_id` (e.g. frontmatter `id:`)
      2. Legacy `<page_id>_<title>` filename prefix from `fallback_title`
      3. Legacy `<page_id>_<title>` prefix on `title` ONLY when provenance (`fallback_title`) is
         unavailable and neither `page_id` nor `url` is set (e.g. enriching a previously persisted
         legacy chunk in `HybridIndex.load()`).
    """
    base = (WIKI_BASE_URL if wiki_base_url is None else wiki_base_url).rstrip("/")
    explicit_title = (title or "").strip()
    clean_url = (url or "").strip()
    clean_id = (page_id or "").strip()
    clean_fallback = (fallback_title or "").strip()

    fallback_match = _LEGACY_ID_PREFIX_RE.match(clean_fallback) if clean_fallback else None
    if not clean_id and fallback_match:
        clean_id = fallback_match.group(1)

    if explicit_title:
        clean_title = explicit_title
        if not clean_fallback and not clean_url and not clean_id:
            title_match = _LEGACY_ID_PREFIX_RE.match(clean_title)
            if title_match:
                clean_id = title_match.group(1)
                clean_title = title_match.group(2).strip() or clean_title
    elif fallback_match:
        clean_title = fallback_match.group(2).strip() or clean_fallback
    else:
        clean_title = clean_fallback or "Untitled Wiki Page"

    if not clean_url and clean_id.isdigit() and base:
        clean_url = f"{base}/pages/viewpage.action?pageId={clean_id}"

    return clean_title, clean_url, clean_id


def parse_and_chunk_markdown(
    md_text: str,
    fallback_title: str = "Untitled Wiki Page",
    max_chars: int = 1400,
    overlap_chars: int = 200,
    wiki_base_url: str | None = None,
) -> list[dict[str, str]]:
    """Parse frontmatter + headings and split into bounded, progress-safe chunks."""
    if max_chars < 100:
        raise ValueError("max_chars must be >= 100")
    safe_overlap = max(0, min(overlap_chars, max_chars // 2))
    meta, body = parse_frontmatter(md_text)
    title, url, source_id = resolve_source_metadata(
        title=meta.get("title", ""),
        url=meta.get("url", ""),
        page_id=meta.get("id", ""),
        fallback_title=fallback_title,
        wiki_base_url=wiki_base_url,
    )

    sections: list[tuple[str, list[str]]] = []
    current_section = "Overview"
    current_lines: list[str] = []

    for line in body.splitlines():
        m = _HEADING_RE.match(line)
        if m:
            if current_lines:
                sections.append((current_section, current_lines))
            current_section = m.group(2).strip()
            current_lines = []
        else:
            current_lines.append(line)
    if current_lines:
        sections.append((current_section, current_lines))

    chunks: list[dict[str, str]] = []
    for section, lines in sections:
        section_text = "\n".join(lines).strip()
        if not section_text:
            continue
        raw_blocks = [b.strip() for b in re.split(r"\n{2,}", section_text) if b.strip()]
        is_inventory_section = section.startswith(INVENTORY_SECTION)
        blocks: list[str] = []
        for blk in raw_blocks:
            if is_inventory_section:
                if len(blk) <= max_chars:
                    blocks.append(blk)
                else:
                    # Keep complete Item lines intact rather than silently dropping oversized inventory blocks.
                    cur = ""
                    for row in blk.splitlines():
                        row = row.strip()
                        if not row:
                            continue
                        if len(row) > max_chars:
                            if cur:
                                blocks.append(cur)
                                cur = ""
                            blocks.extend(_split_long_block(row, max_chars))
                            continue
                        cand = f"{cur}\n{row}" if cur else row
                        if len(cand) <= max_chars:
                            cur = cand
                        else:
                            if cur:
                                blocks.append(cur)
                            cur = row
                    if cur:
                        blocks.append(cur)
            else:
                blocks.extend(_split_long_block(blk, max_chars))

        buf = ""
        for blk in blocks:
            candidate = f"{buf}\n\n{blk}" if buf else blk
            if len(candidate) <= max_chars:
                buf = candidate
                continue
            if buf:
                chunks.append(
                    {
                        "title": title,
                        "url": url,
                        "section": section,
                        "text": f"# {title} — {section}\n{buf}",
                    }
                )
                tail = "" if is_inventory_section else (buf[-safe_overlap:].lstrip() if safe_overlap > 0 else "")
                if tail and len(tail) + 2 + len(blk) <= max_chars:
                    buf = f"{tail}\n\n{blk}"
                else:
                    buf = blk
            else:
                buf = blk
        if buf:
            chunks.append(
                {
                    "title": title,
                    "url": url,
                    "section": section,
                    "text": f"# {title} — {section}\n{buf}",
                }
            )
    relationship = {
        key: meta[key]
        for key in ("parent_id", "inventory_scopes", "protocol_scopes", "ancestor_ids", "attachment_version")
        if meta.get(key)
    }
    if source_id:
        for chunk in chunks:
            chunk.update(relationship, source_id=source_id)
    return chunks


def build_chat_messages(
    system_prompt: str,
    history: Sequence[dict[str, str] | Any],
    query: str,
    max_history: int = 10,
) -> list[dict[str, str]]:
    """Build LLM message list, keeping only user/assistant history and ending with role='user'."""
    messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    for item in list(history)[-max_history:]:
        role = item.get("role") if isinstance(item, dict) else getattr(item, "role", None)
        content = item.get("content") if isinstance(item, dict) else getattr(item, "content", "")
        if role in ("user", "assistant") and str(content).strip():
            messages.append({"role": role, "content": str(content)})
    messages.append({"role": "user", "content": str(query)})
    return messages


def fuse_rrf_rankings(
    dense_order: Sequence[int],
    sparse_order: Sequence[int],
    top_k: int,
    k_rrf: int = 60,
) -> list[int]:
    """Reciprocal Rank Fusion over two candidate index rankings."""
    scores: dict[int, float] = {}
    for rank, idx in enumerate(dense_order):
        scores[idx] = scores.get(idx, 0.0) + 1.0 / (k_rrf + rank + 1)
    for rank, idx in enumerate(sparse_order):
        scores[idx] = scores.get(idx, 0.0) + 1.0 / (k_rrf + rank + 1)
    return [idx for idx, _ in sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:top_k]]


# ---------------------------------------------------------------------------
# Embeddings & Hybrid Index (atomic hot-reload)
# ---------------------------------------------------------------------------

def normalize_embeddings(vectors: Any) -> Any:
    """L2-normalize a 2D matrix of embeddings (NumPy array or nested Python floats), preserving zero rows."""
    if np is not None:
        arr = np.asarray(vectors, dtype=np.float32)
        if arr.ndim == 2 and arr.shape[0] > 0:
            norms = np.linalg.norm(arr, axis=1, keepdims=True)
            norms = np.where(norms > 0, norms, 1.0)
            arr = arr / norms
        return arr
    out: list[list[float]] = []
    for row in vectors:
        vals = [float(x) for x in row]
        norm = sum(x * x for x in vals) ** 0.5
        out.append([x / norm for x in vals] if norm > 0 else vals)
    return out


def ollama_trust_env() -> bool:
    return urlsplit(OLLAMA_BASE_URL).hostname not in {"localhost", "127.0.0.1", "::1"}


async def get_embeddings(texts: Sequence[str], batch_size: int = 32) -> Any:
    if httpx is None or np is None:
        raise RuntimeError("httpx and numpy are required to compute embeddings.")
    vectors: list[list[float]] = []
    async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=10.0), trust_env=ollama_trust_env()) as client:
        for i in range(0, len(texts), batch_size):
            batch = list(texts[i : i + batch_size])
            res = await client.post(
                f"{OLLAMA_BASE_URL}/api/embed",
                json={"model": EMBED_MODEL, "input": batch},
            )
            res.raise_for_status()
            data = res.json()
            embs = data.get("embeddings")
            if not isinstance(embs, list) or len(embs) != len(batch):
                raise RuntimeError("Unexpected response shape from Ollama /api/embed.")
            vectors.extend(embs)
    return normalize_embeddings(vectors)


def _embedding_dim(embeddings: Any) -> int:
    if embeddings is None:
        return 0
    if hasattr(embeddings, "shape"):
        shape = embeddings.shape
        return int(shape[1]) if len(shape) == 2 and shape[0] > 0 else 0
    if isinstance(embeddings, Sequence) and len(embeddings) > 0:
        first = embeddings[0]
        return len(first) if isinstance(first, Sequence) else 0
    return 0


@dataclass(frozen=True)
class IndexState:
    chunks: list[dict[str, str]]
    embeddings: Any
    bm25: Any
    embed_model: str = ""
    embedding_dim: int = 0
    from_disk: bool = False
    inventory_entities: frozenset[str] | None = None
    protocol_index: ProtocolIndex | None = None

    def __post_init__(self) -> None:
        if self.inventory_entities is None:
            object.__setattr__(self, "inventory_entities", indexed_inventory_entities(self.chunks))
        if self.protocol_index is None:
            object.__setattr__(self, "protocol_index", build_protocol_index(self.chunks))


def _chunk_text_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


class HybridIndex:
    """In-memory hybrid dense + BM25 index with atomic swap and model/dimension-safe incremental reuse."""

    def __init__(
        self,
        index_dir: Path = RAG_INDEX_DIR,
        export_dir: Path = WIKI_EXPORT_DIR,
        embed_model: str | None = None,
    ) -> None:
        self.index_dir = Path(index_dir)
        self.export_dir = Path(export_dir)
        self._embed_model_override = embed_model
        self._state = IndexState(chunks=[], embeddings=None, bm25=None)
        self._lock = asyncio.Lock()
        self._building = False
        self.last_build_stats: dict[str, int] = {"total": 0, "reused": 0, "embedded": 0}

    def _active_embed_model(self, explicit: str | None = None) -> str:
        if explicit is not None:
            return str(explicit).strip()
        if self._embed_model_override is not None:
            return str(self._embed_model_override).strip()
        return str(EMBED_MODEL).strip()

    @property
    def chunk_count(self) -> int:
        return len(self._state.chunks)

    @property
    def is_building(self) -> bool:
        return self._building

    def _write_json_atomic(self, path: Path, data: Any) -> None:
        tmp = path.with_name(f".{path.name}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)

    def _resolve_active_dir(self) -> Path | None:
        pointer_path = self.index_dir / "current.json"
        if pointer_path.is_file():
            try:
                pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
                rel = str((pointer or {}).get("path") or "").strip()
                if not rel:
                    return None
                root = self.index_dir.resolve()
                target = (self.index_dir / rel).resolve()
                if not target.is_relative_to(root) or not target.is_dir():
                    logger.warning("Index pointer %s targets missing/invalid directory %s.", pointer_path, rel)
                    return None
                return target
            except Exception as exc:
                logger.warning("Corrupt index pointer %s: %s", pointer_path, exc)
                return None
        # Legacy flat-layout fallback (before first versioned rebuild)
        return self.index_dir if (self.index_dir / "index_meta.json").is_file() else None

    def _publish_generation(
        self,
        chunks: list[dict[str, str]],
        embeddings: Any,
        embed_model: str,
        embedding_dim: int,
    ) -> str:
        """Write all artifacts into an immutable generation dir and switch current.json atomically last."""
        gen_id = f"gen_{time.time_ns()}_{uuid.uuid4().hex[:8]}"
        gens_root = self.index_dir / "generations"
        gen_dir = gens_root / gen_id
        gen_dir.mkdir(parents=True, exist_ok=True)
        try:
            self._write_json_atomic(gen_dir / "index_meta.json", chunks)
            emb_filename = ""
            if chunks:
                if np is not None:
                    np.save(gen_dir / "embeddings.npy", embeddings)
                    emb_filename = "embeddings.npy"
                else:
                    self._write_json_atomic(gen_dir / "embeddings.json", embeddings)
                    emb_filename = "embeddings.json"
            self._write_json_atomic(
                gen_dir / "index_info.json",
                {
                    "generation": gen_id,
                    "embed_model": embed_model,
                    "embedding_dim": embedding_dim,
                    "chunk_count": len(chunks),
                    "embeddings_file": emb_filename,
                },
            )
            # Switch generation pointer ONLY after all files in gen_dir succeed
            self._write_json_atomic(
                self.index_dir / "current.json",
                {"generation": gen_id, "path": f"generations/{gen_id}"},
            )
        except Exception:
            shutil.rmtree(gen_dir, ignore_errors=True)
            raise

        # Best-effort cleanup of superseded generation directories
        for sibling in gens_root.iterdir():
            if sibling.is_dir() and sibling.name != gen_id:
                shutil.rmtree(sibling, ignore_errors=True)
        return gen_id

    def load(self) -> int:
        active_dir = self._resolve_active_dir()
        if active_dir is None:
            logger.info("No prebuilt index found in %s; starting empty.", self.index_dir)
            self._state = IndexState(chunks=[], embeddings=None, bm25=None)
            return 0

        meta_path = active_dir / "index_meta.json"
        info_path = active_dir / "index_info.json"
        emb_npy = active_dir / "embeddings.npy"
        emb_json = active_dir / "embeddings.json"

        if not meta_path.is_file():
            logger.info("No index_meta.json in %s; starting empty.", active_dir)
            self._state = IndexState(chunks=[], embeddings=None, bm25=None)
            return 0

        chunks = json.loads(meta_path.read_text(encoding="utf-8"))
        info: dict[str, Any] = {}
        if info_path.is_file():
            try:
                loaded_info = json.loads(info_path.read_text(encoding="utf-8"))
                if isinstance(loaded_info, dict):
                    info = loaded_info
            except Exception:
                info = {}

        persisted_model = str(info.get("embed_model") or "").strip()
        persisted_dim = int(info.get("embedding_dim") or 0)

        if not chunks:
            self._state = IndexState(
                chunks=[],
                embeddings=None,
                bm25=None,
                embed_model=persisted_model,
                embedding_dim=0,
                from_disk=True,
            )
            logger.info("Loaded empty wiki index generation from %s.", active_dir)
            return 0

        embeddings: Any = None
        if np is not None and emb_npy.is_file():
            embeddings = normalize_embeddings(np.load(emb_npy))
        elif emb_json.is_file():
            embeddings = normalize_embeddings(json.loads(emb_json.read_text(encoding="utf-8")))
        else:
            logger.info("No compatible embeddings file found in %s; starting empty.", active_dir)
            self._state = IndexState(chunks=[], embeddings=None, bm25=None)
            return 0

        if len(chunks) != len(embeddings):
            logger.warning(
                "Index mismatch (%d chunks vs %d embeddings); ignoring corrupt index.",
                len(chunks),
                len(embeddings),
            )
            self._state = IndexState(chunks=[], embeddings=None, bm25=None)
            return 0

        actual_dim = _embedding_dim(embeddings)
        if persisted_dim > 0 and actual_dim != persisted_dim:
            logger.warning(
                "Index dimension mismatch (metadata=%d vs embeddings=%d); ignoring corrupt index.",
                persisted_dim,
                actual_dim,
            )
            self._state = IndexState(chunks=[], embeddings=None, bm25=None)
            return 0

        # Enrich legacy chunks that lack a URL (e.g. pre-frontmatter <page_id>_<Title> exports)
        enriched_chunks: list[dict[str, str]] = []
        for ch in chunks:
            if not (ch.get("url") or "").strip():
                fixed_title, fixed_url, _ = resolve_source_metadata(
                    title=ch.get("title", ""),
                    url=ch.get("url", ""),
                    page_id=ch.get("id", ""),
                )
                if fixed_url or fixed_title != ch.get("title", ""):
                    ch = {**ch, "title": fixed_title, "url": fixed_url}
            enriched_chunks.append(ch)
        chunks = enriched_chunks

        tokenized = [tokenize_for_bm25(c.get("text", "")) for c in chunks]
        bm25 = BM25Okapi(tokenized) if BM25Okapi is not None and chunks else None
        self._state = IndexState(
            chunks=chunks,
            embeddings=embeddings,
            bm25=bm25,
            embed_model=persisted_model,
            embedding_dim=actual_dim,
            from_disk=True,
        )
        logger.info(
            "Loaded %d indexed wiki chunks from %s (embed_model=%s, dim=%d).",
            len(chunks),
            active_dir,
            persisted_model or "unknown",
            actual_dim,
        )
        return len(chunks)

    def _collect_export_chunks(self) -> list[dict[str, str]]:
        """Read and chunk export_dir markdown files, preferring frontmatter files when a page ID duplicates."""
        if not self.export_dir.is_dir():
            return []

        selected_by_id: dict[str, tuple[int, Path, str]] = {}
        passthrough: list[tuple[Path, str]] = []
        skipped_dups = 0

        for md_path in sorted(self.export_dir.rglob("*.md")):
            text = md_path.read_text(encoding="utf-8-sig")
            meta, _body = parse_frontmatter(text)
            _title, _url, page_id = resolve_source_metadata(
                title=meta.get("title", ""),
                url=meta.get("url", ""),
                page_id=meta.get("id", ""),
                fallback_title=md_path.stem,
            )
            if page_id and page_id.isdigit():
                # Higher score wins: explicit frontmatter url (4) + id (2) + title (1)
                quality = (
                    (4 if meta.get("url") else 0)
                    + (2 if meta.get("id") else 0)
                    + (1 if meta.get("title") else 0)
                )
                prev = selected_by_id.get(page_id)
                if prev is None:
                    selected_by_id[page_id] = (quality, md_path, text)
                elif quality > prev[0]:
                    selected_by_id[page_id] = (quality, md_path, text)
                    skipped_dups += 1
                else:
                    skipped_dups += 1
            else:
                passthrough.append((md_path, text))

        if skipped_dups:
            logger.info("Skipped %d duplicate legacy export file(s) superseded by frontmatter pages.", skipped_dups)

        ordered_files = sorted(
            [(p, t) for (_q, p, t) in selected_by_id.values()] + passthrough,
            key=lambda pair: str(pair[0]),
        )
        chunks: list[dict[str, str]] = []
        for md_path, text in ordered_files:
            chunks.extend(parse_and_chunk_markdown(text, fallback_title=md_path.stem))
        return chunks

    @asynccontextmanager
    async def _building_guard(self) -> AsyncIterator[None]:
        async with self._lock:
            self._building = True
            try:
                yield
            finally:
                self._building = False

    async def build(
        self,
        embed_fn: Callable[[Sequence[str]], Any] = get_embeddings,
        embed_model: str | None = None,
    ) -> int:
        async with self._building_guard():
            target_model = self._active_embed_model(embed_model)
            chunks = await asyncio.to_thread(self._collect_export_chunks)

            self.index_dir.mkdir(parents=True, exist_ok=True)

            if not chunks:
                # Publish empty generation atomically so a restart cannot resurrect previous chunks
                await asyncio.to_thread(
                    self._publish_generation,
                    chunks=[],
                    embeddings=None,
                    embed_model=target_model,
                    embedding_dim=0,
                )
                self._state = IndexState(
                    chunks=[],
                    embeddings=None,
                    bm25=None,
                    embed_model=target_model,
                    embedding_dim=0,
                    from_disk=False,
                )
                self.last_build_stats = {"total": 0, "reused": 0, "embedded": 0}
                logger.info("Indexed 0 wiki chunks (empty generation published).")
                return 0

            # Build SHA-256 lookup from the currently loaded state only when embed_model and dim match
            prev = self._state
            cached_by_hash: dict[str, Any] = {}
            cache_compatible = (
                prev.embeddings is not None
                and len(prev.chunks) == len(prev.embeddings)
                and prev.embedding_dim > 0
                and bool(prev.embed_model)
                and prev.embed_model == target_model
            )
            if cache_compatible:
                for prev_chunk, prev_vec in zip(prev.chunks, prev.embeddings):
                    h = _chunk_text_hash(prev_chunk.get("text", ""))
                    if h not in cached_by_hash:
                        cached_by_hash[h] = prev_vec

            chunk_hashes = [_chunk_text_hash(c["text"]) for c in chunks]
            unique_text_by_hash: dict[str, str] = {}
            for ch, h in zip(chunks, chunk_hashes):
                if h not in unique_text_by_hash:
                    unique_text_by_hash[h] = ch["text"]

            missing_hashes: list[str] = []
            missing_texts: list[str] = []
            seen_missing: set[str] = set()
            reused_count = 0
            for ch, h in zip(chunks, chunk_hashes):
                if h in cached_by_hash:
                    reused_count += 1
                elif h not in seen_missing:
                    seen_missing.add(h)
                    missing_hashes.append(h)
                    missing_texts.append(ch["text"])

            embedded_count = 0
            if missing_texts:
                fresh_embs = normalize_embeddings(await embed_fn(missing_texts))
                fresh_dim = _embedding_dim(fresh_embs)
                if cache_compatible and fresh_dim != prev.embedding_dim:
                    logger.warning(
                        "Embedding dimension changed (%d -> %d); discarding cached vectors and rebuilding all chunks.",
                        prev.embedding_dim,
                        fresh_dim,
                    )
                    cached_by_hash = {}
                    for h, vec in zip(missing_hashes, fresh_embs):
                        cached_by_hash[h] = vec
                    embedded_count = len(missing_texts)
                    remaining_hashes = [h for h in unique_text_by_hash if h not in cached_by_hash]
                    if remaining_hashes:
                        rem_embs = normalize_embeddings(
                            await embed_fn([unique_text_by_hash[h] for h in remaining_hashes])
                        )
                        for h, vec in zip(remaining_hashes, rem_embs):
                            cached_by_hash[h] = vec
                        embedded_count += len(remaining_hashes)
                    reused_count = 0
                else:
                    for h, vec in zip(missing_hashes, fresh_embs):
                        cached_by_hash[h] = vec
                    embedded_count = len(missing_texts)
            elif cache_compatible and prev.from_disk:
                # After loading from disk with 100% cache hit, verify live embed_fn dimension with a 1-chunk probe
                probe_hash = chunk_hashes[0]
                probe_embs = normalize_embeddings(await embed_fn([unique_text_by_hash[probe_hash]]))
                probe_dim = _embedding_dim(probe_embs)
                if probe_dim != prev.embedding_dim:
                    logger.warning(
                        "Post-load embedding dimension changed (%d -> %d); rebuilding all chunks.",
                        prev.embedding_dim,
                        probe_dim,
                    )
                    cached_by_hash = {probe_hash: probe_embs[0]}
                    embedded_count = 1
                    remaining_hashes = [h for h in unique_text_by_hash if h != probe_hash]
                    if remaining_hashes:
                        rem_embs = normalize_embeddings(
                            await embed_fn([unique_text_by_hash[h] for h in remaining_hashes])
                        )
                        for h, vec in zip(remaining_hashes, rem_embs):
                            cached_by_hash[h] = vec
                        embedded_count += len(remaining_hashes)
                    reused_count = 0

            ordered_rows = [cached_by_hash[h] for h in chunk_hashes]
            embeddings = normalize_embeddings(ordered_rows)
            final_dim = _embedding_dim(embeddings)

            def _build_bm25_and_publish() -> Any:
                tokenized = [tokenize_for_bm25(c["text"]) for c in chunks]
                built_bm25 = BM25Okapi(tokenized) if BM25Okapi is not None else None
                self._publish_generation(
                    chunks=chunks,
                    embeddings=embeddings,
                    embed_model=target_model,
                    embedding_dim=final_dim,
                )
                return built_bm25

            bm25 = await asyncio.to_thread(_build_bm25_and_publish)

            # Single atomic swap so concurrent search() calls never see mismatched arrays
            self._state = IndexState(
                chunks=chunks,
                embeddings=embeddings,
                bm25=bm25,
                embed_model=target_model,
                embedding_dim=final_dim,
                from_disk=False,
            )
            self.last_build_stats = {
                "total": len(chunks),
                "reused": reused_count,
                "embedded": embedded_count,
            }
            logger.info(
                "Indexed %d wiki chunks (%d reused, %d newly embedded, model=%s, dim=%d).",
                len(chunks),
                reused_count,
                embedded_count,
                target_model,
                final_dim,
            )
            return len(chunks)

    def resolve_inventory(self, query, history=(), *, snapshot: IndexState | None = None):
        state = self._state if snapshot is None else snapshot
        return resolve_inventory_context(
            query,
            history,
            state.chunks,
            indexed_entities=state.inventory_entities,
        )

    def resolve_protocol(self, query, history=(), *, inventory_scope=None, snapshot: IndexState | None = None):
        state = self._state if snapshot is None else snapshot
        return resolve_protocol_context(
            query,
            history,
            state.chunks,
            protocol_index=state.protocol_index,
            inventory_scope=inventory_scope,
        )

    def inventory_boxes(self, query, *, scope=None, snapshot: IndexState | None = None):
        state = self._state if snapshot is None else snapshot
        return boxes_for_query(query, state.chunks, scope=scope)

    async def search(
        self,
        query: str,
        top_k: int = 8,
        embed_fn: Callable[[Sequence[str]], Any] = get_embeddings,
        *,
        scope: set[str] | None = None,
        snapshot: IndexState | None = None,
        protocol_context: ProtocolContext | None = None,
        exhaustive: bool = False,
    ) -> list[dict[str, str]]:
        # Snapshot immutable state BEFORE any await so concurrent reindexing cannot desync indices
        state = self._state if snapshot is None else snapshot
        if not state.chunks:
            return []

        n = len(state.chunks)
        result_limit = n if exhaustive else top_k
        pool = n if exhaustive else min(n, max(top_k * 4, 24))
        dense_scores = None
        dense_order: list[int] = []
        sparse_order: list[int] = []
        bm25_scores = None

        if state.embeddings is not None:
            q_embs = await embed_fn([query])
            if np is not None:
                emb_matrix = np.asarray(state.embeddings, dtype=np.float32)
                q_vec = np.asarray(q_embs[0], dtype=np.float32)
                if emb_matrix.ndim == 2 and q_vec.ndim == 1 and emb_matrix.shape[1] != q_vec.shape[0]:
                    raise RuntimeError(
                        f"Embedding dimension mismatch (index={emb_matrix.shape[1]}, query={q_vec.shape[0]}); run POST /api/reindex."
                    )
                dense_scores = emb_matrix @ q_vec
                dense_order = [int(i) for i in np.argsort(dense_scores)[::-1][:pool]]
            else:
                q_vec = q_embs[0]
                index_dim = _embedding_dim(state.embeddings)
                if index_dim and len(q_vec) != index_dim:
                    raise RuntimeError(
                        f"Embedding dimension mismatch (index={index_dim}, query={len(q_vec)}); run POST /api/reindex."
                    )
                dense_scores = [sum(a * b for a, b in zip(row, q_vec)) for row in state.embeddings]
                dense_order = sorted(range(n), key=lambda idx: dense_scores[idx], reverse=True)[:pool]

        if state.bm25 is not None:
            q_tokens = tokenize_for_bm25(query)
            bm25_scores = state.bm25.get_scores(q_tokens)
            ranked = sorted(range(n), key=lambda idx: bm25_scores[idx], reverse=True)
            sparse_order = [idx for idx in ranked[:pool] if bm25_scores[idx] > 0]

        def _scoped_rankings(allowed_indices: list[int]) -> tuple[list[int], list[int]]:
            scoped_dense = (
                sorted(allowed_indices, key=lambda idx: float(dense_scores[idx]), reverse=True)[:pool]
                if dense_scores is not None
                else []
            )
            scoped_sparse = (
                [
                    idx
                    for idx in sorted(allowed_indices, key=lambda idx: bm25_scores[idx], reverse=True)[:pool]
                    if bm25_scores[idx] > 0
                ]
                if bm25_scores is not None
                else []
            )
            return scoped_dense, scoped_sparse

        resolved_scope = inventory_scope(query, state.chunks) if scope is None else scope
        explicit_workbook_request = has_explicit_workbook_request(query)
        if explicit_workbook_request:
            wb_scope = workbook_scope(query, state.chunks)
            if not wb_scope:
                return []

            def wb_belongs(index):
                return _chunk_workbook_id(state.chunks[index]) in wb_scope

            inventory = [
                i for i in inventory_hits(query, state.chunks, bm25_scores, result_limit, scope=wb_scope)
                if wb_belongs(i)
            ]
            fallback_wb = [i for i in range(n) if wb_belongs(i)]
            dense_wb, sparse_wb = _scoped_rankings(fallback_wb)
            general_wb = (
                fuse_rrf_rankings(dense_wb, sparse_wb, top_k=result_limit)
                if dense_wb or sparse_wb
                else fallback_wb[:result_limit]
            )
            candidates = [*inventory, *general_wb, *fallback_wb]
            top_indices = list(dict.fromkeys(candidates))[:result_limit]
            return [state.chunks[i] for i in top_indices]

        proto_index = state.protocol_index or build_protocol_index(state.chunks)
        proto_ctx = (
            protocol_context
            if protocol_context is not None
            else resolve_protocol_context(
                query,
                (),
                state.chunks,
                protocol_index=proto_index,
                inventory_scope=resolved_scope,
            )
        )

        # Suppress accidental inventory reservation (e.g. "prepare a 10 mM stock of Reagent-X")
        # when the query is a solution-preparation request without explicit storage/database/ID cues.
        skip_inventory = (
            proto_ctx.mode == "solution_prep"
            and not resolved_scope
            and not ITEM_ID.search(query)
            and not STORAGE_QUERY.search(query)
            and not re.search(r"\b(?:databases?|inventory|purchased|order\s+requests?|freezer|box(?:es)?|rack|slots?|vials?)\b", query, re.I)
        )
        inventory_limit = max(1, top_k // 2)
        inventory = (
            []
            if skip_inventory
            else inventory_hits(query, state.chunks, bm25_scores, n if exhaustive else inventory_limit, scope=resolved_scope)
        )

        if proto_ctx.scope:
            proto_limit = top_k
        elif proto_ctx.include_safety:
            # Let COSHH / Health & Safety documents rank #1 via general RRF on explicit safety queries.
            proto_limit = 0
        elif proto_ctx.mode == "solution_prep":
            proto_limit = min(top_k, max(2, (top_k * 2) // 3))
        else:
            proto_limit = max(1, top_k // 2)
        protocols = protocol_hits(
            query,
            state.chunks,
            bm25_scores,
            dense_order,
            n if exhaustive else proto_limit,
            protocol_index=proto_index,
            context=proto_ctx,
        )
        allowed_indices: list[int] | None = None
        if resolved_scope is not None:
            def belongs(index):
                chunk = state.chunks[index]
                return not chunk.get("inventory_scopes") or in_inventory_scope(chunk, resolved_scope)

            allowed_indices = [i for i in range(n) if belongs(i)]
        if proto_ctx.scope:
            def proto_belongs(index):
                return index in proto_index.protocol_chunks and _in_protocol_scope(
                    state.chunks[index],
                    proto_ctx.scope,
                    eligible_ids=proto_index.chunk_eligible_ids.get(index),
                )

            inventory = [i for i in inventory if proto_belongs(i)]
            base_indices = range(n) if allowed_indices is None else allowed_indices
            allowed_indices = [i for i in base_indices if proto_belongs(i)]

        if allowed_indices is not None:
            dense_order, sparse_order = _scoped_rankings(allowed_indices)
            fallback = iter(allowed_indices)
        else:
            fallback = iter(range(n))
        general = (fuse_rrf_rankings(dense_order, sparse_order, top_k=result_limit)
                   if dense_order or sparse_order else list(islice(fallback, result_limit)))
        if proto_ctx.mode == "solution_prep" and not proto_ctx.include_safety and proto_index.safety_chunks:
            general = [i for i in general if i not in proto_index.safety_chunks] + [
                i for i in general if i in proto_index.safety_chunks
            ]
        # Retain the normal reservations while making additional matches available
        # to callers that must filter ranked candidates by live access.
        inv_slots = inventory_limit
        proto_slots = proto_limit
        if not resolved_scope and not proto_ctx.scope and inventory and protocols:
            combined_cap = max(1, top_k - 2)
            if inv_slots + proto_slots > combined_cap:
                inv_slots = max(1, combined_cap // 2)
                proto_slots = max(0, combined_cap - inv_slots)
        candidates = [
            *inventory[:inv_slots], *protocols[:proto_slots], *general,
            *inventory[inv_slots:], *protocols[proto_slots:],
        ]
        top_indices = list(dict.fromkeys(candidates))[:result_limit]
        return [state.chunks[i] for i in top_indices]


# ---------------------------------------------------------------------------
# Upstream LLM streaming (Ollama + ELM proxy)
# ---------------------------------------------------------------------------

async def stream_with_semaphore(
    stream_factory: Callable[[], AsyncIterator[str]],
    semaphore: asyncio.Semaphore,
) -> AsyncIterator[str]:
    """Limit concurrent local LLM generations; always releases slot on completion, error, or disconnect."""
    async with semaphore:
        async for token in stream_factory():
            yield token


async def iter_with_keepalive(
    stream: AsyncIterator[str],
    interval: float = SSE_KEEPALIVE_SECONDS,
) -> AsyncIterator[str | None]:
    """Yield tokens from `stream`, emitting `None` every `interval` seconds while upstream is silent.

    Uses a background producer task + asyncio.Queue so heartbeat timeouts never cancel the upstream
    HTTP stream; closing/cancelling the consumer cleanly cancels the producer and releases resources.
    """
    queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue(maxsize=256)
    closed = False

    async def _produce() -> None:
        try:
            async for token in stream:
                if closed:
                    return
                await queue.put(("token", token))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not closed:
                await queue.put(("error", exc))
        else:
            if not closed:
                await queue.put(("done", None))
        finally:
            aclose = getattr(stream, "aclose", None)
            if callable(aclose):
                await aclose()

    producer = asyncio.create_task(_produce())
    try:
        while True:
            try:
                kind, payload = await asyncio.wait_for(queue.get(), timeout=interval)
            except asyncio.TimeoutError:
                yield None
                continue
            if kind == "token":
                yield payload
            elif kind == "error":
                raise payload
            else:
                break
    finally:
        closed = True
        if not producer.done():
            producer.cancel()
            await asyncio.gather(producer, return_exceptions=True)


def build_ollama_chat_payload(
    messages: list[dict[str, str]],
    model: str,
    *,
    num_ctx: int | None = None,
    think: bool | None = None,
    include_think: bool = True,
    temperature: float | None = None,
    seed: int | None = None,
) -> dict[str, Any]:
    """Build an Ollama /api/chat streaming payload with explicit context length, sampling, and thinking control."""
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": True,
    }
    if include_think:
        payload["think"] = OLLAMA_THINK if think is None else bool(think)
    options: dict[str, Any] = {}
    effective_ctx = OLLAMA_NUM_CTX if num_ctx is None else max(0, int(num_ctx))
    if effective_ctx > 0:
        options["num_ctx"] = effective_ctx
    effective_temp = (
        temperature
        if temperature is not None
        else (OLLAMA_TEMPERATURE if OLLAMA_TEMPERATURE is not None else _parse_optional_float_env("OLLAMA_TEMPERATURE"))
    )
    if effective_temp is not None:
        options["temperature"] = float(effective_temp)
    effective_seed = (
        seed
        if seed is not None
        else (OLLAMA_SEED if OLLAMA_SEED is not None else _parse_optional_int_env("OLLAMA_SEED"))
    )
    if effective_seed is not None:
        options["seed"] = int(effective_seed)
    if options:
        payload["options"] = options
    return payload


async def _stream_ollama_raw(messages: list[dict[str, str]], model: str) -> AsyncIterator[str]:
    if httpx is None:
        raise RuntimeError("httpx is required for Ollama streaming.")
    async with httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=10.0), trust_env=ollama_trust_env()) as client:
        for attempt_include_think in (True, False):
            payload = build_ollama_chat_payload(
                messages,
                model,
                include_think=attempt_include_think,
            )
            async with client.stream(
                "POST",
                f"{OLLAMA_BASE_URL}/api/chat",
                json=payload,
            ) as res:
                if res.status_code >= 400:
                    body = (await res.aread()).decode("utf-8", errors="replace")[:300]
                    if (
                        attempt_include_think
                        and res.status_code == 400
                        and "think" in body.lower()
                    ):
                        logger.info(
                            "Ollama model %s rejected 'think' option (%s); retrying without 'think'.",
                            model,
                            body.strip(),
                        )
                        continue
                    logger.warning("Ollama /api/chat failed with HTTP %d for model %s", res.status_code, model)
                    raise RuntimeError(f"Local model request failed with HTTP {res.status_code}.")
                async for line in res.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    content = data.get("message", {}).get("content")
                    if content:
                        yield str(content)
                return


async def stream_ollama(
    messages: list[dict[str, str]],
    model: str,
    semaphore: asyncio.Semaphore | None = None,
) -> AsyncIterator[str]:
    sem = local_chat_semaphore if semaphore is None else semaphore
    async for token in stream_with_semaphore(lambda: _stream_ollama_raw(messages, model), sem):
        yield token


async def stream_elm(
    messages: list[dict[str, str]],
    model: str,
    api_key: str,
) -> AsyncIterator[str]:
    if httpx is None:
        raise RuntimeError("httpx is required for ELM streaming.")
    async with httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=15.0)) as client:
        async with client.stream(
            "POST",
            f"{ELM_BASE_URL}/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={"model": model, "messages": messages, "stream": True},
        ) as res:
            if res.status_code >= 400:
                await res.aread()
                logger.warning("ELM /chat/completions failed with HTTP %d for model %s", res.status_code, model)
                raise RuntimeError(f"ELM API returned HTTP {res.status_code}.")
            async for raw_line in res.aiter_lines():
                line = raw_line.strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if not payload or payload == "[DONE]":
                    continue
                try:
                    data = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                choices = data.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                content = delta.get("content")
                if content:
                    yield str(content)


# ---------------------------------------------------------------------------
# FastAPI application
# ---------------------------------------------------------------------------

ON_CAMPUS_ELM_ORGS = frozenset(
    org.strip().lower()
    for org in os.getenv(
        "ON_CAMPUS_ELM_ORG_PREFIXES",
        "qwen,meta-llama,mistralai,utter-project,deepseek-ai,google,microsoft",
    ).split(",")
    if org.strip()
)


_CLOUD_MODEL_TAG_RE = re.compile(r"(?::|-)cloud\b", re.IGNORECASE)


def is_cloud_local_model_tag(model: str) -> bool:
    return bool(_CLOUD_MODEL_TAG_RE.search((model or "").strip()))


def is_university_hosted_elm_model(model: str) -> bool:
    raw = (model or "").strip()
    if "/" not in raw:
        return False
    org, _, name = raw.partition("/")
    clean_name = name.strip()
    return (
        bool(clean_name)
        and org.strip().lower() in ON_CAMPUS_ELM_ORGS
        and not is_cloud_local_model_tag(clean_name)
    )


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., max_length=20000)


class ChatRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=8000)
    history: list[ChatMessage] = Field(default_factory=list, max_length=40)
    provider: Literal["local", "elm"] = "local"
    model: str | None = Field(default=None, max_length=256)
    elm_api_key: str | None = Field(default=None, max_length=2048)
    top_k: int = Field(default=8, ge=1, le=20)
    on_campus_only: bool = False


rag_index = HybridIndex()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    rag_index.load()
    yield


app = FastAPI(title="Lab Wiki RAG Server", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


def _sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def is_embedding_model_name(name: str, embed_model: str = EMBED_MODEL) -> bool:
    """Return True for embedding-only Ollama models (bge-m3, *embed*, or configured EMBED_MODEL)."""
    low = (name or "").strip().lower()
    if not low:
        return True
    base = low.split(":", 1)[0]
    embed_low = (embed_model or "").strip().lower()
    embed_base = embed_low.split(":", 1)[0] if embed_low else ""
    if embed_low and (low == embed_low or base == embed_base):
        return True
    return "embed" in low or base.startswith("bge-") or base == "bge"


def extract_local_chat_models(
    tags_payload: dict[str, Any],
    default_model: str = DEFAULT_LOCAL_MODEL,
    embed_model: str = EMBED_MODEL,
) -> list[str]:
    """Filter Ollama /api/tags payload down to non-embedding chat models, default first."""
    seen: set[str] = set()
    models: list[str] = []
    for item in tags_payload.get("models") or []:
        raw_name = str((item or {}).get("name") or (item or {}).get("model") or "").strip()
        if not raw_name or is_embedding_model_name(raw_name, embed_model=embed_model):
            continue
        if raw_name not in seen:
            seen.add(raw_name)
            models.append(raw_name)
    if not models:
        return [default_model] if default_model else []
    if default_model in seen:
        models = [default_model] + [m for m in models if m != default_model]
    return models


async def fetch_local_models(
    default_model: str = DEFAULT_LOCAL_MODEL,
    embed_model: str = EMBED_MODEL,
    timeout: float = 3.0,
) -> list[str]:
    """Query Ollama /api/tags with a short timeout, falling back to [default_model] if unreachable."""
    fallback = [default_model] if default_model else []
    if httpx is None:
        return fallback
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=ollama_trust_env()) as client:
            res = await client.get(f"{OLLAMA_BASE_URL}/api/tags")
            res.raise_for_status()
            payload = res.json()
        if not isinstance(payload, dict):
            return fallback
        return extract_local_chat_models(payload, default_model=default_model, embed_model=embed_model)
    except Exception as exc:
        logger.warning("Could not fetch installed Ollama models from /api/tags: %s", exc)
        return fallback


async def resolve_local_model(requested: str | None, query: str, hits: Sequence[dict[str, Any]]) -> str:
    model = (requested or "").strip()
    if model != AUTO_MODEL:
        return model or DEFAULT_LOCAL_MODEL
    if not AUTO_COMPLEX_MODEL or AUTO_COMPLEX_MODEL in (AUTO_MODEL, DEFAULT_LOCAL_MODEL) or not hits:
        return DEFAULT_LOCAL_MODEL
    sections = {(hit.get("url") or hit.get("title"), hit.get("section")) for hit in hits}
    if not (_SYNTHESIS_REQUEST.search(query) or (len(sections) > 1 and query.count("?") > 1)):
        return DEFAULT_LOCAL_MODEL
    installed = await fetch_local_models(default_model=DEFAULT_LOCAL_MODEL, embed_model=EMBED_MODEL, timeout=1.0)
    return AUTO_COMPLEX_MODEL if AUTO_COMPLEX_MODEL in installed else DEFAULT_LOCAL_MODEL


@app.get("/api/health")
async def health(response: Response = None, _auth: None = Depends(verify_token)) -> dict[str, Any]:
    if response is not None:
        response.headers["Cache-Control"] = "no-store"
    auto_model = AUTO_COMPLEX_MODEL if AUTO_COMPLEX_MODEL not in (AUTO_MODEL, DEFAULT_LOCAL_MODEL) else ""
    return {
        "status": "ok",
        "indexed_chunks": rag_index.chunk_count,
        "reindexing": rag_index.is_building,
        "wiki_sync_login_required": CRAWLER_LOGIN_MARKER.is_file(),
        "default_local_model": DEFAULT_LOCAL_MODEL,
        "local_auto": bool(auto_model),
        "local_auto_complex_model": auto_model or None,
        "default_elm_model": DEFAULT_ELM_MODEL,
        "on_campus_elm_orgs": sorted(ON_CAMPUS_ELM_ORGS),
        "max_concurrent_local_chats": MAX_CONCURRENT_LOCAL_CHATS,
        "ollama_num_ctx": OLLAMA_NUM_CTX,
        "ollama_think": OLLAMA_THINK,
    }


@app.get("/api/models")
async def models(response: Response = None, _auth: None = Depends(verify_token)) -> dict[str, Any]:
    if response is not None:
        response.headers["Cache-Control"] = "no-store"
    local_models = await fetch_local_models(default_model=DEFAULT_LOCAL_MODEL, embed_model=EMBED_MODEL)
    return {
        "default_local_model": DEFAULT_LOCAL_MODEL,
        "default_elm_model": DEFAULT_ELM_MODEL,
        "on_campus_elm_orgs": sorted(ON_CAMPUS_ELM_ORGS),
        "local_models": local_models,
    }


@app.post("/api/reindex")
async def reindex(_auth: None = Depends(verify_token)) -> dict[str, Any]:
    count = await rag_index.build()
    return {
        "status": "ok",
        "indexed_chunks": count,
        "reused_chunks": rag_index.last_build_stats.get("reused", 0),
        "embedded_chunks": rag_index.last_build_stats.get("embedded", 0),
    }


async def chat(req: ChatRequest, _auth: None = Depends(verify_token)) -> StreamingResponse:
    validate_chat_request(req)
    return chat_response(req)


def validate_chat_request(req: ChatRequest) -> None:
    requested_model = (req.model or "").strip()
    if req.on_campus_only:
        if req.provider == "local":
            effective_local = requested_model or DEFAULT_LOCAL_MODEL
            if is_cloud_local_model_tag(effective_local) or (
                effective_local == AUTO_MODEL
                and (is_cloud_local_model_tag(DEFAULT_LOCAL_MODEL) or is_cloud_local_model_tag(AUTO_COMPLEX_MODEL))
            ):
                raise HTTPException(
                    status_code=400,
                    detail="On-campus only mode blocks cloud-proxied Ollama models.",
                )
        else:
            effective_elm = requested_model or DEFAULT_ELM_MODEL
            if not is_university_hosted_elm_model(effective_elm):
                raise HTTPException(
                    status_code=400,
                    detail="On-campus only mode requires a University-hosted ELM model.",
                )
    if req.provider == "elm":
        elm_key = (req.elm_api_key or "").strip()
        if not elm_key:
            raise HTTPException(status_code=400, detail="elm_api_key is required when provider='elm'.")
        if any(ord(ch) < 33 or ord(ch) > 126 for ch in elm_key):
            raise HTTPException(
                status_code=400,
                detail="elm_api_key must contain only printable ASCII characters without spaces.",
            )



def chat_response(req: ChatRequest, authorized=None, *, private=False) -> StreamingResponse:
    async def event_generator() -> AsyncIterator[str]:
        try:
            if authorized is not None:
                hits, boxes = authorized
            else:
                state = rag_index._state
                retrieval_query, resolved_scope = rag_index.resolve_inventory(
                    req.query,
                    req.history,
                    snapshot=state,
                )
                # If the user explicitly switches from an earlier inventory turn to a fresh solution-prep question
                # (e.g. "How do I prepare a 10 mM stock of Reagent-X?" or "How do I resuspend Reagent-X?")
                # without naming/linking an inventory database, do not let the inherited inventory scope override it.
                if (
                    resolved_scope
                    and is_solution_prep_query(req.query, state.protocol_index)
                    and not ITEM_ID.search(req.query)
                    and not STORAGE_QUERY.search(req.query)
                    and inventory_scope(req.query, state.chunks) is None
                ):
                    resolved_scope = None
                    retrieval_query = req.query
                protocol_ctx = rag_index.resolve_protocol(
                    req.query,
                    req.history,
                    inventory_scope=resolved_scope,
                    snapshot=state,
                )
                if protocol_ctx.mode is not None:
                    retrieval_query = protocol_ctx.retrieval_query
                boxes = rag_index.inventory_boxes(req.query, scope=resolved_scope, snapshot=state)
                search_kwargs: dict[str, Any] = {
                    "snapshot": state,
                    "protocol_context": protocol_ctx,
                }
                if resolved_scope is not None:
                    search_kwargs["scope"] = resolved_scope
                hits = await rag_index.search(retrieval_query, top_k=req.top_k, **search_kwargs)
            sources = [
                {
                    "title": c.get("title", "Wiki Page"),
                    "url": c.get("url", ""),
                    "section": c.get("section", ""),
                }
                for c in hits
            ]
            auto_selected = req.provider == "local" and (req.model or "").strip() == AUTO_MODEL
            if req.provider == "elm":
                model = (req.model or "").strip() or DEFAULT_ELM_MODEL
            else:
                model = await resolve_local_model(req.model, req.query, hits)
            event = {"type": "sources", "sources": sources, "model": model, "auto_model": auto_selected}
            if boxes:
                event["inventory_boxes"] = boxes
            yield _sse(event)
            if authorized is not None and not hits:
                yield _sse({"type": "token", "content": "No verified wiki excerpts were available for this question."})
                return

            context = "\n\n---\n\n".join(c.get("text", "") for c in hits) or "(No indexed Lab Wiki pages found.)"
            system_prompt = SYSTEM_PROMPT_TEMPLATE.format(context=context)
            messages = build_chat_messages(system_prompt, req.history, req.query)

            if req.provider == "elm":
                stream = stream_elm(messages, model=model, api_key=(req.elm_api_key or "").strip())
            else:
                stream = stream_ollama(messages, model=model)

            async for token in iter_with_keepalive(stream, interval=SSE_KEEPALIVE_SECONDS):
                if token is None:
                    yield ": keepalive\n\n"
                else:
                    yield _sse({"type": "token", "content": token})
        except Exception as exc:
            if not private:
                logger.error("Chat streaming error (%s): %s", type(exc).__name__, exc)
            else:
                logger.error("Wiki PAT chat streaming error (%s)", type(exc).__name__)
            safe_msg = (
                "Internal RAG server error."
                if private or req.provider == "elm"
                else (str(exc) if isinstance(exc, RuntimeError) else "Internal RAG server error.")
            )
            yield _sse({"type": "error", "message": safe_msg})
        finally:
            yield _sse({"type": "done"})

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",
        },
    )


member_chat_semaphore = asyncio.Semaphore(
    max(1, int(os.getenv("MAX_CONCURRENT_MEMBER_CHATS", os.getenv("MAX_CONCURRENT_OWNER_CHATS", "2"))))
)


def pat_inference():
    endpoint = urlsplit(OLLAMA_BASE_URL)
    models = list(dict.fromkeys(model for model in (DEFAULT_LOCAL_MODEL, AUTO_COMPLEX_MODEL)
                                if model and model != AUTO_MODEL))
    if (endpoint.hostname not in {"localhost", "127.0.0.1", "::1"}
            or endpoint.scheme not in {"http", "https"}
            or endpoint.username is not None or endpoint.path or endpoint.query or endpoint.fragment
            or any(is_cloud_local_model_tag(model) for model in [*models, EMBED_MODEL])):
        raise HTTPException(503, "Wiki PAT search requires a local inference endpoint.")
    return models


def pat_authorization(authorization: str | None = Header(default=None)) -> str | None:
    internal_token = load_expected_token()
    if internal_token and hmac.compare_digest((authorization or "").encode(), f"Bearer {internal_token}".encode()):
        raise HTTPException(401, "University wiki PAT required.")
    return authorization


@app.get("/api/owner/access")
async def owner_discovery(response: Response):
    require_owner_enabled(WIKI_PAT_OWNER_USER_KEY)
    response.headers["Cache-Control"] = "no-store"
    return {"mode": "wiki-owner-pat"}


@app.get("/api/owner/health")
async def owner_health(response: Response, authorization: str | None = Depends(pat_authorization)):
    require_owner_enabled(WIKI_PAT_OWNER_USER_KEY)
    return await pat_health(response, authorization, owner_key=WIKI_PAT_OWNER_USER_KEY)


@app.get("/api/member/health")
async def member_health(response: Response, authorization: str | None = Depends(pat_authorization)):
    return await pat_health(response, authorization)


async def pat_health(response, authorization, *, owner_key=None):
    async with open_wiki(authorization, owner_key=owner_key) as access:
        models = pat_inference()
        account = hashlib.sha256(f"thistle-wiki-pat:{access.user_key}".encode()).hexdigest()
    auto_model = AUTO_COMPLEX_MODEL if AUTO_COMPLEX_MODEL not in (AUTO_MODEL, DEFAULT_LOCAL_MODEL) else ""
    response.headers["Cache-Control"] = "no-store"
    return {
        "status": "ok", "reindexing": rag_index.is_building, "pat_account": account,
        "wiki_sync_login_required": CRAWLER_LOGIN_MARKER.is_file(), "default_local_model": DEFAULT_LOCAL_MODEL,
        "local_models": models, "local_auto": len(models) > 1 and bool(auto_model), "local_auto_complex_model": auto_model or None,
        **(elm_member_settings() if owner_key is None else {}),
    }


@app.get("/api/owner/models")
async def owner_models(response: Response, authorization: str | None = Depends(pat_authorization)):
    require_owner_enabled(WIKI_PAT_OWNER_USER_KEY)
    return await pat_models(response, authorization, owner_key=WIKI_PAT_OWNER_USER_KEY)


@app.get("/api/member/models")
async def member_models(response: Response, authorization: str | None = Depends(pat_authorization)):
    return await pat_models(response, authorization)


async def pat_models(response, authorization, *, owner_key=None):
    async with open_wiki(authorization, owner_key=owner_key):
        models = pat_inference()
    response.headers["Cache-Control"] = "no-store"
    return {
        "default_local_model": DEFAULT_LOCAL_MODEL, "local_models": models,
        **(elm_member_settings() if owner_key is None else {}),
    }


def elm_member_settings():
    return {"default_elm_model": DEFAULT_ELM_MODEL, "on_campus_elm_orgs": sorted(ON_CAMPUS_ELM_ORGS)}


@app.get("/api/member/access")
async def member_discovery(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {"mode": "wiki-member-pat"}


async def member_evidence(req, access):
    from sync_wiki import normalize_frontmatter_title, render_page_markdown

    state = rag_index._state
    scope = inventory_scope(req.query, state.chunks)
    ranked = await rag_index.search(req.query, top_k=req.top_k, scope=scope, snapshot=state, exhaustive=True)
    locations = list(matching_location_chunks(req.query, state.chunks, scope=scope))
    verified_page_text = {}

    async def readable(chunk):
        url = urlsplit(chunk.get("url", ""))
        if f"{url.scheme}://{url.netloc}" != WIKI_ORIGIN:
            return False
        source_id = chunk.get("source_id", "")
        if source_id.startswith("attachment-"):
            parent_id = chunk.get("parent_id", "")
            version = chunk.get("attachment_version", "")
            if not version.isdecimal():
                return False
            attachment = await access.content(source_id.removeprefix("attachment-"), kind="attachment")
            if (not attachment or str((attachment.get("container") or {}).get("id")) != parent_id
                    or str((attachment.get("version") or {}).get("number")) != version):
                return False
            parent = await access.content(parent_id, kind="page")
            if not parent:
                return False
            expected_title = normalize_frontmatter_title(f"{parent.get('title')} — {attachment.get('title')}")
            return chunk.get("title") == expected_title
        if chunk.get("section") == "Wiki attachments":
            return False
        live_page = await access.content(source_id, kind="page")
        if not live_page:
            return False
        if source_id not in verified_page_text:
            # Render macros as the requester. An indexed fragment can still contain material
            # that was expanded using the crawler's account or that has since been removed.
            body = ((live_page.get("body") or {}).get("view") or {}).get("value")
            title = live_page.get("title")
            rendered = render_page_markdown(title, source_id, "", body) if isinstance(body, str) and isinstance(title, str) else ""
            verified_page_text[source_id] = {match["text"] for match in parse_and_chunk_markdown(rendered)}
        return chunk["text"] in verified_page_text[source_id]

    verified = {}

    async def verify_batch(batch):
        pending = {id(chunk): chunk for chunk in batch if id(chunk) not in verified}
        decisions = await asyncio.gather(*(readable(chunk) for chunk in pending.values()), return_exceptions=True)
        for candidate, allowed in zip(pending, decisions):
            if isinstance(allowed, Exception):
                raise allowed
            verified[candidate] = allowed is True
        return [chunk for chunk in batch if verified[id(chunk)]]

    hits = []
    batch_size = 6
    for start in range(0, len(ranked), batch_size):
        hits.extend(await verify_batch(ranked[start:start + batch_size]))
        if len(hits) >= req.top_k:
            break

    verified_locations = []
    for start in range(0, len(locations), batch_size):
        verified_locations.extend(await verify_batch(locations[start:start + batch_size]))
    hits = hits[:req.top_k]
    return hits, boxes_for_query(req.query, verified_locations, scope=scope)


def validate_pat_model(req, *, member=False):
    models = pat_inference()
    if member and req.provider == "elm":
        if ELM_BASE_URL != "https://elm.edina.ac.uk/api/v1":
            raise HTTPException(503, "Wiki member search requires the University's ELM endpoint.")
        validate_chat_request(req.model_copy(update={"on_campus_only": True}))
        return
    if req.provider != "local" or (req.model and req.model not in [*models, AUTO_MODEL]):
        raise HTTPException(400, "Wiki PAT search uses configured local models only.")


@app.post("/api/chat")
async def member_chat(req: ChatRequest, authorization: str | None = Depends(pat_authorization)):
    async with member_chat_semaphore:
        async with open_wiki(authorization) as access:
            validate_pat_model(req, member=True)
            if req.provider == "elm" and hmac.compare_digest(
                (req.elm_api_key or "").strip().encode(), (authorization or "").removeprefix("Bearer ").encode()
            ):
                raise HTTPException(400, "Use a separate University ELM API key.")
            authorized = await member_evidence(req, access)
    # Prior assistant turns could refer to sources whose permissions have changed.
    return chat_response(req.model_copy(update={"history": []}), authorized=authorized, private=True)


@app.post("/api/owner/chat")
async def owner_chat(req: ChatRequest, authorization: str | None = Depends(pat_authorization)):
    require_owner_enabled(WIKI_PAT_OWNER_USER_KEY)
    async with open_wiki(authorization, owner_key=WIKI_PAT_OWNER_USER_KEY):
        validate_pat_model(req)
    return chat_response(req, private=True)


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    uvicorn.run(
        "rag_server:app",
        host=os.getenv("RAG_HOST", "127.0.0.1"),
        port=int(os.getenv("RAG_PORT", "8000")),
    )
