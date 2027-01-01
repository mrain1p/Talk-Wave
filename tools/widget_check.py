"""Drive the widget in a real browser and fail on what text checks cannot see.

A4, decided 2026-08-28. The Python suite reads the widget's source — script
tags, DOM ids, brace balance — and that has twice not been enough: a
duplicated selector line silently killed every CSS rule after it and the
embed re-inflated to 896px with zero errors anywhere (the suite stayed
green), and a stray */ turned a comment's tail into live CSS and ate the
rule underneath (found by LOOKING at the page, 2026-08-14). ~14,700 lines of
browser JS have no other executable check.

This is Playwright for PYTHON, deliberately: no npm, no node_modules, no
package.json — web-widget/CLAUDE.md's no-build rule stands. It is a DEV
TOOL, not part of the suite: it needs `pip install playwright` +
`playwright install chromium webkit` in the venv, so the image needs nothing
new. Run it after any change to web-widget/, before a release:

    python tools/widget_check.py

TWO ENGINES, since 2026-12-31. Every check runs in Chromium and then again in
WebKit, Safari's engine: the card's home is a phone, half of those are iPhones,
and the workarounds recorded in call.js and style.css for Safari had no
executable check at all. The first WebKit run found the Call button pushed off
a rotated phone's screen and an error in the console of every embed.
`--browser chromium` (or `webkit`) runs one. Playwright's WebKit is the engine,
not an iPhone: it has no URL bar that retracts and no real microphone, so a
green row here is not a phone in the hand. ENGINE_GAPS is what it cannot do,
and a row it cannot run prints `skip` with the reason, never `ok`.

It boots its own stub (tools/panel_dev_server.py) on a scratch port, drives
BOTH pages plus the embed's compact mode headlessly, and checks the things
the incidents were made of:

  - a page that throws on load (pageerror — the 0.9.63 class)
  - CSS that parsed but died (computed-style spot checks on load-bearing
    rules from every sheet each page loads)
  - the two-pages contract as the BROWSER sees it (which sheets and scripts
    actually attached, not which tags the HTML mentions)
  - compact mode actually compacting
  - the three faces (phone, player, guide) on four surfaces — a portrait
    phone, a landscape phone, a folded phone's cover, the 620x544 page card
    — each holding the rules the card's design system states in words
    (added 2026-09-17: five releases of card work had shipped past a
    harness that drove one face at one width)
  - every control a caller can press, pressed, and the state it should
    reach read back — route, heart, theme, the call to its honest failure
    and back, the player's tabs/skip/request/play, the guide's week grid,
    fold, portrait and takeover (the 2026-09-17 by-hand pass, repeatable)
  - the installed app OPENING with the server gone, which is the service
    worker's one job

Failed fetches against the stub's fixture gaps are reported, not fatal —
the stub is not the product; a JS exception is.

LOCALHOST ONLY. Like tools/call_harness.py, this refuses any base that is
not the loopback: pointing a browser harness at the operator's deployment
would hammer a live box to answer a dev-box question. There is no override
flag, and none should be added.
"""

from __future__ import annotations

import argparse
import json
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
LOCAL = ("localhost", "127.0.0.1", "::1")


def refuse_remote(base: str) -> str:
    # urlparse().hostname, not a naive colon-split: the split parsed
    # http://[::1]:8123 as host "[" (the first colon sits inside the IPv6
    # brackets), rejecting the very ::1 the allowlist names (cloud review,
    # 2026-08-28). hostname normalises bracketed and bare IPv6 to "::1".
    from urllib.parse import urlparse

    parsed = urlparse(base if "//" in base else "//" + base)
    host = (parsed.hostname or "").lower()
    if host not in LOCAL:
        sys.exit(f"widget_check drives {LOCAL} only — never a deployment. "
                 f"Got: {host!r}")
    return base


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def boot_stub(port: int) -> subprocess.Popen:
    import os

    env = dict(os.environ)
    env["PORT"] = str(port)
    proc = subprocess.Popen(
        [sys.executable, str(REPO / "tools" / "panel_dev_server.py")],
        env=env,
        cwd=str(REPO),
    )
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return proc
        except OSError:
            if proc.poll() is not None:
                sys.exit("the stub exited before it listened — run "
                         "tools/panel_dev_server.py by hand to see why")
            time.sleep(0.2)
    proc.kill()
    sys.exit("the stub never listened on its port")


class Report:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str]] = []
        self.engine = ""

    def add(self, verdict: str, name: str, detail: str = "") -> None:
        self.rows.append((verdict, name, detail))
        tag = f"[{self.engine}] " if self.engine else ""
        print(f"  {verdict:<5} {tag}{name}" + (f" — {detail}" if detail else ""))

    @property
    def failed(self) -> bool:
        return any(v == "FAIL" for v, _, _ in self.rows)


ENGINES = ("chromium", "webkit")

# What an engine's TEST BUILD cannot do, each a reason somebody can check. The first is the
# only one that costs rows: they are reported as `skip`, by name, never silently passed, and
# they are decided by asking the page (_CAN_CALL), so a build that has a microphone runs them.
ENGINE_GAPS = {
    "webkit": (
        "Playwright's WebKit on Windows ships no navigator.mediaDevices and no AudioContext, "
        "which Safari has: the two rows that place a call (to its honest failure) are skipped "
        "there. Faking both would test the fake",
        "requests from a page a service worker controls never reach a route handler: the "
        "stale-page check, which stages /live per answer, opens its page with service "
        "workers blocked",
        "new Touch() is an illegal constructor: the drag helper falls back to a plain "
        "event carrying the same touch lists",
    ),
}
_CAN_CALL = ("() => !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia"
             " && (window.AudioContext || window.webkitAudioContext))")
_NO_CALL = "this browser build has no microphone or audio engine to place a call with"


class _Browser:
    """One engine's browser, as the checks use it: new_context, new_page, close.

    The checks were written against Playwright's own object and still read that way; this
    adds the engine's name, for the check that must open its page differently (ENGINE_GAPS).
    """

    def __init__(self, browser, name: str) -> None:
        self._browser = browser
        self.name = name

    def new_context(self, **kw):
        return self._browser.new_context(**kw)

    def new_page(self, **kw):
        return self.new_context(**kw).new_page()

    def close(self) -> None:
        self._browser.close()


def check_page(page, rep: Report, name: str, url: str,
               sheets: set[str], scripts: set[str],
               styles: list[tuple[str, str, str]]) -> None:
    """One page: load it, then assert what the BROWSER ended up with."""
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    console: list[str] = []
    page.on("console", lambda m: console.append(m.text)
            if m.type == "error" else None)
    page.goto(url, wait_until="load")
    page.wait_for_timeout(400)

    if errors:
        rep.add("FAIL", f"{name}: no JS exception on load", errors[0][:160])
    else:
        rep.add("ok", f"{name}: no JS exception on load")
    if console:
        rep.add("note", f"{name}: {len(console)} console error(s) "
                        "(stub fixture gaps are expected)",
                console[0][:120])

    got_sheets = set(page.evaluate(
        "[...document.styleSheets].map(s => s.href && s.href.split('/')"
        ".pop().split('?')[0]).filter(Boolean)"))
    if got_sheets == sheets:
        rep.add("ok", f"{name}: stylesheets attached = {sorted(sheets)}")
    else:
        rep.add("FAIL", f"{name}: stylesheet contract",
                f"expected {sorted(sheets)}, browser has {sorted(got_sheets)}")

    # CDN riders are filtered out by name: LiveKit (both pages' SDK) and the
    # Google Cast sender (the call page's Chromecast path, 2026-09-01) are
    # deliberate externals, not page-contract drift.
    got_scripts = set(page.evaluate(
        "[...document.scripts].map(s => s.src && s.src.split('/').pop()"
        ".split('?')[0]).filter(s => s && !s.startsWith('livekit')"
        " && !s.startsWith('cast_sender'))"))
    if got_scripts == scripts:
        rep.add("ok", f"{name}: scripts attached = {sorted(scripts)}")
    else:
        rep.add("FAIL", f"{name}: script contract",
                f"expected {sorted(scripts)}, browser has {sorted(got_scripts)}")

    for selector, prop, expect in styles:
        got = page.evaluate(
            "([sel, prop]) => { const el = document.querySelector(sel);"
            " return el ? getComputedStyle(el)[prop] : null; }",
            [selector, prop])
        if got is None:
            rep.add("FAIL", f"{name}: {selector} exists", "not in the DOM")
        elif expect in str(got):
            rep.add("ok", f"{name}: {selector} {prop} carries {expect!r}")
        else:
            rep.add("FAIL", f"{name}: {selector} {prop}",
                    f"wanted {expect!r} in {got!r} — the rule that sets it "
                    "is dead in the browser")


# --- the three faces, on every surface ---------------------------------------
# The card became three faces on 2026-09-03 (0.99.39) and then had four passes
# with the phone in hand (0.99.40–0.99.43): five releases this harness could
# not see, because it drove one face at one width. Every promise pinned here
# is one the changelog or the card's design system
# (.claude/skills/talkwave-card-design) states in words:
#   - the whole surface never scrolls; only a face's own middle does
#     (operator's rule, 2026-09-01) — #lineBox, .plpanelbody, #guideScroll
#   - the page card is 620x544 exactly (0.99.40, "the card on a computer
#     works again")
#   - a landscape phone turns the faces row into a rail down the left edge
#     (0.99.42), and a folded phone's cover keeps the rail icon-only
#   - nothing overflows sideways on any of them
FACES = (
    # (face, its button, the view it reveals, the regions allowed to scroll —
    # at least one of them must). The guide's middle is one column in
    # portrait and, in landscape, a grid whose listing column scrolls while
    # the show on air stands unclamped beside it (0.99.42).
    ("phone", "facePhone", None, ("#lineBox",)),
    ("player", "facePlayer", "playerView", (".plpanelbody",)),
    ("guide", "faceGuide", "guideView",
     ("#guideScroll", "#guideScroll > .gdlist", "#guideScroll > .gdgrid")),
)
# A desktop window (>=1000x600) gets the full-screen player, not the card. The
# checks below that are about the card at that size ask for it by name.
_CARD = "?layout=card"

SURFACES = (
    # (surface, viewport, the promise particular to it)
    ("phone", (390, 844), "bleed"),          # ≤500px wide: the card is the screen
    ("landscape", (844, 390), "rail"),       # landscape, ≤560 tall: the rail
    ("cover", (720, 360), "rail-icons"),     # landscape, ≤400 tall: icons only
    ("desktop", (1100, 800), "card"),        # the 620x544 page card
)

# What sw.js precaches, read from the file so the offline check waits for
# the real list rather than a number that goes stale when the shell grows.
SHELL_URLS = re.findall(
    r"'(/[^']*)'",
    re.search(r"const SHELL = \[(.*?)\];",
              (REPO / "web-widget" / "sw.js").read_text(encoding="utf-8"),
              re.DOTALL).group(1))

_RECT = ("(sel) => { const el = document.querySelector(sel);"
         " if (!el) return null; const r = el.getBoundingClientRect();"
         " return [r.width, r.height]; }")
_STYLE = ("([sel, prop]) => { const el = document.querySelector(sel);"
          " return el ? getComputedStyle(el)[prop] : null; }")
_PAGE_SCROLL = ("(() => { const d = document.documentElement; return ["
                "d.scrollHeight - d.clientHeight, d.scrollWidth - d.clientWidth"
                "]; })()")


