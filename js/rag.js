// Lab Wiki RAG Assistant drawer for Thistle Notebook.
// Connects to a lab-hosted RAG server (e.g. FastAPI + Ollama / ELM proxy) over SSE,
// renders cited Markdown safely via js/md.js, respects notebook privacy (On-campus only),
// and inserts answers through the signed ELN workflow or active Lab note rich editor.

import { WIKI_MEMBER_PAT, WIKI_PAT_AVAILABLE, WIKI_PAT_REQUESTED, WIKI_STATUS_POLL_MS, exchangeWikiPat, readVerifiedPatHealth, patAccountChanged, wikiPatFailure, wikiPatRequest, preparePatFields, wikiApiUrl, wikiPatServer } from '../mobile/js/wiki-pat-pilot.js';

export const DEFAULT_RAG_URL = 'https://lab-wiki-rag.tagawa-lab.org';
const CFG_KEY = 'tn.wikiRag';
const TOKEN_KEY = 'tn.wikiRagToken';
const SESSIONS_KEY_PREFIX = 'tn.wikiRagSessions:';
const MAX_SESSIONS = 50;

export function sessionsStorageKey(nbId) {
  const id = String(nbId || '').trim();
  return id ? `${SESSIONS_KEY_PREFIX}${id}` : '';
}

function makeId(prefix = 'rag') {
  return `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`;
}

export function makeSessionTitle(text) {
  const clean = String(text || '').replace(/\s+/g, ' ').trim();
  if (!clean) return 'New chat';
  return clean.length > 48 ? `${clean.slice(0, 47).trimEnd()}…` : clean;
}

export function createEmptySession(now = Date.now(), id = makeId('chat')) {
  return { id, title: 'New chat', created: now, updated: now, messages: [] };
}

export function deleteMessageFromSession(session, messageId) {
  if (!session || !Array.isArray(session.messages)) return { removedCount: 0 };
  const idx = session.messages.findIndex(m => m.id === messageId);
  if (idx < 0) return { removedCount: 0 };
  let end = idx + 1;
  if (session.messages[idx].role === 'user') {
    while (end < session.messages.length && session.messages[end].role !== 'user') end++;
  }
  const removedCount = end - idx;
  session.messages.splice(idx, removedCount);
  const firstUser = session.messages.find(m => m.role === 'user' && String(m.content || '').trim());
  session.title = firstUser ? makeSessionTitle(firstUser.content) : 'New chat';
  session.updated = Date.now();
  return { removedCount };
}

export function sessionToHistory(session, maxMessages = 10) {
  if (!session || !Array.isArray(session.messages)) return [];
  const msgs = session.messages;
  const valid = [];
  for (let i = 0; i < msgs.length; i++) {
    const m = msgs[i];
    if (!m || (m.role !== 'user' && m.role !== 'assistant')) continue;
    if (m.incomplete || m.error) continue;
    const text = String(m.content || '').trim();
    if (!text) continue;
    if (m.role === 'user') {
      const next = msgs[i + 1];
      if (next && next.role === 'assistant' && (next.incomplete || next.error)) continue;
    }
    valid.push({ role: m.role, content: String(m.content) });
  }
  return valid.slice(-maxMessages);
}

function loadSessionsForNotebook(nbId) {
  const key = sessionsStorageKey(nbId);
  if (key && !WIKI_PAT_REQUESTED) {
    try {
      const raw = JSON.parse(localStorage.getItem(key) || 'null');
      if (raw && Array.isArray(raw.sessions) && raw.sessions.length) {
        const sessions = raw.sessions
          .filter(s => s && typeof s.id === 'string' && Array.isArray(s.messages))
          .map(s => ({
            id: s.id,
            title: String(s.title || 'New chat'),
            created: Number(s.created) || Date.now(),
            updated: Number(s.updated) || Date.now(),
            messages: s.messages
              .filter(m => m && (m.role === 'user' || m.role === 'assistant') && typeof m.content === 'string')
              .map(m => ({
                id: typeof m.id === 'string' ? m.id : makeId('m'),
                role: m.role,
                content: m.content,
                sources: Array.isArray(m.sources) ? m.sources : [],
                inventoryBoxes: Array.isArray(m.inventoryBoxes) ? m.inventoryBoxes : [],
                model: typeof m.model === 'string' ? m.model : '',
                autoModel: m.autoModel === true,
                provider: m.provider === 'elm' ? 'elm' : 'local',
                incomplete: !!m.incomplete,
                error: typeof m.error === 'string' ? m.error : '',
                t: Number(m.t) || Date.now(),
              })),
          }));
        if (sessions.length) {
          const activeId = sessions.some(s => s.id === raw.activeId) ? raw.activeId : sessions[0].id;
          return { activeId, sessions };
        }
      }
    } catch { /* ignore corrupt storage */ }
  }
  const first = createEmptySession();
  return { activeId: first.id, sessions: [first] };
}

function saveSessionsForNotebook(nbId, store) {
  const key = sessionsStorageKey(nbId);
  if (!key || WIKI_PAT_REQUESTED) return;
  const ordered = [...store.sessions].sort((a, b) => (b.updated || 0) - (a.updated || 0));
  if (ordered.length > MAX_SESSIONS) {
    const kept = ordered.slice(0, MAX_SESSIONS);
    if (!kept.some(s => s.id === store.activeId)) {
      const active = ordered.find(s => s.id === store.activeId);
      if (active) kept[kept.length - 1] = active;
    }
    store.sessions = kept;
  } else {
    store.sessions = ordered;
  }
  for (let attempt = 0; attempt < 5; attempt++) {
    try {
      localStorage.setItem(key, JSON.stringify(store));
      return;
    } catch {
      const dropIdx = [...store.sessions].reverse().findIndex(s => s.id !== store.activeId);
      if (dropIdx < 0) return;
      store.sessions.splice(store.sessions.length - 1 - dropIdx, 1);
    }
  }
}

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

function escapeMdLinkUrl(url) {
  return String(url || '').replace(/\(/g, '%28').replace(/\)/g, '%29');
}

export function isLocalCloudModel(id) {
  return /(?::|-)cloud\b/i.test(String(id || '').trim());
}

export function validateHeaderSecret(raw, label = 'API key') {
  const s = String(raw || '').trim();
  if (!s) return { ok: false, value: '', error: `Enter the ${label} in AI Assist ⚙ Settings first.` };
  if (/\s/.test(s)) {
    return {
      ok: false,
      value: '',
      error: `${label} contains spaces or line breaks. Paste only the key itself without extra text.`,
    };
  }
  const badMatch = s.match(/[^\x21-\x7e]/);
  if (badMatch) {
    const ch = badMatch[0];
    const code = ch.charCodeAt(0).toString(16).toUpperCase().padStart(4, '0');
    return {
      ok: false,
      value: '',
      error: `${label} contains a non-ASCII character ('${ch}', U+${code}) that cannot be sent in an HTTP header.`,
    };
  }
  return { ok: true, value: s, error: '' };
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
    refs.push(url ? `[${escapeMdLinkText(label)}](${escapeMdLinkUrl(url)})` : escapeMdLinkText(label));
  }
  if (!refs.length) return body;
  const citeLine = `> **Lab Wiki sources:** ${refs.join(' · ')}`;
  return body ? `${body}\n\n${citeLine}` : citeLine;
}

