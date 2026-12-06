// Core Lab Wiki RAG protocol, model metadata, validation, SSE parsing, and persistence.
// Pure logic is decoupled from DOM so it can be unit-tested directly in Node.
// Compatible with Thistle Notebook's server/rag-backend/rag_server.py and js/rag.js.

export const DEFAULT_RAG_URL = 'https://lab-wiki-rag.tagawa-lab.org';
export const ELM_BASE_URL = 'https://elm.edina.ac.uk/api/v1';
export const DEFAULT_TOP_K = 16;

// Shared keys with Thistle Notebook so configuration carries over on actinomycetes.github.io.
export const CFG_KEY = 'tn.wikiRag';
export const TOKEN_KEY = 'tn.wikiRagToken';
// Mobile-only keys so standalone chats and optional ELM keys stay cleanly isolated.
export const MOBILE_PREFS_KEY = 'tn.mobileRagPrefs';
export const ELM_KEY_STORAGE = 'tn.mobileElmKey';
export const SESSIONS_KEY = 'tn.wikiRagSessions:mobile';
export const MAX_SESSIONS = 50;

export const CUSTOM_MODEL_VALUE = '__custom__';
export const AUTO_MODEL_VALUE = 'auto';
export const DEFAULT_ELM_MODEL = 'Qwen/Qwen3.5-397B-A17B-FP8';

export const CURATED_ELM_MODELS = [
  'Qwen/Qwen3.5-397B-A17B-FP8',
  'mistralai/Mistral-Small-4-119B-2603',
  'meta-llama/Llama-3.3-70B-Instruct',
  'gpt-4o',
  'gpt-4o-mini',
];

// Plain-English labels for local Ollama chat models (mirrors Thistle Notebook js/rag.js).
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

export const CAMPUS_ELM_ORGS = new Set([
  'qwen',
  'meta-llama',
  'mistralai',
  'utter-project',
  'deepseek-ai',
  'google',
  'microsoft',
]);

export function normalizeCampusElmOrgs(orgs) {
  if (orgs instanceof Set) {
    return new Set([...orgs].map(o => String(o || '').trim().toLowerCase()).filter(Boolean));
  }
  if (!Array.isArray(orgs)) return null;
  return new Set(orgs.map(o => String(o || '').trim().toLowerCase()).filter(Boolean));
}

