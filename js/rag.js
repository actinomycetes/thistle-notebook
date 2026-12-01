// Lab Wiki RAG Assistant drawer for Thistle Notebook.
// Connects to a lab-hosted RAG server (e.g. FastAPI + Ollama / ELM proxy) over SSE,
// renders cited Markdown safely via js/md.js, respects notebook privacy (On-campus only),
// and inserts answers through the signed ELN workflow or active Lab note rich editor.

export const DEFAULT_RAG_URL = 'https://lab-wiki-rag.tagawa-lab.org';
const CFG_KEY = 'tn.wikiRag';
const TOKEN_KEY = 'tn.wikiRagToken';

export function normalizeServerUrl(raw) {
  const s = String(raw || '').trim().replace(/\/+$/, '');
  if (!s) return { ok: false, url: '', error: 'Enter a RAG server URL.' };
  let parsed;
  try { parsed = new URL(s); }
  catch { return { ok: false, url: '', error: 'Invalid RAG server URL.' }; }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    return { ok: false, url: '', error: 'RAG server URL must start with https:// or http://.' };
  }
  return { ok: true, url: s, error: '' };
}

export function sanitizeSourceUrl(raw) {
  const s = String(raw || '').trim();
  if (!s) return '';
  try {
    const u = new URL(s);
    if (u.protocol === 'http:' || u.protocol === 'https:') return u.href;
  } catch { /* ignore invalid URLs */ }
  return '';
}

export function parseSseLines(buffer) {
  const lines = String(buffer || '').split(/\r?\n/);
  const rest = lines.pop() ?? '';
  const events = [];
  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line.startsWith('data:')) continue;
    const payload = line.slice(5).trim();
    if (!payload) continue;
    if (payload === '[DONE]') { events.push({ type: 'done' }); continue; }
    try { events.push(JSON.parse(payload)); }
    catch { events.push({ type: 'parse_error', raw: payload }); }
  }
  return { events, rest };
}

export function flushSseBuffer(buffer) {
  if (!String(buffer || '').trim()) return [];
  return parseSseLines(`${buffer}\n`).events;
}

function escapeMdLinkText(text) {
  return String(text || 'Wiki Page').replace(/[\[\]\\]/g, '\\$&').replace(/\r?\n/g, ' ');
}