def _surface_promise(page, promise: str, vw: int) -> str:
    """'' when the surface keeps its particular promise, else why not."""
    if promise == "bleed":
        rect = page.evaluate(_RECT, ".card")
        if not rect or abs(rect[0] - vw) > 1:
            return f"card is {rect and round(rect[0])}px wide on a {vw}px phone"
        return ""
    if promise == "card":
        rect = page.evaluate(_RECT, ".card")
        if not rect or abs(rect[0] - 620) > 1 or abs(rect[1] - 544) > 1:
            return (f"card is {rect and round(rect[0])}x{rect and round(rect[1])}"
                    ", not 620x544")
        return ""
    # The rail: the faces row goes down the left edge as a column.
    pos = page.evaluate(_STYLE, [".facebar", "position"])
    direction = page.evaluate(_STYLE, [".facebar", "flexDirection"])
    if pos != "fixed" or direction != "column":
        return f"faces row is {pos}/{direction}, not a fixed column rail"
    if promise == "rail-icons":
        lab = page.evaluate(_STYLE, [".facebar .face .facelab", "display"])
        if lab != "none":
            return f"rail label is {lab!r} on a folded cover — should be icon-only"
    return ""


def check_faces(browser, rep: Report, base: str) -> None:
    """Every face on every surface: the view shows, its own middle scrolls,
    the page around it does not, and the surface keeps its own promise."""
    for surface, (vw, vh), promise in SURFACES:
        # Reduced motion, so a face switch lands at once instead of mid-swipe
        # — the sheet's own rule is that it kills every animation.
        ctx = browser.new_context(viewport={"width": vw, "height": vh},
                                  reduced_motion="reduce")
        page = ctx.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(f"{base}/{_CARD if vw >= 1000 else ''}", wait_until="networkidle")
        page.wait_for_timeout(400)
        name = f"faces@{surface} {vw}x{vh}"

        offered = page.evaluate(
            "() => document.querySelector('.card.faces') !== null"
            " && !document.getElementById('faceBar').hidden"
            " && ['facePhone', 'facePlayer', 'faceGuide'].every("
            "  id => { const b = document.getElementById(id);"
            "  return b && !b.hidden && b.getBoundingClientRect().width > 0; })")
        if not offered:
            rep.add("FAIL", f"{name}: all three faces offered",
                    "the stub switches the player and the guide on; the row "
                    "at the card's foot does not show all three")
            ctx.close()
            continue

        for face, btn, view, scrollers in FACES:
            if view is not None:
                page.click(f"#{btn}")
                page.wait_for_timeout(350)
            faults: list[str] = []
            shown = page.evaluate(
                "(view) => { const p = document.getElementById('playerView'),"
                " g = document.getElementById('guideView');"
                " const vis = el => el && !el.hidden"
                "   && el.getBoundingClientRect().height > 0;"
                " if (!view) return !vis(p) && !vis(g);"
                " return vis(document.getElementById(view)); }", view)
            if not shown:
                faults.append("the face's view is not the one showing")
            over = {s: page.evaluate(_STYLE, [s, "overflowY"]) for s in scrollers}
            if not any(v in ("auto", "scroll") for v in over.values()):
                faults.append(f"none of the face's middle scrolls: {over}")
            dy, dx = page.evaluate(_PAGE_SCROLL)
            if dy > 1 or dx > 0:
                faults.append(f"the page scrolls ({dy}px down, {dx}px "
                              "sideways) — only the face's middle may")
            why = _surface_promise(page, promise, vw)
            if why:
                faults.append(why)
            if errors:
                faults.append("JS exception: " + errors[0][:120])
                errors.clear()
            if faults:
                rep.add("FAIL", f"{name}: {face} face", "; ".join(faults))
            else:
                rep.add("ok", f"{name}: {face} face — shows, its middle "
                              f"scrolls, the page holds, {promise} kept")
        ctx.close()


# --- every control, pressed --------------------------------------------------
# The 2026-09-17 press-everything pass, made repeatable. That pass found two
# faults by hand that no load-time check could see (a clipped chip row, a
# hidden foot line); what it could not do was be run again next release.
# Each row here presses a control and reads the STATE it should reach — not
# that a handler ran, but what the caller would see: the route lit, the
# heart filled on both faces, the theme back where it started, the call at
# its honest failure and the card back to idle, the request posted and the
# box cleared, the week grid up, the portrait open with the name still
# readable. A control that answers with a JS exception fails the sweep.

def _wait_for(page, expr: str, secs: float = 6.0) -> bool:
    deadline = time.time() + secs
    while time.time() < deadline:
        if page.evaluate(expr):
            return True
        page.wait_for_timeout(150)
    return False


def check_controls(browser, rep: Report, base: str) -> None:
    ctx = browser.new_context(viewport={"width": 390, "height": 844},
                              reduced_motion="reduce")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    posted: list[str] = []
    page.on("request", lambda r: posted.append(
        f"{r.method} {r.url[len(base):].split('?')[0]}")
        if r.url.startswith(base) else None)
    page.goto(f"{base}/", wait_until="networkidle")
    page.wait_for_timeout(400)

    def row(name: str, ok: bool, why: str = "") -> None:
        if errors:
            ok, why = False, ("JS exception: " + errors[0][:120] +
                              (f" ({why})" if why else ""))
            errors.clear()
        rep.add("ok" if ok else "FAIL", f"controls: {name}", "" if ok else why)

    # The route switch lights the on-air side and relabels the call.
    idle_label = page.evaluate("() => document.getElementById('callBtn').textContent.trim()")
    page.click("#routeOn")
    page.wait_for_timeout(250)
    lit = page.evaluate(
        "() => document.querySelector('.card').classList.contains('route-on')"
        " && document.getElementById('routeOn').getAttribute('aria-checked') === 'true'")
    live_label = page.evaluate("() => document.getElementById('callBtn').textContent.trim()")
    page.click("#routeOff")
    page.wait_for_timeout(250)
    back = page.evaluate("() => !document.querySelector('.card').classList.contains('route-on')")
    row("route switch goes on air and back", lit and back and live_label != idle_label,
        f"lit={lit} back={back} labels {idle_label!r}/{live_label!r}")

    # The heart. The card's and the player's are separate states on purpose
    # (call.js: "the card must never claim a heart it did not press"), so
    # the row is: the pressed heart lights at once, and the player's heart
    # reads the like back from the server when the sheet opens — never the
    # one repainting the other.
    page.click(".nplike")
    lit = _wait_for(page, "() => document.querySelector('.nplike').classList.contains('liked')", 3)
    page.click("#facePlayer")
    read_back = _wait_for(page, "() => document.querySelector('.plheart').classList.contains('liked')", 3)
    page.click("#facePhone")
    page.wait_for_timeout(300)
    row("the pressed heart lights, and the player reads the like back on opening",
        lit and read_back, f"lit={lit} readBack={read_back}")

    # The theme cycles and comes home: light, dark, the station's own, auto.
    page.click("#themeBtn")
    page.wait_for_timeout(200)
    stepped = page.evaluate("() => !!document.documentElement.dataset.theme")
    for _ in range(3):
        page.click("#themeBtn")
        page.wait_for_timeout(200)
    home = page.evaluate(
        "() => !document.documentElement.dataset.theme"
        " && !(localStorage.getItem('callinTheme') || '')")
    row("theme cycles four stops and back to auto", stepped and home,
        f"stepped={stepped} home={home}")

    # The call: minted, refused by the stand-in, and the card back to idle
    # with the slot released — the 0.9.117-era teardown, walked.
    if page.evaluate(_CAN_CALL):
        page.click("#callBtn")
        failed = _wait_for(page, "() => /could not connect/i.test("
                                 "document.getElementById('statusText').textContent)")
        page.wait_for_timeout(300)
        idle = page.evaluate(
            "() => document.querySelector('.card').dataset.mode === 'idle'"
            " && document.getElementById('hangBtn').hidden"
            " && !document.getElementById('callBtn').hidden")
        minted = "POST /token" in posted
        released = "POST /call-ended" in posted
        row("call reaches 'Could not connect' and the card comes back",
            failed and idle and minted and released,
            f"failed={failed} idle={idle} minted={minted} released={released}")
    else:
        rep.add("skip", "controls: call reaches 'Could not connect' and the card comes back",
                _NO_CALL)

    # The player: its tabs, the skip, a request, and play.
    page.click("#facePlayer")
    page.wait_for_timeout(400)
    page.click(".pltab:nth-of-type(2)")
    page.wait_for_timeout(250)
    tab = page.evaluate("() => (document.querySelector('.pltab.on') || {}).textContent || ''")
    page.click(".pltab:nth-of-type(1)")
    row("player tabs switch", "played" in tab.lower(), f"active tab reads {tab!r}")
    page.click("#plSkipBtn")
    page.wait_for_timeout(500)
    # The receipt lands in #plOpFlash (flashOpResult), the row every player
    # action reports through since 2026-09-02.
    skipped = "POST /player/skip" in posted and page.evaluate(
        "() => { const f = document.getElementById('plOpFlash');"
        " return !!f && !f.hidden && /skipped/i.test(f.textContent); }")
    row("skip posts and reports itself in the row", skipped)
    page.fill("#plReqInput", "something slow for the rain")
    page.click("#plReqSend")
    page.wait_for_timeout(600)
    sent = "POST /player/request" in posted and page.evaluate(
        "() => document.getElementById('plReqInput').value === ''")
    row("request posts and the box clears", sent)
    page.click("#plPlayBtn")
    page.wait_for_timeout(400)
    playing = page.evaluate("() => /pause/i.test(document.getElementById('plPlayBtn').textContent)")
    page.click("#plPlayBtn")
    page.wait_for_timeout(300)
    paused = page.evaluate("() => /play/i.test(document.getElementById('plPlayBtn').textContent)")
    row("play toggles to pause and back", playing and paused)

    # The guide: week and day, the span, the fold, the portrait, a takeover.
    page.click("#faceGuide")
    page.wait_for_timeout(500)
    page.click("#guideViewWeek")
    page.wait_for_timeout(300)
    grid = page.evaluate("() => !document.getElementById('guideGrid').hidden")
    page.click("#guideSpan24")
    page.wait_for_timeout(200)
    span = page.evaluate(
        "() => document.getElementById('guideSpan24').getAttribute('aria-pressed') === 'true'")
    page.click("#guideViewDay")
    page.wait_for_timeout(300)
    listed = page.evaluate("() => !document.getElementById('guideList').hidden")
    row("guide reads as a week grid, takes a span, and comes back to the day",
        grid and span and listed, f"grid={grid} span={span} day={listed}")
    before = page.evaluate("() => document.querySelector('.gdherobox').classList.contains('min')")
    page.click(".gdherofold")
    page.wait_for_timeout(300)
    after = page.evaluate("() => document.querySelector('.gdherobox').classList.contains('min')")
    row("the show on air folds and unfolds", before != after)
    page.click(".gdherofig.gdzoom")
    page.wait_for_timeout(300)
    portrait = page.evaluate(
        "() => { const f = document.querySelector('.gdherofig.gdzoom');"
        " const n = document.querySelector('.gdheronames');"
        " if (!f || !n) return {big: false};"
        " const fr = f.getBoundingClientRect(), nr = n.getBoundingClientRect();"
        " return {big: f.classList.contains('big'), under: nr.top >= fr.bottom - 1,"
        "  clipped: n.querySelector('.gdheroname').scrollWidth"
        "   > n.querySelector('.gdheroname').clientWidth + 1}; }")
    page.click(".gdherofig.gdzoom")
    page.wait_for_timeout(300)
    shut = page.evaluate(
        "() => !document.querySelector('.gdherofig.gdzoom').classList.contains('big')")
    row("the portrait opens under the name, unclipped, and shuts again",
        portrait.get("big") and portrait.get("under") and not portrait.get("clipped") and shut,
        f"{portrait} shut={shut}")
    page.click(".gdtake:not(.back)")
    page.wait_for_timeout(200)
    asked = page.evaluate("() => !document.getElementById('confirmPop').hidden") \
        and "POST /station/override" not in posted
    row("put on air asks before it takes the station", asked)
    page.click("#confirmYes")
    page.wait_for_timeout(700)
    took = "POST /station/override" in posted and page.evaluate(
        "() => !!document.querySelector('.gdtake.back')")
    row("put on air posts the takeover and the row offers the hand-back", took)

    row("no JS exception across the sweep", True)
    ctx.close()


