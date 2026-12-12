// Both frontends exercise the real pilot service with an injected synthetic PAT verifier.
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const path = require('node:path');
const { chromium, devices } = require('playwright');

const backend = path.resolve(__dirname, '../server/rag-backend');
const serverCode = [
  'import uvicorn',
  'from pat_pilot import create_app',
  'async def verify(pat): return pat == "synthetic-valid-pat"',
  'uvicorn.run(create_app(verify), host="127.0.0.1", port=0, access_log=False)',
].join('\n');

async function openInitialSettings(page, mobile) {
  if (!mobile) {
    await page.waitForFunction(() => typeof document.querySelector('#btnWikiRag')?.onclick === 'function');
  }
  await page.click(mobile ? '#btnTopSettings' : '#btnWikiRag');
}

async function checkFrontend(browser, origin, mobile) {
  const context = await browser.newContext(mobile ? devices['iPhone 13'] : {});
  try {
    await context.addInitScript(() => {
      sessionStorage.setItem('tn.wikiRagToken', 'existing-shared-token');
    });
    const page = await context.newPage();
    const controls = mobile
      ? { settings: '#btnTopSettings', token: '#cfgToken', verify: '#btnSaveSettings', input: '#chatInput', send: '#btnSend' }
      : { settings: '#btnWikiRag', token: '#ragCfgToken', verify: '#ragCfgSave', input: '#wikiRagInput', send: '#wikiRagSubmit' };
    const target = `${origin}${mobile ? '/mobile/' : '/'}?wiki-pat-pilot=1`;
    await page.goto(target);
    await openInitialSettings(page, mobile);
    assert.equal(await page.locator(controls.input).isDisabled(), true);
    assert.equal(await page.locator(controls.token).inputValue(), '');
    await page.getByText('How to create a wiki PAT', { exact: true }).click();
    assert.equal(await page.getByRole('link', { name: 'Edinburgh University Wiki' }).getAttribute('href'),
      'https://www.wiki.ed.ac.uk/');
    assert.equal(await page.getByText(/Settings → Personal access tokens/).isVisible(), true);

    await page.fill(controls.token, 'synthetic-invalid-pat');
    const rejected = page.waitForResponse(res => res.url().endsWith('/api/pat/session'));
    await page.click(controls.verify);
    assert.equal((await rejected).status(), 401);
    await page.waitForFunction(selector => !document.querySelector(selector).disabled, controls.verify);
    assert.equal(await page.locator(controls.input).isDisabled(), true);

    await page.fill(controls.token, 'synthetic-valid-pat');
    const accepted = page.waitForResponse(res => res.url().endsWith('/api/pat/session'));
    await page.click(controls.verify);
    const response = await accepted;
    assert.equal(response.status(), 200);
    const { session } = await response.json();
    await page.waitForFunction(selector => !document.querySelector(selector).disabled, controls.input);
    await page.fill(controls.input, 'Find the synthetic fixture');
    const chat = page.waitForRequest(req => req.url().endsWith('/api/chat'));
    await page.click(controls.send);
    assert.equal((await chat).headers().authorization, `Bearer ${session}`);
    await page.getByText('PAT verified. This is a synthetic answer from the Wiki Assist pilot.').waitFor();

    const stored = await page.evaluate(() => {
      return JSON.stringify({ local: { ...localStorage }, session: { ...sessionStorage } });
    });
    assert.ok(stored.includes('existing-shared-token'));
    assert.ok(!stored.includes('synthetic-valid-pat') && !stored.includes(session));
    assert.ok(!stored.includes('Find the synthetic fixture'));
    await page.reload();
    await openInitialSettings(page, mobile);
    assert.equal(await page.locator(controls.input).isDisabled(), true);
    console.log(`PASS ${mobile ? 'mobile' : 'desktop'} PAT gate, synthetic chat, and reload isolation`);
  } finally {
    await context.close();
  }
}

async function checkHostedFrontend(browser, origin, mobile, owner = false) {
  const hosted = 'https://wiki-pat-test.invalid';
  const context = await browser.newContext(mobile ? devices['iPhone 13'] : {});
  try {
    const apiRequests = [];
    await context.addInitScript(() => {
      sessionStorage.setItem('tn.wikiRagToken', 'existing-shared-token');
    });
    await context.route(`${hosted}/**`, async route => {
      const url = new URL(route.request().url());
      if (url.pathname.startsWith('/api/')) {
        apiRequests.push(url.pathname);
        await route.abort();
      } else {
        await route.fulfill({ response: await route.fetch({ url: origin + url.pathname + url.search }) });
      }
    });
    await context.route('https://lab-wiki-rag.tagawa-lab.org/**', async route => {
      apiRequests.push(route.request().url());
      await route.abort();
    });
    const page = await context.newPage();
    await page.goto(`${hosted}${mobile ? '/mobile/' : '/'}?${owner ? 'wiki-owner' : 'wiki-pat-pilot'}=1`);
    await openInitialSettings(page, mobile);
    const input = page.locator(mobile ? '#cfgToken' : '#ragCfgToken');
    assert.equal(await input.isVisible(), false);
    assert.equal(await input.isDisabled(), true);
    assert.equal(await input.inputValue(), '');
    assert.equal(await page.locator(mobile ? '#chatInput' : '#wikiRagInput').isDisabled(), true);
    const settings = page.locator(mobile ? '#settingsSheetOverlay' : '#wikiRagSettings');
    await settings.getByText(owner ? 'Open owner PAT access from the official Thistle Notebook site.'
      : 'Open the local PAT pilot at localhost or 127.0.0.1 on the machine running it.',
      { exact: true }).waitFor({ state: 'visible' });
    const rejected = await page.evaluate(async () => {
      const pilot = await import('/mobile/js/wiki-pat-pilot.js');
      try {
        await pilot.exchangeWikiPat('synthetic-valid-pat');
        return false;
      } catch (error) {
        return !pilot.WIKI_PAT_AVAILABLE && error.message === pilot.WIKI_PAT_INSTRUCTION;
      }
    });
    assert.equal(rejected, true);
    assert.deepEqual(apiRequests, []);
    console.log(`PASS ${mobile ? 'mobile' : 'desktop'} unapproved host blocks ${owner ? 'owner' : 'pilot'} PAT access`);
  } finally {
    await context.close();
  }
}

