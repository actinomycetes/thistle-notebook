"""Confluence Wiki exporter for the Lab Wiki RAG backend.

- Uses a saved Playwright browser session (auth_state.json) so University SSO cookies work cleanly.
- Linearizes HTML tables into self-contained `- **Column**: Value | ...` records before Markdown
  conversion so plasmid/cell-line/strain table rows never lose their column headers when chunked.
- Saves Markdown files with YAML frontmatter under WIKI_EXPORT_DIR and triggers POST /api/reindex.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Sequence
from urllib.parse import urljoin, urlparse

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

WIKI_BASE_URL = os.getenv("WIKI_BASE_URL", "https://www.wiki.ed.ac.uk").rstrip("/")
WIKI_SPACE_KEY = os.getenv("WIKI_SPACE_KEY", "TAG")
WIKI_EXPORT_DIR = Path(os.getenv("WIKI_EXPORT_DIR", str(BASE_DIR / "wiki_export")))
AUTH_STATE_FILE = Path(os.getenv("AUTH_STATE_FILE", str(BASE_DIR / "auth_state.json")))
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
    clean_title = (title or "Untitled").replace('"', "'").replace("\n", " ").strip()
    body_md = linearize_html_tables(body_html)
    return (
        "---\n"
        f'title: "{clean_title}"\n'
        f'id: "{page_id}"\n'
        f'url: "{url}"\n'
        "---\n\n"
        f"{body_md}\n"
    )


def escape_ps_single_quoted(value: str) -> str:
    """Escape a string for safe inclusion inside a PowerShell single-quoted literal."""
    return (value or "").replace("\r", " ").replace("\n", " ").replace("'", "''")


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


def interactive_login() -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context()
        page = context.new_page()
        page.goto(f"{WIKI_BASE_URL}/display/{WIKI_SPACE_KEY}")
        input("Complete University SSO login in the browser window, then press Enter here… ")
        AUTH_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        context.storage_state(path=str(AUTH_STATE_FILE))
        _restrict_file_permissions(AUTH_STATE_FILE)
        browser.close()
    logger.info("Saved authenticated browser session to %s", AUTH_STATE_FILE)


def trigger_reindex(server_url: str = RAG_SERVER_URL, token: str | None = None) -> bool:
    lab_token = load_lab_token(env_token=token)
    if not lab_token:
        logger.warning("Skipping /api/reindex: LAB_ACCESS_TOKEN (or lab_token.txt) is not configured.")
        return False
    if httpx is None:
        logger.warning("Skipping /api/reindex: httpx is not installed.")
        return False
    try:
        res = httpx.post(
            f"{server_url.rstrip('/')}/api/reindex",
            headers={"Authorization": f"Bearer {lab_token}"},
            timeout=300.0,
        )
        res.raise_for_status()
        logger.info("Reindex succeeded: %s", res.json())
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

    Confluence Server/Data Center/Cloud returns `_links.next` whenever another page exists — even
    when the server caps page size below the requested `limit`. Only falls back to offset pagination
    when `_links` is completely absent.
    """
    links = payload.get("_links")
    base_parsed = urlparse(base_url)

    if isinstance(links, dict) and links:
        next_rel = str(links.get("next") or "").strip()
        if not next_rel:
            return None
        if next_rel.startswith(("http://", "https://")):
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
            logger.warning("Refusing cross-origin Confluence pagination link: %s", candidate)
            return None
        return None if candidate == current_url else candidate

    results = payload.get("results") or []
    if len(results) < fallback_limit:
        return None
    next_start = fallback_start + len(results)
    return (
        f"{base_url.rstrip('/')}/rest/api/content"
        f"?spaceKey={space_key}&type=page&expand=body.view&start={next_start}&limit={fallback_limit}"
    )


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
        body_html = str(
            item.get("body_html")
            if "body_html" in item
            else (((item.get("body") or {}).get("view") or {}).get("value", ""))
        )
        fname = safe_filename(title, page_id)
        md_content = render_page_markdown(title, page_id, page_url, body_html)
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


def _fetch_all_confluence_pages(
    auth_state_file: Path = AUTH_STATE_FILE,
    base_url: str = WIKI_BASE_URL,
    space_key: str = WIKI_SPACE_KEY,
    limit: int = 50,
) -> list[dict[str, Any]]:
    from playwright.sync_api import sync_playwright

    if not auth_state_file.is_file():
        raise FileNotFoundError(
            f"Missing {auth_state_file}. Run `python sync_wiki.py --login` first to authenticate."
        )

    all_pages: list[dict[str, Any]] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            context = browser.new_context(storage_state=str(auth_state_file))
            api = context.request
            start = 0
            endpoint: str | None = (
                f"{base_url.rstrip('/')}/rest/api/content"
                f"?spaceKey={space_key}&type=page&expand=body.view&start={start}&limit={limit}"
            )
            seen_endpoints: set[str] = set()
            while endpoint:
                if endpoint in seen_endpoints:
                    logger.warning("Stopping Confluence pagination on repeated URL: %s", endpoint)
                    break
                seen_endpoints.add(endpoint)

                resp = api.get(endpoint)
                if resp.status in (401, 403):
                    notify_windows("Lab Wiki Sync", "Session expired — run sync_wiki.py --login")
                    raise RuntimeError("Confluence session expired (HTTP 401/403). Re-run with --login.")
                if not resp.ok:
                    raise RuntimeError(f"Confluence API returned HTTP {resp.status}")
                payload: dict[str, Any] = resp.json()
                results = payload.get("results") or []
                all_pages.extend(results)
                endpoint = resolve_next_page_url(
                    base_url,
                    payload,
                    current_url=endpoint,
                    fallback_limit=limit,
                    fallback_start=start,
                    space_key=space_key,
                )
                start += len(results)
        finally:
            browser.close()
    return all_pages


def sync_space(
    export_dir: Path | None = None,
    fetch_pages_fn: Callable[[], Sequence[dict[str, Any]]] | None = None,
    reindex_fn: Callable[[], bool] | None = None,
    run_reindex: bool = True,
) -> int:
    """Crawl Confluence completely before reconciling export_dir, then propagate reindex failures."""
    target_dir = WIKI_EXPORT_DIR if export_dir is None else Path(export_dir)
    pages = (fetch_pages_fn or _fetch_all_confluence_pages)()
    exported = reconcile_export_dir(target_dir, pages)
    logger.info("Exported %d pages from space %s into %s", exported, WIKI_SPACE_KEY, target_dir)
    if run_reindex:
        ok = (reindex_fn or trigger_reindex)()
        if not ok:
            raise RuntimeError("Wiki export succeeded, but triggering /api/reindex failed.")
    return exported


def main() -> None:
    parser = argparse.ArgumentParser(description="Export Confluence Lab Wiki space for the RAG server.")
    parser.add_argument("--login", action="store_true", help="Open a browser to save SSO cookies.")
    parser.add_argument("--no-reindex", action="store_true", help="Export Markdown files without calling /api/reindex.")
    args = parser.parse_args()
    if args.login:
        interactive_login()
    else:
        sync_space(run_reindex=not args.no_reindex)


if __name__ == "__main__":  # pragma: no cover
    main()
