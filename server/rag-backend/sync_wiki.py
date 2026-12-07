"""Confluence Wiki exporter for the Lab Wiki RAG backend.

- Uses a saved Playwright browser session (auth_state.json) so University SSO cookies work cleanly.
- Linearizes HTML tables into self-contained `- **Column**: Value | ...` records before Markdown
  conversion so plasmid/cell-line/strain table rows never lose their column headers when chunked.
- Saves Markdown files with YAML frontmatter under WIKI_EXPORT_DIR and triggers POST /api/reindex.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Callable, Sequence
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlparse

try:
    from bs4 import BeautifulSoup
except ImportError:  # pragma: no cover - fallback parser used in stdlib-only unit tests
    BeautifulSoup = None  # type: ignore[assignment]

try:
    from markdownify import markdownify as md_convert
except ImportError:  # pragma: no cover
    md_convert = None  # type: ignore[assignment]

try:
    import httpx
except ImportError:  # pragma: no cover
    httpx = None  # type: ignore[assignment]

logger = logging.getLogger("sync_wiki")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

BASE_DIR = Path(__file__).resolve().parent


def _load_dotenv_file(path: Path) -> None:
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

# The extractor reads its worksheet and document limits at import time.
from wiki_attachments import IMAGE_SUFFIXES, MAX_BYTES, SUPPORTED, extract_sections
from wiki_inventory import inventory_scopes
from wiki_protocols import protocol_scopes
from wiki_sync_status import crawler_login_marker, set_crawler_login_required

WIKI_BASE_URL = os.getenv("WIKI_BASE_URL", "https://www.wiki.ed.ac.uk").rstrip("/")
WIKI_SPACE_KEY = os.getenv("WIKI_SPACE_KEY", "TAG")
WIKI_EXPORT_DIR = Path(os.getenv("WIKI_EXPORT_DIR", str(BASE_DIR / "wiki_export")))
AUTH_STATE_FILE = Path(os.getenv("AUTH_STATE_FILE", str(BASE_DIR / "auth_state.json")))
CRAWLER_LOGIN_MARKER = crawler_login_marker(BASE_DIR)
LAB_TOKEN_FILE = Path(os.getenv("LAB_TOKEN_FILE", str(BASE_DIR / "lab_token.txt")))
RAG_SERVER_URL = os.getenv("RAG_SERVER_URL", "http://127.0.0.1:8000").rstrip("/")

PLACEHOLDER_TOKENS = {
    "",
    "replace-with-strong-lab-secret",
    "changeme",
    "change-me",
    "your-token-here",
    "secret",
    "token",
}


def load_lab_token(env_token: str | None = None, token_file: Path | None = None) -> str:
    candidate = (os.getenv("LAB_ACCESS_TOKEN", "") if env_token is None else env_token).lstrip("\ufeff").strip()
    if not candidate:
        path = LAB_TOKEN_FILE if token_file is None else token_file
        if path.is_file():
            candidate = path.read_text(encoding="utf-8-sig").strip()
    if candidate.strip().lower() in PLACEHOLDER_TOKENS:
        return ""
    return candidate


def safe_filename(title: str, page_id: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", (title or "page").strip()).strip("_")[:80] or "page"
    return f"{page_id}_{slug}.md"


def format_table_records(headers: list[str], rows: list[list[str]]) -> str:
    """Convert parsed table headers and rows into self-contained Markdown bullet records."""
    clean_headers = [re.sub(r"\s+", " ", h).strip() for h in headers]
    lines: list[str] = []
    for row in rows:
        cells = [re.sub(r"\s+", " ", c).strip() for c in row]
        if not any(cells):
            continue
        pairs: list[str] = []
        for idx, val in enumerate(cells):
            if not val:
                continue
            col = clean_headers[idx] if idx < len(clean_headers) and clean_headers[idx] else f"Col {idx + 1}"
            pairs.append(f"**{col}**: {val}")
        if pairs:
            lines.append("- " + " | ".join(pairs))
    return "\n".join(lines)


class _StdlibTableExtractor(HTMLParser):
    """Lightweight stdlib HTML table extractor used when BeautifulSoup is not installed."""

    def __init__(self) -> None:
        super().__init__()
        self.in_table = 0
        self.in_row = False
        self.in_cell = False
        self.cell_is_header = False
        self.cur_cell: list[str] = []
        self.cur_row: list[tuple[bool, str]] = []
        self.table_rows: list[list[tuple[bool, str]]] = []
        self.out: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "table":
            self.in_table += 1
            if self.in_table == 1:
                self.table_rows = []
        elif self.in_table == 1 and t == "tr":
            self.in_row = True
            self.cur_row = []
        elif self.in_table == 1 and self.in_row and t in ("th", "td"):
            self.in_cell = True
            self.cell_is_header = t == "th"
            self.cur_cell = []
        elif self.in_table == 0 and t in ("p", "br", "li", "h1", "h2", "h3", "h4"):
            self.out.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self.in_table == 1 and self.in_cell and t in ("th", "td"):
            self.cur_row.append((self.cell_is_header, "".join(self.cur_cell).strip()))
            self.in_cell = False
            self.cur_cell = []
        elif self.in_table == 1 and self.in_row and t == "tr":
            if self.cur_row:
                self.table_rows.append(self.cur_row)
            self.in_row = False
            self.cur_row = []
        elif t == "table" and self.in_table > 0:
            if self.in_table == 1 and self.table_rows:
                headers = [txt for is_h, txt in self.table_rows[0]] if all(is_h for is_h, _ in self.table_rows[0]) else []
                data_rows = self.table_rows[1:] if headers else self.table_rows
                self.out.append("\n" + format_table_records(headers, [[txt for _, txt in r] for r in data_rows]) + "\n")
                self.table_rows = []
            self.in_table -= 1

    def handle_data(self, data: str) -> None:
        if self.in_table == 1 and self.in_cell:
            self.cur_cell.append(data)
        elif self.in_table == 0:
            self.out.append(data)


def linearize_html_tables(html: str) -> str:
    """Replace Confluence HTML tables with self-contained `- **Header**: Value | ...` blocks."""
    if BeautifulSoup is None:
        parser = _StdlibTableExtractor()
        parser.feed(html or "")
        return re.sub(r"\n{3,}", "\n\n", "".join(parser.out)).strip()

    soup = BeautifulSoup(html or "", "html.parser")
    for table in soup.find_all("table"):
        tr_list = table.find_all("tr")
        if not tr_list:
            table.decompose()
            continue
        headers: list[str] = []
        rows: list[list[str]] = []
        first_cells = tr_list[0].find_all(["th", "td"], recursive=False)
        start_idx = 0
        if first_cells and all(c.name == "th" for c in first_cells):
            headers = [c.get_text(" ", strip=True) for c in first_cells]
            start_idx = 1
        for tr in tr_list[start_idx:]:
            cells = tr.find_all(["th", "td"], recursive=False)
            rows.append([c.get_text(" ", strip=True) for c in cells])
        block = format_table_records(headers, rows)
        replacement = soup.new_tag("pre")
        replacement.string = f"\n{block}\n"
        table.replace_with(replacement)

    if md_convert is not None:
        converted = md_convert(str(soup), heading_style="ATX")
    else:
        converted = soup.get_text("\n")
    return re.sub(r"\n{3,}", "\n\n", converted).strip()


def render_page_markdown(title: str, page_id: str, url: str, body_html: str) -> str:
    return render_markdown(title, page_id, url, linearize_html_tables(body_html))


_FRONTMATTER_BREAK_RE = re.compile(r"[\r\n\v\f\x1c-\x1e\x85\u2028\u2029]+")
_PS_UNICODE_SINGLE_QUOTES = str.maketrans({
    "\u2018": "'",
    "\u2019": "'",
    "\u201a": "'",
    "\u201b": "'",
})


def _sanitize_frontmatter_value(value: Any, *, default: str = "") -> str:
    """Flatten all Unicode line breaks/control characters and escape double quotes for YAML frontmatter."""
    raw = "" if value is None else str(value)
    cleaned = _FRONTMATTER_BREAK_RE.sub(" ", raw).replace('"', "'").strip()
    return cleaned or default


def normalize_frontmatter_title(title: str) -> str:
    """Return the exact title string produced after render_markdown + parse_frontmatter."""
    return _sanitize_frontmatter_value(title, default="Untitled").strip('"').strip("'")


def render_markdown(
    title: str,
    page_id: str,
    url: str,
    body_md: str,
    *,
    parent_id="",
    scopes=(),
    ancestor_ids=(),
    protocol_scopes=(),
    attachment_version=None,
) -> str:
    clean_title = _sanitize_frontmatter_value(title, default="Untitled")
    clean_id = _sanitize_frontmatter_value(page_id)
    clean_url = _sanitize_frontmatter_value(url)
    clean_parent = _sanitize_frontmatter_value(parent_id)
    clean_scopes = _sanitize_frontmatter_value(",".join(str(s) for s in scopes))
    clean_protocols = _sanitize_frontmatter_value(",".join(str(s) for s in protocol_scopes))
    clean_lineage = _sanitize_frontmatter_value(",".join(str(s) for s in ancestor_ids))
    parent = f'parent_id: "{clean_parent}"\n' if clean_parent else ""
    inventory = f'inventory_scopes: "{clean_scopes}"\n' if clean_scopes else ""
    protocols = f'protocol_scopes: "{clean_protocols}"\n' if clean_protocols else ""
    lineage = f'ancestor_ids: "{clean_lineage}"\n' if clean_lineage else ""
    version = f'attachment_version: "{attachment_version}"\n' if type(attachment_version) is int else ""
    return (
        "---\n"
        f'title: "{clean_title}"\n'
        f'id: "{clean_id}"\n'
        f'url: "{clean_url}"\n'
        f"{parent}{inventory}{protocols}{lineage}{version}"
        "---\n\n"
        f"{body_md}\n"
    )


def escape_ps_single_quoted(value: str) -> str:
    """Escape a string for safe inclusion inside a PowerShell single-quoted literal."""
    normalized = _FRONTMATTER_BREAK_RE.sub(" ", value or "").translate(_PS_UNICODE_SINGLE_QUOTES)
    return normalized.replace("'", "''")


def notify_windows(title: str, message: str) -> None:
    """Display a best-effort Windows toast/balloon notification (no-op on non-Windows)."""
    if sys.platform != "win32":
        return
    safe_title = escape_ps_single_quoted(title)
    safe_msg = escape_ps_single_quoted(message)
    ps_script = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; "
        f"$t = '{safe_title}'; $m = '{safe_msg}'; "
        "Write-Output ($t + ': ' + $m)"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            check=False,
            timeout=10,
            capture_output=True,
        )
    except Exception as exc:
        logger.debug("Windows notification skipped: %s", exc)


def _restrict_file_permissions(path: Path) -> None:
    if os.name == "posix" and path.exists():
        os.chmod(path, 0o600)


def _write_private_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    """Write sensitive JSON (e.g. SSO cookies) atomically with 0o600 permissions and no TOCTOU window."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        pending = Path(tmp.name)
        try:
            _restrict_file_permissions(pending)
            json.dump(payload, tmp, indent=2)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            pending.replace(path)
            _restrict_file_permissions(path)
        finally:
            pending.unlink(missing_ok=True)


