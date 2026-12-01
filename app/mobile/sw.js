// PC Deal Hunter's service worker on the iPhone. It shows the Mac's alerts as notifications (Web Push), with the Home Screen badge,
// and opens the right screen when one is tapped. It keeps the app's own files (the shell), so the app opens even when the Mac
// can't be reached. The page itself keeps the last results of every tab (in the "dh-data" cache), and the API always goes to the Mac.
// The shell's cache is named after the build (the VERSION file plus a fingerprint of these files), so a new version replaces it,
// and the page is always taken from the Mac first: an old version is only shown while the Mac can't be reached.
'use strict';
const BUILD = '{{BUILD}}', SHELL = 'dh-shell-' + BUILD;
const FILES = ['/', '/manifest.webmanifest', '/icons/icon-180.png', '/icons/icon-192.png', '/icons/icon-512.png'];
const WAIT = 4000;                         // ms to wait for the Mac before using the saved page

self.addEventListener('install', e => {
  e.waitUntil(caches.open(SHELL).then(c => c.addAll(FILES.map(u => new Request(u, {cache: 'reload'})))).catch(() => {})
    .then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(k => k.startsWith('dh-shell-') && k !== SHELL).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

function soon(p, ms) {
  return Promise.race([p, new Promise((_, no) => setTimeout(() => no(new Error('timeout')), ms))]);
}

const AWAY = '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">' +
  '<meta name="color-scheme" content="dark"><title>PC Deal Hunter</title><body style="margin:0;padding:max(24px,env(safe-area-inset-top)) 20px;' +
  'background:#0B0C0E;color:#E7E9EC;font:-apple-system-body;font-family:-apple-system,system-ui,sans-serif"><h1>PC Deal Hunter</h1>' +
  '<p>Your Mac isn’t reachable, and this iPhone has no saved copy of the app yet.</p><p style="color:#9BA1AB">Check that Tailscale is ' +
  'connected on this iPhone and that the Mac is awake, then pull down or reopen the app.</p></body>';

self.addEventListener('fetch', e => {
  const r = e.request, u = new URL(r.url);
  if (r.method !== 'GET' || u.origin !== self.location.origin || u.pathname === '/healthz' || u.pathname === '/sw.js') return;
  if (r.mode === 'navigate') {             // the page: the Mac's copy when it answers, the saved one when it doesn't
    e.respondWith(soon(fetch(r), WAIT).then(res => {       // the Mac sends the page with no-cache, so this always asks it
      if (!res.ok) throw new Error('HTTP ' + res.status);  // Tailscale answers 502 when the app's server isn't running
      const copy = res.clone();
      caches.open(SHELL).then(c => c.put('/', copy)).catch(() => {});
      return res;
    }).catch(() => caches.match('/').then(m => m || new Response(AWAY, {headers: {'Content-Type': 'text/html; charset=utf-8'}}))));
    return;
  }
  if (FILES.includes(u.pathname) || u.pathname.startsWith('/icons/') || u.pathname.startsWith('/launch/')) {
    e.respondWith(caches.match(r).then(m => m || fetch(r)));
  }
});

// An alert from the Mac (through Apple's push service, so it arrives without Tailscale). iOS needs every push to show a
// notification. badge is the number of alerts not seen yet; a test sends none, and leaves the badge alone.
self.addEventListener('push', e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch { d = {body: e.data ? e.data.text() : ''}; }
  const open = d.open && typeof d.open === 'object' ? d.open : {tab: d.tab || 'watch'};
  const jobs = [self.registration.showNotification(String(d.title || 'PC Deal Hunter'), {body: String(d.body || ''), icon: '/icons/icon-192.png', data: {open}})];
  if (typeof d.badge === 'number' && self.navigator.setAppBadge) jobs.push(d.badge > 0 ? self.navigator.setAppBadge(d.badge) : self.navigator.clearAppBadge());
  e.waitUntil(Promise.all(jobs.map(j => j.catch(() => {}))));
});

// A tap opens the app on the alert's screen: the watch, the saved listing, or Deals.
self.addEventListener('notificationclick', e => {
  e.notification.close();
  const open = (e.notification.data && e.notification.data.open) || {tab: 'watch'};
  e.waitUntil(self.clients.matchAll({type: 'window', includeUncontrolled: true}).then(list => {
    if (list.length) { list[0].postMessage({open}); return list[0].focus(); }
    return self.clients.openWindow('/#open=' + encodeURIComponent(JSON.stringify(open)));
  }));
});
