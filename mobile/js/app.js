// Thistle Wiki Assist — Mobile & iPad controller for Lab Wiki RAG chat.

import { APP_NAME, APP_VERSION } from './version.js';
import {
  $, $$, h, toast, copyText, maskSecret, IS_COARSE_POINTER, formatRelativeDay, formatTimeShort,
} from './util.js';
import { renderMarkdown } from './md.js';
import {
  WIKI_MEMBER_PAT,
  WIKI_PAT_AVAILABLE,
  WIKI_PAT_INSTRUCTION,
  WIKI_PAT_PERSISTABLE,
  WIKI_PAT_REQUESTED,
  WIKI_PAT_STORAGE_KEY,
  WIKI_STATUS_POLL_MS,
  clearRememberedPatState,
  exchangeWikiPat,
  readVerifiedPatHealth,
  loadPatPrefsSync,
  loadRememberedPatStateAsync,
  loadRememberedPatStateSync,
  patAccountChanged,
  wikiPatFailure,
  preparePatFields,
  savePatPrefs,
  saveRememberedPatState,
  wikiApiUrl,
  wikiPatRequest,
  wikiPatServer,
} from './wiki-pat-pilot.js';
import {
  AUTO_MODEL_VALUE,
  CUSTOM_MODEL_VALUE,
  DEFAULT_ELM_MODEL,
  buildCitationMarkdown,
  buildModelOptions,
  classifyElmModel,
  createEmptySession,
  dedupeSources,
  deleteMessageFromSession,
  fetchElmChatModels,
  flushSseBuffer,
  formatModelPillLabel,
  loadConfig,
  loadSessions,
  localModelDisplayName,
  makeId,
  makeSessionTitle,
  normalizeServerUrl,
  normalizeCampusElmOrgs,
  normalizeInventoryBoxes,
  normalizeTaggedGemmaModel,
  normalizeTopK,
  parseSseLines,
  saveConfig as storeConfig,
  saveSessions as storeSessions,
  sessionToHistory,
  testElmKey,
  validateHeaderSecret,
  validateRagRequest,
} from './rag-core.js';

const THEME_KEY = 'tn.theme';
const INITIAL_VISIBLE_SOURCES = 2;
const STARTER_PROMPTS = [
  {
    emoji: '🧫',
    title: 'Find cell or strain stock',
    sub: 'Cell lines, liquid nitrogen stocks, or strains',
    draft: 'Show the full stock database entry and storage locations for ',
  },
  {
    emoji: '🧬',
    title: 'Look up a plasmid',
    sub: 'Resistance marker, backbone, and box number',
    draft: 'Show the full database entry, resistance marker, and storage location of plasmid ',
  },
  {
    emoji: '🧪',
    title: 'Lab protocol summary',
    sub: 'Step-by-step concentrations and incubations',
    draft: 'Summarise our lab protocol for ',
  },
  {
    emoji: '⚖️',
    title: 'Compare or calculate',
    sub: 'Buffers, media recipes, or protocol variants',
    draft: 'Compare our lab protocols or recipes for ',
  },
];

// Set document title from script as well (WebKit / Orion favicon consistency).
document.title = `${APP_NAME} v${APP_VERSION} (Beta)`;

// ---- App State ----
const initialRememberedPat = WIKI_PAT_PERSISTABLE ? loadRememberedPatStateSync() : null;
const initialPatPrefs = initialRememberedPat ? loadPatPrefsSync() : null;
let cfg = WIKI_PAT_REQUESTED
  ? {
    ...loadConfig(null, null),
    serverUrl: wikiPatServer,
    topK: initialPatPrefs?.topK ?? 5,
    ...(initialRememberedPat ? {
      token: initialRememberedPat.token,
      elmKey: initialRememberedPat.elmKey,
      rememberToken: initialRememberedPat.rememberToken,
      rememberElmKey: initialRememberedPat.rememberElmKey,
      provider: initialPatPrefs?.provider || (initialRememberedPat.elmKey ? 'elm' : 'local'),
      model: initialPatPrefs?.model || '',
    } : {}),
  }
  : loadConfig();
let store = WIKI_PAT_REQUESTED ? loadSessions(null) : loadSessions();
// Separate preference writes from credential writes: model/topK updates never rewrite PAT or ELM secrets.
const saveConfig = value => {
  if (WIKI_PAT_REQUESTED) {
    if (WIKI_PAT_PERSISTABLE && (value.rememberToken || value.rememberElmKey)) {
      savePatPrefs({ provider: value.provider, model: value.model, topK: value.topK });
    }
    return;
  }
  storeConfig(value);
};
const saveSessions = value => { if (!WIKI_PAT_REQUESTED) storeSessions(value); };
let elmModels = [];
let serverModels = {
  defaultLocal: '',
  defaultElm: DEFAULT_ELM_MODEL,
  onCampusElmOrgs: null,
  localModels: [],
  localAuto: false,
  healthChecked: false,
  autoComplex: '',
};
let inFlight = null; // { abortCtrl, sessId, ui, rawAnswer, sources, model, autoModel }
let healthTimer = 0;
let healthRequest = 0;
let patUnverified = true;
let resumeCheck = null;
let searchFilter = '';
let userNearBottom = true;
let patUi = null;
let patEpoch = 0;
let pendingPatReplacement = null;
let pendingCredentialClear = Promise.resolve();
let patAccount = initialRememberedPat?.account || '';
let rememberedElmAccount = initialRememberedPat?.rememberElmKey ? (initialRememberedPat.account || '') : '';
let persistedCredVersion = initialRememberedPat?.version || '';

// ---- DOM References ----
const appShell = $('#appShell');
const sidebar = $('#sidebar');
const sidebarScrim = $('#sidebarScrim');
const chatListEl = $('#chatList');
const chatSearchEl = $('#chatSearch');
const chatMessagesEl = $('#chatMessages');
const chatInputEl = $('#chatInput');
const btnSend = $('#btnSend');
const btnStop = $('#btnStop');
const btnMenu = $('#btnMenu');
const btnCloseSidebar = $('#btnCloseSidebar');
const btnSidebarHome = $('#btnSidebarHome');
const btnSidebarNew = $('#btnSidebarNew');
const btnTopNew = $('#btnTopNew');
const btnTopSettings = $('#btnTopSettings');
const btnSidebarSettings = $('#btnSidebarSettings');
const btnTopHome = $('#btnTopHome');
const btnSidebarHealth = $('#btnSidebarHealth');
const btnTheme = $('#btnTheme');
const btnModelPicker = $('#btnModelPicker');
const btnScrollBottom = $('#btnScrollBottom');

const topChatTitleEl = $('#topChatTitle');
const topStatusDot = $('#topStatusDot');
const topStatusText = $('#topStatusText');
const sidebarStatusDot = $('#sidebarStatusDot');
const sidebarStatusTitle = $('#sidebarStatusTitle');
const sidebarStatusSub = $('#sidebarStatusSub');
const modelPillLabel = $('#modelPillLabel');
const privacyBanner = $('#privacyBanner');
const patAlert = $('#patAlert');
const syncAlert = $('#wikiSyncAlert');

const modelSheetOverlay = $('#modelSheetOverlay');
const modelSheetSub = $('#modelSheetSub');
const modelOptionList = $('#modelOptionList');
const btnCloseModelSheet = $('#btnCloseModelSheet');

const settingsSheetOverlay = $('#settingsSheetOverlay');
const btnCloseSettings = $('#btnCloseSettings');
const btnSaveSettings = $('#btnSaveSettings');
const btnClearAllChats = $('#btnClearAllChats');
const cfgUrl = $('#cfgUrl');
const cfgToken = $('#cfgToken');
const cfgRememberToken = $('#cfgRememberToken');
const cfgProvider = $('#cfgProvider');
const cfgElmKey = $('#cfgElmKey');
const elmKeyHint = $('#elmKeyHint');
const cfgRememberElmKey = $('#cfgRememberElmKey');
const elmKeyField = $('#elmKeyField');
const elmStatusRow = $('#elmStatusRow');
const elmStatusText = $('#elmStatusText');
const btnForgetElmKey = $('#btnForgetElmKey');
const cfgModelSelect = $('#cfgModelSelect');
const cfgModelHint = $('#cfgModelHint');
const cfgCustomModel = $('#cfgCustomModel');
const cfgTopK = $('#cfgTopK');
const cfgOnCampusOnly = $('#cfgOnCampusOnly');
const settingsDiag = $('#settingsDiag');

// ---- Theme & Standalone PWA Detection ----
function isIosStandalonePwa() {
  const navStandalone = window.navigator?.standalone === true;
  const mqStandalone = window.matchMedia?.('(display-mode: standalone)').matches === true;
  const ua = navigator.userAgent || '';
  const isIos = /iPhone|iPad|iPod/i.test(ua)
    || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  return navStandalone || (mqStandalone && isIos);
}

function initStandaloneMode() {
  document.documentElement.classList.toggle('ios-standalone', isIosStandalonePwa());
}

function applyTheme(theme) {
  const t = theme === 'light' ? 'light' : 'dark';
  document.documentElement.dataset.theme = t;
  const meta = $('#themeColorMeta');
  if (meta) meta.setAttribute('content', t === 'light' ? '#ffffff' : '#1e293b');
  btnTheme.textContent = t === 'dark' ? '🌙 Dark' : '☀️ Light';
  try { localStorage.setItem(THEME_KEY, t); } catch { /* ignore */ }
}

function initTheme() {
  let saved = '';
  try { saved = localStorage.getItem(THEME_KEY) || ''; } catch { /* ignore */ }
  applyTheme(saved || 'dark');
}

// ---- Viewport Height & Offset Sync (iOS Keyboard Smooth Resize) ----
let viewportSyncTimers = [];

function syncViewportHeight() {
  const vv = window.visualViewport;
  const height = vv ? Math.round(vv.height) : window.innerHeight;
  const offsetTop = vv ? Math.max(0, Math.round(vv.offsetTop)) : 0;
  const keyboardOpen = !!vv && (window.innerHeight - vv.height > 120);
  document.documentElement.style.setProperty('--app-height', `${height}px`);
  document.documentElement.style.setProperty('--app-offset-top', `${offsetTop}px`);
  document.documentElement.classList.toggle('keyboard-open', keyboardOpen);
  if (window.scrollY !== 0) {
    window.scrollTo(0, 0);
  }
  syncSidebarInert();
  const hasMessages = activeSession().messages.length > 0;
  if (hasMessages && userNearBottom) {
    requestAnimationFrame(() => scrollToBottom(false));
  } else if (!hasMessages) {
    chatMessagesEl.scrollTop = 0;
  }
}

function scheduleViewportResync(delays = [0, 80, 240, 400]) {
  for (const id of viewportSyncTimers) clearTimeout(id);
  viewportSyncTimers = delays.map(ms => setTimeout(syncViewportHeight, ms));
}

function focusComposerSafely() {
  try {
    chatInputEl.focus({ preventScroll: true });
  } catch {
    chatInputEl.focus();
  }
}

