// Bump CACHE_VERSION whenever index.html or other shell files change.
const CACHE_VERSION='v69-20261221-pure5m-ema24-cross-exit';
const CACHE='eeyhydro-pwa-'+CACHE_VERSION;
const SHELL=['/','/manifest.webmanifest','/static/icon-192.png','/static/icon-512.png','/static/icon-maskable-192.png','/static/icon-maskable-512.png'];
// allSettled: one failing/401 URL must not abort the whole install
self.addEventListener('install',event=>{self.skipWaiting();event.waitUntil(caches.open(CACHE).then(cache=>Promise.allSettled(SHELL.map(u=>cache.add(u)))))});
self.addEventListener('activate',event=>event.waitUntil(caches.keys().then(keys=>Promise.all(keys.filter(k=>k!==CACHE).map(k=>caches.delete(k)))).then(()=>self.clients.claim())));
const CHART_LIB='https://cdn.jsdelivr.net/npm/lightweight-charts@4.2.0/dist/lightweight-charts.standalone.production.js';
self.addEventListener('fetch',event=>{
  const url=new URL(event.request.url);
  // chart engine: cache-first, so the chart opens instantly on every visit after the first (and works offline)
  if(event.request.url===CHART_LIB){event.respondWith(caches.match(event.request).then(hit=>hit||fetch(event.request).then(r=>{const c=r.clone();caches.open(CACHE).then(cache=>cache.put(event.request,c));return r})));return}
  if(event.request.method!=='GET'||url.origin!==self.location.origin||url.pathname.startsWith('/api/')||url.pathname==='/health'||url.pathname==='/login'||url.pathname==='/logout')return;   // never cache the login page
  event.respondWith(fetch(event.request).then(response=>{if(response.ok&&!response.redirected&&response.type==='basic'){const copy=response.clone();caches.open(CACHE).then(cache=>cache.put(event.request,copy));}return response;}).catch(()=>caches.match(event.request).then(hit=>hit||caches.match('/'))));
});
