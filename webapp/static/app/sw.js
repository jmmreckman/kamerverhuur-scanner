/* Service worker van Steenhub (app + browser): pushmeldingen tonen en, zonder
   internet, een nette offline-pagina i.p.v. de foutmelding van de browser. */
const CACHE = "steenhub-v1";
const OFFLINE = "/offline";

self.addEventListener("install", e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll([OFFLINE, "/static/favicon.svg"])).then(() => self.skipWaiting()));
});

self.addEventListener("activate", e => {
  e.waitUntil(caches.keys()
    .then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", e => {
  if (e.request.mode !== "navigate") return;
  e.respondWith(fetch(e.request).catch(() => caches.match(OFFLINE)));
});

self.addEventListener("push", e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (_) { d = {tekst: e.data && e.data.text()}; }
  e.waitUntil(self.registration.showNotification(d.titel || "Steenhub", {
    body: d.tekst || "",
    icon: "/static/app/icon-192.png",
    badge: "/static/app/badge-96.png",
    tag: d.tag || undefined,
    data: {url: d.url || "/"},
  }));
});

self.addEventListener("notificationclick", e => {
  e.notification.close();
  const url = new URL((e.notification.data && e.notification.data.url) || "/", self.location.origin).href;
  e.waitUntil(self.clients.matchAll({type: "window", includeUncontrolled: true}).then(vensters => {
    for (const w of vensters) {
      if (w.url.startsWith(self.location.origin) && "focus" in w) {
        return w.focus().then(v => (v || w).navigate ? (v || w).navigate(url) : null);
      }
    }
    return self.clients.openWindow(url);
  }));
});
