// E2E browser test for mobile/sw.js cache scoping and offline shell isolation.
// Verifies in real Chromium on loopback:
// 1. An unrelated sibling-app cache on the same origin survives SW activation/upgrade.
// 2. An obsolete cache in the thistle-wiki-assist-* namespace is removed on activation.
// 3. Declared shell assets are cached in the owned cache and remain available offline.
// 4. Same-origin non-shell GET requests (e.g. /api/demo) are never stored in Cache Storage.

const { chromium } = require('playwright');
const http = require('http');
const fs = require('fs');
const path = require('path');

const MOBILE_DIR = path.resolve(__dirname, '..', 'mobile');
const PREFIX = '/thistle-notebook/mobile/';
const TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.webmanifest': 'application/manifest+json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
};

const log = [];
const ok = (cond, msg) => {
  log.push((cond ? 'PASS ' : 'FAIL ') + msg);
  if (!cond) process.exitCode = 1;
};

function startLoopbackServer() {
  let onCampusElmOrgs = ['mistralai'];
  return new Promise(resolve => {
    const server = http.createServer((req, res) => {
      const pathname = decodeURIComponent(new URL(req.url, 'http://127.0.0.1').pathname);
      if (pathname === '/seed.html') {
        res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
        return res.end('<!doctype html><title>Seed</title>');
      }
      if (pathname === '/api/health') {
        res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
        return res.end(JSON.stringify({
          status: 'ok',
          indexed_chunks: 42,
          reindexing: false,
          default_local_model: 'qwen2.5:7b',
          local_auto: true,
          local_auto_complex_model: 'qwen2.5:14b',
          default_elm_model: 'Qwen/Qwen3.5-397B-A17B-FP8',
          on_campus_elm_orgs: onCampusElmOrgs,
        }));
      }
      if (pathname === '/api/models') {
        res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
        return res.end(JSON.stringify({
          default_local_model: 'qwen2.5:7b',
          default_elm_model: 'Qwen/Qwen3.5-397B-A17B-FP8',
          on_campus_elm_orgs: onCampusElmOrgs,
          local_models: ['qwen2.5:7b', 'qwen2.5:14b'],
        }));
      }
      if (pathname === '/api/demo' || pathname === `${PREFIX}api/demo`) {
        res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
        return res.end(JSON.stringify({ ok: true, endpoint: pathname }));
      }
      if (pathname.startsWith(PREFIX)) {
        let rel = pathname.slice(PREFIX.length);
        if (!rel || rel.endsWith('/')) rel += 'index.html';
        const full = path.resolve(MOBILE_DIR, rel);
        if (full.startsWith(MOBILE_DIR + path.sep) && fs.existsSync(full) && fs.statSync(full).isFile()) {
          res.writeHead(200, { 'Content-Type': TYPES[path.extname(full)] || 'application/octet-stream' });
          return res.end(fs.readFileSync(full));
        }
      }
      res.writeHead(404, { 'Content-Type': 'text/plain' });
      res.end('not found');
    });
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address();
      resolve({
        server,
        origin: `http://127.0.0.1:${port}`,
        setOnCampusElmOrgs(orgs) { onCampusElmOrgs = orgs; },
      });
    });
  });
}

