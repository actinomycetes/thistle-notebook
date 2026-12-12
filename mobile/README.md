# Thistle Wiki Assist — Mobile & iPad Frontend

A standalone, smartphone and iPad optimised frontend for the **📘 Wiki Assist** (Lab Wiki RAG chat) feature of [Thistle Notebook](https://github.com/actinomycetes/thistle-notebook).

Built in the same zero-build vanilla HTML/CSS/ES-module style as the Thistle suite, ready to deploy directly to GitHub Pages or install to an iPhone/iPad Home Screen as a web app (PWA).

## Highlights

- **Phone & iPad native feel**
  - **iPhone / smartphone:** full-viewport (`visualViewport`) keyboard-aware layout, safe-area insets for notch/Dynamic Island/Home Indicator, slide-over chat history drawer, bottom-sheet model picker and settings, 16px inputs (no Safari auto-zoom), and 44px touch targets.
  - **iPad / tablet (≥ 820px):** persistent collapsible split-view chat sidebar + centred reading column for wide protocol and plasmid tables.
- **Full `rag_server.py` protocol compatibility**
  - Verifies a personal Wiki PAT and checks the caller’s access to sources on each search.
  - Supports **Local LLM (Ollama)** including **Auto** model routing and per-answer model labels (`Answered by …` / `Auto picked …`), using the backend’s configured local models. Members can also select University-hosted ELM and enter their own ELM API key in Settings.
  - Renders cited Markdown safely with `marked` + `DOMPurify` (SRI-verified), horizontally scrollable tables with one-tap **Copy table (TSV)**, wiki source pills with URL sanitization, **Copy**, native iOS/iPadOS **Share**, **Retry**, and **Stop**.
  - Saves chat threads locally in the browser with search, relative date grouping, and per-message or per-chat deletion.
- **Privacy & CORS**
  - Enforces a strict Content Security Policy matching Thistle Notebook (`connect-src 'self' https://elm.edina.ac.uk https://lab-wiki-rag.tagawa-lab.org http://localhost:8000 http://127.0.0.1:8000`).
  - Hosting on GitHub Pages under `https://actinomycetes.github.io/<repo>/` matches `DEFAULT_ALLOWED_ORIGINS` in `thistle-notebook/server/rag-backend/rag_server.py` out of the box and shares the `tn.wikiRag` / `tn.wikiRagToken` configuration keys if used alongside Thistle Notebook.
  - By default, the PAT, ELM key, and Wiki Assist chats stay in memory for the current page. On personal devices (such as an iPhone/iPad Home Screen web app), users can opt in to remembering their Wiki PAT and/or ELM key in client-side browser storage (`localStorage` + `IndexedDB` backup, never cookies); chats remain in memory. Clear PAT or a confirmed credential rejection wipes stored credentials. If the wiki cannot verify access temporarily, search pauses and the saved credentials are kept. Open Settings and choose Verify wiki PAT with the PAT field blank to retry.

## Running locally

```bash
python3 -m http.server 8765
```

Then open <http://localhost:8765/> (allowed by `rag_server.py`'s default `ALLOWED_ORIGINS`).

## Installing on iPhone or iPad

1. Open the deployed GitHub Pages URL in Safari.
2. Tap **Share → Add to Home Screen**.
3. Open **⚙ Settings**, enter your University Wiki PAT, and tap **Verify wiki PAT**.

## Tests

```bash
npm test
```