async function checkProductionFrontend(browser, origin, mobile, owner = true) {
  const mode = owner ? 'owner' : 'member';
  const apiPrefix = `/api/${mode}`;
  const chatEndpoint = owner ? '/api/owner/chat' : '/api/chat';
  const hosted = 'https://actinomycetes.github.io';
  const api = 'https://lab-wiki-rag.tagawa-lab.org';
  const context = await browser.newContext({ ...(mobile ? devices['iPhone 13'] : {}), serviceWorkers: 'block' });
  try {
    let revoke = false;
    let crawlerLoginRequired = true;
    let expectedPat = 'synthetic-owner-pat';
    let pendingHealthGate = null;
    let failNextHealth = false;
    let includeModelListInHealth = true;
    let expectedProvider = 'local';
    const campusModel = 'Qwen/Qwen3.5-397B-A17B-FP8';
    const accountFor = pat => pat === 'synthetic-other-account-pat' ? 'fixture-account-2' : 'fixture-account-1';
    const armHealthGate = pat => {
      let arrivedResolve;
      let release;
      const arrivedPromise = new Promise(resolve => { arrivedResolve = resolve; });
      const releasePromise = new Promise(resolve => { release = resolve; });
      pendingHealthGate = { pat, arrivedResolve, releasePromise };
      return { arrivedPromise, release };
    };
    const paths = [];
    await context.route(`${hosted}/**`, async route => {
      const url = new URL(route.request().url());
      assert.equal(route.request().headers().authorization, undefined);
      const localPath = url.pathname.replace(/^\/thistle-notebook/, '');
      await route.fulfill({ response: await route.fetch({ url: origin + localPath + url.search }) });
    });
    await context.addInitScript(() => sessionStorage.setItem('tn.key', 'synthetic-elm-key'));
    await context.route('https://elm.edina.ac.uk/api/v1/**', async route => {
      const request = route.request();
      const headers = { 'Access-Control-Allow-Origin': hosted, 'Access-Control-Allow-Headers': 'Authorization' };
      if (request.method() === 'OPTIONS') return route.fulfill({ status: 204, headers });
      assert.equal(request.headers().authorization, 'Bearer synthetic-elm-key');
      const data = request.url().endsWith('/models') ? { data: [{ id: campusModel }] } : { usage: 0, limit: 50 };
      await route.fulfill({ headers, json: data });
    });
    await context.route(`${api}/**`, async route => {
      const request = route.request();
      const endpoint = new URL(request.url()).pathname;
      const headers = { 'Access-Control-Allow-Origin': hosted, 'Access-Control-Allow-Headers': 'Authorization, Content-Type' };
      if (request.method() === 'OPTIONS') {
        await route.fulfill({ status: 204, headers });
        return;
      }
      paths.push(endpoint);
      const auth = request.headers().authorization;
      if (endpoint === `${apiPrefix}/access`) {
        assert.equal(auth, undefined);
        await route.fulfill({ headers, json: { mode: `wiki-${mode}-pat` } });
        return;
      }
      if (endpoint === `${apiPrefix}/health`) {
        if (pendingHealthGate && auth === `Bearer ${pendingHealthGate.pat}`) {
          const gate = pendingHealthGate;
          pendingHealthGate = null;
          gate.arrivedResolve();
          await gate.releasePromise;
        }
        if (failNextHealth) {
          failNextHealth = false;
          await route.fulfill({ status: 401, headers, body: 'Synthetic proxy rejection' });
          return;
        }
        if (auth === 'Bearer synthetic-health-failure-pat') {
          await route.fulfill({ status: 503, headers, json: { detail: { code: 'pat_unavailable' } } });
          return;
        } else if (auth !== `Bearer ${expectedPat}`) {
          await route.fulfill({ status: 401, headers, json: { detail: { code: 'pat_invalid' } } });
          return;
        }
        await route.fulfill({ headers, json: { status: 'ok', default_local_model: 'fixture-local',
          wiki_sync_login_required: crawlerLoginRequired, pat_account: accountFor(auth.slice(7)),
          default_elm_model: campusModel, on_campus_elm_orgs: ['qwen'],
          ...(includeModelListInHealth ? { local_models: ['fixture-local'] } : {}) } });
      } else if (endpoint === `${apiPrefix}/models`) {
        assert.equal(auth, `Bearer ${expectedPat}`);
        await route.fulfill({ headers, json: { local_models: ['fixture-local'] } });
      } else {
        assert.equal(auth, `Bearer ${expectedPat}`);
        assert.equal(endpoint, chatEndpoint);
        const body = request.postDataJSON();
        assert.equal(body.provider, expectedProvider);
        if (expectedProvider === 'elm') {
          assert.equal(body.elm_api_key, 'synthetic-elm-key');
          assert.equal(body.model, campusModel);
          assert.equal(body.on_campus_only, true);
        }
        await route.fulfill(revoke
          ? { status: 401, headers, json: { detail: { code: 'pat_invalid' } } }
          : { headers, contentType: 'text/event-stream',
            body: 'data: {"type":"token","content":"Owner fixture answer"}\n\ndata: {"type":"done"}\n\n' });
      }
    });
    const page = await context.newPage();
    const waitForModelRefresh = pat => page.waitForResponse(response =>
      new URL(response.url()).pathname === `${apiPrefix}/models`
      && response.request().headers().authorization === `Bearer ${pat}`
      && response.ok()
    ).then(response => response.finished());
    const controls = mobile
      ? { settings: '#btnTopSettings', openSettings: '#btnTopSettings', token: '#cfgToken', verify: '#btnSaveSettings', input: '#chatInput', send: '#btnSend' }
      : { settings: '#btnWikiRag', openSettings: '#wikiRagSettingsToggle', token: '#ragCfgToken', verify: '#ragCfgSave', input: '#wikiRagInput', send: '#wikiRagSubmit' };
    await page.goto(`${hosted}/thistle-notebook/${mobile ? 'mobile/' : ''}${owner ? '?wiki-owner=1' : ''}`);
    await openInitialSettings(page, mobile);
    assert.equal(await page.locator(controls.input).isDisabled(), true);
    const statusRow = page.locator('.pat-status-row');
    const clearBtn = page.locator('.pat-clear-btn');
    assert.equal(await statusRow.getAttribute('data-pat-status'), 'inactive');
    assert.equal(await clearBtn.isVisible(), false);
    await page.fill(controls.token, 'synthetic-owner-pat');
    await page.click(controls.verify);
    await page.locator(controls.verify).waitFor({ state: 'hidden' });
    await page.waitForFunction(selector => !document.querySelector(selector).disabled, controls.input);
    assert.deepEqual(paths, [apiPrefix + '/access', apiPrefix + '/health'],
      'submission reuses one verified health response, including its models');
    includeModelListInHealth = false; // Keep coverage of the older server's models fallback.
    const syncAlert = page.getByText(/Wiki updates are paused/);
    await syncAlert.waitFor({ state: 'visible' });
    await page.fill(controls.input, 'Find the owner fixture');
    await page.click(controls.send);
    await page.getByText('Owner fixture answer', { exact: true }).waitFor();
    const storage = await page.evaluate(() => JSON.stringify([ { ...localStorage }, { ...sessionStorage } ]));
    assert.ok(!storage.includes('synthetic-owner-pat') && !storage.includes('Owner fixture answer'));

    // Reopen Settings: PAT status is shown, invalid replacement (without Clear) keeps active PAT
    await page.click(controls.openSettings);
    assert.equal(await statusRow.getAttribute('data-pat-status'), 'active');
    assert.equal(await clearBtn.isVisible(), true);
    const beforeRejected = paths.length;
    await page.fill(controls.token, 'synthetic-wrong-replacement');
    await page.click(controls.verify);
    await page.waitForFunction(selector => !document.querySelector(selector).disabled, controls.verify);
    assert.equal(await statusRow.getAttribute('data-pat-status'), 'active');
    assert.equal(await page.locator(controls.input).isDisabled(), false);
    assert.deepEqual(paths.slice(beforeRejected), [apiPrefix + '/access', apiPrefix + '/health']);

    assert.equal(await page.getByText('Owner fixture answer', { exact: true }).count(), 1);
    const healthFailed = page.waitForResponse(res => res.url().endsWith(`${apiPrefix}/health`) && res.status() === 503);
    const beforeUnavailable = paths.length;
    await page.fill(controls.token, 'synthetic-health-failure-pat');
    await page.click(controls.verify);
    await healthFailed;
    await page.waitForFunction(selector => !document.querySelector(selector).disabled, controls.verify);
    assert.deepEqual(paths.slice(beforeUnavailable), [apiPrefix + '/access', apiPrefix + '/health']);
    assert.equal(await page.getByText('Owner fixture answer', { exact: true }).count(), 1);
    assert.equal(await statusRow.getAttribute('data-pat-status'), 'active');

    if (!mobile) {
      const warning = page.locator('#wikiRagPatAlert');
      for (const blank of [false, true]) {
        await page.click('#wikiRagClose');
        const earlier = armHealthGate(expectedPat);
        await page.click(controls.settings);
        await earlier.arrivedPromise;
        // The network request can start while the desktop drawer is still sliding open.
        await page.locator('#wikiRagDrawer').evaluate(drawer =>
          Promise.all(drawer.getAnimations().map(animation => animation.finished))
        );
        assert.equal(await page.locator(controls.verify).isVisible(), true);
        if (!blank) await page.fill(controls.token, expectedPat);
        failNextHealth = true;
        const failure = page.waitForResponse(r => r.url().endsWith(apiPrefix + '/health') && r.status() === 401);
        await page.click(controls.verify);
        await failure;
        await page.waitForFunction(selector => !document.querySelector(selector).disabled, controls.verify);
        await warning.filter({ hasText: 'HTTP 401' }).waitFor();
        assert.equal(await page.locator(controls.input).isDisabled(), true);

        const success = page.waitForResponse(r => r.url().endsWith(apiPrefix + '/health') && r.ok());
        earlier.release();
        await (await success).finished();
        await page.waitForTimeout(100);
        assert.equal(await warning.isVisible(), true, 'older check must not clear the newer warning');
        assert.equal(await page.locator(controls.input).isDisabled(), true);
      }
      await page.click(controls.verify);
      await warning.waitFor({ state: 'hidden' });
      await page.waitForFunction(selector => !document.querySelector(selector).disabled, controls.input);
      console.log('PASS desktop same-PAT submission and blank retry ignore older successful checks');
    }

    expectedPat = 'synthetic-rotated-pat';
    const rotatedRefresh = waitForModelRefresh(expectedPat);
    await page.fill(controls.token, expectedPat);
    await page.click(controls.verify);
    await rotatedRefresh;
    await page.locator(controls.verify).waitFor({ state: 'hidden' });
    assert.equal(await page.getByText('Owner fixture answer', { exact: true }).count(), 1);
    await page.click(controls.openSettings);
    expectedPat = 'synthetic-other-account-pat';
    const switchedRefresh = waitForModelRefresh(expectedPat);
    await page.fill(controls.token, expectedPat);
    await page.click(controls.verify);
    await switchedRefresh;
    await page.locator(controls.verify).waitFor({ state: 'hidden' });
    assert.equal(await page.getByText('Owner fixture answer', { exact: true }).count(), 0);
    await page.click(controls.openSettings);

    // Clear PAT during an in-flight replacement that later FAILS must keep PAT inactive & chat locked
    const failGate = armHealthGate('synthetic-slow-bad-pat');
    const failResp = page.waitForResponse(res => res.url().endsWith(`${apiPrefix}/health`) && res.status() === 401);
    await page.fill(controls.token, 'synthetic-slow-bad-pat');
    await page.click(controls.verify);
    await failGate.arrivedPromise;
    await clearBtn.click();
    assert.equal(await statusRow.getAttribute('data-pat-status'), 'inactive');
    assert.equal(await clearBtn.isVisible(), false);
    assert.equal(await page.getByText('Owner fixture answer', { exact: true }).count(), 0);
    assert.equal(await page.locator(controls.input).isDisabled(), true);
    failGate.release();
    await failResp;
    await page.waitForTimeout(80);
    assert.equal(await statusRow.getAttribute('data-pat-status'), 'inactive');
    assert.equal(await clearBtn.isVisible(), false);
    assert.equal(await page.locator(controls.input).isDisabled(), true);

    // Re-verify active PAT, then Clear PAT during an in-flight replacement that later SUCCEEDS
    expectedPat = 'synthetic-owner-pat';
    const reverifiedRefresh = waitForModelRefresh(expectedPat);
    await page.fill(controls.token, 'synthetic-owner-pat');
    await page.click(controls.verify);
    await reverifiedRefresh;
    await page.waitForFunction(selector => !document.querySelector(selector).disabled, controls.input);
    await page.click(controls.openSettings);
    expectedPat = 'synthetic-slow-ok-pat';
    const okGate = armHealthGate('synthetic-slow-ok-pat');
    const okResp = page.waitForResponse(res => res.url().endsWith(`${apiPrefix}/health`) && res.status() === 200);
    await page.fill(controls.token, 'synthetic-slow-ok-pat');
    await page.click(controls.verify);
    await okGate.arrivedPromise;
    await clearBtn.click();
    assert.equal(await statusRow.getAttribute('data-pat-status'), 'inactive');
    assert.equal(await clearBtn.isVisible(), false);
    assert.equal(await page.locator(controls.input).isDisabled(), true);
    okGate.release();
    await okResp;
    await page.waitForTimeout(80);
    assert.equal(await statusRow.getAttribute('data-pat-status'), 'inactive');
    assert.equal(await clearBtn.isVisible(), false);
    assert.equal(await page.locator(controls.input).isDisabled(), true);

    // Verify again, then exercise server-side 401 revocation and renewal
    expectedPat = 'synthetic-owner-pat';
    const preRevocationRefresh = waitForModelRefresh(expectedPat);
    await page.fill(controls.token, 'synthetic-owner-pat');
    await page.click(controls.verify);
    await preRevocationRefresh;
    await page.waitForFunction(selector => !document.querySelector(selector).disabled, controls.input);
    revoke = true;
    await page.fill(controls.input, 'Check the fixture again');
    const denied = page.waitForResponse(res => res.url().endsWith(chatEndpoint));
    await page.click(controls.send);
    assert.equal((await denied).status(), 401);
    await page.waitForFunction(selector => document.querySelector(selector).disabled, controls.input);
    const renewal = page.locator(mobile ? '#patAlert' : '#wikiRagPatAlert');
    await renewal.waitFor({ state: 'visible' });
    assert.match(await renewal.textContent(), /create a new PAT and verify it in Settings/);
    if (mobile) await page.click(controls.settings);
    revoke = false;
    crawlerLoginRequired = false;
    expectedPat = 'synthetic-renewed-pat';
    const renewedRefresh = waitForModelRefresh(expectedPat);
    await page.fill(controls.token, expectedPat);
    await page.click(controls.verify);
    await renewedRefresh;
    await page.waitForFunction(selector => !document.querySelector(selector).disabled, controls.input);
    await renewal.waitFor({ state: 'hidden' });
    await syncAlert.waitFor({ state: 'hidden' });
    if (!owner) {
      await page.click(controls.openSettings);
      await page.selectOption(mobile ? '#cfgProvider' : '#ragCfgProvider', 'elm');
      if (mobile) {
        await page.fill('#cfgElmKey', expectedPat);
        await page.click(controls.verify);
        await page.getByText('Use a separate University ELM API key.', { exact: true }).waitFor();
        await page.fill('#cfgElmKey', 'synthetic-elm-key');
      }
      await page.selectOption(mobile ? '#cfgModelSelect' : '#ragCfgModelSelect', campusModel);
      await page.click(controls.verify);
      expectedProvider = 'elm';
      await page.fill(controls.input, 'Search with University ELM');
      await page.click(controls.send);
      await page.getByText('Owner fixture answer', { exact: true }).waitFor();
    }
    assert.equal(paths[0], `${apiPrefix}/access`);
    assert.ok(paths.includes(`${apiPrefix}/models`));
    console.log(`PASS ${mobile ? 'mobile' : 'desktop'} ${mode} PAT, status/replace/clear, revocation and renewal`);
  } finally {
    await context.close();
  }
}

