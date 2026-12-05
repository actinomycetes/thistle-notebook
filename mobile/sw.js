// Minimal offline app-shell cache for Thistle AI Assist PWA.
// Strictly caches same-origin static shell assets only; never intercepts API or cross-origin requests.

const CACHE_NAME = 'thistle-wiki-assist-v0.2.1';
const SHELL_ASSETS = [
  './',
  './index.html',
  './css/mobile.css',
  './js/app.js',
  './js/rag-core.js',
  './js/md.js',
  './js/util.js',
  './js/version.js',
  './manifest.webmanifest',
  './icons/icon.svg',
];

self.addEventListener('install', event => {
  event.waitUntil(
    caches.open(CACHE_NAME).then(cache => cache.addAll(SHELL_ASSETS)).then(() => self.skipWaiting()),
  );
});

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys().then(keys => Promise.all(
      keys.filter(k => k !== CACHE_NAME).map(k => caches.delete(k)),
    )).then(() => self.clients.claim()),
  );
});

self.addEventListener('fetch', event => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // Network-first for shell assets so GitHub Pages updates appear immediately, falling back to cache offline.
  event.respondWith(
    fetch(req)
      .then(res => {
        if (res && res.ok && res.type === 'basic') {
          const clone = res.clone();
          caches.open(CACHE_NAME).then(cache => cache.put(req, clone)).catch(() => {});
        }
        return res;
      })
      .catch(() => caches.match(req)),
  );
});