# Controls the sweep below must not press, and why each one. A deny list
# rather than an allow list on purpose: an allow list goes stale silently the
# day somebody adds a button, which is the failure this whole file exists to
# stop. Anything not named here gets pressed.
PANEL_KEEP_OFF = {
    "logoutBtn": "signs out — everything after it would be pressing a gate",
    # The dashboard's own sign-out clicks logoutBtn, which RELOADS the page.
    # It ships hidden and appears once the sign-in probe lands, so whether
    # the sweep reached it was a race: when it did, the reload destroyed the
    # page under the next press and the sweep came up short — "tileOnAir:
    # Execution context was destroyed" and 46 of 50, on 3 of 5 runs
    # (2026-10-01), against a panel nothing had changed.
    "dashLogoutBtn": "signs out via logoutBtn — reloads the page mid-sweep",
    "loginBtn": "the panel is already unlocked here; Unlock with no password "
                "is the gate's own error path, not a control",
    "setPwBtn": "opens the change-password flow",
    "setGuestBtn": "sets a guest code the rest of the sweep would then need",
    "uploadSoundBtn": "a file picker the harness cannot close",
    "resetBtn": "resets this page's settings to defaults, mid-sweep",
    "clearGuestBtn": "destructive",
    "ovClear": "destructive — clears the station override",
    "dumpBtn": "destructive — pulls the show off air",
    "olEditDelete": "destructive — removes a topic",
    "olCloseBtn": "closes the open line the rows after it are about",
    "vmClearBtn": "destructive — clears the voicemail stage",
    "callsClearBtn": "destructive",
    "logsClearBtn": "destructive",
    "saveOverlayDiscard": "throws away the edits the sweep just made",
    "copyEmbedBtn": "writes the clipboard, which needs a permission grant",
}


def check_panel_controls(browser, rep: Report, base: str) -> None:
    """Every page turned, every section opened, every safe control pressed.

    ~3,000 lines of panel JS with no unit tests and no runner, and until now
    this harness pressed ONE of its buttons. The panel's faults are the
    0.9.63 shape — a guard testing a dict that had changed from null to {},
    so the page fetched nothing, showed nothing and did not even prompt for a
    password, and shipped. Nothing in the Python suite could see it; one
    press can.

    The panel is PAGES (#panelNav chips), not one long form, and a control on
    a page nobody turned to has no client rects — measured here, 2026-09-17:
    a sweep that only opened the sections on the landing page reached 21 of
    the markup's 99 buttons and called that the panel. Each page is turned
    to, opened out, and swept twice, because pressing a tab on the Players
    page is how the controls behind it arrive.

    The claim is mechanical on purpose: nothing throws, and the number of
    controls reached is reported, so a page that silently stops painting
    shows up as the count collapsing rather than as a green run.
    """
    page = browser.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{base}/settings", wait_until="load")
    try:
        page.wait_for_selector("#panelNav a[data-page]", state="attached",
                               timeout=20000)
    except Exception:
        rep.add("FAIL", "panel sweep: the page painted at all",
                "#panelNav never got its chips"
                + (f"; first error: {errors[0][:120]}" if errors else ""))
        page.close()
        return

    pages = page.evaluate(
        "() => [...document.querySelectorAll('#panelNav a[data-page]')]"
        " .map((a) => a.dataset.page)")
    if len(pages) >= 5:
        rep.add("ok", f"panel sweep: {len(pages)} pages in the nav "
                      f"({', '.join(pages)})")
    else:
        rep.add("FAIL", "panel sweep: the nav has its pages",
                f"only {pages}")

    pressable = ("(off) => [...document.querySelectorAll('button[id]')]"
                 " .filter((b) => !off.includes(b.id) && !b.disabled"
                 "                && !b.hidden && b.getClientRects().length)"
                 " .map((b) => b.id)")
    press_one = ("(id) => { const b = document.getElementById(id);"
                 " if (b && !b.disabled) b.click(); }")

    pressed: set[str] = set()
    threw: list[str] = []
    for name in pages:
        page.evaluate(
            "(p) => { const a = document.querySelector("
            "  '#panelNav a[data-page=\\'' + p + '\\']');"
            " if (a) a.click(); }", name)
        page.wait_for_timeout(350)
        # Two rounds: the first presses the tabs and mode switches, the
        # second reaches what they revealed.
        for _round in (1, 2):
            page.evaluate("() => { document.querySelectorAll('details')"
                          " .forEach((d) => { d.open = true; }); }")
            page.wait_for_timeout(250)
            for el_id in page.evaluate(pressable, sorted(PANEL_KEEP_OFF)):
                if el_id in pressed:
                    continue
                pressed.add(el_id)
                before = len(errors)
                try:
                    page.evaluate(press_one, el_id)
                except Exception as e:
                    threw.append(f"{el_id}: {str(e)[:80]}")
                    continue
                page.wait_for_timeout(110)
                if len(errors) > before:
                    threw.append(f"{name}/{el_id}: {errors[before][:100]}")

    # The floor is MEASURED, not chosen: 63 controls on 2026-09-17 across the
    # twelve pages, against 21 for the same sweep before it learned to turn
    # them. It is here to catch a page that stops painting, so it sits under
    # the reading rather than at it.
    if len(pressed) >= 50:
        rep.add("ok", f"panel sweep: {len(pressed)} controls pressed across "
                      f"{len(pages)} pages ({len(PANEL_KEEP_OFF)} held back "
                      f"by name)")
    else:
        rep.add("FAIL", "panel sweep: the sweep reaches the panel's controls",
                f"only {len(pressed)} pressable buttons across {len(pages)} "
                f"pages — the panel is painting less than it used to")

    if threw:
        rep.add("FAIL", "panel sweep: no control throws when pressed",
                "; ".join(threw[:4]))
    else:
        rep.add("ok", "panel sweep: no control throws when pressed")

    # Whatever the presses did, this is still a panel: the section list and
    # the nav survive and no gate came up. A control that blanks the page
    # passes every row above and fails this one.
    alive = page.evaluate(
        "() => ({ nav: document.querySelectorAll('#panelNav a').length,"
        " secs: document.querySelectorAll('details.sec').length,"
        " gate: !!(document.getElementById('loginGate')"
        "          && !document.getElementById('loginGate').hidden) })")
    if alive["nav"] >= 5 and alive["secs"] >= 15 and not alive["gate"]:
        rep.add("ok", "panel sweep: the page is still standing afterwards "
                      f"({alive['secs']} sections, {alive['nav']} pages, "
                      "no gate)")
    else:
        rep.add("FAIL", "panel sweep: the page survives its own controls",
                f"{alive}")
    page.close()


def check_error_paths(browser, rep: Report, base: str) -> None:
    """The afternoon everything is down, which nothing had ever looked at.

    The stub answers every diagnostic ok, and each fixture in it carries a
    note saying "flip this to see the other branch" — so the panel's failure
    rendering and the card's outage line were reachable only by editing the
    stub by hand. They are the surfaces an operator needs most and the ones
    least often seen. `GET /stub/failing?stages=...` turns them on.

    Four things are worth a row each, and the first two are the reason this
    is driven rather than read:

      * a failed test PAINTS as a failure — `.result.bad` with the reason in
        it, not a blank box and not a green one;
      * the hearing test names WHICH engine failed, because a voice that
        cannot speak fails it without the ear being touched, and sending the
        operator to the wrong section is worse than no test;
      * a 401 that may only mean "the key was withheld from a draft address"
        does NOT offer to paste a key — panel.js suppresses that prompt when
        the answer carries a note, and nothing had exercised the suppression;
      * a caller who opens the app during an outage is told so, and can
        still reach the settings gear — the one case the operator most needs
        it, and the corner controls are driven off the /live that just
        failed.
    """
    ctx = browser.new_context(viewport={"width": 1100, "height": 900},
                              reduced_motion="reduce")
    ctx.request.get(f"{base}/stub/failing"
                    "?stages=env,station,llm,tts,stt,hooks,live")
    try:
        _panel_down(ctx, rep, base)
        _card_down(ctx, rep, base)
    finally:
        # Whatever happened above, the next check meets a working stub.
        ctx.request.get(f"{base}/stub/failing?stages=")
        ctx.close()


def _panel_down(ctx, rep: Report, base: str) -> None:
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{base}/settings", wait_until="load")
    try:
        page.wait_for_selector("#llmResult", state="attached", timeout=20000)
    except Exception:
        rep.add("FAIL", "errors: the panel painted at all",
                "#llmResult never attached"
                + (f"; first error: {errors[0][:120]}" if errors else ""))
        page.close()
        return

    # Clicked through the DOM, not page.click: every section is a closed
    # <details> and the buttons are attached rather than visible.
    press = "(id) => { const b = document.getElementById(id); if (b) b.click(); }"
    read = ("(id) => { const el = document.getElementById(id);"
            " return el ? { cls: el.className, text: el.textContent } : null; }")

    bad = []
    for btn, out in (("testStationBtn", "stationResult"),
                     ("testLlmBtn", "llmResult"),
                     ("testTtsBtn", "ttsResult"),
                     ("testSttBtn", "sttResult")):
        page.evaluate(press, btn)
    page.wait_for_timeout(1200)
    for btn, out in (("testStationBtn", "stationResult"),
                     ("testLlmBtn", "llmResult"),
                     ("testTtsBtn", "ttsResult"),
                     ("testSttBtn", "sttResult")):
        got = page.evaluate(read, out)
        if not got:
            bad.append(f"{out} is not in the DOM")
        elif "bad" not in got["cls"]:
            bad.append(f"{out} class {got['cls']!r} after a failed {btn}")
        elif len((got["text"] or "").strip()) < 8:
            bad.append(f"{out} says nothing: {got['text']!r}")
    if bad:
        rep.add("FAIL", "errors: every failed check paints as one", "; ".join(bad))
    else:
        rep.add("ok", "errors: station, model, voice and hearing all paint "
                      "their failure with a reason")

    # WHICH engine. The stub answers stage="ear", so the ear has to be named.
    heard = (page.evaluate(read, "sttResult") or {}).get("text") or ""
    if "ear" in heard.lower():
        rep.add("ok", "errors: the hearing test names the ear rather than "
                      "the voice")
    else:
        rep.add("FAIL", "errors: the hearing test says which engine failed",
                f"stage was 'ear' and the row reads {heard[:120]!r}")

    # The note, and the prompt it must suppress. maybeOfferKey appends a
    # paste-a-key control into the result row; with a note there is nothing
    # to offer, because the key exists and was withheld on purpose.
    llm = page.evaluate(
        "() => { const el = document.getElementById('llmResult');"
        " return el ? { text: el.textContent,"
        " offers: el.querySelectorAll('input, button').length } : null; }")
    if llm and "withheld" in (llm["text"] or "") and not llm["offers"]:
        rep.add("ok", "errors: a 401 from a draft address explains the "
                      "withheld key instead of asking for one")
    else:
        rep.add("FAIL", "errors: the withheld-key note replaces the key prompt",
                f"{llm}")

    if errors:
        rep.add("FAIL", "errors: no JS exception with everything down",
                errors[0][:160])
    else:
        rep.add("ok", "errors: no JS exception with everything down")
    page.close()