async function checkMobileRememberedCredentials(browser, origin) {
  const hosted = 'https://actinomycetes.github.io';
  const api = 'https://lab-wiki-rag.tagawa-lab.org';
  const campusModel = 'Qwen/Qwen3.5-397B-A17B-FP8';
  const context = await browser.newContext({ ...devices['iPhone 13'], serviceWorkers: 'block' });
  try {
    let revoke = false;
    let includeCatalogInHealth = false;
    const localModels = ['fixture-local', 'fixture-alt'];
    const heldRequests = new Map();
    function holdRequest(endpoint, token, status, proxy = false) {
      let arrived;
      let release;
      const entered = new Promise(resolve => { arrived = resolve; });
      const resumed = new Promise(resolve => { release = resolve; });
      heldRequests.set(`${endpoint} ${token}`, { arrived, resumed, status, proxy });
      return { entered, release };
    }
    const holdHealth = (token, status) => holdRequest('/api/member/health', token, status);
    const validPats = new Map([
      ['synthetic-member-pat', 'fixture-member-1'],
      ['synthetic-member-pat-rotated', 'fixture-member-1'],
      ['synthetic-other-member-pat', 'fixture-member-2'],
    ]);
    const chatRequests = [];
    await context.route(`${hosted}/**`, async route => {
      const headers = route.request().headers();
      assert.equal(headers.authorization, undefined);
      assert.equal(headers.cookie, undefined);
      const url = new URL(route.request().url());
      const localPath = url.pathname.replace(/^\/thistle-notebook/, '');
      await route.fulfill({ response: await route.fetch({ url: origin + localPath + url.search }) });
    });
    await context.route('https://elm.edina.ac.uk/api/v1/**', async route => {
      const request = route.request();
      const headers = { 'Access-Control-Allow-Origin': hosted, 'Access-Control-Allow-Headers': 'Authorization' };
      if (request.method() === 'OPTIONS') return route.fulfill({ status: 204, headers });
      assert.equal(request.headers().authorization, 'Bearer synthetic-elm-key');
      await route.fulfill({ headers, json: { data: [{ id: campusModel }] } });
    });
    await context.route(`${api}/**`, async route => {
      const request = route.request();
      const endpoint = new URL(request.url()).pathname;
      const headers = { 'Access-Control-Allow-Origin': hosted, 'Access-Control-Allow-Headers': 'Authorization, Content-Type' };
      if (request.method() === 'OPTIONS') return route.fulfill({ status: 204, headers });
      if (endpoint === '/api/member/access') {
        return route.fulfill({ headers, json: { mode: 'wiki-member-pat' } });
      }
      const auth = request.headers().authorization || '';
      const token = auth.startsWith('Bearer ') ? auth.slice(7) : '';
      const account = validPats.get(token);
      if (revoke || !account) {
        return route.fulfill({ status: 401, headers, json: { detail: { code: 'pat_invalid' } } });
      }
      const key = `${endpoint} ${token}`;
      const hold = heldRequests.get(key);
      if (hold) {
        heldRequests.delete(key);
        hold.arrived();
        await hold.resumed;
        if (hold.proxy) return route.fulfill({ status: hold.status, headers, body: 'Synthetic proxy response' });
        if (hold.status !== 200) {
          return route.fulfill({ status: hold.status, headers, json: { detail: hold.status === 401
            ? { code: 'pat_invalid' } : { code: 'pat_unavailable', upstream_status: 302 } } });
        }
      }
      if (endpoint === '/api/member/health') {
        return route.fulfill({
          headers,
          json: {
            status: 'ok',
            default_local_model: 'fixture-local',
            pat_account: account,
            ...(includeCatalogInHealth ? { local_models: localModels } : {}),
            default_elm_model: campusModel,
            on_campus_elm_orgs: ['qwen'],
          },
        });
      }
      if (endpoint === '/api/member/models') {
        return route.fulfill({ headers, json: { local_models: localModels } });
      }
      const body = request.postDataJSON();
      chatRequests.push({ token, account, provider: body.provider, elmKey: body.elm_api_key || '', model: body.model });
      return route.fulfill({
        headers,
        contentType: 'text/event-stream',
        body: 'data: {"type":"token","content":"Persisted member answer"}\n\ndata: {"type":"done"}\n\n',
      });
    });

    const page = await context.newPage();
    await page.goto(`${hosted}/thistle-notebook/mobile/`);
    await page.click('#btnModelPicker');
    assert.equal(await page.locator('#modelOptionList button').count(), 0);
    assert.match(await page.locator('#modelSheetSub').textContent(), /Verify your wiki PAT/);
    await page.click('#btnCloseModelSheet');
    await page.click('#btnTopSettings');
    assert.equal(await page.locator('#cfgModelSelect').isDisabled(), true);
    assert.match(await page.locator('#cfgModelSelect option').textContent(), /Verify your wiki PAT/);
    assert.equal(await page.locator('#cfgCustomModel').isVisible(), false);
    assert.equal(await page.locator('#cfgRememberToken').isVisible(), true);
    assert.equal(await page.locator('#cfgRememberToken').isChecked(), false);
    await page.fill('#cfgToken', 'synthetic-member-pat');
    await page.check('#cfgRememberToken');
    await page.selectOption('#cfgProvider', 'elm');
    assert.equal(await page.locator('#cfgRememberElmKey').isVisible(), true);
    await page.fill('#cfgElmKey', 'synthetic-elm-key');
    await page.check('#cfgRememberElmKey');
    await page.selectOption('#cfgModelSelect', campusModel);
    const verified = page.waitForResponse(r => new URL(r.url()).pathname === '/api/member/models' && r.ok());
    await page.click('#btnSaveSettings');
    await verified;
    await page.waitForFunction(() => !document.querySelector('#chatInput').disabled);
    assert.equal(await page.evaluate(() => document.cookie), '');

    // Resume with a temporary wiki failure, then retry without re-entering either secret.
    const savedCredentials = await page.evaluate(() => localStorage.getItem('tn.mobileWikiPat:member'));
    const proxy = holdHealth('synthetic-member-pat', 502);
    await page.evaluate(() => {
      window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }));
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await proxy.entered;
    assert.equal(await page.locator('#chatInput').isDisabled(), true);
    proxy.release();
    await page.locator('#patAlert').filter({ hasText: 'HTTP 502, wiki HTTP 302' }).waitFor();
    assert.equal(await page.locator('#chatInput').isDisabled(), true);
    assert.equal(await page.evaluate(() => localStorage.getItem('tn.mobileWikiPat:member')), savedCredentials);
    await page.click('#btnTopSettings');
    assert.equal(await page.locator('#cfgToken').inputValue(), '');
    await page.click('#btnSaveSettings');
    await page.locator('#patAlert').waitFor({ state: 'hidden' });
    await page.waitForFunction(() => !document.querySelector('#chatInput').disabled);
    assert.equal(await page.evaluate(() => localStorage.getItem('tn.mobileWikiPat:member')), savedCredentials);
    await page.click('#btnCloseSettings');
    for (const blank of [false, true]) {
      const earlier = holdHealth('synthetic-member-pat', 200);
      await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true })));
      await earlier.entered;
      const untyped401 = holdRequest('/api/member/health', 'synthetic-member-pat', 401, true);
      if (!blank) {
        await page.click('#btnTopSettings');
        await page.fill('#cfgToken', 'synthetic-member-pat');
      }
      await page.click('#btnSaveSettings');
      await untyped401.entered;
      untyped401.release();
      await page.waitForFunction(() => !document.querySelector('#btnSaveSettings').disabled);
      const warning = page.locator('#patAlert').filter({ hasText: 'HTTP 401' });
      await warning.waitFor();
      assert.equal(await page.locator('#chatInput').isDisabled(), true);

      const success = page.waitForResponse(r => r.url().endsWith('/api/member/health') && r.ok());
      earlier.release();
      await (await success).finished();
      await page.waitForTimeout(100);
      assert.equal(await warning.isVisible(), true, 'older resume must not clear the newer warning');
      assert.equal(await page.locator('#chatInput').isDisabled(), true);
      assert.equal(await page.evaluate(() => localStorage.getItem('tn.mobileWikiPat:member')), savedCredentials);
    }
    await page.click('#btnSaveSettings');
    await page.locator('#patAlert').waitFor({ state: 'hidden' });
    await page.waitForFunction(() => !document.querySelector('#chatInput').disabled);
    await page.click('#btnCloseSettings');
    console.log('PASS mobile same-PAT submission and blank retry ignore older resume checks and preserve credentials');

    // 1. Reload preserves PAT, ELM key, provider, and model automatically (no re-entry, no cookies, no chat persisted)
    const afterReload = page.waitForResponse(r => new URL(r.url()).pathname === '/api/member/models' && r.ok());
    await page.reload();
    await afterReload;
    await page.waitForFunction(() => !document.querySelector('#chatInput').disabled);
    await page.fill('#chatInput', 'Ask after reload');
    await page.click('#btnSend');
    await page.getByText('Persisted member answer', { exact: true }).waitFor();
    assert.equal(chatRequests.at(-1).provider, 'elm');
    assert.equal(chatRequests.at(-1).elmKey, 'synthetic-elm-key');
    const storedAfterChat = await page.evaluate(() => JSON.stringify({ local: { ...localStorage }, cookie: document.cookie }));
    assert.equal(await page.evaluate(() => document.cookie), '');
    assert.ok(!storedAfterChat.includes('Persisted member answer'));

    // 2. Same-account PAT rotation after restore preserves existing chat AND ELM key
    await page.click('#btnTopSettings');
    await page.fill('#cfgToken', 'synthetic-member-pat-rotated');
    const rotated = page.waitForResponse(r => new URL(r.url()).pathname === '/api/member/models' && r.ok());
    await page.click('#btnSaveSettings');
    await rotated;
    await page.waitForFunction(() => document.querySelector('#settingsSheetOverlay').hidden);
    assert.equal(await page.getByText('Persisted member answer', { exact: true }).count(), 1);
    await page.fill('#chatInput', 'Follow-up after same-account rotation');
    await page.click('#btnSend');
    await page.waitForFunction(() => document.querySelectorAll('.msg.assistant').length === 2);
    assert.equal(chatRequests.at(-1).token, 'synthetic-member-pat-rotated');
    assert.equal(chatRequests.at(-1).provider, 'elm');
    assert.equal(chatRequests.at(-1).elmKey, 'synthetic-elm-key');

    // 2a. Two-tab same-account reconciliation: Forget ELM key and PAT rotation in Tab A
    //     cannot be undone by an ordinary blank-PAT Settings save in Tab B.
    const tabSameAcct = await context.newPage();
    const tabSameAcctReady = tabSameAcct.waitForResponse(r => new URL(r.url()).pathname === '/api/member/models' && r.ok());
    await tabSameAcct.goto(`${hosted}/thistle-notebook/mobile/`);
    await tabSameAcctReady;
    await tabSameAcct.waitForFunction(() => !document.querySelector('#chatInput').disabled);
    // Forget ELM key in Tab A
    await page.click('#btnTopSettings');
    await page.click('#btnForgetElmKey');
    await page.waitForTimeout(80);
    const afterForgetStored = await page.evaluate(() => JSON.parse(localStorage.getItem('tn.mobileWikiPat:member') || 'null'));
    assert.equal(afterForgetStored?.rememberElmKey, false);
    assert.equal(afterForgetStored?.elmKey, '');
    await page.click('#btnCloseSettings');
    // Open Settings in Tab B and press Save without entering a key: must NOT resurrect forgotten ELM key
    await tabSameAcct.click('#btnTopSettings');
    await tabSameAcct.click('#btnSaveSettings');
    await tabSameAcct.waitForTimeout(80);
    // Reload Tab A: PAT must still work and forgotten ELM key must stay absent
    const tabAReloaded = page.waitForResponse(r => new URL(r.url()).pathname === '/api/member/models' && r.ok());
    await page.reload();
    await tabAReloaded;
    await page.waitForFunction(() => !document.querySelector('#chatInput').disabled);
    const storedAfterTabBSave = await page.evaluate(() => JSON.parse(localStorage.getItem('tn.mobileWikiPat:member') || 'null'));
    assert.equal(storedAfterTabBSave?.rememberElmKey, false);
    assert.equal(storedAfterTabBSave?.elmKey, '');
    await page.fill('#chatInput', 'Verify PAT works without forgotten ELM key');
    await page.click('#btnSend');
    await page.waitForFunction(() => document.querySelectorAll('.msg.assistant').length === 1);
    assert.equal(chatRequests.at(-1).token, 'synthetic-member-pat-rotated');
    assert.equal(chatRequests.at(-1).provider, 'local');
    assert.equal(chatRequests.at(-1).elmKey, '');
    // Same-account PAT rotation in Tab A cannot be overwritten by an ordinary Settings save in Tab B
    await page.click('#btnTopSettings');
    await page.fill('#cfgToken', 'synthetic-member-pat');
    const rotatedBack = page.waitForResponse(r => new URL(r.url()).pathname === '/api/member/models' && r.ok());
    await page.click('#btnSaveSettings');
    await rotatedBack;
    await tabSameAcct.click('#btnTopSettings');
    await tabSameAcct.selectOption('#cfgTopK', '12');
    await tabSameAcct.click('#btnSaveSettings');
    await tabSameAcct.waitForTimeout(80);
    const tabAReloadedRot = page.waitForResponse(r => new URL(r.url()).pathname === '/api/member/models' && r.ok());
    await page.reload();
    await tabAReloadedRot;
    await page.waitForFunction(() => !document.querySelector('#chatInput').disabled);
    await page.fill('#chatInput', 'Verify rotated PAT survives Tab B Settings save');
    await page.click('#btnSend');
    await page.waitForFunction(() => document.querySelectorAll('.msg.assistant').length === 1);
    assert.equal(chatRequests.at(-1).token, 'synthetic-member-pat');
    await tabSameAcct.close();

    // Re-save ELM key before testing different-account PAT switch cleanup
    await page.click('#btnTopSettings');
    await page.selectOption('#cfgProvider', 'elm');
    await page.fill('#cfgElmKey', 'synthetic-elm-key');
    await page.check('#cfgRememberElmKey');
    await page.selectOption('#cfgModelSelect', campusModel);
    await page.click('#btnSaveSettings');
    await page.waitForTimeout(80);

    // 2b. Different-account PAT switch after restore clears chat AND clears previous account's ELM key
    await page.click('#btnTopSettings');
    await page.fill('#cfgToken', 'synthetic-other-member-pat');
    const switched = page.waitForResponse(r => new URL(r.url()).pathname === '/api/member/models' && r.ok());
    await page.click('#btnSaveSettings');
    await switched;
    await page.waitForFunction(() => document.querySelector('#settingsSheetOverlay').hidden);
    assert.equal(await page.getByText('Persisted member answer', { exact: true }).count(), 0);
    await page.fill('#chatInput', 'Query from account 2');
    await page.click('#btnSend');
    await page.waitForFunction(() => document.querySelectorAll('.msg.assistant').length === 1);
    assert.equal(chatRequests.at(-1).token, 'synthetic-other-member-pat');
    assert.equal(chatRequests.at(-1).provider, 'local');
    assert.equal(chatRequests.at(-1).elmKey, '');

    // 3. Cross-tab Clear PAT locks search and removes open model choices from other tabs
    const tabB = await context.newPage();
    const tabBLoaded = tabB.waitForResponse(r => new URL(r.url()).pathname === '/api/member/models' && r.ok());
    await tabB.goto(`${hosted}/thistle-notebook/mobile/`);
    await tabBLoaded;
    await tabB.waitForFunction(() => !document.querySelector('#chatInput').disabled);
    await tabB.click('#btnModelPicker');
    await tabB.getByRole('radio', { name: /fixture-alt/ }).click();
    assert.equal(await tabB.locator('#modelPillLabel').textContent(), 'fixture-alt');
    await tabB.click('#btnModelPicker');
    await tabB.waitForSelector('#modelOptionList .model-opt');
    await page.click('#btnTopSettings');
    await page.click('.pat-clear-btn');
    await tabB.locator('#modelOptionList .model-opt').first().waitFor({ state: 'hidden' });
    assert.match(await tabB.locator('#modelSheetSub').textContent(), /Verify your wiki PAT/);
    assert.equal(await tabB.locator('#chatInput').isDisabled(), true);
    assert.equal(await tabB.evaluate(() => localStorage.getItem('tn.mobileWikiPat:member')), null);
    const freshTab = await context.newPage();
    await freshTab.goto(`${hosted}/thistle-notebook/mobile/`);
    await freshTab.waitForTimeout(150);
    assert.equal(await freshTab.locator('#chatInput').isDisabled(), true);
    await tabB.close();
    await freshTab.close();

    // 4. Remember ONLY ELM key (not PAT): same-account sign-in keeps it, different-account sign-in discards it,
    //    and Forget ELM key works even with no active PAT.
    await page.reload();
    await page.click('#btnTopSettings');
    await page.fill('#cfgToken', 'synthetic-member-pat');
    await page.uncheck('#cfgRememberToken');
    await page.selectOption('#cfgProvider', 'elm');
    await page.fill('#cfgElmKey', 'synthetic-elm-key');
    await page.check('#cfgRememberElmKey');
    await page.selectOption('#cfgModelSelect', campusModel);
    const elmOnlyVerified = page.waitForResponse(r => new URL(r.url()).pathname === '/api/member/models' && r.ok());
    await page.click('#btnSaveSettings');
    await elmOnlyVerified;

    // Reload: no active PAT, ELM key remembered -> Forget ELM key button is visible even without active PAT
    await page.reload();
    await page.waitForTimeout(100);
    assert.equal(await page.locator('#chatInput').isDisabled(), true);
    await page.click('#btnTopSettings');
    assert.equal(await page.locator('#btnForgetElmKey').isVisible(), true);
    // 4a. Same-account PAT sign-in preserves the remembered ELM key
    await page.fill('#cfgToken', 'synthetic-member-pat-rotated');
    const sameAcctReady = page.waitForResponse(r => new URL(r.url()).pathname === '/api/member/models' && r.ok());
    await page.click('#btnSaveSettings');
    await sameAcctReady;
    await page.fill('#chatInput', 'Same account after ELM-only reload');
    await page.click('#btnSend');
    await page.waitForFunction(() => document.querySelectorAll('.msg.assistant').length === 1);
    assert.equal(chatRequests.at(-1).account, 'fixture-member-1');
    assert.equal(chatRequests.at(-1).provider, 'elm');
    assert.equal(chatRequests.at(-1).elmKey, 'synthetic-elm-key');

    // 4b. Reload again (still only Account 1's ELM key remembered), then sign in as Account 2 -> Account 1's ELM key is discarded
    await page.reload();
    await page.waitForTimeout(100);
    await page.click('#btnTopSettings');
    await page.fill('#cfgToken', 'synthetic-other-member-pat');
    const diffAcctReady = page.waitForResponse(r => new URL(r.url()).pathname === '/api/member/models' && r.ok());
    await page.click('#btnSaveSettings');
    await diffAcctReady;
    await page.fill('#chatInput', 'Different account after ELM-only reload');
    await page.click('#btnSend');
    await page.waitForFunction(() => document.querySelectorAll('.msg.assistant').length === 1);
    assert.equal(chatRequests.at(-1).account, 'fixture-member-2');
    assert.equal(chatRequests.at(-1).provider, 'local');
    assert.equal(chatRequests.at(-1).elmKey, '');

    // 4c. Two-tab ELM-only Forget: remember ONLY ELM key, reload two tabs (no active PAT in either),
    //     open Settings in Tab B, click Forget ELM key in Tab A, then sign into the same account in Tab B
    //     with ONLY a PAT -> forgotten ELM key must stay absent in memory, storage, and after reload.
    await page.click('#btnTopSettings');
    await page.selectOption('#cfgProvider', 'elm');
    await page.fill('#cfgElmKey', 'synthetic-elm-key');
    await page.check('#cfgRememberElmKey');
    await page.selectOption('#cfgModelSelect', campusModel);
    await page.click('#btnSaveSettings');
    await page.reload();
    await page.waitForTimeout(100);
    const tabElmOnlyB = await context.newPage();
    await tabElmOnlyB.goto(`${hosted}/thistle-notebook/mobile/`);
    await tabElmOnlyB.waitForTimeout(100);
    assert.equal(await page.locator('#chatInput').isDisabled(), true);
    assert.equal(await tabElmOnlyB.locator('#chatInput').isDisabled(), true);
    // Open Settings in Tab B first (while ELM key is still remembered)
    await tabElmOnlyB.click('#btnTopSettings');
    assert.equal(await tabElmOnlyB.locator('#cfgRememberElmKey').isChecked(), true);
    assert.equal(await tabElmOnlyB.locator('#btnForgetElmKey').isVisible(), true);
    // Forget ELM key in Tab A
    await page.click('#btnTopSettings');
    assert.equal(await page.locator('#btnForgetElmKey').isVisible(), true);
    await page.click('#btnForgetElmKey');
    await page.waitForTimeout(100);
    assert.equal(await page.locator('#btnForgetElmKey').isVisible(), false);
    assert.equal(await page.evaluate(() => localStorage.getItem('tn.mobileWikiPat:member')), null);
    // Tab B must clear its cached ELM key, input, and checkbox live even with no active PAT
    assert.equal(await tabElmOnlyB.locator('#cfgRememberElmKey').isChecked(), false);
    assert.equal(await tabElmOnlyB.locator('#cfgElmKey').inputValue(), '');
    assert.equal(await tabElmOnlyB.locator('#btnForgetElmKey').isVisible(), false);
    // Sign into the SAME Wiki account in Tab B with ONLY a PAT (unchecked Remember PAT)
    await tabElmOnlyB.fill('#cfgToken', 'synthetic-other-member-pat');
    const tabBSignIn = tabElmOnlyB.waitForResponse(r => new URL(r.url()).pathname === '/api/member/models' && r.ok());
    await tabElmOnlyB.click('#btnSaveSettings');
    await tabBSignIn;
    await tabElmOnlyB.fill('#chatInput', 'Chat after two-tab ELM-only forget');
    await tabElmOnlyB.click('#btnSend');
    await tabElmOnlyB.waitForFunction(() => document.querySelectorAll('.msg.assistant').length === 1);
    assert.equal(chatRequests.at(-1).provider, 'local');
    assert.equal(chatRequests.at(-1).elmKey, '');
    assert.equal(await tabElmOnlyB.evaluate(() => localStorage.getItem('tn.mobileWikiPat:member')), null);
    await tabElmOnlyB.close();
    // Reload Tab A and confirm record stays completely absent
    await page.reload();
    await page.waitForTimeout(100);
    await page.click('#btnTopSettings');
    assert.equal(await page.locator('#btnForgetElmKey').isVisible(), false);
    assert.equal(await page.locator('#cfgElmKey').inputValue(), '');
    assert.equal(await page.evaluate(() => localStorage.getItem('tn.mobileWikiPat:member')), null);

    // 5. Evicting localStorage alone still restores from IndexedDB backup on reload, and 401 revocation wipes storage
    await page.fill('#cfgToken', 'synthetic-member-pat');
    await page.check('#cfgRememberToken');
    const reVerified = page.waitForResponse(r => new URL(r.url()).pathname === '/api/member/models' && r.ok());
    await page.click('#btnSaveSettings');
    await reVerified;
    await page.evaluate(() => localStorage.clear());
    const afterIdbRestore = page.waitForResponse(r => new URL(r.url()).pathname === '/api/member/models' && r.ok());
    await page.reload();
    await afterIdbRestore;
    await page.waitForFunction(() => !document.querySelector('#chatInput').disabled);
    revoke = true;
    await page.reload();
    await page.locator('#patAlert').waitFor({ state: 'visible' });
    await page.waitForTimeout(80);
    revoke = false;
    await page.reload();
    await page.waitForTimeout(120);
    assert.equal(await page.locator('#chatInput').isDisabled(), true);
    // A delayed startup rejection of the old saved token must not cancel an independently valid replacement.
    await page.click('#btnTopSettings');
    await page.fill('#cfgToken', 'synthetic-member-pat');
    await page.check('#cfgRememberToken');
    const savedAgain = page.waitForResponse(r => new URL(r.url()).pathname === '/api/member/models' && r.ok());
    await page.click('#btnSaveSettings');
    await savedAgain;
    const startup = holdHealth('synthetic-member-pat', 401);
    await page.reload();
    await startup.entered;
    await page.click('#btnTopSettings');
    await page.fill('#cfgToken', 'synthetic-member-pat-rotated');
    const replacement = holdHealth('synthetic-member-pat-rotated', 200);
    await page.click('#btnSaveSettings');
    await replacement.entered;
    startup.release();
    await page.locator('#patAlert').waitFor({ state: 'visible' });
    await page.waitForFunction(() => document.querySelector('#chatInput').disabled);
    const recovered = page.waitForResponse(r => new URL(r.url()).pathname === '/api/member/models' && r.ok()
      && r.request().headers().authorization === 'Bearer synthetic-member-pat-rotated');
    replacement.release();
    await recovered;
    await page.waitForFunction(() => !document.querySelector('#chatInput').disabled);
    const recoveredRecord = await page.evaluate(() => JSON.parse(localStorage.getItem('tn.mobileWikiPat:member')));
    assert.equal(recoveredRecord?.token, 'synthetic-member-pat-rotated');
    await page.fill('#chatInput', 'Search after recovering from the rejected saved PAT');
    await page.click('#btnSend');
    await page.getByText('Persisted member answer', { exact: true }).waitFor();
    assert.equal(chatRequests.at(-1).token, 'synthetic-member-pat-rotated');
    console.log('PASS mobile opt-in remembered PAT + ELM key (cross-tab clear, account binding, rotation, Forget ELM, IDB/401)');

    let oldToken = 'synthetic-member-pat-rotated';
    let newToken = 'synthetic-member-pat';
    for (const [endpoint, status] of [['/api/member/health', 401], ['/api/member/models', 403]]) {
      const held = holdRequest(endpoint, oldToken, status);
      const otherTab = await context.newPage();
      try {
        await otherTab.goto(`${hosted}/thistle-notebook/mobile/`);
        await held.entered;
        await page.click('#btnTopSettings');
        await page.fill('#cfgToken', newToken);
        const saved = page.waitForResponse(r => new URL(r.url()).pathname === '/api/member/models' && r.ok()
          && r.request().headers().authorization === `Bearer ${newToken}`);
        await page.click('#btnSaveSettings');
        await saved;

        await otherTab.fill('#chatInput', 'Search after the PAT was rotated in another tab');
        await otherTab.click('#btnSend');
        const answers = otherTab.getByText('Persisted member answer', { exact: true });
        await answers.first().waitFor();
        assert.equal(chatRequests.at(-1).token, newToken);

        const stale = otherTab.waitForResponse(r => new URL(r.url()).pathname === endpoint && r.status() === status);
        held.release();
        await (await stale).finished();
        await otherTab.fill('#chatInput', 'Search after the old request was rejected', { timeout: 3000 });
        await otherTab.click('#btnSend');
        await answers.nth(1).waitFor();
        assert.equal(chatRequests.at(-1).token, newToken);
        assert.equal(await otherTab.locator('#patAlert').isVisible(), false);
        const record = await page.evaluate(() => JSON.parse(localStorage.getItem('tn.mobileWikiPat:member')));
        assert.equal(record?.token, newToken);
      } finally {
        held.release();
        await otherTab.close();
      }
      [oldToken, newToken] = [newToken, oldToken];
    }
    console.log('PASS mobile stale cross-tab health 401 and models 403 preserve the rotated PAT');

    await page.evaluate(() => {
      localStorage.setItem('tn.mobileWikiPatPrefs:member', JSON.stringify({
        provider: 'local', model: 'qwen2.5:7b', topK: 5,
      }));
    });
    const catalog = page.waitForResponse(r => new URL(r.url()).pathname === '/api/member/models' && r.ok());
    await page.reload();
    await catalog;
    await page.waitForFunction(() => document.querySelector('#modelPillLabel').textContent === 'fixture-local');
    await page.click('#btnModelPicker');
    assert.deepEqual(await page.locator('#modelOptionList .model-opt-title').allTextContents(), ['fixture-local', 'fixture-alt']);
    await page.click('#btnCloseModelSheet');
    await page.click('#btnTopSettings');
    const options = await page.locator('#cfgModelSelect option').evaluateAll(nodes => nodes.map(node => node.value));
    assert.deepEqual(options, ['fixture-local', 'fixture-alt']);
    assert.equal(await page.locator('#cfgModelSelect').inputValue(), 'fixture-local');
    assert.equal(await page.locator('#cfgCustomModel').isVisible(), false);
    assert.equal(await page.evaluate(() => JSON.parse(localStorage.getItem('tn.mobileWikiPatPrefs:member')).model), '');
    await page.click('#btnCloseSettings');
    await page.fill('#chatInput', 'Search with the server default');
    await page.click('#btnSend');
    await page.getByText('Persisted member answer', { exact: true }).waitFor();
    assert.equal(chatRequests.at(-1).model, 'fixture-local');
    console.log('PASS mobile model pickers use the verified catalog and discard a removed saved model');

    includeCatalogInHealth = true;
    await page.click('#btnModelPicker');
    await page.getByRole('radio', { name: /fixture-alt/ }).click();
    const tokenBeforeRetry = chatRequests.at(-1).token;
    for (const submittedPat of ['', tokenBeforeRetry, 'synthetic-other-member-pat']) {
      const failure = holdHealth(tokenBeforeRetry, 502);
      await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true })));
      await failure.entered;
      failure.release();
      await page.locator('#patAlert').filter({ hasText: 'HTTP 502' }).waitFor();
      await page.click('#btnTopSettings');
      assert.equal(await page.locator('#cfgModelSelect').isDisabled(), true);
      if (submittedPat) await page.fill('#cfgToken', submittedPat);
      await page.click('#btnSaveSettings');
      await page.locator('#patAlert').waitFor({ state: 'hidden' });
      if (!submittedPat) await page.click('#btnCloseSettings');
      else await page.locator('#settingsSheetOverlay').waitFor({ state: 'hidden' });

      const switchedAccount = submittedPat && submittedPat !== tokenBeforeRetry;
      const expectedModel = switchedAccount ? 'fixture-local' : 'fixture-alt';
      const expectedPreference = switchedAccount ? '' : expectedModel;
      assert.equal(await page.locator('#modelPillLabel').textContent(), expectedModel);
      assert.equal(
        await page.evaluate(() => JSON.parse(localStorage.getItem('tn.mobileWikiPatPrefs:member')).model),
        expectedPreference,
      );
      const answers = page.getByText('Persisted member answer', { exact: true });
      const nextAnswer = answers.nth(await answers.count());
      await page.fill('#chatInput', 'Search after wiki verification retry');
      await page.click('#btnSend');
      await nextAnswer.waitFor();
      assert.equal(chatRequests.at(-1).model, expectedModel);
      assert.equal(chatRequests.at(-1).token, submittedPat || tokenBeforeRetry);
    }
    console.log('PASS mobile PAT retries keep a valid same-account model and reset it on an account switch');
  } finally {
    await context.close();
  }
}