function initViewportSync() {
  syncViewportHeight();
  window.visualViewport?.addEventListener('resize', syncViewportHeight);
  window.visualViewport?.addEventListener('scroll', syncViewportHeight);
  window.addEventListener('resize', syncViewportHeight);
  window.addEventListener('orientationchange', () => scheduleViewportResync([60, 180, 360]));
}

// ---- Helpers ----
function isDesktopSplit() {
  return window.matchMedia('(min-width: 820px)').matches;
}

function syncSidebarInert() {
  if (!sidebar) return;
  sidebar.inert = !isDesktopSplit() && !sidebar.classList.contains('open');
}

function activeSession() {
  let sess = store.sessions.find(s => s.id === store.activeId);
  if (!sess) {
    sess = store.sessions[0] || createEmptySession();
    if (!store.sessions.length) store.sessions.push(sess);
    store.activeId = sess.id;
  }
  return sess;
}

function localCatalogVisible() {
  return !WIKI_PAT_REQUESTED || (!!cfg.token && !patUnverified);
}

function availableModelSelection(model, provider) {
  if (provider === 'local' && WIKI_PAT_REQUESTED) {
    if (!localCatalogVisible()) return '';
    if (model !== AUTO_MODEL_VALUE && !serverModels.localModels.includes(model)) return '';
  }
  if (model === AUTO_MODEL_VALUE) {
    if (provider !== 'local') return '';
    if (serverModels.healthChecked && !serverModels.localAuto) return '';
  }
  return model;
}

function pickDefaultOption(concrete) {
  return concrete.find(o => o.isDefault && !o.disabled)
    || concrete.find(o => !o.disabled)
    || concrete[0];
}

function modelOptions(provider, onCampusOnly) {
  const visible = localCatalogVisible();
  const localModels = visible ? serverModels.localModels : [];
  const defaultLocalModel = !WIKI_PAT_REQUESTED || localModels.includes(serverModels.defaultLocal)
    ? serverModels.defaultLocal : '';
  const options = buildModelOptions({
    provider,
    localModels,
    elmModels,
    defaultLocalModel,
    defaultElmModel: serverModels.defaultElm,
    onCampusOnly,
    localAuto: visible && serverModels.localAuto,
    classifyModel: classifyElmModel,
    onCampusElmOrgs: serverModels.onCampusElmOrgs,
  });
  return WIKI_PAT_REQUESTED && provider === 'local'
    ? options.filter(o => o.value !== CUSTOM_MODEL_VALUE) : options;
}

function currentEffectiveModel(provider = cfg.provider, model = cfg.model, onCampus = WIKI_MEMBER_PAT || !!cfg.onCampusOnly) {
  const prov = provider === 'elm' ? 'elm' : 'local';
  const desired = availableModelSelection(String(model || '').trim(), prov);
  if (desired) return desired;
  const opts = modelOptions(prov, onCampus).filter(o => o.value !== CUSTOM_MODEL_VALUE);
  return pickDefaultOption(opts)?.value || (prov === 'elm' ? DEFAULT_ELM_MODEL : '');
}

function localCatalogMessage() {
  return localCatalogVisible() ? 'No local models reported by the server.' : 'Verify your wiki PAT to load local models.';
}

function scrollToBottom(smooth = true) {
  chatMessagesEl.scrollTo({
    top: chatMessagesEl.scrollHeight,
    behavior: smooth ? 'smooth' : 'auto',
  });
  userNearBottom = true;
  btnScrollBottom.hidden = true;
}

function updateScrollButton() {
  const distFromBottom = chatMessagesEl.scrollHeight - chatMessagesEl.scrollTop - chatMessagesEl.clientHeight;
  userNearBottom = distFromBottom < 80;
  btnScrollBottom.hidden = userNearBottom || chatMessagesEl.scrollHeight <= chatMessagesEl.clientHeight + 80;
}

function autoResizeInput() {
  chatInputEl.style.height = 'auto';
  const nextH = Math.min(chatInputEl.scrollHeight, 140);
  chatInputEl.style.height = `${nextH}px`;
  chatInputEl.style.overflowY = chatInputEl.scrollHeight > 140 ? 'auto' : 'hidden';
  syncSendButton();
}

function syncSendButton() {
  const busy = !!inFlight;
  const locked = WIKI_PAT_REQUESTED && (!cfg.token || patUnverified);
  btnSend.hidden = busy;
  btnStop.hidden = !busy;
  btnSend.disabled = busy || locked || !chatInputEl.value.trim();
  chatInputEl.disabled = busy || locked;
  btnModelPicker.disabled = busy;
  btnTopNew.disabled = busy;
  btnSidebarNew.disabled = busy;
}

// ---- Sidebar Drawer / Split Toggle ----
function openMobileSidebar() {
  if (isDesktopSplit()) {
    appShell.classList.remove('sidebar-collapsed');
    btnMenu.setAttribute('aria-expanded', 'true');
    syncSidebarInert();
    return;
  }
  sidebar.classList.add('open');
  sidebarScrim.hidden = false;
  btnMenu.setAttribute('aria-expanded', 'true');
  syncSidebarInert();
}

function closeMobileSidebar() {
  if (isDesktopSplit()) return;
  sidebar.classList.remove('open');
  sidebarScrim.hidden = true;
  btnMenu.setAttribute('aria-expanded', 'false');
  syncSidebarInert();
}

function toggleSidebar() {
  if (isDesktopSplit()) {
    const collapsed = appShell.classList.toggle('sidebar-collapsed');
    btnMenu.setAttribute('aria-expanded', String(!collapsed));
    syncSidebarInert();
  } else if (sidebar.classList.contains('open')) {
    closeMobileSidebar();
  } else {
    openMobileSidebar();
  }
}

// ---- Status & Privacy UI ----
function setConnectionStatus(shortText, detailText, state = '') {
  topStatusText.textContent = shortText;
  topStatusDot.className = `status-dot${state ? ` ${state}` : ''}`;
  sidebarStatusDot.className = `status-dot${state ? ` ${state}` : ''}`;
  sidebarStatusTitle.textContent = shortText;
  sidebarStatusSub.textContent = detailText;
}

function renderPrivacyBanner() {
  privacyBanner.hidden = !cfg.onCampusOnly;
}

function autoRoutingDescription() {
  const alternate = serverModels.autoComplex ? localModelDisplayName(serverModels.autoComplex) : 'another local model';
  return `Routine lookups use ${localModelDisplayName(serverModels.defaultLocal)}; comparisons and calculations may use ${alternate}.`;
}

function renderModelPillAndHint() {
  const prov = cfg.provider === 'elm' ? 'elm' : 'local';
  const effective = currentEffectiveModel(prov, cfg.model);
  const display = formatModelPillLabel({
    provider: prov,
    model: effective,
    onCampusElmOrgs: serverModels.onCampusElmOrgs,
    classifyModel: classifyElmModel,
  });
  modelPillLabel.textContent = prov === 'local' && !effective ? 'Local models' : display;
  btnModelPicker.title = prov === 'local' && !effective
    ? localCatalogMessage()
    : effective === AUTO_MODEL_VALUE && serverModels.localAuto
    ? `Auto — ${autoRoutingDescription()}`
    : `Model: ${effective} (${prov === 'elm' ? 'University ELM API' : 'Local Ollama'})`;
}

// ---- Health & Model Discovery ----
function isCurrentHealthRequest(reqId, token) {
  return reqId === healthRequest && token === cfg.token;
}

async function refreshServerModels(url, headers, reqId, checkedToken, health) {
  try {
    let data = Array.isArray(health?.local_models) ? health : null;
    if (!data) {
      const res = await fetch(wikiApiUrl(url, 'models'), { method: 'GET', headers, ...(WIKI_PAT_REQUESTED && { redirect: 'error', cache: 'no-store' }) });
      if (!isCurrentHealthRequest(reqId, checkedToken)) return;
      if (!res.ok) {
        if (WIKI_PAT_REQUESTED) {
          const failure = await wikiPatFailure(res, 'Wiki model discovery');
          if (failure && isCurrentHealthRequest(reqId, checkedToken)) handleActivePatFailure(checkedToken, failure);
        }
        return;
      }
      data = await res.json();
    }
    if (!isCurrentHealthRequest(reqId, checkedToken)) return;
    if (typeof data?.default_local_model === 'string' && data.default_local_model.trim()) {
      serverModels.defaultLocal = data.default_local_model.trim();
    }
    if (typeof data?.default_elm_model === 'string' && data.default_elm_model.trim()) {
      serverModels.defaultElm = data.default_elm_model.trim();
    }
    if (Array.isArray(data?.on_campus_elm_orgs)) {
      serverModels.onCampusElmOrgs = normalizeCampusElmOrgs(data.on_campus_elm_orgs);
    }
    if (Array.isArray(data?.local_models)) {
      serverModels.localModels = data.local_models.filter(m => typeof m === 'string').map(m => m.trim()).filter(Boolean);
      if (cfg.provider === 'local') {
        const normalized = normalizeTaggedGemmaModel(cfg.model, serverModels.localModels, serverModels.localAuto);
        const selected = availableModelSelection(normalized ?? cfg.model, 'local');
        if (selected !== cfg.model) {
          cfg = { ...cfg, model: selected };
          saveConfig(cfg);
        }
      }
    }
    renderModelPillAndHint();
    if (!settingsSheetOverlay.hidden) renderSettingsModelSelect();
    if (!modelSheetOverlay.hidden) renderModelSheet();
  } catch { /* older servers without /api/models degrade gracefully */ }
}

async function refreshElmModelsIfNeeded() {
  const key = cfg.elmKey;
  if (cfg.provider === 'elm' && key && (!WIKI_MEMBER_PAT || key !== cfg.token)) {
    const live = await fetchElmChatModels(key, globalThis.fetch, serverModels.onCampusElmOrgs);
    if (live.length && cfg.provider === 'elm' && cfg.elmKey === key) {
      elmModels = live;
      renderModelPillAndHint();
      if (!settingsSheetOverlay.hidden) renderSettingsModelSelect();
      if (!modelSheetOverlay.hidden) renderModelSheet();
    }
  }
}

