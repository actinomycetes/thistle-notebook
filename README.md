# Thistle Notebook — beta

Part of the Thistle suite, together with [Thistle Plot](https://github.com/actinomycetes/thistle-plot) (TP) and
[Thistle Flow](https://github.com/actinomycetes/thistle-flow) (TF).

**Current beta release · v0.10.0.** Check important AI answers against their sources and review suggested marks before using them.

A research notebook that answers from your own sources, similar in spirit to NotebookLM. It runs in your browser and uses
the University of Edinburgh's **ELM API** for its models. Add papers, rubrics and answers, datasets, drafts, images or
audio. Then ask questions with numbered citations, generate reports, and run statistics in **Thistle Plot** on your
original data.

**AI Assist** is a separate drawer for asking questions about an indexed lab wiki. It returns citations to the wiki
page or attachment it retrieved. The optional wiki backend can use local Ollama or ELM.

## Where your data goes

| What | Where it goes |
|---|---|
| Your files | Read **in this browser** (PDF, Word, PowerPoint and Excel are parsed locally). Never uploaded as files. |
| Notebooks (sources' text, chat, notes) | This browser's IndexedDB. **💾 Save** writes a `.tnote` file you control. |
| Text needed for a main notebook question | **ELM** (`https://elm.edina.ac.uk/api/v1`). 🏛 models run in University data centres and ☁ models are OpenAI under ELM's zero-data-retention terms. |
| AI Assist questions and recent turns | Sent to the configured lab wiki backend. The backend retrieves indexed wiki excerpts and sends them with the question to the selected local Ollama or ELM model. AI Assist chat history is saved in the browser. |
| Images, scanned PDF pages | ELM vision model (on-campus Qwen 3.5 / Mistral Small 4 by default). |
| Audio | ELM transcription (`whisper-1`, an OpenAI model, so it is blocked in on-campus-only notebooks). |
| Web search (optional) | Only your question, through ELM to an OpenAI model's web-search tool, **if ELM allows it for your key** (see below). Off in on-campus-only notebooks. |
| Statistics | Thistle Plot, running in the same browser tab. |
| 🔎 Suggested searches | Written by ELM, shown as links. A search site (PubMed, Europe PMC, Google Scholar, bioRxiv) receives **only the search words, only when you click** a link. The app never contacts these sites. |

The browser's Content Security Policy limits connections to this site, ELM, and the configured list of lab wiki origins,
which includes loopback port 8000 for local use. Libraries are loaded from cdnjs with Subresource Integrity hashes.
The browser forgets your ELM key when the tab closes unless you choose to remember it. If you select ELM in AI Assist,
the browser passes that key to the lab wiki backend so it can make the ELM request.

**On-campus-only notebooks** (tick it when creating the notebook, or use ✎ Notebook) can use only University-hosted
models, and web search is disabled. Use this for exam scripts, dissertations, unpublished or personal data.

## ELM policies
Using Thistle Notebook means using ELM, so the University's ELM policies and your School's rules on AI apply.
The app's **❓ Help** links to all of these:
- [Our AI principles](https://information-services.ed.ac.uk/computing/comms-and-collab/elm/our-ai-principles)
- [Responsible AI and safety](https://information-services.ed.ac.uk/computing/comms-and-collab/elm/responsible-ai-and-safety)
- [Use of Operational Data Policy (PDF)](https://edwebcontent.ed.ac.uk/sites/default/files/atoms/files/operational-data-policy.pdf)
- [Generative AI and data protection](https://data-protection.ed.ac.uk/guidance/generative-artificial-intelligence)
- Guidance for [staff](https://information-services.ed.ac.uk/computing/comms-and-collab/elm/generative-ai-guidance-for-staff), [students](https://information-services.ed.ac.uk/computing/comms-and-collab/elm/guidance-for-working-with-generative-ai) and [postgraduate researchers](https://information-services.ed.ac.uk/computing/comms-and-collab/elm/generative-ai-guidelines-for-students/generative-ai)
- [ELM FAQs](https://information-services.ed.ac.uk/computing/comms-and-collab/elm/elm-frequently-asked-questions-faqs)
- [API keys](https://elm.edina.ac.uk/documentation/docs/13-keys/)

## Getting started
1. Request an ELM API key: ELM → API keys → New Key Request.
2. Open Thistle Notebook → **⚙ Settings** → paste the key → **Test connection**.
3. **＋ Add sources**, set each source's **role** (Paper, Dataset, Rubric, Question, Answer/submission, My draft…), and
   tick the sources to use.
4. Pick a **Mode** and **Audience**, then ask, or use a **Studio** report.

## AI Assist

1. Open **📘 AI Assist** or press **Alt+W**. In **Settings**, verify your University Wiki personal access token (PAT).
   Use **How to create a wiki PAT** in Settings if you need one.
2. Select a local Ollama or University-hosted ELM model and ask a wiki question. ELM uses your own ELM API key. Each query uses your Wiki permissions for pages and attachments.
3. If the backend offers **Auto**, choose it in the model picker. Each answer shows the model that ran.

The configured owner can search the full synced index from the [owner URL](https://actinomycetes.github.io/thistle-notebook/?wiki-owner=1) with a current owner PAT.

See the [backend guide](server/rag-backend/README.md) for local setup, Auto configuration, and nightly maintenance on
macOS or Windows. The [synthetic benchmark guide](server/rag-backend/benchmark/README.md) covers model and host comparisons.
For smartphones and iPads at the bench, open the standalone [mobile Wiki Assist frontend](mobile/README.md) at
`mobile/` (`https://actinomycetes.github.io/thistle-notebook/mobile/`).

## Lab notebook (ELN) and Wikibench
Thistle Notebook can write your electronic lab notebook as you work, in the shape of the University's
[Wikibench](https://library.ed.ac.uk/research-support/research-data-service/during/open-research-tools/wikibench)
Confluence template (ISA: Investigation → Study → Assay).

- **📓 Lab note pane** (right). One notebook is one **Study** (title, investigation, purpose, description). Each
  **assay entry** becomes one Wikibench assay page, titled `YYYY-MM-DD Assay title`; pick entries from the menu and
  add them with ＋ New assay.
- **Entry types.** Wet, dry (computational) or hybrid. The type only sets the starting sections:
  - **Wet:** aim, materials, protocol, procedure log, results, analysis, conclusions.
  - **Dry:** data inputs and software/code/parameters instead of materials and protocol.
  - **Hybrid:** both sets.
- **Edit directly.** Each section is Markdown (✎, Ctrl/⌘+Enter saves). Refer to a wiki page (e.g. a protocol) as
  `[name](wiki:Exact page title)`; attach files under the sections and refer to them as
  `[label](attachment:file.csv)` or `![caption](attachment:image.png)`.
- **Or say it in the chat.** Choose the **Lab notebook** mode and describe what you did in your own words. The
  assistant proposes formal notebook text for the right section, with your numbers and units unchanged and `[check: …]`
  where something is missing. Under **Chat updates**:
  - **Ask me:** each proposal has **Accept / Edit / Reject**.
  - **Apply automatically:** proposals go straight in, labelled as such.
- **Adding chat material.** Chat answers and Thistle Plot results (with their figure as an attachment) can be added to
  any section with **📓 Add to lab note**.
- **Nothing is ever removed.** Every change is a new version, with time, author and how it was made (edited, from chat,
  restored).
  - **🕘** on a section lists its versions; restoring adds the old text as a new version.
  - Deleting an entry or an attachment is recorded as an event: it is hidden, kept, and can be restored.
  - **⋯ → Change log** lists every change, with a CSV export.
- **Users and keys.** Settings → Users and ELM keys: each person has a name (which signs their changes) and one or
  more ELM keys (keys are renewed yearly; the active one is used). Switch user with 👤 in the header. Names record
  authorship; they are not a login.
- **📋 Copy for wiki…** guides you through it:
  1. Click **Create assay** on your Study page and paste the title.
  2. Click **＋ → Markup → Confluence wiki** and paste the markup. It contains headings, tables, links to protocol
     pages, and images and links to attachments. Wikibench page templates add the attachments list themselves, so the
     `{attachments}` macro is off by default (Settings → *Attachments macro in wiki markup* adds it).
  3. Drag the attachments onto the page (**⤓ Attachments** downloads them).

  **Copy as formatted text** is the alternative: paste straight into the page body, without attachment links.
  `examples/wikibench/` has a ready-made paste test of the Wikibench example assay.
- **🔏 Finalising** (v0.9, ⋯ → Finalise this entry).
  - **Seal.** Signs the entry as complete and seals it with a SHA-256 fingerprint of its sections, recorded
    protocols and attachments.
  - **Locked afterwards.** The entry can no longer be edited. Changes, including chat updates, are added as dated
    **amendments** with a reason, below the sealed text.
  - **✍ Witness.** Another user can countersign. **🔍 Check seal** shows whether the entry still matches its seal,
    which detects changes made outside the app.
  - **Exports.** The wiki markup and Word export include the amendments and the finalisation line.
- **⤓ Word (.docx) with figures** (⋯ menu): the entry as a Word document with its attachment images embedded, e.g. for
  Confluence's Word import or for printing.
- **Saving.** Lab notes and attachments are saved in the `.tnote` file (format 3) with every version.
- **📚 Protocol library** (v0.8), shared by all notebooks in this browser. Each protocol has an owner (a user),
  a title, its wiki page title, tags and Markdown steps.
  - **Visibility.** 👥 **Public** protocols are visible to every user of this browser and go into shared library
    files; 🔒 **private** ones are visible only to their owner. This organises sharing; it does not protect secrets
    from someone using the same device.
  - **Changes.** Only the owner edits or deletes. Others can **⎘ Duplicate** a protocol into their own private copy,
    which records where it came from. Every edit is a new **version** with a change note; restoring adds a version;
    deleting and restoring are events (**My deleted**).
  - **Adding protocols.** **＋ New**, **⬆ From files** (Word, PDF, Markdown, text), **📋 Paste** (e.g. from the wiki
    page), or **📄 From a source** in the notebook.
  - **Library files.** **⤓ Save library** writes a `.tnote` library file (`"kind": "protocols"`): public protocols, plus
    your private ones only if you tick that. **📂 Open library** adds a colleague's file; protocols you already have gain
    their new versions, and nothing is removed or overwritten.
  - **📋 Copy for wiki** gives a protocol's wiki markup for a page under *Protocols*.
- **📁 Protocol folders** (v0.9). Keep the library on a drive, e.g. the University shared drive (DataStore). Choose a
  **lab folder** for public protocols and a **private folder** for each user (📚 Protocols → 📁 Folders…, or Settings).
  - **Files.** One file per protocol (`Title [id].tnote`). Saving reads the file first and merges, so two people editing
    the same protocol both keep their versions. Thistle Notebook never deletes files; Disconnect only forgets the folder.
  - **Sync.** Opening the library, or **↻ Sync**, brings in new protocols and colleagues' versions from the folders.
  - **Browsers.** Chrome and Edge keep the folders connected (after a restart, one click on **🔌 Reconnect**). Safari and
    Firefox cannot: they read a folder once per session, and each protocol has **⤓ Download file** to put into the
    folder by hand.
  - **Privacy.** Files are read and written on that drive by the browser; nothing is uploaded.
- **Using a protocol in an entry.** **📚 Add a protocol** under the Protocol section, or **📚 Protocol…** while
  editing, inserts `Followed [title](wiki:page) (protocol version n).` and your **deviations**.
  - The steps are copied in too when the protocol has no wiki page (optional otherwise).
  - The entry keeps a **frozen copy** of the version used, so later edits to the protocol never change the record
    (**Protocols recorded** under the section).
  - In the Lab notebook mode the assistant sees these copies and the library titles, so it can describe deviations
    against what was actually followed.

## Working in a notebook
- **Source tabs.** Keep several sets of sources in one notebook, for example "Papers", "Marking: group A" and
  "Marking: group B". Click a tab to show its sources; **tick** a tab to use its sources in chat and Studio. Only ticked
  sources in ticked tabs are used. A source can belong to several tabs (📁 under the source), e.g. one rubric for every
  group. Double-click a tab to rename it; ＋ adds one.
- **One chat, traceable.** The chat continues across tab changes. Each answer shows the tabs it used (📁 …). Clicking that
  lists the exact sources, and **Use the same tabs now** restores that selection.
- **Delete and re-run.** 🗑 deletes an answer, or a question together with its answers. **↻ Re-run** asks a question
  again with the tabs and model selected now; **↻ Regenerate** gives a new answer and keeps the old one for comparison.
- **Reuse earlier questions.** **✎ Copy to box**, the **🕘 Earlier questions** menu, or **↑ / ↓** in the empty box put
  an earlier question in the box to adjust. Nothing is sent until you press Send.
- **Moved files: 📂 Find files.** The notebook keeps the text of every source, so chat works without the original files.
  To open an original, re-read a file you edited, or analyse a table too large to keep, choose the folder or the
  files again (as in Thistle Flow). Matching names are linked for the session, and a file whose content changed is
  flagged with **↻ Re-read**. Moved or copied files are recognised by a fingerprint of their content, not by date.
- **Resizable panes.** Drag the lines between the three panes; double-click a line to reset it. Widths are remembered.
- **✕ Close** removes a notebook from this browser. It first asks whether to save it as a `.tnote` file if there are
  unsaved changes. Saved files open again with 📂 Open; your original files on disk are never touched.

## What it does
- **Research papers**: briefing documents, literature comparison tables, gaps and contradictions, **hypothesis
  generation** (testable, with proposed experiments), study guides. Optional web search adds cited `[W1]` findings (if available, see below).
- **Marking**: rubric + question + answers. Studio marks **each submission separately** against the rubric, with a
  per-criterion table, quoted evidence, flags for the marker, and a summary table of suggested marks. It can also check
  marking consistency, draft a model answer and marking guide, and draft student feedback. Every decision is yours.
- **Data analysis**: describes the design, finds problems (outliers, pseudo-replication, confounding, multiple
  comparisons), proposes analyses and next experiments. The AI **never calculates p-values**: see below.
- **Scientific writing**: abstracts, lay summaries, introductions, discussions, or a rewrite of your draft for
  **lay public / scientists in general / field experts**.
- Answers cite numbered passages; click a number to see it in the source.
- **Export** any report, note or answer (⤓ Export): **Word** (wide tables on landscape pages), **Excel** (every table as
  a sheet, numbers as numbers, plus a "Sources cited" sheet), **CSV** per table, Markdown, a standalone **HTML** page, or
  **Print / PDF**. Every table also has its own ⤓ Excel, ⤓ CSV and 📋 Copy table buttons (pastes as a table into
  Excel or Word). Files are generated in the browser.
- When the selected sources fit, their full text is sent; otherwise the most relevant passages are found by keyword +
  embedding search (embeddings from ELM, on-campus model preferred).
- **Model switching**: any chat model ELM offers your institution, with optional reasoning effort and OpenAI flex tier.
  ELM spend is shown in the header.

## Web search and ELM
**Status (Nov 2026): ELM refused web search for our API key on every route.** ELM's API description lists OpenAI's
web-search features, but ELM's own help does not mention web search. Everything else (sources, Studio, Thistle Plot,
exports) works without it.

- **⚙ Settings → 🌐 Test web search** tries each route with your key: the Responses API `web_search_preview` and
  `web_search` tools, and chat completions with `*-search-preview` models. It shows the outcome of each.
- **ELM's error replies have no CORS header**, so browsers cannot read them and report them as network failures. The app
  shows these as "ELM refused this request". The test offers a Terminal command that shows ELM's actual reason. It reads
  the key without displaying it, and the key stays on your computer.
- **A search only counts if ELM's reply proves a web search happened.** If no route works, the 🌐 option is switched
  off with the reason.
- **If a question asks for a web search but none ran,** the answer says why. The model is told so too, and suggests
  specific searches (database + query) you can run yourself.
- **Web search never runs in on-campus-only notebooks.**

### 🔎 Suggest searches (instead of web search)
Click **🔎 Suggest searches**, or the button in an answer's "No web search" note. ELM writes 3–6 targeted searches for
the question and the current answer: PubMed (with MeSH terms and field tags), Europe PMC, Google Scholar and bioRxiv.
Each search has an **Open** link, a **Since <year>** link (last 3 years) and a copy button. Download the papers you want,
add them with ＋ Add sources, and ask again, so that updates come from papers you have read.

Only the question and an excerpt of the answer go to ELM, not your sources. The model is told never to put personal or
confidential details in a query, and on-campus-only notebooks remind you to check the words before opening a link.

## Thistle suite integration
- **Statistics run in Thistle Plot.** When a test is needed, the assistant writes a small analysis request: the test
  plus which columns hold groups, values and subjects. Thistle Notebook builds TP's table **deterministically from your
  original file**; the AI never copies numbers. TP then runs the test inside the notebook (🔬 Thistle apps), and the
  results go back to the assistant for interpretation (Auto-run, at most 2 rounds by default). Each analysis card offers
  **⤓ .tplot** (open it in Thistle Plot) and **👁 Open in Thistle Plot**. Supported: descriptive, normality, t-tests,
  one-/two-way ANOVA, Mann–Whitney, Wilcoxon, Kruskal–Wallis, KS, correlation, regression, dose–response, Fisher,
  chi-square, Kaplan–Meier, p-value adjustment, volcano, PCA, heatmap and Rank Product.
- **Checks on each analysis (v0.5.0):** a dataset named in the request must be loaded (it is never swapped for another
  file); a paired test needs a subject column, and repeated measurements of one subject are averaged so each subject
  counts once; a two-way design sets both factor sizes; Dunnett with a control runs "vs control"; an option TP does not
  offer for the design, or a TP error, fails the analysis instead of being shown as a result.
- **More checks (v0.6.0, second statistical review):** a file named with its extension must match exactly, and a bare
  name only when one file matches; a control must be one of the chosen columns; pre-counted data must hold whole
  numbers of 0 or more (a combination with no row counts as 0 and is named); a two-way ANOVA takes its design from two
  factor columns and refuses options that disagree; subject IDs such as 001 keep their text; an option TP does not have
  stops the analysis.
- **v0.6.1:** two loaded files with the same name are refused; an option name that matches more than one TP option is
  refused; a wide two-way ANOVA keeps the factor sizes it was given; category columns keep the spelling from the file
  (1e3 stays 1e3), while NA, n/a and - stay missing.
- **v0.6.2:** an analysis card's ⤓ .tplot and 👁 use the table that run used (and say when the source has changed since),
  even after the source is removed; re-reading a source keeps the previous version if the new file cannot be read or
  saved; running an analysis marks the notebook as unsaved; citations open the right source after a notebook is saved
  and reopened; analyses run one at a time in Thistle Plot, so two cards can no longer get each other's results.
- **v0.6.3:** a failed rerun keeps the previous successful result (labelled, still downloadable) and the AI is told
  only about the failure; analyses use only datasets that are ticked, in an active tab and used by that answer; survival
  event codes other than 0/1 are refused; two columns with the same header must be renamed before use; a dataset too
  large to keep in the notebook can be analysed after linking its original (for that session); Excel exports keep
  out-of-range numbers such as 1e309 as text.
- **v0.6.4:** a wrong sheet name or two same-named files among the datasets an answer may use get their own error
  message (not "not ticked"); a text survival event such as "event" is refused as an invalid code, not dropped as missing.
- **v0.6.5:** the browser tab keeps Thistle Notebook's icon after Thistle Plot or Thistle Flow has been opened inside it
  (with Thistle Plot ≥ 0.19.1 and Thistle Flow ≥ 0.23.1).
- **v0.6.6:** switching notebooks quickly (or opening a .tnote while another notebook is loading) always ends on the one
  opened last, with its own sources and chat.
- **v0.7.0:** lab notebook — 📓 Lab note pane (Study + assay entries; wet, dry or hybrid), Markdown sections with every
  version kept (time, author, how), chat updates in the Lab notebook mode (Accept / Edit / Reject or automatic),
  attachments, Add to lab note from answers and Thistle Plot results, users with several ELM keys, and Copy for wiki
  (Confluence wiki markup with the attachments macro, or formatted text) for Wikibench. `.tnote` format 3.
- **v0.8.0:** 📚 protocol library — public / private protocols owned by users, versions with change notes, duplicate,
  delete / restore, import from files, pasted text or sources, library files that merge without removing anything, copy
  for the wiki; protocols inserted into entries with deviations and a frozen copy of the version used. The wiki markup
  no longer adds the attachments macro (Wikibench templates do; optional in Settings).
- **v0.9.0:** 📁 protocol folders (lab folder for public protocols, private folder per user; one file per protocol,
  merged on save, never deleted; Chrome / Edge keep them connected); 🔏 finalising entries with a SHA-256 seal, ✍
  witnessing by a second user, dated amendments with a reason, and a seal check; Word export of an entry with its
  figures embedded.
- **v0.10.0:** 📘 AI Assist for cited lab wiki answers, optional Auto model selection and per-answer model labels.
  The backend adds attachment indexing, Mac launchd jobs for nightly updates and incremental wiki sync, and a
  synthetic cross-platform benchmark.
- **Thistle Flow**: in 🔬 Thistle apps → Thistle Flow, load FCS files and gate as usual, then **⬇ Add TF statistics as
  source**. The population statistics become a dataset the assistant can analyse and send on to Thistle Plot. `.tflow`
  files can also be added as sources (gating hierarchy and samples).
- `.tplot` files can be added as sources (their data table and results).
- Files follow the suite conventions: `.tnote`, with `{"app": "Thistle Notebook", "format": 3, "appVersion", "kind"}`
  first. A Thistle Plot or Flow file opened by mistake gets a plain message.

Running TP/TF inside the notebook needs them on the **same site**, e.g. all three on `actinomycetes.github.io`. This
is the default when hosted there; the addresses can be changed in ⚙ Settings. Otherwise use the downloaded `.tplot` files.

## Running it
GitHub Pages serves `index.html`, `js/` and `css/` as they are, with no build step. Locally, the app uses ES modules,
so serve the folder that contains `thistle-notebook/`, `thistle-plot/` and `thistle-flow/` side by side:
```bash
cd ..   # the folder containing the three repositories
python3 -m http.server 8765
```
Then open http://localhost:8765/thistle-notebook/ (ELM accepts browser requests from any origin, including localhost).

## Tests
```bash
npm install && npx playwright install chromium   # once; thistle-plot/ must be checked out beside this repo
npm test                                          # no web server needed (tests/serve.cjs serves the files)
```
`tests/app.e2e.cjs` mocks ELM at its real address, so the security policy still applies. It drives every source type,
chat with citations and web search, a Thistle Plot ANOVA (values checked against the CSV), marking, Word/Excel/CSV/HTML
exports (file structure checked),
`.tnote` round trip, the on-campus restrictions, and the rule that no other host can be contacted.
`tests/labnote.e2e.cjs` covers the lab note and the Wikibench export, `tests/protocols.e2e.cjs` the protocol library,
`tests/eln.e2e.cjs` protocol folders, finalising (seal, witness, amendments) and Word export with figures.
`tests/workspace.e2e.cjs` covers source tabs, deleting, re-running and recalling questions, finding moved files,
resizable panes and closing notebooks. `tests/layouts.e2e.cjs` runs each table layout through the real Thistle Plot; results agree with SciPy (paired t,
Fisher, Pearson, ANOVA).

## Known limitations of v0.10.0
- AI Assist needs a configured backend and a completed wiki index. Its coverage follows the latest successful sync.
  Auto is available only when the backend advertises a configured alternate local model.
- The wiki export has not yet been tried on wiki.ed.ac.uk (see `examples/wikibench/README.md`). Nothing can be
  published to the wiki directly: the wiki does not accept requests from browser apps hosted elsewhere, so the route is
  copy and paste.
- Attachments are stored inside `.tnote` files (base64), so large images make large files.
- Without connected folders the protocol library lives only in this browser: connect folders, or save a library file
  as a backup (clearing site data deletes it). A notebook's `.tnote` carries only the frozen copies of the protocols
  its entries used.
- Folders stay connected only in Chrome and Edge; Safari and Firefox read a folder each session, and saving into it is
  by download.
- The seal shows whether an entry changed after finalising; it is not a qualified electronic signature.
- Not yet tried against the live ELM API with a real key (built from ELM's OpenAPI spec and help page). Things to
  check first: embeddings with the on-campus model and reasoning output from Qwen. Web search is refused by ELM (see above).
- ELM's error replies cannot be read by browsers. When ELM refuses a chat request, the app retries once without optional
  settings (thinking level, flex, length limit); otherwise it shows "ELM refused this request".
- Notebooks live in one browser profile; clearing site data deletes them, so save `.tnote` files for anything important.
- Browsers cannot remember where files are on disk: links made with 📂 Find files last until the page is closed.
- One request may not exceed ELM's 10 MiB limit; very large source sets are searched rather than sent whole.
- Scanned PDFs: the first 60 scanned pages are read. Excel dates appear as serial numbers. No web-page import (by design).
- The Thistle Flow import reads TF's Statistics table, so set up the statistics columns you need in TF first. Values are read at full precision (TF v0.21+); a blank cell (gate not measurable in that sample) stays missing, never 0.