class CrawlerLoginRequired(RuntimeError):
    """The crawler needs a fresh interactive wiki login."""


ATTACHMENT_DOWNLOAD_TIMEOUT_MS = 120_000


def _wiki_get(api, url: str, *, attachment_id: str | None = None):
    options = {"max_redirects": 0, "max_retries": 2}
    if attachment_id is not None:
        options["timeout"] = ATTACHMENT_DOWNLOAD_TIMEOUT_MS
    try:
        return api.get(url, **options)
    except Exception as exc:
        # Only emit fixed categories. Playwright exceptions can contain SSO cookies.
        summary = str(exc).partition("\n")[0].lower()
        reason = "transport error"
        if "timeout" in summary or "timed out" in summary:
            reason = "timeout"
        elif "econnreset" in summary or "socket hang up" in summary:
            reason = "connection reset"
        operation = f"attachment {attachment_id} download" if attachment_id is not None else "GET"
        raise OSError(f"Wiki {operation} failed ({reason}).") from None


def verify_crawler_session(api, base_url: str) -> None:
    response = _wiki_get(api, f"{base_url.rstrip('/')}/rest/api/user/current")
    try:
        if response.status in (301, 302, 303, 307, 308, 401, 403):
            raise CrawlerLoginRequired("The saved wiki login was rejected.")
        if not response.ok:
            raise RuntimeError(f"Wiki session check returned HTTP {response.status}.")
        try:
            user = response.json()
        except ValueError as exc:
            raise RuntimeError("The wiki session check did not return JSON.") from exc
        if isinstance(user, dict) and user.get("type") == "anonymous":
            raise CrawlerLoginRequired("The wiki sees the saved crawler session as anonymous.")
        if not isinstance(user, dict) or user.get("type") not in ("known", "user"):
            raise RuntimeError("The wiki session check returned an unexpected identity response.")
    finally:
        response.dispose()


