/* 总控台 Service Worker：静态壳 network-first（有网取新、断网回退缓存），API 永不缓存 */
const CACHE = 'zongkongtai-v2';
const ASSETS = [
  '/',
  '/static/style.css',
  '/static/app.js',
  '/static/echarts.min.js',
  '/manifest.webmanifest',
  '/static/icons/icon-192.png',
  '/static/icons/icon-512.png'
];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(ASSETS)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))).then(() => self.clients.claim()));
});

self.addEventListener('fetch', (e) => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith('/api/') || url.pathname === '/health') return; // 网络直连
  // network-first：保证部署后客户端不会长期卡在旧 app.js/style.css
  e.respondWith(
    fetch(req).then((res) => {
      if (res && res.ok && (url.pathname.startsWith('/static/') || url.pathname === '/' || url.pathname === '/manifest.webmanifest')) {
        const clone = res.clone();
        caches.open(CACHE).then((c) => c.put(req, clone));
      }
      return res;
    }).catch(() => caches.match(req).then((hit) => hit || Response.error()))
  );
});