def _card_down(ctx, rep: Report, base: str) -> None:
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    # Loaded WHILE /live is failing: call.js holds one failed poll for 90
    # seconds against a card that answered recently, so an outage the caller
    # arrives into is the only shape that paints immediately.
    page.goto(f"{base}/{_CARD}", wait_until="load")
    page.wait_for_timeout(1500)
    got = page.evaluate(
        "() => ({ status: (document.getElementById('statusText')||{}).textContent,"
        " dot: (document.querySelector('#status .dot')||{}).className,"
        " gear: !!(document.getElementById('gearBtn')"
        "          && !document.getElementById('gearBtn').hidden) })")
    if "unreachable" in (got["status"] or "").lower():
        rep.add("ok", f"errors: the card says {got['status']!r} when /live "
                      "is down at load")
    else:
        rep.add("FAIL", "errors: an outage at load reads as one",
                f"the status line says {got['status']!r}")
    if got["gear"]:
        rep.add("ok", "errors: the settings gear survives the failed /live "
                      "the corner controls are driven off")
    else:
        rep.add("FAIL", "errors: the gear survives a failed /live",
                "no way into settings from an unreachable card")
    if errors:
        rep.add("FAIL", "errors: no JS exception on the outage card",
                errors[0][:160])
    else:
        rep.add("ok", "errors: no JS exception on the outage card")
    page.close()


def check_offline(browser, rep: Report, base: str, stub) -> None:
    """The installed app opens with the server gone — sw.js's one job.

    Not `set_offline`: that reaches the page's own network, and whether it
    reaches a worker's fetches has changed between browser versions. The
    stub is killed instead, which is what "no signal" actually is. So this
    runs LAST — nothing after it has a server to talk to.
    """
    if stub is None:
        rep.add("note", "offline: skipped — needs the stub this run booted "
                        "(not --base), so it can be taken away")
        return
    ctx = browser.new_context(viewport={"width": 390, "height": 844})
    page = ctx.new_page()
    page.goto(f"{base}/", wait_until="load")
    # call.js registers /sw.js on the real page over a secure context;
    # 127.0.0.1 counts. Wait for the worker to install its shell — every
    # entry of SHELL, fetched one by one — before taking the server away.
    # Polled through evaluate (which awaits a promise) rather than
    # wait_for_function (which does not, and returned on the pending
    # promise itself: the first run killed the stub mid-install and read
    # the half-cached shell as a broken worker).
    shell = len(SHELL_URLS)
    held = 0
    deadline = time.time() + 10
    while time.time() < deadline:
        held = page.evaluate(
            "() => caches.keys().then(ks => ks.length ? caches.open(ks[0])"
            ".then(c => c.keys()).then(k => k.length) : 0)")
        if held >= shell:
            break
        page.wait_for_timeout(200)
    if held < shell:
        rep.add("FAIL", "offline: the service worker installed its shell",
                f"{held} of {shell} shell entries cached within 10s")
        ctx.close()
        return
    stub.kill()
    stub.wait()
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", int(base.rsplit(":", 1)[1])),
                                          timeout=0.3):
                time.sleep(0.2)
        except OSError:
            break
    failed: list[str] = []
    page.on("requestfailed",
            lambda r: failed.append(r.url) if r.url.startswith(base) else None)
    try:
        page.reload(wait_until="load")
    except Exception as e:
        rep.add("FAIL", "offline: the app opens with no signal",
                f"reload with the server gone did not load: {str(e)[:120]}")
        ctx.close()
        return
    page.wait_for_timeout(400)
    has_card = page.evaluate("() => !!document.getElementById('callBtn')")
    shell_lost = [u for u in failed if u.rsplit(".", 1)[-1] in ("css", "js")]
    if has_card and not shell_lost:
        rep.add("ok", "offline: the app opens with the server gone — page, "
                      "sheets and scripts all answered from the shell")
    else:
        rep.add("FAIL", "offline: the app opens with no signal",
                ("no card" if not has_card else "") +
                (" shell files not cached: " + ", ".join(
                    u.rsplit("/", 1)[-1] for u in shell_lost) if shell_lost else ""))
    live = [u.rsplit("/", 1)[-1] for u in failed if u not in shell_lost]
    if live:
        rep.add("note", f"offline: {len(live)} live fetch(es) failed as they "
                        "must (never cached)", ", ".join(live[:4]))
    ctx.close()


# --- the panel's own rows ----------------------------------------------------
# Kept in one function at the end of the file so the panel's checks and the
# call page's never have to be untangled from each other.


def check_panel(browser, rep: Report, base: str) -> None:
    """The operator's page, driven rather than read.

    paintSecrets relocates the three static station buttons — Test access,
    Test station + tools, Reload from station — out of their markup row into
    the station keyblock's bar, and every paint begins by wiping that host.
    The SECOND paint was looking the three up by id AFTER its own
    `innerHTML = ''` had removed them from the document, getting null for all
    three and appending nothing: they disappeared until a page reload. Every
    Save keys, every Clear and Reset repaints secrets, so saving the station
    credentials was exactly when 'Test access' went away. Source cannot see
    this; two paints in a real DOM can.
    """
    page = browser.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{base}/settings", wait_until="load")
    # The panel paints secrets from /settings, which it awaits. `attached`,
    # not the default `visible`: every section is a closed <details> until
    # somebody opens it, and this row's subject is what is IN the DOM.
    try:
        page.wait_for_selector("#keys_station .testrow button",
                               state="attached", timeout=20000)
    except Exception:
        # Say WHY rather than only that it did not appear: a gate standing, a
        # load still running and an exception are three different faults.
        state = page.evaluate(
            "() => ({ msg: (document.getElementById('saveMsg') || {}).textContent,"
            " panel: document.getElementById('panel').className,"
            " gate: !document.getElementById('loginGate').hidden })")
        rep.add("FAIL", "panel: station keyblock painted",
                f"no button in #keys_station — {state}"
                + (f"; first error: {errors[0][:120]}" if errors else ""))
        page.close()
        return

    BTNS = ("testAdminBtn", "testStationBtn", "reloadStationBtn")
    # Inside #keys_station's own bar, not merely present somewhere: the fault
    # left them in the document as detached nodes on the first paint too.
    where = ("(ids) => ids.map(id => { const b = document.getElementById(id);"
             " return b && !b.hidden && !!b.closest('#keys_station') ? 1 : 0; })")
    before = page.evaluate(where, list(BTNS))
    if all(before):
        rep.add("ok", "panel: the three station buttons sit in the key block")
    else:
        rep.add("FAIL", "panel: station buttons after the first paint",
                ", ".join(n for n, ok in zip(BTNS, before) if not ok))

    # Force a second paintSecrets the way the operator does: type a station
    # credential and leave the box, which saves it. The stub has no
    # /settings/secrets route, so the POST fails — and postSecrets repaints on
    # every branch, which is the paint this row is here for.
    page.evaluate(
        "() => { const el = document.getElementById('sec_subwave_admin_user');"
        " if (el) { el.value = 'widget-check';"
        " el.dispatchEvent(new Event('change')); } }")
    page.wait_for_timeout(600)
    after = page.evaluate(where, list(BTNS))
    if all(after):
        rep.add("ok", "panel: they survive a second paintSecrets "
                      "(the key-save repaint)")
    else:
        rep.add("FAIL", "panel: station buttons after a repaint",
                "gone until a reload: "
                + ", ".join(n for n, ok in zip(BTNS, after) if not ok))

    if errors:
        rep.add("FAIL", "panel: no JS exception while repainting", errors[0][:160])
    else:
        rep.add("ok", "panel: no JS exception while repainting")
    page.close()
# --- what only a browser can answer ------------------------------------------
# Four faults the source checks in the Python suite are structurally unable to
# see: a rule's specificity, a node rebuilt under a reader, a listener that
# never fires, and a line the next poll wipes. Each is measured here.

_HIDE_PROBE = """(id) => {
  const el = document.getElementById(id);
  if (!el) return null;
  const was = el.hidden;
  el.hidden = false;
  void el.offsetHeight;
  const shown = getComputedStyle(el).display;
  el.hidden = true;
  void el.offsetHeight;
  // Read into plain values BEFORE the hidden state goes back: a
  // CSSStyleDeclaration from getComputedStyle is LIVE, so restoring first
  // and reading after reports the state the element ended in rather than
  // the one under test.
  const display = getComputedStyle(el).display;
  const r = el.getBoundingClientRect();
  const w = r.width, h = r.height;
  el.hidden = was;
  return { shown: shown, display: display, w: w, h: h };
}"""

# A real horizontal drag, as DOM touch events — the card's pager listens with
# plain addEventListener, so synthetic events reach it exactly as a finger
# would. Playwright's touchscreen can only tap.
_DRAG = """(sel) => {
  const el = document.querySelector(sel);
  if (!el) return 'no ' + sel;
  const r = el.getBoundingClientRect();
  if (r.width < 40 || r.height < 10) return sel + ' is not on screen';
  const y = r.top + Math.min(40, r.height / 2);
  const fire = (type, x) => {
    const none = type === 'touchend';
    let t = null, ev = null;
    try {
      t = new Touch({ identifier: 1, target: el, clientX: x, clientY: y });
      ev = new TouchEvent(type, {
        bubbles: true, cancelable: true,
        touches: none ? [] : [t], targetTouches: none ? [] : [t],
        changedTouches: [t] });
    } catch (e) {
      // WebKit will not let a script build a Touch. The pager reads the lists off the
      // event and nothing else, so a plain event carrying them reaches it the same way.
      t = { identifier: 1, target: el, clientX: x, clientY: y, pageX: x, pageY: y };
      ev = new Event(type, { bubbles: true, cancelable: true });
      Object.defineProperty(ev, 'touches', { value: none ? [] : [t] });
      Object.defineProperty(ev, 'targetTouches', { value: none ? [] : [t] });
      Object.defineProperty(ev, 'changedTouches', { value: [t] });
    }
    el.dispatchEvent(ev);
  };
  const x0 = r.left + 30;
  fire('touchstart', x0);
  for (let i = 1; i <= 6; i += 1) fire('touchmove', x0 + i * 25);
  fire('touchend', x0 + 150);
  return '';
}"""

_FACE = """() => { const vis = (id) => { const el = document.getElementById(id);
  return !!el && !el.hidden && el.getBoundingClientRect().height > 0; };
  return vis('guideView') ? 'guide' : vis('playerView') ? 'player' : 'phone'; }"""