def interactive_login() -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context()
        page = context.new_page()
        page.goto(f"{WIKI_BASE_URL}/display/{WIKI_SPACE_KEY}")
        input("Complete University SSO login in the browser window, then press Enter here… ")
        verify_crawler_session(context.request, WIKI_BASE_URL)
        state_payload = context.storage_state()
        _write_private_json_atomic(AUTH_STATE_FILE, state_payload)
        browser.close()
    logger.info("Saved authenticated browser session to %s", AUTH_STATE_FILE)


def trigger_reindex(server_url: str = RAG_SERVER_URL, token: str | None = None) -> bool:
    """Wait for the requested index build to finish and publish its result."""
    lab_token = load_lab_token(env_token=token)
    if not lab_token:
        logger.warning("Skipping /api/reindex: LAB_ACCESS_TOKEN (or lab_token.txt) is not configured.")
        return False
    if httpx is None:
        logger.warning("Skipping /api/reindex: httpx is not installed.")
        return False
    base = server_url.rstrip("/")
    headers = {"Authorization": f"Bearer {lab_token}"}
    is_loopback = urlparse(base).hostname in {"localhost", "127.0.0.1", "::1"}
    try:
        with httpx.Client(
            timeout=httpx.Timeout(30.0, read=12 * 60 * 60),
            trust_env=not is_loopback,
            follow_redirects=False,
        ) as client:
            res = client.post(f"{base}/api/reindex", headers=headers)
        res.raise_for_status()
        result = res.json()
        if res.status_code != 200 or not isinstance(result, dict) or result.get("status") != "ok":
            logger.error("Reindex did not return a completed build result.")
            return False
        logger.info("Reindex succeeded: %s", result)
        return True
    except Exception as exc:
        logger.error("Failed to trigger /api/reindex: %s", exc)
        return False