(async () => {
  const { server, origin, setOnCampusElmOrgs } = await startLoopbackServer();
  const browser = await chromium.launch();
  try {
    const ctx = await browser.newContext({ viewport: { width: 390, height: 844 } });
    // Avoid external CDN fetches during the loopback SW test
    await ctx.route('https://cdnjs.cloudflare.com/**', r => r.fulfill({
      status: 200,
      contentType: 'application/javascript',
      body: 'window.marked={parse:s=>s};window.DOMPurify={sanitize:s=>s};',
    }));

    const page = await ctx.newPage();

    // 1. Seed a sibling-app cache and an obsolete Wiki Assist cache on the same origin
    await page.goto(`${origin}/seed.html`);
    await page.evaluate(async () => {
      const sibling = await caches.open('sibling-app-v1');
      await sibling.put('/sibling/data.txt', new Response('keep-me'));
      const oldOwned = await caches.open('thistle-wiki-assist-v0.0.1');
      await oldOwned.put('/thistle-notebook/mobile/index.html', new Response('stale'));
    });

    // 2. Load the mobile page and wait for SW install, activate, and claim
    await page.goto(`${origin}${PREFIX}index.html`);
    await page.evaluate(async () => {
      await navigator.serviceWorker.ready;
      if (!navigator.serviceWorker.controller) {
        await new Promise(resolve => {
          navigator.serviceWorker.addEventListener('controllerchange', resolve, { once: true });
        });
      }
    });

    const afterActivate = await page.evaluate(async () => {
      const keys = await caches.keys();
      const siblingCache = await caches.open('sibling-app-v1');
      const siblingHit = await siblingCache.match('/sibling/data.txt');
      const siblingBody = siblingHit ? await siblingHit.text() : null;
      const ownedKey = keys.find(k => k.startsWith('thistle-wiki-assist-'));
      const ownedUrls = ownedKey
        ? (await (await caches.open(ownedKey)).keys()).map(r => new URL(r.url).pathname)
        : [];
      return { keys, siblingBody, ownedKey, ownedUrls };
    });

    ok(afterActivate.keys.includes('sibling-app-v1') && afterActivate.siblingBody === 'keep-me',
      'unrelated sibling-app cache and its contents survive service worker activation');
    ok(!afterActivate.keys.includes('thistle-wiki-assist-v0.0.1'),
      'obsolete thistle-wiki-assist-* cache is deleted on activation');
    ok(!!afterActivate.ownedKey && afterActivate.ownedUrls.includes(`${PREFIX}index.html`)
      && afterActivate.ownedUrls.includes(`${PREFIX}css/mobile.css`)
      && afterActivate.ownedUrls.includes(`${PREFIX}js/app.js`)
      && afterActivate.ownedUrls.includes(`${PREFIX}js/vendor/marked.min.js`)
      && afterActivate.ownedUrls.includes(`${PREFIX}js/vendor/purify.min.js`)
      && afterActivate.ownedUrls.includes(`${PREFIX}icons/apple-touch-icon.png`),
      'current owned cache holds declared app-shell assets including vendored JS and PNG touch icon');

    // 2b. Verify iOS PNG icon, Auto explanation in model menu (not permanent chat banner),
    //     and collapsible sources placed AFTER the answer (2 visible initially).
    const uiCheck = await page.evaluate(async () => {
      const touchLink = document.querySelector('link[rel="apple-touch-icon"]');
      const touchHref = touchLink ? touchLink.getAttribute('href') : '';
      const touchRes = touchHref ? await fetch(new URL(touchHref, location.href)) : null;
      const touchBytes = touchRes && touchRes.ok ? new Uint8Array(await touchRes.arrayBuffer()) : new Uint8Array();
      const isPng = touchBytes.length > 8 && touchBytes[0] === 0x89 && touchBytes[1] === 0x50
        && touchBytes[2] === 0x4e && touchBytes[3] === 0x47;
      const hasAutoBanner = !!document.getElementById('autoHintBar');
      return { touchHref, isPng, hasAutoBanner };
    });
    ok(uiCheck.touchHref === 'icons/apple-touch-icon.png' && uiCheck.isPng,
      'apple-touch-icon points to a valid PNG Thistle Notebook icon');
    ok(!uiCheck.hasAutoBanner, 'no permanent Auto hint banner occupies chat/composer space');

    // Seed a saved chat with 5 sources and Auto model enabled, reload, and verify UI layout & controls
    await page.evaluate(serverOrigin => {
      localStorage.setItem('tn.wikiRag', JSON.stringify({
        serverUrl: serverOrigin,
        rememberToken: true,
        provider: 'local',
        model: 'auto',
        topK: 16,
      }));
      localStorage.setItem('tn.wikiRagToken', 'test-token');
      localStorage.setItem('tn.wikiRagSessions:mobile', JSON.stringify({
        activeId: 's1',
        sessions: [{
          id: 's1',
          title: 'Protocol test',
          created: Date.now(),
          updated: Date.now(),
          messages: [
            { id: 'u1', role: 'user', content: 'Show the protocol', t: Date.now() },
            {
              id: 'a1',
              role: 'assistant',
              content: 'Here is the protocol summary.',
              model: 'qwen2.5:7b',
              autoModel: true,
              sources: [1, 2, 3, 4, 5].map(n => ({
                title: `Wiki Page ${n}`,
                section: `Sec ${n}`,
                url: `https://example.invalid/pages/${n}`,
              })),
              t: Date.now(),
            },
          ],
        }],
      }));
    }, origin);
    await page.reload();
    await page.waitForSelector('.msg.assistant .sources-wrap');
    // Wait for /api/health to finish so serverModels.localAuto === true
    await page.waitForFunction(() => document.getElementById('modelPillLabel')?.textContent?.includes('Auto'));

    // Check sources appear AFTER the answer body and show only 2 pills initially
    const sourcesInitial = await page.evaluate(() => {
      const card = document.querySelector('.msg.assistant .asst-card');
      const md = card?.querySelector('.md');
      const sw = card?.querySelector('.sources-wrap');
      const afterAnswer = !!(md && sw && (md.compareDocumentPosition(sw) & Node.DOCUMENT_POSITION_FOLLOWING));
      const pills = sw ? sw.querySelectorAll('.source-pill').length : 0;
      const moreText = sw?.querySelector('.source-more-btn')?.textContent?.trim() || '';
      return { afterAnswer, pills, moreText };
    });
    ok(sourcesInitial.afterAnswer, 'sources render after the answer body rather than before');
    ok(sourcesInitial.pills === 2 && sourcesInitial.moreText.includes('+3 more'),
      'at most 2 sources are shown initially with an expand button');

    // Expand sources -> 5 pills + Show less + Collapse, then collapse back to 2
    await page.click('.msg.assistant .source-more-btn');
    const sourcesExpanded = await page.evaluate(() => ({
      pills: document.querySelectorAll('.msg.assistant .source-pill').length,
      moreText: document.querySelector('.msg.assistant .source-more-btn')?.textContent?.trim() || '',
      hasCollapseTop: !!document.querySelector('.msg.assistant .sources-collapse-btn'),
    }));
    ok(sourcesExpanded.pills === 5 && sourcesExpanded.moreText.includes('Show less') && sourcesExpanded.hasCollapseTop,
      'expanding sources reveals all pills plus Show less and Collapse controls');

    await page.click('.msg.assistant .sources-collapse-btn');
    const sourcesCollapsed = await page.evaluate(() => ({
      pills: document.querySelectorAll('.msg.assistant .source-pill').length,
      moreText: document.querySelector('.msg.assistant .source-more-btn')?.textContent?.trim() || '',
    }));
    ok(sourcesCollapsed.pills === 2 && sourcesCollapsed.moreText.includes('+3 more'),
      'collapsing sources returns to 2 pills');

    // Open Model Picker menu and confirm Auto explanation is shown inside the menu & transiently on select
    await page.click('#btnModelPicker');
    await page.waitForSelector('#modelOptionList .model-opt');
    const autoOptSub = await page.evaluate(() => {
      const opts = [...document.querySelectorAll('#modelOptionList .model-opt')];
      const autoOpt = opts.find(b => b.textContent.includes('Auto'));
      return autoOpt?.querySelector('.model-opt-sub')?.textContent?.trim() || '';
    });
    ok(autoOptSub.includes('Routine lookups use') && autoOptSub.includes('comparisons and calculations'),
      'Auto model switching explanation is displayed inside the model select menu');
    await page.click('#modelOptionList .model-opt');
    const transientToast = await page.evaluate(() => document.getElementById('toast')?.textContent?.trim() || '');
    ok(transientToast.includes('Auto:'), 'selecting Auto displays a transient toast explanation');

    // 2c. Verify header pill and selected picker row agree on advertised server residency policy
    await page.evaluate(baseOrigin => {
      localStorage.setItem('tn.wikiRag', JSON.stringify({
        serverUrl: baseOrigin,
        provider: 'elm',
        model: 'Qwen/Qwen3.5-397B-A17B-FP8',
        rememberToken: true,
      }));
    }, origin);
    setOnCampusElmOrgs(['mistralai']);
    await page.reload();
    await page.waitForFunction(() => document.getElementById('modelPillLabel')?.textContent?.startsWith('☁ '));
    await page.click('#btnModelPicker');
    await page.waitForSelector('#modelOptionList .model-opt.selected');
    const restrictedUi = await page.evaluate(() => ({
      pill: document.getElementById('modelPillLabel')?.textContent?.trim() || '',
      sub: document.querySelector('#modelOptionList .model-opt.selected .model-opt-sub')?.textContent?.trim() || '',
    }));
    ok(restrictedUi.pill.startsWith('☁ ') && restrictedUi.sub.includes('External cloud'),
      'header pill and selected picker row both show External cloud when server policy excludes qwen');

    setOnCampusElmOrgs(['mistralai', 'qwen']);
    await page.reload();
    await page.waitForFunction(() => document.getElementById('modelPillLabel')?.textContent?.startsWith('🏛 '));
    await page.click('#btnModelPicker');
    await page.waitForSelector('#modelOptionList .model-opt.selected');
    const allowedUi = await page.evaluate(() => ({
      pill: document.getElementById('modelPillLabel')?.textContent?.trim() || '',
      sub: document.querySelector('#modelOptionList .model-opt.selected .model-opt-sub')?.textContent?.trim() || '',
    }));
    ok(allowedUi.pill.startsWith('🏛 ') && allowedUi.sub.includes('University-hosted'),
      'header pill and selected picker row both show University-hosted when server policy includes qwen');
    await page.click('#modelOptionList .model-opt.selected');

    // 3. Perform same-origin non-shell GET requests from the controlled page and verify they are never cached
    const nonShellCheck = await page.evaluate(async prefix => {
      const r1 = await fetch('/api/demo');
      const r2 = await fetch(`${prefix}api/demo`);
      const allCachedUrls = [];
      for (const key of await caches.keys()) {
        const c = await caches.open(key);
        for (const req of await c.keys()) allCachedUrls.push(new URL(req.url).pathname);
      }
      return { s1: r1.status, s2: r2.status, allCachedUrls };
    }, PREFIX);

    ok(nonShellCheck.s1 === 200 && nonShellCheck.s2 === 200,
      'same-origin non-shell GET requests pass through normally');
    ok(!nonShellCheck.allCachedUrls.includes('/api/demo')
      && !nonShellCheck.allCachedUrls.includes(`${PREFIX}api/demo`),
      'non-shell GET responses are never stored in Cache Storage');

    // 4. Verify declared shell assets remain available offline from the app's own cache
    await ctx.setOffline(true);
    const offlineCheck = await page.evaluate(async prefix => {
      const htmlRes = await fetch(`${prefix}index.html`);
      const cssRes = await fetch(`${prefix}css/mobile.css`);
      const jsRes = await fetch(`${prefix}js/app.js`);
      let nonShellFailed = false;
      try {
        await fetch('/api/demo');
      } catch {
        nonShellFailed = true;
      }
      return {
        htmlOk: htmlRes.ok && (await htmlRes.text()).includes('Thistle Wiki Assist'),
        cssOk: cssRes.ok,
        jsOk: jsRes.ok,
        nonShellFailed,
      };
    }, PREFIX);

    ok(offlineCheck.htmlOk && offlineCheck.cssOk && offlineCheck.jsOk,
      'declared shell assets remain available offline from the app-owned cache');
    ok(offlineCheck.nonShellFailed,
      'non-shell GET fails normally when offline instead of hitting cache');

    // 5. Verify iOS standalone PWA topbar glass clearance, theme-color sync, and keyboard visualViewport lock
    await ctx.setOffline(false);
    const iosCtx = await browser.newContext({
      viewport: { width: 393, height: 852 },
      hasTouch: true,
      isMobile: true,
      userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 26_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148',
    });
    try {
      await iosCtx.addInitScript(() => {
        Object.defineProperty(navigator, 'standalone', { value: true, configurable: true });
      });
      const iosPage = await iosCtx.newPage();
      await iosPage.goto(`${origin}${PREFIX}index.html`);
      await iosPage.waitForSelector('.topbar');

      const standaloneLayout = await iosPage.evaluate(() => {
        const root = document.documentElement;
        const topbar = document.querySelector('.topbar');
        const shell = document.querySelector('.app-shell');
        const themeMeta = document.getElementById('themeColorMeta')?.getAttribute('content');
        return {
          isIosStandalone: root.classList.contains('ios-standalone'),
          topbarPadTop: parseFloat(getComputedStyle(topbar).paddingTop),
          shellPosition: getComputedStyle(shell).position,
          themeMeta,
        };
      });
      ok(standaloneLayout.isIosStandalone, 'iOS standalone PWA sets html.ios-standalone class');
      ok(standaloneLayout.topbarPadTop >= 22, `iOS standalone topbar adds extra clearance below Liquid Glass blur (${standaloneLayout.topbarPadTop}px)`);
      ok(standaloneLayout.shellPosition === 'fixed', 'app-shell uses position: fixed anchored to visualViewport');
      ok(standaloneLayout.themeMeta === '#1e293b', `dark theme-color matches opaque topbar panel (${standaloneLayout.themeMeta})`);

      // Clicking + New Chat on touch phone keeps welcome view at top, keeps composer visible, and does not hijack keyboard
      await iosPage.click('#btnTopNew');
      await iosPage.waitForTimeout(60);
      const newChatState = await iosPage.evaluate(() => {
        const composerRect = document.querySelector('.composer-shell').getBoundingClientRect();
        const messagesEl = document.getElementById('chatMessages');
        return {
          activeTag: document.activeElement?.id || '',
          scrollTop: messagesEl.scrollTop,
          composerVisible: composerRect.top >= 0 && composerRect.bottom <= window.innerHeight + 1,
        };
      });
      ok(newChatState.activeTag !== 'chatInput', 'New Chat on touch phone does not force keyboard focus');
      ok(newChatState.scrollTop === 0, 'New Chat keeps empty welcome screen scrolled to top');
      ok(newChatState.composerVisible, 'New Chat keeps composer form visible inside viewport');

      // Simulate iOS keyboard opening with visualViewport shrink + offsetTop shift
      const keyboardLayout = await iosPage.evaluate(() => {
        const fakeVv = {
          height: 500,
          offsetTop: 310,
          width: 393,
          addEventListener() {},
        };
        Object.defineProperty(window, 'visualViewport', { value: fakeVv, configurable: true });
        window.dispatchEvent(new Event('resize'));
        const root = document.documentElement;
        const shellRect = document.querySelector('.app-shell').getBoundingClientRect();
        const topbarRect = document.querySelector('.topbar').getBoundingClientRect();
        const composerRect = document.querySelector('.composer-shell').getBoundingClientRect();
        return {
          keyboardOpen: root.classList.contains('keyboard-open'),
          appHeight: root.style.getPropertyValue('--app-height'),
          appOffsetTop: root.style.getPropertyValue('--app-offset-top'),
          shellTop: Math.round(shellRect.top),
          shellHeight: Math.round(shellRect.height),
          topbarInsideVv: topbarRect.top >= 309 && topbarRect.bottom <= 811,
          composerInsideVv: composerRect.top >= 309 && composerRect.bottom <= 811,
        };
      });
      ok(keyboardLayout.keyboardOpen, 'keyboard shrink toggles html.keyboard-open');
      ok(keyboardLayout.appHeight === '500px' && keyboardLayout.appOffsetTop === '310px',
        'visualViewport height and offsetTop sync to CSS variables');
      ok(keyboardLayout.shellTop === 310 && keyboardLayout.shellHeight === 500,
        'app-shell tracks visualViewport offsetTop and height pixel-for-pixel');
      ok(keyboardLayout.topbarInsideVv && keyboardLayout.composerInsideVv,
        'both topbar and chat composer remain visible inside the shifted iOS visual viewport');
    } finally {
      await iosCtx.close();
    }
  } finally {
    await browser.close();
    server.close();
  }
  console.log(log.join('\n'));
})();
