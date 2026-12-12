# Lab Wiki RAG Backend (Reference Implementation)

Companion FastAPI + Playwright hybrid RAG service for the **📘 AI Assist** drawer in Thistle Notebook.

## Wiki PAT activation pilot

Run the pilot separately from the production RAG service. It checks an Edinburgh wiki personal access token using the current-user REST endpoint and exchanges it for a 15-minute in-memory pilot session. Desktop and mobile AI Assist are locked until verification. The pilot chat uses a synthetic answer, and the pilot server does not load the wiki index or use an inference provider.

```bash
cd server/rag-backend
python -m uvicorn pat_pilot:app --host 127.0.0.1 --port 8766
```

Open the [desktop pilot](http://127.0.0.1:8766/?wiki-pat-pilot=1) or the [mobile pilot](http://127.0.0.1:8766/mobile/?wiki-pat-pilot=1) in a browser on the machine running the server. Enter the university wiki PAT in AI Assist Settings. The browser does not save the PAT, pilot session, or pilot chat. Reloading the tab requires verification again.

The **How to create a wiki PAT** help in both frontends opens Edinburgh's wiki and shows the steps under **Settings → Personal access tokens**. Copy the token before closing the creation dialog and use it only in the PAT field.

The pilot accepts PATs only on HTTP or HTTPS origins at `127.0.0.1` or `localhost`. Hosted copies show instructions for opening the local pilot. From the repository root, run `npm run test:wiki-pat-pilot` with Playwright and Chromium installed. Set `PAT_PILOT_TEST_PYTHON` to the interpreter with the backend dependencies if it differs from `python3`. The test starts a temporary service that verifies synthetic PATs.

## Wiki Assist access

On the [desktop](https://actinomycetes.github.io/thistle-notebook/) and [mobile](https://actinomycetes.github.io/thistle-notebook/mobile/) sites, each lab member verifies their own University Wiki PAT in AI Assist Settings. Each query checks the caller's access to the candidate pages and attachments before sending excerpts to inference or returning sources and inventory graphics. A page excerpt must match the current page rendered for that caller. An attachment must be readable, have a readable parent, and match the indexed version. Members reuse the shared index and include any item name or ID again in a follow-up.

The [desktop owner URL](https://actinomycetes.github.io/thistle-notebook/?wiki-owner=1) and [mobile owner URL](https://actinomycetes.github.io/thistle-notebook/mobile/?wiki-owner=1) grant full synced-index search after the backend verifies that a valid PAT belongs to the configured owner. This role can read indexed excerpts even when the Wiki currently denies the owner access to the source. To enable owner mode, set `WIKI_PAT_OWNER_USER_KEY` to the stable `userKey` returned by the Edinburgh Wiki's `GET /rest/api/user/current` for the owner account. Keep the PAT out of the environment file.

Both paths support configured loopback Ollama models with cloud disabled. Members can also choose a University-hosted ELM model using their own ELM API key. The backend always applies the on-campus policy to Wiki evidence sent to ELM. The Wiki PAT authenticates only to the Wiki. The browser keeps the PAT and chat in memory. Clearing or losing the PAT clears its chat. A verified replacement for the same account keeps the chat, and a successful switch to another account clears it. If the Wiki confirms that a PAT was rejected, verify a replacement in Settings. A temporary inability to verify access pauses search and allows a retry with the existing PAT. The deployment's lab token authenticates maintenance and health checks.

After upgrading, sync and reindex to populate stable page IDs and pinned attachment versions for permission-filtered search.

## Nightly crawler sign-in alerts

Before exporting pages, the nightly sync verifies its saved SSO session. If the wiki requires sign-in, the job stops before replacing the export or index. It logs the action needed and writes an empty, private `.login-required` marker next to the configured `AUTH_STATE_FILE`. Desktop and mobile AI Assist show a warning while that marker is present. Both check on connection and about every five minutes while open. Search continues against the last completed index.

The crawler operator runs `python sync_wiki.py --login` on the crawler host using the deployment environment, completes university SSO, and reruns the nightly job or waits for the next scheduled run. A verified interactive login or a successful sync clears the warning. Wiki outages do not create a sign-in warning.

## Architecture

- **`sync_wiki.py`** — Exports Confluence wiki pages (via an authenticated browser session saved in `auth_state.json`), linearizes HTML tables into self-contained `- **Column**: Value | ...` records so plasmid/cell-line rows stay paired with their headers across chunks, writes Markdown with frontmatter under `wiki_export/`, and triggers `POST /api/reindex`.
- **`rag_server.py`** — Serves hybrid dense (`bge-m3` via Ollama) + sparse (`BM25Okapi`) retrieval fused with Reciprocal Rank Fusion (RRF), streaming cited answers over SSE using local Ollama for both PAT routes and University-hosted ELM for the member route.

## Quick Start

```bash
cd server/rag-backend
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium

umask 077
cp .env.example .env
python -c "import secrets; open('lab_token.txt', 'x').write(secrets.token_urlsafe(32) + '\n')"
```

1. **Configure the backend.** In `.env`, set the wiki URL and space key. Keep `LAB_ACCESS_TOKEN` empty to use the
   generated token file. Start Ollama locally with the configured embedding model and any local chat models you want
   to use. The example uses `bge-m3` and `qwen2.5:7b`.
2. **Start the RAG server** and leave it running:
   ```bash
   uvicorn rag_server:app --host 127.0.0.1 --port 8000
   ```
3. **Sync the wiki from a second terminal** with the same environment. Complete SSO in the browser before running
   the sync. The sync uploads no files to the wiki and asks the local backend to index the export.
   ```bash
   python sync_wiki.py --login
   python sync_wiki.py
   ```
4. **Connect from Thistle Notebook.** Verify a University Wiki PAT in AI Assist Settings on the official desktop or mobile site. For local browser testing, use the synthetic PAT pilot above.

## Auto model selection

Set `OLLAMA_AUTO_COMPLEX_MODEL` to an installed chat model tag to offer **Auto** in the Notebook's local model picker. Lookups use `DEFAULT_LOCAL_MODEL`. Requests for comparison, synthesis, or calculation with retrieved evidence can use the configured model. The router uses the question and retrieved source sections, with one local model-list lookup when needed. If the alternate model is unavailable, it uses the default. The chat shows the selected model on each answer and preserves the label in chat history. Manual model selection remains available.

## Searchable wiki attachments

Each sync lists attachments on every page, follows pagination, and extracts supported files locally. The index stores the attachment filename, parent page, wiki preview link, and page, worksheet, or slide heading. Both Ollama and ELM search this same index. The model receives retrieved text excerpts. The export directory contains extracted Markdown and should receive the same access controls as the wiki content.

| File type | Searchable content |
| --- | --- |
| PDF | Embedded text by page. Install Tesseract on the sync host for local OCR of pages without a text layer. AES support requires the installed PDF cryptography dependency and access to the document. |
| Word (.docx) | Body paragraphs and table cells in document order. |
| Excel (.xlsx, .xlsm, .xls) | Worksheets with sheet names, row numbers, column positions and first-row labels. Formulas use cached values when available. The legacy XLS reader retries with Calamine if xlrd cannot locate a workbook stream due to an indexing error. |
| PowerPoint (.pptx) | Slide text, grouped shapes and tables, with slide numbers. |
| Older Word (.doc) and PowerPoint (.ppt) | `antiword` for Word, with built-in `textutil` as a macOS fallback. `catppt` for PowerPoint. |
| CSV and TSV | Delimited text with row and column positions. Large tables use the same metadata-only summary as workbooks. |
| Plain text and Markdown (.txt, .md, .markdown) | Searchable source text linked to the attachment. |
| PNG, JPEG, and TIFF | Local Tesseract OCR with image page labels. |

Downloads use the existing authenticated wiki session and same-origin links. A failed listing or network download stops sync before reconciliation, preserving the previous export. An oversized or unreadable attachment is logged and omitted from the refreshed index. Other pages and files still sync. Unsupported extensions are ignored. Image-only pages without OCR output are logged. Files over 64 MiB and Office packages over 256 MiB expanded exceed the extractor limits.

The image reader also accepts HEIC and HEIF, including HEIC images uploaded with a JPEG extension. If a DOCX has no searchable text, the sync sends supported images embedded in the document to local OCR. Both paths pass images to OCR in memory. Citations keep the original wiki links and no intermediate PDF is written.

Each page gets a **Wiki attachments** section with filenames, wiki preview links, and extraction summaries. Attachments retain their parent page ID and page ancestry. AI Assist reserves results for inventory evidence when a question asks for a database, stock, order, or location. Inventory sources include database-titled pages, Other Databases, Order Request / Purchased Items, the cell-list page, their descendants, and their attachments. Naming or linking an inventory page focuses retrieval on that page and its descendants while retaining general results for experimental context. Location questions favor excerpts with storage fields. Order questions rank excerpts by relevance.

In inventory worksheets, an exact cell type ID can match dated rows that continue the preceding ID. The backend looks up every matching batch in the indexed inventory and groups recorded locations by batch, rack, and level. AI Assist highlights the recorded positions in a 10×10 grid numbered down each column from left to right. The browser preserves explicit restrictions and links to the source worksheet.

Set `WIKI_ATTACHMENT_REPORT` to an absolute file path in an existing private directory to get an owner-only HTML report after each completed crawl. It lists counts by format and outcome and links unreadable attachments, oversized files, and text documents with no searchable text. Images with no OCR output are counted without individual review links. Keep the report outside the export and repository directories. For a single sync, use `--attachment-report PATH`.

Large tables keep the file and sheet labels, non-empty row count, populated column count, detected headers, and a link to the full attachment. The index excludes their data rows, including preview rows. The defaults are more than 2,000 rows, 600,000 rendered characters, or more than 40 populated columns and 100 rows. Adjust the worksheet and delimited-table limits with `MAX_ATTACHMENT_SHEET_ROWS`, `MAX_ATTACHMENT_SHEET_CHARS`, `MAX_ATTACHMENT_SHEET_COLS_FULL`, and `MAX_ATTACHMENT_SHEET_WIDE_ROWS`. Each attachment is capped at `MAX_ATTACHMENT_CHARS` (600,000 by default). A completed sync removes text for deleted attachments and replaces earlier versions.

## Production Deployment & Nightly Auto-Update

### macOS launchd

`scripts/macos_nightly.py` prepares three launch agents for the API, native
Ollama, and nightly maintenance at 03:00 local time. Use the backend virtual
environment to run the preparer so the same Python installation is available
for future releases. The data and deployment directories must be private.

```sh
python scripts/macos_nightly.py prepare \
  --root "/absolute/private/deployment" \
  --repo "/absolute/thistle-notebook-checkout" \
  --env-file "/absolute/private/.env" \
  --browsers "/absolute/playwright-browsers" \
  --ollama "/absolute/ollama" \
  --models "/absolute/ollama-models"
```

The checkout's `origin` must point to the deployment repository. Set
`RAG_SERVER_URL` and `OLLAMA_BASE_URL` to explicit `http://127.0.0.1` endpoints.
Set the export, index, SSO state, and token paths to their absolute private
locations. For the first start, stop any staging listeners using those ports
after their index build completes. Install the prepared jobs in the
logged-in user's launchd domain:

```sh
mkdir -p "$HOME/Library/LaunchAgents"
for job in ollama api nightly; do
  name="org.thistle.notebook.$job.plist"
  install -m 600 "/absolute/private/deployment/jobs/$name" "$HOME/Library/LaunchAgents/$name"
  launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/$name"
done
```

The nightly runner uses a lock and defers if an index build is running or the
API's state is unknown. It fetches fast-forward revisions, prepares and tests a
separate release, then switches the active release and verifies the restarted
API with its existing index. It rolls back a failed restart. Sync runs from
the verified release and reuses unchanged embeddings. Logs stay under the
private deployment directory. The jobs start after user login. Verify this
startup behavior and complete a successful nightly run before moving public
traffic.

### Windows Task Scheduler

The production Windows host deploys directly from `origin/main` using the tracked scripts under `server/rag-backend/scripts/`, while keeping all secrets, auth state, exports, indexes, and logs outside Git in `C:\wiki-sync-data` (configurable via `RAG_DATA_DIR`):

- **`scripts/run_server.ps1`** — Startup wrapper for `LabWikiRagServer`. Refreshes `PATH`/`ANTIWORDHOME`, auto-detects the Python venv (`RAG_VENV_DIR`, `C:\wiki-sync\venv`, or `server/rag-backend/.venv`), sets `RAG_ENV_FILE=<DataDir>\.env`, waits up to 20s for Ollama (`http://127.0.0.1:11434/api/tags`, launching `ollama serve` hidden if needed), and runs `uvicorn rag_server:app` logging to `<DataDir>\server.log`.
- **`scripts/run_sync.ps1`** — Nightly **03:00 AM** runner for `LabWikiSync`. Refreshes Machine + User `PATH` and `ANTIWORDHOME` (so `git`, `tesseract`, `antiword`, and `catppt` resolve under Task Scheduler), acquires a PID- and stale-aware lockfile (`<DataDir>\sync.lock`, 4-hour expiry), and checks `GET /api/health` for `reindexing: true`. If a long indexing build is still in progress, it skips the repo update/server restart on that day, waits for the active indexing to finish, and then runs `sync_wiki.py` to reconcile and incrementally index newly added files. Otherwise it fast-forward pulls `origin/main`, and **when the checked-out revision differs from the last verified deployment** installs `requirements.txt`, restarts `LabWikiRagServer` (cleaning up any lingering `rag_server:app` processes), and polls `GET /api/health` with `<DataDir>\lab_token.txt` (stripping any UTF-8 BOM) until `status == "ok"` before recording the revision in `<DataDir>\deployed-revision.txt` and running `sync_wiki.py`. A missing marker causes a one-time verified deployment. If an active reindex cannot subsequently be confirmed idle, the runner defers sync. It logs to `<DataDir>\sync.log`.
- **`scripts/register_windows_tasks.ps1`** — Idempotent Administrator installer that registers `LabWikiRagServer` (AtStartup, `S4U` logon) and `LabWikiSync` (Daily at `03:00`, `S4U` logon, 12-hour execution limit) pointing directly to the repository scripts.
- **`scripts/benchmark_models.py`** — Multi-turn speed and answer-comparison harness for evaluating installed local Ollama models against a live Lab Wiki server using the owner PAT and `POST /api/owner/chat`.
- **`benchmark/`** — Unified, privacy-safe cross-platform benchmark kit (`suite.json`, `run.py`, `compare.py`, `README.md`) for reproducible multi-model and cross-host comparisons (e.g., Mac Studio vs. Windows Geekom A8) against an isolated loopback backend without private wiki data.

### Contributor & Agent Guardrails

Because the host automatically pulls `origin/main` daily at **03:00 AM** before running `sync_wiki.py`:

- **Keep `main` always deployable:** Never merge broken imports, untested server changes, or half-finished migrations to `main`.
- **Keep `requirements.txt` complete:** Every new third-party Python import in `rag_server.py`, `sync_wiki.py`, or `wiki_attachments.py` must be added to `server/rag-backend/requirements.txt`.
- **Provide safe defaults for new `.env` settings:** Any newly introduced environment variable must fall back cleanly to a safe default (or include explicit migration notes) so unattended restarts never break on existing `.env` files.
- **Keep runtime state outside Git:** Never commit secrets, tokens, SSO cookies, exports, indexes, or logs from `C:\wiki-sync-data` (`.env`, `lab_token.txt`, `auth_state.json`, `wiki_export/`, `rag_index/`, `*.log`, `sync.lock`).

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