def resolve_next_page_url(
    base_url: str,
    payload: dict[str, Any],
    current_url: str,
    fallback_limit: int = 50,
    fallback_start: int = 0,
    space_key: str = WIKI_SPACE_KEY,
) -> str | None:
    """Resolve the next Confluence REST API page URL via _links.next (same-origin only).

    Returns None ONLY on a genuine end of pagination. Raises ValueError if `_links.next` is
    cross-origin, malformed, or points back to `current_url` so partial crawls can never be
    mistaken for a complete space export.
    """
    links = payload.get("_links")
    base_parsed = urlparse(base_url)

    if isinstance(links, dict) and links:
        raw_next = links.get("next")
        if raw_next is None or (isinstance(raw_next, str) and not raw_next.strip()):
            return None
        if not isinstance(raw_next, str):
            raise ValueError("Invalid non-string Confluence _links.next value.")
        next_rel = raw_next.strip()
        if next_rel.startswith("?"):
            candidate = urljoin(current_url, next_rel)
        elif next_rel.startswith(("http://", "https://")):
            candidate = next_rel
        else:
            link_base = str(links.get("base") or base_url).rstrip("/")
            base_path = urlparse(link_base).path.rstrip("/")
            if base_path and next_rel.startswith(base_path + "/"):
                candidate = urljoin(f"{urlparse(link_base).scheme}://{urlparse(link_base).netloc}", next_rel)
            else:
                candidate = f"{link_base}/{next_rel.lstrip('/')}"
        cand_parsed = urlparse(candidate)
        if (cand_parsed.scheme, cand_parsed.netloc) != (base_parsed.scheme, base_parsed.netloc):
            raise ValueError(f"Refusing cross-origin Confluence pagination link: {candidate}")
        if candidate == current_url:
            raise ValueError(f"Confluence pagination loop detected (next link equals current URL): {candidate}")
        return candidate

    results = payload.get("results")
    if not isinstance(results, list):
        raise ValueError("Confluence response payload is missing a valid 'results' list.")
    if len(results) < fallback_limit:
        return None
    next_start = fallback_start + len(results)
    current = urlparse(current_url)
    query = dict(parse_qsl(current.query))
    query.update(start=str(next_start), limit=str(fallback_limit))
    return current._replace(query=urlencode(query)).geturl()


