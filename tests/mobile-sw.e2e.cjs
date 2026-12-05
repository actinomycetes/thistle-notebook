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
  return new Promise(resolve => {
    const server = http.createServer((req, res) => {
      const pathname = decodeURIComponent(new URL(req.url, 'http://127.0.0.1').pathname);
      if (pathname === '/seed.html') {
        res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
        return res.end('<!doctype html><title>Seed</title>');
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
      resolve({ server, origin: `http://127.0.0.1:${port}` });
    });
  });
}

(async () => {
  const { server, origin } = await startLoopbackServer();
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
      && afterActivate.ownedUrls.includes(`${PREFIX}js/app.js`),
      'current owned cache holds declared app-shell assets');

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
  } finally {
    await browser.close();
    server.close();
  }
  console.log(log.join('\n'));
})();
