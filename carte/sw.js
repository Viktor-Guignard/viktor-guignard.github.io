// Ma carte mémoire : garde l'app et ses polices sur le téléphone pour qu'elle s'ouvre sans réseau.
// Les notes ne passent jamais par ici : elles restent dans le stockage du téléphone.
const APP = 'carte-app-v1';
const FONTS = 'carte-fonts-v1';
const SHELL = ['./', 'index.html', 'manifest.webmanifest', 'icon-180.png', 'icon-192.png', 'icon-512.png'];
const FONT_CSS = 'https://fonts.googleapis.com/css2?family=Figtree:wght@400;600;800&family=Kalam:wght@400;700&display=swap';

// Polices : mises de côté dès l'installation, pour que l'app garde la même allure sans réseau.
// Un échec ici n'empêche pas l'installation : l'app s'affiche alors avec les polices du téléphone.
async function keepFonts() {
  try {
    const c = await caches.open(FONTS);
    const r = await fetch(FONT_CSS);
    if (!r.ok) return;
    await c.put(FONT_CSS, r.clone());
    const css = await r.text(), urls = [];
    css.replace(/\/\*\s*([\w-]+)\s*\*\/\s*@font-face\s*\{[^}]*?url\((https:[^)]+)\)/g, (m, sub, u) => { if (sub === 'latin' || sub === 'latin-ext') urls.push(u); });
    if (!urls.length) css.replace(/url\((https:[^)]+)\)/g, (m, u) => { urls.push(u); });
    await Promise.all(urls.map(u => fetch(u).then(x => x.ok && c.put(u, x)).catch(() => {})));
  } catch (e) {}
}

self.addEventListener('install', e => {
  e.waitUntil(Promise.all([caches.open(APP).then(c => c.addAll(SHELL)), keepFonts()]).then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
  e.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(k => k !== APP && k !== FONTS).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);

  // Polices Google : la copie gardée sert tout de suite, et se rafraîchit quand il y a du réseau.
  if (url.hostname === 'fonts.googleapis.com' || url.hostname === 'fonts.gstatic.com') {
    e.respondWith(caches.open(FONTS).then(async c => {
      const hit = await c.match(req, { ignoreVary: true });
      const net = fetch(req).then(r => { if (r.ok || r.type === 'opaque') c.put(req, r.clone()); return r; }).catch(() => hit);
      return hit || net;
    }));
    return;
  }

  if (url.origin !== self.location.origin) return;

  // L'app : la copie gardée s'ouvre tout de suite, la nouvelle version se télécharge en arrière-plan.
  e.respondWith(caches.open(APP).then(async c => {
    const key = req.mode === 'navigate' ? 'index.html' : req;
    const hit = await c.match(key, { ignoreSearch: true });
    const net = fetch(req).then(r => { if (r.ok) c.put(key, r.clone()); return r; }).catch(() => hit);
    return hit || net;
  }));
});