export function qwenPriority(id) {
  const s = String(id || '').trim();
  if (s === DEFAULT_ELM_MODEL) return 2;
  if (/^qwen\//i.test(s)) return 1;
  return 0;
}

export function isLocalCloudModel(id) {
  return /(?::|-)cloud\b/i.test(String(id || '').trim());
}

export function classifyElmModel(id, onCampusElmOrgs = null) {
  const s = String(id || '').trim();
  const low = s.toLowerCase();
  const slash = s.indexOf('/');
  const org = slash > 0 ? low.slice(0, slash) : '';
  const name = slash > 0 ? low.slice(slash + 1) : low;
  const orgSet = normalizeCampusElmOrgs(onCampusElmOrgs) ?? CAMPUS_ELM_ORGS;
  const local = slash > 0 && !!name && orgSet.has(org) && !isLocalCloudModel(name);
  let kind = 'chat';
  if (low.includes('embed')) kind = 'embedding';
  else if (/whisper|transcribe/.test(low)) kind = 'transcription';
  else if (/tts|dall-e|gpt-image|-audio|realtime/.test(low)) kind = 'other';
  else if (/moderation|safety|guard/.test(low)) kind = 'moderation';
  else if (/^(babbage|davinci)|^gpt-3\.5-turbo-instruct/.test(low)) kind = 'other';
  return { id: s, local, kind };
}

function isCampusElmByPolicy(id, { classifyModel = classifyElmModel, onCampusElmOrgs = null } = {}) {
  const serverSet = normalizeCampusElmOrgs(onCampusElmOrgs);
  if (serverSet !== null) return classifyElmModel(id, serverSet).local;
  return typeof classifyModel === 'function' ? !!classifyModel(id)?.local : classifyElmModel(id).local;
}

function pickDefaultElmModel(sortedIds, { defaultElmModel = DEFAULT_ELM_MODEL, onCampusOnly = false, isLocalFn }) {
  const enabled = sortedIds.filter(id => !onCampusOnly || isLocalFn(id));
  if (!enabled.length) return sortedIds[0] || '';
  return enabled.find(id => id === DEFAULT_ELM_MODEL)
    || enabled.find(id => isLocalFn(id) && qwenPriority(id) > 0)
    || enabled.find(id => id === defaultElmModel && isLocalFn(id))
    || enabled.find(id => isLocalFn(id))
    || enabled.find(id => id === defaultElmModel)
    || enabled[0];
}

export function localModelDisplayName(model) {
  const s = String(model || '').trim();
  if (!s) return '';
  if (s === AUTO_MODEL_VALUE) return 'Auto';
  const gemma = s.match(/^gemma4:(12b|26b)(?:-|$)/i);
  if (gemma) return `Gemma 4 ${gemma[1].toUpperCase()}`;
  if (/^gemma4(?::latest)?$/i.test(s)) return 'Gemma 4';
  const qwen = s.match(/^qwen2\.5:(3b|7b|14b)$/i);
  if (qwen) return `Qwen 2.5 ${qwen[1].toUpperCase()}`;
  if (/^phi4(?::(?:14b|latest))?$/i.test(s)) return 'Phi-4 14B';
  // For ELM org/name models, show a compact readable name when needed
  const slash = s.indexOf('/');
  if (slash > 0) return s.slice(slash + 1);
  return s;
}

export function localModelDescription(modelId) {
  const id = String(modelId || '').trim();
  const low = id.toLowerCase();
  const baseKey = low.replace(/:latest$/, '');
  const familyTag = baseKey.match(/^gemma4:(?:12b|26b)(?=-)/)?.[0];
  return LOCAL_MODEL_DESCRIPTIONS[low]
    || LOCAL_MODEL_DESCRIPTIONS[baseKey]
    || LOCAL_MODEL_DESCRIPTIONS[familyTag]
    || 'Local Ollama';
}

export function formatLocalModelLabel(modelId, defaultLocalModel = '') {
  const id = String(modelId || '').trim();
  const desc = isLocalCloudModel(id) ? 'External cloud — blocked in on-campus mode' : localModelDescription(id);
  const isDefault = !!defaultLocalModel && id === defaultLocalModel;
  return isDefault ? `${id} (${desc} · Server default)` : `${id} (${desc})`;
}

export function formatElmModelLabel(modelId, defaultElmModel = '', classifyModel = classifyElmModel, onCampusElmOrgs = null) {
  const id = String(modelId || '').trim();
  const isLocal = isCampusElmByPolicy(id, { classifyModel, onCampusElmOrgs });
  const residency = isLocal
    ? 'University-hosted — allowed on-campus only'
    : 'External cloud — blocked in on-campus mode';
  const isDefault = !!defaultElmModel && id === defaultElmModel;
  return isDefault ? `${id} (${residency} · Server default)` : `${id} (${residency})`;
}

export function formatModelPillLabel({
  provider = 'local',
  model = '',
  onCampusElmOrgs = null,
  classifyModel = classifyElmModel,
} = {}) {
  const effective = String(model || '').trim();
  if (!effective) return 'Model';
  if (effective === AUTO_MODEL_VALUE) return '✦ Auto';
  if (provider === 'elm') {
    const local = isCampusElmByPolicy(effective, { classifyModel, onCampusElmOrgs });
    return `${local ? '🏛 ' : '☁ '}${localModelDisplayName(effective)}`;
  }
  return `${isLocalCloudModel(effective) ? '☁ ' : ''}${localModelDisplayName(effective)}`;
}

export function buildModelOptions({
  provider = 'local',
  localModels = [],
  elmModels = [],
  defaultLocalModel = 'qwen2.5:7b',
  defaultElmModel = DEFAULT_ELM_MODEL,
  onCampusOnly = false,
  localAuto = false,
  classifyModel = classifyElmModel,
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
    const isLocalFn = id => isCampusElmByPolicy(id, { classifyModel, onCampusElmOrgs });
    const sorted = raw
      .map(id => String(id || '').trim())
      .filter(id => id && !seen.has(id) && seen.add(id))
      .sort((a, b) => (Number(isLocalFn(b)) - Number(isLocalFn(a))) || (qwenPriority(b) - qwenPriority(a)));
    const effectiveDefault = pickDefaultElmModel(sorted, { defaultElmModel, onCampusOnly, isLocalFn });
    for (const id of sorted) {
      const local = isLocalFn(id);
      const isDefault = !!effectiveDefault && id === effectiveDefault;
      options.push({
        value: id,
        title: localModelDisplayName(id),
        subtitle: (local ? '🏛 University-hosted' : '☁ External cloud') + (isDefault ? ' · Server default' : ''),
        label: formatElmModelLabel(id, effectiveDefault, classifyModel, onCampusElmOrgs),
        disabled: !!onCampusOnly && !local,
        residency: local ? 'campus' : 'cloud',
        isDefault,
      });
    }
  } else {
    if (localAuto) {
      options.push({
        value: AUTO_MODEL_VALUE,
        title: 'Auto',
        subtitle: 'Match local model to the question',
        label: 'Auto · Match model to the question',
        disabled: false,
        residency: 'local',
        isDefault: false,
      });
    }
    const raw = [...(Array.isArray(localModels) ? localModels : [])];
    if (defaultLocalModel && !raw.includes(defaultLocalModel)) raw.unshift(defaultLocalModel);
    const sorted = raw
      .map(x => String(x || '').trim())
      .filter(id => id && id !== AUTO_MODEL_VALUE && !seen.has(id) && seen.add(id))
      .sort((a, b) => Number(isLocalCloudModel(a)) - Number(isLocalCloudModel(b)));
    for (const id of sorted) {
      const cloud = isLocalCloudModel(id);
      const isDefault = !!defaultLocalModel && id === defaultLocalModel;
      const desc = cloud ? '☁ External cloud' : localModelDescription(id);
      options.push({
        value: id,
        title: localModelDisplayName(id),
        subtitle: desc + (isDefault ? ' · Server default' : ''),
        label: formatLocalModelLabel(id, defaultLocalModel),
        disabled: !!onCampusOnly && cloud,
        residency: cloud ? 'cloud' : 'local',
        isDefault,
      });
    }
  }

  options.push({
    value: CUSTOM_MODEL_VALUE,
    title: 'Custom model ID…',
    subtitle: 'Enter an exact model tag in Settings',
    label: 'Custom model ID…',
    disabled: false,
    residency: provider === 'elm' ? 'elm' : 'local',
    isDefault: false,
  });
  return options;
}

export function normalizeTaggedGemmaModel(currentModel, localModels, localAuto = false) {
  const m = String(currentModel || '').trim();
  const low = m.toLowerCase();
  if (!/^gemma4:(12b|26b)$/i.test(m) || !Array.isArray(localModels)) {
    return null;
  }
  if (localModels.some(tag => String(tag || '').trim().toLowerCase() === low)) {
    return null;
  }
  const matchingTag = localModels.filter(tag => String(tag || '').trim().toLowerCase().startsWith(`${low}-`));
  if (matchingTag.length === 1) return matchingTag[0];
  return localAuto ? AUTO_MODEL_VALUE : '';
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

export function normalizeInventoryBoxes(boxes = []) {
  const out = [];
  for (const box of Array.isArray(boxes) ? boxes : []) {
    if (!box || !Array.isArray(box.slots)) continue;
    const slots = [...new Set(box.slots.filter(s => Number.isInteger(s) && s >= 1 && s <= 100))].sort((a, b) => a - b);
    if (!slots.length) continue;
    const rackRaw = String(box.rack || '').trim();
    const rackMatch = rackRaw.match(/^(RZ)(\d+)$/i);
    const location = rackMatch ? `Tank ${rackMatch[1].toUpperCase()} · Rack ${rackMatch[2]}` : rackRaw;
    const rawLevel = box.level;
    const level = Number.isInteger(rawLevel) && rawLevel > 0
      ? rawLevel
      : (typeof rawLevel === 'string' && rawLevel.trim() ? rawLevel.trim() : '');
    out.push({
      item: String(box.item || '').trim(),
      rack: rackRaw,
      location,
      level,
      batch: String(box.batch || '').trim(),
      sheet: String(box.sheet || '').trim() || 'Source worksheet',
      url: sanitizeSourceUrl(box.url),
      restricted: !!box.restricted,
      slots,
    });
  }
  return out;
}

export function dedupeSources(sources = []) {
  const seen = new Set();
  const out = [];
  for (const src of Array.isArray(sources) ? sources : []) {
    const title = String(src?.title || 'Wiki Page').trim() || 'Wiki Page';
    const section = String(src?.section || '').trim();
    const url = sanitizeSourceUrl(src?.url);
    const key = `${title}|${section}|${url}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const label = section && section.toLowerCase() !== 'overview' ? `${title} · ${section}` : title;
    out.push({ title, section, url, label });
  }
  return out;
}

function escapeMdLinkText(text) {
  return String(text || 'Wiki Page').replace(/[\[\]\\]/g, '\\$&').replace(/\r?\n/g, ' ');
}

function escapeMdLinkUrl(url) {
  return String(url || '').replace(/\(/g, '%28').replace(/\)/g, '%29');
}

export function buildCitationMarkdown(answer, sources = []) {
  const body = String(answer || '').trim();
  const refs = dedupeSources(sources).map(src => {
    const label = src.section && src.section.toLowerCase() !== 'overview'
      ? `${src.title} (${src.section})`
      : src.title;
    return src.url ? `[${escapeMdLinkText(label)}](${escapeMdLinkUrl(src.url)})` : escapeMdLinkText(label);
  });
  if (!refs.length) return body;
  const citeLine = `> **Lab Wiki sources:** ${refs.join(' · ')}`;
  return body ? `${body}\n\n${citeLine}` : citeLine;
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

export function normalizeTopK(raw, fallback = DEFAULT_TOP_K) {
  const n = Number(raw);
  if (!Number.isFinite(n)) return fallback;
  return Math.max(1, Math.min(20, Math.round(n)));
}

export function validateHeaderSecret(raw, label = 'API key') {
  const s = String(raw || '').trim();
  if (!s) return { ok: false, value: '', error: `Enter your ${label} in Settings first.` };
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
      error: `${label} contains a non-ASCII character ('${ch}', U+${code}) that cannot be sent in an HTTP Authorization header. Please paste only the key itself (not copied chat text or a masked preview).`,
    };
  }
  return { ok: true, value: s, error: '' };
}

export function validateRagRequest({
  serverUrl,
  token,
  provider = 'local',
  model = '',
  elmKey = '',
  topK = DEFAULT_TOP_K,
  onCampusOnly = false,
  classifyModel = classifyElmModel,
  onCampusElmOrgs = null,
}) {
  const norm = normalizeServerUrl(serverUrl);
  if (!norm.ok) return { ok: false, reason: norm.error };
  const tokCheck = validateHeaderSecret(token, 'Lab access token');
  if (!tokCheck.ok) return { ok: false, reason: tokCheck.error };
  const prov = provider === 'elm' ? 'elm' : 'local';
  const mod = String(model || '').trim();
  if (prov === 'local' && onCampusOnly && mod && isLocalCloudModel(mod)) {
    return {
      ok: false,
      reason: 'On-campus only mode is enabled. External cloud Ollama models (e.g. :cloud) are blocked; choose a local Ollama model.',
    };
  }
  if (prov === 'elm') {
    const elmCheck = validateHeaderSecret(elmKey, 'ELM API key');
    if (!elmCheck.ok) {
      return {
        ok: false,
        reason: elmCheck.error + ' Or switch the inference backend to Local LLM (Ollama).',
      };
    }
    if (onCampusOnly) {
      const isLocalModel = !!mod && isCampusElmByPolicy(mod, { classifyModel, onCampusElmOrgs });
      if (!isLocalModel) {
        return {
          ok: false,
          reason: 'On-campus only mode is enabled. Choose Local LLM (Ollama) or a University-hosted ELM model (org/name, e.g. Qwen/Qwen3.5-397B-A17B-FP8).',
        };
      }
    }
  }
  return {
    ok: true,
    url: norm.url,
    token: tokCheck.value,
    provider: prov,
    model: mod || null,
    topK: normalizeTopK(topK),
  };
}

// ---- Session management ----

export function makeId(prefix = 'rag') {
  return `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`;
}

export function makeSessionTitle(text) {
  const clean = String(text || '').replace(/\s+/g, ' ').trim();
  if (!clean) return 'New chat';
  return clean.length > 52 ? `${clean.slice(0, 51).trimEnd()}…` : clean;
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

export function loadSessions(storage = globalThis.localStorage, key = SESSIONS_KEY) {
  if (storage && key) {
    try {
      const raw = JSON.parse(storage.getItem(key) || 'null');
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

export function saveSessions(store, storage = globalThis.localStorage, key = SESSIONS_KEY) {
  if (!storage || !key || !store) return;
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
      storage.setItem(key, JSON.stringify(store));
      return;
    } catch {
      const dropIdx = [...store.sessions].reverse().findIndex(s => s.id !== store.activeId);
      if (dropIdx < 0) return;
      store.sessions.splice(store.sessions.length - 1 - dropIdx, 1);
    }
  }
}

// ---- Config & token storage ----

export function loadConfig(local = globalThis.localStorage, session = globalThis.sessionStorage) {
  const defaults = {
    serverUrl: DEFAULT_RAG_URL,
    provider: 'local',
    model: '',
    rememberToken: false,
    rememberElmKey: false,
    onCampusOnly: false,
    topK: DEFAULT_TOP_K,
  };
  let cfg = { ...defaults };
  try {
    const saved = JSON.parse(local?.getItem(CFG_KEY) || '{}');
    if (saved && typeof saved === 'object') cfg = { ...cfg, ...saved };
  } catch { /* ignore */ }
  try {
    const mobilePrefs = JSON.parse(local?.getItem(MOBILE_PREFS_KEY) || '{}');
    if (mobilePrefs && typeof mobilePrefs === 'object') {
      if (typeof mobilePrefs.onCampusOnly === 'boolean') cfg.onCampusOnly = mobilePrefs.onCampusOnly;
      if (typeof mobilePrefs.rememberElmKey === 'boolean') cfg.rememberElmKey = mobilePrefs.rememberElmKey;
      if (mobilePrefs.topK != null) cfg.topK = normalizeTopK(mobilePrefs.topK);
    }
  } catch { /* ignore */ }

  let token = '';
  try { token = session?.getItem(TOKEN_KEY) || ''; } catch { /* ignore */ }
  if (!token) {
    try {
      const persisted = local?.getItem(TOKEN_KEY) || '';
      if (persisted) { token = persisted; cfg.rememberToken = true; }
    } catch { /* ignore */ }
  }

  let elmKey = '';
  try { elmKey = session?.getItem(ELM_KEY_STORAGE) || ''; } catch { /* ignore */ }
  if (!elmKey) {
    try {
      const persisted = local?.getItem(ELM_KEY_STORAGE) || '';
      if (persisted) { elmKey = persisted; cfg.rememberElmKey = true; }
    } catch { /* ignore */ }
  }

  return { ...cfg, token, elmKey };
}

export function saveConfig(cfg, local = globalThis.localStorage, session = globalThis.sessionStorage) {
  const shared = {
    serverUrl: cfg.serverUrl,
    provider: cfg.provider === 'elm' ? 'elm' : 'local',
    model: cfg.model || '',
    rememberToken: !!cfg.rememberToken,
  };
  const mobilePrefs = {
    onCampusOnly: !!cfg.onCampusOnly,
    rememberElmKey: !!cfg.rememberElmKey,
    topK: normalizeTopK(cfg.topK),
  };
  try { local?.setItem(CFG_KEY, JSON.stringify(shared)); } catch { /* ignore */ }
  try { local?.setItem(MOBILE_PREFS_KEY, JSON.stringify(mobilePrefs)); } catch { /* ignore */ }

  try {
    if (cfg.token) session?.setItem(TOKEN_KEY, cfg.token);
    else session?.removeItem(TOKEN_KEY);
  } catch { /* ignore */ }
  try {
    if (cfg.rememberToken && cfg.token) local?.setItem(TOKEN_KEY, cfg.token);
    else local?.removeItem(TOKEN_KEY);
  } catch { /* ignore */ }

  try {
    if (cfg.elmKey) session?.setItem(ELM_KEY_STORAGE, cfg.elmKey);
    else session?.removeItem(ELM_KEY_STORAGE);
  } catch { /* ignore */ }
  try {
    if (cfg.rememberElmKey && cfg.elmKey) local?.setItem(ELM_KEY_STORAGE, cfg.elmKey);
    else local?.removeItem(ELM_KEY_STORAGE);
  } catch { /* ignore */ }
}

export async function testElmKey(elmKey, fetchFn = globalThis.fetch, onCampusElmOrgs = null) {
  const check = validateHeaderSecret(elmKey, 'ELM API key');
  if (!check.ok) return { ok: false, models: [], error: check.error };
  if (typeof fetchFn !== 'function') return { ok: false, models: [], error: 'Fetch unavailable.' };
  try {
    const res = await fetchFn(`${ELM_BASE_URL}/models`, {
      method: 'GET',
      headers: { Authorization: `Bearer ${check.value}` },
    });
    if (!res.ok) {
      return {
        ok: false,
        models: [],
        error: res.status === 401
          ? 'ELM rejected this API key (HTTP 401).'
          : `ELM returned HTTP ${res.status}.`,
      };
    }
    const data = await res.json();
    const models = (data?.data || [])
      .map(m => classifyElmModel(m?.id, onCampusElmOrgs))
      .filter(m => m.id && m.kind === 'chat')
      .sort((a, b) => (Number(b.local) - Number(a.local)) || (qwenPriority(b.id) - qwenPriority(a.id)) || a.id.localeCompare(b.id))
      .map(m => m.id);
    return { ok: true, models, error: '' };
  } catch {
    return {
      ok: false,
      models: [],
      error: 'Could not reach ELM from this browser (or ELM rejected the key). Check your ELM key and University network/VPN.',
    };
  }
}

export async function fetchElmChatModels(elmKey, fetchFn = globalThis.fetch, onCampusElmOrgs = null) {
  const res = await testElmKey(elmKey, fetchFn, onCampusElmOrgs);
  return res.ok ? res.models : [];
}
