// Total Recall's service worker: the board opens as an app, and its page shell opens even without a network.
// Cards, the inbox and every API answer always come from the network, never from a cache: a decision taken on stale data is worse
// than a page that says it cannot reach the board.
const SHELL = 'tr-shell-v1';
self.addEventListener('install', (e) => { e.waitUntil(caches.open(SHELL).then((c) => c.addAll(['/board'])).catch(() => {})); self.skipWaiting(); });
self.addEventListener('activate', (e) => { e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== SHELL).map((k) => caches.delete(k))))); self.clients.claim(); });
self.addEventListener('fetch', (e) => {
  const u = new URL(e.request.url);
  if (e.request.method !== 'GET' || u.origin !== location.origin) return;
  if (u.pathname === '/board' && e.request.mode === 'navigate') {
    // network first; the cached shell only when the network is gone
    e.respondWith(fetch(e.request).then((r) => { const copy = r.clone(); if (r.ok) caches.open(SHELL).then((c) => c.put('/board', copy)); return r; })
      .catch(() => caches.match('/board')));
  }
});