def reconcile_export_dir(
    export_dir: Path,
    pages: Sequence[dict[str, Any]],
    base_url: str = WIKI_BASE_URL,
) -> int:
    """Atomically write all current pages and remove superseded/deleted .md files by stable page ID.

    Only call this after a complete, successful crawl so failed crawls never touch the last good export.
    """
    export_dir.mkdir(parents=True, exist_ok=True)
    rendered_by_id: dict[str, tuple[str, str]] = {}
    for item in pages:
        page_id = str(item.get("id", "")).strip()
        title = str(item.get("title", "Untitled"))
        page_url = str(item.get("url") or "").strip()
        if not page_url:
            webui = (item.get("_links") or {}).get("webui", "")
            page_url = urljoin(base_url.rstrip("/") + "/", webui.lstrip("/")) if webui else ""
        if not page_url and page_id.isdigit() and base_url:
            page_url = f"{base_url.rstrip('/')}/pages/viewpage.action?pageId={page_id}"
        body_html = str(
            item.get("body_html")
            if "body_html" in item
            else (((item.get("body") or {}).get("view") or {}).get("value", ""))
        )
        fname = safe_filename(title, page_id)
        if "attachment_text" in item:
            body_md = item["attachment_text"]
        else:
            body_md = linearize_html_tables(body_html)
            if item.get("attachment_manifest"):
                body_md += "\n\n## Wiki attachments\n\n" + "\n".join(item["attachment_manifest"])
        md_content = render_markdown(
            title,
            page_id,
            page_url,
            body_md,
            parent_id=item.get("parent_id", ""),
            scopes=item.get("inventory_scopes", ()),
            ancestor_ids=item.get("ancestor_ids", ()),
            protocol_scopes=item.get("protocol_scopes", ()),
            attachment_version=item.get("attachment_version"),
        )
        key = page_id or fname
        rendered_by_id[key] = (fname, md_content)

    keep_names: set[str] = set()
    for fname, md_content in rendered_by_id.values():
        dest = export_dir / fname
        tmp = export_dir / f".{fname}.tmp"
        tmp.write_text(md_content, encoding="utf-8")
        tmp.replace(dest)
        keep_names.add(fname)

    removed = 0
    for existing in export_dir.glob("*.md"):
        if existing.name not in keep_names:
            existing.unlink()
            removed += 1
    if removed:
        logger.info("Removed %d superseded/deleted markdown export file(s) from %s.", removed, export_dir)
    return len(rendered_by_id)


def crawl_confluence_pages(
    get_page_fn: Callable[[str], Any],
    base_url: str = WIKI_BASE_URL,
    space_key: str = WIKI_SPACE_KEY,
    limit: int = 50,
    collection_url: str | None = None,
) -> list[dict[str, Any]]:
    """Follow Confluence REST API pagination until genuine end-of-results.

    Raises RuntimeError on HTTP error, missing/non-list `results`, cross-origin `_links.next`,
    or any repeated pagination URL so incomplete crawls never delete valid exported pages.
    """
    all_pages: list[dict[str, Any]] = []
    start = 0
    endpoint: str | None = collection_url or (
        f"{base_url.rstrip('/')}/rest/api/content"
        f"?spaceKey={space_key}&type=page&expand=body.view,ancestors&start={start}&limit={limit}"
    )
    seen_endpoints: set[str] = set()
    while endpoint:
        if endpoint in seen_endpoints:
            raise RuntimeError(f"Confluence pagination loop detected on repeated URL: {endpoint}")
        seen_endpoints.add(endpoint)

        resp = get_page_fn(endpoint)
        try:
            status = getattr(resp, "status", None)
            if status == 401:
                raise CrawlerLoginRequired("The wiki rejected the crawler session during the crawl.")
            if not getattr(resp, "ok", False):
                raise RuntimeError(f"Confluence API returned HTTP {status}")
            payload = resp.json()
        finally:
            dispose = getattr(resp, "dispose", None)
            if dispose:
                dispose()
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise RuntimeError("Confluence API response missing a valid 'results' list; aborting sync.")
        results = payload["results"]
        if any(not isinstance(item, dict) for item in results):
            raise RuntimeError("Confluence API 'results' contains a non-object entry; aborting sync.")
        all_pages.extend(results)

        try:
            endpoint = resolve_next_page_url(
                base_url,
                payload,
                current_url=endpoint,
                fallback_limit=limit,
                fallback_start=start,
                space_key=space_key,
            )
        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc
        start += len(results)
    return all_pages


