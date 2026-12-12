// Hosted Wiki Assist uses personal access tokens kept in memory by default,
// with optional client-side device persistence (localStorage + IndexedDB, never cookies)
// on personal devices when explicitly enabled in Settings.
const params = new URLSearchParams(globalThis.location?.search);
const pilotRequested = params.get('wiki-pat-pilot') === '1';
const ownerRequested = params.get('wiki-owner') === '1';
const ownerServer = 'https://lab-wiki-rag.tagawa-lab.org';
const loopback = ['localhost', '127.0.0.1'].includes(globalThis.location?.hostname)
  && ['http:', 'https:'].includes(globalThis.location?.protocol);
const pilot = pilotRequested && !ownerRequested && loopback;
const hosted = ['https://actinomycetes.github.io', ownerServer].includes(globalThis.location?.origin);
const owner = hosted && ownerRequested && !pilotRequested;
export const WIKI_MEMBER_PAT = hosted && !ownerRequested && !pilotRequested;
export const WIKI_PAT_REQUESTED = hosted || ownerRequested || pilotRequested;
export const WIKI_PAT_AVAILABLE = owner || WIKI_MEMBER_PAT || pilot;
export const WIKI_PAT_PERSISTABLE = owner || WIKI_MEMBER_PAT;
export const WIKI_PAT_STORAGE_KEY = owner ? 'tn.mobileWikiPat:owner' : 'tn.mobileWikiPat:member';
export const WIKI_PAT_PREFS_KEY = owner ? 'tn.mobileWikiPatPrefs:owner' : 'tn.mobileWikiPatPrefs:member';
const PAT_IDB_NAME = 'thistle-wiki-assist-auth';
const PAT_IDB_STORE = 'kv';
export const WIKI_PAT_INSTRUCTION = ownerRequested
  ? 'Open owner PAT access from the official Thistle Notebook site.'
  : 'Open the local PAT pilot at localhost or 127.0.0.1 on the machine running it.';
export const wikiPatServer = hosted ? ownerServer : globalThis.location?.origin;
export const WIKI_STATUS_POLL_MS = 300_000;

function makeCredVersion() {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
}

function sanitizeRememberedPatPayload(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const token = typeof raw.token === 'string' ? raw.token.trim() : '';
  const elmKey = WIKI_MEMBER_PAT && typeof raw.elmKey === 'string' ? raw.elmKey.trim() : '';
  const account = typeof raw.account === 'string' ? raw.account.trim() : '';
  const version = typeof raw.version === 'string' ? raw.version.trim() : '';
  const rememberToken = !!raw.rememberToken && !!token;
  const rememberElmKey = WIKI_MEMBER_PAT && !!raw.rememberElmKey && !!elmKey;
  if (!rememberToken && !rememberElmKey) return null;
  return {
    token: rememberToken ? token : '',
    elmKey: rememberElmKey ? elmKey : '',
    account,
    version,
    rememberToken,
    rememberElmKey,
    savedAt: Number(raw.savedAt) || Date.now(),
  };
}

function sanitizePatPrefs(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const provider = WIKI_MEMBER_PAT && raw.provider === 'elm' ? 'elm' : 'local';
  const model = typeof raw.model === 'string' ? raw.model.trim() : '';
  const topK = Number.isFinite(Number(raw.topK)) ? Math.max(1, Math.min(20, Math.round(Number(raw.topK)))) : null;
  return { provider, model, topK };
}

function openPatIdb(idb = globalThis.indexedDB) {
  if (!idb || typeof idb.open !== 'function') return Promise.resolve(null);
  return new Promise(resolve => {
    try {
      const req = idb.open(PAT_IDB_NAME, 1);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(PAT_IDB_STORE)) {
          db.createObjectStore(PAT_IDB_STORE);
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => resolve(null);
      req.onblocked = () => resolve(null);
    } catch {
      resolve(null);
    }
  });
}

let pendingPatIdbWrite = Promise.resolve();

function idbWritePat(key, value, idb = globalThis.indexedDB, match) {
  pendingPatIdbWrite = pendingPatIdbWrite.then(() => writePatToIdb(key, value, idb, match));
  return pendingPatIdbWrite;
}

async function writePatToIdb(key, value, idb, match) {
  const db = await openPatIdb(idb);
  if (!db) return;
  await new Promise(resolve => {
    try {
      const tx = db.transaction(PAT_IDB_STORE, 'readwrite');
      const records = tx.objectStore(PAT_IDB_STORE);
      if (value != null) {
        records.put(value, key);
      } else if (!match) {
        records.delete(key);
      } else {
        const request = records.get(key);
        request.onsuccess = () => {
          const current = sanitizeRememberedPatPayload(request.result);
          if (current && match(current)) records.delete(key);
        };
      }
      tx.oncomplete = () => { db.close(); resolve(); };
      tx.onerror = () => { db.close(); resolve(); };
      tx.onabort = () => { db.close(); resolve(); };
    } catch {
      try { db.close(); } catch { /* ignore */ }
      resolve();
    }
  });
}

