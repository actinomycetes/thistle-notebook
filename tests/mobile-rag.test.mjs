import test from 'node:test';
import assert from 'node:assert/strict';

import {
  AUTO_MODEL_VALUE,
  CFG_KEY,
  CUSTOM_MODEL_VALUE,
  DEFAULT_ELM_MODEL,
  DEFAULT_TOP_K,
  ELM_KEY_STORAGE,
  TOKEN_KEY,
  buildCitationMarkdown,
  buildModelOptions,
  classifyElmModel,
  createEmptySession,
  dedupeSources,
  deleteMessageFromSession,
  flushSseBuffer,
  formatModelPillLabel,
  loadConfig,
  loadSessions,
  localModelDisplayName,
  normalizeInventoryBoxes,
  normalizeServerUrl,
  normalizeTaggedGemmaModel,
  normalizeTopK,
  parseSseLines,
  sanitizeSourceUrl,
  saveConfig,
  saveSessions,
  sessionToHistory,
  validateHeaderSecret,
  validateRagRequest,
} from '../mobile/js/rag-core.js';
import { classify as classifyDesktopElm, CAMPUS_ELM_ORGS as DESKTOP_CAMPUS_ELM_ORGS } from '../js/elm.js';
import {
  buildModelOptions as buildDesktopModelOptions,
  validateRagRequest as validateDesktopRagRequest,
} from '../js/rag.js';

function makeMemoryStorage() {
  const map = new Map();
  return {
    getItem: k => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: k => map.delete(k),
  };
}

test('normalizeServerUrl validates http/https and strips trailing slashes', () => {
  assert.deepEqual(normalizeServerUrl('https://lab-wiki-rag.tagawa-lab.org///'), {
    ok: true,
    url: 'https://lab-wiki-rag.tagawa-lab.org',
    error: '',
  });
  assert.equal(normalizeServerUrl('ftp://example.com').ok, false);
  assert.equal(normalizeServerUrl('').ok, false);
  assert.equal(normalizeServerUrl('not a url').ok, false);
});

test('sanitizeSourceUrl strips javascript: and non-http(s) URLs', () => {
  assert.equal(sanitizeSourceUrl('https://www.wiki.ed.ac.uk/display/TAG/Cell+Lines'), 'https://www.wiki.ed.ac.uk/display/TAG/Cell+Lines');
  assert.equal(sanitizeSourceUrl('javascript:alert(1)'), '');
  assert.equal(sanitizeSourceUrl('data:text/html,<script>alert(1)</script>'), '');
  assert.equal(sanitizeSourceUrl(''), '');
});

test('dedupeSources and buildCitationMarkdown deduplicate and format citations safely', () => {
  const sources = [
    { title: 'Cell Line Inventory', url: 'https://www.wiki.ed.ac.uk/p1', section: 'LN2 Stocks' },
    { title: 'Cell Line Inventory', url: 'https://www.wiki.ed.ac.uk/p1', section: 'LN2 Stocks' },
    { title: 'Malicious', url: 'javascript:alert(1)', section: 'Overview' },
  ];
  const deduped = dedupeSources(sources);
  assert.equal(deduped.length, 2);
  assert.equal(deduped[0].label, 'Cell Line Inventory · LN2 Stocks');
  assert.equal(deduped[1].url, '');
  assert.equal(deduped[1].label, 'Malicious');

  const md = buildCitationMarkdown('**HEK293T** is in Box 4.', sources);
  assert.ok(md.includes('[Cell Line Inventory (LN2 Stocks)](https://www.wiki.ed.ac.uk/p1)'));
  assert.ok(!md.includes('javascript:'));
  assert.ok(md.includes('Malicious'));
});

test('parseSseLines handles chunked streams, keepalive comments, errors, and done', () => {
  const chunk1 = ': keepalive\n\ndata: {"type":"sources","model":"gemma4:26b","auto_model":true,"sources":[]}\n\ndata: {"type":"to';
  const r1 = parseSseLines(chunk1);
  assert.equal(r1.events.length, 1);
  assert.equal(r1.events[0].type, 'sources');
  assert.equal(r1.events[0].auto_model, true);

  const chunk2 = `${r1.rest}ken","content":"Hello"}\n\ndata: [DONE]`;
  const r2 = parseSseLines(chunk2);
  assert.equal(r2.events.length, 1);
  assert.equal(r2.events[0].content, 'Hello');

  const flushed = flushSseBuffer(r2.rest);
  assert.equal(flushed.length, 1);
  assert.equal(flushed[0].type, 'done');
});

test('validateRagRequest enforces token, ELM key, and On-campus only guard', () => {
  assert.equal(
    validateRagRequest({ serverUrl: 'https://lab-wiki-rag.tagawa-lab.org', token: '' }).ok,
    false,
  );
  assert.equal(
    validateRagRequest({
      serverUrl: 'https://lab-wiki-rag.tagawa-lab.org',
      token: 'tok',
      provider: 'elm',
      model: 'gpt-4o',
      elmKey: '',
    }).ok,
    false,
  );
  // Cloud ELM blocked in on-campus-only mode
  assert.equal(
    validateRagRequest({
      serverUrl: 'https://lab-wiki-rag.tagawa-lab.org',
      token: 'tok',
      provider: 'elm',
      model: 'gpt-4o',
      elmKey: 'elm-123',
      onCampusOnly: true,
    }).ok,
    false,
  );
  // University-hosted ELM allowed in on-campus-only mode
  assert.equal(
    validateRagRequest({
      serverUrl: 'https://lab-wiki-rag.tagawa-lab.org',
      token: 'tok',
      provider: 'elm',
      model: 'Qwen/Qwen3.5-397B-A17B-FP8',
      elmKey: 'elm-123',
      onCampusOnly: true,
    }).ok,
    true,
  );
  // Local Ollama allowed in on-campus-only mode
  assert.equal(
    validateRagRequest({
      serverUrl: 'https://lab-wiki-rag.tagawa-lab.org',
      token: 'tok',
      provider: 'local',
      model: 'auto',
      onCampusOnly: true,
    }).ok,
    true,
  );
});

