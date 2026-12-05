# Thistle Wiki Assist — Mobile & iPad Frontend

A standalone, smartphone and iPad optimised frontend for the **📘 Wiki Assist** (Lab Wiki RAG chat) feature of [Thistle Notebook](https://github.com/actinomycetes/thistle-notebook).

Built in the same zero-build vanilla HTML/CSS/ES-module style as the Thistle suite, ready to deploy directly to GitHub Pages or install to an iPhone/iPad Home Screen as a web app (PWA).

## Highlights

- **Phone & iPad native feel**
  - **iPhone / smartphone:** full-viewport (`visualViewport`) keyboard-aware layout, safe-area insets for notch/Dynamic Island/Home Indicator, slide-over chat history drawer, bottom-sheet model picker and settings, 16px inputs (no Safari auto-zoom), and 44px touch targets.
  - **iPad / tablet (≥ 820px):** persistent collapsible split-view chat sidebar + centred reading column for wide protocol and plasmid tables.
- **Full `rag_server.py` protocol compatibility**
  - Connects to `GET /api/health`, `GET /api/models`, and `POST /api/chat` (SSE streaming) with Bearer token authentication.
  - Supports **Local LLM (Ollama)** including **Auto** model routing and per-answer model labels (`Answered by …` / `Auto picked …`), plus optional **University ELM API** support with **🏛 On-campus only** guard.
  - Renders cited Markdown safely with `marked` + `DOMPurify` (SRI-verified), horizontally scrollable tables with one-tap **Copy table (TSV)**, wiki source pills with URL sanitization, **Copy**, native iOS/iPadOS **Share**, **Retry**, and **Stop**.
  - Saves chat threads locally in the browser with search, relative date grouping, and per-message or per-chat deletion.
- **Privacy & CORS**
  - Enforces a strict Content Security Policy matching Thistle Notebook (`connect-src 'self' https://elm.edina.ac.uk https://lab-wiki-rag.tagawa-lab.org http://localhost:8000 http://127.0.0.1:8000`).
  - Hosting on GitHub Pages under `https://actinomycetes.github.io/<repo>/` matches `DEFAULT_ALLOWED_ORIGINS` in `thistle-notebook/server/rag-backend/rag_server.py` out of the box and shares the `tn.wikiRag` / `tn.wikiRagToken` configuration keys if used alongside Thistle Notebook.
  - Lab access tokens and ELM keys default to `sessionStorage` unless **Remember on this device** is ticked.

## Running locally

```bash
python3 -m http.server 8765
```

Then open <http://localhost:8765/> (allowed by `rag_server.py`'s default `ALLOWED_ORIGINS`).

## Installing on iPhone or iPad

1. Open the deployed GitHub Pages URL in Safari.
2. Tap **Share → Add to Home Screen**.
3. Open **⚙ Settings**, enter the Lab Wiki RAG URL and lab access token, tick **Remember token on this device**, and tap **Save & test connection**.

## Tests

```bash
npm test
```
