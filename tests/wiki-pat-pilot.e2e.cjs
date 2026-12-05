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
    await page.click(controls.settings);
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
    await page.click(controls.settings);
    assert.equal(await page.locator(controls.input).isDisabled(), true);
    console.log(`PASS ${mobile ? 'mobile' : 'desktop'} PAT gate, synthetic chat, and reload isolation`);
  } finally {
    await context.close();
  }
}

async function checkHostedFrontend(browser, origin, mobile) {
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
    const page = await context.newPage();
    await page.goto(`${hosted}${mobile ? '/mobile/' : '/'}?wiki-pat-pilot=1`);
    await page.click(mobile ? '#btnTopSettings' : '#btnWikiRag');
    const input = page.locator(mobile ? '#cfgToken' : '#ragCfgToken');
    assert.equal(await input.isVisible(), false);
    assert.equal(await input.isDisabled(), true);
    assert.equal(await input.inputValue(), '');
    assert.equal(await page.locator(mobile ? '#chatInput' : '#wikiRagInput').isDisabled(), true);
    const settings = page.locator(mobile ? '#settingsSheetOverlay' : '#wikiRagSettings');
    await settings.getByText('Open the local PAT pilot at localhost or 127.0.0.1 on the machine running it.',
      { exact: true }).waitFor({ state: 'visible' });
    const rejected = await page.evaluate(async () => {
      const pilot = await import('/mobile/js/wiki-pat-pilot.js');
      try {
        await pilot.exchangeWikiPat('synthetic-valid-pat');
        return false;
      } catch (error) {
        return !pilot.PAT_PILOT && error.message === pilot.LOCAL_PILOT_INSTRUCTION;
      }
    });
    assert.equal(rejected, true);
    assert.deepEqual(apiRequests, []);
    console.log(`PASS ${mobile ? 'mobile' : 'desktop'} hosted page shows guidance and sends no PAT or API request`);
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
  } finally {
    clearTimeout(startupTimer);
    await browser?.close();
    server.kill();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