async function checkHealth(quiet = false, poll = false, verifiedHealth = null) {
  if (!verifiedHealth && cfg.token && pendingPatReplacement?.recheckingToken === cfg.token) {
    return { ok: false, superseded: true };
  }
  clearTimeout(healthTimer);
  const reqId = ++healthRequest;
  const norm = WIKI_PAT_REQUESTED ? { ok: true, url: wikiPatServer } : normalizeServerUrl(cfg.serverUrl);
  if (!norm.ok) {
    setConnectionStatus('Not configured', 'Open Settings to enter server URL', 'err');
    return { ok: false, message: norm.error };
  }
  if (!cfg.token) {
    if (WIKI_PAT_REQUESTED) {
      if (!pendingPatReplacement) {
        setStatusForMissingPat();
        syncSendButton();
      }
      return { ok: false, message: WIKI_PAT_AVAILABLE ? 'Verify your wiki PAT in Settings to unlock AI Assist.' : WIKI_PAT_INSTRUCTION };
    }
    setConnectionStatus('Token needed', 'Open Settings to enter lab token', 'warn');
    return { ok: false, message: 'Enter the Lab access token in Settings.' };
  }
  if (!poll) setConnectionStatus('Checking…', norm.url, '');

  const t0 = performance.now();
  const checkedToken = cfg.token;
  try {
    const headers = { Authorization: `Bearer ${checkedToken}` };
    const res = verifiedHealth ? null : await fetch(wikiApiUrl(norm.url, 'health'), { method: 'GET', headers, ...(WIKI_PAT_REQUESTED && { redirect: 'error', cache: 'no-store' }) });
    if (!isCurrentHealthRequest(reqId, checkedToken)) return { ok: false, superseded: true, message: 'Superseded' };
    if (res && !res.ok) {
      if (WIKI_PAT_REQUESTED) {
        const failure = await wikiPatFailure(res, 'Wiki PAT verification', { verification: true });
        if (!isCurrentHealthRequest(reqId, checkedToken)) return { ok: false, superseded: true };
        handleActivePatFailure(checkedToken, failure);
        return { ok: false, message: failure.message };
      }
      const label = res.status === 401 ? 'Unauthorised' : `HTTP ${res.status}`;
      setConnectionStatus(label, res.status === 401 ? 'Check your lab access token' : norm.url, 'err');
      const msg = res.status === 401
        ? 'Lab access token was rejected (HTTP 401).'
        : `Lab Wiki RAG server returned HTTP ${res.status}.`;
      if (!quiet) toast(msg, true);
      return { ok: false, message: msg };
    }
    const data = verifiedHealth ?? await (WIKI_PAT_REQUESTED ? readVerifiedPatHealth(res) : res.json());
    if (!isCurrentHealthRequest(reqId, checkedToken)) return { ok: false, superseded: true, message: 'Superseded' };
    if (WIKI_PAT_REQUESTED) {
      patUnverified = false;
      patAlert.hidden = true;
      patAlert.textContent = '';
      patUi?.update(true, { remembered: !!cfg.rememberToken });
      syncSendButton();
    }
    if (WIKI_PAT_REQUESTED && typeof data?.pat_account === 'string' && data.pat_account.trim()) {
      const verifiedAccount = data.pat_account.trim();
      patAccount = verifiedAccount;
      if (cfg.rememberElmKey) rememberedElmAccount = verifiedAccount;
      if (WIKI_PAT_PERSISTABLE && (cfg.rememberToken || cfg.rememberElmKey)) {
        const storedNow = loadRememberedPatStateSync();
        if (storedNow && storedNow.version === persistedCredVersion && storedNow.account !== verifiedAccount) {
          saveRememberedPatState(
            { ...cfg, account: verifiedAccount },
            undefined,
            undefined,
            undefined,
            undefined,
            { expectedVersion: persistedCredVersion },
          ).then(res => {
            if (res?.ok && res.record) persistedCredVersion = res.record.version || '';
          });
        }
      }
    }
    syncAlert.hidden = data?.wiki_sync_login_required !== true;

    const latencyMs = Math.round(performance.now() - t0);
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
    const chunkText = Number.isFinite(chunks) ? `${chunks.toLocaleString()} chunks` : 'Connected';
    const shortStatus = reindexing ? 'Reindexing…' : (Number.isFinite(chunks) ? `${chunks.toLocaleString()} chunks` : 'Connected');
    const detail = `${reindexing ? 'Wiki index updating · ' : ''}${chunkText} · ${latencyMs} ms`;
    setConnectionStatus(shortStatus, detail, reindexing ? 'warn' : 'ok');

    renderModelPillAndHint();
    if (!settingsSheetOverlay.hidden) renderSettingsModelSelect();
    if (!modelSheetOverlay.hidden) renderModelSheet();
    if (!document.hidden) {
      healthTimer = setTimeout(() => checkHealth(true, true), reindexing ? 15000 : WIKI_STATUS_POLL_MS);
    }
    const modelCatalog = WIKI_PAT_REQUESTED ? data : null;
    await Promise.all([
      (!poll || Array.isArray(modelCatalog?.local_models))
        ? refreshServerModels(norm.url, headers, reqId, checkedToken, modelCatalog) : null,
      !poll && (!WIKI_PAT_REQUESTED || WIKI_MEMBER_PAT) ? refreshElmModelsIfNeeded() : null,
    ]);
    if (WIKI_PAT_REQUESTED && (!cfg.token || patUnverified)) return { ok: false, message: patAlert.textContent };
    return { ok: true, message: `Connected (${chunkText}${reindexing ? ', reindexing in progress' : ''}, ${latencyMs} ms).` };
  } catch (error) {
    if (!isCurrentHealthRequest(reqId, checkedToken)) return { ok: false, superseded: true, message: 'Superseded' };
    if (WIKI_PAT_REQUESTED) {
      const message = error instanceof TypeError
        ? 'Wiki PAT verification could not reach the server. Retry in Settings.'
        : 'Wiki PAT verification did not confirm the session. Retry in Settings.';
      handleActivePatFailure(checkedToken, { message, rejected: false });
      return { ok: false, message };
    }
    setConnectionStatus('Offline', 'Could not reach server — check network', 'err');
    const msg = 'Could not reach the Lab Wiki RAG server. Check the URL, VPN/network, and CORS.';
    if (!quiet) toast(msg, true);
    return { ok: false, message: msg };
  }
}

// ---- Chat List Rendering ----
function renderChatList() {
  const active = activeSession();
  const q = searchFilter.trim().toLowerCase();
  const filtered = store.sessions.filter(s => {
    if (!q) return true;
    if ((s.title || '').toLowerCase().includes(q)) return true;
    return s.messages.some(m => String(m.content || '').toLowerCase().includes(q));
  });

  chatListEl.replaceChildren();
  if (!filtered.length) {
    chatListEl.append(h('div', { class: 'chat-list-empty' }, q ? 'No matching chats.' : 'No saved chats yet.'));
    return;
  }

  const groups = new Map();
  for (const s of filtered) {
    const label = formatRelativeDay(s.updated || s.created || Date.now());
    if (!groups.has(label)) groups.set(label, []);
    groups.get(label).push(s);
  }

  for (const [label, items] of groups.entries()) {
    chatListEl.append(h('div', { class: 'chat-group-label' }, label));
    for (const s of items) {
      const qCount = s.messages.filter(m => m.role === 'user').length;
      const meta = qCount
        ? `${qCount} ${qCount === 1 ? 'question' : 'questions'} · ${formatTimeShort(s.updated)}`
        : 'Empty chat';
      const row = h('div', { class: `chat-item${s.id === active.id ? ' active' : ''}` },
        h('button', {
          type: 'button',
          class: 'chat-item-btn',
          onclick: () => {
            if (inFlight) { toast('Wait for the current answer to finish', true); return; }
            store.activeId = s.id;
            saveSessions(store);
            renderChatList();
            renderActiveSession();
            closeMobileSidebar();
          },
        },
          h('span', { class: 'chat-item-title' }, s.title || 'New chat'),
          h('span', { class: 'chat-item-meta' }, meta),
        ),
        h('button', {
          type: 'button',
          class: 'chat-item-del',
          title: `Delete "${s.title || 'New chat'}"`,
          'aria-label': `Delete ${s.title || 'New chat'}`,
          onclick: e => {
            e.stopPropagation();
            deleteSessionById(s.id);
          },
        }, '✕'),
      );
      chatListEl.append(row);
    }
  }
}

function deleteSessionById(sessId) {
  if (inFlight) { toast('Wait for the current answer to finish', true); return; }
  const target = store.sessions.find(s => s.id === sessId);
  if (!target) return;
  if (target.messages.length && !confirm(`Delete "${target.title}" and all its messages?`)) return;
  store.sessions = store.sessions.filter(s => s.id !== sessId);
  if (!store.sessions.length) store.sessions.push(createEmptySession());
  if (store.activeId === sessId) store.activeId = store.sessions[0].id;
  saveSessions(store);
  renderChatList();
  renderActiveSession();
}

function startNewChat() {
  if (inFlight) { toast('Wait for the current answer to finish', true); return; }
  const cur = activeSession();
  if (!cur.messages.length) {
    closeMobileSidebar();
    chatMessagesEl.scrollTop = 0;
    if (window.scrollY !== 0) window.scrollTo(0, 0);
    if (IS_COARSE_POINTER()) {
      if (document.activeElement === chatInputEl) chatInputEl.blur();
    } else {
      focusComposerSafely();
    }
    scheduleViewportResync([0, 120]);
    return;
  }
  const fresh = createEmptySession();
  store.sessions.unshift(fresh);
  store.activeId = fresh.id;
  saveSessions(store);
  renderChatList();
  renderActiveSession();
  closeMobileSidebar();
  chatMessagesEl.scrollTop = 0;
  if (window.scrollY !== 0) window.scrollTo(0, 0);
  if (IS_COARSE_POINTER()) {
    if (document.activeElement === chatInputEl) chatInputEl.blur();
  } else {
    focusComposerSafely();
  }
  scheduleViewportResync([0, 120]);
}

