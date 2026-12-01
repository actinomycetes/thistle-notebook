# Lab Wiki RAG Backend (Reference Implementation)

Companion FastAPI + Playwright hybrid RAG service for the **📘 Wiki AI** drawer in Thistle Notebook.

## Architecture

- **`sync_wiki.py`** — Exports Confluence wiki pages (via an authenticated browser session saved in `auth_state.json`), linearizes HTML tables into self-contained `- **Column**: Value | ...` records so plasmid/cell-line rows stay paired with their headers across chunks, writes Markdown with frontmatter under `wiki_export/`, and triggers `POST /api/reindex`.
- **`rag_server.py`** — Serves hybrid dense (`bge-m3` via Ollama) + sparse (`BM25Okapi`) retrieval fused with Reciprocal Rank Fusion (RRF), streaming cited answers over SSE (`POST /api/chat`) using either a local Ollama model or the University ELM API (using the caller's ELM key forwarded over HTTPS).

## Quick Start

```bash
cd server/rag-backend
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium

cp .env.example .env
# Generate and set LAB_ACCESS_TOKEN in .env (or lab_token.txt):
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

1. **Sync the wiki** (first run with `--login` opens a browser window for SSO):
   ```bash
   python sync_wiki.py --login
   python sync_wiki.py
   ```
2. **Start the RAG server**:
   ```bash
   uvicorn rag_server:app --host 127.0.0.1 --port 8000
   ```
3. **Connect from Thistle Notebook**:
   - Click **📘 Wiki AI** (or press `Alt+W`), open **⚙ Settings**, enter your server URL (`http://localhost:8000` locally or your Cloudflare Tunnel URL) and `LAB_ACCESS_TOKEN`, then click **Save & test connection**.

## Searchable wiki attachments

Each sync lists attachments on every page, follows pagination, and extracts supported files locally. The index stores the attachment filename, parent page, wiki preview link, and page, worksheet, or slide heading. Both Ollama and ELM search this same index. The model receives retrieved text excerpts. The export directory contains extracted Markdown and should receive the same access controls as the wiki content.

| File type | Searchable content |
| --- | --- |
| PDF | Embedded text by page. Install Tesseract on the sync host for local OCR of pages without a text layer. |
| Word (.docx) | Body paragraphs and table cells in document order. |
| Excel (.xlsx, .xlsm, .xls) | All worksheets with sheet names, row numbers, column positions and first-row labels. Formulas use cached values when available. |
| PowerPoint (.pptx) | Slide text, grouped shapes and tables, with slide numbers. |
| Older Word (.doc) and PowerPoint (.ppt) | Install `antiword` and `catppt` respectively on the sync host's PATH for plain-text extraction. |

Downloads use the existing authenticated wiki session and same-origin links. A failed listing or network download stops sync before reconciliation, preserving the previous export. An oversized or unreadable attachment is logged and omitted from the refreshed index. Other pages and files still sync. Unsupported extensions are ignored. Image-only pages without OCR output are logged. Files over 64 MiB and Office packages over 256 MiB expanded exceed the extractor limits. A completed sync removes text for deleted attachments and replaces earlier versions.

## Security Notes

- **Fail-closed authentication:** `rag_server.py` refuses requests with HTTP `503` if `LAB_ACCESS_TOKEN` / `lab_token.txt` is missing or still a placeholder, and compares Bearer tokens using `hmac.compare_digest`.
- **On-campus privacy:** When a Thistle Notebook is marked **🏛 On-campus only**, the client permits Local LLM (Ollama) or University-hosted ELM models (`org/name`) and blocks cloud ELM models.
- **CORS:** Restricted to `ALLOWED_ORIGINS` with `allow_credentials=False` and `allow_headers=["Authorization", "Content-Type"]`.
- **Secrets hygiene:** `.env`, `lab_token.txt`, `auth_state.json`, `wiki_export/`, and `rag_index/` are listed in `.gitignore`.

## Wire Protocol (`POST /api/chat`, `text/event-stream`)

- `data: {"type": "sources", "sources": [{"title": "...", "url": "...", "section": "..."}]}`
- `data: {"type": "token", "content": "..."}`
- `data: {"type": "error", "message": "..."}`
- `data: {"type": "done"}`

## Running Unit Tests

```bash
python3 -m unittest discover -s server/rag-backend/tests -v
```