async function idbReadPat(key, idb = globalThis.indexedDB) {
  const db = await openPatIdb(idb);
  if (!db) return null;
  return new Promise(resolve => {
    try {
      const tx = db.transaction(PAT_IDB_STORE, 'readonly');
      const req = tx.objectStore(PAT_IDB_STORE).get(key);
      req.onsuccess = () => { db.close(); resolve(req.result ?? null); };
      req.onerror = () => { db.close(); resolve(null); };
    } catch {
      try { db.close(); } catch { /* ignore */ }
      resolve(null);
    }
  });
}

export function loadPatPrefsSync(local = globalThis.localStorage, key = WIKI_PAT_PREFS_KEY) {
  if (!WIKI_PAT_PERSISTABLE || !local) return null;
  try {
    const text = local.getItem(key);
    if (!text) return null;
    return sanitizePatPrefs(JSON.parse(text));
  } catch {
    return null;
  }
}

export function savePatPrefs(prefs, local = globalThis.localStorage, prefsKey = WIKI_PAT_PREFS_KEY, credKey = WIKI_PAT_STORAGE_KEY) {
  if (!WIKI_PAT_PERSISTABLE || !local) return null;
  // Never write or resurrect credentials; only persist preferences while a remembered credential record exists.
  if (!loadRememberedPatStateSync(local, credKey)) return null;
  const clean = sanitizePatPrefs(prefs);
  if (!clean) return null;
  try { local.setItem(prefsKey, JSON.stringify(clean)); } catch { /* ignore */ }
  return clean;
}

export function loadRememberedPatStateSync(local = globalThis.localStorage, key = WIKI_PAT_STORAGE_KEY) {
  if (!WIKI_PAT_PERSISTABLE || !local) return null;
  try {
    const text = local.getItem(key);
    if (!text) return null;
    return sanitizeRememberedPatPayload(JSON.parse(text));
  } catch {
    return null;
  }
}

export async function loadRememberedPatStateAsync(
  local = globalThis.localStorage,
  idb = globalThis.indexedDB,
  key = WIKI_PAT_STORAGE_KEY,
  shouldRestore = () => true,
) {
  if (!WIKI_PAT_PERSISTABLE) return null;
  const fromLocal = loadRememberedPatStateSync(local, key);
  if (fromLocal) return fromLocal;
  const fromIdb = sanitizeRememberedPatPayload(await idbReadPat(key, idb));
  if (!shouldRestore()) return null;
  const current = loadRememberedPatStateSync(local, key);
  if (current) return current;
  if (fromIdb && local) {
    try { local.setItem(key, JSON.stringify(fromIdb)); } catch { /* ignore */ }
  }
  return fromIdb;
}

export async function clearRememberedPatState(
  local = globalThis.localStorage,
  idb = globalThis.indexedDB,
  key = WIKI_PAT_STORAGE_KEY,
  prefsKey = WIKI_PAT_PREFS_KEY,
  { match } = {},
) {
  const current = match && loadRememberedPatStateSync(local, key);
  if (current && !match(current)) return;
  try { local?.removeItem(key); } catch { /* ignore */ }
  try { local?.removeItem(prefsKey); } catch { /* ignore */ }
  await idbWritePat(key, null, idb, match);
}

export async function saveRememberedPatState(
  state,
  local = globalThis.localStorage,
  idb = globalThis.indexedDB,
  key = WIKI_PAT_STORAGE_KEY,
  prefsKey = WIKI_PAT_PREFS_KEY,
  { expectedVersion = undefined } = {},
) {
  if (!WIKI_PAT_PERSISTABLE) return null;
  if (expectedVersion !== undefined) {
    const current = loadRememberedPatStateSync(local, key);
    const currentVersion = current?.version || '';
    if (currentVersion !== expectedVersion) {
      return { ok: false, stale: true, current };
    }
  }
  const payload = sanitizeRememberedPatPayload({
    ...state,
    version: makeCredVersion(),
    savedAt: Date.now(),
  });
  if (!payload) {
    await clearRememberedPatState(local, idb, key, prefsKey);
    return expectedVersion !== undefined ? { ok: true, stale: false, record: null } : null;
  }
  try { local?.setItem(key, JSON.stringify(payload)); } catch { /* ignore */ }
  const prefs = sanitizePatPrefs(state);
  if (prefs) {
    try { local?.setItem(prefsKey, JSON.stringify(prefs)); } catch { /* ignore */ }
  }
  await idbWritePat(key, payload, idb);
  try { globalThis.navigator?.storage?.persist?.().catch?.(() => {}); } catch { /* ignore */ }
  return expectedVersion !== undefined ? { ok: true, stale: false, record: payload } : payload;
}

