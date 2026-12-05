// Opt-in authentication demo. The real PAT is exchanged only at the page's pilot origin.
export const PAT_PILOT = new URLSearchParams(globalThis.location?.search).get('wiki-pat-pilot') === '1';
export const PAT_PILOT_MODEL = 'synthetic-fixture';

export function pilotRequest(token) {
  if (!token) return { ok: false, reason: 'Verify your wiki PAT in Settings to unlock AI Assist.' };
  return { ok: true, url: location.origin, token, provider: 'local', model: PAT_PILOT_MODEL, topK: 1 };
}

export function preparePatFields(input, remember, provider, submit) {
  input.labels[0].textContent = 'University wiki personal access token';
  input.placeholder = 'Paste your wiki PAT';
  remember.closest('label').style.display = 'none';
  provider.disabled = true;
  submit.textContent = 'Verify wiki PAT';
  const note = document.createElement('p');
  note.textContent = 'PAT pilot. This connection searches synthetic examples only.';
  input.labels[0].before(note);
}

export async function exchangeWikiPat(value) {
  const pat = value.trim();
  if (!/^[\x21-\x7e]+$/.test(pat)) throw new Error('Enter the university wiki PAT by itself.');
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
