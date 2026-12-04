/* Service worker for the installed call page.

   This is a PHONE. Almost nothing here should be answered from a cache: the
   whole point of the app is to reach a station that is live right now, and a
   cached /live would paint a DJ who went off air three hours ago. So the
   rule is narrow and deliberately boring:

     the shell        cache-first, because its URLs carry ?v= and change when
                      the bytes do (see api/widget.asset_tag)
     the page itself  network-first, cache only as the offline fallback
     everything else  straight to the network, never cached

   What the cache buys is the one thing an installed app has to do that a tab
   does not: OPEN. Tapping a home-screen icon with no signal has to give you
   the card saying it cannot reach the station — not the browser's dinosaur.
   The card already handles an unreachable station properly; it just has to
   load first.

   Registration is in call.js and is skipped inside an iframe: an embed on
   somebody else's page has no business installing a worker for this origin.

   Bump CACHE when the precache list changes. The worker script itself is
   served no-cache, so a new one is picked up on the next navigation. */

// v2: the brand mark landed (0.97.29) and icon-192.png changed bytes under
// the same name — a bump is the only way the offline shell's copy follows.
// v3: skins.css joined the shell (2026-09-17). The page had loaded it since
// 0.99.2 and this list never learned, so an app opened with no signal came
// up without the sheet that carries the operator's skin. The list is now
// pinned to what index.html actually loads (TestTheServiceWorkerStaysOutOf
// TheWay in the suite); a bump is still what makes an installed copy follow.
// v4: the navigate branch below cached ANY same-origin page under the '/'
// key. /panel.html and /embed-test.html are served by the same add_static
// and are not in NEVER, so opening either once in the browser profile that
// carries the installed app replaced the app's offline shell with the wrong
// page — the home-screen icon came up on the settings form with no signal
// (2026-09-17). The rule is the home page alone now, and the bump is what
// throws away the '/' entry a worker wrote under the old one.
// v5: versioned copies were never let go — every release's call.js?v=…
// sat beside the last one under the same cache name, a few hundred KB a
// release, for the life of the install (review, 2026-11-28, B13). Caching
// a tag now drops the same file's older tags (trimOlder, below); the bump
// throws away what had built up before that.
const CACHE = 'talkwave-v5';

// The page, and the two scripts and two stylesheets it cannot start without.
// Unversioned URLs on purpose: at install time we do not know the ?v= tags,
// and these are only ever the fallback. The versioned copies get cached as
// they are actually requested, which is where the real speed comes from.
const SHELL = ['/', '/style.css', '/skins.css', '/shared.js', '/call.js',
               '/icon-192.png'];

self.addEventListener('install', (e) => {
  // addAll rejects the whole install if any one URL fails, which would leave
  // an app with no offline shell over a single missing icon. Each is fetched
  // on its own and a failure is allowed.
  e.waitUntil((async () => {
    const c = await caches.open(CACHE);
    await Promise.all(SHELL.map((u) => c.add(u).catch(() => {})));
    self.skipWaiting();
  })());
});

self.addEventListener('activate', (e) => {
  e.waitUntil((async () => {
    const names = await caches.keys();
    await Promise.all(names.filter((n) => n !== CACHE).map((n) => caches.delete(n)));
    await self.clients.claim();
  })());
});

// Paths this worker must never answer for. /settings is the operator's
// surface and not part of the app (/panel, its retired old name, stays
// listed so a stale cache can never resurrect it); the rest are live state and would be actively
// wrong from a cache. Anything not GET is out too — a cached POST is not a
// thing that should ever be attempted.
const NEVER = ['/panel', '/live', '/token', '/call-ended', '/call-feedback',
               '/settings', '/logs', '/calls', '/health', '/test', '/prompt',
               '/hooks', '/avatar'];

// One tagged copy per file: the one just cached. The unversioned install
// copy (SHELL) is the offline fallback and stays.
async function trimOlder(c, url) {
  for (const k of await c.keys()) {
    const ku = new URL(k.url);
    if (ku.pathname === url.pathname && ku.searchParams.has('v')
        && ku.search !== url.search) await c.delete(k);
  }
}

self.addEventListener('fetch', (e) => {
  const req = e.request;
  if (req.method !== 'GET') return;

  const url = new URL(req.url);
  // Cross-origin means the LiveKit CDN and the station's audio stream.
  // Neither is ours to cache, and a stream answered from a cache is not a
  // stream.
  if (url.origin !== self.location.origin) return;
  if (NEVER.some((p) => url.pathname === p || url.pathname.startsWith(p + '/'))) return;

  // A versioned asset is immutable by contract — the tag changes when the
  // file does — so the cached copy can be trusted without asking.
  if (url.searchParams.has('v')) {
    e.respondWith((async () => {
      const hit = await caches.match(req);
      if (hit) return hit;
      const res = await fetch(req);
      if (res.ok) {
        const c = await caches.open(CACHE);
        await c.put(req, res.clone());
        e.waitUntil(trimOlder(c, url));
      }
      return res;
    })());
    return;
  }

  // The page. Network first, so a caller always gets the current card when
  // they have signal; the cache is only what makes the app open without it.
  if (req.mode === 'navigate') {
    // THE HOME PAGE ONLY, both ways. '/' is the one navigation this worker
    // has an opinion about: it is the installed app. Every other page on
    // this origin — the operator's /panel.html, /embed-test.html — is
    // somebody else's errand in the same profile, and neither writing it to
    // the '/' key nor answering for it out of that key is this worker's
    // business.
    const home = url.pathname === '/';
    e.respondWith((async () => {
      try {
        const res = await fetch(req);
        if (res.ok && home) (await caches.open(CACHE)).put('/', res.clone());
        return res;
      } catch (err) {
        const hit = home ? await caches.match('/') : null;
        return hit || Response.error();
      }
    })());
    return;
  }

  // Everything else the shell needs: try the network, fall back to whatever
  // was cached at install.
  e.respondWith(fetch(req).catch(async () => (await caches.match(req)) || Response.error()));
});