export async function wikiPatFailure(response, step, { verification = false } = {}) {
  if (response.ok) return null;
  const detail = (await response.json().catch(() => null))?.detail;
  const status = response.status;
  const code = detail?.code;
  const where = step + ' (HTTP ' + status + (Number.isInteger(detail?.upstream_status)
    ? ', wiki HTTP ' + detail.upstream_status : '') + ')';
  if (status === 401 && (code === 'pat_invalid' || pilot)) {
    return { rejected: true, message: where + '. Your wiki PAT was rejected. If it expired or was revoked, create a new PAT and verify it in Settings.' };
  }
  if (status === 403 && owner && code === 'pat_owner_denied') {
    return { rejected: true, message: where + '. This wiki account has not been granted owner access.' };
  }
  if (verification || status === 401 || status === 403 || code === 'pat_unavailable') {
    return { rejected: false, message: where + '. Could not verify wiki access. Retry in Settings.' };
  }
  return null;
}

export async function readVerifiedPatHealth(response) {
  const failure = await wikiPatFailure(response, 'Wiki PAT verification', { verification: true });
  if (failure) throw Object.assign(new Error(failure.message), { patRejected: failure.rejected });
  const health = await response.json().catch(() => null);
  if (health?.status !== 'ok') {
    throw new Error('Wiki PAT verification (HTTP 200) did not confirm the session. Retry in Settings.');
  }
  return health;
}

export function wikiApiUrl(server, endpoint) {
  if (owner) return `${ownerServer}/api/owner/${endpoint}`;
  if (WIKI_MEMBER_PAT && endpoint !== 'chat') return `${ownerServer}/api/member/${endpoint}`;
  return `${server}/api/${endpoint}`;
}

export function wikiPatRequest(token, model, topK) {
  if (!WIKI_PAT_AVAILABLE) return { ok: false, reason: WIKI_PAT_INSTRUCTION };
  if (!token) return { ok: false, reason: 'Verify your wiki PAT in Settings to unlock AI Assist.' };
  return { ok: true, url: wikiPatServer, token, provider: 'local',
    model: pilot ? 'synthetic-fixture' : model, topK: pilot ? 1 : (topK ?? 5) };
}