test('buildModelOptions formats local Auto, plain-English labels, and ELM residency rules', () => {
  const localOpts = buildModelOptions({
    provider: 'local',
    localModels: ['qwen2.5:7b', 'gemma4:26b-a4b-it-mtp-q4_K_M', 'phi4:latest'],
    defaultLocalModel: 'qwen2.5:7b',
    localAuto: true,
  });
  assert.equal(localOpts[0].value, AUTO_MODEL_VALUE);
  assert.ok(localOpts[1].label.includes('Faster — daily bench lookups'));
  assert.ok(localOpts[1].label.includes('Server default'));
  assert.ok(localOpts[2].label.includes('MoE'));
  assert.ok(localOpts[3].label.includes('STEM reasoning'));
  assert.equal(localOpts.at(-1).value, CUSTOM_MODEL_VALUE);

  assert.equal(localModelDisplayName('gemma4:26b-a4b-it-mtp-q4_K_M'), 'Gemma 4 26B');
  assert.equal(localModelDisplayName('qwen2.5:14b'), 'Qwen 2.5 14B');
  assert.equal(localModelDisplayName('phi4:latest'), 'Phi-4 14B');

  const elmOpts = buildModelOptions({
    provider: 'elm',
    elmModels: ['gpt-4o', 'Qwen/Qwen3.5-397B-A17B-FP8'],
    onCampusOnly: true,
  });
  assert.equal(elmOpts[0].value, 'Qwen/Qwen3.5-397B-A17B-FP8');
  assert.equal(elmOpts[0].disabled, false);
  assert.equal(elmOpts[1].value, 'gpt-4o');
  assert.equal(elmOpts[1].disabled, true);
  assert.equal(classifyElmModel('Qwen/Qwen3.5-397B-A17B-FP8').local, true);
});

test('normalizeTaggedGemmaModel maps untagged gemma4:12b/26b to installed quantized tag', () => {
  assert.equal(
    normalizeTaggedGemmaModel('gemma4:26b', ['qwen2.5:7b', 'gemma4:26b-a4b-it-mtp-q4_K_M'], true),
    'gemma4:26b-a4b-it-mtp-q4_K_M',
  );
  assert.equal(
    normalizeTaggedGemmaModel('gemma4:12b', ['qwen2.5:7b'], true),
    AUTO_MODEL_VALUE,
  );
  assert.equal(
    normalizeTaggedGemmaModel('gemma4:12b', ['qwen2.5:7b', 'gemma4:12b'], true),
    null,
  );
});

test('session history excludes incomplete/errored turns and message deletion removes pair', () => {
  const sess = createEmptySession(1000, 's1');
  sess.messages.push(
    { id: 'u1', role: 'user', content: 'Where is pLV-123?' },
    { id: 'a1', role: 'assistant', content: 'Box 2.', incomplete: false, error: '' },
    { id: 'u2', role: 'user', content: 'Broken question' },
    { id: 'a2', role: 'assistant', content: 'Partial', incomplete: true, error: 'Timeout' },
  );
  const hist = sessionToHistory(sess, 10);
  assert.equal(hist.length, 2);
  assert.equal(hist[0].content, 'Where is pLV-123?');
  assert.equal(hist[1].content, 'Box 2.');

  const { removedCount } = deleteMessageFromSession(sess, 'u1');
  assert.equal(removedCount, 2);
  assert.equal(sess.messages.length, 2);
  assert.equal(sess.title, 'Broken question');
});

test('config and session storage keep tokens session-only unless Remember is enabled', () => {
  const local = makeMemoryStorage();
  const session = makeMemoryStorage();

  saveConfig({
    serverUrl: 'https://lab-wiki-rag.tagawa-lab.org',
    token: 'secret-token',
    rememberToken: false,
    provider: 'elm',
    elmKey: 'elm-secret',
    rememberElmKey: false,
    onCampusOnly: true,
    model: 'Qwen/Qwen3.5-397B-A17B-FP8',
  }, local, session);

  assert.equal(local.getItem(TOKEN_KEY), null);
  assert.equal(session.getItem(TOKEN_KEY), 'secret-token');
  assert.equal(local.getItem(ELM_KEY_STORAGE), null);
  assert.equal(session.getItem(ELM_KEY_STORAGE), 'elm-secret');
  assert.ok(local.getItem(CFG_KEY));

  const loaded = loadConfig(local, session);
  assert.equal(loaded.token, 'secret-token');
  assert.equal(loaded.elmKey, 'elm-secret');
  assert.equal(loaded.onCampusOnly, true);
  assert.equal(loaded.topK, DEFAULT_TOP_K);

  // Round-trip sessions
  const s = createEmptySession(1000, 'chat-1');
  s.title = 'Plasmid query';
  s.messages.push({ id: 'm1', role: 'user', content: 'Plasmid query', t: 1000 });
  saveSessions({ activeId: s.id, sessions: [s] }, local);
  const reloaded = loadSessions(local);
  assert.equal(reloaded.activeId, 'chat-1');
  assert.equal(reloaded.sessions[0].title, 'Plasmid query');
});

