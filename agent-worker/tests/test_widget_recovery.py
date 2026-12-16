"""The card and the panel getting themselves out of a state nobody was told about.

A page left open across an upgrade, a stream that ended without an error, a save refused
because the browser was signed out. Each is DRIVEN in tools/widget_check.py; what is here
is the half a browser cannot see (the server's side) and the wiring a rename would break
without a row going red, since the widget check is not part of the commit gate.
"""

from __future__ import annotations

import re
import unittest

from tests.support import AGENT_WORKER, REPO

WIDGET = REPO / "web-widget"


def _js(name: str) -> str:
    return (WIDGET / name).read_text(encoding="utf-8")


def _function(src: str, head: str) -> str:
    """One function's text, from its header to the next one at the same indent."""
    start = src.index(head)
    nxt = re.search(r"\n  (?:async )?function ", src[start + len(head):])
    return src[start:start + len(head) + (nxt.start() if nxt else len(src))]


class TestAnOpenPageLearnsTheServerMovedOn(unittest.TestCase):
    """An installed app that Android keeps alive is resumed, not navigated, so the service
    worker's fresh-on-navigation never ran: last week's call.js against this week's server
    until somebody swiped it away."""

    def test_live_carries_the_build(self):
        src = (AGENT_WORKER / "api" / "live.py").read_text(encoding="utf-8")
        self.assertIn('"version": APP_VERSION,', src)

    def test_every_good_poll_asks_the_question(self):
        poll = _function(_js("call.js"), "  async function refreshLive() {")
        self.assertIn("reloadIfStale(d.version);", poll)

    def test_it_never_reloads_over_something_that_would_be_lost(self):
        fn = _function(_js("call.js"), "  function reloadIfStale(version) {")
        guard = fn[:fn.index("location.reload()")]
        for held in ("room", "chatWs", "playerEl", "vmDraft", "vmRec", "typing"):
            self.assertRegex(guard, rf"\b{held}\b", f"a reload would drop {held}")
        # The panel's preview frame is a real card in the operator's tab.
        self.assertIn("previewMode", guard)

    def test_one_reload_per_build_per_tab(self):
        fn = _function(_js("call.js"), "  function reloadIfStale(version) {")
        self.assertIn("tabStore.getItem('callinReloadedFor')", fn)
        self.assertLess(fn.index("tabStore.setItem('callinReloadedFor'"),
                        fn.index("location.reload()"))


class TestTheStationPlayerSurvivesTheStreamEnding(unittest.TestCase):
    """A live stream has no end. `ended` is the station closing the connection cleanly (a
    restart, a phone changing networks), and no `error` fires for it: the card showed
    "playing" over silence until the listener pressed stop and then play."""

    def test_an_ended_stream_tunes_in_again(self):
        fn = _function(_js("shared.js"), "  function playFirstWorking(")
        m = re.search(r"el\.addEventListener\('ended', \(\) => \{(.*?)\}, \{ once: true \}\);",
                      fn, re.S)
        self.assertTrue(m, "playFirstWorking no longer listens for the stream ending")
        handler = m.group(1)
        self.assertIn("if (s.get() !== el) return;", handler)   # a stopped player stays stopped
        self.assertIn("playFirstWorking(urls,", handler)
        # A mount that ends at once is not a stream: move on, do not spin.
        self.assertIn("i + 1", handler)


class TestASaveRefusedForSignInDoesNotCostTheEdits(unittest.TestCase):
    """Save printed "password required" and stopped. No gate, so the only way to sign in
    was a reload, and the reload discarded every unsaved edit."""

    def test_a_401_on_the_write_opens_the_gate(self):
        fn = _function(_js("panel.js"), "  async function saveSettings(patch) {")
        refused = fn[fn.index("if (!r.ok) {"):fn.index("wrote = true;")]
        self.assertRegex(refused, r"if \(r\.status === 401\) \{[^}]*showLoginGate\(e\);")

    def test_signing_back_in_keeps_what_was_typed(self):
        # loadSettings' first paint is authoritative by design (test_widget pins it), so
        # the edits are held across the load and put back, not protected inside it.
        fn = _function(_js("panel.js"), "  async function tryUnlock() {")
        held = fn.index("const held = Array.from(dirty)")
        load = fn.index("await loadSettings();")
        back = fn.index("held.forEach(")
        self.assertTrue(held < load < back)