// ---- Message Rendering ----
function renderEmptyState() {
  const needsSetup = !cfg.token;
  const heroLogo = h('div', {
    class: 'empty-hero-icon',
    html: '<svg width="34" height="34" aria-hidden="true" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><g transform="translate(-1 0) scale(1.08)"><g stroke="#a855f7" stroke-width="1.6" stroke-linecap="round"><path d="M12 10V2"/><path d="M12 10L7 3"/><path d="M12 10L17 3"/><path d="M12 10L4.5 6"/><path d="M12 10L19.5 6"/><path d="M12 10L9.5 2.3"/><path d="M12 10L14.5 2.3"/></g><ellipse cx="12" cy="13.5" rx="5" ry="4.2" fill="#22c55e"/><g fill="#15803d"><circle cx="9.7" cy="12.7" r=".95"/><circle cx="12.3" cy="11.9" r=".95"/><circle cx="14.7" cy="13.3" r=".95"/><circle cx="10.8" cy="15.3" r=".95"/><circle cx="13.5" cy="15.5" r=".95"/></g><path d="M12 17.5V25" stroke="#16a34a" stroke-width="1.8" stroke-linecap="round"/><path d="M12 21.5c-2.5-.5-4.5-2-5.5-4M12 21c2.5-.5 4.3-1.8 5.3-3.8" stroke="#16a34a" stroke-width="1.4" fill="none" stroke-linecap="round"/></g><circle cx="22.5" cy="23" r="8" fill="#0f172a" stroke="#38bdf8" stroke-width="1.6"/><path d="M17.6 19.6q2.4-.9 4.9.7v6.6q-2.5-1.5-4.9-.7z" fill="#e0f2fe"/><path d="M27.4 19.6q-2.4-.9-4.9.7v6.6q2.5-1.5 4.9-.7z" fill="#7dd3fc"/><path d="M19 21.6h2.2M19 23.2h2.2M23.8 21.6h2.2M23.8 23.2h2.2" stroke="#0f172a" stroke-width=".6" stroke-linecap="round"/></svg>',
  });

  const setupCard = needsSetup ? h('div', { class: 'setup-callout' },
    h('p', {}, WIKI_PAT_REQUESTED ? (WIKI_PAT_AVAILABLE ? 'Verify your university wiki PAT in Settings to unlock AI Assist.' : WIKI_PAT_INSTRUCTION)
      : 'Enter your Lab Wiki RAG server URL and lab access token to start asking questions from your phone or iPad.'),
    h('button', {
      type: 'button',
      class: 'btn primary full-width',
      onclick: openSettingsSheet,
    }, '⚙ Connect to Lab Wiki'),
  ) : null;

  const starters = h('div', { class: 'starter-grid' },
    STARTER_PROMPTS.map(item => h('button', {
      type: 'button',
      class: 'starter-card',
      onclick: () => {
        chatInputEl.value = item.draft;
        autoResizeInput();
        focusComposerSafely();
        chatInputEl.setSelectionRange(item.draft.length, item.draft.length);
        scheduleViewportResync([0, 80, 240, 400]);
      },
    },
      h('span', { class: 'starter-emoji', 'aria-hidden': 'true' }, item.emoji),
      h('span', { class: 'starter-text' },
        h('strong', {}, item.title),
        h('small', {}, item.sub),
      ),
    )),
  );

  chatMessagesEl.replaceChildren(
    h('div', { class: 'empty-state' },
      heroLogo,
      h('h1', {}, 'Lab Wiki Assist'),
      h('p', {}, 'Search your group\'s indexed lab wiki, attachments, plasmid lists, and protocols with direct wiki citations.'),
      setupCard,
      starters,
    ),
  );
}

function deleteMessageById(msgId) {
  if (inFlight) { toast('Wait for the current answer to finish', true); return; }
  const sess = activeSession();
  const target = sess.messages.find(m => m.id === msgId);
  if (!target) return;
  const promptText = target.role === 'user'
    ? 'Delete this question and its answer from this chat?'
    : 'Delete this answer from this chat?';
  if (!confirm(promptText)) return;
  deleteMessageFromSession(sess, msgId);
  saveSessions(store);
  renderChatList();
  renderActiveSession();
}

function findPrecedingUserPrompt(sess, asstMsgId) {
  const idx = sess.messages.findIndex(m => m.id === asstMsgId);
  if (idx <= 0) return '';
  for (let i = idx - 1; i >= 0; i--) {
    if (sess.messages[i].role === 'user') return sess.messages[i].content || '';
  }
  return '';
}

function appendUserMessage(msg) {
  chatMessagesEl.querySelector('.empty-state')?.remove();
  const wrap = h('div', { class: 'msg user', 'data-msg-id': msg.id },
    h('div', { class: 'msg-meta' },
      h('span', {}, formatTimeShort(msg.t) || 'You'),
      h('button', {
        type: 'button',
        class: 'msg-del-mini',
        title: 'Delete this question and its answer',
        'aria-label': 'Delete question',
        onclick: () => deleteMessageById(msg.id),
      }, '🗑'),
    ),
    h('div', { class: 'user-bubble' }, msg.content),
  );
  chatMessagesEl.append(wrap);
}

function createAssistantMessage(existingMsg = null) {
  chatMessagesEl.querySelector('.empty-state')?.remove();

  const modelEl = h('span', { class: 'asst-model-label' }, existingMsg ? '' : 'Searching Lab Wiki…');
  const timeEl = h('span', {}, existingMsg?.t ? formatTimeShort(existingMsg.t) : '');
  const headEl = h('div', { class: 'asst-head' }, modelEl, timeEl);

  const sourcesEl = h('div', { class: 'sources-wrap', hidden: true });
  const boxesEl = h('div', { class: 'inventory-boxes', hidden: true });
  const bodyEl = h('div', { class: existingMsg ? 'md' : 'md streaming' },
    existingMsg ? '' : h('div', { class: 'searching-indicator' },
      h('span', { class: 'pulse-dots', 'aria-hidden': 'true' }, h('span'), h('span'), h('span')),
      h('span', {}, 'Searching indexed Lab Wiki…'),
    ),
  );
  const noticeEl = h('div', { hidden: true });
  const actionsEl = h('div', { class: 'msg-actions', hidden: true });

  const card = h('div', { class: 'asst-card' }, headEl, boxesEl, bodyEl, noticeEl, sourcesEl, actionsEl);
  const wrap = h('div', { class: 'msg assistant', 'data-msg-id': existingMsg?.id || '' }, card);
  chatMessagesEl.append(wrap);

  let expandedSources = false;
  let lastSources = [];

  const renderModel = (model, autoModel, failed = false) => {
    if (!model || model === AUTO_MODEL_VALUE) {
      modelEl.textContent = failed ? 'Request failed' : 'Lab Wiki Assistant';
      return;
    }
    const prefix = failed ? 'Attempted' : autoModel ? '✦ Auto picked' : 'Answered by';
    modelEl.textContent = `${prefix} ${localModelDisplayName(model)}`;
    modelEl.title = model;
  };

  const renderBoxes = rawBoxes => {
    const boxes = normalizeInventoryBoxes(rawBoxes);
    boxesEl.replaceChildren();
    for (const box of boxes) {
      const slotSet = new Set(box.slots);
      const titleParts = [box.item, box.location, box.level ? `Level ${box.level}` : ''].filter(Boolean);
      const caption = h('figcaption', { class: 'inv-box-caption' },
        h('span', { class: 'inv-box-title' }, titleParts.join(' · ')),
        h('span', { class: 'inv-box-meta' },
          box.batch ? `Batch ${box.batch}` : '',
          box.restricted ? h('span', { class: 'inv-box-warn' }, '⚠ Do not use') : null,
        ),
      );
      const grid = h('div', { class: 'inv-box-grid', 'aria-hidden': 'true' });
      for (let row = 0; row < 10; row++) {
        for (let col = 0; col < 10; col++) {
          const slot = col * 10 + row + 1;
          grid.append(h('span', { class: slotSet.has(slot) ? 'occupied' : '' }, String(slot)));
        }
      }
      const details = h('p', { class: 'inv-box-slots' },
        `Recorded slots: ${box.slots.join(', ')}${box.restricted ? ' · Do not use' : ''}`,
      );
      const sourceLink = box.url
        ? h('a', { class: 'inv-box-link', href: box.url, target: '_blank', rel: 'noopener noreferrer' }, `📄 ${box.sheet}`)
        : null;
      boxesEl.append(h('figure', { class: `inv-box-card${box.restricted ? ' restricted' : ''}` }, caption, grid, details, sourceLink));
    }
    boxesEl.hidden = !boxesEl.childElementCount;
  };

  const renderSources = sources => {
    lastSources = dedupeSources(sources);
    sourcesEl.replaceChildren();
    if (!lastSources.length) {
      sourcesEl.hidden = true;
      return;
    }
    const collapsible = lastSources.length > INITIAL_VISIBLE_SOURCES;
    const limit = expandedSources ? lastSources.length : INITIAL_VISIBLE_SOURCES;
    const visible = lastSources.slice(0, limit);
    const toggleSources = () => {
      expandedSources = !expandedSources;
      renderSources(lastSources);
    };

    const headChildren = [
      h('span', { class: 'sources-label' }, collapsible ? `Sources (${lastSources.length})` : 'Sources'),
    ];
    if (collapsible && expandedSources) {
      headChildren.push(h('button', {
        type: 'button',
        class: 'sources-collapse-btn',
        'aria-expanded': 'true',
        onclick: toggleSources,
      }, 'Collapse ▴'));
    }
    sourcesEl.append(h('div', { class: 'sources-head' }, ...headChildren));

    const listEl = h('div', { class: 'sources-list' });
    for (const src of visible) {
      if (src.url) {
        listEl.append(h('a', {
          class: 'source-pill',
          href: src.url,
          target: '_blank',
          rel: 'noopener noreferrer',
          title: src.url,
        }, '📄 ', h('span', {}, src.label)));
      } else {
        listEl.append(h('span', { class: 'source-pill nolink' }, '📄 ', h('span', {}, src.label)));
      }
    }
    if (collapsible) {
      const remaining = lastSources.length - visible.length;
      listEl.append(h('button', {
        type: 'button',
        class: 'source-more-btn',
        'aria-expanded': String(expandedSources),
        onclick: toggleSources,
      }, expandedSources ? 'Show less ▴' : `+${remaining} more ▾`));
    }
    sourcesEl.append(listEl);
    sourcesEl.hidden = false;
  };

  const renderBody = rawText => {
    if (!rawText) return;
    const rendered = renderMarkdown(rawText);
    bodyEl.replaceChildren(rendered);
    if (userNearBottom) scrollToBottom(false);
  };

  const finalize = (rawText, sources, msgId = '', { incomplete = false, error = '', timestamp = Date.now() } = {}) => {
    bodyEl.classList.remove('streaming');
    if (msgId) wrap.dataset.msgId = msgId;
    if (timestamp) timeEl.textContent = formatTimeShort(timestamp);

    const hasText = !!String(rawText || '').trim();
    const isIncomplete = !!incomplete || !!error;
    const citedMd = () => buildCitationMarkdown(rawText, sources);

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
    } else if (hasText) {
      noticeEl.hidden = true;
      renderBody(rawText);
    }

    const btns = [];
    if (hasText) {
      btns.push(h('button', {
        type: 'button',
        class: 'action-chip',
        onclick: async () => {
          const ok = await copyText(citedMd());
          toast(ok ? (isIncomplete ? 'Copied partial Markdown' : 'Copied answer with citations') : 'Could not copy', !ok);
        },
      }, isIncomplete ? '📋 Copy partial' : '📋 Copy'));

      if (typeof navigator !== 'undefined' && typeof navigator.share === 'function' && !isIncomplete) {
        btns.push(h('button', {
          type: 'button',
          class: 'action-chip',
          onclick: async () => {
            try {
              await navigator.share({
                title: 'Lab Wiki Assist',
                text: citedMd(),
              });
            } catch (e) {
              if (e?.name !== 'AbortError') toast('Share cancelled', true);
            }
          },
        }, '↗ Share'));
      }
    }

    if (msgId) {
      btns.push(h('button', {
        type: 'button',
        class: 'action-chip',
        onclick: () => {
          if (inFlight) { toast('Wait for the current answer to finish', true); return; }
          const prevQ = findPrecedingUserPrompt(activeSession(), msgId);
          if (!prevQ) return;
          sendQuery(prevQ);
        },
      }, '↻ Retry'));

      btns.push(h('button', {
        type: 'button',
        class: 'action-chip danger',
        onclick: () => deleteMessageById(msgId),
      }, '🗑 Delete'));
    }

    actionsEl.replaceChildren(...btns);
    actionsEl.hidden = btns.length === 0;
    if (userNearBottom) scrollToBottom(false);
  };

  if (existingMsg) {
    renderModel(existingMsg.model, existingMsg.autoModel, !!existingMsg.error && !existingMsg.content.trim());
    renderSources(existingMsg.sources || []);
    renderBoxes(existingMsg.inventoryBoxes || []);
    finalize(existingMsg.content, existingMsg.sources || [], existingMsg.id, {
      incomplete: !!existingMsg.incomplete,
      error: existingMsg.error || '',
      timestamp: existingMsg.t,
    });
  }

  return {
    renderModel,
    renderSources,
    renderBoxes,
    renderBody,
    finalize,
    stopCursor: () => bodyEl.classList.remove('streaming'),
  };
}