test('validateHeaderSecret rejects non-ASCII characters (like middle dot U+00B7) and spaces', () => {
  const withDot = validateHeaderSecret('elm-abc\u00b7def', 'ELM API key');
  assert.equal(withDot.ok, false);
  assert.ok(withDot.error.includes('U+00B7'));

  const withSpace = validateHeaderSecret('elm-abc def', 'ELM API key');
  assert.equal(withSpace.ok, false);

  const valid = validateHeaderSecret('  elm-12345678-abcdef  ', 'ELM API key');
  assert.equal(valid.ok, true);
  assert.equal(valid.value, 'elm-12345678-abcdef');

  const reqWithBadElmKey = validateRagRequest({
    serverUrl: 'https://lab-wiki-rag.tagawa-lab.org',
    token: 'tok-ok',
    provider: 'elm',
    model: 'Qwen/Qwen3.5-397B-A17B-FP8',
    elmKey: 'copied text · with middle dot',
  });
  assert.equal(reqWithBadElmKey.ok, false);
});

test('normalizeTopK clamps values to backend range 1..20 and persists in config', () => {
  assert.equal(normalizeTopK(16), 16);
  assert.equal(normalizeTopK(0), 1);
  assert.equal(normalizeTopK(99), 20);
  assert.equal(normalizeTopK('bad'), DEFAULT_TOP_K);

  const local = makeMemoryStorage();
  const session = makeMemoryStorage();
  saveConfig({ serverUrl: 'https://lab-wiki-rag.tagawa-lab.org', token: 't', topK: 20 }, local, session);
  assert.equal(loadConfig(local, session).topK, 20);
});

test('normalizeInventoryBoxes validates 1..100 slots, formats Tank/Rack, and sanitizes URLs', () => {
  const boxes = normalizeInventoryBoxes([
    {
      item: 'C0083',
      rack: 'RZ4',
      level: 6,
      batch: '2025-07-01',
      url: 'https://www.wiki.ed.ac.uk/pages/viewpage.action?pageId=1',
      sheet: 'Inventory locations · Cell_List',
      restricted: false,
      slots: [42, 41, 42, 0, 101, 'bad'],
    },
    {
      item: 'C0108',
      rack: 'RZ4',
      level: 7,
      batch: '2025-12-15',
      url: 'javascript:alert(1)',
      restricted: true,
      slots: [81],
    },
    { item: 'EMPTY', rack: 'RZ1', level: 1, slots: [] },
  ]);
  assert.equal(boxes.length, 2);
  assert.equal(boxes[0].location, 'Tank RZ · Rack 4');
  assert.deepEqual(boxes[0].slots, [41, 42]);
  assert.equal(boxes[1].url, '');
  assert.equal(boxes[1].restricted, true);

  // Missing or invalid box.level normalizes cleanly to '' instead of undefined
  const noLevel = normalizeInventoryBoxes([{ item: 'C0200', rack: 'rz2', slots: [5] }]);
  assert.equal(noLevel[0].location, 'Tank RZ · Rack 2');
  assert.equal(noLevel[0].level, '');
});

test('onCampusOnly blocks non-allowlisted org/model ELM IDs and :cloud/-cloud Ollama tags', () => {
  // Explicit University-hosted org allowlist blocks external org/name models like openai/gpt-4o or anthropic/...
  assert.equal(classifyElmModel('Qwen/Qwen3.5-397B-A17B-FP8').local, true);
  assert.equal(classifyElmModel('mistralai/Mistral-Small-4-119B-2603').local, true);
  assert.equal(classifyElmModel('openai/gpt-4o').local, false);
  assert.equal(classifyElmModel('vendor/external-model').local, false);
  assert.equal(classifyElmModel('Qwen/Qwen3-cloud').local, false);

  assert.equal(
    validateRagRequest({
      serverUrl: 'https://lab-wiki-rag.tagawa-lab.org',
      token: 'tok',
      provider: 'elm',
      model: 'openai/gpt-4o',
      elmKey: 'elm-123',
      onCampusOnly: true,
    }).ok,
    false,
  );

  // Ollama :cloud and -cloud models are disabled in options and rejected in validateRagRequest under onCampusOnly
  const localOpts = buildModelOptions({
    provider: 'local',
    localModels: ['qwen2.5:7b', 'qwen3:32b-cloud', 'deepseek:cloud'],
    defaultLocalModel: 'qwen2.5:7b',
    onCampusOnly: true,
  });
  assert.equal(localOpts.find(o => o.value === 'qwen2.5:7b').disabled, false);
  assert.equal(localOpts.find(o => o.value === 'qwen3:32b-cloud').disabled, true);
  assert.equal(localOpts.find(o => o.value === 'deepseek:cloud').disabled, true);

  assert.equal(
    validateRagRequest({
      serverUrl: 'https://lab-wiki-rag.tagawa-lab.org',
      token: 'tok',
      provider: 'local',
      model: 'deepseek:cloud',
      onCampusOnly: true,
    }).ok,
    false,
  );
});

