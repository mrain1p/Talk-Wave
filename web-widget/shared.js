/* Everything the call page and the settings panel both need.

   Loaded first by both surfaces. Deliberately small: this is a shared
   foundation, not a place to put things that only one page uses. Anything
   here has to be genuinely wanted by both, or it belongs in call.js or
   panel.js instead.

   No bundler here by choice, so this publishes one global rather than
   exporting: `Callin`. */
window.Callin = (function () {
  const params  = new URLSearchParams(location.search);
  const compact = params.get('compact') === '1';
  if (compact) document.body.classList.add('compact');

  // How speech is shown: 'full' = the scrolling transcript, 'ticker' = only
  // the latest line, fading out after a few seconds, 'off' = nothing.
  // Embeds default to the ticker so the widget stays small wherever it's
  // dropped; the full page keeps the transcript.
  const captionsMode = params.get('captions') || (compact ? 'ticker' : 'full');

  const $ = (id) => document.getElementById(id);

  // Declared up here because both the embed-height reporting and the ask
  // popup's overlay handshake need it, and they sit at opposite ends of this
  // file.
  const framed = window.parent !== window;

  // Theme, three strengths. ?theme= FORCES one: the host has decided, the
  // toggle goes away. ?themeDefault= is what embed.js sends for a host's
  // data-theme now — the widget STARTS matched to the page, but the viewer's
  // toggle still works and their explicit choice is remembered over it. The
  // difference exists because the operator embedding on their own station
  // page set data-theme="dark" and then reported the toggle missing: pinning
  // the starting point and confiscating the control were one lever.
  const themeForcedByHost = !!params.get('theme');
  const themeDefault = params.get('themeDefault') || '';

  // The corner buttons draw their icons (the sign-in and sign-out chips
  // always have): a font glyph renders differently on every platform, and
  // the ☀ read as a star while the station's ✳ read as nothing at all
  // (operator-reported). Same stroke voice as the chips beside them. On
  // Callin so the call page's four-stop cycle uses this same table and the
  // two surfaces cannot drift.
  const THEME_ICONS = {
    light: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="4.2"/><path d="M12 2.4v2.5M12 19.1v2.5M2.4 12h2.5M19.1 12h2.5M5.1 5.1l1.8 1.8M17.1 17.1l1.8 1.8M18.9 5.1l-1.8 1.8M6.9 17.1l-1.8 1.8"/></svg>',
    dark: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" aria-hidden="true"><path d="M20.2 14.6A8.6 8.6 0 0 1 9.4 3.8a8.6 8.6 0 1 0 10.8 10.8z"/></svg>',
    station: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="9.5" r="2.1"/><path d="M12 12.2V21M6.6 4.6a7.2 7.2 0 0 0 0 9.8M17.4 4.6a7.2 7.2 0 0 1 0 9.8"/></svg>',
    device: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4.5" width="18" height="12.5" rx="2"/><path d="M9 21h6"/></svg>',
  };


  // The corner LINK's icon set, drawn rather than typed.
  //
  // It was an emoji, and an emoji is the one thing on this card no theme and
  // no skin can touch: a full-colour glyph rendered by the OS, sitting in a
  // row of three line-drawn controls in the card's own ink. Same reason the
  // thumbs stopped being 👍/👎 in 0.10.116. These are stroked paths on
  // currentColor, so they inherit the palette, the theme AND the skin like
  // every other corner control.
  //
  // Here rather than in call.js because the PANEL draws the same set in its
  // picker — one list, so the choice and the card cannot disagree.
  //
  // A value that is not a key here is rendered as text, which keeps every
  // deployment that already stored an emoji working exactly as it did.
  const LINK_ICONS = {
    radio: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2.5" y="8.5" width="19" height="12" rx="2"/><path d="M16 8.5 7 3.5"/><circle cx="8" cy="14.5" r="3"/><path d="M16 12.5h3M16 16.5h3"/></svg>',
    mic: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="2.5" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21M8.5 21h7"/></svg>',
    phones: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 14v-2a8 8 0 0 1 16 0v2"/><rect x="2.5" y="13.5" width="4.5" height="7" rx="1.8"/><rect x="17" y="13.5" width="4.5" height="7" rx="1.8"/></svg>',
    note: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 18V4.5l10-2V16"/><circle cx="6.5" cy="18" r="2.5"/><circle cx="16.5" cy="16" r="2.5"/></svg>',
    disc: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2.4"/></svg>',
    mast: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="9.5" r="2.1"/><path d="M12 12.2V21M6.6 4.6a7.2 7.2 0 0 0 0 9.8M17.4 4.6a7.2 7.2 0 0 1 0 9.8"/></svg>',
    home: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3.5 10.5 12 3.5l8.5 7"/><path d="M5.5 9.8V20h13V9.8"/><path d="M10 20v-5.5h4V20"/></svg>',
    globe: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a15 15 0 0 1 0 18a15 15 0 0 1 0-18z"/></svg>',
    link: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10 13.5a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1.6 1.6"/><path d="M14 10.5a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1.6-1.6"/></svg>',
    speaker: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3.5 14.5V9.5h3.5l5-4v13l-5-4z"/><path d="M16 9a4.5 4.5 0 0 1 0 6"/><path d="M18.8 6.5a8.5 8.5 0 0 1 0 11"/></svg>',
    star: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m12 3.5 2.6 5.6 6 .8-4.4 4.2 1.1 6-5.3-2.9-5.3 2.9 1.1-6L3.4 9.9l6-.8z"/></svg>',
    heart: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20.5S3.5 15 3.5 9.2A4.7 4.7 0 0 1 12 6.6a4.7 4.7 0 0 1 8.5 2.6c0 5.8-8.5 11.3-8.5 11.3z"/></svg>',
    cup: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 8h13v7a4 4 0 0 1-4 4H8a4 4 0 0 1-4-4z"/><path d="M17 10h1.8a2.6 2.6 0 0 1 0 5.2H17"/><path d="M7 4.5v1.8M11 4v2.3M15 4.5v1.8"/></svg>',
    cart: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="9.5" cy="19.5" r="1.6"/><circle cx="17.5" cy="19.5" r="1.6"/><path d="M2.5 3.5h3l2.6 12h10.4l2-8H7"/></svg>',
    ticket: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 8.5A2 2 0 0 1 5 6.5h14a2 2 0 0 1 2 2v1.6a2.4 2.4 0 0 0 0 4.8v1.6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-1.6a2.4 2.4 0 0 0 0-4.8z"/><path d="M13 6.5v13"/></svg>',
    chat: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20.5 12.5a7.5 7.5 0 0 1-10.9 6.7L4 20.5l1.4-5.4A7.5 7.5 0 1 1 20.5 12.5z"/></svg>',
    camera: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2.5" y="6.5" width="19" height="13" rx="2"/><circle cx="12" cy="13" r="3.6"/><path d="M8.5 6.5l1.4-2.5h4.2l1.4 2.5"/></svg>',
    film: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2.5" y="4.5" width="19" height="15" rx="2"/><path d="M7 4.5v15M17 4.5v15M2.5 12h19M2.5 8.2h4.5M2.5 15.8h4.5M17 8.2h4.5M17 15.8h4.5"/></svg>',
    pen: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 20l1-4L16.5 4.5a2.1 2.1 0 0 1 3 3L8 19z"/><path d="M14.5 6.5l3 3"/></svg>',
    bulb: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 17.5a6 6 0 1 1 6 0v1.5H9z"/><path d="M9.8 21.5h4.4"/></svg>',
  };

  // ------------------------------------------------------------- storage
  // A cross-site embed with third-party storage blocked (Chrome Incognito's
  // default) does not merely refuse to read localStorage — touching
  // `window.localStorage` AT ALL throws SecurityError. That throw landed in
  // the middle of this IIFE, so `window.Callin` was never assigned, call.js
  // threw on the destructure at the top of its own, and the embed sat on
  // "Checking…" behind a disabled Call button for ever. A forgotten theme
  // is a small thing; a phone that cannot be called from is not.
  //
  // So the object is probed ONCE, inside a try, and a browser that says no
  // gets a Map-backed stand-in wearing the same three methods. Everything
  // this widget keeps — the theme, the cached palette, the door code, the
  // chat id, the player handoff — is a convenience that can be re-earned;
  // none of it is worth a dead card.
  //
  // Nothing in shared.js or call.js may reach for `localStorage.` or
  // `sessionStorage.` by hand again: TestNothingTouchesStorageBareHanded
  // greps both files for exactly that.
  function safeStorage(kind) {
    try {
      const real = window[kind];
      // Reading the property is what throws in Incognito, but a Safari
      // private window hands back a real object whose setItem throws
      // instead — so the probe writes.
      const probe = '__callin__';
      real.setItem(probe, '1');
      real.removeItem(probe);
      // The probe passing says storage works NOW. A full quota throws from a
      // later setItem, and one such write sits inside the text line's
      // message handler, where the throw left "Opening the text line…" up
      // for good. A write that cannot land is dropped, as the stand-in would.
      return {
        getItem: (k) => real.getItem(k),
        setItem: (k, v) => { try { real.setItem(k, v); } catch (e) {} },
        removeItem: (k) => { try { real.removeItem(k); } catch (e) {} },
      };
    } catch (e) {
      const mem = new Map();
      return {
        getItem: (k) => (mem.has(k) ? mem.get(k) : null),
        setItem: (k, v) => { mem.set(k, String(v)); },
        removeItem: (k) => { mem.delete(k); },
      };
    }
  }
  // `store` is the browser's memory, `tabStore` is this tab's — the same
  // split the two real objects draw, kept in the names so a call site still
  // says which one it meant.
  const store = safeStorage('localStorage');
  const tabStore = safeStorage('sessionStorage');

  (function theme() {
    const forced = params.get('theme');
    const saved = forced || store.getItem('callinTheme') || themeDefault;
    if (saved === 'light' || saved === 'dark') {
      document.documentElement.setAttribute('data-theme', saved);
    }
    // Paint in the LAST station palette synchronously, before /live or a host's
    // swtv:theme arrives — otherwise the card shows the default accent for the
    // frame or two until one of those lands, which on an embedded SUB/WAVE page
    // read as a coral→station-colour flash on every open (reported 2026-08-10).
    // Only the accent tokens; light/dark is handled above. Skipped when the
    // VIEWER has toggled a manual theme — that toggle deliberately clears these
    // tokens, so restoring them would undo their choice. A themeDefault or a
    // host-forced light/dark does NOT skip it: those pick the mode, not the hue.
    const manual = store.getItem('callinTheme');
    if (manual !== 'light' && manual !== 'dark') {
      try {
        const cached = JSON.parse(store.getItem('callinPalette') || 'null');
        if (cached && typeof cached === 'object') {
          const root = document.documentElement;
          Object.keys(cached).forEach((k) => {
            if (!/^--[a-z0-9-]+$/i.test(k)) return;
            const v = String(cached[k]);
            if (v.length < 120 && !/[;{}<>]/.test(v)) root.style.setProperty(k, v);
          });
        }
      } catch (e) { /* a corrupt cache costs one more flash, never a broken card */ }
    }
    const btn = document.getElementById('themeBtn');
    // The glyph is the theme you are ON, read off the stored choice \u2014 the
    // rule both pages' own cycles repaint by (paintThemeGlyph, panelPaintGlyph).
    // It drew the DESTINATION here, so the button changed its meaning when
    // the page's script took over (review, 2026-11-15). Drawn, not typed: the
    // \u2600 glyph read as a star (THEME_ICONS above).
    const glyph = () => {
      const on = store.getItem('callinTheme') || '';
      if (btn) btn.innerHTML = ['light', 'dark', 'station'].includes(on)
        ? THEME_ICONS[on] : THEME_ICONS.device;
    };
    glyph();
    if (!btn || forced) return;
    btn.onclick = () => {
      const root = document.documentElement;
      const now = root.getAttribute('data-theme')
        || (matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark');
      const next = now === 'dark' ? 'light' : 'dark';
      // The station palette (and a host page's swtv:theme) arrives as inline
      // custom properties on :root, which outrank every data-theme rule in
      // the stylesheet. Without clearing them the toggle flips the attribute
      // and nothing on screen changes — which is why it used to be hidden
      // whenever station colours were on. Clearing makes the choice real:
      // the palette is the default look, the viewer's explicit pick wins.
      [...root.style].filter((p) => p.startsWith('--'))
        .forEach((p) => root.style.removeProperty(p));
      root.setAttribute('data-theme', next);
      store.setItem('callinTheme', next);
      // The viewer chose a manual theme, so a cached station palette must not
      // paint over it on the next load — drop it. It re-caches the moment the
      // station palette is applied again (if they toggle back to it).
      try { store.removeItem('callinPalette'); } catch (e) { /* a full quota */ }
      glyph();
    };
  })();

  // --------------------------------------------------------------- the skin
  // EXPERIMENTAL. A skin is form — corners, borders, textures, the idle
  // artefact — and it arrives from the operator's setting on /live, not from
  // the viewer. There is deliberately no viewer toggle for it: the theme
  // toggle is the viewer's control and a skin is the operator's, the same
  // split as every other look setting on the card.
  //
  // ?skin= is here for the two callers that need to decide BEFORE /live has
  // answered: an embed carrying the host's data-skin, and anyone testing one
  // without saving it. It is applied at first paint for the same reason the
  // theme bootstrap above is — otherwise a skinned card shows the default
  // card's colours for as long as the first /live takes.
  const skinForced = !!params.get('skin');
  (function skin() {
    const wanted = params.get('skin') || '';
    if (wanted) applySkin(wanted);
  })();

  // The one writer. `default` and an empty string both mean the shipped card,
  // and both REMOVE the attribute rather than setting data-skin="default" —
  // there is no `default` block in skins.css, because the default is
  // style.css's own :root, so an attribute naming it would be a skin that
  // does not exist.
  function applySkin(name) {
    const root = document.documentElement;
    const clean = String(name || '').trim().toLowerCase();
    if (!clean || clean === 'default') root.removeAttribute('data-skin');
    else root.setAttribute('data-skin', clean);
  }

  // ------------------------------------------------------------ sound state
  // The sound engine used to read `live.sounds` directly off the call page's
  // own copy of /live. Both surfaces now fetch /live for themselves and feed
  // the result in here, so neither has to reach into the other's state.
  let audioCtx = null;
  let soundConfig = {};
  let volume = 100;

  function setSounds(s) { soundConfig = s || {}; }
  function setVolume(v) { volume = v; }
  function getVolume() { return volume; }

  // The caller's guest code. Both surfaces touch it: the call page reads it to
  // decide whether the door is already open, and the panel writes it when the
  // operator sets a code, so the browser that just locked the phone is not the
  // one left outside it.
  const CALL_KEY = 'callinCallKey';
  // When the code was stored, for the shared-machine expiry: a typed code
  // should not outlive its typist on a kiosk. Written wherever the code is.
  const CALL_KEY_AT = 'callinCallKeyAt';
  const callKey = () => store.getItem(CALL_KEY) || '';
  function rememberCallKey(code) {
    if (code) {
      store.setItem(CALL_KEY, code);
      store.setItem(CALL_KEY_AT, String(Date.now()));
    } else {
      store.removeItem(CALL_KEY);
      store.removeItem(CALL_KEY_AT);
    }
  }
  function callKeyExpired(minutes) {
    if (!minutes || !callKey()) return false;
    const at = Number(store.getItem(CALL_KEY_AT) || 0);
    if (!at) {
      // A code stored before the clock existed starts its clock now.
      store.setItem(CALL_KEY_AT, String(Date.now()));
      return false;
    }
    return (Date.now() - at) > minutes * 60 * 1000;
  }

  // ---------------------------------------------------------------- sounds
  // Defaults are synthesized so the widget ships with no audio assets; a
  // configured URL replaces them.
  function ctx() {
    if (!audioCtx) {
      audioCtx = new (window.AudioContext || window.webkitAudioContext)();
      // A phone that moves its audio route mid-call — Bluetooth dropping
      // from the media profile to hands-free when the mic engages, a headset
      // unplugged, an iOS interruption — can leave the context suspended (or
      // in webkit's non-standard 'interrupted'). Nothing else runs ctx()
      // during a call, so the context asks to come back itself.
      audioCtx.onstatechange = () => {
        const c = audioCtx;
        if (c && c.state !== 'running' && c.state !== 'closed') {
          try { c.resume().catch(() => {}); } catch (e) { /* platform said no */ }
        }
      };
    }
    if (audioCtx.state !== 'running') {
      try { audioCtx.resume().catch(() => {}); } catch (e) { /* not yet */ }
    }
    return audioCtx;
  }

  // Throw the context away so the next ctx() builds a fresh one. The one
  // real use is a Bluetooth route flip mid-call: a context opened at the
  // media profile's rate keeps rendering at that rate after the phone drops
  // to hands-free at 8/16kHz, and what it renders never reaches the ear. A
  // context born after the flip picks up the live rate. Fire-and-forget on
  // purpose — the caller rewires its graph straight after.
  function resetCtx() {
    const old = audioCtx;
    audioCtx = null;
    if (old) {
      try { old.onstatechange = null; old.close().catch(() => {}); }
      catch (e) { /* already gone */ }
    }
  }

  // opts, both optional: `type` picks the oscillator wave — 'square' is the
  // chiptune voice, everything before the arcade pack was sine — and `glide`
  // slides the pitch to a target over the note, which is what a sweep, a
  // power-down or a sonar ping actually are. No opts = exactly the old tone.
  function tone(freqs, start, dur, gain, opts) {
    const c = ctx(), t0 = c.currentTime + start;
    const g = c.createGain();
    g.gain.setValueAtTime(0, t0);
    g.gain.linearRampToValueAtTime(gain * (volume / 100), t0 + 0.02);
    g.gain.setValueAtTime(gain * (volume / 100), t0 + dur - 0.04);
    g.gain.linearRampToValueAtTime(0, t0 + dur);
    g.connect(c.destination);
    freqs.forEach((f) => {
      const o = c.createOscillator();
      o.type = (opts && opts.type) || 'sine';
      o.frequency.setValueAtTime(f, t0);
      if (opts && opts.glide) {
        o.frequency.linearRampToValueAtTime(opts.glide, t0 + dur);
      }
      o.connect(g); o.start(t0); o.stop(t0 + dur);
    });
  }

  // A short burst of filtered noise — what every mechanical phone sound is
  // actually made of. Oscillators alone can't do a click or a clunk.
  function noise(start, dur, gain, freq, q) {
    const c = ctx(), t0 = c.currentTime + start;
    const frames = Math.max(1, Math.floor(c.sampleRate * dur));
    const buf = c.createBuffer(1, frames, c.sampleRate);
    const data = buf.getChannelData(0);
    for (let i = 0; i < frames; i++) data[i] = Math.random() * 2 - 1;
    const src = c.createBufferSource(); src.buffer = buf;
    const bp = c.createBiquadFilter();
    bp.type = 'bandpass'; bp.frequency.value = freq; bp.Q.value = q || 1;
    const g = c.createGain();
    g.gain.setValueAtTime(gain * (volume / 100), t0);
    g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    src.connect(bp); bp.connect(g); g.connect(c.destination);
    src.start(t0); src.stop(t0 + dur);
  }

  // Two packs. "classic" is the telephone-exchange set the widget shipped
  // with; "phone" is the one asked for — a physical handset in a room, all
  // bell and bakelite rather than app blips. Both are synthesized, so
  // neither needs an audio file to exist.
  const PACKS = {
    classic: {
      // North-American ringback: 440+480Hz, two-second burst.
      ring:   () => { tone([440, 480], 0, 1.1, 0.13); },
      // Line picking up: a short click, then a soft confirmation blip.
      pickup: () => { tone([220], 0, 0.045, 0.16); tone([660], 0.07, 0.10, 0.09); },
      // Hanging up: descending pair.
      hangup: () => { tone([480], 0, 0.14, 0.11); tone([380], 0.15, 0.22, 0.10); },
      // Engaged tone, two beats only — enough to read as "no", not a nag.
      failed: () => { tone([480, 620], 0, 0.35, 0.10); tone([480, 620], 0.5, 0.35, 0.10); },
      // Put on hold: a soft double blip, then the line goes quiet.
      hold:   () => { tone([520], 0, 0.07, 0.07); tone([440], 0.11, 0.09, 0.06); },
    },
    phone: {
      // A bell struck twice, with the hammer noise on each strike and the
      // metal ringing on after it.
      ring: () => {
        for (const at of [0, 0.14]) {
          noise(at, 0.02, 0.10, 2600, 2);
          tone([1180, 1580], at, 0.12, 0.075);
        }
      },
      // Handset lifted off the cradle: a mechanical clunk, then the line
      // opening with a breath of room tone.
      pickup: () => { noise(0, 0.035, 0.20, 900, 1.2); noise(0.05, 0.12, 0.035, 1800, 0.7); },
      // Receiver set back down: the clunk, then the cradle springing.
      hangup: () => { noise(0, 0.05, 0.22, 620, 1.1); noise(0.07, 0.03, 0.11, 1500, 1.6); },
      // Engaged: the old 400Hz burr rather than a two-tone beep.
      failed: () => { tone([400], 0, 0.33, 0.09); tone([400], 0.45, 0.33, 0.09); },
      // Handset set down on the desk beside the phone.
      hold:   () => { noise(0, 0.04, 0.14, 700, 1.1); },
    },
    // The novelty shelf. Square waves are the 8-bit voice; the gains sit
    // well under the sine packs' because a square at equal gain reads twice
    // as loud.
    arcade: {
      // "Insert coin": a rising square arpeggio, twice per cadence.
      ring: () => {
        for (const at of [0, 0.34]) {
          tone([523], at, 0.07, 0.05, { type: 'square' });
          tone([659], at + 0.08, 0.07, 0.05, { type: 'square' });
          tone([784], at + 0.16, 0.07, 0.05, { type: 'square' });
          tone([1047], at + 0.24, 0.1, 0.055, { type: 'square' });
        }
      },
      // The coin drops.
      pickup: () => {
        tone([988], 0, 0.06, 0.05, { type: 'square' });
        tone([1319], 0.07, 0.16, 0.055, { type: 'square' });
      },
      // Power-down: the classic descending stair.
      hangup: () => {
        tone([659], 0, 0.09, 0.05, { type: 'square' });
        tone([523], 0.09, 0.09, 0.045, { type: 'square' });
        tone([392], 0.18, 0.09, 0.04, { type: 'square' });
        tone([262], 0.27, 0.16, 0.035, { type: 'square' });
      },
      // The error buzz — two low dissonant beats, the "wrong move" sound.
      failed: () => {
        tone([146, 155], 0, 0.28, 0.045, { type: 'square' });
        tone([146, 155], 0.4, 0.28, 0.045, { type: 'square' });
      },
      // Pause blip, twice.
      hold: () => {
        tone([784], 0, 0.07, 0.035, { type: 'square' });
        tone([784], 0.12, 0.07, 0.03, { type: 'square' });
      },
    },
    // Sine sweeps, all of it — a hailing console rather than a phone.
    space: {
      // Two slow pings, rising then answering back down.
      ring: () => {
        tone([880], 0, 0.5, 0.07, { glide: 1320 });
        tone([1320], 0.6, 0.45, 0.06, { glide: 880 });
      },
      // The airlock opens: one long sweep up.
      pickup: () => { tone([440], 0, 0.32, 0.07, { glide: 1760 }); },
      // Powering down: the sweep falls further than it rose.
      hangup: () => { tone([1760], 0, 0.38, 0.06, { glide: 330 }); },
      // A low warble that says "no channel": two close frequencies beating.
      failed: () => {
        tone([220, 227], 0, 0.5, 0.07);
        tone([196, 202], 0.6, 0.4, 0.06);
      },
      // A soft rising blip: still here, stand by.
      hold: () => { tone([660], 0, 0.18, 0.05, { glide: 880 }); },
    },
  };

  function pack() {
    return PACKS[soundConfig.pack] || PACKS.classic;
  }

  let ringTimer = null;
  // The ring that is PLAYING right now, when it came from a file. Only the
  // ring gets a handle: the one-shots — a pickup click, a one-second beep —
  // must never be cut short by an answer, which is the opposite ditch.
  let ringAudio = null;
  function playSound(kind) {
    const s = soundConfig;
    if (!s.enabled) return;
    const url = s[kind];
    const builtin = pack()[kind];
    if (url) {
      // A ring file longer than the 2.6s cadence used to STACK — a second
      // and third copy started over the first, and a six-second ringback
      // became a chorus. One ring at a time; the cadence resumes when the
      // file ends.
      if (kind === 'ring' && ringAudio && !ringAudio.ended && !ringAudio.paused) {
        return;
      }
      try {
        const a = new Audio(url);
        a.volume = Math.min(1, volume / 100);
        // A configured file that won't load must not mean silence — the
        // built-in is always there to fall back on.
        a.play().catch(() => builtin && builtin());
        if (kind === 'ring') ringAudio = a;
        return;
      } catch (e) { /* fall through to built-in */ }
    }
    if (builtin) builtin();
  }

  function startRinging() {
    playSound('ring');
    ringTimer = setInterval(() => playSound('ring'), 2600);
  }
  function stopRinging() {
    if (ringTimer) { clearInterval(ringTimer); ringTimer = null; }
    // The ring yields the moment the line answers — a long ringback used to
    // keep singing over the DJ's hello, because only the TIMER stopped and
    // the started file ran to its end. A short fade rather than a hard
    // pause, so stopping mid-waveform never clicks. cutRing:false is the
    // old behaviour, kept for an operator whose ring is a jingle they want
    // whole — the started cycle finishes, no new one begins.
    const a = ringAudio;
    ringAudio = null;
    if (!a || soundConfig.cutRing === false) return;
    const step = () => {
      if (a.volume > 0.08) { a.volume -= 0.08; setTimeout(step, 25); }
      else { try { a.pause(); } catch (e) { /* already gone */ } }
    };
    step();
  }

  // Shared by the caller's card and the operator's panel, so the two can
  // never describe the phone differently. Defined above the compact
  // cut-off below because an embed needs it as much as the full page.
  // Grouped by what the DJ actually DOES with the ask, because "reads the
  // station and answers you" and "puts a show on air for every listener" are
  // different kinds of thing and the flat list read as one undifferentiated
  // menu (operator-reported). `group` keys into ASK_GROUPS below; entries are
  // kept CONTIGUOUS by group so both renderers can emit a heading when the
  // group changes without sorting. Order within a group is unchanged.
  const ASK_GROUPS = [
    ['talk', 'Just talk, or ask about the station',
      'The DJ answers you — reading live station state or speaking from character. Nothing is changed and nothing goes to air.'],
    ['request', 'Request music',
      'A track by name, a sound you can only describe, a mood or an era — the DJ has a different way in for each, and can take one back out before it airs. The main thing a caller does.'],
    ['air', 'Say something on the air',
      'A shoutout, a dedication, a message — read out to everyone listening in the DJ’s own voice.'],
    ['segment', 'Run a station segment',
      'The station’s own set pieces — weather, news, a story — played on air by name.'],
    ['show', 'Change what’s on the air',
      'The furthest-reaching things a caller can do: they change what EVERY listener hears, and a show change outlasts the call. Hand these out most carefully.'],
    ['message', 'Leave a message',
      'The answering machine, for when a live call is not what they want.'],
  ];
  const ASKS = [
    // --- talk / ask about the station (reads + narrative) ---
    { group: 'talk', need: null, say: '“What’s playing right now?”',
      why: 'Reads live station state — always available.' },
    { group: 'talk', need: null, say: '“What have you been playing tonight?”',
      why: 'Recent history and what’s queued next.' },
    { group: 'talk', need: null, say: '“What’s on after this show?”',
      why: 'The current show always; the rest of the line-up if “Know the rest of the line-up” is on.' },
    { group: 'talk', need: null, say: '“Who is this? What’s the story behind this record?”',
      why: 'Answered in character — the DJ knows what’s playing and talks about it.' },
    { group: 'talk', need: null, say: '“How long have you been doing the night shift?”',
      why: 'Answered in character from the DJ Card — no tool needed.' },
    { group: 'talk', need: 'allow_listener_countries', say: '“Where’s everyone listening from?”',
      why: 'The countries the station’s last day of listeners came from — only ones with a few listeners each.' },
    // --- request music ---
    { group: 'request', need: 'allow_requests', say: '“Can you play something slower?”',
      why: 'Vague requests work — the station resolves them.' },
    // Deliberately the station's own request-slip vocabulary, so the phone and
    // the request drawer teach callers the same things.
    { group: 'request', need: 'allow_requests', say: '“Something for late-night driving.”',
      why: 'A mood, an occasion or an era goes to the station’s picker, not a name search.' },
    { group: 'request', need: 'allow_requests', say: '“More like this one.” / “Surprise me.”',
      why: 'Follow-ons and open picks are valid requests on their own.' },
    { group: 'request', need: 'allow_requests', say: '“Something from the late seventies?”',
      why: 'An era is a request like any other — no track name needed.' },
    { group: 'request', need: 'allow_requests', say: '“Anything similar to Fleetwood Mac?”',
      why: 'The station matches on feel, not just on title.' },
    { group: 'request', need: 'allow_requests', say: '“Can you keep it mellow for the next few?”',
      why: 'A run of requests in one mood — capped by the per-call action limit.' },
    { group: 'request', need: 'allow_library_search', say: '“Have you got any Fleetwood Mac?”',
      why: 'Searches the real library before promising anything.' },
    { group: 'request', need: 'allow_library_search', say: '“What’s new in the library?”',
      why: 'Reads the recently-added shelf — the newest arrivals, newest first.' },
    { group: 'request', need: 'allow_library_search', say: '“What jazz have you got from the sixties?”',
      why: 'Browses by genre, era and mood rather than by name.' },
    { group: 'request', need: 'allow_sound_search', say: '“Something dreamy and cinematic?”',
      why: 'Finds music by how it actually sounds, not by words in the title.' },
    { group: 'request', need: 'allow_sound_search', say: '“Got anything more like this one?”',
      why: 'Uses the station’s own neighbours of the track on air.' },
    { group: 'request', need: 'allow_exact_queue', say: '“The second one — the live version.”',
      why: 'Queues that exact recording from the search results, not a re-match.' },
    { group: 'request', need: 'allow_album_queue', say: '“Have you got Rumours? Play the whole thing.”',
      why: 'Queues the full album in one go — every track the library holds of it.' },
    { group: 'request', need: 'allow_album_queue', say: '“Queue up a mix of 90s rock.”',
      why: 'The DJ picks a handful from the real shelves and lines them all up at once.' },
    { group: 'request', need: 'allow_cancel_queue', say: '“Actually, scrap that last one.”',
      why: 'Pulls it back out — if it hasn’t reached the air yet.' },
    { group: 'request', need: 'allow_cancel_queue', say: '“Can mine go on next?”',
      why: 'Moves their waiting track to the front of the queue, behind only what’s already cued.' },
    { group: 'request', need: 'allow_favorite', say: '“I love this one — give it a like.”',
      why: 'Adds your like to the track on air, the same heart a listener taps.' },
    { group: 'request', need: 'allow_unfavorite', say: '“Actually, take the like off this.”',
      why: 'Removes the operator’s heart from the current track — admin only.' },
    { group: 'request', need: 'allow_requests', say: '“Where’s my song in the running order?”',
      why: 'Reads its real position — “third up, about ten minutes” rather than a guess.' },
    // --- on the air (reaches every listener) ---
    { group: 'air', need: 'allow_announcements', say: '“Can you say hi to my brother on air?”',
      why: 'Hands a line to the on-air DJ to read in persona.' },
    { group: 'air', need: 'allow_announcements', say: '“Tell everyone what we just talked about.”',
      why: 'Puts the gist of the call on air.' },
    { group: 'segment', need: 'allow_skills', say: '“What’s the weather doing?” / “Any news?”',
      why: 'Runs the station’s own weather or news segment.' },
    { group: 'segment', need: 'allow_skills', say: '“Give my mate a dedication.”',
      why: 'Runs the dedication or shoutout segment.' },
    { group: 'segment', need: 'allow_skills', say: '“Tell us a story about the old days.”',
      why: 'Story time / remembrance segments, in the DJ’s own voice.' },
    { group: 'show', need: 'allow_skip_track', say: '“Can you skip this one?”',
      why: 'Ends the record for EVERYONE listening, not just the caller.' },
    { group: 'show', need: 'allow_dj_segment', say: '“Do the station ident.” / “Read the time.”',
      why: 'Fires a programme beat on air — a station ID, the hour, a link.' },
    { group: 'show', need: 'allow_takeover', say: '“Any chance of putting the late show on?”',
      why: 'Puts a different DJ on air for everyone, for an hour, from the end of this record.' },
    { group: 'show', need: 'allow_takeover', say: '“Actually, put it back to normal.”',
      why: 'Cancels a show takeover early and hands the schedule back — same permission as setting one.' },
    { group: 'show', need: 'allow_steer', say: '“Something more upbeat for the next hour.”',
      why: 'Steers what the whole station picks and says for a bounded window — from the end of this record, then it lets go by itself. Needs SUB/WAVE 1.31 or later.' },
    { group: 'show', need: 'allow_steer', say: '“You can stop steering it now.”',
      why: 'Lifts a steer early — same permission as setting one.' },
    { group: 'show', need: 'allow_never_play', say: '“Never play this one again.”',
      why: 'Bans the current record from the station permanently — it leaves the queue and is never picked again. The same permission can lift a ban.' },
    // --- leave a message ---
    { group: 'message', need: 'allow_voicemail', say: '“Can I leave a message for the DJ?”',
      why: 'The answering machine — available wherever the voicemail switches allow it.' },
    // --- go live ---
    { group: 'show', need: 'allow_on_air', say: 'Set the switch above to ON AIR before you call.',
      why: 'The phone-in: your conversation with the DJ goes out on the station while it happens, a few seconds behind. Chosen before the call with the PRIVATE | ON AIR switch, never sprung on you mid-call.' },
  ];

  // The other half of the truth: what a caller CANNOT do, and why. Without
  // this the permissions list reads as if anything might be one toggle away.
  //
  // Everything here must be true at EVERY setting, which is the whole value of
  // the list — and it has now been wrong twice in the same way. "Start or end
  // a show, or hand over to another DJ" lived here until show takeover shipped
  // as an opt-in permission. "Skip or stop the current track" outlasted
  // `allow_skip_track` by longer: the panel told an operator, in the section
  // whose job is to say what a caller can never do, that a caller could never
  // skip a track — three sections below a checkbox that lets them.
  //
  // So: nothing goes in this list that has a settings field. The entries below
  // are exactly the tools gated NEVER in call/tools/registry.py, plus the
  // shows CRUD the station never exposes to us at all.
  const NEVER = [
    ['Fire sound effects or stingers', 'nothing to add to a call, plenty to disrupt on air'],
    ['Rebuild the playlist', 'one caller should not reshape the night for everyone'],
    ['Create, edit or delete a show, or change the weekly schedule', 'the programming itself is the operator’s'],
  ];

  // ---------------------------------------------------- the station stream
  // ONE engine for every surface that plays the broadcast: the card's tune-in
  // bed under a call, the card's player sheet, and the panel's transport. It
  // lived in call.js until the panel grew a transport of its own — the CORS
  // retry and the mixed-content warning below took three incidents to get
  // right, and a second copy would only ever have had the older bugs.
  //
  // `s` is the slot: where the stream lands, and who hears what happened.
  //   get()/set(el)  the element this chain owns. set() is the caller's one
  //                  chance to refuse a LATE arrival — a stop that landed
  //                  while the chain was still walking the mounts.
  //   level()        0..1, applied as it starts.
  //   onPlaying(el)  it is playing. onDead() nothing would. onBlocked()
  //                  (optional) the BROWSER refused, which is a different
  //                  thing from the stream being down.
  //
  // Which URL has already had its CORS attempt refused, so the retry below is
  // one deep rather than a loop.
  let lastPlainAttempt = '';

  function playFirstWorking(urls, i, s) {
    if (i >= urls.length) {
      // Was console.info, which meant nobody ever found out. The commonest
      // cause is an http stream on an https page: the browser blocks it as
      // mixed content and nothing plays at all.
      console.warn(
        'Talk Wave: could not play the station stream. Tried:', urls.join(', '),
        '— if these are http:// and this page is https://, the browser blocked ' +
        'them as mixed content. Set the station stream URL in settings.'
      );
      s.set(null);
      s.onDead();
      return;
    }
    try {
      // crossOrigin FIRST, because a CORS-clean element is the one that can
      // join the call's own audio graph — see mixStation. A station that does
      // not send the headers fails to load with it set, and the error handler
      // below retries the same URL plain before moving on to the next mount:
      // the worst case is the behaviour this has always had, on its own
      // output, rather than a silent stream.
      const plain = urls[i] === lastPlainAttempt;
      const el = new Audio();
      if (!plain) el.crossOrigin = 'anonymous';
      el.dataset.cors = plain ? 'no' : 'ok';
      el.src = urls[i];
      el.volume = s.level();
      el.muted = s.level() <= 0;
      el.addEventListener('error', () => {
        if (s.get() !== el) return;
        try { el.pause(); } catch (e) {}
        s.set(null);
        // The CORS attempt failing is not this mount failing — try it plain
        // once before giving up on it.
        if (el.dataset.cors === 'ok') {
          lastPlainAttempt = urls[i];
          playFirstWorking(urls, i, s);
        } else {
          playFirstWorking(urls, i + 1, s);
        }
      }, { once: true });
      // A live stream has no end, so `ended` means the station closed the
      // connection CLEANLY: a restart, or the phone hopping from wifi to
      // mobile data. No `error` fires for that, so the element stayed set and
      // the card showed "playing" over silence until stop-then-play. Tune in
      // again from the first mount; one that ends within seconds of starting
      // is not a stream, and the walk moves on so this cannot spin.
      const tunedAt = Date.now();
      el.addEventListener('ended', () => {
        if (s.get() !== el) return;
        s.set(null);
        playFirstWorking(urls, Date.now() - tunedAt > 10000 ? 0 : i + 1, s);
      }, { once: true });
      s.set(el);
      // A stop while this chain was mid-flight refuses the set — bail rather
      // than resurrecting a stream that was just turned off.
      if (s.get() !== el) return;
      el.play().then(() => {
        if (s.get() === el) s.onPlaying(el);
      }).catch((err) => {
        if (s.get() !== el) return;
        s.set(null);
        // Autoplay refused is the BROWSER's answer about this page, not this
        // mount's failure — walking the alternates would just collect the
        // same refusal N times and end claiming the stream is dead.
        if (err && err.name === 'NotAllowedError') {
          if (s.onBlocked) s.onBlocked();
          return;
        }
        playFirstWorking(urls, i + 1, s);
      });
    } catch (e) {
      s.set(null);
      playFirstWorking(urls, i + 1, s);
    }
  }

  // ------------------------------------------- carrying the music next door
  // The card and the panel are two documents, and no <audio> element survives
  // the navigation between them: walking to /settings stopped the music, which
  // is the operator's own report. What CAN cross is the INTENT — the station is
  // wanted in this tab — so each page writes it on the way out and the next one
  // reads it on the way in and tunes back in at the live edge.
  //
  // sessionStorage, not local: this is about THIS tab. A tab that closes should
  // not teach the next one to start playing by itself.
  //
  // WANTED, not "was playing", because a browser that refuses to start audio on
  // a fresh page load must not quietly turn the intent off. The transport
  // arrives with PLAY lit, the intent stands, and the next hop tries again.
  const PLAYER_HANDOFF = 'callinPlayerHandoff';
  // Generous for any navigation, and far short of a tab the browser restores
  // tomorrow — which is the case this exists for. An intent that old is not a
  // walk between two pages, so it is DROPPED rather than carried: leaving it
  // standing would mean a restored tab starts playing at whoever opens it, one
  // hop later, having been nudged fresh by a page it merely passed through.
  const HANDOFF_FRESH_MS = 90000;

  function readPlayerHandoff() {
    try {
      const h = JSON.parse(tabStore.getItem(PLAYER_HANDOFF) || 'null');
      if (!h || !h.wanted) return null;
      if (Date.now() - (h.at || 0) >= HANDOFF_FRESH_MS) {
        tabStore.removeItem(PLAYER_HANDOFF);
        return null;
      }
      return { volume: typeof h.volume === 'number' ? h.volume : null };
    } catch (e) { return null; }
  }

  function writePlayerHandoff(wanted, volume) {
    try {
      tabStore.setItem(PLAYER_HANDOFF, JSON.stringify(
        { wanted: !!wanted, volume: volume, at: Date.now() }));
    } catch (e) { /* private mode or a full quota: the music just stops here */ }
  }

  return {
    $, params, compact, captionsMode, framed, themeForcedByHost, themeDefault,
    applySkin, skinForced, safeStorage, store, tabStore,
    ASKS, ASK_GROUPS, NEVER, CALL_KEY, callKey, rememberCallKey, callKeyExpired,
    ctx, resetCtx, pack, playSound, startRinging, stopRinging,
    setSounds, setVolume, getVolume, THEME_ICONS, LINK_ICONS,
    playFirstWorking, readPlayerHandoff, writePlayerHandoff,
  };
})();

