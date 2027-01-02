// Built into /sw.js by vite.config.ts, which fills in the version and the file list.
const CACHE = "shorttrace-__VERSION__";
const FILES = __FILES__;
// These pages work without a server. Everything else needs one.
const TOOL_PAGES = ["/tools/pocket", "/tools/compare", "/tools/xray", "/tools/stealth-edit", "/tools/qr-studio"];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE)
      .then((cache) =>
        cache.addAll(["/", ...TOOL_PAGES, ...FILES].map((url) => new Request(url, { cache: "reload" }))),
      )
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((names) =>
        Promise.all(
          names.filter((n) => n.startsWith("shorttrace-") && n !== CACHE).map((n) => caches.delete(n)),
        ),
      )
      .then(() => self.clients.claim()),
  );
});

async function fromCache(key, request) {
  const hit = await (await caches.open(CACHE)).match(key);
  return hit ?? fetch(request);
}

self.addEventListener("fetch", (event) => {
  const { request } = event;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== self.location.origin) {
    return;
  }
  const path = url.pathname.replace(/(.)\/$/, "$1");
  if (request.mode === "navigate") {
    if (TOOL_PAGES.includes(path)) {
      event.respondWith(fromCache(path, request));
    } else if (path === "/") {
      // An address shared from another app arrives in the query. The server need not see it.
      event.respondWith(
        url.search ? fromCache("/", request) : fetch(request).catch(() => fromCache("/", request)),
      );
    }
  } else if (FILES.includes(url.pathname)) {
    event.respondWith(fromCache(url.pathname, request));
  }
  // API calls, short links and receipts always go to the server and are never stored.
});