test('buildCitationMarkdown percent-encodes parentheses in wiki URLs', () => {
  const md = buildCitationMarkdown('Answer', [
    { title: 'Report (v2)', url: 'https://www.wiki.ed.ac.uk/display/TAG/Report+(v2)', section: 'Overview' },
  ]);
  assert.ok(md.includes('[Report (v2)](https://www.wiki.ed.ac.uk/display/TAG/Report+%28v2%29)'), md);
});

test('normalizeTaggedGemmaModel handles both gemma4:12b and gemma4:26b case-insensitively', () => {
  assert.equal(
    normalizeTaggedGemmaModel('Gemma4:26B', ['qwen2.5:7b', 'gemma4:26b-a4b-it-mtp-q4_K_M'], true),
    'gemma4:26b-a4b-it-mtp-q4_K_M',
  );
  assert.equal(
    normalizeTaggedGemmaModel('gemma4:26b', ['qwen2.5:7b'], true),
    AUTO_MODEL_VALUE,
  );
  assert.equal(
    normalizeTaggedGemmaModel('gemma4:26b', ['qwen2.5:7b'], false),
    '',
  );
});

test('ELM picks available default from live catalog, uses curated fallback only when catalog is empty, and lists local before paid', () => {
  assert.equal(DEFAULT_ELM_MODEL, 'Qwen/Qwen3.5-397B-A17B-FP8');

  // 1. Live catalog missing Qwen MUST NOT append unavailable Qwen/Qwen3.5-397B-A17B-FP8
  for (const build of [buildModelOptions, buildDesktopModelOptions]) {
    const onlyMistral = build({
      provider: 'elm',
      elmModels: ['mistralai/available'],
      classifyModel: classifyDesktopElm,
    }).filter(o => o.value !== CUSTOM_MODEL_VALUE);
    assert.deepEqual(onlyMistral.map(o => o.value), ['mistralai/available']);
    assert.equal(onlyMistral[0].isDefault, true);
    assert.equal(onlyMistral.some(o => o.value === DEFAULT_ELM_MODEL), false);

    // Mixed live catalog missing Qwen still prefers available campus model over paid and never injects Qwen
    const mixedNoQwen = build({
      provider: 'elm',
      elmModels: ['gpt-4o', 'mistralai/available'],
      classifyModel: classifyDesktopElm,
    }).filter(o => o.value !== CUSTOM_MODEL_VALUE);
    assert.deepEqual(mixedNoQwen.map(o => o.value), ['mistralai/available', 'gpt-4o']);
    assert.equal(mixedNoQwen[0].isDefault, true);
    assert.equal(mixedNoQwen[1].isDefault, false);

    // 2. Live catalog containing Qwen lists Qwen first and marks it as default ahead of other campus & paid models
    const withQwen = build({
      provider: 'elm',
      elmModels: ['gpt-4o', 'meta-llama/Llama-3.3-70B-Instruct', 'gpt-4o-mini', 'Qwen/Qwen3.5-397B-A17B-FP8'],
      classifyModel: classifyDesktopElm,
    }).filter(o => o.value !== CUSTOM_MODEL_VALUE);
    assert.deepEqual(
      withQwen.map(o => o.value),
      ['Qwen/Qwen3.5-397B-A17B-FP8', 'meta-llama/Llama-3.3-70B-Instruct', 'gpt-4o', 'gpt-4o-mini'],
    );
    assert.equal(withQwen[0].isDefault, true);

    // 3. Missing/empty live catalog falls back to curated list with Qwen default
    const curated = build({
      provider: 'elm',
      elmModels: [],
      classifyModel: classifyDesktopElm,
    }).filter(o => o.value !== CUSTOM_MODEL_VALUE);
    assert.equal(curated[0].value, DEFAULT_ELM_MODEL);
    assert.equal(curated[0].isDefault, true);
  }

  // 4. Local Ollama lists locally hosted models ahead of :cloud tags
  const localOpts = buildModelOptions({
    provider: 'local',
    localModels: ['deepseek:cloud', 'qwen2.5:7b', 'qwen3:32b-cloud', 'gemma4:12b'],
    defaultLocalModel: 'qwen2.5:7b',
  }).filter(o => o.value !== CUSTOM_MODEL_VALUE);
  assert.deepEqual(
    localOpts.map(o => o.value),
    ['qwen2.5:7b', 'gemma4:12b', 'deepseek:cloud', 'qwen3:32b-cloud'],
  );
});

