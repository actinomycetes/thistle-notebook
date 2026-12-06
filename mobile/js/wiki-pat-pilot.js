// Hosted Wiki Assist uses personal access tokens kept in memory for the current page.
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
export const WIKI_PAT_INSTRUCTION = ownerRequested
  ? 'Open owner PAT access from the official Thistle Notebook site.'
  : 'Open the local PAT pilot at localhost or 127.0.0.1 on the machine running it.';
export const wikiPatServer = hosted ? ownerServer : globalThis.location?.origin;
export const WIKI_STATUS_POLL_MS = 300_000;

export function patRejectionMessage(status) {
  if (status === 403 && owner) return 'This wiki account has not been granted owner access.';
  return (owner || WIKI_MEMBER_PAT)
    ? 'Your wiki PAT was rejected. If it expired or was revoked, create a new PAT and verify it in Settings.'
    : 'Your pilot session ended. Verify your wiki PAT again in Settings.';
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

export function preparePatFields(input, remember, provider, submit, { onClear } = {}) {
  remember.closest('label').style.display = 'none';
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
    ? 'Owner access can search the full synced index. The PAT stays in memory until you close or reload this page.'
    : WIKI_MEMBER_PAT
      ? 'AI Assist searches the pages and attachments your wiki account can read. The PAT stays in memory until you close or reload this page.'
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

  const update = active => {
    const isActive = !!active;
    statusRow.dataset.patStatus = isActive ? 'active' : 'inactive';
    statusText.textContent = isActive
      ? 'Wiki PAT verified (active in memory for this tab).'
      : 'No wiki PAT verified yet.';
    clearBtn.hidden = !isActive;
    input.placeholder = isActive
      ? 'Leave blank to keep active PAT, or paste a new PAT to replace'
      : 'Paste your wiki PAT';
    submit.textContent = isActive ? 'Save / Replace wiki PAT' : 'Verify wiki PAT';
  };
  update(false);
  return { update, statusRow, clearBtn };
}

export async function fetchVerifiedPatHealth(token) {
  const response = await fetch(wikiApiUrl(wikiPatServer, 'health'), {
    cache: 'no-store', redirect: 'error',
    headers: { Authorization: `Bearer ${token}` },
  });
  if (response.status === 401 || response.status === 403) throw new Error(patRejectionMessage(response.status));
  if (!response.ok) throw new Error(`Could not verify the PAT with the wiki (HTTP ${response.status}).`);
  const health = await response.json();
  if (health?.status !== 'ok') throw new Error('The Wiki backend did not confirm the PAT session.');
  return health;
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
    const access = await fetch(wikiApiUrl(wikiPatServer, 'access'), options);
    if (!access.ok || (await access.json().catch(() => null))?.mode !== (owner ? 'wiki-owner-pat' : 'wiki-member-pat')) {
      throw new Error('Wiki PAT access is unavailable on this server.');
    }
    await fetchVerifiedPatHealth(pat);
    return pat;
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
  return session;
}