def check_update_flag(browser, rep: Report, base: str) -> None:
    """The two version notices, driven: "a newer release is out" and "the two
    containers disagree".

    They are the only way an operator learns the box is behind or half
    upgraded, both compare version strings in the browser, and until
    2026-12-16 nothing ran either: no test, no stub route, no row here. The
    stub's /health says "dev", which paints the version and skips every
    branch below it. So the three answers are staged per load: GitHub's
    release list (never the real one: a CI run must not depend on, or spend,
    an anonymous rate limit), this server's /health, and /calls.

    What each row is for:

      * 1.0.10 is newer than 1.0.9. A string compare says the opposite, and
        the list is handed over in GitHub's own order with the older patch
        first, so "newest by position" fails the same row;
      * a box already on the newest shows no flag;
      * GitHub being unreachable costs the flag and nothing else;
      * a call answered since this server started, by a worker on another
        version, raises the skew row; the same call from BEFORE the start
        does not (a transcript from before an upgrade is not a disagreement).
    """
    releases = [{"tag_name": f"v{v}",
                 "html_url": f"https://github.com/example/talk-wave/releases/tag/v{v}"}
                for v in ("1.0.9", "1.0.10", "0.99.60")]
    now = time.time()
    since = now - 3600
    seed = browser.new_context()
    try:
        fixture = (seed.request.get(f"{base}/calls").json().get("calls") or [{}])[0]
    finally:
        seed.close()

    def call_at(when: float, version: str) -> dict:
        iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(when))
        return {**fixture, "startedAt": iso, "appVersion": version, "problems": []}

    def load(version: str, github_status: int = 200, calls=None) -> dict:
        ctx = browser.new_context(viewport={"width": 1100, "height": 900})
        ctx.route("https://api.github.com/**", lambda r: r.fulfill(
            status=github_status, content_type="application/json",
            body=json.dumps(releases if github_status == 200 else {})))
        ctx.route(re.compile(r"/health$"), lambda r: r.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"ok": True, "version": version, "since": since})))
        if calls is not None:
            ctx.route(re.compile(r"/calls(\?.*)?$"), lambda r: r.fulfill(
                status=200, content_type="application/json",
                body=json.dumps({"calls": calls})))
        page = ctx.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        try:
            page.goto(f"{base}/settings", wait_until="load")
            _wait_for(page, "!!document.querySelector('#versionLine a')")
            # The flag arrives a fetch after the version does, and the skew
            # row a /calls read after that; neither has an event to wait on.
            page.wait_for_timeout(900)
            got = page.evaluate(
                "() => ({"
                " line: (document.getElementById('versionLine') || {}).textContent || '',"
                " flag: (document.querySelector('#versionLine .vnew') || {}).textContent || '',"
                " needs: (document.getElementById('needsList') || {}).textContent || '' })")
        finally:
            ctx.close()
        got["errors"] = errors
        return got

    def row(ok: bool, name: str, detail: str) -> None:
        rep.add("ok" if ok else "FAIL", name, "" if ok else detail)

    behind = load("1.0.9")
    row(behind["flag"] == "v1.0.10 available" and "Version 1.0.10 is out" in behind["needs"],
        "update flag: a box on 1.0.9 is told 1.0.10 is out",
        f"flag {behind['flag']!r}, needs {behind['needs'][:120]!r}")

    current = load("1.0.10")
    row("Talk Wave v1.0.10" in current["line"] and not current["flag"]
        and "is out" not in current["needs"],
        "update flag: a box on the newest release shows no flag",
        f"line {current['line']!r}, flag {current['flag']!r}")

    dark = load("1.0.9", github_status=503)
    row("Talk Wave v1.0.9" in dark["line"] and not dark["flag"] and not dark["errors"],
        "update flag: GitHub unreachable costs the flag and nothing else",
        f"line {dark['line']!r}, flag {dark['flag']!r}, errors {dark['errors'][:1]}")

    skewed = load("1.0.10", calls=[call_at(now - 60, "1.0.9")])
    row("The two containers disagree" in skewed["needs"] and not skewed["errors"],
        "skew check: a call since boot answered by another version is reported",
        f"needs {skewed['needs'][:160]!r}, errors {skewed['errors'][:1]}")

    stale = load("1.0.10", calls=[call_at(since - 3600, "1.0.9")])
    row("The two containers disagree" not in stale["needs"],
        "skew check: a call from before this server started is not a disagreement",
        f"needs {stale['needs'][:160]!r}")

    agreed = load("1.0.10", calls=[call_at(now - 60, "1.0.10")])
    row("The two containers disagree" not in agreed["needs"],
        "skew check: two halves on one version raise nothing",
        f"needs {agreed['needs'][:160]!r}")


def check_stale_page(browser, rep: Report, base: str) -> None:
    """A page left open across an upgrade reloads itself, once, when idle.

    The service worker fetches a fresh card on a NAVIGATION, and an installed
    app that Android keeps alive is resumed, not navigated: it ran the old
    call.js against the new server until it was swiped away. /live carries
    the build and call.js compares it (reloadIfStale). The stub's /live has
    no version, so the build is staged per answer here, and the poll is
    poked through the same visibilitychange hook a phone unlock fires.
    """
    # ENGINE_GAPS: under WebKit a controlled page's fetches skip the route below.
    ctx = browser.new_context(
        viewport={"width": 420, "height": 800},
        **({"service_workers": "block"} if browser.name == "webkit" else {}))
    build = {"v": "1.0.0"}

    def live(route) -> None:
        resp = route.fetch()
        body = resp.json()
        body["version"] = build["v"]
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(body))

    ctx.route(re.compile(r"/live$"), live)
    page = ctx.new_page()
    loads: list[int] = []
    page.on("load", lambda _p: loads.append(1))
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    poke = "() => document.dispatchEvent(new Event('visibilitychange'))"
    try:
        page.goto(f"{base}/index.html", wait_until="load")
        page.wait_for_timeout(800)
        page.evaluate(poke)
        page.wait_for_timeout(800)
        same = len(loads)

        build["v"] = "1.0.1"
        page.evaluate(poke)
        page.wait_for_timeout(1500)
        moved = len(loads)

        # Now ON the new build: asking again changes nothing.
        page.evaluate(poke)
        page.wait_for_timeout(800)
        settled = len(loads)

        # Typing is something to lose. A newer build still waits for it.
        build["v"] = "1.0.2"
        page.evaluate("() => { const i = document.createElement('input');"
                      " document.body.appendChild(i); i.focus(); }")
        page.evaluate(poke)
        page.wait_for_timeout(1000)
        held = len(loads)
    finally:
        ctx.close()

    def row(ok: bool, name: str, detail: str) -> None:
        rep.add("ok" if ok else "FAIL", name, "" if ok else detail)

    row(same == 1, "stale page: the same build never reloads", f"{same} loads")
    row(moved == 2 and not errors, "stale page: a newer build reloads an idle card once",
        f"{moved} loads, errors {errors[:1]}")
    row(settled == 2, "stale page: once on the new build it stays put", f"{settled} loads")
    row(held == 2, "stale page: it waits while somebody is typing", f"{held} loads")


def check_save_while_signed_out(browser, rep: Report, base: str) -> None:
    """A Save refused with 401 opens the sign-in gate and keeps the edits.

    It printed "password required" and stopped: no gate, so the only way to
    sign in was a reload, which discarded everything unsaved. The stub has no
    auth, so the 401 is staged on the POST alone; signing in then reads
    /settings from the stub as normal.
    """
    ctx = browser.new_context(viewport={"width": 1100, "height": 900})

    def settings(route) -> None:
        if route.request.method == "POST":
            route.fulfill(status=401, content_type="application/json",
                          body=json.dumps({"error": "password required"}))
        else:
            route.continue_()

    ctx.route(re.compile(r"/settings$"), settings)
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    state = ("() => ({ gate: !document.getElementById('loginGate').hidden,"
             " value: document.getElementById('greeting').value,"
             " msg: document.getElementById('saveMsg').textContent })")
    try:
        page.goto(f"{base}/settings", wait_until="load")
        page.wait_for_selector("#keys_station .testrow button", state="attached",
                               timeout=20000)
        # TYPED, not assigned: the panel only believes trusted input events
        # about which boxes hold the operator's intent, and that is the list
        # the repaint after sign-in protects. The field's section is closed
        # and on a page that is not showing (`offpage`), so both are undone
        # by hand first.
        page.evaluate(
            "() => { let el = document.getElementById('greeting');"
            " while (el && el !== document.body) {"
            "   if (el.tagName === 'DETAILS') el.open = true;"
            "   el.classList.remove('offpage');"
            "   el = el.parentElement; } }")
        page.fill("#greeting", "widget-check greeting")
        page.evaluate("() => document.getElementById('saveBtn').click()")
        page.wait_for_timeout(900)
        refused = page.evaluate(state)
        page.evaluate(
            "() => { document.getElementById('loginPw').value = 'widget-check';"
            " document.getElementById('loginBtn').click(); }")
        page.wait_for_timeout(1500)
        back = page.evaluate(state)
        # What the browser is left holding after a sign-in: a session, and nowhere the
        # password that was typed (it used to be stored whole, under callinAdminKey).
        kept = page.evaluate(
            "() => ({ session: localStorage.getItem('callinAdminSession') || '',"
            " everything: JSON.stringify(Object.assign({}, localStorage, sessionStorage)) })")
    finally:
        ctx.close()

    def row(ok: bool, name: str, detail: str) -> None:
        rep.add("ok" if ok else "FAIL", name, "" if ok else detail)

    row(refused["gate"] and "Not saved" in refused["msg"],
        "panel: a Save refused with 401 opens the sign-in gate", str(refused))
    row(not back["gate"] and back["value"] == "widget-check greeting" and not errors,
        "panel: signing back in keeps the unsaved edit",
        f"{back}, errors {errors[:1]}")
    row(kept["session"].startswith("tws1.") and "widget-check\"" not in kept["everything"]
        and "callinAdminKey" not in kept["everything"],
        "panel: after sign-in the browser holds a session, not the password",
        kept["everything"][:200])


def check_hidden_controls(browser, rep: Report, base: str) -> None:
    """A control the SERVER withheld must not paint.

    Trap 1 in the card's design system: the script hides these with
    `el.hidden = true`, `[hidden] { display: none }` is (0,1,0), and any
    rule of ours naming a class and setting a display outranks it. Both of
    these had a `[hidden]` twin — and both twins were out-specified by a
    later, heavier rule. Measured 2026-09-17: the dock's three painted
    36x36 bordered pressable squares and #npHeart 44x44, for callers whose
    press earns a 401 from /player/*.

    TestHiddenActuallyHides reads the sheets and compares specificity itself
    now, so it is no longer blind to this shape — it found two more the same
    afternoon. What it still cannot do is measure: it does not know which
    ancestors a node actually has, what :has() resolves to, or which media
    query the viewport is in. So these are the witnesses, at the viewport
    each rule needs, and #faceBar is here because its fault only exists on a
    landscape phone under 560px tall.
    """

    def probe(page, el_id: str) -> None:
        got = page.evaluate(_HIDE_PROBE, el_id)
        if got is None:
            rep.add("FAIL", f"hidden: #{el_id} exists", "not in the DOM")
        elif got["shown"] == "none":
            # Otherwise the assertion below passes for the wrong reason —
            # a control nothing could have painted anyway.
            rep.add("FAIL", f"hidden: #{el_id} is measurable here",
                    "it does not paint even when shown, so this surface "
                    "cannot answer the question")
        elif got["display"] == "none" and got["w"] == 0 and got["h"] == 0:
            rep.add("ok", f"hidden: #{el_id} really goes away "
                          f"(shown {got['shown']}, hidden none, 0x0)")
        else:
            rep.add("FAIL", f"hidden: #{el_id} still paints when hidden",
                    f"display {got['display']!r}, {got['w']:.0f}x"
                    f"{got['h']:.0f} — a rule of ours beats [hidden]")

    ctx = browser.new_context(viewport={"width": 1100, "height": 800},
                              reduced_motion="reduce")
    page = ctx.new_page()
    page.goto(f"{base}/{_CARD}", wait_until="networkidle")
    page.wait_for_timeout(400)
    # The station row's heart is on the phone, which is the opening face.
    probe(page, "npHeart")
    # The dock's three live on the player, so open it or the measurement is
    # about an ancestor rather than about the rule under test. #plPastBody
    # is here to keep an answer on file: the source scan flagged it on
    # 2026-09-17 and the browser said it hides correctly, which is the
    # over-match that scan accepts rather than a fault. Worth measuring
    # from now on, because the rule that would beat it does exist.
    page.click("#facePlayer")
    page.wait_for_timeout(350)
    for el_id in ("plHeartBtn", "plSkipBtn", "plOpBtn", "plPastBody"):
        probe(page, el_id)
    ctx.close()

    # The other one, and the reason this function opens a second context: the
    # face bar's landscape rail is inside @media (orientation: landscape) and
    # (max-height: 560px), so at 1100x800 there is nothing to catch.
    ctx = browser.new_context(viewport={"width": 844, "height": 390},
                              reduced_motion="reduce")
    page = ctx.new_page()
    page.goto(f"{base}/", wait_until="networkidle")
    page.wait_for_timeout(400)
    probe(page, "faceBar")
    ctx.close()