test('desktop and mobile residency policies agree with backend default and adopt server-advertised on_campus_elm_orgs', () => {
  // Embedding-only Snowflake stays on-campus in js/elm.js for direct ELM embeddings,
  // while Snowflake chat models are NOT on-campus under default RAG server policy.
  assert.equal(classifyDesktopElm('Snowflake/snowflake-arctic-embed-l-v2.0').local, true);
  assert.equal(classifyDesktopElm('Snowflake/example-chat').local, false);
  assert.equal(classifyElmModel('Snowflake/example-chat').local, false);
  assert.equal(classifyDesktopElm('Qwen/Qwen3.5-397B-A17B-FP8').local, true);
  assert.equal(classifyElmModel('Qwen/Qwen3.5-397B-A17B-FP8').local, true);

  // Default chat org allowlist matches backend ON_CAMPUS_ELM_ORG_PREFIXES default
  assert.deepEqual(
    [...DESKTOP_CAMPUS_ELM_ORGS].sort(),
    ['deepseek-ai', 'google', 'meta-llama', 'microsoft', 'mistralai', 'qwen', 'utter-project'],
  );

  // Under default policy, both clients block Snowflake/example-chat and allow Qwen with onCampusOnly=true
  for (const validate of [validateRagRequest, validateDesktopRagRequest]) {
    assert.equal(
      validate({
        serverUrl: 'https://lab-wiki-rag.tagawa-lab.org',
        token: 'tok',
        provider: 'elm',
        model: 'Snowflake/example-chat',
        elmKey: 'elm-123',
        onCampusOnly: true,
        classifyModel: classifyDesktopElm,
      }).ok,
      false,
    );
    assert.equal(
      validate({
        serverUrl: 'https://lab-wiki-rag.tagawa-lab.org',
        token: 'tok',
        provider: 'elm',
        model: 'Qwen/Qwen3.5-397B-A17B-FP8',
        elmKey: 'elm-123',
        onCampusOnly: true,
        classifyModel: classifyDesktopElm,
      }).ok,
      true,
    );
  }

  // When server advertises a narrower policy (e.g. ['mistralai']), UI disables/blocks Qwen and allows mistralai
  for (const [build, validate] of [
    [buildModelOptions, validateRagRequest],
    [buildDesktopModelOptions, validateDesktopRagRequest],
  ]) {
    const restricted = build({
      provider: 'elm',
      elmModels: ['Qwen/Qwen3.5-397B-A17B-FP8', 'mistralai/available'],
      onCampusOnly: true,
      classifyModel: classifyDesktopElm,
      onCampusElmOrgs: ['mistralai'],
    }).filter(o => o.value !== CUSTOM_MODEL_VALUE);
    assert.equal(restricted[0].value, 'mistralai/available');
    assert.equal(restricted[0].disabled, false);
    assert.equal(restricted[0].isDefault, true);
    assert.equal(restricted[1].value, 'Qwen/Qwen3.5-397B-A17B-FP8');
    assert.equal(restricted[1].disabled, true);

    assert.equal(
      validate({
        serverUrl: 'https://lab-wiki-rag.tagawa-lab.org',
        token: 'tok',
        provider: 'elm',
        model: 'Qwen/Qwen3.5-397B-A17B-FP8',
        elmKey: 'elm-123',
        onCampusOnly: true,
        classifyModel: classifyDesktopElm,
        onCampusElmOrgs: ['mistralai'],
      }).ok,
      false,
    );
    assert.equal(
      validate({
        serverUrl: 'https://lab-wiki-rag.tagawa-lab.org',
        token: 'tok',
        provider: 'elm',
        model: 'Snowflake/example-chat',
        elmKey: 'elm-123',
        onCampusOnly: true,
        classifyModel: classifyDesktopElm,
        onCampusElmOrgs: ['qwen', 'snowflake'],
      }).ok,
      true,
    );
  }
});

test('mobile chat header pill and picker row agree under advertised server residency policy', () => {
  const models = ['Qwen/Qwen3.5-397B-A17B-FP8', 'mistralai/available'];

  // Server advertises only mistralai -> Qwen must show cloud in BOTH header pill and picker row
  const restrictedOpts = buildModelOptions({
    provider: 'elm',
    elmModels: models,
    onCampusOnly: false,
    onCampusElmOrgs: ['mistralai'],
  });
  const qwenRestricted = restrictedOpts.find(o => o.value === 'Qwen/Qwen3.5-397B-A17B-FP8');
  const qwenPillRestricted = formatModelPillLabel({
    provider: 'elm',
    model: 'Qwen/Qwen3.5-397B-A17B-FP8',
    onCampusElmOrgs: ['mistralai'],
  });
  assert.equal(qwenRestricted.residency, 'cloud');
  assert.ok(qwenRestricted.subtitle.startsWith('☁ External cloud'));
  assert.ok(qwenPillRestricted.startsWith('☁ '), qwenPillRestricted);

  // Server includes qwen -> Qwen must show university-hosted in BOTH header pill and picker row
  const allowedOpts = buildModelOptions({
    provider: 'elm',
    elmModels: models,
    onCampusOnly: false,
    onCampusElmOrgs: ['mistralai', 'qwen'],
  });
  const qwenAllowed = allowedOpts.find(o => o.value === 'Qwen/Qwen3.5-397B-A17B-FP8');
  const qwenPillAllowed = formatModelPillLabel({
    provider: 'elm',
    model: 'Qwen/Qwen3.5-397B-A17B-FP8',
    onCampusElmOrgs: ['mistralai', 'qwen'],
  });
  assert.equal(qwenAllowed.residency, 'campus');
  assert.ok(qwenAllowed.subtitle.startsWith('🏛 University-hosted'));
  assert.ok(qwenPillAllowed.startsWith('🏛 '), qwenPillAllowed);
});