function renderActiveSession() {
  const sess = activeSession();
  topChatTitleEl.textContent = 'Wiki Assist';
  chatMessagesEl.replaceChildren();
  if (!sess.messages.length) {
    renderEmptyState();
    btnScrollBottom.hidden = true;
    return;
  }
  for (const msg of sess.messages) {
    if (msg.role === 'user') appendUserMessage(msg);
    else createAssistantMessage(msg);
  }
  if (inFlight && inFlight.sessId === sess.id) {
    const pending = createAssistantMessage();
    inFlight.ui = pending;
    if (inFlight.model) pending.renderModel(inFlight.model, inFlight.autoModel);
    if (inFlight.sources?.length) pending.renderSources(inFlight.sources);
    if (inFlight.inventoryBoxes?.length) pending.renderBoxes(inFlight.inventoryBoxes);
    if (inFlight.rawAnswer) pending.renderBody(inFlight.rawAnswer);
  }
  scrollToBottom(false);
}

// ---- Send Query & SSE Streaming ----
async function sendQuery(rawQuery) {
  const query = String(rawQuery || '').trim();
  if (!query || inFlight || (WIKI_PAT_REQUESTED && cfg.token && patUnverified)) return;

  const effectiveModel = currentEffectiveModel(cfg.provider, cfg.model);
  const check = WIKI_PAT_REQUESTED && (!WIKI_MEMBER_PAT || !cfg.token)
    ? wikiPatRequest(cfg.token, effectiveModel, cfg.topK) : validateRagRequest({
    serverUrl: cfg.serverUrl,
    token: cfg.token,
    provider: cfg.provider,
    model: effectiveModel,
    elmKey: cfg.elmKey,
    topK: cfg.topK,
    onCampusOnly: WIKI_MEMBER_PAT || !!cfg.onCampusOnly,
    classifyModel: classifyElmModel,
    onCampusElmOrgs: serverModels.onCampusElmOrgs,
  });
  if (!check.ok) {
    openSettingsSheet();
    showSettingsDiag(check.reason, 'err');
    toast(check.reason, true, 4500);
    return;
  }

  const sess = activeSession();
  const priorHistory = sessionToHistory(sess, 10);
  const userMsg = { id: makeId('m'), role: 'user', content: query, t: Date.now() };
  sess.messages.push(userMsg);
  if (sess.messages.filter(m => m.role === 'user').length === 1) {
    sess.title = makeSessionTitle(query);
  }
  sess.updated = Date.now();
  saveSessions(store);
  renderChatList();

  appendUserMessage(userMsg);
  chatInputEl.value = '';
  autoResizeInput();
  userNearBottom = true;
  scrollToBottom(true);

  const abortCtrl = new AbortController();
  const ui = createAssistantMessage();
  const fallbackModel = check.model === AUTO_MODEL_VALUE
    ? ''
    : check.model || (check.provider === 'elm' ? serverModels.defaultElm : serverModels.defaultLocal);

  inFlight = {
    abortCtrl,
    sessId: sess.id,
    ui,
    rawAnswer: '',
    sources: [],
    inventoryBoxes: [],
    model: '',
    autoModel: false,
  };
  syncSendButton();
  scrollToBottom(true);

  const payload = {
    query,
    history: priorHistory,
    provider: check.provider,
    model: check.model,
    top_k: check.topK,
    on_campus_only: WIKI_MEMBER_PAT || !!cfg.onCampusOnly,
  };
  if (check.provider === 'elm') payload.elm_api_key = cfg.elmKey.trim();

  let rawAnswer = '';
  let sources = [];
  let streamError = '';
  let sawDone = false;
  let aborted = false;
  let rafId = 0;

  const isViewingOrigin = () => activeSession().id === sess.id;

  const scheduleRender = () => {
    if (rafId || !isViewingOrigin()) return;
    rafId = requestAnimationFrame(() => {
      rafId = 0;
      if (isViewingOrigin()) inFlight?.ui?.renderBody(rawAnswer);
    });
  };

  const handleEvents = events => {
    for (const ev of events) {
      if (ev.type === 'sources') {
        sources = Array.isArray(ev.sources) ? ev.sources : [];
        inFlight.sources = sources;
        inFlight.inventoryBoxes = Array.isArray(ev.inventory_boxes) ? ev.inventory_boxes : [];
        inFlight.model = typeof ev.model === 'string' ? ev.model.trim() : fallbackModel;
        inFlight.autoModel = ev.auto_model === true;
        if (isViewingOrigin()) {
          inFlight.ui?.renderSources(sources);
          inFlight.ui?.renderBoxes(inFlight.inventoryBoxes);
          inFlight.ui?.renderModel(inFlight.model, inFlight.autoModel);
        }
      } else if (ev.type === 'token') {
        rawAnswer += String(ev.content || '');
        inFlight.rawAnswer = rawAnswer;
        scheduleRender();
      } else if (ev.type === 'error') {
        streamError = String(ev.message || 'Server error');
      } else if (ev.type === 'done') {
        sawDone = true;
      }
    }
  };

  const persistOutcome = ({ incomplete, error }) => {
    const asstMsg = {
      id: makeId('m'),
      role: 'assistant',
      content: rawAnswer,
      sources,
      inventoryBoxes: inFlight?.inventoryBoxes || [],
      model: inFlight?.model || (rawAnswer.trim() ? fallbackModel : ''),
      autoModel: !!inFlight?.autoModel,
      provider: check.provider,
      incomplete: !!incomplete,
      error: String(error || ''),
      t: Date.now(),
    };
    sess.messages.push(asstMsg);
    sess.updated = Date.now();
    saveSessions(store);
    renderChatList();
    if (isViewingOrigin()) {
      inFlight?.ui?.renderModel(asstMsg.model, asstMsg.autoModel, !!asstMsg.error && !rawAnswer.trim());
      inFlight?.ui?.finalize(rawAnswer, sources, asstMsg.id, {
        incomplete: asstMsg.incomplete,
        error: asstMsg.error,
        timestamp: asstMsg.t,
      });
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
    inFlight?.ui?.stopCursor();
    inFlight = null;
    syncSendButton();
  }
}

// ---- Model Picker Sheet ----
function renderModelSheet() {
  const prov = cfg.provider === 'elm' ? 'elm' : 'local';
  const opts = modelOptions(prov, WIKI_MEMBER_PAT || !!cfg.onCampusOnly);
  modelSheetSub.textContent = prov === 'elm'
    ? (cfg.onCampusOnly ? 'University ELM API (On-campus only)' : 'University ELM API')
    : (opts.length ? 'Local LLM (Ollama)' : localCatalogMessage());

  const activeVal = currentEffectiveModel(prov, cfg.model);
  const concreteValues = new Set(opts.filter(o => o.value !== CUSTOM_MODEL_VALUE).map(o => o.value));
  const isCustomActive = !!cfg.model && !concreteValues.has(activeVal);

  modelOptionList.replaceChildren(
    ...opts.map(opt => {
      const isSelected = opt.value === CUSTOM_MODEL_VALUE ? isCustomActive : opt.value === activeVal;
      const title = opt.value === CUSTOM_MODEL_VALUE && isCustomActive ? `Custom: ${cfg.model}` : opt.title;
      const subtitle = opt.disabled
        ? 'Blocked in On-campus only mode'
        : (opt.value === AUTO_MODEL_VALUE && serverModels.localAuto ? autoRoutingDescription() : opt.subtitle);
      return h('button', {
        type: 'button',
        role: 'radio',
        'aria-checked': String(isSelected),
        class: `model-opt${isSelected ? ' selected' : ''}`,
        disabled: !!opt.disabled,
        onclick: () => {
          if (opt.value === CUSTOM_MODEL_VALUE) {
            closeModelSheet();
            openSettingsSheet();
            cfgModelSelect.value = CUSTOM_MODEL_VALUE;
            cfgCustomModel.hidden = false;
            cfgCustomModel.value = cfg.model || '';
            updateSettingsModelHint();
            cfgCustomModel.focus();
            return;
          }
          cfg = { ...cfg, model: opt.value };
          saveConfig(cfg);
          renderModelPillAndHint();
          closeModelSheet();
          toast(
            opt.value === AUTO_MODEL_VALUE && serverModels.localAuto
              ? `Auto: ${autoRoutingDescription()}`
              : `Model switched to ${opt.title}`,
            false,
            opt.value === AUTO_MODEL_VALUE ? 4200 : 2800,
          );
        },
      },
        h('span', { class: 'model-opt-main' },
          h('span', { class: 'model-opt-title' }, title),
          h('span', { class: 'model-opt-sub' }, subtitle),
        ),
        h('span', { class: 'model-opt-check', 'aria-hidden': 'true' }, isSelected ? '✓' : ''),
      );
    }),
  );
}

function openModelSheet() {
  if (inFlight) return;
  renderModelSheet();
  modelSheetOverlay.hidden = false;
}

function closeModelSheet() {
  modelSheetOverlay.hidden = true;
}

// ---- Settings Sheet ----
function showSettingsDiag(text, state = '') {
  settingsDiag.hidden = !text;
  settingsDiag.textContent = text;
  settingsDiag.className = `diag-box${state ? ` ${state}` : ''}`;
}

function updateSettingsModelHint() {
  if (!cfgModelHint) return;
  const showAuto = cfgProvider.value !== 'elm'
    && cfgModelSelect.value === AUTO_MODEL_VALUE
    && serverModels.localAuto;
  cfgModelHint.hidden = !showAuto;
  cfgModelHint.textContent = showAuto ? autoRoutingDescription() : '';
}

function renderSettingsModelSelect(providerOverride = null, modelOverride = null) {
  const prov = providerOverride || (cfgProvider.value === 'elm' ? 'elm' : 'local');
  const configured = modelOverride !== null ? modelOverride : cfg.model;
  const desired = availableModelSelection(configured, prov);
  const opts = modelOptions(prov, WIKI_MEMBER_PAT || !!cfgOnCampusOnly.checked);
  cfgModelSelect.disabled = !opts.length;
  cfgModelSelect.replaceChildren(...(opts.length
    ? opts.map(opt => h('option', { value: opt.value, disabled: !!opt.disabled }, opt.label))
    : [h('option', { value: '' }, localCatalogMessage())]));

  const concrete = opts.filter(o => o.value !== CUSTOM_MODEL_VALUE);
  if (!desired) {
    const pick = pickDefaultOption(concrete);
    if (pick) cfgModelSelect.value = pick.value;
    cfgCustomModel.hidden = true;
    cfgCustomModel.value = '';
    updateSettingsModelHint();
    return;
  }
  const exact = concrete.find(o => o.value === desired);
  if (exact && !exact.disabled) {
    cfgModelSelect.value = exact.value;
    cfgCustomModel.hidden = true;
    cfgCustomModel.value = '';
  } else {
    // Keep explicitly chosen disallowed/custom models visible so validation blocks them cleanly.
    cfgModelSelect.value = CUSTOM_MODEL_VALUE;
    cfgCustomModel.hidden = false;
    cfgCustomModel.value = desired;
  }
  updateSettingsModelHint();
}

function updateElmKeyHint() {
  if (!elmKeyHint) return;
  const raw = cfgElmKey.value.trim();
  if (!raw) {
    elmKeyHint.className = 'field-hint';
    elmKeyHint.textContent = 'Passed over HTTPS to your Lab Wiki backend only when ELM is selected. Paste only the key itself (ASCII characters, no spaces).';
    return;
  }
  const check = validateHeaderSecret(raw, 'ELM API key');
  if (!check.ok) {
    elmKeyHint.className = 'field-hint err';
    elmKeyHint.textContent = check.error;
    return;
  }
  elmKeyHint.className = 'field-hint';
  elmKeyHint.textContent = `Key ready (${maskSecret(check.value)}, ${check.value.length} chars). Passed over HTTPS to your Lab Wiki backend only when ELM is selected.`;
}

function syncSettingsProviderUi() {
  const isElm = cfgProvider.value === 'elm';
  elmKeyField.hidden = !isElm;
  if (elmStatusRow) {
    const hasRememberedElm = WIKI_MEMBER_PAT && !!cfg.rememberElmKey && !!cfg.elmKey;
    elmStatusRow.hidden = !hasRememberedElm;
    if (elmStatusText && hasRememberedElm) {
      elmStatusText.textContent = cfg.token
        ? 'ELM API key remembered on this device for this wiki account.'
        : 'ELM API key remembered on this device (bound to your last verified wiki account).';
    }
  }
  if (isElm) updateElmKeyHint();
}

function reconcileStoredCredentials({ notifyIfInvalidated = false } = {}) {
  if (!WIKI_PAT_PERSISTABLE) return { changed: false, invalidated: false };
  const next = loadRememberedPatStateSync();
  const nextVersion = next?.version || '';
  if (nextVersion === persistedCredVersion) return { changed: false, invalidated: false };

  // Record was cleared in another tab
  if (!next) {
    persistedCredVersion = '';
    if (cfg.rememberToken || cfg.rememberElmKey || cfg.token || cfg.elmKey) {
      expirePatSession(
        notifyIfInvalidated ? 'Saved credentials were cleared in another tab.' : '',
        { clearStored: false, clearMemorySecrets: true },
      );
      if (!activeSession().messages.length) renderEmptyState();
      return { changed: true, invalidated: true };
    }
    return { changed: true, invalidated: false };
  }

  // Account switched in another tab
  if (patAccount && next.account && next.account !== patAccount) {
    persistedCredVersion = '';
    expirePatSession(
      notifyIfInvalidated ? 'Wiki account changed in another tab. Verify or reload to switch.' : '',
      { clearStored: false, clearMemorySecrets: true },
    );
    if (!activeSession().messages.length) renderEmptyState();
    return { changed: true, invalidated: true };
  }

  // Same-account credential update (e.g., Forget ELM key, uncheck Remember, or same-account PAT rotation)
  const previousToken = cfg.token;
  persistedCredVersion = nextVersion;
  if (next.account) patAccount = next.account;

  if (next.rememberToken && next.token) {
    if (cfg.rememberToken || !cfg.token) {
      cfg.token = next.token;
      cfg.rememberToken = true;
    }
  } else if (cfg.rememberToken) {
    cfg.rememberToken = false;
  }

  if (WIKI_MEMBER_PAT) {
    if (!next.rememberElmKey || !next.elmKey) {
      if (cfg.rememberElmKey) {
        cfg.elmKey = '';
        cfg.rememberElmKey = false;
        rememberedElmAccount = '';
        elmModels = [];
        cfgElmKey.value = '';
        cfgRememberElmKey.checked = false;
        if (cfg.provider === 'elm') {
          cfg.provider = 'local';
          cfg.model = '';
        }
        if (cfgProvider.value === 'elm') cfgProvider.value = 'local';
      }
    } else if (cfg.rememberElmKey || !cfg.elmKey) {
      cfg.elmKey = next.elmKey;
      cfg.rememberElmKey = true;
      rememberedElmAccount = next.account || patAccount;
      cfgElmKey.value = next.elmKey;
      cfgRememberElmKey.checked = true;
    }
  }

  patUi?.update(!!cfg.token, { remembered: !!cfg.rememberToken, unverified: patUnverified });
  syncSettingsProviderUi();
  if (!settingsSheetOverlay.hidden) {
    cfgRememberToken.checked = !!cfg.rememberToken;
    cfgRememberElmKey.checked = !!cfg.rememberElmKey;
    renderSettingsModelSelect();
  }
  renderModelPillAndHint();
  syncSendButton();
  if (cfg.token && cfg.token !== previousToken) {
    patUnverified = true;
    patUi?.update(true, { remembered: !!cfg.rememberToken, unverified: true });
    syncSendButton();
    patAlert.hidden = true;
    patAlert.textContent = '';
    checkHealth(true);
  }
  return { changed: true, invalidated: false };
}

async function forgetRememberedElmKey() {
  reconcileStoredCredentials();
  cfg = {
    ...cfg,
    elmKey: '',
    rememberElmKey: false,
    ...(cfg.provider === 'elm' ? { provider: 'local', model: '' } : {}),
  };
  rememberedElmAccount = '';
  elmModels = [];
  cfgElmKey.value = '';
  cfgRememberElmKey.checked = false;
  if (cfgProvider.value === 'elm') cfgProvider.value = 'local';
  if (!cfg.rememberToken) {
    if (!cfg.token) patAccount = '';
    persistedCredVersion = '';
    if (WIKI_PAT_PERSISTABLE) await clearRememberedPatState();
  } else if (WIKI_PAT_PERSISTABLE) {
    const res = await saveRememberedPatState(
      { ...cfg, account: patAccount },
      undefined,
      undefined,
      undefined,
      undefined,
      { expectedVersion: persistedCredVersion },
    );
    if (res?.ok) persistedCredVersion = res.record?.version || '';
  }
  syncSettingsProviderUi();
  renderSettingsModelSelect();
  renderModelPillAndHint();
  showSettingsDiag('Saved ELM API key forgotten from this device.');
  toast('Saved ELM API key forgotten');
}

function resetSecretInputs() {
  for (const btn of $$('.reveal-btn')) {
    const target = document.getElementById(btn.dataset.target);
    if (target) target.type = 'password';
    btn.textContent = 'Show';
  }
}

function openSettingsSheet() {
  closeMobileSidebar();
  if (WIKI_PAT_PERSISTABLE) reconcileStoredCredentials();
  resetSecretInputs();
  cfgUrl.value = cfg.serverUrl;
  cfgToken.value = WIKI_PAT_REQUESTED ? '' : cfg.token;
  cfgRememberToken.checked = !!cfg.rememberToken;
  cfgProvider.value = cfg.provider === 'elm' ? 'elm' : 'local';
  cfgElmKey.value = cfg.elmKey;
  cfgRememberElmKey.checked = !!cfg.rememberElmKey;
  if (cfgTopK) cfgTopK.value = String(normalizeTopK(cfg.topK));
  cfgOnCampusOnly.checked = !!cfg.onCampusOnly;
  patUi?.update(!!cfg.token, { remembered: !!cfg.rememberToken, unverified: patUnverified });
  syncSettingsProviderUi();
  renderSettingsModelSelect();
  showSettingsDiag('');
  settingsSheetOverlay.hidden = false;
}

function closeSettingsSheet() {
  resetSecretInputs();
  settingsSheetOverlay.hidden = true;
}

function resetPatChats() {
  if (inFlight) {
    inFlight.abortCtrl.abort();
    inFlight.ui = null;
  }
  store = loadSessions(null);
  chatInputEl.value = '';
  renderChatList();
  renderActiveSession();
}

function setStatusForMissingPat() {
  setConnectionStatus(WIKI_PAT_AVAILABLE ? 'Wiki PAT required' : 'PAT access unavailable',
    WIKI_PAT_AVAILABLE ? 'Verify your PAT in Settings' : WIKI_PAT_INSTRUCTION, 'warn');
}

function handleActivePatFailure(token, { rejected, message }) {
  if (!token || token !== cfg.token || pendingPatReplacement?.committing) return;
  if (rejected) {
    rejectActivePat(token, message);
    return;
  }
  patUnverified = true;
  renderModelPillAndHint();
  if (!settingsSheetOverlay.hidden) renderSettingsModelSelect();
  if (!modelSheetOverlay.hidden) renderModelSheet();
  patAlert.hidden = false;
  patAlert.textContent = message;
  patUi?.update(true, { remembered: !!cfg.rememberToken, unverified: true });
  setConnectionStatus('Wiki verification needed', message, 'warn');
  syncSendButton();
}

function rejectActivePat(token, message) {
  if (!token || token !== cfg.token || pendingPatReplacement?.committing) return;
  if (WIKI_PAT_PERSISTABLE) {
    reconcileStoredCredentials({ notifyIfInvalidated: true });
    if (token !== cfg.token) return;
  }

  const replacement = pendingPatReplacement;
  if (replacement) replacement.revokedPrevious = true;
  const version = persistedCredVersion;
  const account = patAccount;
  const matchStored = record => record.token === token
    || (!record.token && !!version && record.version === version && record.account === account);
  expirePatSession(message, { clearStored: true, keepReplacement: !!replacement, matchStored });
}

function expirePatSession(message = '', {
  clearStored = false, clearMemorySecrets = false, keepReplacement = false, matchStored,
} = {}) {
  if (!keepReplacement) {
    patEpoch += 1;
    pendingPatReplacement = null;
  }
  healthRequest += 1;
  patUnverified = true;
  serverModels.defaultLocal = '';
  serverModels.localModels = [];
  serverModels.localAuto = false;
  clearTimeout(healthTimer);
  const hadToken = !!cfg.token;
  const wipeSecrets = hadToken || clearStored || clearMemorySecrets;
  if (hadToken) resetPatChats();
  cfg.token = '';
  if (wipeSecrets) {
    cfg.rememberToken = false;
    cfgRememberToken.checked = false;
    patAccount = '';
  }
  if (WIKI_MEMBER_PAT && wipeSecrets) {
    cfg.elmKey = '';
    cfg.rememberElmKey = false;
    rememberedElmAccount = '';
    cfgElmKey.value = '';
    cfgRememberElmKey.checked = false;
    elmModels = [];
    if (cfg.provider === 'elm') {
      cfg.provider = 'local';
      cfg.model = '';
    }
    if (cfgProvider.value === 'elm') cfgProvider.value = 'local';
  }
  if (clearStored && WIKI_PAT_PERSISTABLE) {
    persistedCredVersion = '';
    const clear = clearRememberedPatState(undefined, undefined, undefined, undefined, { match: matchStored });
    pendingCredentialClear = Promise.all([pendingCredentialClear, clear]).then(() => {});
    if (keepReplacement) pendingPatReplacement.expectedVersion = '';
  }
  patUi?.update(false);
  syncSettingsProviderUi();
  if (!settingsSheetOverlay.hidden) renderSettingsModelSelect();
  if (!modelSheetOverlay.hidden) renderModelSheet();
  renderModelPillAndHint();
  if (WIKI_PAT_AVAILABLE && !keepReplacement) btnSaveSettings.disabled = false;
  patAlert.hidden = !message;
  patAlert.textContent = message;
  setStatusForMissingPat();
  syncSendButton();
}

async function handlePatSettings() {
  if (!WIKI_PAT_AVAILABLE) return;
  if (WIKI_PAT_PERSISTABLE && !cfg.token && persistedCredVersion) {
    reconcileStoredCredentials({ notifyIfInvalidated: true });
  }
  const chosenModel = cfgModelSelect.value !== CUSTOM_MODEL_VALUE
    ? cfgModelSelect.value
    : cfgCustomModel.value.trim();
  const chosenTopK = normalizeTopK(cfgTopK?.value, cfg.topK || 5);
  const provider = WIKI_MEMBER_PAT && cfgProvider.value === 'elm' ? 'elm' : 'local';
  const previousLocalModel = cfgModelSelect.disabled && provider === 'local' && cfg.provider === 'local'
    ? cfg.model : '';
  const elmKey = WIKI_MEMBER_PAT ? cfgElmKey.value.trim() : '';
  const rememberToken = WIKI_PAT_PERSISTABLE && !!cfgRememberToken.checked;
  const rememberElmKey = WIKI_MEMBER_PAT && !!cfgRememberElmKey.checked;
  const pat = cfgToken.value.trim();
  if (elmKey && (elmKey === pat || elmKey === cfg.token)) {
    showSettingsDiag('Use a separate University ELM API key.', 'err');
    return;
  }
  if (provider === 'elm') {
    const elmCheck = validateHeaderSecret(elmKey, 'ELM API key');
    if (!elmCheck.ok) {
      showSettingsDiag(elmCheck.error, 'err');
      return;
    }
  }
  cfgToken.value = '';
  // If a verified PAT is already active and the token field was left blank, update model/topK
  // and remember preferences without wiping the active session.
  if (!pat && cfg.token) {
    if (patUnverified) {
      btnSaveSettings.disabled = true;
      showSettingsDiag('Verifying wiki PAT…');
      const epoch = patEpoch;
      const result = await checkHealth(true);
      if (epoch === patEpoch) {
        btnSaveSettings.disabled = false;
        if (!result.superseded) showSettingsDiag(result.message, result.ok ? 'ok' : 'err');
      }
      return;
    }
    // Guard against stale tabs: if credentials were cleared, rotated, or had ELM forgotten in
    // another tab since this tab loaded/saved, reconcile instead of overwriting newer state.
    if (WIKI_PAT_PERSISTABLE && (cfg.rememberToken || cfg.rememberElmKey || persistedCredVersion)) {
      const { changed, invalidated } = reconcileStoredCredentials({ notifyIfInvalidated: true });
      if (invalidated) {
        showSettingsDiag('Saved credentials changed in another tab. Paste a PAT to reconnect.', 'err');
        return;
      }
      if (changed) {
        showSettingsDiag('Saved credentials were updated in another tab. Settings refreshed — review and save again.');
        return;
      }
    }
    const nextCfg = {
      ...cfg,
      provider,
      elmKey,
      model: chosenModel,
      topK: chosenTopK,
      rememberToken,
      rememberElmKey,
    };
    if (WIKI_PAT_PERSISTABLE) {
      const saveRes = await saveRememberedPatState(
        { ...nextCfg, account: patAccount },
        undefined,
        undefined,
        undefined,
        undefined,
        { expectedVersion: persistedCredVersion },
      );
      if (saveRes?.stale) {
        reconcileStoredCredentials({ notifyIfInvalidated: true });
        showSettingsDiag('Saved credentials were updated in another tab. Settings refreshed — review and save again.');
        return;
      }
      persistedCredVersion = saveRes?.record?.version || '';
    }
    cfg = nextCfg;
    rememberedElmAccount = rememberElmKey && elmKey ? patAccount : '';
    patUi?.update(true, { remembered: !!cfg.rememberToken });
    syncSettingsProviderUi();
    refreshElmModelsIfNeeded();
    renderModelPillAndHint();
    closeSettingsSheet();
    toast(cfg.rememberToken || cfg.rememberElmKey ? 'Settings saved on this device' : 'Settings updated');
    return;
  }
  const prevToken = cfg.token;
  const prevAccount = patAccount;
  const prevElmKey = cfg.elmKey;
  const prevElmAccount = rememberedElmAccount || prevAccount;
  const hadActiveToken = !!prevToken;
  if (!hadActiveToken) expirePatSession();
  const opEpoch = ++patEpoch;
  const replacement = { expectedVersion: persistedCredVersion, revokedPrevious: false };
  if (hadActiveToken && pat === prevToken) {
    replacement.recheckingToken = prevToken;
    healthRequest += 1;
    clearTimeout(healthTimer);
    patUnverified = true;
    syncSendButton();
  }
  pendingPatReplacement = replacement;
  btnSaveSettings.disabled = true;
  showSettingsDiag('Verifying wiki PAT…');
  try {
    const { token: verifiedToken, health } = await exchangeWikiPat(pat);
    if (opEpoch !== patEpoch) return;
    await pendingCredentialClear;
    if (opEpoch !== patEpoch) return;
    if (WIKI_PAT_PERSISTABLE &&
        replacement.expectedVersion !== (loadRememberedPatStateSync()?.version || '')) {
      reconcileStoredCredentials({ notifyIfInvalidated: true });
      showSettingsDiag('Saved credentials changed in another tab. Review Settings and enter the PAT again.', 'err');
      return;
    }
    const nextAccount = typeof health.pat_account === 'string' ? health.pat_account.trim() : '';
    const changedAccount = hadActiveToken && patAccountChanged(prevAccount, nextAccount, prevToken, verifiedToken);
    if (changedAccount) resetPatChats();
    // Prevent a previously loaded/remembered ELM key from crossing Wiki accounts, including when
    // only the ELM key was remembered and no prior PAT was active after reload.
    const samePreFilledElm = !!prevElmKey && !!elmKey && elmKey === prevElmKey;
    const elmAccountMismatch = samePreFilledElm && (
      changedAccount
      || !prevElmAccount
      || !nextAccount
      || prevElmAccount !== nextAccount
    );
    const clearElm = elmAccountMismatch || (samePreFilledElm && replacement.revokedPrevious);
    const nextRememberElmKey = !clearElm && rememberElmKey;
    const retainedModel = prevAccount && prevAccount === nextAccount ? previousLocalModel : '';
    const nextModel = provider === 'local' && changedAccount ? '' : chosenModel || retainedModel;
    const nextCfg = {
      ...cfg,
      token: verifiedToken,
      topK: chosenTopK,
      rememberToken,
      rememberElmKey: nextRememberElmKey,
      ...(clearElm ? { provider: 'local', elmKey: '', model: '' } : { provider, elmKey, model: nextModel }),
    };
    replacement.committing = true;
    healthRequest += 1;
    if (WIKI_PAT_PERSISTABLE) {
      const save = await saveRememberedPatState(
        { ...nextCfg, account: nextAccount }, undefined, undefined, undefined, undefined,
        { expectedVersion: replacement.expectedVersion },
      );
      if (opEpoch !== patEpoch) return;
      if (save?.stale) {
        reconcileStoredCredentials({ notifyIfInvalidated: true });
        showSettingsDiag('Saved credentials changed in another tab. Review Settings and enter the PAT again.', 'err');
        return;
      }
      persistedCredVersion = save?.record?.version || '';
    }
    if (retainedModel) {
      // Only offer the retained selection once the new session has reported its catalog.
      serverModels.localModels = [];
      serverModels.localAuto = false;
    }
    cfg = nextCfg;
    pendingPatReplacement = null;
    patAccount = nextAccount;
    rememberedElmAccount = nextRememberElmKey && elmKey ? nextAccount : '';
    if (clearElm) {
      elmModels = [];
      cfgElmKey.value = '';
    }
    patAlert.hidden = true;
    patAlert.textContent = '';
    patUi?.update(true, { remembered: !!cfg.rememberToken });
    syncSettingsProviderUi();
    syncSendButton();
    renderModelPillAndHint();
    if (!activeSession().messages.length) renderEmptyState();
    closeSettingsSheet();
    toast(
      elmAccountMismatch
        ? 'Wiki PAT verified for a different account — previous ELM key was cleared'
        : (hadActiveToken ? 'Wiki PAT replaced and verified' : (cfg.rememberToken ? 'Wiki PAT verified & saved on this device' : 'Wiki PAT verified')),
    );
    await checkHealth(true, false, health);
  } catch (err) {
    if (opEpoch !== patEpoch) return;
    if (hadActiveToken && !replacement.revokedPrevious) {
      if (pat === prevToken) {
        handleActivePatFailure(prevToken, { rejected: err.patRejected === true, message: err.message });
        showSettingsDiag(err.message, 'err');
        return;
      }
      showSettingsDiag(`Replacement PAT failed: ${err.message} Previous PAT was kept.`, 'err');
    } else {
      expirePatSession(err.message, { clearStored: false });
      showSettingsDiag(err.message, 'err');
    }
  } finally {
    if (opEpoch === patEpoch) {
      pendingPatReplacement = null;
      btnSaveSettings.disabled = false;
    }
  }
}

async function handleSaveSettings() {
  if (WIKI_PAT_REQUESTED) return handlePatSettings();
  const norm = normalizeServerUrl(cfgUrl.value);
  if (!norm.ok) {
    showSettingsDiag(norm.error, 'err');
    return;
  }
  const tokCheck = validateHeaderSecret(cfgToken.value, 'Lab access token');
  if (!tokCheck.ok) {
    showSettingsDiag(tokCheck.error, 'err');
    return;
  }

  const prov = cfgProvider.value === 'elm' ? 'elm' : 'local';
  let cleanElmKey = cfgElmKey.value.trim();
  if (prov === 'elm') {
    const elmCheck = validateHeaderSecret(cleanElmKey, 'ELM API key');
    if (!elmCheck.ok) {
      updateElmKeyHint();
      showSettingsDiag(elmCheck.error, 'err');
      return;
    }
    cleanElmKey = elmCheck.value;
  }

  const chosenModel = cfgModelSelect.value !== CUSTOM_MODEL_VALUE
    ? cfgModelSelect.value
    : cfgCustomModel.value.trim();

  if (cfg.serverUrl !== norm.url || cfg.token !== tokCheck.value) {
    serverModels.defaultLocal = '';
    serverModels.localModels = [];
    serverModels.localAuto = false;
    serverModels.healthChecked = false;
    serverModels.onCampusElmOrgs = null;
  }

  cfg = {
    serverUrl: norm.url,
    token: tokCheck.value,
    rememberToken: !!cfgRememberToken.checked,
    provider: prov,
    elmKey: cleanElmKey,
    rememberElmKey: !!cfgRememberElmKey.checked,
    topK: normalizeTopK(cfgTopK?.value),
    onCampusOnly: WIKI_MEMBER_PAT || !!cfgOnCampusOnly.checked,
    model: chosenModel,
  };
  saveConfig(cfg);
  renderPrivacyBanner();
  renderModelPillAndHint();
  if (!activeSession().messages.length) renderEmptyState();

  btnSaveSettings.disabled = true;
  btnSaveSettings.textContent = 'Testing connection…';
  showSettingsDiag(prov === 'elm' ? 'Checking Lab Wiki RAG server and ELM API key…' : 'Checking Lab Wiki RAG server…');

  const [ragRes, elmRes] = await Promise.all([
    checkHealth(true),
    prov === 'elm' ? testElmKey(cleanElmKey) : Promise.resolve({ ok: true, models: [], error: '' }),
  ]);
  if (prov === 'elm' && elmRes.ok && elmRes.models.length) {
    elmModels = elmRes.models;
    renderSettingsModelSelect();
    renderModelPillAndHint();
  }

  btnSaveSettings.disabled = false;
  btnSaveSettings.textContent = 'Save & test connection';

  if (ragRes.superseded) return;
  if (ragRes.ok && elmRes.ok) {
    const extra = prov === 'elm' ? ` · ELM key verified (${elmRes.models.length} chat models).` : '';
    showSettingsDiag(`✅ ${ragRes.message}${extra}`, 'ok');
    toast(prov === 'elm' ? 'Connected to Lab Wiki & ELM' : 'Connected to Lab Wiki RAG server');
    setTimeout(closeSettingsSheet, 500);
  } else if (!ragRes.ok) {
    showSettingsDiag(ragRes.message, 'err');
  } else {
    showSettingsDiag(`Lab Wiki server connected, but ELM check failed: ${elmRes.error}`, 'err');
  }
}

// ---- Wire Events ----
function wireEvents() {
  btnMenu.addEventListener('click', toggleSidebar);
  btnCloseSidebar.addEventListener('click', closeMobileSidebar);
  sidebarScrim.addEventListener('click', closeMobileSidebar);

  btnSidebarHome.addEventListener('click', startNewChat);
  btnSidebarNew.addEventListener('click', startNewChat);
  btnTopNew.addEventListener('click', startNewChat);
  btnTopHome.addEventListener('click', startNewChat);

  btnTopSettings.addEventListener('click', openSettingsSheet);
  btnSidebarSettings.addEventListener('click', openSettingsSheet);
  btnCloseSettings.addEventListener('click', closeSettingsSheet);
  settingsSheetOverlay.addEventListener('click', e => {
    if (e.target === settingsSheetOverlay) closeSettingsSheet();
  });

  btnModelPicker.addEventListener('click', openModelSheet);
  btnCloseModelSheet.addEventListener('click', closeModelSheet);
  modelSheetOverlay.addEventListener('click', e => {
    if (e.target === modelSheetOverlay) closeModelSheet();
  });

  btnSidebarHealth.addEventListener('click', () => {
    if (!cfg.token) openSettingsSheet();
    else checkHealth(false);
  });

  btnTheme.addEventListener('click', () => {
    const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    applyTheme(next);
  });

  chatSearchEl.addEventListener('input', () => {
    searchFilter = chatSearchEl.value;
    renderChatList();
  });

  chatMessagesEl.addEventListener('scroll', updateScrollButton, { passive: true });
  btnScrollBottom.addEventListener('click', () => scrollToBottom(true));

  chatInputEl.addEventListener('input', autoResizeInput);
  chatInputEl.addEventListener('focus', () => scheduleViewportResync([0, 80, 240, 400]));
  chatInputEl.addEventListener('blur', () => scheduleViewportResync([60, 260]));
  chatInputEl.addEventListener('keydown', e => {
    if (e.isComposing) return;
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      sendQuery(chatInputEl.value);
      return;
    }
    // On desktop / hardware keyboard (fine pointer), Enter sends; on touch phones, Enter adds a newline
    if (e.key === 'Enter' && !e.shiftKey && !IS_COARSE_POINTER()) {
      e.preventDefault();
      sendQuery(chatInputEl.value);
    }
  });

  btnSend.addEventListener('click', () => sendQuery(chatInputEl.value));
  btnStop.addEventListener('click', () => inFlight?.abortCtrl?.abort());

  // Settings form events
  $$('.chip-btn[data-url]').forEach(btn => {
    btn.addEventListener('click', () => {
      cfgUrl.value = btn.dataset.url || '';
    });
  });

  $$('.reveal-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      const target = document.getElementById(btn.dataset.target);
      if (!target) return;
      const showing = target.type === 'text';
      target.type = showing ? 'password' : 'text';
      btn.textContent = showing ? 'Show' : 'Hide';
    });
  });

  cfgProvider.addEventListener('change', () => {
    syncSettingsProviderUi();
    renderSettingsModelSelect(cfgProvider.value === 'elm' ? 'elm' : 'local', '');
  });
  cfgElmKey.addEventListener('input', updateElmKeyHint);
  cfgOnCampusOnly.addEventListener('change', () => {
    renderSettingsModelSelect();
  });
  cfgModelSelect.addEventListener('change', () => {
    const isCustom = cfgModelSelect.value === CUSTOM_MODEL_VALUE;
    cfgCustomModel.hidden = !isCustom;
    updateSettingsModelHint();
    if (isCustom) cfgCustomModel.focus();
  });

  btnSaveSettings.addEventListener('click', handleSaveSettings);
  btnForgetElmKey?.addEventListener('click', forgetRememberedElmKey);

  if (WIKI_PAT_PERSISTABLE) {
    window.addEventListener('storage', e => {
      if (e.key !== null && e.key !== WIKI_PAT_STORAGE_KEY) return;
      reconcileStoredCredentials({ notifyIfInvalidated: true });
    });
  }

  btnClearAllChats.addEventListener('click', () => {
    if (inFlight) { toast('Wait for the current answer to finish', true); return; }
    if (!confirm('Delete all saved Wiki Assist chats on this device?')) return;
    const fresh = createEmptySession();
    store = { activeId: fresh.id, sessions: [fresh] };
    saveSessions(store);
    renderChatList();
    renderActiveSession();
    closeSettingsSheet();
    toast('All saved chats cleared');
  });

  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') {
      if (!modelSheetOverlay.hidden) closeModelSheet();
      else if (!settingsSheetOverlay.hidden) closeSettingsSheet();
      else closeMobileSidebar();
    }
  });

  const resumeHealth = () => {
    if (!cfg.token || resumeCheck?.token === cfg.token) return;
    const check = { token: cfg.token };
    resumeCheck = check;
    const needsModels = WIKI_PAT_REQUESTED && patUnverified;
    if (WIKI_PAT_REQUESTED) {
      patUnverified = true;
      syncSendButton();
    }
    checkHealth(true, !needsModels).finally(() => {
      if (resumeCheck === check) resumeCheck = null;
    });
  };
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) clearTimeout(healthTimer);
    else resumeHealth();
  });
  window.addEventListener('pageshow', event => {
    if (event.persisted) resumeHealth();
  });
}