def check_refused_controls(browser, rep: Report, base: str) -> None:
    """A caller the permissions refuse is not offered the heart or the request box.

    The presses obeyed allow_favorite and allow_requests from the 2026-12-16 security review,
    but both still painted for a caller below that tier, so every press was a refusal. The
    stub answers as admin, so the server's no is played in here, and so is its yes: the row
    must come back for a caller who may request, or hiding it would pass by hiding it always.
    """
    import json as _json

    def seen(abilities: dict, like: dict) -> dict:
        # sw.js fetches on the page's behalf, and a service worker's requests never reach
        # page.route: with it running, the stub's admin answer won and this row measured
        # nothing (found the first time it ran).
        ctx = browser.new_context(viewport={"width": 1100, "height": 800},
                                  reduced_motion="reduce", service_workers="block")
        page = ctx.new_page()
        page.route("**/player/abilities", lambda r: r.fulfill(
            status=200, content_type="application/json", body=_json.dumps(abilities)))
        page.route("**/player/like", lambda r: r.fulfill(
            status=200, content_type="application/json", body=_json.dumps(like))
            if r.request.method == "GET" else r.continue_())
        try:
            page.goto(f"{base}/{_CARD}", wait_until="networkidle")
            page.wait_for_timeout(400)
            page.click("#facePlayer")
            page.wait_for_timeout(600)
            return page.evaluate("""() => {
                const box = (el) => el ? el.getBoundingClientRect().height > 0 : null;
                return { req: box(document.querySelector('.plreq')),
                         heart: box(document.getElementById('plHeartBtn')) };
            }""")
        finally:
            ctx.close()

    no = seen({"tier": "open", "like": False, "request": False, "command": False},
              {"enabled": False})
    yes = seen({"tier": "admin", "like": True, "request": True, "command": False},
               {"enabled": True, "liked": False, "count": 0})
    rep.add("ok" if no == {"req": False, "heart": False} else "FAIL",
            "player: a refused caller sees no heart and no request box", str(no))
    rep.add("ok" if yes["req"] and yes["heart"] else "FAIL",
            "player: a caller who may like and request sees both", str(yes))


def check_backfill(browser, rep: Report, base: str) -> None:
    """Fixes that shipped with no row, found by the 2026-12-16 sweep of the fix history.

    Each row names the commit it holds. /live is played through page.route so one poll can
    lie, and a poll is asked for by the page's own visibilitychange hook rather than waiting
    out the 20s timer. Service workers are blocked: sw.js fetches past page.route.
    """
    import json as _json
    import time as _time

    live = {"patch": None}

    def serve_live(route):
        resp = route.fetch()
        body = resp.json()
        if live["patch"]:
            body.update(live["patch"])
        route.fulfill(response=resp, body=_json.dumps(body))

    ctx = browser.new_context(viewport={"width": 390, "height": 844},
                              reduced_motion="reduce", service_workers="block")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    likes: list[str] = []
    page.on("request", lambda r: likes.append(r.post_data or "")
            if r.method == "POST" and r.url.split("?")[0].endswith("/player/like") else None)
    page.route(re.compile(r"/live(\?.*)?$"), serve_live)

    def poll(patch=None) -> None:
        live["patch"] = patch
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_timeout(700)

    def row(name: str, ok: bool, why: str = "") -> None:
        if errors:
            ok, why = False, "JS exception: " + errors.pop(0)[:120]
        rep.add("ok" if ok else "FAIL", f"backfill: {name}", "" if ok else why)

    try:
        page.goto(f"{base}/", wait_until="networkidle")
        page.wait_for_timeout(500)
        track = lambda: page.evaluate("document.getElementById('npTrack').textContent")  # noqa: E731

        # 0c4b84d: one poll with no record, inside a minute of a good one, keeps the record.
        before = track()
        poll({"track": "", "nowPlaying": {}})
        held = track()
        poll(None)
        row("one empty poll does not blank the card's record (0c4b84d)",
            bool(before) and held == before, f"before {before!r}, after the empty poll {held!r}")

        # a3805d7: the player holds its record through the same flap.
        page.click("#facePlayer")
        page.wait_for_timeout(500)
        title = lambda: page.evaluate("document.getElementById('plTrack').textContent")  # noqa: E731
        before = title()
        poll({"nowPlaying": {}})
        held = title()
        poll(None)
        page.click("#facePhone")
        page.wait_for_timeout(300)
        row("the player keeps its record through an empty poll (a3805d7)",
            bool(before) and held == before, f"before {before!r}, after {held!r}")

        # 297947d: the card's heart says WHICH record it means.
        page.click(".nplike")
        page.wait_for_timeout(600)
        sent = likes[-1] if likes else ""
        try:
            song = _json.loads(sent).get("songId")
        except ValueError:
            song = None
        row("the card's heart names the record it likes (297947d)", bool(song), f"body {sent!r}")

        # 2291000: the theme button shows the theme you are ON, not the next stop.
        names = {"light": "light", "dark": "dark", "station": "the station's colours", "": None}
        wrong = []
        for _ in range(4):
            page.click("#themeBtn")
            page.wait_for_timeout(150)
            cur = page.evaluate("localStorage.getItem('callinTheme') || ''")
            tip = page.evaluate("document.getElementById('themeBtn').title")
            want = names.get(cur)
            if want and not tip.startswith(f"Theme: {want} "):
                wrong.append(f"{cur!r}: {tip!r}")
        row("the theme button names the theme it is on (2291000)", not wrong, "; ".join(wrong))

        # e5490df: an unreachable cover stays on the fallback poll after poll.
        art = {"nowPlaying": {"title": "I Want You", "artist": "The Cadets",
                              "art": "/cover/definitely-missing.jpg"}}
        poll(art)
        poll(art)
        page.wait_for_timeout(500)
        hidden = page.evaluate("document.getElementById('npArt').hidden")
        poll(None)
        row("a cover that will not load stays hidden across polls (e5490df)", hidden)

        # 0c4b84d: past the record's length the rail clock, bar and total all stand down.
        poll({"trackStartedAt": int(_time.time()) - 215 - 60, "trackSeconds": 215})
        page.wait_for_timeout(1300)
        rail = page.evaluate("""() => ({ clock: document.getElementById('npElapsed').textContent,
            total: (document.getElementById('npTotal') || {hidden: true}).hidden })""")
        poll(None)
        row("a record past its end leaves no frozen clock (0c4b84d)",
            rail["clock"] == "" and rail["total"], str(rail))

        # 676e40a: a call that never connects leaves no on-air badge behind.
        if page.evaluate(_CAN_CALL):
            page.click("#routeOn")
            page.wait_for_timeout(200)
            page.click("#callBtn")
            failed = _wait_for(page, "() => /could not connect/i.test("
                                     "document.getElementById('statusText').textContent)")
            page.wait_for_timeout(300)
            badge = page.evaluate("document.getElementById('onAirBadge').hidden")
            page.click("#routeOff")
            row("a failed on-air call leaves no badge behind (676e40a)", failed and badge,
                f"failed={failed} badgeHidden={badge}")
        else:
            rep.add("skip", "backfill: a failed on-air call leaves no badge behind (676e40a)",
                    _NO_CALL)
    finally:
        ctx.close()


def check_guide_gestures(browser, rep: Report, base: str) -> None:
    """The guide's two reader-owned states, on a phone.

    A portrait the reader opened used to be a class on a node paintGuide
    rebuilds from scratch on every /live poll and every player event, so it
    collapsed within twenty seconds; leaving the face and coming back is the
    same rebuild, and is what this drives. And the pager exempted only
    `.gdtoday` — a strip the sheet hides on every surface — so dragging the
    week grid sideways paged to the player instead of scrolling the hours.
    """
    ctx = browser.new_context(viewport={"width": 390, "height": 844},
                              reduced_motion="reduce", has_touch=True)
    page = ctx.new_page()
    page.goto(f"{base}/", wait_until="networkidle")
    page.wait_for_timeout(400)
    page.click("#faceGuide")
    page.wait_for_timeout(700)

    face = page.query_selector(".gdzoom")
    if face is None:
        rep.add("FAIL", "guide: a portrait to open",
                "no .gdzoom in the guide — the stub's personas did not paint")
    else:
        face.click()
        page.wait_for_timeout(200)
        opened = page.evaluate("() => document.querySelectorAll('.gdzoom.big').length")
        page.click("#facePhone")
        page.wait_for_timeout(400)
        page.click("#faceGuide")          # openGuide -> loadGuide -> paintGuide
        page.wait_for_timeout(700)
        kept = page.evaluate("() => document.querySelectorAll('.gdzoom.big').length")
        if opened and kept:
            rep.add("ok", "guide: an opened portrait survives the repaint "
                          "that rebuilds every figure node")
        else:
            rep.add("FAIL", "guide: the portrait survives a repaint",
                    f"{opened} open before the rebuild, {kept} after")

    week = page.query_selector("#guideViewWeek")
    if week is None or not page.evaluate(
            "() => { const b = document.getElementById('guideViewWeek');"
            " return !!b && b.getBoundingClientRect().width > 0; }"):
        rep.add("FAIL", "guide: the week view is reachable",
                "#guideViewWeek is not on this surface, so the grid's own "
                "drag cannot be driven")
        ctx.close()
        return
    week.click()
    page.wait_for_timeout(500)
    why = page.evaluate(_DRAG, ".gdgrid")
    if why:
        rep.add("FAIL", "guide: the week grid is draggable", why)
    else:
        page.wait_for_timeout(500)
        if page.evaluate(_FACE) == "guide":
            rep.add("ok", "guide: dragging the week grid sideways scrolls "
                          "the hours instead of paging to the player")
        else:
            rep.add("FAIL", "guide: the grid owns its own sideways drag",
                    "a drag across .gdgrid turned the page — the pager's "
                    "exemption does not name the real scroller")
    ctx.close()


def check_idle_line(browser, rep: Report, base: str) -> None:
    """The line under the card on a voicemail-only line.

    `message_only` is a real setting with a schema entry, a panel field, a
    /live slot and a preview in the panel — and nothing on the card had ever
    read it, so the operator's own wording for the state landed nowhere. The
    stub's line is voicemail-only by default, which is the state.

    It also stands in for the other half of that branch: the idle repaint's
    setStatus('') is now conditional, because it was wiping 'Call ended',
    'No answer' and the studio's receipt within one /live round trip. A call
    is the one thing this stub cannot give, so the HOLD itself is pinned in
    the Python suite; what is driven here is that the branch still paints.
    """
    ctx = browser.new_context(viewport={"width": 1100, "height": 800},
                              reduced_motion="reduce")
    page = ctx.new_page()
    page.goto(f"{base}/{_CARD}", wait_until="networkidle")
    # The stub's own store answers /live, which is how its closed-line states
    # are driven in a browser at all. Ask for the machine-only line, put the
    # operator's setting back afterwards.
    was = page.evaluate(
        "async () => { const r = await fetch('/live');"
        " return (await r.json()).voicemailWhen || 'closed'; }")
    page.evaluate(
        "async () => { await fetch('/settings', { method: 'POST',"
        " headers: { 'Content-Type': 'application/json' },"
        " body: JSON.stringify({ voicemail_when: 'always' }) }); }")
    page.reload(wait_until="networkidle")
    page.wait_for_timeout(700)
    got = page.evaluate(
        "() => { const s = document.getElementById('statusText'),"
        " c = document.getElementById('callBtn');"
        " return { line: (s && s.textContent || '').trim(),"
        "          callHidden: !!(c && c.hidden) }; }")
    if got["line"] == "Message only" and got["callHidden"]:
        rep.add("ok", "idle: a voicemail-only line says so under the card, "
                      "and the live door is not offered")
    else:
        rep.add("FAIL", "idle: the voicemail-only line explains itself",
                f"status line {got['line']!r}, Call button hidden "
                f"{got['callHidden']} — the line was set voicemail-only "
                "(voicemailWhen: always), so the card should read the "
                "operator's message_only wording and drop the live door")
    page.evaluate(
        "async (v) => { await fetch('/settings', { method: 'POST',"
        " headers: { 'Content-Type': 'application/json' },"
        " body: JSON.stringify({ voicemail_when: v }) }); }", was)
    ctx.close()