def _wiki_url(base_url: str, link: str) -> str:
    if not link:
        raise ValueError("Missing attachment download link")
    base = urlparse(base_url)
    if base.path.rstrip("/") and link.startswith(base.path.rstrip("/") + "/"):
        target = urljoin(base_url, link)
    else:
        target = urljoin(base_url.rstrip("/") + "/", link if link.startswith("//") else link.lstrip("/"))
    parsed = urlparse(target)
    if (parsed.scheme, parsed.netloc) != (base.scheme, base.netloc):
        raise ValueError("Attachment link leaves the configured wiki origin")
    return target


class AttachmentTooLarge(ValueError):
    pass


def _over_limit(size):
    try:
        return int(size) > MAX_BYTES
    except (TypeError, ValueError):
        return False


def _download_attachment(api, url: str, base_url: str, attachment_id: str) -> tuple[bytes, str]:
    for _ in range(6):
        response = _wiki_get(api, url, attachment_id=attachment_id)
        try:
            if response.status in (301, 302, 303, 307, 308):
                location = response.headers.get("location")
                if not location:
                    raise RuntimeError("Attachment redirect has no destination")
                try:
                    url = _wiki_url(base_url, urljoin(url, location))
                except ValueError as exc:
                    raise RuntimeError("External attachment redirect; check the saved wiki login.") from exc
                continue
            if response.status == 401:
                raise CrawlerLoginRequired("The wiki rejected the crawler session during an attachment download.")
            if not response.ok:
                raise RuntimeError(f"Attachment download returned HTTP {response.status}")
            if "text/html" in response.headers.get("content-type", "").lower():
                raise RuntimeError("Expected a document but received HTML; check the saved wiki login.")
            if _over_limit(response.headers.get("content-length")):
                raise AttachmentTooLarge()
            body = response.body()
            if len(body) > MAX_BYTES:
                raise AttachmentTooLarge()
            return body, url
        finally:
            response.dispose()
    raise RuntimeError("Too many attachment redirects")


