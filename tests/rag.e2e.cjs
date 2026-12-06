// E2E tests for the Lab Wiki RAG Assistant drawer (js/rag.js, css/rag.css, index.html CSP).
// Exercises real browser CSP against https://lab-wiki-rag.tagawa-lab.org (mocked via Playwright routing),
// SSE streaming + DOMPurify Markdown rendering, XSS source URL sanitization, On-campus privacy guard,
// signed ELN insertion (normal revision + finalised-entry amendment + seal check), rich-editor cursor insertion,
// per-notebook history isolation (including in-flight notebook switches), and incomplete/interrupted stream handling.
const { chromium } = require('playwright');
const serveSuite = require('./serve.cjs');
const fs = require('fs'), path = require('path');

const CDN = process.env.CDN_DIR || '';
const BASE = process.env.TN_URL || 'http://localhost:8765/thistle-notebook/index.html';
const RAG_ORIGIN = 'https://lab-wiki-rag.tagawa-lab.org';
const log = [];
const ok = (c, m) => { log.push((c ? 'PASS ' : 'FAIL ') + m); if (!c) process.exitCode = 1; };

(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1500, height: 950 } });
  await ctx.grantPermissions(['clipboard-read', 'clipboard-write'], { origin: 'http://localhost:8765' });
  if (!process.env.TN_URL) await serveSuite(ctx);
  if (CDN) {
    await ctx.route('https://cdnjs.cloudflare.com/**', r => {
      const f = path.join(CDN, r.request().url().replace('https://cdnjs.cloudflare.com/ajax/libs/', '').replace(/\//g, '__'));
      fs.existsSync(f) ? r.fulfill({ body: fs.readFileSync(f), contentType: 'application/javascript' }) : r.continue();
    });
  }

  await ctx.route('https://elm.edina.ac.uk/api/v1/**', r => {
    const p = new URL(r.request().url()).pathname.replace('/api/v1', '');
    const cors = { 'Access-Control-Allow-Origin': 'http://localhost:8765' };
    if (p === '/models') return r.fulfill({ json: { data: [{ id: 'Qwen/Qwen3.5-397B-A17B-FP8' }, { id: 'gpt-4o' }] }, headers: cors });
    if (p === '/costs') return r.fulfill({ json: { usage: 0, limit: 50, currency: 'GBP' }, headers: cors });
    r.fulfill({ status: 404, json: {}, headers: cors });
  });

  let reindexing = true;
  let localAuto = true;
  let taggedGemmaOnly = false;
  const ragRequests = [];
  let releaseDelayedChat = null;
  await ctx.route(`${RAG_ORIGIN}/**`, async r => {
    const req = r.request();
    const url = new URL(req.url());
    const cors = {
      'Access-Control-Allow-Origin': 'http://localhost:8765',
      'Access-Control-Allow-Headers': 'Authorization, Content-Type',
      'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
    };
    if (req.method() === 'OPTIONS') return r.fulfill({ status: 204, headers: cors });
    const auth = req.headers()['authorization'] || '';
    if (auth !== 'Bearer lab-test-token-42') {
      return r.fulfill({ status: 401, json: { detail: 'Invalid lab access token.' }, headers: cors });
    }
    if (url.pathname === '/api/health') {
      const auto = localAuto ? { local_auto: true, local_auto_complex_model: 'gemma4:26b-a4b-it-mtp-q4_K_M' } : {};
      return r.fulfill({ json: { status: 'ok', reindexing, indexed_chunks: 10797, default_local_model: 'qwen2.5:7b', default_elm_model: 'gpt-4o', ...auto }, headers: cors });
    }
    if (url.pathname === '/api/models') {
      if (taggedGemmaOnly) {
        return r.fulfill({ json: { default_local_model: 'qwen2.5:7b', local_models: ['qwen2.5:7b', 'gemma4:12b-it-q4_K_M', 'gemma4:26b-a4b-it-mtp-q4_K_M'] }, headers: cors });
      }
      return r.fulfill({ json: { default_local_model: 'qwen2.5:7b', default_elm_model: 'gpt-4o', local_models: ['qwen2.5:7b', 'qwen2.5:14b', 'gemma4:12b', 'gemma4:26b', 'phi4:14b', 'phi4:latest', 'gemma4:latest'] }, headers: cors });
    }
    if (url.pathname === '/api/chat') {
      const body = JSON.parse(req.postData() || '{}');
      ragRequests.push(body);
      const q = String(body.query || '');
      if (q.includes('SIMULATE_PROVIDER_ERROR')) {
        const sse = [
          `data: ${JSON.stringify({ type: 'sources', sources: [{ title: 'Partial Source', url: 'https://www.wiki.ed.ac.uk/display/TAG/Partial', section: 'Notes' }] })}`,
          `data: ${JSON.stringify({ type: 'token', content: 'Partial unverified text before crash' })}`,
          `data: ${JSON.stringify({ type: 'error', message: 'Upstream Ollama provider failed' })}`,
          `data: ${JSON.stringify({ type: 'done' })}`,
        ].join('\n\n') + '\n\n';
        return r.fulfill({ body: sse, headers: { ...cors, 'Content-Type': 'text/event-stream' } });
      }
      if (q.includes('SIMULATE_TRUNCATED_EOF')) {
        const sse = [
          `data: ${JSON.stringify({ type: 'sources', sources: [{ title: 'Truncated Source', url: 'https://www.wiki.ed.ac.uk/display/TAG/Trunc', section: 'Notes' }] })}`,
          `data: ${JSON.stringify({ type: 'token', content: 'Truncated text without done event' })}`,
        ].join('\n\n') + '\n\n';
        return r.fulfill({ body: sse, headers: { ...cors, 'Content-Type': 'text/event-stream' } });
      }
      if (q.includes('SIMULATE_DELAYED_INFLIGHT')) {
        await new Promise(resolve => { releaseDelayedChat = resolve; });
        const sse = [
          `data: ${JSON.stringify({ type: 'sources', sources: [{ title: 'Notebook A Secret', url: 'https://www.wiki.ed.ac.uk/display/TAG/Secret', section: 'A' }] })}`,
          `data: ${JSON.stringify({ type: 'token', content: 'Delayed response belonging strictly to Notebook A.' })}`,
          `data: ${JSON.stringify({ type: 'done' })}`,
        ].join('\n\n') + '\n\n';
        return r.fulfill({ body: sse, headers: { ...cors, 'Content-Type': 'text/event-stream' } });
      }
      const sse = [
        `data: ${JSON.stringify({
          type: 'sources',
          model: body.model === 'auto' ? 'gemma4:26b-a4b-it-mtp-q4_K_M' : body.model || 'qwen2.5:7b',
          auto_model: body.model === 'auto',
          ...(q.includes('C9001') ? {
            inventory_boxes: [{
              item: 'C9001', rack: 'RZ3', level: 5, batch: '2025-12-02', slots: [10, 11, 100],
              restricted: true, url: 'https://www.wiki.ed.ac.uk/display/TAG/Fixtures', sheet: 'Worksheet Fixtures',
            }],
          } : {}),
          sources: [
            { title: 'Cell Line Inventory', url: 'https://www.wiki.ed.ac.uk/display/TAG/Cell+Lines', section: 'LN2 Stocks' },
            { title: 'Malicious Link', url: 'javascript:alert(1)', section: 'Injected' },
          ],
        })}`,
        `data: ${JSON.stringify({ type: 'token', content: '**HEK293T-KO** is stored in **LN2 Tank B, Box 4**.\n\n| Construct | Marker |\n| --- | --- |\n| pLV-123 | Puromycin |' })}`,
        `data: ${JSON.stringify({ type: 'done' })}`,
      ].join('\n\n') + '\n\n';
      return r.fulfill({ body: sse, headers: { ...cors, 'Content-Type': 'text/event-stream' } });
    }
    r.fulfill({ status: 404, json: { detail: 'Not found' }, headers: cors });
  });

  const page = await ctx.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  page.on('dialog', d => d.accept(d.type() === 'prompt' ? 'A. Researcher' : undefined));
  await page.addInitScript(() => { sessionStorage.setItem('tn.key', 'elm-test-key'); });
  await page.goto(BASE);
  await page.waitForSelector('#btnWikiRag');

  // 1. Open drawer via topbar button, configure settings, verify health + /api/models dropdown + token session-only default
  await page.click('#btnWikiRag');
  await page.waitForSelector('#wikiRagDrawer.open');
  ok(await page.isVisible('#wikiRagSettings'), 'settings open automatically when no lab token is set');
  await page.fill('#ragCfgUrl', RAG_ORIGIN);
  await page.fill('#ragCfgToken', 'lab-test-token-42');
  await page.click('#ragCfgSave');
  await page.waitForSelector('#wikiRagStatus.ok');
  ok((await page.textContent('#wikiRagStatus')).includes('10,797'), 'health check connects over CSP-allowed RAG origin and shows chunk count');
  ok((await page.textContent('#wikiRagStatus')).includes('Reindexing'), 'active build appears in the drawer');
  reindexing = false;
  await page.waitForFunction(() => document.querySelector('#wikiRagStatus')?.textContent === 'Connected (10,797 chunks)');
  ok(true, 'an open drawer refreshes the badge when the build finishes');
  const quickOpts = await page.$$eval('#wikiRagQuickModel option', els => els.map(o => ({ value: o.value, text: o.textContent })));
  ok(quickOpts.some(o => o.value === 'qwen2.5:7b' && o.text.includes('Faster') && o.text.includes('Server default')), 'quick model dropdown displays plain-English 7b description and Server default');
  ok(quickOpts.some(o => o.value === 'qwen2.5:14b' && o.text.includes('Higher accuracy')), 'quick model dropdown displays plain-English 14b description');
  ok(quickOpts.some(o => o.value === 'gemma4:12b' && o.text === 'gemma4:12b (Balanced — strong structured extraction & long context)'), 'quick model dropdown displays gemma4:12b plain-English description');
  ok(quickOpts.some(o => o.value === 'gemma4:26b' && o.text === 'gemma4:26b (MoE — 26B table accuracy at ~4B token speed)'), 'quick model dropdown displays gemma4:26b plain-English description');
  ok(quickOpts.some(o => o.value === 'phi4:14b' && o.text === 'phi4:14b (STEM reasoning · 16K context)'), 'quick model dropdown displays phi4:14b plain-English description');
  ok(quickOpts.some(o => o.value === 'phi4:latest' && o.text === 'phi4:latest (STEM reasoning · 16K context)'), 'quick model dropdown normalizes :latest suffix for phi4 while preserving raw option value');
  ok(quickOpts.some(o => o.value === 'gemma4:latest' && o.text === 'gemma4:latest (Balanced — strong structured extraction & long context)'), 'quick model dropdown normalizes :latest suffix for gemma4 while preserving raw option value');
  await page.selectOption('#wikiRagQuickModel', 'qwen2.5:14b');
  const storedInLocal = await page.evaluate(() => localStorage.getItem('tn.wikiRagToken'));
  const storedInSession = await page.evaluate(() => sessionStorage.getItem('tn.wikiRagToken'));
  ok(storedInLocal === null && storedInSession === 'lab-test-token-42', 'lab access token defaults to sessionStorage only (not localStorage)');

  // 2. Stream a RAG query, verify selected 14b model sent, Markdown renders properly, and XSS URL is stripped
  await page.fill('#wikiRagInput', 'Where is HEK293T-KO stored?');
  await page.click('#wikiRagSubmit');
  await page.waitForSelector('.wiki-rag-msg.assistant .wiki-rag-actions:not([hidden])');
  ok(ragRequests.at(-1)?.model === 'qwen2.5:14b', 'quick model selector passes chosen model ID (qwen2.5:14b) in /api/chat');
  ok((await page.textContent('.wiki-rag-model')) === 'Answered by Qwen 2.5 14B', 'Manually selected model is named on the answer');
  ok(!await page.isVisible('#wikiRagAutoHint'), 'Auto help is hidden for a manual choice');
  const bodyHtml = await page.innerHTML('.wiki-rag-msg.assistant .wiki-rag-body');
  const bodyText = await page.textContent('.wiki-rag-msg.assistant .wiki-rag-body');
  ok(!bodyText.includes('[object HTMLDivElement]') && bodyHtml.includes('<strong>HEK293T-KO</strong>') && bodyHtml.includes('<table>'), 'SSE answer renders formatted Markdown and tables via js/md.js');
  const links = await page.$$eval('.wiki-rag-source-pill', els => els.map(e => ({ tag: e.tagName, href: e.getAttribute('href'), text: e.textContent })));
  ok(links.some(l => l.tag === 'A' && l.href === 'https://www.wiki.ed.ac.uk/display/TAG/Cell+Lines'), 'valid https Wiki source link is clickable');
  ok(links.every(l => !String(l.href || '').toLowerCase().startsWith('javascript:')), 'javascript: source URL is sanitized to a non-clickable span');

  // 3. ELN integration: 📓 Add to lab note ▾ adds cited Markdown to a signed lab note entry
  await page.click('#wikiRagClose');
  await page.click('#labPanel button:has-text("New assay")');
  await page.fill('#modalBody input[type=text]', 'Cell line thaw check');
  await page.click('#modalBody button:has-text("Create")');
  await page.waitForSelector('#labEntry');

  await page.click('#btnWikiRag');
  await page.waitForSelector('#wikiRagDrawer.open');
  await page.click('.wiki-rag-msg.assistant .lab-add-btn');
  await page.waitForSelector('#popover:not([hidden])');
  await page.click('#popover .menu-item:has-text("Procedure log")');
  await page.waitForFunction(() => (document.querySelector('#labPanel .lab-sec[data-key="procedure"]')?.textContent || '').includes('HEK293T-KO'));
  ok((await page.textContent('#labPanel .lab-sec[data-key="procedure"]')).includes('Lab Wiki sources'), '📓 Add to lab note appends cited Wiki answer into the signed ELN section');

  // 4. Direct insertion into an open Lab note rich editor
  await page.click('#wikiRagClose');
  await page.click('#labPanel .lab-sec[data-key="results"] button[title="Edit this section"]');
  await page.waitForSelector('#labPanel .lab-edit');
  await page.keyboard.press('Alt+w');
  await page.waitForSelector('#wikiRagDrawer.open');
  await page.click('.wiki-rag-msg.assistant button:has-text("Insert at cursor")');
  await page.click('#wikiRagClose');
  const richText = await page.textContent('#labPanel .lab-edit .lab-rich');
  ok(richText.includes('HEK293T-KO') && richText.includes('pLV-123'), 'Insert at cursor inserts cited Wiki answer into the open Word-style editor');
  await page.click('#labPanel .lab-edit button:has-text("Save")');
  await page.waitForSelector('#labPanel .lab-sec[data-key="results"] .lab-md');

  // 5. Finalised-entry amendment path: adding AI Assist answer to a finalised entry creates a signed amendment and preserves the SHA-256 seal
  await page.click('#labPanel .lab-menu-btn');
  await page.click('#popover .menu-item:has-text("Finalise")');
  await page.click('#modalBody button:has-text("🔏 Finalise")');
  await page.waitForSelector('#labPanel .lab-final');

  await page.click('#btnWikiRag');
  await page.waitForSelector('#wikiRagDrawer.open');
  await page.click('.wiki-rag-msg.assistant .lab-add-btn');
  await page.waitForSelector('#popover:not([hidden])');
  ok((await page.textContent('#popover')).includes('Entry is finalised'), 'Add to lab note popover indicates finalised-entry amendment mode');
  await page.click('#popover .menu-item:has-text("Conclusions and next steps")');
  await page.waitForSelector('#modalBody input[type=text]');
  await page.fill('#modalBody input[type=text]', 'Confirmed plasmid & LN2 box from Lab Wiki');
  await page.click('#modalBody button:has-text("Add amendment")');
  await page.waitForFunction(() => {
    const e = window.thistleNotebook.lab.activeEntry();
    return e?.amendments?.length === 1;
  });
  const amendCheck = await page.evaluate(() => {
    const e = window.thistleNotebook.lab.activeEntry();
    const a = e?.amendments?.[0];
    return {
      count: e?.amendments?.length || 0,
      reason: a?.reason || '',
      hasText: String(a?.text || '').includes('HEK293T-KO'),
      sealedConclusionsEmpty: !(e?.fields?.conclusions?.revs?.length),
    };
  });
  ok(amendCheck.count === 1 && amendCheck.reason === 'Confirmed plasmid & LN2 box from Lab Wiki' && amendCheck.hasText && amendCheck.sealedConclusionsEmpty, 'AI Assist answer on a finalised entry becomes a signed amendment without altering sealed sections');
  await page.click('#wikiRagClose');
  await page.click('#labPanel .lab-final button:has-text("Check seal")');
  ok(await page.waitForSelector('#modalBody .hint-box:has-text("matches the seal")').then(() => true, () => false), 'finalised entry SHA-256 seal still verifies after AI Assist amendment');
  await page.keyboard.press('Escape');

  // 6. On-campus only privacy guard blocks cloud ELM model while allowing local Ollama or on-campus ELM
  await page.click('#btnNbSettings');
  await page.check('#modalBody input[type=checkbox]');
  await page.click('#modalBody button:has-text("Save")');
  await page.click('#btnWikiRag');
  await page.waitForSelector('#wikiRagPrivacy:not([hidden])');
  ok((await page.textContent('#wikiRagPrivacy')).includes('On-campus only'), 'On-campus only banner appears in AI Assist drawer');

  await page.click('#wikiRagSettingsToggle');
  await page.selectOption('#ragCfgProvider', 'elm');
  await page.selectOption('#ragCfgModelSelect', '__custom__');
  await page.fill('#ragCfgModel', 'gpt-4o');
  await page.click('#ragCfgSave');
  const countBefore = ragRequests.length;
  await page.fill('#wikiRagInput', 'Try cloud ELM while on-campus only');
  await page.click('#wikiRagSubmit');
  await page.waitForTimeout(150);
  ok(ragRequests.length === countBefore, 'cloud ELM model is blocked when notebook is On-campus only');

  await page.selectOption('#ragCfgModelSelect', 'Qwen/Qwen3.5-397B-A17B-FP8');
  await page.click('#ragCfgSave');
  await page.fill('#wikiRagInput', 'Try university-hosted ELM model');
  await page.click('#wikiRagSubmit');
  await page.waitForFunction(n => document.querySelectorAll('.wiki-rag-msg.assistant').length >= n, 2);
  ok(
    ragRequests.length === countBefore + 1
      && ragRequests.at(-1).provider === 'elm'
      && ragRequests.at(-1).model === 'Qwen/Qwen3.5-397B-A17B-FP8'
      && ragRequests.at(-1).on_campus_only === true
      && ragRequests.at(-1).elm_api_key === 'elm-test-key',
    'on-campus ELM model succeeds with explicit model/residency flag and reuses active TN ELM key',
  );

  // 7. Interrupted answers (provider error after partial text, and EOF without done) cannot be inserted as complete and stay marked incomplete after reload
  await page.click('#wikiRagSettingsToggle');
  await page.selectOption('#ragCfgProvider', 'local');
  await page.click('#ragCfgSave');
  await page.fill('#wikiRagInput', 'SIMULATE_PROVIDER_ERROR');
  await page.click('#wikiRagSubmit');
  await page.waitForSelector('.wiki-rag-msg.assistant[data-incomplete="true"] .wiki-rag-incomplete:not([hidden])');
  const errMsgChecks = await page.evaluate(() => {
    const last = [...document.querySelectorAll('.wiki-rag-msg.assistant')].at(-1);
    return {
      hasWarning: (last?.querySelector('.wiki-rag-incomplete')?.textContent || '').includes('Upstream Ollama provider failed'),
      hasAddBtn: !!last?.querySelector('.lab-add-btn'),
      hasCursorBtn: [...(last?.querySelectorAll('button') || [])].some(b => b.textContent.includes('Insert at cursor')),
      hasCopyPartial: [...(last?.querySelectorAll('button') || [])].some(b => b.textContent.includes('Copy partial')),
    };
  });
  ok(errMsgChecks.hasWarning && !errMsgChecks.hasAddBtn && !errMsgChecks.hasCursorBtn && errMsgChecks.hasCopyPartial, 'provider error after partial text shows incomplete warning and withholds Add to lab note / Insert at cursor');

  await page.fill('#wikiRagInput', 'SIMULATE_TRUNCATED_EOF');
  await page.click('#wikiRagSubmit');
  await page.waitForFunction(() => document.querySelectorAll('.wiki-rag-msg.assistant[data-incomplete="true"]').length === 2);
  const eofAddBtn = await page.$('.wiki-rag-msg.assistant:last-child .lab-add-btn');
  ok(!eofAddBtn && (await page.textContent('.wiki-rag-msg.assistant:last-child .wiki-rag-incomplete')).includes('before completion'), 'stream EOF without done marks answer incomplete and withholds Add to lab note');

  // Follow-up query must NOT send partial/errored answers in history
  const preFollowupCount = ragRequests.length;
  await page.fill('#wikiRagInput', 'Clean follow-up after interrupted turns');
  await page.click('#wikiRagSubmit');
  await page.waitForFunction(n => document.querySelectorAll('.wiki-rag-msg.assistant').length >= n, 5);
  const sentHist = JSON.stringify(ragRequests[preFollowupCount]?.history || []);
  ok(!sentHist.includes('Partial unverified text') && !sentHist.includes('Truncated text without done'), 'incomplete partial answers are excluded from subsequent request history');

  // 8. Chat history persists across refresh (including incomplete markers), supports New chat + per-query deletion + Clear chat
  await page.click('#wikiRagNewChat');
  const threadCountBeforeReload = await page.$$eval('#wikiRagSessionSelect option', els => els.length);
  ok(threadCountBeforeReload === 2 && (await page.$$('.wiki-rag-msg')).length === 0, '＋ New starts an empty chat while keeping the earlier chat saved');
  const savedFirstId = await page.$$eval('#wikiRagSessionSelect option', els => els[1].value);
  await page.selectOption('#wikiRagSessionSelect', savedFirstId);
  ok((await page.$$('.wiki-rag-msg.user')).length === 5, 'switching back to an earlier thread restores its messages');

  await page.reload();
  await page.waitForSelector('#btnWikiRag');
  await page.click('#btnWikiRag');
  await page.waitForSelector('#wikiRagDrawer.open');
  const reloadIncompleteCount = await page.$$eval('.wiki-rag-msg.assistant[data-incomplete="true"]', els => els.length);
  const reloadIncompleteAddBtns = await page.$$eval('.wiki-rag-msg.assistant[data-incomplete="true"] .lab-add-btn', els => els.length);
  ok((await page.$$('.wiki-rag-msg.user')).length === 5 && reloadIncompleteCount === 2 && reloadIncompleteAddBtns === 0, 'messages and incomplete error markers persist across browser refresh without exposing Add to lab note');

  // Delete a specific query (and its paired answer) while keeping earlier turns
  await page.click('.wiki-rag-msg.user >> nth=4 >> .wiki-rag-msg-del');
  ok((await page.$$('.wiki-rag-msg.user')).length === 4 && (await page.$$('.wiki-rag-msg.assistant')).length === 4, 'deleting a specific question removes that question and its answer while keeping earlier turns');

  // 9. Notebook isolation (Privacy): AI Assist history and in-flight responses never cross notebooks
  const nbAId = await page.evaluate(() => window.thistleNotebook.nb.id);
  await page.click('#wikiRagClose');
  await page.click('#btnNewNb');
  await page.fill('#modalBody input[type=text]', 'Notebook B Cloud');
  // leave On-campus checkbox unticked (cloud notebook)
  await page.click('#modalBody button:has-text("Create")');
  await page.waitForFunction(aId => window.thistleNotebook.nb?.id && window.thistleNotebook.nb.id !== aId, nbAId);
  const nbBId = await page.evaluate(() => window.thistleNotebook.nb.id);

  await page.click('#btnWikiRag');
  await page.waitForSelector('#wikiRagDrawer.open');
  ok((await page.$$('.wiki-rag-msg')).length === 0, 'switching from on-campus Notebook A to cloud Notebook B starts with an isolated empty AI Assist chat');
  const nbBReqIdx = ragRequests.length;
  await page.fill('#wikiRagInput', 'Cloud notebook B question');
  await page.click('#wikiRagSubmit');
  await page.waitForSelector('.wiki-rag-msg.assistant .wiki-rag-actions:not([hidden])');
  ok(Array.isArray(ragRequests[nbBReqIdx]?.history) && ragRequests[nbBReqIdx].history.length === 0, 'Notebook B first request sends empty history (never leaks Notebook A on-campus messages)');

  // In-flight response started in Notebook A must remain bound to Notebook A when user switches to Notebook B mid-stream
  await page.click('#wikiRagClose');
  await page.selectOption('#nbSelect', nbAId);
  await page.waitForFunction(aId => window.thistleNotebook.nb?.id === aId, nbAId);
  await page.click('#btnWikiRag');
  await page.waitForSelector('#wikiRagDrawer.open');
  await page.click('#wikiRagNewChat');
  await page.fill('#wikiRagInput', 'SIMULATE_DELAYED_INFLIGHT');
  await page.click('#wikiRagSubmit');
  for (let i = 0; i < 50 && !releaseDelayedChat; i++) await page.waitForTimeout(20);
  ok(!!releaseDelayedChat, 'delayed in-flight request from Notebook A reached mock server');

  // Switch to Notebook B before Notebook A's response completes
  await page.click('#wikiRagClose');
  await page.selectOption('#nbSelect', nbBId);
  await page.waitForFunction(bId => window.thistleNotebook.nb?.id === bId, nbBId);
  await page.click('#btnWikiRag');
  await page.waitForSelector('#wikiRagDrawer.open');
  if (releaseDelayedChat) releaseDelayedChat();
  await page.waitForFunction(aId => {
    const raw = localStorage.getItem(`tn.wikiRagSessions:${aId}`) || '';
    return raw.includes('Delayed response belonging strictly to Notebook A');
  }, nbAId);
  const nbBText = await page.textContent('#wikiRagMessages');
  ok(!nbBText.includes('Delayed response belonging strictly to Notebook A') && nbBText.includes('Cloud notebook B question'), 'in-flight response from Notebook A never bleeds into Notebook B');

  // Switch back to Notebook A and verify the completed delayed answer was persisted to Notebook A
  await page.click('#wikiRagClose');
  await page.selectOption('#nbSelect', nbAId);
  await page.waitForFunction(aId => window.thistleNotebook.nb?.id === aId, nbAId);
  await page.click('#btnWikiRag');
  await page.waitForSelector('#wikiRagDrawer.open');
  ok((await page.textContent('#wikiRagMessages')).includes('Delayed response belonging strictly to Notebook A'), 'in-flight response from Notebook A is persisted cleanly to Notebook A');

  // Clear current chat keeps other saved chats in Notebook A
  await page.click('#wikiRagClear');
  ok((await page.$$('.wiki-rag-msg')).length === 0 && (await page.$$('#wikiRagSessionSelect option')).length >= 2, 'Clear chat empties only the active chat while keeping other saved chats');

  // 10. CSP still blocks arbitrary third-party origins
  const blocked = await page.evaluate(async () => {
    try { await fetch('https://example.com/blocked'); return false; } catch { return true; }
  });
  ok(blocked, 'CSP continues to block arbitrary third-party origins');

  await page.selectOption('#wikiRagQuickModel', 'auto');
  const autoHint = await page.textContent('#wikiRagAutoHint');
  ok(autoHint.includes('Qwen 2.5 7B') && autoHint.includes('Gemma 4 26B'), 'Auto help explains when both configured models are used');
  await page.fill('#wikiRagInput', 'Compare the fictional equipment register and checkout notes.');
  await page.click('#wikiRagSubmit');
  await page.waitForSelector('.wiki-rag-msg.assistant .wiki-rag-actions:not([hidden])');
  ok(ragRequests.at(-1)?.model === 'auto', 'Auto mode is sent to the local backend');
  ok((await page.textContent('.wiki-rag-model')) === 'Auto picked Gemma 4 26B', 'The chat shows the actual model chosen by Auto');
  ok((await page.getAttribute('.wiki-rag-model', 'title')) === 'gemma4:26b-a4b-it-mtp-q4_K_M', 'The exact build remains available on the label');
  await page.reload();
  await page.click('#btnWikiRag');
  await page.waitForSelector('.wiki-rag-model:not([hidden])');
  ok((await page.textContent('.wiki-rag-model')) === 'Auto picked Gemma 4 26B', 'The chosen model label survives reload');
  await page.waitForSelector('#wikiRagStatus.ok');
  localAuto = false;
  await page.click('#wikiRagClose');
  await page.click('#btnWikiRag');
  await page.waitForSelector('#wikiRagStatus.ok');
  ok(await page.inputValue('#wikiRagQuickModel') === 'qwen2.5:7b' && !await page.isVisible('#wikiRagAutoHint'), 'An older backend without Auto shows its manual default');
  ok((await page.textContent('.wiki-rag-model')) === 'Auto picked Gemma 4 26B', 'Changing the available choices leaves the earlier answer label intact');
  await page.selectOption('#wikiRagQuickModel', 'gemma4:12b');
  taggedGemmaOnly = true;
  await page.click('#wikiRagClose');
  await page.click('#btnWikiRag');
  await page.waitForFunction(() => document.querySelector('#wikiRagQuickModel')?.value === 'gemma4:12b-it-q4_K_M');
  await page.fill('#wikiRagInput', 'Which cabinet holds the fictional calendar?');
  await page.click('#wikiRagSubmit');
  await page.waitForFunction(() => !document.querySelector('#wikiRagSubmit')?.disabled);
  ok(ragRequests.at(-1)?.model === 'gemma4:12b-it-q4_K_M', 'a saved short Gemma tag is updated to the exact available build before sending');
  await page.fill('#wikiRagInput', 'Show the storage box for fictional item C9001.');
  await page.click('#wikiRagSubmit');
  await page.waitForSelector('.wiki-rag-box-grid .occupied');
  const grid = page.locator('.wiki-rag-box-grid > span');
  ok(await grid.count() === 100 && await grid.nth(0).textContent() === '1'
    && await grid.nth(1).textContent() === '11' && await grid.nth(90).textContent() === '10',
  'the inventory figure numbers each column top to bottom');
  ok((await page.locator('.wiki-rag-box-grid .occupied').allTextContents()).join(', ') === '11, 10, 100'
    && (await page.textContent('.wiki-rag-box p')).includes('Do not use'),
  'only recorded slots are highlighted and restrictions remain visible');
  await page.waitForFunction(() => !document.querySelector('#wikiRagSubmit')?.disabled);
  await page.reload();
  await page.click('#btnWikiRag');
  await page.waitForSelector('.wiki-rag-box-grid .occupied');
  ok((await page.locator('.wiki-rag-box-grid .occupied').count()) === 3, 'the inventory figure survives reload');
  ok(errors.length === 0, `no uncaught page errors (${errors.join('; ') || 'none'})`);

  console.log(log.join('\n'));
  await browser.close();
})().catch(e => { console.error(e); console.log(log.join('\n')); process.exit(1); });