test('preparePatFields exposes PAT status, replace hints, and Clear PAT action', async () => {
  const prevLocation = globalThis.location;
  const prevDocument = globalThis.document;
  try {
    globalThis.location = new URL('https://actinomycetes.github.io/thistle-notebook/mobile/?wiki-owner=1');
    const makeEl = tag => {
      const el = {
        tagName: tag.toUpperCase(),
        style: {},
        dataset: {},
        hidden: false,
        disabled: false,
        value: '',
        textContent: '',
        placeholder: '',
        children: [],
        beforeNodes: [],
        listeners: new Map(),
        append(...nodes) { this.children.push(...nodes); },
        before(...nodes) { this.beforeNodes.push(...nodes); },
        closest() { return { style: {} }; },
        addEventListener(ev, fn) { this.listeners.set(ev, fn); },
      };
      return el;
    };
    globalThis.document = { createElement: makeEl };
    const { preparePatFields } = await import(`../mobile/js/wiki-pat-pilot.js?test=${Date.now()}`);
    const label = makeEl('label');
    const input = makeEl('input');
    input.labels = [label];
    const remember = makeEl('input');
    const provider = makeEl('select');
    const submit = makeEl('button');
    let cleared = 0;

    const ui = preparePatFields(input, remember, provider, submit, { onClear: () => { cleared += 1; } });
    assert.equal(ui.statusRow.dataset.patStatus, 'inactive');
    assert.equal(ui.clearBtn.hidden, true);
    assert.equal(submit.textContent, 'Verify wiki PAT');

    ui.update(true);
    assert.equal(ui.statusRow.dataset.patStatus, 'active');
    assert.equal(ui.clearBtn.hidden, false);
    assert.match(input.placeholder, /replace/i);
    assert.equal(submit.textContent, 'Save / Replace wiki PAT');

    input.value = 'typed-secret';
    ui.clearBtn.listeners.get('click')();
    assert.equal(input.value, '');
    assert.equal(cleared, 1);
  } finally {
    globalThis.location = prevLocation;
    globalThis.document = prevDocument;
  }
});

