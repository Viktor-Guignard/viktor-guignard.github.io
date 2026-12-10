// Ma carte mémoire : garde l'app, ses polices et ses images sur le téléphone pour qu'elle s'ouvre sans réseau.
// Les notes ne passent jamais par ici : elles restent dans le stockage du téléphone.
const APP = 'carte-app-v2';
const SHELL = ['./', 'index.html', 'manifest.webmanifest', 'icon-180.png', 'icon-192.png', 'icon-512.png', 'grain.png',
  'polices/Inter-latin-3.woff2', 'polices/Inter-latin-ext-2.woff2',
  'polices/SpaceGrotesk-latin-5.woff2', 'polices/SpaceGrotesk-latin-ext-4.woff2',
  'polices/EBGaramond-latin-1.woff2', 'polices/EBGaramond-latin-ext-0.woff2'];

// Tout est repris sur le serveur, pas dans le cache du navigateur, pour ne pas garder une ancienne page.
self.addEventListener('install', e => {
  e.waitUntil(caches.open(APP).then(c => c.addAll(SHELL.map(u => new Request(u, { cache: 'reload' })))).then(() => self.skipWaiting()));
});

// Les copies des versions précédentes de l'app (dont ses anciennes polices) sont effacées ; les notes ne sont pas dans ces caches.
self.addEventListener('activate', e => {
  e.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(k => k.startsWith('carte-') && k !== APP).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // L'app : la copie gardée s'ouvre tout de suite, la nouvelle version se télécharge en arrière-plan.
  e.respondWith(caches.open(APP).then(async c => {
    const key = req.mode === 'navigate' ? 'index.html' : req;
    const hit = await c.match(key, { ignoreSearch: true });
    const net = fetch(req).then(r => { if (r.ok) c.put(key, r.clone()); return r; }).catch(() => hit);
    return hit || net;
  }));
});
