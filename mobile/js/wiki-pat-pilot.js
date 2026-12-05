// Opt-in authentication demo. The real PAT is exchanged only at the page's pilot origin.
export const PAT_PILOT_REQUESTED = new URLSearchParams(globalThis.location?.search).get('wiki-pat-pilot') === '1';
const loopback = ['localhost', '127.0.0.1'].includes(globalThis.location?.hostname)
  && ['http:', 'https:'].includes(globalThis.location?.protocol);
export const PAT_PILOT = PAT_PILOT_REQUESTED && loopback;
export const LOCAL_PILOT_INSTRUCTION = 'Open the local PAT pilot at localhost or 127.0.0.1 on the machine running it.';
export const PAT_PILOT_MODEL = 'synthetic-fixture';

export function pilotRequest(token) {
  if (!PAT_PILOT) return { ok: false, reason: LOCAL_PILOT_INSTRUCTION };
  if (!token) return { ok: false, reason: 'Verify your wiki PAT in Settings to unlock AI Assist.' };
  return { ok: true, url: location.origin, token, provider: 'local', model: PAT_PILOT_MODEL, topK: 1 };
}

export function preparePatFields(input, remember, provider, submit) {
  remember.closest('label').style.display = 'none';
  provider.disabled = true;
  const label = input.labels[0];
  const note = document.createElement('p');
  if (!PAT_PILOT) {
    input.value = '';
    input.disabled = true;
    (input.closest('.secret-input-wrap') || input).style.display = 'none';
    label.style.display = 'none';
    submit.disabled = true;
    submit.style.display = 'none';
    note.textContent = LOCAL_PILOT_INSTRUCTION;
    label.before(note);
    return;
  }
  label.textContent = 'University wiki personal access token';
  input.placeholder = 'Paste your wiki PAT';
  submit.textContent = 'Verify wiki PAT';
  note.textContent = 'PAT pilot. This connection searches synthetic examples only.';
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
  label.before(note, help);
}

export async function exchangeWikiPat(value) {
  if (!PAT_PILOT) throw new Error(LOCAL_PILOT_INSTRUCTION);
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