test('Clear PAT takes precedence over both succeeding and failing in-flight PAT replacements', async () => {
  const { execFileSync } = await import('node:child_process');
  const script = `
    import assert from 'node:assert/strict';
    const ownerUrl = new URL('https://actinomycetes.github.io/thistle-notebook/?wiki-owner=1');
    globalThis.location = ownerUrl;
    globalThis.window = { location: ownerUrl };
    const mem = () => { const m = new Map(); return { getItem: k => m.get(k) ?? null, setItem: (k, v) => m.set(k, String(v)), removeItem: k => m.delete(k) }; };
    globalThis.localStorage = mem();
    globalThis.sessionStorage = mem();
    const makeEl = (tag, id = '') => ({
      tagName: tag.toUpperCase(), id, style: {}, dataset: {}, hidden: false, disabled: false, readOnly: false,
      checked: false, value: '', textContent: '', placeholder: '', children: [], beforeNodes: [], labels: [],
      listeners: new Map(), classList: { toggle() {}, add() {}, remove() {}, contains() { return false; } },
      append(...n) { this.children.push(...n); }, appendChild(n) { this.children.push(n); return n; },
      replaceChildren(...n) { this.children = n; }, before(...n) { this.beforeNodes.push(...n); },
      closest() { return { style: {} }; }, querySelector() { return null; }, focus() {}, scrollTo() {},
      setAttribute() {}, removeAttribute() {}, contains() { return false; },
      addEventListener(ev, fn) { if (!this.listeners.has(ev)) this.listeners.set(ev, []); this.listeners.get(ev).push(fn); },
      click() { return Promise.all((this.listeners.get('click') || []).map(fn => fn({ preventDefault() {}, target: this }))); },
    });
    const els = {};
    for (const id of [
      'wikiRagDrawer', 'btnWikiRag', 'wikiRagStatus', 'wikiRagPrivacy', 'wikiRagPatAlert',
      'wikiRagSyncAlert', 'wikiRagSettings', 'wikiRagMessages', 'wikiRagInput', 'wikiRagSubmit',
      'wikiRagStop', 'wikiRagClear', 'wikiRagClose', 'wikiRagSettingsToggle', 'wikiRagSelectionBtn',
      'ragCfgUrl', 'ragCfgToken', 'ragCfgRemember', 'ragCfgProvider', 'ragCfgModelSelect',
      'ragCfgModel', 'wikiRagQuickModel', 'wikiRagAutoHint', 'wikiRagSessionSelect',
      'wikiRagNewChat', 'wikiRagDeleteChat', 'ragCfgElmNote', 'ragCfgSave',
    ]) els['#' + id] = makeEl('div', id);
    const tokenLabel = makeEl('label');
    els['#ragCfgToken'].labels = [tokenLabel];
    globalThis.document = { createElement: makeEl, addEventListener() {}, activeElement: null };

    let expectedPat = 'pat-initial';
    let gate = null;
    const armGate = pat => {
      let arrivedResolve, release;
      const arrived = new Promise(r => { arrivedResolve = r; });
      const released = new Promise(r => { release = r; });
      gate = { pat, arrivedResolve, released };
      return { arrived, release };
    };
    globalThis.fetch = async (url, init = {}) => {
      const auth = init.headers?.Authorization || '';
      if (url.endsWith('/api/owner/access')) return { ok: true, status: 200, json: async () => ({ mode: 'wiki-owner-pat' }) };
      if (url.endsWith('/api/owner/health')) {
        if (gate && auth === 'Bearer ' + gate.pat) {
          const g = gate; gate = null; g.arrivedResolve(); await g.released;
        }
        if (auth !== 'Bearer ' + expectedPat) return { ok: false, status: 401, json: async () => ({ detail: 'Invalid PAT' }) };
        return { ok: true, status: 200, json: async () => ({ status: 'ok', default_local_model: 'qwen2.5:7b' }) };
      }
      if (url.endsWith('/api/owner/models')) return { ok: true, status: 200, json: async () => ({ default_local_model: 'qwen2.5:7b', local_models: ['qwen2.5:7b'] }) };
      throw new Error('Unexpected fetch: ' + url);
    };

    const { classify } = await import('./js/elm.js');
    const { createWikiRag } = await import('./js/rag.js');
    createWikiRag({
      $: s => els[s] || null,
      h: (tag, props = {}, ...kids) => Object.assign(makeEl(tag), props, { textContent: kids.join('') }),
      toast: () => {}, renderMarkdown: s => s, labAddMenu: () => makeEl('div'),
      hasActiveEditor: () => false, insertIntoActiveEditor: () => {}, notebookId: () => 'nb-1',
      onCampusOnly: () => false, elmApiKey: () => '', elmKeyHint: () => '', elmChatModels: () => [], classifyModel: classify,
    });
    const statusRow = tokenLabel.beforeNodes.find(n => n.className === 'pat-status-row');
    const clearBtn = statusRow.children.find(n => n.className === 'pat-clear-btn');
    assert.equal(statusRow.dataset.patStatus, 'inactive');
    assert.equal(els['#wikiRagInput'].disabled, true);

    // 1. Initial verify
    els['#ragCfgToken'].value = 'pat-initial';
    await els['#ragCfgSave'].click();
    assert.equal(statusRow.dataset.patStatus, 'active');
    assert.equal(els['#wikiRagInput'].disabled, false);

    // 2. Non-cleared failed replacement keeps active PAT
    els['#ragCfgToken'].value = 'pat-bad';
    await els['#ragCfgSave'].click();
    assert.equal(statusRow.dataset.patStatus, 'active');
    assert.equal(els['#wikiRagInput'].disabled, false);

    // 3. Clear PAT during in-flight replacement that later FAILS keeps inactive & locked
    const failGate = armGate('pat-slow-bad');
    els['#ragCfgToken'].value = 'pat-slow-bad';
    const failPending = els['#ragCfgSave'].click();
    await failGate.arrived;
    await clearBtn.click();
    assert.equal(statusRow.dataset.patStatus, 'inactive');
    assert.equal(clearBtn.hidden, true);
    assert.equal(els['#wikiRagInput'].disabled, true);
    failGate.release();
    await failPending;
    assert.equal(statusRow.dataset.patStatus, 'inactive');
    assert.equal(clearBtn.hidden, true);
    assert.equal(els['#wikiRagInput'].disabled, true);

    // 4. Clear PAT during in-flight replacement that later SUCCEEDS keeps inactive & locked
    els['#ragCfgToken'].value = 'pat-initial';
    await els['#ragCfgSave'].click();
    assert.equal(statusRow.dataset.patStatus, 'active');
    expectedPat = 'pat-slow-ok';
    const okGate = armGate('pat-slow-ok');
    els['#ragCfgToken'].value = 'pat-slow-ok';
    const okPending = els['#ragCfgSave'].click();
    await okGate.arrived;
    await clearBtn.click();
    assert.equal(statusRow.dataset.patStatus, 'inactive');
    assert.equal(clearBtn.hidden, true);
    assert.equal(els['#wikiRagInput'].disabled, true);
    okGate.release();
    await okPending;
    assert.equal(statusRow.dataset.patStatus, 'inactive');
    assert.equal(clearBtn.hidden, true);
    assert.equal(els['#wikiRagInput'].disabled, true);
    process.exit(0);
  `;
  execFileSync(process.execPath, ['--input-type=module', '-e', script], {
    cwd: new URL('..', import.meta.url),
    stdio: 'pipe',
  });
});