def check_wide(browser, rep: Report, base: str) -> None:
    """A desktop window gets the full-screen player, and gives the card back.

    The wide screen builds nothing of its own for the call: it MOVES the card's
    live nodes (the rig, the line, the dock, the art) into its slots and puts
    them back when the window narrows, so every painter and permission gate the
    card has keeps working. The two ways that goes wrong are both silent: a
    node left behind in the wrong parent after a resize, and a view that never
    opens. Both are driven here, along with the guide and a DJ's page.
    """
    ctx = browser.new_context(viewport={"width": 1440, "height": 900},
                              reduced_motion="reduce")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{base}/", wait_until="networkidle")
    page.wait_for_timeout(600)
    where = ("() => { const w = document.getElementById('wideView'),"
             " p = id => { const e = document.getElementById(id);"
             " return e && e.parentElement ? e.parentElement.id"
             " || e.parentElement.className : null; };"
             " return { on: !!(w && !w.hidden), rig: p('rig'),"
             " line: p('lineBox'), scroll: document.documentElement.scrollHeight"
             " - document.documentElement.clientHeight,"
             " guide: !document.getElementById('wdGuide').hidden,"
             " dj: !document.getElementById('wdDjPage').hidden,"
             " djName: (document.querySelector('#wdDjCard h1, #wdDjCard .wdname')"
             " || {}).textContent || '' }; }")
    got = page.evaluate(where)
    if got["on"] and got["rig"] == "wdCall" and got["line"] == "wdMic" \
            and got["scroll"] <= 0:
        rep.add("ok", "wide: a 1440x900 window is the full-screen player, "
                      "with the call controls in its right column")
    else:
        rep.add("FAIL", "wide: a desktop window opens the full-screen player",
                f"{got} — expected #wideView shown, #rig in #wdCall, #lineBox "
                "in #wdMic and a page that does not scroll")
    # The three the first build shipped wrong: the clock ran over an empty bar
    # (its width hung on a node left behind in the card), the idle stage was
    # drawn under the DJ's words, and what is up next was nowhere.
    seen = page.evaluate(
        "() => { const f = document.querySelector('#plProg .plfill'),"
        " s = document.getElementById('plProg');"
        " s.style.setProperty('--pl-progress', '50%');"
        " document.getElementById('wdTabMic').click();"
        " const idle = document.getElementById('idleBoard').offsetHeight;"
        " document.getElementById('wdTabNext').click();"
        " const next = document.querySelectorAll('#wdNext .plrow').length;"
        " document.getElementById('wdTabFeed').click();"
        " return { fill: f.getBoundingClientRect().width, idle, next }; }")
    if seen["fill"] <= 0:
        rep.add("FAIL", "wide: the progress bar fills",
                f"{seen['fill']}px wide with --pl-progress at 50%")
    if seen["next"] and not seen["idle"]:
        rep.add("ok", f"wide: Up next lists {seen['next']}, and the mic tab "
                      "shows no idle stage")
    else:
        rep.add("FAIL", "wide: Up next is listed and the mic tab is the mic's",
                f"{seen} - expected rows in #wdNext and #idleBoard hidden")
    page.click("#wdNavGuide")
    page.wait_for_timeout(400)
    got = page.evaluate(where)
    rows = page.locator("#wdGuideRows .wdgline").count()
    if got["guide"] and rows:
        rep.add("ok", f"wide: the guide opens from the nav, {rows} lineup rows")
    else:
        rep.add("FAIL", "wide: the guide opens from the nav",
                f"guide shown {got['guide']}, {rows} lineup rows")
    if rows:
        page.locator("#wdGuideRows .wdgline").first.click()
        page.wait_for_timeout(400)
        got = page.evaluate(where)
        if got["dj"]:
            rep.add("ok", "wide: a lineup row opens its DJ's page")
        else:
            rep.add("FAIL", "wide: a lineup row opens its DJ's page",
                    "#wdDjPage stayed hidden after a row was clicked")
        # Back is how anybody leaves a page. It used to leave the site.
        page.go_back()
        page.wait_for_timeout(300)
        one = page.evaluate(where)
        page.go_back()
        page.wait_for_timeout(300)
        two = page.evaluate(where)
        if one["guide"] and not one["dj"] and two["on"] and not two["guide"]:
            rep.add("ok", "wide: Back goes DJ page, guide, player")
        else:
            rep.add("FAIL", "wide: Back goes DJ page, guide, player",
                    f"after one Back {one}, after two {two}")
        taking = page.locator("#wdGuideRows .gdtake").count()
        if taking:
            rep.add("FAIL", "wide: no takeover button on a lineup row",
                    f"{taking} rows carry one")
    page.set_viewport_size({"width": 1920, "height": 1080})
    page.wait_for_timeout(300)
    big = page.evaluate(
        "() => ({ z: +getComputedStyle(document.getElementById('wideView')).zoom,"
        " over: [document.documentElement.scrollWidth - innerWidth,"
        " document.documentElement.scrollHeight - innerHeight] })")
    if big["z"] > 1 and max(big["over"]) <= 0:
        rep.add("ok", f"wide: a 1920x1080 screen is drawn {big['z']}x, no scroll")
    else:
        rep.add("FAIL", "wide: a big screen scales the console up", f"{big}")
    page.set_viewport_size({"width": 800, "height": 900})
    page.wait_for_timeout(400)
    got = page.evaluate(where)
    if not got["on"] and got["rig"] != "wdCall" and got["line"] == "rig":
        rep.add("ok", "wide: narrowing the window gives the card its nodes back")
    else:
        rep.add("FAIL", "wide: narrowing the window gives the card its nodes back",
                f"{got} — #rig and #lineBox should be back in the card")
    if errors:
        rep.add("FAIL", "wide: no JS exception", errors[0][:160])
    else:
        rep.add("ok", "wide: no JS exception")
    ctx.close()


# --- the wide screen by arrow keys, and the two guides on one week -----------
_REACH = ('button, a[href], input, select, textarea, [role="button"], [role="tab"], '
          '[tabindex="0"]')
# Every control an arrow may land on, numbered, as call.js's wideReachable() defines them.
_TAG = """(sel) => {
  const all = Array.from(document.getElementById('wideView').querySelectorAll(sel)).filter(el => {
    if (el.disabled || el.closest('[hidden]')) return false;
    if (el.tabIndex < 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden';
  });
  all.forEach((el, i) => { el.dataset.walk = String(i); });
  return all.map(el => (el.id || String(el.className) || el.tagName).slice(0, 32));
}"""
_HELD = """() => { const a = document.activeElement;
  if (!a || a === document.body) return { i: -1, name: '', ring: true };
  const cs = getComputedStyle(a);
  // A ring is an outline, or (a guide row, a fader) the border or thumb its own rule lights.
  const ring = a.matches(':focus-visible')
    && (cs.outlineStyle !== 'none' || a.matches('.wdgline, input[type=range]'));
  return { i: a.dataset.walk === undefined ? -2 : +a.dataset.walk,
           name: (a.id || String(a.className) || a.tagName).slice(0, 32), ring,
           tab: a.getAttribute('role') === 'tab' }; }"""
_GRAB = """(i) => { const el = document.querySelector('[data-walk="' + i + '"]');
  if (!el || el.closest('[hidden]') || !el.getBoundingClientRect().width) return 'gone';
  el.focus(); return el.getAttribute('role') === 'tab' ? 'tab' : 'ok'; }"""


def check_wide_arrows(browser, rep: Report, base: str) -> None:
    """The full-screen player can be driven with four arrows and OK.

    The release that brought it said "for computers and TVs", and a remote has nothing
    else: until 2026-12-31 Up and Down did nothing and Left and Right only walked a tab
    strip. Two promises: a walk a listener would make (Call, the lineup, the guide, a
    DJ's page) lands where it should with a ring showing where it is, and on each of
    the three pages EVERY control can be reached from the first one, so a control
    added later cannot be stranded without this failing.
    """
    ctx = browser.new_context(viewport={"width": 1440, "height": 900},
                              reduced_motion="reduce")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def row(ok: bool, name: str, detail: str = "") -> None:
        rep.add("ok" if ok else "FAIL", name, "" if ok else detail)

    def press(key: str) -> dict:
        page.keyboard.press(key)
        return page.evaluate(_HELD)

    page.goto(f"{base}/", wait_until="networkidle")
    page.wait_for_timeout(600)
    ringless: list[str] = []

    def step(key: str) -> dict:
        got = press(key)
        if not got["ring"]:
            ringless.append(got["name"])
        return got

    first = step("ArrowDown")
    row(first["name"] == "callBtn", "arrows: the first press lands on Call",
        f"landed on {first['name']!r}")
    second = step("ArrowDown")
    row(second["name"] == "vmBtn", "arrows: Down from Call is voicemail",
        f"landed on {second['name']!r}")
    seen = []
    for _ in range(8):
        got = step("ArrowDown")
        seen.append(got["name"])
        if got["name"] == "wdGuideBtn":
            break
    row(seen and seen[-1] == "wdGuideBtn" and any(n.startswith("wdlrow") for n in seen),
        "arrows: Down walks the lineup to the guide's door", f"passed {seen}")
    page.keyboard.press("Enter")
    page.wait_for_timeout(400)
    on_guide = page.evaluate("() => location.hash === '#guide'"
                             " && !document.getElementById('wdGuideRows').closest('[hidden]')")
    row(on_guide, "arrows: OK on it opens the guide")
    seen = []
    for _ in range(10):
        got = step("ArrowRight" if seen else "ArrowDown")
        seen.append(got["name"])
        if got["name"].startswith("wdgline"):
            break
    row(bool(seen) and seen[-1].startswith("wdgline"),
        "arrows: the guide's rows can be walked to", f"passed {seen}")
    # A poll rebuilds the rows; the arrows must not be thrown back to the top of the page.
    page.evaluate("() => { document.activeElement.dataset.old = '1';"
                  " document.dispatchEvent(new Event('visibilitychange')); }")
    page.wait_for_timeout(1200)
    kept = page.evaluate("() => { const a = document.activeElement;"
                         " return [a.classList.contains('wdgline'), a.dataset.old === '1']; }")
    row(kept[0], "arrows: a repaint of the guide leaves the focus on its row",
        "the focus was dropped" + ("" if kept[1] else " after the rows were rebuilt"))
    page.keyboard.press("Enter")
    page.wait_for_timeout(400)
    row(page.evaluate("() => location.hash.startsWith('#dj/')"),
        "arrows: OK on a row opens its DJ's page")
    row(not ringless, "arrows: every landing shows where the focus is",
        f"no ring on {sorted(set(ringless))}")

    # Every control, on every page: walk outward from the first landing, four ways from each.
    for where, url in (("player", "/"), ("guide", "/#guide"), ("DJ", "/#dj/fr")):
        page.goto("about:blank")
        page.goto(f"{base}{url}", wait_until="networkidle")
        page.wait_for_timeout(600)
        names = page.evaluate(_TAG, _REACH)
        start = press("ArrowDown")["i"]
        seen_i, todo = {start}, [start]
        while todo:
            i = todo.pop()
            for key in ("ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"):
                kind = page.evaluate(_GRAB, i)
                # Across a tab strip the strip's own handler picks the next tab and swaps
                # the panel under it, which is its job and not what is measured here.
                if kind == "gone" or (kind == "tab" and key in ("ArrowLeft", "ArrowRight")):
                    continue
                j = press(key)["i"]
                if j >= 0 and j not in seen_i:
                    seen_i.add(j)
                    todo.append(j)
        lost = [n for i, n in enumerate(names) if i not in seen_i]
        row(start >= 0 and not lost,
            f"arrows: all {len(names)} controls on the {where} page can be reached",
            f"never reached: {lost}")
    row(not errors, "arrows: no JS exception", (errors or [""])[0][:160])
    ctx.close()


