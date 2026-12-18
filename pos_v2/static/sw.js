// The server inserts a content fingerprint of the complete static directory.
const prefix = 'pos-v2-shell-'
const cacheName = prefix + '__BUILD__'
const shell = [
  '/',
  '/index.html',
  '/app.js?v=3',
  '/views.js?v=3',
  '/outbox.js?v=3',
  '/updates.js?v=3',
  '/style.css?v=3',
  '/bowl.svg',
]

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches
      .open(cacheName)
      .then((cache) => cache.addAll(shell.map((url) => new Request(url, { cache: 'reload' })))),
  )
})
// An existing page explicitly asks to switch once its local work is safe.
self.addEventListener('message', (event) => {
  if (event.data === 'ACTIVATE') event.waitUntil(self.skipWaiting())
})
self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      await self.clients.claim()
      for (const name of await caches.keys()) {
        if (name.startsWith(prefix) && name !== cacheName) await caches.delete(name)
      }
    })(),
  )
})
self.addEventListener('fetch', (event) => {
  const request = event.request,
    url = new URL(request.url)
  if (
    request.method !== 'GET' ||
    url.origin !== self.location.origin ||
    url.pathname.startsWith('/api/')
  )
    return
  const key = url.pathname === '/' ? '/' : url.pathname + url.search
  if (!shell.includes(key)) return
  event.respondWith(
    caches.open(cacheName).then(async (cache) => (await cache.match(key)) || fetch(request)),
  )
})