// ---- PWA Service Worker Registration ----
function registerServiceWorker() {
  if ('serviceWorker' in navigator && (location.protocol === 'https:' || location.hostname === 'localhost' || location.hostname === '127.0.0.1')) {
    navigator.serviceWorker.register('./sw.js').catch(() => { /* ignore if blocked */ });
  }
}

// ---- Init ----
async function restoreRememberedPatBackup() {
  if (!WIKI_PAT_PERSISTABLE || cfg.token || cfg.elmKey) return;
  const bootEpoch = patEpoch;
  const backup = await loadRememberedPatStateAsync(
    undefined, undefined, undefined, () => patEpoch === bootEpoch && !cfg.token && !cfg.elmKey,
  );
  if (!backup || patEpoch !== bootEpoch || cfg.token || cfg.elmKey) return;
  const prefs = loadPatPrefsSync();
  patAccount = backup.account || '';
  rememberedElmAccount = backup.rememberElmKey ? (backup.account || '') : '';
  persistedCredVersion = backup.version || '';
  cfg = {
    ...cfg,
    token: backup.token,
    elmKey: backup.elmKey,
    rememberToken: backup.rememberToken,
    rememberElmKey: backup.rememberElmKey,
    provider: prefs?.provider || (backup.elmKey ? 'elm' : 'local'),
    model: prefs?.model || '',
    topK: prefs?.topK ?? cfg.topK,
  };
  patUi?.update(!!cfg.token, { remembered: !!cfg.rememberToken, unverified: patUnverified });
  syncSettingsProviderUi();
  renderModelPillAndHint();
  if (!activeSession().messages.length) renderEmptyState();
  syncSendButton();
  if (cfg.token) checkHealth(true);
}