async function main() {
  const server = spawn(process.env.PAT_PILOT_TEST_PYTHON || 'python3', ['-c', serverCode], { cwd: backend });
  let browser;
  let startupTimer;
  try {
    const origin = await new Promise((resolve, reject) => {
      let output = '';
      startupTimer = setTimeout(() => reject(new Error(output || 'Pilot server startup timed out')), 10000);
      server.once('error', reject);
      server.once('exit', code => reject(new Error(output || `Pilot server exited with ${code}`)));
      server.stderr.on('data', chunk => {
        output += chunk;
        const match = output.match(/Uvicorn running on (http:\/\/127\.0\.0\.1:\d+)/);
        if (match) resolve(match[1]);
      });
    });
    browser = await chromium.launch();
    await checkFrontend(browser, origin, false);
    await checkFrontend(browser, origin, true);
    await checkHostedFrontend(browser, origin, false);
    await checkHostedFrontend(browser, origin, true);
    await checkHostedFrontend(browser, origin, false, true);
    await checkHostedFrontend(browser, origin, true, true);
    await checkProductionFrontend(browser, origin, false);
    await checkProductionFrontend(browser, origin, true);
    await checkProductionFrontend(browser, origin, false, false);
    await checkProductionFrontend(browser, origin, true, false);
    await checkMobileRememberedCredentials(browser, origin);
  } finally {
    clearTimeout(startupTimer);
    await browser?.close();
    server.kill();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