class TestAHiddenTabStopsAsking(unittest.TestCase):
    """A background desktop tab polled /live every 20 seconds for as long as it was open."""

    def test_the_poll_skips_a_hidden_page_unless_it_is_playing(self):
        self.assertIn("if (!room && (!document.hidden || playerEl)) refreshLive();",
                      _js("call.js"))


class TestAStorageWriteThatFailsLaterIsDropped(unittest.TestCase):
    """The probe passing says storage works now. A full quota throws from a later setItem,
    and one of those sits inside the text line's message handler."""

    def test_the_real_store_is_wrapped(self):
        fn = _function(_js("shared.js"), "  function safeStorage(kind) {")
        self.assertIn("setItem: (k, v) => { try { real.setItem(k, v); } catch (e) {} },", fn)
        self.assertNotRegex(fn, r"return real;")


class TestACallAbandonedAtTheMicPromptStaysAbandoned(unittest.TestCase):
    """The mic prompt waits as long as the caller likes. One who hangs up while it shows
    and presses Call again has a newer call by the time they answer it, and `room` is one
    shared name: the old attempt's tail would run against the new call's room."""

    def test_the_wait_for_the_mic_is_followed_by_the_generation_check(self):
        src = _js("call.js")
        after = src[src.index("await room.localParticipant.setMicrophoneEnabled(true);"):]
        nxt = after.index("probeRouting();")
        self.assertIn("if (myGen !== callGen) return;", after[:nxt])


class TestAnEarlyDjIsNotPaintedOverWithWaiting(unittest.TestCase):
    """The first test call on the 2026-12-16 deploy: the DJ's track arrived before the card
    finished publishing its mic, so "go ahead, talk" was overwritten with "waiting for the DJ"
    and stayed for 75 seconds while the DJ spoke. The second call, DJ arriving later, was fine."""

    def test_waiting_is_only_said_before_the_dj_arrives(self):
        js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        self.assertIn("if (!djTrack) setStatus(word('waiting', 'Connected — waiting for the DJ…'),", js)
        self.assertEqual(js.count("word('waiting', 'Connected — waiting for the DJ…')"), 1)
        # The guard is only sound if every call starts with no DJ track.
        self.assertIn("anYou = anDj = null; djEl = null; djTrack = null;", js)


class TestOlderFixesStayFixed(unittest.TestCase):
    """Fixes that shipped with no test, found by the 2026-12-16 sweep of the fix history. Each
    is one load-bearing line, pinned at its source; the browser-drivable ones have rows in
    tools/widget_check.py (check_backfill) instead."""

    @classmethod
    def setUpClass(cls):
        cls.call = (WIDGET / "call.js").read_text(encoding="utf-8")
        cls.panel = (WIDGET / "panel.js").read_text(encoding="utf-8")

    def _body(self, src: str, head: str) -> str:
        return src.split(head, 1)[1].split("\n  }\n", 1)[0]

    def test_a_dismissed_notice_stays_dismissed(self):
        # 8a7842f: the seen list was pruned to what was live, so a condition that never clears
        # ("5 of the last 10 calls heard nothing") came back after every dismissal.
        paint = self._body(self.panel, "function paintNeeds() {")
        self.assertIn("const seen = seenKeys().slice(-200);", paint)
        self.assertNotIn("seen.filter(", paint)

    def test_the_poll_keeps_its_hands_off_the_soundbite_studio(self):
        # c04ed04: the studio holds no room, so the 20s poll blanked its instruction line and
        # painted the idle board over a caller mid-take.
        self.assertIn("if (room || inConversation()) return;",
                      self._body(self.call, "function paintIdleLine(d) {"))
        self.assertRegex(self.call, r"const busy = !!room \|\| chatOpen \|\| inConversation\(\)")

    def test_a_silent_call_is_named_on_the_dashboard(self):
        # 8058220: with the player offered and tune-in off or inaudible, a call stops the
        # music and nothing replaces it; the dashboard says so.
        self.assertIn("if (swipeOn && !(tuneOn && tuneHeard)) {", self.panel)
        self.assertIn("label: 'Calls go silent for a listener',", self.panel)

    def test_the_studio_chip_says_recording_while_it_records(self):
        # 676e40a: the take wore the generic live chip.
        self.assertIn("vmSetChip('recording', word('vm_chip_rec', 'Recording'));", self.call)

    def test_up_next_reads_six_records(self):
        # 63c8a34: the card read two entries of the station's queue.
        live = (REPO / "agent-worker" / "api" / "live.py").read_text(encoding="utf-8")
        self.assertIn('for item in (snap.get("upcoming") or [])[:6]:', live)