export function buildCitationMarkdown(answer, sources = []) {
  const body = String(answer || '').trim();
  const seen = new Set();
  const refs = [];
  for (const src of Array.isArray(sources) ? sources : []) {
    const title = String(src?.title || 'Wiki Page').trim() || 'Wiki Page';
    const section = String(src?.section || '').trim();
    const url = sanitizeSourceUrl(src?.url);
    const key = `${title}|${section}|${url}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const label = section && section.toLowerCase() !== 'overview' ? `${title} (${section})` : title;
    refs.push(url ? `[${escapeMdLinkText(label)}](${url})` : escapeMdLinkText(label));
  }
  if (!refs.length) return body;
  const citeLine = `> **Lab Wiki sources:** ${refs.join(' · ')}`;
  return body ? `${body}\n\n${citeLine}` : citeLine;
}

export function validateRagRequest({ serverUrl, token, provider = 'local', model = '', elmKey = '', onCampusOnly = false, classifyModel = null }) {
  const norm = normalizeServerUrl(serverUrl);
  if (!norm.ok) return { ok: false, reason: norm.error };
  const tok = String(token || '').trim();
  if (!tok) return { ok: false, reason: 'Enter the Lab access token in Wiki AI ⚙ Settings first.' };
  const prov = provider === 'elm' ? 'elm' : 'local';
  const mod = String(model || '').trim();
  if (prov === 'elm') {
    if (!String(elmKey || '').trim()) {
      return { ok: false, reason: 'No ELM API key is set for the current user. Add one in ⚙ Settings → Users, or switch to Local LLM (Ollama).' };
    }
    if (onCampusOnly) {
      const isLocalModel = mod && typeof classifyModel === 'function' ? !!classifyModel(mod)?.local : false;
      if (!isLocalModel) {
        return {
          ok: false,
          reason: 'This notebook is set to 🏛 On-campus only. Use Local LLM (Ollama), or specify a University-hosted ELM model (org/name, e.g. Qwen/Qwen3.5-397B-A17B-FP8) in Wiki AI ⚙ Settings.',
        };
      }
    }
  }
  return { ok: true, url: norm.url, token: tok, provider: prov, model: mod || null };
}

function loadConfig() {
  const defaults = { serverUrl: DEFAULT_RAG_URL, provider: 'local', model: '', rememberToken: false };
  let cfg = { ...defaults };
  try {
    const saved = JSON.parse(localStorage.getItem(CFG_KEY) || '{}');
    if (saved && typeof saved === 'object') cfg = { ...defaults, ...saved };
  } catch { /* ignore */ }
  let token = '';
  try { token = sessionStorage.getItem(TOKEN_KEY) || ''; } catch { /* ignore */ }
  if (!token) {
    try {
      const persisted = localStorage.getItem(TOKEN_KEY) || '';
      if (persisted) { token = persisted; cfg.rememberToken = true; }
    } catch { /* ignore */ }
  }
  return { ...cfg, token };
}

function saveConfig(cfg) {
  const { token, ...rest } = cfg;
  try { localStorage.setItem(CFG_KEY, JSON.stringify(rest)); } catch { /* ignore */ }
  try {
    if (token) sessionStorage.setItem(TOKEN_KEY, token);
    else sessionStorage.removeItem(TOKEN_KEY);
  } catch { /* ignore */ }
  try {
    if (cfg.rememberToken && token) localStorage.setItem(TOKEN_KEY, token);
    else localStorage.removeItem(TOKEN_KEY);
  } catch { /* ignore */ }
}

function readPageSelection(drawerEl) {
  const active = document.activeElement;
  if (active && (!drawerEl || !drawerEl.contains(active)) && (active.tagName === 'TEXTAREA' || active.tagName === 'INPUT')) {
    const start = active.selectionStart ?? 0;
    const end = active.selectionEnd ?? 0;
    if (end > start) return String(active.value || '').slice(start, end).trim();
  }
  const sel = window.getSelection?.();
  if (sel && sel.rangeCount > 0) {
    const node = sel.anchorNode;
    if (!drawerEl || !node || !drawerEl.contains(node)) {
      const txt = sel.toString().trim();
      if (txt) return txt;
    }
  }
  return '';
}

export const CUSTOM_MODEL_VALUE = '__custom__';

const LOCAL_MODEL_DESCRIPTIONS = {
  'qwen2.5:7b': 'Faster — daily bench lookups',
  'qwen2.5:14b': 'Higher accuracy — complex tables & synthesis',
  'qwen2.5:3b': 'Ultra-fast — quick checks',
};

export const CURATED_ELM_MODELS = [
  'Qwen/Qwen3.5-397B-A17B-FP8',
  'meta-llama/Llama-3.3-70B-Instruct',
  'gpt-4o',
  'gpt-4o-mini',
];

export function formatLocalModelLabel(modelId, defaultLocalModel = '') {
  const id = String(modelId || '').trim();
  const baseKey = id.toLowerCase().replace(/:latest$/, '');
  const desc = LOCAL_MODEL_DESCRIPTIONS[id.toLowerCase()] || LOCAL_MODEL_DESCRIPTIONS[baseKey] || 'Local Ollama';
  const isDefault = !!defaultLocalModel && id === defaultLocalModel;
  return isDefault ? `${id} (${desc} · Server default)` : `${id} (${desc})`;
}

export function formatElmModelLabel(modelId, defaultElmModel = '', classifyModel = null) {
  const id = String(modelId || '').trim();
  const isLocal = typeof classifyModel === 'function' ? !!classifyModel(id)?.local : id.includes('/');
  const residency = isLocal
    ? 'University-hosted — allowed on-campus only'
    : 'External cloud — blocked in on-campus mode';
  const isDefault = !!defaultElmModel && id === defaultElmModel;
  return isDefault ? `${id} (${residency} · Server default)` : `${id} (${residency})`;
}

export function buildModelOptions({
  provider = 'local',
  localModels = [],
  elmModels = [],
  defaultLocalModel = 'qwen2.5:7b',
  defaultElmModel = 'gpt-4o',
  onCampusOnly = false,
  classifyModel = null,
} = {}) {
  const options = [];
  const seen = new Set();

  if (provider === 'elm') {
    const raw = [...(Array.isArray(elmModels) && elmModels.length ? elmModels : CURATED_ELM_MODELS)];
    if (defaultElmModel && !raw.includes(defaultElmModel)) raw.push(defaultElmModel);
    const isLocalFn = id => (typeof classifyModel === 'function' ? !!classifyModel(id)?.local : id.includes('/'));
    const sorted = raw
      .map(id => String(id || '').trim())
      .filter(id => id && !seen.has(id) && seen.add(id))
      .sort((a, b) => Number(isLocalFn(b)) - Number(isLocalFn(a)));
    for (const id of sorted) {
      const local = isLocalFn(id);
      options.push({
        value: id,
        label: formatElmModelLabel(id, defaultElmModel, classifyModel),
        disabled: !!onCampusOnly && !local,
      });
    }
  } else {
    const raw = [...(Array.isArray(localModels) ? localModels : [])];
    if (defaultLocalModel && !raw.includes(defaultLocalModel)) raw.unshift(defaultLocalModel);
    for (const id of raw.map(x => String(x || '').trim())) {
      if (!id || seen.has(id)) continue;
      seen.add(id);
      options.push({
        value: id,
        label: formatLocalModelLabel(id, defaultLocalModel),
        disabled: false,
      });
    }
  }

  options.push({ value: CUSTOM_MODEL_VALUE, label: 'Custom model ID…', disabled: false });
  return options;
}

export function createWikiRag(ctx) {
  const { $, h, toast, renderMarkdown, labAddMenu, hasActiveEditor, insertIntoActiveEditor, onCampusOnly, elmApiKey, elmKeyHint, elmChatModels, classifyModel } = ctx;

  const drawer = $('#wikiRagDrawer');
  const triggerBtn = $('#btnWikiRag');
  const statusEl = $('#wikiRagStatus');
  const privacyEl = $('#wikiRagPrivacy');
  const settingsPanel = $('#wikiRagSettings');
  const messagesEl = $('#wikiRagMessages');
  const inputEl = $('#wikiRagInput');
  const submitBtn = $('#wikiRagSubmit');
  const stopBtn = $('#wikiRagStop');
  const clearBtn = $('#wikiRagClear');
  const closeBtn = $('#wikiRagClose');
  const settingsToggleBtn = $('#wikiRagSettingsToggle');
  const selectionBtn = $('#wikiRagSelectionBtn');

  const cfgUrl = $('#ragCfgUrl');
  const cfgToken = $('#ragCfgToken');
  const cfgRemember = $('#ragCfgRemember');
  const cfgProvider = $('#ragCfgProvider');
  const cfgModelSelect = $('#ragCfgModelSelect');
  const cfgModel = $('#ragCfgModel');
  const quickModelSelect = $('#wikiRagQuickModel');
  const cfgElmNote = $('#ragCfgElmNote');
  const cfgSaveBtn = $('#ragCfgSave');

  if (!drawer) {
    return { open() {}, close() {}, toggle() {}, isOpen: () => false, refreshPrivacy() {}, checkHealth: async () => false };
  }

  let cfg = loadConfig();
  let serverModels = {
    defaultLocal: 'qwen2.5:7b',
    defaultElm: 'gpt-4o',
    localModels: ['qwen2.5:7b', 'qwen2.5:14b'],
  };
  let history = [];
  let abortCtrl = null;
  let busy = false;

  function renderEmptyState() {
    messagesEl.replaceChildren(
      h('div', { class: 'wiki-rag-empty' },
        h('strong', {}, 'Lab Wiki Assistant'),
        h('br'),
        'Ask about plasmids, cell line storage locations, strains, or lab protocols.',
        h('br'),
        'Insert cited answers via ',
        h('strong', {}, '📓 Add to lab note ▾'),
        ' or directly at the cursor in an open section editor.',
      ),
    );
  }

  function currentElmModels() {
    const live = elmChatModels?.();
    return Array.isArray(live) ? live : [];
  }

  function populateSelectEl(selectEl, options, desiredModel, provider) {
    if (!selectEl) return { isCustom: false, selected: '' };
    selectEl.replaceChildren(
      ...options.map(opt => h('option', { value: opt.value, disabled: !!opt.disabled }, opt.label)),
    );
    const trimmed = String(desiredModel || '').trim();
    const concrete = options.filter(o => o.value !== CUSTOM_MODEL_VALUE);
    if (!trimmed) {
      const def = provider === 'elm' ? serverModels.defaultElm : serverModels.defaultLocal;
      const pick = concrete.find(o => o.value === def && !o.disabled)
        || concrete.find(o => !o.disabled)
        || concrete[0];
      if (pick) selectEl.value = pick.value;
      return { isCustom: false, selected: selectEl.value };
    }
    const match = concrete.find(o => o.value === trimmed);
    if (match) {
      selectEl.value = match.value;
      return { isCustom: false, selected: match.value };
    }
    selectEl.value = CUSTOM_MODEL_VALUE;
    return { isCustom: true, selected: trimmed };
  }

  function renderSettingsModelSelect(providerOverride = null, modelOverride = null) {
    const prov = providerOverride || (cfgProvider.value === 'elm' ? 'elm' : 'local');
    const desired = modelOverride !== null ? modelOverride : cfg.model;
    const opts = buildModelOptions({
      provider: prov,
      localModels: serverModels.localModels,
      elmModels: currentElmModels(),
      defaultLocalModel: serverModels.defaultLocal,
      defaultElmModel: serverModels.defaultElm,
      onCampusOnly: !!onCampusOnly?.(),
      classifyModel,
    });
    const res = populateSelectEl(cfgModelSelect, opts, desired, prov);
    cfgModel.hidden = !res.isCustom;
    if (res.isCustom) cfgModel.value = desired || '';
    else cfgModel.value = '';
  }

  function renderQuickModelSelect() {
    if (!quickModelSelect) return;
    const prov = cfg.provider === 'elm' ? 'elm' : 'local';
    const opts = buildModelOptions({
      provider: prov,
      localModels: serverModels.localModels,
      elmModels: currentElmModels(),
      defaultLocalModel: serverModels.defaultLocal,
      defaultElmModel: serverModels.defaultElm,
      onCampusOnly: !!onCampusOnly?.(),
      classifyModel,
    });
    const res = populateSelectEl(quickModelSelect, opts, cfg.model, prov);
    if (res.isCustom && cfg.model) {
      const customOpt = quickModelSelect.querySelector(`option[value="${CUSTOM_MODEL_VALUE}"]`);
      if (customOpt) customOpt.textContent = `Custom: ${cfg.model}`;
    }
  }

  function syncAllModelSelects() {
    renderSettingsModelSelect();
    renderQuickModelSelect();
  }

  function updateElmNote() {
    const isElm = cfgProvider.value === 'elm';
    cfgElmNote.hidden = !isElm;
    if (!isElm) return;
    const hasKey = !!String(elmApiKey?.() || '').trim();
    const hint = elmKeyHint?.() || '';
    if (hasKey) {
      cfgElmNote.textContent = `Reuses your active Thistle Notebook ELM key${hint ? ` (${hint})` : ''}. No separate key is stored here.`;
    } else {
      cfgElmNote.textContent = 'No ELM API key is set for the current user. Add one in ⚙ Settings → Users, or use Local LLM (Ollama).';
    }
  }

  function refreshPrivacy() {
    const oc = !!onCampusOnly?.();
    privacyEl.hidden = !oc;
    if (oc) {
      privacyEl.textContent = '🏛 On-campus only notebook: Local LLM (Ollama) or University-hosted ELM models (org/name) only; cloud ELM models are blocked.';
    }
    updateElmNote();
    syncAllModelSelects();
  }

  function populateSettings() {
    cfgUrl.value = cfg.serverUrl;
    cfgToken.value = cfg.token;
    cfgRemember.checked = !!cfg.rememberToken;
    cfgProvider.value = cfg.provider === 'elm' ? 'elm' : 'local';
    updateElmNote();
    syncAllModelSelects();
  }

  function setStatus(text, state = '') {
    statusEl.textContent = text;
    statusEl.className = `wiki-rag-badge${state ? ` ${state}` : ''}`;
  }

  function setStreaming(active) {
    busy = active;
    submitBtn.disabled = active;
    stopBtn.hidden = !active;
    inputEl.disabled = active;
    if (quickModelSelect) quickModelSelect.disabled = active;
  }

  async function fetchServerModels(url, headers) {
    try {
      const res = await fetch(`${url}/api/models`, { method: 'GET', headers });
      if (!res.ok) return;
      const data = await res.json();
      if (typeof data?.default_local_model === 'string' && data.default_local_model.trim()) {
        serverModels.defaultLocal = data.default_local_model.trim();
      }
      if (typeof data?.default_elm_model === 'string' && data.default_elm_model.trim()) {
        serverModels.defaultElm = data.default_elm_model.trim();
      }
      if (Array.isArray(data?.local_models) && data.local_models.length) {
        serverModels.localModels = data.local_models.map(m => String(m || '').trim()).filter(Boolean);
      }
      syncAllModelSelects();
    } catch { /* older servers without /api/models fall back gracefully */ }
  }

  async function checkHealth(quiet = false) {
    const norm = normalizeServerUrl(cfg.serverUrl);
    if (!norm.ok) {
      setStatus('Not configured', 'err');
      return false;
    }
    setStatus('Checking…');
    try {
      const headers = {};
      if (cfg.token) headers.Authorization = `Bearer ${cfg.token}`;
      const res = await fetch(`${norm.url}/api/health`, { method: 'GET', headers });
      if (!res.ok) {
        setStatus(res.status === 401 ? 'Unauthorized' : `Error ${res.status}`, 'err');
        if (!quiet) toast(`Lab Wiki RAG server returned HTTP ${res.status}`, true);
        return false;
      }
      const data = await res.json();
      if (typeof data?.default_local_model === 'string' && data.default_local_model.trim()) {
        serverModels.defaultLocal = data.default_local_model.trim();
      }
      if (typeof data?.default_elm_model === 'string' && data.default_elm_model.trim()) {
        serverModels.defaultElm = data.default_elm_model.trim();
      }
      const chunks = Number(data?.indexed_chunks);
      setStatus(Number.isFinite(chunks) ? `Connected (${chunks.toLocaleString()} chunks)` : 'Connected', 'ok');
      syncAllModelSelects();
      await fetchServerModels(norm.url, headers);
      return true;
    } catch {
      setStatus('Offline', 'err');
      if (!quiet) toast('Could not reach the Lab Wiki RAG server. Check the URL and network.', true);
      return false;
    }
  }

  function open() {
    drawer.classList.add('open');
    drawer.setAttribute('aria-hidden', 'false');
    triggerBtn?.setAttribute('aria-expanded', 'true');
    refreshPrivacy();
    if (!cfg.token) settingsPanel.hidden = false;
    checkHealth(true);
    setTimeout(() => inputEl.focus(), 40);
  }

  function close() {
    drawer.classList.remove('open');
    drawer.setAttribute('aria-hidden', 'true');
    triggerBtn?.setAttribute('aria-expanded', 'false');
  }

  function isOpen() {
    return drawer.classList.contains('open');
  }

  function toggle() {
    if (isOpen()) close();
    else open();
  }

  function appendUserBubble(text) {
    messagesEl.querySelector('.wiki-rag-empty')?.remove();
    const wrap = h('div', { class: 'wiki-rag-msg user' },
      h('div', { class: 'wiki-rag-bubble' }, text),
    );
    messagesEl.append(wrap);
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  function createAssistantMessage() {
    messagesEl.querySelector('.wiki-rag-empty')?.remove();
    const sourcesEl = h('div', { class: 'wiki-rag-sources', hidden: true });
    const bodyEl = h('div', { class: 'wiki-rag-body md streaming' }, h('span', { class: 'hint' }, 'Searching Lab Wiki…'));
    const actionsEl = h('div', { class: 'wiki-rag-actions', hidden: true });
    const bubble = h('div', { class: 'wiki-rag-bubble' }, sourcesEl, bodyEl, actionsEl);
    const wrap = h('div', { class: 'wiki-rag-msg assistant' }, bubble);
    messagesEl.append(wrap);
    messagesEl.scrollTop = messagesEl.scrollHeight;

    const renderSources = sources => {
      sourcesEl.replaceChildren();
      const seen = new Set();
      let count = 0;
      for (const src of Array.isArray(sources) ? sources : []) {
        const title = String(src?.title || 'Wiki Page').trim() || 'Wiki Page';
        const section = String(src?.section || '').trim();
        const url = sanitizeSourceUrl(src?.url);
        const key = `${title}|${section}|${url}`;
        if (seen.has(key)) continue;
        seen.add(key);
        const label = section && section.toLowerCase() !== 'overview' ? `${title} · ${section}` : title;
        if (url) {
          sourcesEl.append(h('a', {
            class: 'wiki-rag-source-pill',
            href: url,
            target: '_blank',
            rel: 'noopener noreferrer',
            title: url,
          }, label));
        } else {
          sourcesEl.append(h('span', { class: 'wiki-rag-source-pill nolink' }, label));
        }
        count++;
      }
      sourcesEl.hidden = count === 0;
    };

    const renderBody = rawText => {
      if (!rawText) return;
      const rendered = renderMarkdown(rawText);
      if (rendered instanceof Node) bodyEl.replaceChildren(rendered);
      else bodyEl.textContent = String(rawText);
      messagesEl.scrollTop = messagesEl.scrollHeight;
    };

    const renderError = message => {
      wrap.classList.add('err');
      bodyEl.classList.remove('streaming');
      bodyEl.replaceChildren(h('div', { class: 'err-box' }, String(message || 'Request failed.')));
      messagesEl.scrollTop = messagesEl.scrollHeight;
    };

    const finalize = (rawText, sources) => {
      bodyEl.classList.remove('streaming');
      if (!rawText.trim()) return;
      renderBody(rawText);
      const getCitedMd = () => buildCitationMarkdown(rawText, sources);

      const addBtn = h('button', {
        type: 'button',
        class: 'btn small lab-add-btn',
        title: 'Add this cited answer to a section of the current lab note entry (supports finalised amendments)',
        onclick: e => labAddMenu(e.currentTarget, getCitedMd, 'answer from Lab Wiki AI'),
      }, '📓 Add to lab note ▾');

      const cursorBtn = h('button', {
        type: 'button',
        class: 'btn small',
        title: 'Insert this cited answer at the cursor inside an open Lab note section editor',
        onclick: () => {
          if (hasActiveEditor?.() && insertIntoActiveEditor?.(getCitedMd())) {
            toast('Inserted cited Wiki answer into the active section editor');
          } else {
            toast('Open a Lab note section for editing first, or use 📓 Add to lab note ▾', true);
          }
        },
      }, '↘ Insert at cursor');

      const copyBtn = h('button', {
        type: 'button',
        class: 'btn small',
        title: 'Copy this answer and its Wiki source citations as Markdown',
        onclick: async () => {
          try {
            await navigator.clipboard.writeText(getCitedMd());
            toast('Copied Wiki answer as Markdown');
          } catch {
            toast('Clipboard write blocked by browser', true);
          }
        },
      }, '📋 Copy Markdown');

      actionsEl.replaceChildren(addBtn, cursorBtn, copyBtn);
      actionsEl.hidden = false;
      messagesEl.scrollTop = messagesEl.scrollHeight;
    };

    return { renderSources, renderBody, renderError, finalize, stopCursor: () => bodyEl.classList.remove('streaming') };
  }

  async function sendQuery(rawQuery) {
    const query = String(rawQuery || '').trim();
    if (!query || busy) return;

    const elmKey = String(elmApiKey?.() || '').trim();
    const check = validateRagRequest({
      serverUrl: cfg.serverUrl,
      token: cfg.token,
      provider: cfg.provider,
      model: cfg.model,
      elmKey,
      onCampusOnly: !!onCampusOnly?.(),
      classifyModel,
    });
    if (!check.ok) {
      settingsPanel.hidden = false;
      toast(check.reason, true, 5000);
      return;
    }

    appendUserBubble(query);
    inputEl.value = '';
    const ui = createAssistantMessage();
    setStreaming(true);
    abortCtrl = new AbortController();

    const payload = {
      query,
      history: history.slice(-10),
      provider: check.provider,
      model: check.model,
    };
    if (check.provider === 'elm') payload.elm_api_key = elmKey;

    let rawAnswer = '';
    let sources = [];
    let streamError = '';
    let rafId = 0;

    const scheduleRender = () => {
      if (rafId) return;
      rafId = requestAnimationFrame(() => {
        rafId = 0;
        ui.renderBody(rawAnswer);
      });
    };

    const handleEvents = events => {
      for (const ev of events) {
        if (ev.type === 'sources') {
          sources = Array.isArray(ev.sources) ? ev.sources : [];
          ui.renderSources(sources);
        } else if (ev.type === 'token') {
          rawAnswer += String(ev.content || '');
          scheduleRender();
        } else if (ev.type === 'error') {
          streamError = String(ev.message || 'Server error');
          ui.renderError(streamError);
        }
      }
    };

    try {
      const res = await fetch(`${check.url}/api/chat`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${check.token}`,
        },
        body: JSON.stringify(payload),
        signal: abortCtrl.signal,
      });

      if (!res.ok) {
        let detail = `HTTP ${res.status}`;
        try {
          const errJson = await res.json();
          if (errJson?.detail) detail = `${detail}: ${errJson.detail}`;
        } catch { /* ignore */ }
        throw new Error(detail);
      }
      if (!res.body) throw new Error('Streaming response body unavailable.');

      const reader = res.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let buffer = '';

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const parsed = parseSseLines(buffer);
        buffer = parsed.rest;
        handleEvents(parsed.events);
      }
      buffer += decoder.decode();
      handleEvents(flushSseBuffer(buffer));

      if (rafId) { cancelAnimationFrame(rafId); rafId = 0; }

      if (rawAnswer.trim()) {
        ui.finalize(rawAnswer, sources);
        history.push({ role: 'user', content: query });
        history.push({ role: 'assistant', content: rawAnswer });
      } else if (!streamError) {
        ui.renderError('No response received from the Lab Wiki RAG server.');
      }
    } catch (err) {
      if (rafId) { cancelAnimationFrame(rafId); rafId = 0; }
      if (err?.name === 'AbortError') {
        if (rawAnswer.trim()) ui.finalize(rawAnswer, sources);
        else ui.renderError('Generation stopped.');
      } else {
        ui.renderError(err?.message || 'Failed to contact the Lab Wiki RAG server.');
      }
    } finally {
      ui.stopCursor();
      abortCtrl = null;
      setStreaming(false);
      inputEl.focus();
    }
  }

  // ---- Wire events ----
  populateSettings();
  renderEmptyState();
  refreshPrivacy();

  closeBtn.addEventListener('click', close);
  settingsToggleBtn.addEventListener('click', () => {
    settingsPanel.hidden = !settingsPanel.hidden;
    if (!settingsPanel.hidden) {
      updateElmNote();
      renderSettingsModelSelect();
    }
  });
  cfgProvider.addEventListener('change', () => {
    updateElmNote();
    renderSettingsModelSelect(cfgProvider.value === 'elm' ? 'elm' : 'local', '');
  });
  cfgModelSelect?.addEventListener('change', () => {
    const isCustom = cfgModelSelect.value === CUSTOM_MODEL_VALUE;
    cfgModel.hidden = !isCustom;
    if (isCustom) cfgModel.focus();
  });
  quickModelSelect?.addEventListener('change', () => {
    if (quickModelSelect.value === CUSTOM_MODEL_VALUE) {
      settingsPanel.hidden = false;
      updateElmNote();
      if (cfgModelSelect) cfgModelSelect.value = CUSTOM_MODEL_VALUE;
      cfgModel.hidden = false;
      cfgModel.value = cfg.model || '';
      cfgModel.focus();
      return;
    }
    cfg = { ...cfg, model: quickModelSelect.value };
    saveConfig(cfg);
    renderSettingsModelSelect();
    renderQuickModelSelect();
  });

  cfgSaveBtn.addEventListener('click', async () => {
    const norm = normalizeServerUrl(cfgUrl.value);
    if (!norm.ok) { toast(norm.error, true); return; }
    const chosenModel = cfgModelSelect && cfgModelSelect.value !== CUSTOM_MODEL_VALUE
      ? cfgModelSelect.value
      : cfgModel.value.trim();
    cfg = {
      serverUrl: norm.url,
      token: cfgToken.value.trim(),
      rememberToken: !!cfgRemember.checked,
      provider: cfgProvider.value === 'elm' ? 'elm' : 'local',
      model: chosenModel,
    };
    saveConfig(cfg);
    syncAllModelSelects();
    const ok = await checkHealth(false);
    if (ok) {
      settingsPanel.hidden = true;
      toast('Lab Wiki RAG settings saved');
    }
  });

  submitBtn.addEventListener('click', () => sendQuery(inputEl.value));
  stopBtn.addEventListener('click', () => abortCtrl?.abort());
  clearBtn.addEventListener('click', () => {
    history = [];
    renderEmptyState();
  });

  inputEl.addEventListener('keydown', e => {
    if (e.isComposing) return;
    if ((e.key === 'Enter' && !e.shiftKey) || (e.key === 'Enter' && (e.ctrlKey || e.metaKey))) {
      e.preventDefault();
      sendQuery(inputEl.value);
    }
  });

  selectionBtn.addEventListener('click', () => {
    const selected = readPageSelection(drawer);
    if (!selected) {
      toast('Select some text in a lab note, chat answer, or source first', true);
      return;
    }
    inputEl.value = `What does our lab wiki say about: "${selected}"?`;
    inputEl.focus();
  });

  document.addEventListener('keydown', e => {
    if (e.altKey && !e.ctrlKey && !e.metaKey && e.key.toLowerCase() === 'w') {
      e.preventDefault();
      const selected = readPageSelection(drawer);
      if (!isOpen()) open();
      else if (!selected) close();
      if (selected && isOpen()) {
        inputEl.value = `What does our lab wiki say about: "${selected}"?`;
        inputEl.focus();
      }
    }
  });

  return { open, close, toggle, isOpen, refreshPrivacy, checkHealth, sendQuery };
}