class AttachmentReport:
    def __init__(self):
        self.counts = Counter()
        self.review = []

    def record(self, filename, url, outcome, finding=""):
        self.counts[(Path(filename).suffix.lower(), outcome)] += 1
        if finding:
            self.review.append((filename, url, finding))

    def write(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        totals = "".join(
            f"<tr><td>{escape(suffix)}</td><td>{escape(outcome)}</td><td>{count:,}</td></tr>"
            for (suffix, outcome), count in sorted(self.counts.items())
        )
        review_rows = []
        for filename, url, finding in sorted(self.review):
            parsed = urlparse(url or "")
            if parsed.scheme in ("http", "https") and parsed.netloc:
                link_cell = f'<a href="{escape(url, quote=True)}">{escape(filename)}</a>'
            else:
                link_cell = escape(filename)
            review_rows.append(f"<tr><td>{link_cell}</td><td>{escape(finding)}</td></tr>")
        review = "".join(review_rows)
        with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as output:
            pending = Path(output.name)
            try:
                output.write(
                    '<!doctype html><html lang="en"><meta charset="utf-8">'
                    '<meta name="referrer" content="no-referrer"><title>Wiki attachment sync</title>'
                    '<h1>Wiki attachment sync</h1>'
                    f'<p>Completed crawl at {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC}.</p>'
                    '<table><thead><tr><th>Format</th><th>Outcome</th><th>Files</th></tr></thead>'
                    f'<tbody>{totals}</tbody></table><h2>Files to review</h2>'
                )
                if review:
                    output.write(
                        '<table><thead><tr><th>Wiki attachment</th><th>Finding</th></tr></thead>'
                        f'<tbody>{review}</tbody></table>'
                    )
                else:
                    output.write("<p>None.</p>")
                output.write("</html>\n")
                output.close()
                pending.replace(path)
            finally:
                pending.unlink(missing_ok=True)


def crawl_with_attachments(api, base_url: str, space_key: str, limit: int, report=None):
    def get_listing(url):
        return _wiki_get(api, url)

    pages = crawl_confluence_pages(get_listing, base_url, space_key, limit)
    pages_by_id = {str(page["id"]): page for page in pages}
    documents = list(pages)
    for page in pages:
        page_id = str(page["id"])
        scopes = inventory_scopes(page, pages_by_id)
        page["inventory_scopes"] = scopes
        p_scopes = protocol_scopes(page, pages_by_id)
        page["protocol_scopes"] = p_scopes
        ancestors = page.get("ancestors") or []
        ancestor_ids = [str(node["id"]) for node in ancestors if str(node.get("id", "")).isdigit()]
        page["ancestor_ids"] = ancestor_ids
        if ancestor_ids:
            page["parent_id"] = ancestor_ids[-1]
        manifest = page["attachment_manifest"] = []
        parent = f"{base_url.rstrip('/')}/rest/api/content/{quote(page_id, safe='')}"
        listing = f"{parent}/child/attachment?expand=version&start=0&limit={limit}"
        attachments = crawl_confluence_pages(get_listing, base_url, space_key, limit, listing)
        for item in sorted(attachments, key=lambda entry: (entry["title"].casefold(), str(entry["id"]))):
            filename = item["title"]
            attachment_id = str(item["id"])
            if not re.fullmatch(r"[A-Za-z0-9_-]+", attachment_id):
                raise ValueError("Invalid Confluence attachment ID")
            preview = urlencode({"pageId": page_id, "preview": f"/{page_id}/{attachment_id}/{filename}"})
            preview_url = _wiki_url(base_url, f"pages/viewpage.action?{preview}")
            label = " ".join(filename.split()).replace("[", "\\[").replace("]", "\\]")
            entry = f"- [{label}]({preview_url})"
            if Path(filename).suffix.lower() not in SUPPORTED:
                manifest.append(f"{entry} — format is not extracted")
                continue
            size = (item.get("extensions") or {}).get("fileSize")
            link = _wiki_url(base_url, item["_links"]["download"])
            try:
                if _over_limit(size):
                    raise AttachmentTooLarge()
                content, downloaded_url = _download_attachment(api, link, base_url, attachment_id)
            except AttachmentTooLarge:
                manifest.append(f"{entry} — above the import size limit")
                logger.warning("Skipping oversized attachment %s (%s)", attachment_id, filename)
                if report is not None:
                    report.record(filename, preview_url, "Over size limit", "Download exceeds the 64 MiB limit.")
                continue
            try:
                text = extract_sections(filename, content, inventory=bool(scopes))
            except Exception as exc:
                manifest.append(f"{entry} — extraction failed")
                logger.warning("Skipping unreadable attachment %s (%s): %s", attachment_id, filename, type(exc).__name__)
                if report is not None:
                    report.record(filename, preview_url, "Unreadable", f"Extractor returned {type(exc).__name__}. Check the file or its extension.")
                continue
            if report is not None:
                if text:
                    outcome = ("Contains metadata-only tables"
                               if "raw rows omitted from full-text index" in text else "Extracted")
                    report.record(filename, preview_url, outcome)
                elif Path(filename).suffix.lower() in IMAGE_SUFFIXES:
                    report.record(filename, preview_url, "No OCR text")
                else:
                    report.record(filename, preview_url, "No searchable text", "The extractor found no searchable text.")
            if text:
                headings = re.findall(r"^## (.+)$", text, re.M)
                worksheets = [heading for heading in headings if heading.startswith(("Worksheet ", "Table"))]
                summary = f"searchable text, {len(headings)} sections"
                if worksheets:
                    summary += " (" + ", ".join(worksheets[:4]) + ("…" if len(worksheets) > 4 else "") + ")"
                manifest.append(f"{entry} — {summary}")
                attachment_version = (item.get("version") or {}).get("number")
                version_params = dict(parse_qsl(urlparse(link).query))
                if downloaded_url != link or version_params.get("version") != str(attachment_version):
                    attachment_version = None
                documents.append({
                    "id": f"attachment-{attachment_id}",
                    "title": f"{page['title']} — {filename}",
                    "url": preview_url,
                    "attachment_text": text,
                    "parent_id": page_id,
                    "inventory_scopes": scopes,
                    "protocol_scopes": p_scopes,
                    "ancestor_ids": [*ancestor_ids, page_id],
                    "attachment_version": attachment_version,
                })
            else:
                manifest.append(f"{entry} — no searchable text extracted")
    return documents


def _fetch_all_confluence_pages(
    auth_state_file: Path = AUTH_STATE_FILE,
    base_url: str = WIKI_BASE_URL,
    space_key: str = WIKI_SPACE_KEY,
    limit: int = 50,
    report: AttachmentReport | None = None,
) -> list[dict[str, Any]]:
    from playwright.sync_api import sync_playwright

    if not auth_state_file.is_file():
        raise CrawlerLoginRequired("The crawler has no saved wiki login.")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            context = browser.new_context(storage_state=str(auth_state_file))
            verify_crawler_session(context.request, base_url)
            try:
                return crawl_with_attachments(
                    context.request,
                    base_url=base_url,
                    space_key=space_key,
                    limit=limit,
                    report=report,
                )
            except CrawlerLoginRequired:
                raise
            except (RuntimeError, ValueError):
                # A crawl can encounter an SSO redirect or HTTP 200 HTML login page after the initial session check.
                # Confirm it is an auth failure before asking the operator to sign in.
                try:
                    verify_crawler_session(context.request, base_url)
                except CrawlerLoginRequired:
                    raise
                except Exception:
                    pass
                raise
        finally:
            browser.close()


def sync_space(
    export_dir: Path | None = None,
    fetch_pages_fn: Callable[[], Sequence[dict[str, Any]]] | None = None,
    get_page_fn: Callable[[str], Any] | None = None,
    reindex_fn: Callable[[], bool] | None = None,
    run_reindex: bool = True,
    base_url: str = WIKI_BASE_URL,
    space_key: str = WIKI_SPACE_KEY,
    limit: int = 50,
    attachment_report: Path | None = None,
) -> int:
    """Crawl Confluence completely before reconciling export_dir, then propagate reindex failures."""
    target_dir = WIKI_EXPORT_DIR if export_dir is None else Path(export_dir)
    report: AttachmentReport | None = None
    if get_page_fn is not None:
        pages: Sequence[dict[str, Any]] = crawl_confluence_pages(
            get_page_fn,
            base_url=base_url,
            space_key=space_key,
            limit=limit,
        )
    elif fetch_pages_fn is not None:
        pages = fetch_pages_fn()
    else:
        report = AttachmentReport() if attachment_report is not None else None
        pages = _fetch_all_confluence_pages(base_url=base_url, space_key=space_key, limit=limit, report=report)

    exported = reconcile_export_dir(target_dir, pages, base_url=base_url)
    logger.info("Exported %d documents from space %s into %s", exported, space_key, target_dir)
    if report is not None and attachment_report is not None:
        try:
            report.write(attachment_report)
        except OSError as exc:
            logger.warning("Could not write attachment report to %s: %s", attachment_report, exc)
    if run_reindex:
        ok = (reindex_fn or trigger_reindex)()
        if not ok:
            raise RuntimeError("Wiki export succeeded, but triggering /api/reindex failed.")
    return exported


def main() -> None:
    parser = argparse.ArgumentParser(description="Export Confluence Lab Wiki space for the RAG server.")
    parser.add_argument("--login", action="store_true", help="Open a browser to save SSO cookies.")
    parser.add_argument("--no-reindex", action="store_true", help="Export Markdown files without calling /api/reindex.")
    parser.add_argument("--attachment-report", type=Path, default=os.getenv("WIKI_ATTACHMENT_REPORT") or None,
                        help="Write the completed crawl's private HTML report to this path.")
    args = parser.parse_args()
    try:
        if args.login:
            interactive_login()
        else:
            sync_space(run_reindex=not args.no_reindex, attachment_report=args.attachment_report)
    except CrawlerLoginRequired as exc:
        set_crawler_login_required(CRAWLER_LOGIN_MARKER, True)
        message = "Wiki sync needs a new login. Run sync_wiki.py --login on the crawler host."
        notify_windows("Lab Wiki Sync", message)
        logger.error("%s %s", exc, message)
        raise SystemExit(1) from None
    set_crawler_login_required(CRAWLER_LOGIN_MARKER, False)


if __name__ == "__main__":  # pragma: no cover
    main()
