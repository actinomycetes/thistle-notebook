// E2E tests for the Lab Wiki RAG Assistant drawer (js/rag.js, css/rag.css, index.html CSP).
// Exercises real browser CSP against https://lab-wiki-rag.tagawa-lab.org (mocked via Playwright routing),
// SSE streaming + DOMPurify Markdown rendering, XSS source URL sanitization, On-campus privacy guard,
// signed ELN insertion (normal revision + finalised amendment), and direct rich-editor cursor insertion.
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

  const ragRequests = [];
  await ctx.route(`${RAG_ORIGIN}/**`, r => {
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
      return r.fulfill({ json: { status: 'ok', indexed_chunks: 10797, default_local_model: 'qwen2.5:7b', default_elm_model: 'gpt-4o' }, headers: cors });
    }
    if (url.pathname === '/api/models') {
      return r.fulfill({ json: { default_local_model: 'qwen2.5:7b', default_elm_model: 'gpt-4o', local_models: ['qwen2.5:7b', 'qwen2.5:14b'] }, headers: cors });
    }
    if (url.pathname === '/api/chat') {
      const body = JSON.parse(req.postData() || '{}');
      ragRequests.push(body);
      const sse = [
        `data: ${JSON.stringify({
          type: 'sources',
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
  const quickOpts = await page.$$eval('#wikiRagQuickModel option', els => els.map(o => ({ value: o.value, text: o.textContent })));
  ok(quickOpts.some(o => o.value === 'qwen2.5:7b' && o.text.includes('Faster') && o.text.includes('Server default')), 'quick model dropdown displays plain-English 7b description and Server default');
  ok(quickOpts.some(o => o.value === 'qwen2.5:14b' && o.text.includes('Higher accuracy')), 'quick model dropdown displays plain-English 14b description');
  await page.selectOption('#wikiRagQuickModel', 'qwen2.5:14b');
  const storedInLocal = await page.evaluate(() => localStorage.getItem('tn.wikiRagToken'));
  const storedInSession = await page.evaluate(() => sessionStorage.getItem('tn.wikiRagToken'));
  ok(storedInLocal === null && storedInSession === 'lab-test-token-42', 'lab access token defaults to sessionStorage only (not localStorage)');

  // 2. Stream a RAG query, verify selected 14b model sent, Markdown renders properly, and XSS URL is stripped
  await page.fill('#wikiRagInput', 'Where is HEK293T-KO stored?');
  await page.click('#wikiRagSubmit');
  await page.waitForSelector('.wiki-rag-msg.assistant .wiki-rag-actions:not([hidden])');
  ok(ragRequests.at(-1)?.model === 'qwen2.5:14b', 'quick model selector passes chosen model ID (qwen2.5:14b) in /api/chat');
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
  await page.click('#popover .menu-item:has-text("Method")');
  await page.waitForFunction(() => (document.querySelector('#labEntry')?.textContent || '').includes('HEK293T-KO'));
  ok((await page.textContent('#labEntry')).includes('Lab Wiki sources'), '📓 Add to lab note appends cited Wiki answer into the signed ELN section');

  // 4. Direct insertion into an open Lab note rich editor
  await page.click('#wikiRagClose');
  await page.click('#labEntry .lab-sec:has-text("Results") button:has-text("Edit")');
  await page.waitForSelector('#labEntry .lab-edit');
  await page.keyboard.press('Alt+w');
  await page.waitForSelector('#wikiRagDrawer.open');
  await page.click('.wiki-rag-msg.assistant button:has-text("Insert at cursor")');
  await page.click('#wikiRagClose');
  const richText = await page.textContent('#labEntry .lab-edit .lab-rich');
  ok(richText.includes('HEK293T-KO') && richText.includes('pLV-123'), 'Insert at cursor inserts cited Wiki answer into the open Word-style editor');
  await page.click('#labEntry .lab-edit button:has-text("Save")');

  // 5. On-campus only privacy guard blocks cloud ELM model while allowing local Ollama or on-campus ELM
  await page.click('#btnNbSettings');
  await page.check('#modalBody input[type=checkbox]');
  await page.click('#modalBody button:has-text("Save")');
  await page.click('#btnWikiRag');
  await page.waitForSelector('#wikiRagPrivacy:not([hidden])');
  ok((await page.textContent('#wikiRagPrivacy')).includes('On-campus only'), 'On-campus only banner appears in Wiki AI drawer');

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
  await page.waitForFunction((n) => document.querySelectorAll('.wiki-rag-msg.assistant').length >= n, 2);
  ok(ragRequests.length === countBefore + 1 && ragRequests.at(-1).provider === 'elm' && ragRequests.at(-1).elm_api_key === 'elm-test-key', 'on-campus ELM model succeeds and reuses active TN ELM key');

  // 6. Chat history persists across page refresh, supports New chat + per-query deletion + Clear chat
  await page.click('#wikiRagNewChat');
  const threadCountBeforeReload = await page.$$eval('#wikiRagSessionSelect option', els => els.length);
  ok(threadCountBeforeReload === 2 && (await page.$$('.wiki-rag-msg')).length === 0, '＋ New starts an empty chat while keeping the earlier chat saved');
  const savedFirstId = await page.$$eval('#wikiRagSessionSelect option', els => els[1].value);
  await page.selectOption('#wikiRagSessionSelect', savedFirstId);
  ok((await page.$$('.wiki-rag-msg.user')).length === 2, 'switching back to an earlier thread restores its messages');

  await page.reload();
  await page.waitForSelector('#btnWikiRag');
  await page.click('#btnWikiRag');
  await page.waitForSelector('#wikiRagDrawer.open');
  ok((await page.$$('.wiki-rag-msg.user')).length === 2 && (await page.$$('#wikiRagSessionSelect option')).length === 2, 'chat messages and saved threads persist across browser refresh');

  // Delete a specific query (and its paired answer) while keeping the other turn
  await page.click('.wiki-rag-msg.user >> nth=1 >> .wiki-rag-msg-del');
  ok((await page.$$('.wiki-rag-msg.user')).length === 1 && (await page.$$('.wiki-rag-msg.assistant')).length === 1, 'deleting a specific question removes that question and its answer while keeping earlier turns');

  // Clear current chat keeps other saved chats in the dropdown
  await page.click('#wikiRagClear');
  ok((await page.$$('.wiki-rag-msg')).length === 0 && (await page.$$('#wikiRagSessionSelect option')).length === 2, 'Clear chat empties only the active chat while keeping other saved chats');

  // 7. CSP still blocks arbitrary third-party origins
  const blocked = await page.evaluate(async () => {
    try { await fetch('https://example.com/blocked'); return false; } catch { return true; }
  });
  ok(blocked, 'CSP continues to block arbitrary third-party origins');
  ok(errors.length === 0, `no uncaught page errors (${errors.join('; ') || 'none'})`);

  console.log(log.join('\n'));
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
