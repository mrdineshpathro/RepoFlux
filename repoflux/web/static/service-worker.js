/* RepoFlux Service Worker — caches ONLY public static interface assets and /offline.
 * Never caches /api/, /login, credentials, authenticated HTML, or private repository files.
 */
const CACHE_NAME = "repoflux-shell-v1.3.0";
const PUBLIC_ASSETS = [
  "/offline",
  "/manifest.json",
  "/static/css/theme.css",
  "/static/css/app.css",
  "/static/js/api.js",
  "/static/js/charts.js",
  "/static/js/app.js",
  "/static/js/views_core.js",
  "/static/js/views_media.js",
  "/static/js/views_ops.js",
  "/static/js/views_admin.js",
  "/static/js/login.js",
  "/static/icons/icon.svg",
  "/static/icons/favicon.svg",
  "/static/icons/icon-192.png",
  "/static/images/logo.svg"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(PUBLIC_ASSETS)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener("message", (event) => {
  if (event.data && event.data.type === "CLEAR_CACHES") {
    event.waitUntil(caches.keys().then((keys) => Promise.all(keys.map((k) => caches.delete(k)))));
  }
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  // Never intercept or cache API calls, SSE streams, auth routes, or downloads.
  if (url.pathname.startsWith("/api/") || url.pathname === "/login") return;

  if (url.pathname.startsWith("/static/") || url.pathname === "/manifest.json") {
    event.respondWith(
      caches.match(req).then((cached) =>
        cached || fetch(req).then((res) => {
          if (res.ok && res.type === "basic") {
            const copy = res.clone();
            caches.open(CACHE_NAME).then((c) => c.put(req, copy));
          }
          return res;
        })
      )
    );
    return;
  }

  // Navigation requests: network-first, fall back only to unauthenticated /offline status page.
  if (req.mode === "navigate") {
    event.respondWith(fetch(req).catch(() => caches.match("/offline")));
  }
});