export function validateRagRequest({ serverUrl, token, provider = 'local', model = '', elmKey = '', onCampusOnly = false, classifyModel = null, onCampusElmOrgs = null }) {
  const norm = normalizeServerUrl(serverUrl);
  if (!norm.ok) return { ok: false, reason: norm.error };
  const tokCheck = validateHeaderSecret(token, 'Lab access token');
  if (!tokCheck.ok) return { ok: false, reason: tokCheck.error };
  const prov = provider === 'elm' ? 'elm' : 'local';
  const mod = String(model || '').trim();
  if (prov === 'local' && onCampusOnly && mod && isLocalCloudModel(mod)) {
    return {
      ok: false,
      reason: 'This notebook is set to 🏛 On-campus only. External cloud Ollama models (e.g. :cloud) are blocked; choose a local Ollama model.',
    };
  }
  if (prov === 'elm') {
    const elmCheck = validateHeaderSecret(elmKey, 'ELM API key');
    if (!elmCheck.ok) {
      return {
        ok: false,
        reason: String(elmKey || '').trim()
          ? elmCheck.error
          : 'No ELM API key is set for the current user. Add one in ⚙ Settings → Users, or switch to Local LLM (Ollama).',
      };
    }
    if (onCampusOnly) {
      const isLocalModel = !!mod && isCampusElmModel(mod, { classifyModel, onCampusElmOrgs });
      if (!isLocalModel) {
        return {
          ok: false,
          reason: 'This notebook is set to 🏛 On-campus only. Use Local LLM (Ollama), or specify a University-hosted ELM model (org/name, e.g. Qwen/Qwen3.5-397B-A17B-FP8) in AI Assist ⚙ Settings.',
        };
      }
    }
  }
  return { ok: true, url: norm.url, token: tokCheck.value, provider: prov, model: mod || null };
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
  if (WIKI_PAT_REQUESTED) return;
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
export const AUTO_MODEL_VALUE = 'auto';

function localModelDisplayName(model) {
  const gemma = model.match(/^gemma4:(12b|26b)(?:-|$)/i);
  if (gemma) return `Gemma 4 ${gemma[1].toUpperCase()}`;
  const qwen = model.match(/^qwen2\.5:(3b|7b|14b)$/i);
  if (qwen) return `Qwen 2.5 ${qwen[1].toUpperCase()}`;
  if (/^phi4(?::(?:14b|latest))?$/i.test(model)) return 'Phi-4 14B';
  return model;
}

// Plain-English labels for local Ollama chat models. Lookup normalizes a trailing ":latest"
// tag to its base entry while buildModelOptions() keeps the raw Ollama tag as <option value>.
const LOCAL_MODEL_DESCRIPTIONS = {
  'qwen2.5:7b': 'Faster — daily bench lookups',
  'qwen2.5:14b': 'Higher accuracy — complex tables & synthesis',
  'qwen2.5:3b': 'Ultra-fast — quick checks',
  'gemma4': 'Balanced — strong structured extraction & long context',
  'gemma4:12b': 'Balanced — strong structured extraction & long context',
  'gemma4:26b': 'MoE — 26B table accuracy at ~4B token speed',
  'phi4': 'STEM reasoning · 16K context',
  'phi4:14b': 'STEM reasoning · 16K context',
};

export const DEFAULT_ELM_MODEL = 'Qwen/Qwen3.5-397B-A17B-FP8';

export const CURATED_ELM_MODELS = [
  'Qwen/Qwen3.5-397B-A17B-FP8',
  'mistralai/Mistral-Small-4-119B-2603',
  'meta-llama/Llama-3.3-70B-Instruct',
  'gpt-4o',
  'gpt-4o-mini',
];

const _FALLBACK_CAMPUS_ORGS = new Set([
  'qwen', 'meta-llama', 'mistralai', 'utter-project', 'deepseek-ai', 'google', 'microsoft',
]);

export function normalizeCampusElmOrgs(orgs) {
  if (orgs instanceof Set) {
    return new Set([...orgs].map(o => String(o || '').trim().toLowerCase()).filter(Boolean));
  }
  if (!Array.isArray(orgs)) return null;
  return new Set(orgs.map(o => String(o || '').trim().toLowerCase()).filter(Boolean));
}

function _isCampusElmByOrgs(id, orgSet) {
  const s = String(id || '').trim().toLowerCase();
  const slash = s.indexOf('/');
  if (slash <= 0 || slash === s.length - 1) return false;
  return orgSet.has(s.slice(0, slash)) && !isLocalCloudModel(s.slice(slash + 1));
}

export function isCampusElmModel(id, { classifyModel = null, onCampusElmOrgs = null } = {}) {
  const serverSet = normalizeCampusElmOrgs(onCampusElmOrgs);
  if (serverSet !== null) return _isCampusElmByOrgs(id, serverSet);
  if (typeof classifyModel === 'function') return !!classifyModel(id)?.local;
  return _isCampusElmByOrgs(id, _FALLBACK_CAMPUS_ORGS);
}

function _qwenPriority(id) {
  const s = String(id || '').trim();
  if (s === DEFAULT_ELM_MODEL) return 2;
  if (/^qwen\//i.test(s)) return 1;
  return 0;
}

function _pickDefaultElmModel(sortedIds, { defaultElmModel = DEFAULT_ELM_MODEL, onCampusOnly = false, isLocalFn }) {
  const enabled = sortedIds.filter(id => !onCampusOnly || isLocalFn(id));
  if (!enabled.length) return sortedIds[0] || '';
  return enabled.find(id => id === DEFAULT_ELM_MODEL)
    || enabled.find(id => isLocalFn(id) && _qwenPriority(id) > 0)
    || enabled.find(id => id === defaultElmModel && isLocalFn(id))
    || enabled.find(id => isLocalFn(id))
    || enabled.find(id => id === defaultElmModel)
    || enabled[0];
}

export function formatLocalModelLabel(modelId, defaultLocalModel = '') {
  const id = String(modelId || '').trim();
  const baseKey = id.toLowerCase().replace(/:latest$/, '');
  const familyTag = baseKey.match(/^gemma4:(?:12b|26b)(?=-)/)?.[0];
  const desc = isLocalCloudModel(id)
    ? 'External cloud — blocked in on-campus mode'
    : (LOCAL_MODEL_DESCRIPTIONS[id.toLowerCase()] || LOCAL_MODEL_DESCRIPTIONS[baseKey]
      || LOCAL_MODEL_DESCRIPTIONS[familyTag] || 'Local Ollama');
  const isDefault = !!defaultLocalModel && id === defaultLocalModel;
  return isDefault ? `${id} (${desc} · Server default)` : `${id} (${desc})`;
}

export function formatElmModelLabel(modelId, defaultElmModel = '', classifyModel = null, onCampusElmOrgs = null) {
  const id = String(modelId || '').trim();
  const isLocal = isCampusElmModel(id, { classifyModel, onCampusElmOrgs });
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
  defaultElmModel = DEFAULT_ELM_MODEL,
  onCampusOnly = false,
  localAuto = false,
  classifyModel = null,
  onCampusElmOrgs = null,
} = {}) {
  const options = [];
  const seen = new Set();

  if (provider === 'elm') {
    const liveCatalog = Array.isArray(elmModels)
      ? elmModels.map(id => String(id || '').trim()).filter(Boolean)
      : [];
    const hasLiveCatalog = liveCatalog.length > 0;
    const raw = hasLiveCatalog ? liveCatalog : [...CURATED_ELM_MODELS];
    if (!hasLiveCatalog && defaultElmModel && !raw.includes(defaultElmModel)) raw.push(defaultElmModel);
    const isLocalFn = id => isCampusElmModel(id, { classifyModel, onCampusElmOrgs });
    const sorted = raw
      .map(id => String(id || '').trim())
      .filter(id => id && !seen.has(id) && seen.add(id))
      .sort((a, b) => (Number(isLocalFn(b)) - Number(isLocalFn(a))) || (_qwenPriority(b) - _qwenPriority(a)));
    const effectiveDefault = _pickDefaultElmModel(sorted, { defaultElmModel, onCampusOnly, isLocalFn });
    for (const id of sorted) {
      const local = isLocalFn(id);
      const isDefault = !!effectiveDefault && id === effectiveDefault;
      options.push({
        value: id,
        label: formatElmModelLabel(id, effectiveDefault, classifyModel, onCampusElmOrgs),
        disabled: !!onCampusOnly && !local,
        isDefault,
      });
    }
  } else {
    if (localAuto) options.push({ value: AUTO_MODEL_VALUE, label: 'Auto · Match model to the question', disabled: false, isDefault: false });
    const raw = [...(Array.isArray(localModels) ? localModels : [])];
    if (defaultLocalModel && !raw.includes(defaultLocalModel)) raw.unshift(defaultLocalModel);
    const sorted = raw
      .map(x => String(x || '').trim())
      .filter(id => id && id !== AUTO_MODEL_VALUE && !seen.has(id) && seen.add(id))
      .sort((a, b) => Number(isLocalCloudModel(a)) - Number(isLocalCloudModel(b)));
    for (const id of sorted) {
      options.push({
        value: id,
        label: formatLocalModelLabel(id, defaultLocalModel),
        disabled: !!onCampusOnly && isLocalCloudModel(id),
        isDefault: !!defaultLocalModel && id === defaultLocalModel,
      });
    }
  }

  options.push({ value: CUSTOM_MODEL_VALUE, label: 'Custom model ID…', disabled: false, isDefault: false });
  return options;
}

export function createWikiRag(ctx) {
  const { $, h, toast, renderMarkdown, labAddMenu, hasActiveEditor, insertIntoActiveEditor, notebookId, onCampusOnly, elmApiKey, elmKeyHint, elmChatModels, classifyModel } = ctx;

  const drawer = $('#wikiRagDrawer');
  const triggerBtn = $('#btnWikiRag');
  const statusEl = $('#wikiRagStatus');
  const privacyEl = $('#wikiRagPrivacy');
  const patAlert = $('#wikiRagPatAlert');
  const syncAlert = $('#wikiRagSyncAlert');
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
  const autoHint = $('#wikiRagAutoHint');
  const sessionSelect = $('#wikiRagSessionSelect');
  const newChatBtn = $('#wikiRagNewChat');
  const deleteChatBtn = $('#wikiRagDeleteChat');
  const cfgElmNote = $('#ragCfgElmNote');
  const cfgSaveBtn = $('#ragCfgSave');

  if (!drawer) {
    return { open() {}, close() {}, toggle() {}, isOpen: () => false, refreshPrivacy() {}, onNotebookChange() {}, clearNotebook() {}, checkHealth: async () => false };
  }

  let cfg = WIKI_PAT_REQUESTED ? { serverUrl: wikiPatServer, token: '', provider: 'local', model: '' } : loadConfig();
  let patUi = null;
  if (WIKI_PAT_REQUESTED) {
    patUi = preparePatFields(cfgToken, cfgRemember, cfgProvider, cfgSaveBtn, {
      onClear: () => {
        expirePatSession();
        toast('Wiki PAT cleared from memory');
      },
    });
    cfgUrl.readOnly = true;
  }
  let serverModels = {
    defaultLocal: 'qwen2.5:7b',
    defaultElm: DEFAULT_ELM_MODEL,
    onCampusElmOrgs: null,
    localModels: ['qwen2.5:7b', 'qwen2.5:14b'],
    localAuto: false,
    healthChecked: false,
    autoComplex: '',
  };
  const storesByNb = new Map();
  const inFlightByNb = new Map();

  function currentNbId() {
    return String(notebookId?.() || '').trim();
  }

  function getStoreFor(nbId) {
    const id = String(nbId || '').trim();
    if (!id) {
      const fresh = createEmptySession();
      return { activeId: fresh.id, sessions: [fresh] };
    }
    let store = storesByNb.get(id);
    if (!store) {
      store = loadSessionsForNotebook(id);
      storesByNb.set(id, store);
    }
    return store;
  }

  function activeSessionFor(store) {
    let sess = store.sessions.find(s => s.id === store.activeId);
    if (!sess) {
      sess = store.sessions[0] || createEmptySession();
      if (!store.sessions.length) store.sessions.push(sess);
      store.activeId = sess.id;
    }
    return sess;
  }

  function currentStore() {
    return getStoreFor(currentNbId());
  }

  function activeSession() {
    return activeSessionFor(currentStore());
  }

  function isCurrentBusy() {
    return inFlightByNb.has(currentNbId());
  }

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

  function pickDefaultOption(concrete, provider) {
    return concrete.find(o => o.isDefault && !o.disabled)
      || concrete.find(o => !o.disabled)
      || concrete[0];
  }

  function populateSelectEl(selectEl, options, desiredModel, provider) {
    if (!selectEl) return { isCustom: false, selected: '' };
    selectEl.replaceChildren(
      ...options.map(opt => h('option', { value: opt.value, disabled: !!opt.disabled }, opt.label)),
    );
    const trimmed = String(desiredModel || '').trim();
    const concrete = options.filter(o => o.value !== CUSTOM_MODEL_VALUE);
    if (!trimmed) {
      const pick = pickDefaultOption(concrete, provider);
      if (pick) selectEl.value = pick.value;
      return { isCustom: false, selected: selectEl.value };
    }
    const exact = concrete.find(o => o.value === trimmed);
    if (exact && !exact.disabled) {
      selectEl.value = exact.value;
      return { isCustom: false, selected: exact.value };
    }
    // Keep explicitly chosen disallowed/custom models visible so validation blocks them cleanly.
    selectEl.value = CUSTOM_MODEL_VALUE;
    return { isCustom: true, selected: trimmed };
  }

  function renderSettingsModelSelect(providerOverride = null, modelOverride = null) {
    const prov = providerOverride || (cfgProvider.value === 'elm' ? 'elm' : 'local');
    const configured = modelOverride !== null ? modelOverride : cfg.model;
    const desired = availableModelSelection(configured, prov);
    const opts = buildModelOptions({
      provider: prov,
      localModels: serverModels.localModels,
      elmModels: currentElmModels(),
      defaultLocalModel: serverModels.defaultLocal,
      defaultElmModel: serverModels.defaultElm,
      onCampusOnly: WIKI_MEMBER_PAT || !!onCampusOnly?.(),
      localAuto: serverModels.localAuto || (!serverModels.healthChecked && desired === AUTO_MODEL_VALUE),
      classifyModel,
      onCampusElmOrgs: serverModels.onCampusElmOrgs,
    });
    const res = populateSelectEl(cfgModelSelect, opts, desired, prov);
    cfgModel.hidden = !res.isCustom;
    if (res.isCustom) cfgModel.value = desired || '';
    else cfgModel.value = '';
  }

  function renderQuickModelSelect() {
    if (!quickModelSelect) return;
    const prov = cfg.provider === 'elm' ? 'elm' : 'local';
    const desired = availableModelSelection(cfg.model, prov);
    const opts = buildModelOptions({
      provider: prov,
      localModels: serverModels.localModels,
      elmModels: currentElmModels(),
      defaultLocalModel: serverModels.defaultLocal,
      defaultElmModel: serverModels.defaultElm,
      onCampusOnly: WIKI_MEMBER_PAT || !!onCampusOnly?.(),
      localAuto: serverModels.localAuto || (!serverModels.healthChecked && desired === AUTO_MODEL_VALUE),
      classifyModel,
      onCampusElmOrgs: serverModels.onCampusElmOrgs,
    });
    const res = populateSelectEl(quickModelSelect, opts, desired, prov);
    if (autoHint) {
      autoHint.hidden = res.selected !== AUTO_MODEL_VALUE;
      const alternate = serverModels.autoComplex ? localModelDisplayName(serverModels.autoComplex) : 'another local model';
      autoHint.textContent = autoHint.hidden ? '' :
        `Routine questions use ${localModelDisplayName(serverModels.defaultLocal)}. Comparisons and calculations may use ${alternate}.`;
    }
    if (res.isCustom && cfg.model) {
      const customOpt = quickModelSelect.querySelector(`option[value="${CUSTOM_MODEL_VALUE}"]`);
      if (customOpt) customOpt.textContent = `Custom: ${cfg.model}`;
    }
  }

  function availableModelSelection(model, provider) {
    if (model === AUTO_MODEL_VALUE) {
      if (provider !== 'local') return '';
      if (serverModels.healthChecked && !serverModels.localAuto) return '';
    }
    return model;
  }

  function currentEffectiveModel(provider = cfg.provider, model = cfg.model) {
    const prov = provider === 'elm' ? 'elm' : 'local';
    const desired = availableModelSelection(String(model || '').trim(), prov);
    // Always preserve an explicit model selection so validateRagRequest() blocks disallowed models
    // instead of silently substituting another model behind the user's back.
    if (desired) return desired;
    const opts = buildModelOptions({
      provider: prov,
      localModels: serverModels.localModels,
      elmModels: currentElmModels(),
      defaultLocalModel: serverModels.defaultLocal,
      defaultElmModel: serverModels.defaultElm,
      onCampusOnly: WIKI_MEMBER_PAT || !!onCampusOnly?.(),
      localAuto: serverModels.localAuto || (!serverModels.healthChecked && desired === AUTO_MODEL_VALUE),
      classifyModel,
      onCampusElmOrgs: serverModels.onCampusElmOrgs,
    }).filter(o => o.value !== CUSTOM_MODEL_VALUE);
    const pick = pickDefaultOption(opts, prov);
    return pick?.value || (prov === 'elm' ? DEFAULT_ELM_MODEL : serverModels.defaultLocal);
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
    cfgToken.value = WIKI_PAT_REQUESTED ? '' : cfg.token;
    cfgRemember.checked = !!cfg.rememberToken;
    cfgProvider.value = cfg.provider === 'elm' ? 'elm' : 'local';
    patUi?.update(!!cfg.token, { unverified: patUnverified });
    updateElmNote();
    syncAllModelSelects();
  }

  function setStatus(text, state = '') {
    statusEl.textContent = text;
    statusEl.className = `wiki-rag-badge${state ? ` ${state}` : ''}`;
  }

  function syncStreamingUi() {
    const active = isCurrentBusy();
    const locked = WIKI_PAT_REQUESTED && (!cfg.token || patUnverified);
    submitBtn.disabled = active || locked;
    stopBtn.hidden = !active;
    inputEl.disabled = active || locked;
    if (quickModelSelect) quickModelSelect.disabled = active;
    if (sessionSelect) sessionSelect.disabled = active;
    if (newChatBtn) newChatBtn.disabled = active;
    if (deleteChatBtn) deleteChatBtn.disabled = active;
    clearBtn.disabled = active;
  }

  async function fetchServerModels(url, headers, request, token, health) {
    try {
      let data = Array.isArray(health?.local_models) ? health : null;
      if (!data) {
        const res = await fetch(wikiApiUrl(url, 'models'), { method: 'GET', headers, ...(WIKI_PAT_REQUESTED && { redirect: 'error', cache: 'no-store' }) });
        if (request !== healthRequest) return;
        if (!res.ok) {
          if (WIKI_PAT_REQUESTED) {
            const failure = await wikiPatFailure(res, 'Wiki model discovery');
            if (failure && request === healthRequest) handleActivePatFailure(token, failure);
          }
          return;
        }
        data = await res.json();
      }
      if (request !== healthRequest) return;
      if (typeof data?.default_local_model === 'string' && data.default_local_model.trim()) {
        serverModels.defaultLocal = data.default_local_model.trim();
      }
      if (typeof data?.default_elm_model === 'string' && data.default_elm_model.trim()) {
        serverModels.defaultElm = data.default_elm_model.trim();
      }
      if (Array.isArray(data?.on_campus_elm_orgs)) {
        serverModels.onCampusElmOrgs = normalizeCampusElmOrgs(data.on_campus_elm_orgs);
      }
      if (Array.isArray(data?.local_models) && data.local_models.length) {
        serverModels.localModels = data.local_models.map(m => String(m || '').trim()).filter(Boolean);
        const lowModel = String(cfg.model || '').trim().toLowerCase();
        if (
          cfg.provider === 'local'
          && /^gemma4:(12b|26b)$/i.test(lowModel)
          && !serverModels.localModels.some(t => t.toLowerCase() === lowModel)
        ) {
          const matchingTag = serverModels.localModels.filter(tag => tag.toLowerCase().startsWith(`${lowModel}-`));
          if (matchingTag.length === 1) {
            cfg = { ...cfg, model: matchingTag[0] };
            saveConfig(cfg);
          } else {
            cfg = { ...cfg, model: serverModels.localAuto ? AUTO_MODEL_VALUE : '' };
            saveConfig(cfg);
          }
        }
      }
      syncAllModelSelects();
    } catch { /* older servers without /api/models fall back gracefully */ }
  }

  let healthTimer;
  let healthRequest = 0;
  let patUnverified = true;
  let recheckingPat = '';
  async function checkHealth(quiet = false, poll = false, verifiedHealth = null) {
    if (!verifiedHealth && recheckingPat && recheckingPat === cfg.token) return false;
    clearTimeout(healthTimer);
    const request = ++healthRequest;
    const norm = WIKI_PAT_REQUESTED ? { ok: true, url: wikiPatServer } : normalizeServerUrl(cfg.serverUrl);
    if (WIKI_PAT_REQUESTED && !cfg.token) {
      setStatus(WIKI_PAT_AVAILABLE ? 'Wiki PAT required' : 'PAT access unavailable', 'err');
      syncStreamingUi();
      return false;
    }
    if (!norm.ok) {
      setStatus('Not configured', 'err');
      return false;
    }
    if (!poll) setStatus('Checking…');
    const token = cfg.token;
    try {
      const headers = {};
      if (token) headers.Authorization = 'Bearer ' + token;
      const res = verifiedHealth ? null : await fetch(wikiApiUrl(norm.url, 'health'), { method: 'GET', headers, ...(WIKI_PAT_REQUESTED && { redirect: 'error', cache: 'no-store' }) });
      if (request !== healthRequest) return false;
      if (res && !res.ok) {
        if (WIKI_PAT_REQUESTED) {
          const failure = await wikiPatFailure(res, 'Wiki PAT verification', { verification: true });
          if (request === healthRequest) handleActivePatFailure(token, failure);
          return false;
        }
        setStatus(res.status === 401 ? 'Unauthorized' : `Error ${res.status}`, 'err');
        if (!quiet) toast(`Lab Wiki RAG server returned HTTP ${res.status}`, true);
        return false;
      }
      const data = verifiedHealth ?? await (WIKI_PAT_REQUESTED ? readVerifiedPatHealth(res) : res.json());
      if (request !== healthRequest) return false;
      if (WIKI_PAT_REQUESTED) {
        patUnverified = false;
        patAlert.hidden = true;
        patAlert.textContent = '';
        patUi?.update(true);
        syncStreamingUi();
      }
      syncAlert.hidden = data?.wiki_sync_login_required !== true;
      serverModels.healthChecked = true;
      serverModels.localAuto = data?.local_auto === true;
      serverModels.autoComplex = typeof data?.local_auto_complex_model === 'string' ? data.local_auto_complex_model : '';
      if (typeof data?.default_local_model === 'string' && data.default_local_model.trim()) {
        serverModels.defaultLocal = data.default_local_model.trim();
      }
      if (typeof data?.default_elm_model === 'string' && data.default_elm_model.trim()) {
        serverModels.defaultElm = data.default_elm_model.trim();
      }
      if (Array.isArray(data?.on_campus_elm_orgs)) {
        serverModels.onCampusElmOrgs = normalizeCampusElmOrgs(data.on_campus_elm_orgs);
      }
      const chunks = Number(data?.indexed_chunks);
      const reindexing = data?.reindexing === true;
      const reindexSuffix = reindexing ? ' · Reindexing…' : '';
      setStatus(
        Number.isFinite(chunks)
          ? `Connected (${chunks.toLocaleString()} chunks${reindexSuffix})`
          : (reindexing ? 'Connected (Reindexing…)' : 'Connected'),
        'ok'
      );
      syncAllModelSelects();
      if (isOpen() && cfg.token) {
        healthTimer = setTimeout(() => checkHealth(true, true), reindexing ? 15000 : WIKI_STATUS_POLL_MS);
      }
      if (!poll) await fetchServerModels(norm.url, headers, request, token, WIKI_PAT_REQUESTED ? data : null);
      return !WIKI_PAT_REQUESTED || (!!cfg.token && !patUnverified);
    } catch {
      if (request !== healthRequest) return false;
      if (WIKI_PAT_REQUESTED) {
        handleActivePatFailure(token, {
          rejected: false,
          message: 'Wiki PAT verification did not confirm the session. Retry in Settings.',
        });
        return false;
      }
      setStatus('Offline', 'err');
      if (!quiet) toast('Could not reach the Lab Wiki RAG server. Check the URL and network.', true);
      return false;
    }
  }

  let patEpoch = 0;
  let patAccount = '';

  function resetPatChats() {
    for (const flight of inFlightByNb.values()) {
      flight.abortCtrl.abort();
      flight.ui = null;
    }
    inFlightByNb.clear();
    storesByNb.clear();
    inputEl.value = '';
    renderSessionSelect();
    renderActiveSession();
  }

  function handleActivePatFailure(token, { rejected, message }) {
    if (!token || token !== cfg.token) return;
    if (rejected) {
      expirePatSession(message);
      return;
    }
    patUnverified = true;
    patAlert.hidden = false;
    patAlert.textContent = message;
    patUi?.update(true, { unverified: true });
    setStatus('Wiki verification needed', 'err');
    syncStreamingUi();
  }

  function expirePatSession(message = '') {
    recheckingPat = '';
    patUnverified = true;
    patEpoch += 1;
    healthRequest += 1;
    clearTimeout(healthTimer);
    if (cfg.token) resetPatChats();
    cfg.token = '';
    patAccount = '';
    patUi?.update(false);
    if (WIKI_PAT_AVAILABLE) cfgSaveBtn.disabled = false;
    patAlert.hidden = !message;
    patAlert.textContent = message;
    settingsPanel.hidden = false;
    setStatus(WIKI_PAT_AVAILABLE ? 'Wiki PAT required' : 'PAT access unavailable', 'err');
    syncStreamingUi();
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
    clearTimeout(healthTimer);
    healthRequest++;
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

  function renderSessionSelect() {
    if (!sessionSelect) return;
    const store = currentStore();
    const active = activeSessionFor(store);
    sessionSelect.replaceChildren(
      ...store.sessions.map(s => {
        const qCount = s.messages.filter(m => m.role === 'user').length;
        const label = qCount ? `${s.title} (${qCount})` : s.title;
        return h('option', { value: s.id }, label);
      }),
    );
    sessionSelect.value = active.id;
  }

  function deleteMessageById(msgId) {
    if (isCurrentBusy()) { toast('Wait for the current answer to finish', true); return; }
    const nbId = currentNbId();
    const store = getStoreFor(nbId);
    const sess = activeSessionFor(store);
    const target = sess.messages.find(m => m.id === msgId);
    if (!target) return;
    const promptText = target.role === 'user'
      ? 'Delete this question and its answer from this chat?'
      : 'Delete this answer from this chat?';
    if (!confirm(promptText)) return;
    deleteMessageFromSession(sess, msgId);
    saveSessionsForNotebook(nbId, store);
    renderSessionSelect();
    renderActiveSession();
  }

  function appendUserBubble(msg) {
    messagesEl.querySelector('.wiki-rag-empty')?.remove();
    const delBtn = h('button', {
      type: 'button',
      class: 'wiki-rag-msg-del',
      title: 'Delete this question and its answer',
      'aria-label': 'Delete this question and its answer',
      onclick: () => deleteMessageById(msg.id),
    }, '🗑');
    const head = h('div', { class: 'wiki-rag-msg-head' },
      h('span', {}, 'You'),
      delBtn,
    );
    const wrap = h('div', { class: 'wiki-rag-msg user', 'data-msg-id': msg.id },
      head,
      h('div', { class: 'wiki-rag-bubble' }, msg.content),
    );
    messagesEl.append(wrap);
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  function createAssistantMessage(existingMsg = null) {
    messagesEl.querySelector('.wiki-rag-empty')?.remove();
    const modelEl = h('div', { class: 'wiki-rag-model', hidden: true });
    const sourcesEl = h('div', { class: 'wiki-rag-sources', hidden: true });
    const boxesEl = h('div', { class: 'wiki-rag-boxes', hidden: true });
    const bodyEl = h('div', { class: existingMsg ? 'wiki-rag-body md' : 'wiki-rag-body md streaming' },
      existingMsg ? '' : h('span', { class: 'hint' }, 'Searching Lab Wiki…'),
    );
    const noticeEl = h('div', { class: 'wiki-rag-incomplete', hidden: true });
    const actionsEl = h('div', { class: 'wiki-rag-actions', hidden: true });
    const bubble = h('div', { class: 'wiki-rag-bubble' }, modelEl, sourcesEl, boxesEl, bodyEl, noticeEl, actionsEl);
    const wrap = h('div', { class: 'wiki-rag-msg assistant', 'data-msg-id': existingMsg?.id || '' }, bubble);
    messagesEl.append(wrap);
    messagesEl.scrollTop = messagesEl.scrollHeight;

    const renderModel = (model, autoModel, failed = false) => {
      modelEl.hidden = !model || model === AUTO_MODEL_VALUE;
      const prefix = failed ? 'Attempted' : autoModel ? 'Auto picked' : 'Answered by';
      modelEl.textContent = modelEl.hidden ? '' : `${prefix} ${localModelDisplayName(model)}`;
      modelEl.title = modelEl.hidden ? '' : model;
    };

    const isNearBottom = () => (messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight) < 80;

    const renderBoxes = boxes => {
      boxesEl.replaceChildren();
      for (const box of Array.isArray(boxes) ? boxes : []) {
        if (!box || !Array.isArray(box.slots)) continue;
        const sortedSlots = [...new Set(box.slots.filter(slot => Number.isInteger(slot) && slot >= 1 && slot <= 100))]
          .sort((a, b) => a - b);
        if (!sortedSlots.length) continue;
        const slots = new Set(sortedSlots);
        const rackRaw = String(box.rack || '').trim();
        const rack = rackRaw.match(/^(RZ)(\d+)$/i);
        const location = rack ? `Tank ${rack[1].toUpperCase()} · Rack ${rack[2]}` : rackRaw;
        const levelVal = Number.isInteger(box.level) && box.level > 0
          ? `Level ${box.level}`
          : (typeof box.level === 'string' && box.level.trim() ? `Level ${box.level.trim()}` : '');
        const batchVal = String(box.batch || '').trim();
        const captionText = [String(box.item || '').trim(), location, levelVal, batchVal].filter(Boolean).join(' · ');
        const caption = h('figcaption', {},
          h('span', {}, captionText),
          box.restricted ? h('span', { class: 'wiki-rag-box-warn' }, '⚠ Do not use') : null,
        );
        const grid = h('div', { class: 'wiki-rag-box-grid', 'aria-hidden': 'true' });
        for (let row = 0; row < 10; row++) {
          for (let column = 0; column < 10; column++) {
            const slot = column * 10 + row + 1;
            grid.append(h('span', { class: slots.has(slot) ? 'occupied' : '' }, String(slot)));
          }
        }
        const url = sanitizeSourceUrl(box.url);
        const source = url ? h('a', { href: url, target: '_blank', rel: 'noopener noreferrer' }, String(box.sheet || '').trim() || 'Source worksheet') : '';
        const details = h('p', {}, `Recorded slots ${sortedSlots.join(', ')}${box.restricted ? ' · Do not use' : ''}`);
        boxesEl.append(h('figure', { class: `wiki-rag-box${box.restricted ? ' restricted' : ''}` }, caption, grid, details, source));
      }
      boxesEl.hidden = !boxesEl.childElementCount;
    };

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
      const stick = isNearBottom();
      const rendered = renderMarkdown(rawText, { citations: false, cards: false, restrictLinks: true });
      if (rendered instanceof Node) bodyEl.replaceChildren(rendered);
      else bodyEl.textContent = String(rawText);
      if (stick) messagesEl.scrollTop = messagesEl.scrollHeight;
    };

    const finalize = (rawText, sources, msgId = '', { incomplete = false, error = '' } = {}) => {
      bodyEl.classList.remove('streaming');
      if (msgId) wrap.dataset.msgId = msgId;
      const hasText = !!String(rawText || '').trim();
      const isIncomplete = !!incomplete || !!error;

      if (isIncomplete) {
        wrap.classList.add('err');
        wrap.dataset.incomplete = 'true';
        const reason = String(error || 'Interrupted before completion.');
        if (hasText) {
          renderBody(rawText);
          noticeEl.replaceChildren(h('div', { class: 'warn-box' }, `⚠ Incomplete answer — ${reason}`));
          noticeEl.hidden = false;
        } else {
          bodyEl.replaceChildren(h('div', { class: 'err-box' }, reason));
          noticeEl.hidden = true;
        }

        const btns = [];
        if (hasText) {
          const getPartialMd = () => buildCitationMarkdown(rawText, sources);
          btns.push(h('button', {
            type: 'button',
            class: 'btn small',
            title: 'Copy the partial answer as Markdown (incomplete answers cannot be inserted directly into signed lab notes)',
            onclick: async () => {
              try {
                await navigator.clipboard.writeText(getPartialMd());
                toast('Copied partial Wiki answer as Markdown');
              } catch {
                toast('Clipboard write blocked by browser', true);
              }
            },
          }, '📋 Copy partial Markdown'));
        }
        if (msgId) {
          btns.push(h('button', {
            type: 'button',
            class: 'btn small danger',
            title: 'Delete this incomplete answer from the chat',
            onclick: () => deleteMessageById(msgId),
          }, '🗑 Delete'));
        }
        actionsEl.replaceChildren(...btns);
        actionsEl.hidden = btns.length === 0;
        messagesEl.scrollTop = messagesEl.scrollHeight;
        return;
      }

      if (!hasText) return;
      noticeEl.hidden = true;
      renderBody(rawText);
      const getCitedMd = () => buildCitationMarkdown(rawText, sources);

      const addBtn = h('button', {
        type: 'button',
        class: 'btn small lab-add-btn',
        title: 'Add this cited answer to a section of the current lab note entry (supports finalised amendments)',
        onclick: e => labAddMenu(e.currentTarget, getCitedMd, 'answer from AI Assist'),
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

      const btns = [addBtn, cursorBtn, copyBtn];
      if (msgId) {
        btns.push(h('button', {
          type: 'button',
          class: 'btn small danger',
          title: 'Delete this answer from the chat',
          onclick: () => deleteMessageById(msgId),
        }, '🗑 Delete'));
      }

      actionsEl.replaceChildren(...btns);
      actionsEl.hidden = false;
      messagesEl.scrollTop = messagesEl.scrollHeight;
    };

    if (existingMsg) {
      renderModel(existingMsg.model, existingMsg.autoModel, !!existingMsg.error && !existingMsg.content.trim());
      renderSources(existingMsg.sources || []);
      renderBoxes(existingMsg.inventoryBoxes);
      finalize(existingMsg.content, existingMsg.sources || [], existingMsg.id, {
        incomplete: !!existingMsg.incomplete,
        error: existingMsg.error || '',
      });
    }

    return { renderModel, renderSources, renderBoxes, renderBody, finalize, stopCursor: () => bodyEl.classList.remove('streaming') };
  }

  function renderActiveSession() {
    const sess = activeSession();
    messagesEl.replaceChildren();
    if (!sess.messages.length) {
      renderEmptyState();
      return;
    }
    for (const msg of sess.messages) {
      if (msg.role === 'user') appendUserBubble(msg);
      else createAssistantMessage(msg);
    }
    const flight = inFlightByNb.get(currentNbId());
    if (flight && flight.sessId === sess.id) {
      const pending = createAssistantMessage();
      flight.ui = pending;
      pending.renderModel(flight.model, flight.autoModel);
      if (flight.sources?.length) pending.renderSources(flight.sources);
      pending.renderBoxes(flight.inventoryBoxes);
      if (flight.rawAnswer) pending.renderBody(flight.rawAnswer);
    }
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  function onNotebookChange() {
    refreshPrivacy();
    renderSessionSelect();
    renderActiveSession();
    syncStreamingUi();
  }

  function clearNotebook(nbId) {
    const id = String(nbId || '').trim();
    if (!id) return;
    const flight = inFlightByNb.get(id);
    if (flight) {
      flight.abortCtrl?.abort();
      inFlightByNb.delete(id);
    }
    storesByNb.delete(id);
    const key = sessionsStorageKey(id);
    if (key && !WIKI_PAT_REQUESTED) {
      try { localStorage.removeItem(key); } catch { /* ignore */ }
    }
    syncStreamingUi();
  }

  function startNewChat() {
    if (isCurrentBusy()) { toast('Wait for the current answer to finish', true); return; }
    const nbId = currentNbId();
    const store = getStoreFor(nbId);
    const cur = activeSessionFor(store);
    if (!cur.messages.length) {
      inputEl.focus();
      toast('Already in a new empty chat');
      return;
    }
    const fresh = createEmptySession();
    store.sessions.unshift(fresh);
    store.activeId = fresh.id;
    saveSessionsForNotebook(nbId, store);
    renderSessionSelect();
    renderActiveSession();
    inputEl.focus();
  }

  function clearCurrentChat() {
    if (isCurrentBusy()) { toast('Wait for the current answer to finish', true); return; }
    const nbId = currentNbId();
    const store = getStoreFor(nbId);
    const sess = activeSessionFor(store);
    if (!sess.messages.length) return;
    if (!confirm('Clear all messages in this chat? (Other saved chats stay.)')) return;
    sess.messages = [];
    sess.title = 'New chat';
    sess.updated = Date.now();
    saveSessionsForNotebook(nbId, store);
    renderSessionSelect();
    renderActiveSession();
  }

  function deleteCurrentChat() {
    if (isCurrentBusy()) { toast('Wait for the current answer to finish', true); return; }
    const nbId = currentNbId();
    const store = getStoreFor(nbId);
    const sess = activeSessionFor(store);
    if (sess.messages.length && !confirm(`Delete "${sess.title}" and all its messages?`)) return;
    store.sessions = store.sessions.filter(s => s.id !== sess.id);
    if (!store.sessions.length) {
      store.sessions.push(createEmptySession());
    }
    store.activeId = store.sessions[0].id;
    saveSessionsForNotebook(nbId, store);
    renderSessionSelect();
    renderActiveSession();
  }

  async function sendQuery(rawQuery) {
    const query = String(rawQuery || '').trim();
    const originNbId = currentNbId();
    if (!query || !originNbId || inFlightByNb.has(originNbId) || (WIKI_PAT_REQUESTED && cfg.token && patUnverified)) return;

    const elmKey = String(elmApiKey?.() || '').trim();
    const effectiveModel = currentEffectiveModel(cfg.provider, cfg.model);
    const check = WIKI_PAT_REQUESTED && (!WIKI_MEMBER_PAT || !cfg.token)
      ? wikiPatRequest(cfg.token, effectiveModel, cfg.topK) : validateRagRequest({
      serverUrl: cfg.serverUrl,
      token: cfg.token,
      provider: cfg.provider,
      model: effectiveModel,
      elmKey,
      onCampusOnly: WIKI_MEMBER_PAT || !!onCampusOnly?.(),
      classifyModel,
      onCampusElmOrgs: serverModels.onCampusElmOrgs,
    });
    if (!check.ok) {
      settingsPanel.hidden = false;
      toast(check.reason, true, 5000);
      return;
    }

    const originStore = getStoreFor(originNbId);
    const originSess = activeSessionFor(originStore);
    const priorHistory = sessionToHistory(originSess, 10);
    const userMsg = { id: makeId('m'), role: 'user', content: query, t: Date.now() };
    originSess.messages.push(userMsg);
    if (originSess.messages.filter(m => m.role === 'user').length === 1) {
      originSess.title = makeSessionTitle(query);
    }
    originSess.updated = Date.now();
    saveSessionsForNotebook(originNbId, originStore);
    renderSessionSelect();

    appendUserBubble(userMsg);
    inputEl.value = '';
    const abortCtrl = new AbortController();
    const ui = createAssistantMessage();
    const fallbackModel = check.model === AUTO_MODEL_VALUE
      ? ''
      : check.model || (check.provider === 'elm' ? serverModels.defaultElm : serverModels.defaultLocal);
    const flight = { abortCtrl, sessId: originSess.id, ui, rawAnswer: '', sources: [], inventoryBoxes: [], model: '', autoModel: false };
    inFlightByNb.set(originNbId, flight);
    syncStreamingUi();

    const isViewingOrigin = () => currentNbId() === originNbId && activeSessionFor(getStoreFor(originNbId)).id === originSess.id;

    const payload = {
      query,
      history: priorHistory,
      provider: check.provider,
      model: check.model,
      on_campus_only: WIKI_MEMBER_PAT || !!onCampusOnly?.(),
    };
    if (Number.isInteger(check.topK)) payload.top_k = check.topK;
    if (check.provider === 'elm') payload.elm_api_key = elmKey;

    let rawAnswer = '';
    let sources = [];
    let streamError = '';
    let sawDone = false;
    let aborted = false;
    let rafId = 0;

    const scheduleRender = () => {
      if (rafId || !isViewingOrigin()) return;
      rafId = requestAnimationFrame(() => {
        rafId = 0;
        if (isViewingOrigin()) flight.ui?.renderBody(rawAnswer);
      });
    };

    const handleEvents = events => {
      for (const ev of events) {
        if (ev.type === 'sources') {
          sources = Array.isArray(ev.sources) ? ev.sources : [];
          flight.sources = sources;
          flight.inventoryBoxes = Array.isArray(ev.inventory_boxes) ? ev.inventory_boxes : [];
          flight.model = typeof ev.model === 'string' ? ev.model.trim() : fallbackModel;
          flight.autoModel = ev.auto_model === true;
          if (isViewingOrigin()) {
            flight.ui?.renderSources(sources);
            flight.ui?.renderBoxes(flight.inventoryBoxes);
            flight.ui?.renderModel(flight.model, flight.autoModel);
          }
        } else if (ev.type === 'token') {
          rawAnswer += String(ev.content || '');
          flight.rawAnswer = rawAnswer;
          scheduleRender();
        } else if (ev.type === 'error') {
          streamError = String(ev.message || 'Server error');
        } else if (ev.type === 'done') {
          sawDone = true;
        }
      }
    };

    const persistOutcome = ({ incomplete, error }) => {
      // Do not recreate storage if the originating notebook was deleted/closed mid-flight
      if (storesByNb.get(originNbId) !== originStore) return;
      const asstMsg = {
        id: makeId('m'),
        role: 'assistant',
        content: rawAnswer,
        sources,
        inventoryBoxes: flight.inventoryBoxes,
        model: flight.model || (rawAnswer.trim() ? fallbackModel : ''),
        autoModel: flight.autoModel,
        provider: check.provider,
        incomplete: !!incomplete,
        error: String(error || ''),
        t: Date.now(),
      };
      originSess.messages.push(asstMsg);
      originSess.updated = Date.now();
      saveSessionsForNotebook(originNbId, originStore);
      if (isViewingOrigin()) {
        renderSessionSelect();
        flight.ui?.renderModel(asstMsg.model, asstMsg.autoModel, !!asstMsg.error && !rawAnswer.trim());
        flight.ui?.finalize(rawAnswer, sources, asstMsg.id, { incomplete: asstMsg.incomplete, error: asstMsg.error });
      }
    };

    try {
      const res = await fetch(wikiApiUrl(check.url, 'chat'), {
        method: 'POST',
        ...(WIKI_PAT_REQUESTED && { redirect: 'error', cache: 'no-store' }),
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${check.token}`,
        },
        body: JSON.stringify(payload),
        signal: abortCtrl.signal,
      });

      if (!res.ok) {
        if (WIKI_PAT_REQUESTED && check.token === cfg.token) {
          const failure = await wikiPatFailure(res.clone(), 'Wiki search');
          if (failure && check.token === cfg.token) {
            handleActivePatFailure(check.token, failure);
            throw new Error(failure.message);
          }
        }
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

      const isComplete = sawDone && !streamError && !aborted && !!rawAnswer.trim();
      if (isComplete) {
        persistOutcome({ incomplete: false, error: '' });
      } else {
        const reason = streamError
          || (!sawDone ? 'Stream ended before completion.' : 'No response received from the Lab Wiki RAG server.');
        persistOutcome({ incomplete: true, error: reason });
      }
    } catch (err) {
      if (rafId) { cancelAnimationFrame(rafId); rafId = 0; }
      if (err?.name === 'AbortError') {
        aborted = true;
        persistOutcome({ incomplete: true, error: 'Stopped before completion.' });
      } else {
        persistOutcome({ incomplete: true, error: err?.message || 'Failed to contact the Lab Wiki RAG server.' });
      }
    } finally {
      if (inFlightByNb.get(originNbId) === flight) inFlightByNb.delete(originNbId);
      if (isViewingOrigin()) flight.ui?.stopCursor();
      syncStreamingUi();
      if (isViewingOrigin()) inputEl.focus();
    }
  }

  // ---- Wire events ----
  populateSettings();
  renderSessionSelect();
  renderActiveSession();
  refreshPrivacy();
  syncStreamingUi();

  closeBtn.addEventListener('click', close);
  settingsToggleBtn.addEventListener('click', () => {
    settingsPanel.hidden = !settingsPanel.hidden;
    if (!settingsPanel.hidden) {
      patUi?.update(!!cfg.token, { unverified: patUnverified });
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

  sessionSelect?.addEventListener('change', () => {
    if (isCurrentBusy()) return;
    const nbId = currentNbId();
    const store = getStoreFor(nbId);
    store.activeId = sessionSelect.value;
    saveSessionsForNotebook(nbId, store);
    renderActiveSession();
  });
  newChatBtn?.addEventListener('click', startNewChat);
  deleteChatBtn?.addEventListener('click', deleteCurrentChat);

  cfgSaveBtn.addEventListener('click', async () => {
    const chosenModel = cfgModelSelect && cfgModelSelect.value !== CUSTOM_MODEL_VALUE
      ? cfgModelSelect.value
      : cfgModel.value.trim();
    if (WIKI_PAT_REQUESTED) {
      if (!WIKI_PAT_AVAILABLE) return;
      const provider = WIKI_MEMBER_PAT && cfgProvider.value === 'elm' ? 'elm' : 'local';
      const pat = cfgToken.value.trim();
      cfgToken.value = '';
      // If a verified PAT is already active and the token field was left blank, update model
      // preferences without wiping the active session.
      if (!pat && cfg.token) {
        if (patUnverified) {
          cfgSaveBtn.disabled = true;
          const epoch = patEpoch;
          await checkHealth();
          if (epoch === patEpoch) cfgSaveBtn.disabled = false;
          return;
        }
        cfg = { ...cfg, provider, model: chosenModel };
        syncAllModelSelects();
        settingsPanel.hidden = true;
        toast('Lab Wiki RAG settings updated');
        return;
      }
      const prevToken = cfg.token;
      const hadActiveToken = !!prevToken;
      if (!hadActiveToken) expirePatSession();
      const opEpoch = ++patEpoch;
      if (hadActiveToken && pat === prevToken) {
        recheckingPat = prevToken;
        healthRequest += 1;
        clearTimeout(healthTimer);
        patUnverified = true;
        syncStreamingUi();
      }
      cfgSaveBtn.disabled = true;
      setStatus('Verifying wiki PAT…');
      try {
        const { token: verifiedToken, health } = await exchangeWikiPat(pat);
        if (opEpoch !== patEpoch) return;
        if (patAccountChanged(patAccount, health.pat_account, prevToken, verifiedToken)) resetPatChats();
        patAccount = health.pat_account || '';
        cfg = { ...cfg, token: verifiedToken, provider, model: chosenModel };
        patAlert.hidden = true;
        patAlert.textContent = '';
        patUi?.update(true);
        settingsPanel.hidden = true;
        toast(hadActiveToken ? 'Wiki PAT replaced and verified' : 'Wiki PAT verified');
        await checkHealth(false, false, health);
      } catch (err) {
        if (opEpoch !== patEpoch) return;
        if (hadActiveToken) {
          if (pat === prevToken) {
            handleActivePatFailure(prevToken, { rejected: err.patRejected === true, message: err.message });
            toast(err.message, true, 5000);
            return;
          }
          setStatus(patUnverified ? 'Wiki verification needed' : 'Connected', patUnverified ? 'err' : 'ok');
          toast(`Replacement PAT failed: ${err.message} (previous PAT kept)`, true, 5000);
        } else {
          expirePatSession(err.message);
          toast(err.message, true);
        }
      } finally {
        if (opEpoch === patEpoch) {
          recheckingPat = '';
          cfgSaveBtn.disabled = false;
        }
        syncStreamingUi();
      }
      return;
    }
    const norm = normalizeServerUrl(cfgUrl.value);
    if (!norm.ok) { toast(norm.error, true); return; }
    if (cfg.serverUrl !== norm.url || cfg.token !== cfgToken.value.trim()) {
      serverModels.localAuto = false;
      serverModels.healthChecked = false;
      serverModels.onCampusElmOrgs = null;
    }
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
  stopBtn.addEventListener('click', () => inFlightByNb.get(currentNbId())?.abortCtrl?.abort());
  clearBtn.addEventListener('click', clearCurrentChat);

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

  return { open, close, toggle, isOpen, refreshPrivacy, onNotebookChange, clearNotebook, checkHealth, sendQuery };
}