test('remembered hosted PAT & ELM key storage mirrors to IndexedDB, restores on localStorage eviction, and clears cleanly', async () => {
  const prevLocation = globalThis.location;
  const prevDocument = globalThis.document;
  try {
    globalThis.location = new URL('https://actinomycetes.github.io/thistle-notebook/mobile/');
    const mod = await import(`../mobile/js/wiki-pat-pilot.js?persist=${Date.now()}`);
    assert.equal(mod.WIKI_PAT_PERSISTABLE, true);
    assert.equal(mod.WIKI_MEMBER_PAT, true);

    const localMap = new Map();
    const local = {
      getItem: k => (localMap.has(k) ? localMap.get(k) : null),
      setItem: (k, v) => localMap.set(k, String(v)),
      removeItem: k => localMap.delete(k),
    };
    const idbMap = new Map();
    const fakeIdb = {
      open() {
        const req = {};
        const db = {
          objectStoreNames: { contains: () => true },
          createObjectStore() {},
          transaction() {
            const tx = {};
            return {
              objectStore() {
                return {
                  put(val, k) { idbMap.set(k, val); queueMicrotask(() => tx.oncomplete?.()); },
                  delete(k) { idbMap.delete(k); queueMicrotask(() => tx.oncomplete?.()); },
                  get(k) {
                    const getReq = { result: idbMap.get(k) };
                    queueMicrotask(() => {
                      getReq.onsuccess?.();
                      queueMicrotask(() => tx.oncomplete?.());
                    });
                    return getReq;
                  },
                };
              },
              set oncomplete(fn) { tx.oncomplete = fn; },
              set onerror(fn) { tx.onerror = fn; },
              set onabort(fn) { tx.onabort = fn; },
            };
          },
          close() {},
        };
        queueMicrotask(() => { req.result = db; req.onsuccess?.(); });
        return req;
      },
    };

    // 1. Default unchecked: nothing stored
    await mod.saveRememberedPatState({
      token: 'pat-secret',
      elmKey: 'elm-secret',
      rememberToken: false,
      rememberElmKey: false,
      provider: 'elm',
      model: 'Qwen/Qwen3.5-397B-A17B-FP8',
    }, local, fakeIdb);
    assert.equal(localMap.size, 0);
    assert.equal(idbMap.size, 0);

    // 2. Opt-in remember BOTH PAT and ELM key persists to both localStorage and IndexedDB with account binding
    await mod.saveRememberedPatState({
      token: 'pat-secret',
      elmKey: 'elm-secret',
      account: 'fixture-account-1',
      rememberToken: true,
      rememberElmKey: true,
      provider: 'elm',
      model: 'Qwen/Qwen3.5-397B-A17B-FP8',
      topK: 12,
    }, local, fakeIdb);
    const synced = mod.loadRememberedPatStateSync(local);
    const prefs = mod.loadPatPrefsSync(local);
    assert.equal(synced.token, 'pat-secret');
    assert.equal(synced.elmKey, 'elm-secret');
    assert.equal(synced.account, 'fixture-account-1');
    assert.equal(prefs.provider, 'elm');
    assert.equal(prefs.model, 'Qwen/Qwen3.5-397B-A17B-FP8');
    assert.equal(prefs.topK, 12);
    assert.equal(idbMap.size, 1);

    // 2b. Preference-only writes update prefs without touching credentials, and do nothing after Clear
    mod.savePatPrefs({ provider: 'local', model: 'qwen2.5:7b', topK: 8 }, local);
    assert.equal(mod.loadPatPrefsSync(local)?.model, 'qwen2.5:7b');
    assert.equal(mod.loadRememberedPatStateSync(local)?.token, 'pat-secret');

    // 2c. Optimistic concurrency guard rejects writes carrying a stale credential version
    const v1 = synced.version;
    assert.ok(v1);
    const v2Res = await mod.saveRememberedPatState({
      token: 'pat-rotated',
      elmKey: '',
      account: 'fixture-account-1',
      rememberToken: true,
      rememberElmKey: false,
      provider: 'local',
      model: 'qwen2.5:7b',
      topK: 12,
    }, local, fakeIdb, undefined, undefined, { expectedVersion: v1 });
    assert.equal(v2Res.ok, true);
    assert.notEqual(v2Res.record.version, v1);
    const staleRes = await mod.saveRememberedPatState({
      token: 'pat-secret',
      elmKey: 'elm-secret',
      account: 'fixture-account-1',
      rememberToken: true,
      rememberElmKey: true,
      provider: 'elm',
      model: 'Qwen/Qwen3.5-397B-A17B-FP8',
      topK: 12,
    }, local, fakeIdb, undefined, undefined, { expectedVersion: v1 });
    assert.equal(staleRes.ok, false);
    assert.equal(staleRes.stale, true);
    assert.equal(mod.loadRememberedPatStateSync(local)?.token, 'pat-rotated');
    assert.equal(mod.loadRememberedPatStateSync(local)?.rememberElmKey, false);

    const rejectedOldPat = { match: record => record.token === 'pat-secret' };
    await mod.clearRememberedPatState(local, fakeIdb, undefined, undefined, rejectedOldPat);
    assert.equal(mod.loadRememberedPatStateSync(local)?.token, 'pat-rotated');

    // 3. Simulate Safari evicting localStorage: async loader restores from IndexedDB and rehydrates localStorage
    localMap.clear();
    await mod.clearRememberedPatState(local, fakeIdb, undefined, undefined, rejectedOldPat);
    assert.equal(mod.loadRememberedPatStateSync(local), null);
    const restored = await mod.loadRememberedPatStateAsync(local, fakeIdb);
    assert.equal(restored.token, 'pat-rotated');
    assert.equal(restored.elmKey, '');
    assert.equal(restored.account, 'fixture-account-1');
    assert.equal(mod.loadRememberedPatStateSync(local)?.token, 'pat-rotated');

    // 4. Clear wipes localStorage (credentials + prefs) and IndexedDB; subsequent pref writes cannot resurrect secrets
    await mod.clearRememberedPatState(local, fakeIdb);
    assert.equal(localMap.size, 0);
    assert.equal(idbMap.size, 0);
    assert.equal(mod.savePatPrefs({ provider: 'local', model: 'qwen2.5:14b', topK: 8 }, local), null);
    assert.equal(localMap.size, 0);
    assert.equal(await mod.loadRememberedPatStateAsync(local, fakeIdb), null);
  } finally {
    globalThis.location = prevLocation;
    globalThis.document = prevDocument;
  }
});