function init() {
  $('#appVersion').textContent = `v${APP_VERSION}`;
  initStandaloneMode();
  initTheme();
  initViewportSync();
  if (WIKI_PAT_REQUESTED) {
    patUi = preparePatFields(cfgToken, cfgRememberToken, cfgProvider, btnSaveSettings, {
      allowRemember: WIKI_PAT_PERSISTABLE,
      onClear: () => {
        expirePatSession('', { clearStored: true });
        if (!activeSession().messages.length) renderEmptyState();
        showSettingsDiag('Wiki PAT cleared from this device. Paste a PAT to reconnect.');
        toast('Wiki PAT cleared');
      },
    });
    patUi?.update(!!cfg.token, { remembered: !!cfg.rememberToken, unverified: patUnverified });
    cfgUrl.readOnly = true;
    cfgRememberElmKey.closest('label').hidden = !WIKI_MEMBER_PAT;
    cfgUrl.parentElement.querySelector('.preset-row').hidden = true;
  }
  wireEvents();
  syncSidebarInert();
  renderPrivacyBanner();
  renderModelPillAndHint();
  renderChatList();
  renderActiveSession();
  syncSendButton();
  if (WIKI_PAT_PERSISTABLE && !cfg.token) {
    restoreRememberedPatBackup().then(() => {
      if (!cfg.token) checkHealth(true);
    });
  } else {
    checkHealth(true);
  }
  if (!WIKI_PAT_REQUESTED || WIKI_MEMBER_PAT) registerServiceWorker();
}

init();