_CARD_SAYS = """() => { const q = (s) => document.querySelector(s);
  const hero = q('#guideHero');
  return { air: hero && !hero.hidden ? hero.dataset.show || '' : '',
           live: (q('#guideList .gdrow.live') || { dataset: {} }).dataset.show || '',
           next: (q('#guideList .gdrow.next') || { dataset: {} }).dataset.show || '' }; }"""
_WIDE_SAYS = """() => { const q = (s) => document.querySelector(s);
  const of = (el) => (el && !el.hidden ? el.dataset.show || '' : '');
  return { air: of(q('#wdGuideAir')), next: of(q('#wdGuideNext')),
           flagged: of(q('#wdGuideRows .wdgline.next')),
           pin: !!q('#wdGuideAir .wdpin') }; }"""
_LINEUP_SAYS = ("() => { const el = document.querySelector('#wdLineupRows .wdlrow.next');"
                " return el ? el.dataset.show || '' : ''; }")


def check_guide_agrees(browser, rep: Report, base: str) -> None:
    """The card's guide and the wide screen's name the same show on air and the same next.

    They draw different things and read one set of facts (guideFacts in call.js). Before
    that they each worked the facts out, and parted: the wide lineup flagged the show
    already on air as Next while the card named the one after (2026-12-21). Each week
    below is one of the ways they parted or could: the schedule as served, a takeover
    that pins a show off its slot, the station's own mix pinned with nothing named on
    air, and a show the station names that the week does not list.
    """
    # Read once, here, and served from memory: asking the stub again from inside the route
    # handler, while the page's own first requests are in flight, was refused a connection.
    from urllib.request import urlopen
    with urlopen(f"{base}/guide", timeout=10) as r:
        week = r.read().decode("utf-8")

    def staged(change):
        def handler(route) -> None:
            body = json.loads(week)
            change(body)
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(body))
        return handler

    def as_served(body) -> None:
        pass

    # Two shows split the day at noon and each is pinned in turn, so whatever the hour is
    # here, one of the two takeovers is a show put on air outside its own slot.
    def takeover(show):
        def change(body) -> None:
            body["onAir"] = {"id": show, "angle": ""}
            body["override"] = {"showId": show}
            body["grid"] = {d: ["piazza"] * 12 + ["overlook"] * 12 for d in body["grid"]}
        return change

    def own_mix(body) -> None:
        body["onAir"] = {}
        body["override"] = {"showId": "", "default": True}

    def unlisted(body) -> None:
        body["onAir"] = {"id": "not-on-the-week", "angle": ""}

    for name, change in (("as served", as_served),
                         ("a takeover by the morning's show", takeover("piazza")),
                         ("a takeover by the evening's show", takeover("overlook")),
                         ("the station's own mix", own_mix),
                         ("an unlisted show", unlisted)):
        said = {}
        errors: list[str] = []
        for surface, size, url in (("card", (1100, 900), f"/{_CARD}"),
                                   ("wide", (1440, 900), "/")):
            # Service workers blocked for the reason ENGINE_GAPS gives: /guide is staged.
            ctx = browser.new_context(viewport={"width": size[0], "height": size[1]},
                                      reduced_motion="reduce", service_workers="block")
            ctx.route(re.compile(r"/guide$"), staged(change))
            page = ctx.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"{base}{url}", wait_until="networkidle")
            page.wait_for_timeout(500)
            if surface == "card":
                page.click("#faceGuide")
                page.wait_for_timeout(500)
                said["card"] = page.evaluate(_CARD_SAYS)
            else:
                said["lineup"] = page.evaluate(_LINEUP_SAYS)
                page.click("#wdNavGuide")
                page.wait_for_timeout(300)
                # The week's list: Day stops at 24 hours, and next can be further off.
                page.click("#wdRangeWeek")
                page.wait_for_timeout(500)
                said["wide"] = page.evaluate(_WIDE_SAYS)
            ctx.close()
        card, wide = said["card"], said["wide"]
        same = (card["air"] == wide["air"] and card["air"] == card["live"]
                and card["next"] == wide["next"] == wide["flagged"] == said["lineup"]
                and card["next"] != "" and card["next"] != card["air"])
        if name == "the station's own mix":
            same = same and card["air"] == "" and wide["pin"]
        if name == "an unlisted show":
            same = same and card["air"] == ""
        if name.startswith("a takeover"):
            same = same and card["air"] in ("piazza", "overlook") and wide["pin"]
        rep.add("ok" if same and not errors else "FAIL",
                f"guide: the card and the wide screen agree, {name}",
                "" if same and not errors else f"{said}, errors {errors[:1]}")


def check_mic_note_rotated(browser, rep: Report, base: str) -> None:
    """The "calls need a secure page" note never pushes Call off a rotated phone.

    Found by the first WebKit pass (2026-12-31): the note shows wherever the browser
    has no microphone to offer, and at its full height on a 390px-tall screen the Call
    and voicemail buttons sat 26px below the bottom edge. No check had ever drawn the
    note on a rotated phone, in any engine.
    """
    for vw, vh in ((844, 390), (720, 360)):
        ctx = browser.new_context(viewport={"width": vw, "height": vh},
                                  reduced_motion="reduce")
        ctx.add_init_script("Object.defineProperty(navigator, 'mediaDevices',"
                            " { configurable: true, value: undefined });")
        page = ctx.new_page()
        page.goto(f"{base}/", wait_until="networkidle")
        page.wait_for_timeout(400)
        got = page.evaluate(
            "() => { const n = document.getElementById('micHelp'),"
            " c = document.getElementById('callBtn').getBoundingClientRect(),"
            " d = document.documentElement;"
            " return { note: !n.hidden && n.getBoundingClientRect().height > 0,"
            " call: Math.round(c.bottom), tall: innerHeight,"
            " scroll: d.scrollHeight - d.clientHeight }; }")
        ok = got["note"] and got["call"] <= got["tall"] and got["scroll"] <= 0
        rep.add("ok" if ok else "FAIL",
                f"mic note@{vw}x{vh}: the note shows and Call stays on screen",
                "" if ok else f"{got}")
        ctx.close()


def run_engine(pw, engine: str, rep: Report, base: str, proc) -> None:
    """Every check, in one engine, against one stub."""
    try:
        browser = _Browser(getattr(pw, engine).launch(), engine)
    except Exception as e:  # noqa: BLE001 - a missing browser build is the usual cause
        rep.add("FAIL", "the browser starts",
                f"{str(e).splitlines()[0][:140]} - `playwright install {engine}`")
        return
    try:
        # The operator's page: both sheets, the panel scripts, and
        # one load-bearing computed style from EACH sheet it loads.
        page = browser.new_page()
        check_page(
            page, rep, "panel", f"{base}/settings",
            sheets={"style.css", "panel.css"},
            scripts={"shared.js", "panel.js", "panel-sounds.js",
                     "panel-viewers.js", "panel-charts.js"},
            styles=[
                (".row label", "flexBasis", "168px"),   # panel.css
                ("body", "fontFamily", ""),             # style.css base
            ])
        page.close()

        # The caller's page, full mode.
        page = browser.new_page()
        check_page(
            page, rep, "call", f"{base}/index.html{_CARD}",
            sheets={"style.css", "skins.css"},
            scripts={"shared.js", "call.js"},
            styles=[
                (".card", "borderRadius", "16px"),      # style.css
                ("#callBtn", "display", "flex"),
                # The whole surface never scrolls — only the sheet's
                # middle may (operator's rule, 2026-09-01). The
                # sheet clips; the panels inside carry the bars.
                (".player", "overflowY", "hidden"),
            ])
        page.close()

        # The embed's view: same page, compact, in an iframe-sized
        # viewport — the mode whose CSS silently died in the
        # incident this tool exists for. The card fills its frame
        # by design, so the re-inflation signal is the card (or the
        # page) growing PAST the frame, not any absolute width.
        page = browser.new_page(viewport={"width": 360,
                                          "height": 640})
        page.goto(f"{base}/index.html?compact=1", wait_until="load")
        page.wait_for_timeout(400)
        compact = page.evaluate(
            "document.body.classList.contains('compact')")
        if compact:
            rep.add("ok", "embed: body.compact set from ?compact=1")
        else:
            rep.add("FAIL", "embed: body.compact",
                    "?compact=1 did not compact the card")
        width = page.evaluate(
            "(() => { const c = document.querySelector('.card');"
            " return c ? c.getBoundingClientRect().width : 0; })()")
        overflow = page.evaluate(
            "document.documentElement.scrollWidth"
            " - document.documentElement.clientWidth")
        if 0 < width <= 360 and overflow <= 0:
            rep.add("ok", f"embed: card {width:.0f}px fits its "
                          "360px frame, no sideways overflow")
        else:
            rep.add("FAIL", "embed: card containment",
                    f"card {width:.0f}px, horizontal overflow "
                    f"{overflow}px in a 360px frame — the "
                    "re-inflated-embed shape")
        page.close()

        check_faces(browser, rep, base)
        check_controls(browser, rep, base)
        check_hidden_controls(browser, rep, base)
        check_refused_controls(browser, rep, base)
        check_backfill(browser, rep, base)
        check_guide_gestures(browser, rep, base)
        check_idle_line(browser, rep, base)
        check_wide(browser, rep, base)
        check_wide_arrows(browser, rep, base)
        check_guide_agrees(browser, rep, base)
        check_mic_note_rotated(browser, rep, base)
        check_panel(browser, rep, base)
        check_panel_controls(browser, rep, base)
        check_update_flag(browser, rep, base)
        check_save_while_signed_out(browser, rep, base)
        check_stale_page(browser, rep, base)
        check_error_paths(browser, rep, base)
        # Last: it takes the server away.
        check_offline(browser, rep, base, proc)
    finally:
        browser.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--base", default="",
                    help="drive an already-running LOCAL stub instead of "
                         "booting one (e.g. http://localhost:8123)")
    ap.add_argument("--browser", default="all", choices=("all",) + ENGINES,
                    help="which engine to drive; the default is each in turn")
    args = ap.parse_args()

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        sys.exit("playwright is not installed in this venv — "
                 "`pip install playwright && playwright install chromium webkit` "
                 "(dev box only; the image never needs it)")

    engines = ENGINES if args.browser == "all" else (args.browser,)
    if args.base and len(engines) > 1:
        # The last check takes the server away, so a stub can serve one pass.
        sys.exit("--base drives one engine: add --browser chromium or --browser webkit")

    rep = Report()
    with sync_playwright() as pw:
        for engine in engines:
            rep.engine = engine
            proc = None
            if args.base:
                base = refuse_remote(args.base)
            else:
                port = free_port()
                proc = boot_stub(port)
                base = f"http://127.0.0.1:{port}"
            print(f"\n{engine}")
            try:
                run_engine(pw, engine, rep, base, proc)
            finally:
                if proc is not None:
                    proc.kill()

    print()
    if rep.failed:
        sys.exit("WIDGET CHECK FAILED — see FAIL rows above")
    skipped = sum(1 for v, _, _ in rep.rows if v == "skip")
    print("widget check: all checks passed "
          f"({sum(1 for v, _, _ in rep.rows if v == 'ok')} ok"
          + (f", {skipped} skipped for a reason given above" if skipped else "") + ")")


if __name__ == "__main__":
    main()