export function preparePatFields(input, remember, provider, submit, { onClear, allowRemember = false } = {}) {
  const canRemember = !!allowRemember && WIKI_PAT_PERSISTABLE;
  const rememberLabel = remember.closest('label');
  if (rememberLabel) {
    rememberLabel.style.display = canRemember ? '' : 'none';
    if (canRemember) {
      const span = rememberLabel.querySelector?.('span');
      if (span) {
        span.textContent = '';
        span.append('Remember wiki PAT on this device ');
        const small = document.createElement('small');
        small.textContent = '(personal devices only — stored in this browser origin; off = cleared when tab closes or reloads)';
        span.append(small);
      }
    }
  }
  provider.disabled = !WIKI_MEMBER_PAT;
  const label = input.labels[0];
  const note = document.createElement('p');
  if (!WIKI_PAT_AVAILABLE) {
    input.value = '';
    input.disabled = true;
    (input.closest('.secret-input-wrap') || input).style.display = 'none';
    label.style.display = 'none';
    submit.disabled = true;
    submit.style.display = 'none';
    note.textContent = WIKI_PAT_INSTRUCTION;
    label.before(note);
    return { update() {} };
  }
  label.textContent = 'University wiki personal access token';
  note.textContent = owner
    ? (canRemember
      ? 'Owner access can search the full synced index. By default, the PAT stays in memory until this page closes or reloads; enable Remember below on a personal device.'
      : 'Owner access can search the full synced index. The PAT stays in memory until you close or reload this page.')
    : WIKI_MEMBER_PAT
      ? (canRemember
        ? 'AI Assist searches the pages and attachments your wiki account can read. By default, your PAT stays in memory until this page closes or reloads; enable Remember below on a personal device.'
        : 'AI Assist searches the pages and attachments your wiki account can read. The PAT stays in memory until you close or reload this page.')
      : 'PAT pilot. This connection searches synthetic examples only.';
  const help = document.createElement('details');
  const summary = document.createElement('summary');
  summary.textContent = 'How to create a wiki PAT';
  const steps = document.createElement('ol');
  const signIn = document.createElement('li');
  const wiki = document.createElement('a');
  wiki.href = 'https://www.wiki.ed.ac.uk/';
  wiki.target = '_blank';
  wiki.rel = 'noopener noreferrer';
  wiki.textContent = 'Edinburgh University Wiki';
  signIn.append('Sign in to the ', wiki, '.');
  steps.append(signIn);
  for (const step of [
    'Open your profile picture, then Settings → Personal access tokens.',
    'Choose Create token, give it a name such as Thistle Notebook, and set an expiry.',
    'Copy the token before closing the wiki dialog. Paste it into the field below and choose Verify wiki PAT.',
  ]) {
    const item = document.createElement('li');
    item.textContent = step;
    steps.append(item);
  }
  help.append(summary, steps);

  const statusRow = document.createElement('div');
  statusRow.className = 'pat-status-row';
  const statusText = document.createElement('span');
  statusText.className = 'pat-status-text';
  const clearBtn = document.createElement('button');
  clearBtn.type = 'button';
  clearBtn.className = 'pat-clear-btn';
  clearBtn.textContent = 'Clear PAT';
  clearBtn.hidden = true;
  clearBtn.addEventListener('click', () => {
    input.value = '';
    onClear?.();
  });
  statusRow.append(statusText, clearBtn);

  label.before(note, help, statusRow);

  const update = (active, { remembered = false, unverified = false } = {}) => {
    const isActive = !!active;
    statusRow.dataset.patStatus = isActive ? 'active' : 'inactive';
    statusText.textContent = isActive
      ? (unverified ? 'Wiki PAT retained. Verify again to resume searching.' : remembered && canRemember
        ? 'Wiki PAT verified (remembered on this device).'
        : 'Wiki PAT verified (active in memory for this tab).')
      : 'No wiki PAT verified yet.';
    clearBtn.hidden = !isActive;
    input.placeholder = isActive
      ? (unverified ? 'Leave blank to retry, or paste a replacement PAT' : 'Leave blank to keep active PAT, or paste a new PAT to replace')
      : 'Paste your wiki PAT';
    submit.textContent = isActive && !unverified ? 'Save / Replace wiki PAT' : 'Verify wiki PAT';
  };
  update(false);
  return { update, statusRow, clearBtn };
}

async function fetchVerifiedPatHealth(token) {
  const response = await fetch(wikiApiUrl(wikiPatServer, 'health'), {
    cache: 'no-store', redirect: 'error',
    headers: { Authorization: 'Bearer ' + token },
  }).catch(() => { throw new Error('Wiki PAT verification could not reach the server. Retry in Settings.'); });
  return readVerifiedPatHealth(response);
}

export function patAccountChanged(previousAccount, nextAccount, previousToken, nextToken) {
  return previousAccount && nextAccount ? previousAccount !== nextAccount : previousToken !== nextToken;
}

export async function exchangeWikiPat(value) {
  if (!WIKI_PAT_AVAILABLE) throw new Error(WIKI_PAT_INSTRUCTION);
  const pat = value.trim();
  if (!/^[\x21-\x7e]{1,2048}$/.test(pat)) throw new Error('Enter the university wiki PAT by itself.');
  if (owner || WIKI_MEMBER_PAT) {
    const options = { cache: 'no-store', redirect: 'error' };
    const access = await fetch(wikiApiUrl(wikiPatServer, 'access'), options).catch(() => {
      throw new Error('Wiki access discovery could not reach the server. Retry in Settings.');
    });
    if (!access.ok || (await access.json().catch(() => null))?.mode !== (owner ? 'wiki-owner-pat' : 'wiki-member-pat')) {
      throw new Error('Wiki access discovery (HTTP ' + access.status + ') did not confirm PAT access.');
    }
    return { token: pat, health: await fetchVerifiedPatHealth(pat) };
  }
  const discovery = await fetch('/api/pat', { cache: 'no-store', redirect: 'error' });
  if (!discovery.ok || (await discovery.json().catch(() => null))?.mode !== 'wiki-pat-pilot') {
    throw new Error('Open the local PAT pilot before entering a token.');
  }
  const response = await fetch('/api/pat/session', {
    method: 'POST', redirect: 'error', cache: 'no-store',
    headers: { Authorization: `Bearer ${pat}` },
  });
  if (response.status === 401) throw new Error('The university wiki did not accept this PAT.');
  if (!response.ok) throw new Error('Could not verify the PAT with the wiki.');
  const session = (await response.json()).session;
  if (typeof session !== 'string' || !/^[\w-]+$/.test(session)) throw new Error('The pilot returned an invalid session.');
  return { token: session, health: await fetchVerifiedPatHealth(session) };
}
