// Minimal offline app-shell cache for Thistle Wiki Assist PWA.
// Strictly caches declared app-shell static assets in an app-owned cache namespace;
// never deletes sibling app caches and never intercepts or stores non-shell requests.

const CACHE_PREFIX = 'thistle-wiki-assist-';
const CACHE_NAME = `${CACHE_PREFIX}v0.2.2`;
const SHELL_ASSETS = [
  './',
  './index.html',
  './css/mobile.css',
  './js/app.js',
  './js/rag-core.js',
  './js/wiki-pat-pilot.js',
  './js/md.js',
  './js/util.js',
  './js/version.js',
  './manifest.webmanifest',
  './icons/icon.svg',
  './icons/apple-touch-icon.png',
  './icons/icon-192.png',
  './icons/icon-512.png',
];

function shellUrls() {
  const scope = self.registration?.scope || self.location.href;
  return new Set(SHELL_ASSETS.map(asset => new URL(asset, scope).href));
}

self.addEventListener('install', event => {
  const urls = [...shellUrls()];
  event.waitUntil(
    caches.open(CACHE_NAME).then(cache => cache.addAll(urls)).then(() => self.skipWaiting()),
  );
});

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys().then(keys => Promise.all(
      keys
        .filter(k => k.startsWith(CACHE_PREFIX) && k !== CACHE_NAME)
        .map(k => caches.delete(k)),
    )).then(() => self.clients.claim()),
  );
});

self.addEventListener('fetch', event => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (!shellUrls().has(url.href)) return;

  // Network-first for declared shell assets so GitHub Pages updates appear immediately,
  // falling back strictly to this app's own cache when offline.
  event.respondWith(
    fetch(req)
      .then(res => {
        if (res && res.ok && res.type === 'basic') {
          const clone = res.clone();
          caches.open(CACHE_NAME).then(cache => cache.put(req, clone)).catch(() => {});
        }
        return res;
      })
      .catch(() => caches.open(CACHE_NAME).then(cache => cache.match(req))),
  );
});
