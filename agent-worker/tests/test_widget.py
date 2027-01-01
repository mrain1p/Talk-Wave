"""The browser half, guarded from here because it has no toolchain of its own and no runner to add one to.

Split out of test_sidecar.py; see tests/__init__.py.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import types
import unittest
from pathlib import Path
import settings as settings_store
from tests.support import AGENT_WORKER, REPO, _TempStores, widget_js


class TestAssetVersioning(unittest.TestCase):
    """The html must point at versioned asset URLs.

    This is the silent kind of failure: if index.html's script or link tag is
    ever reformatted, the rewrite quietly matches nothing, the browser asks for
    the bare /call.js, and the middleware correctly answers `no-cache` — so
    every visitor silently goes back to re-downloading 150KB on every load with
    nothing broken enough to notice.
    """

    def test_the_served_html_versions_its_own_assets(self):
        from api import widget as api_widget

        api_widget._page_cache.clear()
        html = api_widget._versioned_page("index.html")
        self.assertIn(f'src="/call.js?v={api_widget.asset_tag("call.js")}"', html)
        self.assertIn(
            f'href="/style.css?v={api_widget.asset_tag("style.css")}"', html)
        self.assertNotIn('src="/call.js"', html)
        self.assertNotIn('href="/style.css"', html)

    def test_both_pages_version_their_own_scripts(self):
        # The two pages load different scripts. A cache keyed on one name, or a
        # hardcoded asset list, would leave the other page's scripts untagged
        # and therefore uncached — silently, which is this test's whole subject.
        from api import widget as api_widget

        api_widget._page_cache.clear()
        for page, script in (("index.html", "call.js"), ("panel.html", "panel.js")):
            with self.subTest(page=page):
                html = api_widget._versioned_page(page)
                self.assertIn(
                    f'src="/{script}?v={api_widget.asset_tag(script)}"', html)
                self.assertIn(
                    f'src="/shared.js?v={api_widget.asset_tag("shared.js")}"', html)
                self.assertNotIn(f'src="/{script}"', html)

    def test_the_tag_changes_when_the_file_does(self):
        # The bug this prevents: assets are served `immutable` for a year, so
        # keying the URL on APP_VERSION meant any change to call.js without a
        # version bump left every browser pinned to the old copy.
        #
        # Tested by actually changing a file. An earlier version of this
        # asserted that two different assets had different tags, which passed
        # locally and failed in CI — a fresh checkout stamps every file with
        # the same mtime, and sharing a tag was never the property that
        # mattered anyway.
        import os
        import time

        from api import widget as api_widget

        original = api_widget.WIDGET_DIR
        tmp = Path(tempfile.mkdtemp())
        try:
            api_widget.WIDGET_DIR = tmp
            asset = tmp / "call.js"
            asset.write_text("// one", encoding="utf-8")
            before = api_widget.asset_tag("call.js")

            asset.write_text("// two", encoding="utf-8")
            os.utime(asset, (time.time() + 5, time.time() + 5))
            self.assertNotEqual(
                api_widget.asset_tag("call.js"), before,
                "editing the file left the cache key unchanged")

            # A missing file must not crash the page; it falls back.
            from version import APP_VERSION

            self.assertEqual(api_widget.asset_tag("nope.js"), APP_VERSION)
        finally:
            api_widget.WIDGET_DIR = original
            shutil.rmtree(tmp, ignore_errors=True)

    def test_it_is_the_real_widget_html(self):
        # Guards against the rewrite silently operating on an empty string.
        from api import widget as api_widget

        html = api_widget._versioned_page("index.html")
        self.assertIn("<html", html.lower())
        self.assertGreater(len(html), 2000)


class TestThumbsArePerDoor(_TempStores):
    """Feedback is offered per door (operator's ask, 0.10.48): the call, the
    text line and the machine each read their own switch, so switching one on
    must not light the other two."""

    DOORS = (("ask_call_feedback", "askFeedback"),
             ("ask_chat_feedback", "askChatFeedback"),
             ("ask_vm_feedback", "askVmFeedback"))

    def test_each_door_reads_its_own_switch(self):
        import settings as settings_store
        from api.live import look_payload

        # All three default ON since 0.10.80, so per-door independence is
        # proven by switching one OFF and watching the other two stay lit.
        base = settings_store.load()
        on = look_payload(dict(base), "Rosie")
        for _, flag in self.DOORS:
            self.assertTrue(on[flag], flag)
        for field, flag in self.DOORS:
            off = look_payload({**base, field: False}, "Rosie")
            for _, other in self.DOORS:
                self.assertEqual(off[other], other != flag,
                                 f"{field} doused {other}")


class TestTheEmbedSitsFlushByDefault(_TempStores):
    """An embed displays in whatever area its host gives it — no border, no
    sheet — unless the operator ticks the outline back on (0.10.51). The
    main page always keeps its card; only the frame reads the flag."""

    def test_the_flag_defaults_off_and_reads_its_setting(self):
        import settings as settings_store
        from api.live import look_payload

        base = settings_store.load()
        self.assertFalse(look_payload(dict(base), "Rosie")["embedOutline"])
        self.assertTrue(look_payload(
            {**base, "embed_card_outline": True}, "Rosie")["embedOutline"])

    def test_the_widget_gates_bare_on_framed(self):
        js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        self.assertIn("classList.toggle('bare'", js)
        bare_at = js.index("classList.toggle('bare'")
        # `compact`, deliberately not `framed`: the panel's Page-tab preview
        # is framed too, and gating on framed stripped the card there.
        self.assertIn("compact &&", js[bare_at:bare_at + 160],
                      "bare must never strip the main page's card")
        css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        self.assertIn(".card.bare", css)


class TestDiagnosticsResultsKeepTheirScrollSkin(unittest.TestCase):
    """The viewers' result boxes must keep the 'scrolly' class on rewrite.

    className assignment is a full replacement, and a rewrite in
    panel-viewers.js once dropped 'scrolly' from the class the markup ships:
    max-height still applied (a later `.result.logs` rule carries its own),
    overflow did not, and fifty wrapped log lines poured straight through the
    box's border and over the page footer. The operator sent the screenshot.
    """

    def test_every_result_class_rewrite_keeps_scrolly(self):
        js = (REPO / "web-widget" / "panel-viewers.js").read_text(encoding="utf-8")
        rewrites = re.findall(r"className\s*=\s*'([^']*\bresult\b[^']*)'", js)
        self.assertTrue(rewrites, "expected className rewrites in panel-viewers.js")
        missing = [c for c in rewrites if "scrolly" not in c]
        self.assertEqual(
            missing, [],
            "a viewer result box loses its scroll skin on rewrite: %r" % missing)


class TestEveryNotificationLeadsSomewhereReal(unittest.TestCase):
    """A notification names where its fix is. Twice it named the wrong place.

    "7 of the last 8 calls heard nothing" was filed under the `onair` group, so
    the pin lit ON-AIR DUCKING and the operator asked why ducking was being
    flagged — it never was. The hand-over notice declared page `safety` for a
    section that lives under Calls, so it pinned a chip the section is not on.
    Both were found by an operator clicking them, because nothing checked that
    an item's page and group agree with the schema they claim to point into.

    Read off panel.js's source rather than executed: the whole point is to
    catch a pair that no longer resolves, and a running panel would need every
    fault condition staged to render one.
    """

    def setUp(self):
        import re

        self.src = (REPO / "web-widget" / "panel.js").read_text(encoding="utf-8")
        # `page: 'x', group: 'y'` — the only shape these are declared in.
        self.pairs = re.findall(r"page: '([a-z]+)', group: '([a-z]+)'", self.src)
        self.diags = re.findall(r"page: '([a-z]+)', diag: '([a-z]+)'", self.src)

    def test_every_group_is_a_real_section_on_the_page_it_names(self):
        import settings as settings_store

        where = {g: sup for g, sup, _t, _b in settings_store.GROUPS}
        self.assertTrue(self.pairs, "no notification jumps found to check")
        for page, group in self.pairs:
            with self.subTest(page=page, group=group):
                self.assertIn(group, where,
                              "notification points at a section that does not exist")
                self.assertEqual(
                    where[group], page,
                    "%s lives under %r, but the notification says page %r — the "
                    "picker will pin the wrong chip" % (group, where[group], page))

    def test_every_diag_target_is_a_real_viewer(self):
        html = (REPO / "web-widget" / "panel.html").read_text(encoding="utf-8")
        import re

        viewers = set(re.findall(r'data-diag="([^"]+)"', html))
        for page, diag in self.diags:
            with self.subTest(diag=diag):
                self.assertEqual(page, "diag",
                                 "a diagnostics viewer is only on the diag page")
                self.assertIn(diag, viewers,
                              "no such viewer in panel.html")


class TestPanelMarkup(unittest.TestCase):
    """The panel builds itself from the schema, but it can only fill in a
    control the markup actually contains — `byKind` skips any field with no
    matching element id. So a setting declared in settings.py with no input in
    panel.html is simply unreachable, with nothing to say so. That shipped
    twice (avoid_on_air_overlap, on_air_quiet_secs)."""

    def setUp(self):
        import re

        html = (REPO / "web-widget" / "panel.html").read_text(
            encoding="utf-8"
        )
        self.ids = set(re.findall(r'id="([^"]+)"', html))
        self.groups = set(re.findall(r'data-group="([^"]+)"', html))

    def test_every_schema_field_has_a_control(self):
        missing = sorted(f for f in settings_store.SCHEMA if f not in self.ids)
        self.assertFalse(
            missing,
            "settings with no input in panel.html — they cannot be changed from "
            f"the panel: {missing}",
        )

    def test_every_schema_group_has_a_section(self):
        missing = sorted(g for g, *_ in settings_store.GROUPS if g not in self.groups)
        self.assertFalse(missing, f"schema groups with no section: {missing}")

    def test_every_field_belongs_to_a_real_group(self):
        known = {g for g, *_ in settings_store.GROUPS}
        strays = sorted(
            f for f, meta in settings_store.SCHEMA.items() if meta["group"] not in known
        )
        self.assertFalse(strays, f"settings in an unknown group: {strays}")


class TestEveryLineHasATileThatIsPainted(unittest.TestCase):
    """The dashboard's Lines row pairs each door with a tile for the traffic
    it produced. The Text line's tile shipped with markup and no painter: it
    read "—" for ever and docs/dashboard.md documented the dash, while the
    chats themselves were being counted on the Calls tile, whose filter was
    "not a voicemail" (review, 2026-11-15)."""

    def setUp(self):
        html = (REPO / "web-widget" / "panel.html").read_text(encoding="utf-8")
        js = (REPO / "web-widget" / "panel.js").read_text(encoding="utf-8")
        row = html.split('<div class="doorrow">')[1].split(
            "<!-- The Live-on-air cluster")[0]
        self.tiles = re.findall(r'class="tile" id="(tile\w+)"', row)
        self.painter = js.split("async function paintNightTile()")[1].split(
            "\n  function tile(")[0]
        self.ok, self.failed = self.painter.split("} catch (e) {")

    def test_the_scan_found_the_three_lines(self):
        self.assertEqual(["tileCalls", "tileVm", "tileChat"], self.tiles)

    def test_every_tile_is_painted_signed_in_and_signed_out(self):
        for tile in self.tiles:
            with self.subTest(tile=tile):
                self.assertIn(f"'{tile}'", self.ok,
                              f"{tile} is never painted from the records")
                self.assertIn(f"tile('{tile}', '\\u2014'", self.failed,
                              f"{tile} keeps a stale count when the read fails")

    def test_every_tile_jumps_somewhere(self):
        for tile in self.tiles:
            with self.subTest(tile=tile):
                self.assertRegex(self.ok, rf"\$\('{tile}'\)\.onclick = jumpTo\w+;")
        # The chats are filed with the calls, so they open the same viewer.
        self.assertIn("$('tileChat').onclick = jumpToRecords;", self.ok)

    def test_a_chat_is_counted_as_a_chat_and_not_as_a_call_too(self):
        # No fetch of its own: the same /calls read the other two tiles use.
        self.assertEqual(1, self.painter.count("afetch("))
        self.assertIn("calls.filter((c) => c.kind === 'chat')", self.ok)
        lives = self.ok.split("const lives = ")[1].split(";")[0]
        self.assertIn("c.kind !== 'chat'", lives,
                      "the Calls tile still counts the text exchanges")
        self.assertIn("c.kind !== 'voicemail'", lives)

    def test_the_docs_no_longer_describe_a_dash(self):
        doc = (REPO / "docs" / "dashboard.md").read_text(encoding="utf-8")
        row = next(line for line in doc.splitlines()
                   if line.startswith("| **Text line**"))
        self.assertNotRegex(row, r"\|\s*—\s*\|\s*$")
        self.assertIn("text exchanges", row)


class TestThePanelThemeButtonSaysWhatItDoesAndUsesTheSharedJar(unittest.TestCase):
    """Two small disagreements on one button (review, 2026-11-15). The markup
    comment said the icon is the cycle's NEXT stop, two months after the
    painter was changed to show the theme you are ON — the next reader would
    have "fixed" the painter back. And the cycle read and wrote
    `localStorage.` by hand beside shared.js's probed `store`, which boots
    the theme from the same key: its first read runs while panel.js is still
    loading, so where storage is refused it throws and nothing after it in
    the file is bound."""

    def setUp(self):
        self.html = (REPO / "web-widget" / "panel.html").read_text(
            encoding="utf-8")
        self.js = (REPO / "web-widget" / "panel.js").read_text(encoding="utf-8")
        region = self.js.split("// ------------------------------------------------------- theme cycle")[1]
        self.cycle = region.split("// ----------------------------------------------------- settings search")[0]

    def test_the_markup_comment_agrees_with_the_painter(self):
        comment = self.html.split('id="themeBtn"')[0].rsplit("<!--", 1)[1]
        self.assertIn("the theme you are ON", comment)
        self.assertNotIn("The icon is the cycle's NEXT stop", comment)
        # What the comment now describes: the glyph is looked up by `here`.
        self.assertRegex(self.cycle, r"'': THEME_ICONS\.device \}\[here\]\)")

    def test_the_cycle_never_touches_storage_bare_handed(self):
        code = re.sub(r"//[^\n]*", "", self.cycle)
        self.assertGreater(code.count("'callinTheme'"), 3,
                           "the scan lost the theme cycle")
        for jar in ("localStorage", "sessionStorage"):
            with self.subTest(jar=jar):
                self.assertNotIn(jar, code)
        self.assertEqual(code.count("'callinTheme'"),
                         len(re.findall(r"\bstore\.(?:get|set|remove)Item\("
                                        r"'callinTheme'", code)))

    def test_the_jar_is_the_one_shared_js_publishes(self):
        taken = self.js.split("} = window.Callin;")[0].split("const {")[1]
        self.assertRegex(taken, r"\bstore\b")
        shared = (REPO / "web-widget" / "shared.js").read_text(encoding="utf-8")
        self.assertIn("const store = safeStorage('localStorage');", shared)
        self.assertRegex(shared.split("  return {")[-1], r"\bstore\b")


class TestPanelLoadsOnOpen(unittest.TestCase):
    """Opening the panel must actually fetch the settings.

    0.9.61 shipped with an admin panel that had nothing in it: every dropdown
    empty, no values, no section headers, and no login prompt either. The cause
    was one word. The gear's "have I loaded already?" guard was
    `if (... || options || loading) return;`, written when `options` started as
    null — then 0.9.58 changed it to `{}` so the panel could paint before the
    slow provider lists arrived. `{}` is truthy, so from that commit on the
    guard fired on the very first open and `loadSettings()` was never called.

    Nothing failed loudly: no request, no console error, no 401. There is no JS
    test runner here, so this reads the source — in the same spirit as
    TestPanelMarkup above. It is deliberately narrow: the loaded-flag must be
    its own boolean, never a data container tested for truthiness.

    Since 0.9.105 the panel is its own page, so the trigger is arriving rather
    than clicking a gear — the guard moved into `open_()` and is still exactly
    as capable of being written the wrong way round."""

    @classmethod
    def setUpClass(cls):
        cls.js = (REPO / "web-widget" / "panel.js").read_text(
            encoding="utf-8"
        )

    def _open_handler(self) -> str:
        start = self.js.index("async function open_()")
        return self.js[start : self.js.index("\n  }", start)]

    def test_the_open_guard_uses_a_dedicated_flag(self):
        guard = self._open_handler()
        self.assertIn(
            "loaded ||",
            guard,
            "the skip-the-fetch guard must test the `loaded` flag",
        )

    def test_the_open_guard_never_tests_a_data_container(self):
        # The actual bug: any of these is an object that is truthy while empty,
        # so using one as "already loaded" skips the fetch on the first open.
        guard = self._open_handler()
        for name in ("options", "overrides", "resolved", "secrets", "SCHEMA"):
            self.assertNotIn(
                f"|| {name} ||",
                guard,
                f"`{name}` is truthy when empty — it cannot stand in for `loaded`",
            )

    def test_arriving_on_the_page_actually_loads_it(self):
        # The panel used to be opened by a click. Now nothing clicks anything,
        # so if this call is ever dropped the page renders an empty form with
        # no error — the same silent failure as 0.9.61, by a different route.
        self.assertRegex(
            self.js, r"\n  open_\(\);",
            "panel.js defines open_() but never calls it, so the page loads "
            "nothing")

    def test_loading_the_settings_sets_the_flag(self):
        start = self.js.index("async function loadSettings()")
        body = self.js[start : self.js.index("\n  }", start)]
        self.assertIn(
            "loaded = true",
            body,
            "loadSettings must record that the panel is filled, or arriving "
            "refetches everything every time",
        )

    def test_the_flag_starts_false(self):
        self.assertIn("let loaded = false;", self.js)

    def test_every_group_belongs_to_a_real_supergroup(self):
        known = {s for s, *_ in settings_store.SUPERGROUPS}
        strays = sorted(
            g for g, sup, *_ in settings_store.GROUPS if sup not in known
        )
        self.assertFalse(strays, f"groups under an unknown supergroup: {strays}")

    def test_the_channel_pages_own_their_doors(self):
        # 0.10.62 cut the panel into pages by door (the operator's ask): the
        # sections that ARE a door live on that door's page, and the shared
        # brain stays on The DJ — filed under Calls it would be a lie the
        # moment a text chat used it. A new section drifting onto the wrong
        # page ships a panel whose page names stop meaning anything.
        supers = {g: sup for g, sup, *_ in settings_store.GROUPS}
        self.assertEqual(supers["voicemail"], "voicemail")
        self.assertEqual(supers["chat"], "texts")
        for g in ("call", "turns", "closing", "tunein", "sounds", "effects"):
            self.assertEqual(supers[g], "calls", f"{g} left the Calls page")
        # Back-to-air commentary moved to On air (2026-12-16 panel review): one line on the
        # station's air, spoken by the station — the broadcast's question, not a call's.
        self.assertEqual(supers["callback"], "air")
        # 0.97.81 gave the on-air route its own page (operator's ask): the
        # two quick kills got their first settings rows, and ducking moved
        # in beside them — it is about the one broadcast voice, not the
        # call. The tier row and its dials deliberately STAY under Caller
        # permissions; the panel greys them while both doors are shut, and
        # that greying only reads if the doors have a page of their own.
        for g in ("airdoors", "onair"):
            self.assertEqual(supers[g], "air", f"{g} left the On air page")
        for f in ("on_air_calls_enabled", "on_air_voicemail_enabled",
                  "vm_air_backend"):
            self.assertEqual(
                settings_store.SCHEMA[f]["group"], "airdoors",
                f"{f} left the Doors-to-air section")
        # Transcripts moved to the booth page at 0.10.64 (operator's call):
        # the records cover calls, chats and voicemails alike.
        for g in ("context", "style", "record"):
            self.assertEqual(supers[g], "dj", f"{g} is shared by every door")

    def test_the_page_ids_the_picker_reserves_stay_reserved(self):
        # panel.js gives the dashboard and Diagnostics the page ids "dash"
        # and "diag". A super-group minted with either id would collide with
        # them in the picker and the hash router, silently.
        taken = {s for s, *_ in settings_store.SUPERGROUPS}
        self.assertFalse(taken & {"dash", "diag"},
                         "supergroup ids 'dash' and 'diag' belong to panel.js")

    def test_every_declared_field_is_storable(self):
        # A SCHEMA entry with no FIELDS entry renders a control that silently
        # discards whatever you type into it (save() drops unknown keys).
        strays = sorted(f for f in settings_store.SCHEMA if f not in settings_store.FIELDS)
        self.assertFalse(strays, f"settings that cannot be saved: {strays}")

    # --- arriving must not spend the operator's lockout ----------------------
    # api/auth.py counts wrong admin keys per address and locks out at five
    # (_AUTH_MAX_FAILS) for 300 seconds. Opening the panel used to fire FIVE
    # admin-keyed requests before anything asked whether this browser was
    # signed in: panel-charts.js's /calls and /stats/listeners at script load,
    # loadSettings' /settings and /settings/options, and the night tile's
    # /calls 800ms in. A password the operator had changed on another device
    # therefore spent the whole retry budget before they could type the new
    # one, and the correct password was then refused for five minutes; a
    # reload after the cooldown burned five more and earned a ban until
    # restart. tryUnlock had guarded its own two requests since it was
    # written — these five ran in front of it.

    def _body(self, decl: str) -> str:
        start = self.js.index(decl)
        return self.js[start : self.js.index("\n  }", start)]

    def test_one_probe_stands_in_front_of_every_keyed_request(self):
        opener = self._open_handler()
        probe = opener.index("await afetch('/settings')")
        self.assertLess(
            probe, opener.index("await loadSettings()"),
            "open_() must probe /settings ONCE before loadSettings fires its "
            "pair — that is the whole point of the gate")
        self.assertIn(
            "probe.status === 401", opener,
            "the probe's answer has to be read, or it is just a sixth request")
        self.assertIn(
            "return;", opener[opener.index("probe.status === 401"):],
            "a 401 must stop open_() dead — anything after it spends another "
            "try against the five-wrong-keys lockout")

    def test_a_stored_key_the_server_refuses_is_forgotten(self):
        gate = self._open_handler()
        gate = gate[gate.index("probe.status === 401"):]
        self.assertIn(
            "signedOut();", gate,
            "a stale stored key is worse than none — left in place it spends "
            "one of the five on every reload")
        self.assertIn("showLoginGate(", gate)

    def test_the_charts_and_the_tile_wait_to_be_asked(self):
        charts = (REPO / "web-widget" / "panel-charts.js").read_text(
            encoding="utf-8")
        self.assertIn(
            "window.Panel.loadCharts", charts,
            "panel-charts.js must publish its data read rather than firing it "
            "at script load, where it runs before any password is checked")
        # The strip's two reads may only appear inside that published loader.
        after = charts[charts.index("window.Panel.loadCharts"):]
        for url in ("/calls", "/stats/listeners"):
            self.assertEqual(
                charts.count("afetch('%s')" % url), after.count("afetch('%s')" % url),
                "panel-charts.js reads %s outside the published loader" % url)
        # The night tile's /calls is deferred by a timer, so the only guard
        # that means anything is where the timer is started from.
        self.assertEqual(
            self.js.count("paintNightTileOnce();"), 1,
            "paintNightTileOnce() is called from somewhere other than "
            "afterSignIn — it used to fire at load, 800ms in, keyed")
        after_sign_in = self._body("function afterSignIn()")
        self.assertIn("paintNightTileOnce()", after_sign_in)
        self.assertIn("window.Panel.loadCharts", after_sign_in)

    def test_signing_in_releases_the_same_reads_arriving_does(self):
        # Both ways in call afterSignIn(). Only the load path used to reach
        # these at all, so after a successful unlock the ACTIVITY strip kept
        # its em-dash frames and said "no records to read" for the whole rest
        # of the session, however far in the operator got.
        self.assertIn("afterSignIn();", self._body("async function tryUnlock()"))
        self.assertIn("afterSignIn();", self._open_handler())

    # --- a repaint must not overwrite what the operator is doing -------------

    def test_the_slow_provider_lists_keep_what_was_typed(self):
        # loadSettings drops the curtain and sets `loaded` BEFORE awaiting
        # /settings/options (~5s against a station, a TTS server and Ollama),
        # so the panel is deliberately usable across that window. The second
        # paint() then refilled every field from overrides/resolved and called
        # markClean(), discarding anything typed into it without a word. The
        # comment above it was true of fill(), which keeps its selection, and
        # not of paint(), which runs three lines later.
        import re

        self.assertIn("function paint({ keep = false } = {})", self.js,
                      "paint() must be able to run without overwriting values")
        body = self._body("async function loadSettings()")
        self.assertIn("paint({ keep: true })", body)
        self.assertEqual(
            len(re.findall(r"(?<![A-Za-z])paint\(\);", body)), 1,
            "only the FIRST paint in loadSettings is authoritative; the one "
            "after the options land runs while the operator may be typing")

    def test_a_key_save_and_a_model_reload_keep_the_model_just_picked(self):
        # "pick provider, pick model, Save keys" is the order this section's
        # layout invites, and both postSecrets and "Test keys + reload models"
        # land in syncModels at the end of it — each one used to put the
        # stored model back over the pick, so the next Save posted the
        # provider alone.
        for caller in ("async function postSecrets(", "refreshModelsBtn"):
            with self.subTest(caller=caller):
                near = self.js[self.js.index(caller):][:2400]
                self.assertIn("syncModels({ keep: true })", near)

    def test_a_stored_choice_the_list_cannot_offer_is_not_an_edit(self):
        # The TTS server is down so the voice list falls back to OpenAI's and
        # the stored Kokoro voice is not in it; the roster is empty so the
        # chosen DJ has no option. Assigning a value no option carries yields
        # '', and '' is an instruction to CLEAR the setting, not an absence:
        # Save read "1 change" on an untouched panel, and the next save of any
        # unrelated field posted tts_voice:'' — which the server pops.
        fill = self._body("function fill(sel, values")
        self.assertIn("overrides[sel]", fill,
                      "fill() must carry a stored value the list does not "
                      "offer as its own option, or the assignment yields ''")
        patch = self._body("function pendingPatch()")
        self.assertIn("!dirty.has(f)", patch,
                      "a select reading '' against a real override is only a "
                      "change if a human made it one")

    def test_discarding_still_discards(self):
        # paint() refilling every control IS the discard, so the edits have to
        # be forgotten first or the fields holding them are the ones a plain
        # paint() now protects.
        import re

        near = self.js[self.js.index("saveOverlayDiscard"):][:900]
        self.assertRegex(near, r"dirty\.clear\(\);\s*\n\s*paint\(\);")

    def test_a_save_always_reaches_a_verdict(self):
        # The read-back after a successful write is a second authenticated
        # request and can fail on its own. A 401 there — this address just hit
        # the lockout from another tab, or the password changed elsewhere —
        # used to land in `resolved` and `overrides` as undefined with no
        # status check: paint() threw, "Saving…" sat on screen although the
        # write HAD landed, and every keystroke after that threw inside
        # pendingPatch, so Save and Discard were dead until a reload.
        body = self._body("async function saveSettings(patch)")
        self.assertIn("rf.status === 401", body,
                      "the read-back's status has to be checked before its "
                      "body is believed")
        self.assertIn("typeof fresh.resolved === 'object'", body)
        self.assertIn("typeof fresh.overrides === 'object'", body)
        self.assertIn("} finally {", body,
                      "'Saving…' must always resolve to a verdict")
        self.assertIn("$('saveMsg').textContent = verdict;", body)

    def test_the_station_buttons_survive_a_second_paint(self):
        # paintSecrets relocates #testAdminBtn, #testStationBtn and
        # #reloadStationBtn into the station keyblock's bar and hides their
        # markup row. The paint begins by wiping that host, so the NEXT
        # paintSecrets was looking up three ids its own innerHTML = '' had
        # just removed, getting null for all three and appending nothing: the
        # buttons vanished until a reload. Every Save keys, every Clear and
        # Reset repaint secrets, so saving the station credentials was exactly
        # when 'Test access' went away.
        self.assertIn("const STATION_BTNS = ", self.js,
                      "the three static buttons must be held from load, not "
                      "looked up after the host has been wiped")
        body = self._body("function paintSecrets()")
        self.assertIn("STATION_BTNS.forEach", body)
        for btn in ("testAdminBtn", "testStationBtn", "reloadStationBtn"):
            self.assertNotIn(
                "$('%s')" % btn, body,
                "%s is looked up inside paintSecrets, after the wipe that "
                "removed it from the document" % btn)

    def test_the_panel_stores_the_guest_code_with_its_clock(self):
        # rememberCallKey is the one writer that also stamps CALL_KEY_AT, the
        # expiry clock call.js reads. Writing the raw key here left a code set
        # from the panel with no clock at all, so on a shared machine call.js
        # started the timer at the first visit to the call page instead of
        # when the operator stored it.
        self.assertNotIn(
            "localStorage.setItem(CALL_KEY", self.js,
            "the panel must store the shared call key through shared.js's "
            "rememberCallKey, which also stamps its clock")
        self.assertNotIn(
            "localStorage.removeItem(CALL_KEY", self.js,
            "clearing the key by hand leaves the stale CALL_KEY_AT behind")
        self.assertIn("rememberCallKey(code || '')", self.js)
        self.assertIn("rememberCallKey('')", self.js)


class TestTheLogViewerTellsTimeInTheReadersZone(unittest.TestCase):
    """The panel's two viewers told the time in two zones.

    A call record carries its UTC offset and is rendered in the reader's
    zone. A log line carried `%H:%M:%S` in the CONTAINER's zone — UTC under
    docker — with no date, so the same moment read hours apart depending on
    which viewer you looked at, and a buffer that ran past midnight could not
    say which day a line was from (review, 2026-11-15).

    The ring now keeps the instant as well, and the log viewer paints it
    through the call viewer's own formatter. No JS runner here, so the browser
    half is read as source, like the rest of this file.
    """

    @classmethod
    def setUpClass(cls):
        cls.js = (REPO / "web-widget" / "panel-viewers.js").read_text(
            encoding="utf-8")
        start = cls.js.index("function paintLogs()")
        cls.paint = cls.js[start:cls.js.index("$('viewLogsBtn').onclick", start)]

    def setUp(self):
        import log_setup

        log_setup.setup("tests", console=False)     # idempotent
        log_setup.RECENT.clear()
        self.log_setup = log_setup

    def test_a_ring_entry_carries_the_instant_and_keeps_the_old_field(self):
        import logging
        import time

        before = time.time()
        logging.getLogger("callin.test").info("a line worth a timestamp")
        after = time.time()
        entry = self.log_setup.recent_records()[-1]
        self.assertIsInstance(entry["ts"], float)
        self.assertTrue(before - 1 <= entry["ts"] <= after + 1, entry)
        # `t` stays: the flat lines and any older panel still read it.
        self.assertRegex(entry["t"], r"^\d\d:\d\d:\d\d$")
        self.assertTrue(self.log_setup.recent_lines()[-1].startswith(entry["t"]))

    def test_the_instant_is_the_records_own_not_the_time_it_was_read(self):
        import logging

        record = logging.LogRecord("callin.test", logging.INFO, __file__, 1,
                                   "from yesterday", None, None)
        record.created = 1_700_000_000.25
        self.log_setup._RingHandler().emit(record)
        self.assertEqual(self.log_setup.recent_records()[-1]["ts"],
                         1_700_000_000.25)

    def test_the_viewer_paints_the_instant_through_the_call_viewers_formatter(self):
        self.assertIn("new Date(r.ts * 1000)", self.paint)
        self.assertIn("callTime(when.toISOString())", self.paint)
        self.assertNotIn(
            ".textContent = r.t || ''", self.paint,
            "the log viewer is printing the server's wall clock again")

    def test_an_older_server_with_no_instant_still_shows_its_time(self):
        self.assertIn("(r.t || '')", self.paint)

    def test_the_day_is_named_only_when_the_buffer_spans_more_than_one(self):
        self.assertIn("spansDays", self.paint)
        self.assertIn("logRecords[0]", self.paint)
        self.assertIn("logRecords[logRecords.length - 1]", self.paint)
        self.assertIn("if (spansDays && when && dayOf(when) !== lastDay)",
                      self.paint)
        # The full date and time of any one line is its tooltip either way.
        self.assertIn("callTime(when.toISOString(), true)", self.paint)


class TestWidgetServerContract(unittest.TestCase):
    """The widget is plain browser JS with no toolchain and no test harness of
    its own, so this is what guards it.

    Two ways it has broken before: a route renamed on the server while the
    widget kept calling the old path, and a DOM id changed in the markup while
    the script kept reaching for the old one. Both leave a green suite and a
    widget that silently does nothing — the exact failure mode this project
    treats as a bug rather than a nitpick.

    Checked PER PAGE since the panel moved to its own page. That is stricter than
    the old whole-widget check, not looser: panel.js reaching for an id that
    only exists on the call page used to pass, because both surfaces were one
    document and every id was in scope. Now it fails, which is right — those
    two pages never load each other's script.
    """

    # page -> the scripts that page loads, in load order.
    PAGES = {
        "index.html": ("shared.js", "call.js"),
        # panel-sounds.js, panel-viewers.js and panel-charts.js read
        # window.Panel, which panel.js publishes, so the order is
        # load-bearing rather than cosmetic. panel-sounds.js additionally
        # publishes Panel.sounds back for panel.js's call sites.
        "panel.html": ("shared.js", "panel.js", "panel-sounds.js",
                       "panel-viewers.js", "panel-charts.js"),
    }

    @classmethod
    def setUpClass(cls):
        import re

        root = REPO
        cls.sources = widget_js()
        cls.js = "\n".join(cls.sources.values())
        cls.pages = {
            name: (root / "web-widget" / name).read_text(encoding="utf-8")
            for name in cls.PAGES
        }
        server = (AGENT_WORKER / "token_server.py").read_text(encoding="utf-8")

        cls.routes = set(re.findall(
            r'router\.add_(?:get|post|put|delete)\(\s*"([^"]+)"', server))
        cls.fetched = set(re.findall(r"""fetch\(\s*['"`](/[^'"`?${]*)""", cls.js))

    @staticmethod
    def _ids_wanted(src):
        import re

        return set(re.findall(r"\$\('([A-Za-z0-9_-]+)'\)", src)) | set(
            re.findall(r"getElementById\('([A-Za-z0-9_-]+)'\)", src))

    def test_neither_caller_facing_script_touches_a_jar_by_hand(self):
        # In a cross-site embed with third-party storage blocked — Chrome
        # Incognito's default — reading `window.localStorage` does not come
        # back null, it THROWS. The throw landed inside shared.js's IIFE, so
        # `window.Callin` was never assigned; call.js destructures that
        # global on the first line of its own and threw in turn, and the
        # embed sat on "Checking…" behind a disabled Call button with no way
        # out but a different browser (2026-09-17).
        #
        # shared.js probes each jar ONCE inside a try and publishes either
        # the real object or a Map-backed stand-in (`store`, `tabStore`) —
        # and that only holds for as long as nothing reaches past it. The
        # panel's own scripts are deliberately not checked: /settings is the
        # operator's first-party page, where the jar is never blocked.
        shared = self.sources["shared.js"]
        self.assertIn("function safeStorage(kind)", shared,
                      "shared.js has lost the storage probe")
        # Reached through window[kind], so the read that throws is inside
        # the try on every engine.
        self.assertIn("window[kind]", shared)
        published = shared.split("  return {")[-1]
        for name in ("store", "tabStore"):
            with self.subTest(published=name):
                self.assertIn(name, published,
                              f"safeStorage's {name} is not published on the "
                              "Callin global, so call.js cannot use it")
        for name in ("shared.js", "call.js"):
            src = re.sub(r"//[^\n]*", "", self.sources[name])
            for jar in ("localStorage.", "sessionStorage."):
                with self.subTest(file=name, jar=jar):
                    self.assertNotIn(
                        jar, src,
                        f"{name} reaches for {jar} directly. In a "
                        "blocked-storage embed that throws where it is "
                        "written and takes the whole widget down with it — "
                        "go through Callin's store / tabStore instead.")

    def test_the_scan_found_something_to_check(self):
        # A silently-empty scan would make every assertion below pass forever.
        self.assertGreater(len(self.routes), 10)
        self.assertGreater(len(self.fetched), 10)
        self.assertEqual(
            set(self.sources),
            {"shared.js", "call.js", "panel.js", "panel-sounds.js",
             "panel-viewers.js", "panel-charts.js"})

    def test_every_script_belongs_to_a_page_and_every_page_loads_its_own(self):
        # A file that exists but nothing loads is the split's own failure mode:
        # the code is right, the tests still read it, and the browser never
        # sees it. The reverse matters just as much now — a page that started
        # loading the other surface's script would undo the whole point of
        # giving the panel its own URL.
        import re

        for page, expected in self.PAGES.items():
            with self.subTest(page=page):
                loaded = re.findall(r'<script src="/([\w.-]+\.js)"', self.pages[page])
                self.assertEqual(
                    tuple(loaded), expected,
                    f"{page} loads {loaded}, expected {list(expected)}")

        covered = {s for scripts in self.PAGES.values() for s in scripts}
        orphans = sorted(set(self.sources) - covered)
        self.assertEqual(
            orphans, [],
            f"these ship in web-widget/ but no page loads them: {orphans}")

    def test_the_call_page_does_not_ship_the_operator_interface(self):
        # The reason the panel got its own page. index.html carried the entire
        # settings form until 0.9.105, so every anonymous caller downloaded it.
        html = self.pages["index.html"]
        for marker in ('id="panel"', "Call-in settings", 'id="saveBtn"'):
            with self.subTest(marker=marker):
                self.assertNotIn(
                    marker, html,
                    "the operator interface is back on the caller's page")

    def test_every_path_the_widget_calls_is_a_route_the_server_serves(self):
        static = {r.rstrip("/") for r in self.routes if "{" not in r}
        prefixes = [r.split("{")[0] for r in self.routes if "{" in r]
        missing = sorted(
            path for path in self.fetched
            if path.rstrip("/") not in static
            and not any(path.startswith(p) for p in prefixes)
        )
        self.assertEqual(
            missing, [],
            "the widget calls paths token_server.py does not serve — it will "
            f"404 with nothing to say so: {missing}",
        )

    def test_every_element_a_page_reaches_for_exists_on_that_page(self):
        import re

        for page, scripts in self.PAGES.items():
            src = "\n".join(self.sources[s] for s in scripts)
            declared = set(re.findall(r'id="([A-Za-z0-9_-]+)"', self.pages[page]))
            # Some elements are built in JS when first needed rather than
            # sitting in the markup (the first-run banner, the password nudge).
            built = set(re.findall(r"\.id\s*=\s*['\"]([A-Za-z0-9_-]+)['\"]", src))
            missing = sorted(self._ids_wanted(src) - declared - built)
            with self.subTest(page=page):
                self.assertEqual(
                    missing, [],
                    f"{'/'.join(scripts)} reads element ids that {page} does not "
                    f"declare and never creates — those controls are dead: "
                    f"{missing}")

    def test_no_clock_rounds_its_seconds(self):
        import re

        # A clock has no sixtieth second. panel-sounds.js's shelf formatter
        # rounded — String(Math.round(secs % 60)) — so a 179.6s clip read
        # "2:60" on the shelf while the slot card for the same clip said
        # 2:59. Every mm:ss in these files floors, and this is cheap to keep
        # true across all three of them.
        for name, src in self.sources.items():
            with self.subTest(name):
                self.assertFalse(
                    re.findall(r"Math\.round\([^()]*% 60", src),
                    "a seconds formatter that rounds renders :60")

    def test_the_widget_is_still_dependency_free(self):
        # No build step, no bundler, no node_modules. The moment the widget
        # needs one, everything above stops being enough and the deploy story
        # changes. The split into three files is script tags, not modules,
        # precisely so this stays true.
        root = REPO
        self.assertFalse(
            list(root.glob("package.json")) + list((root / "web-widget").glob("package.json")),
            "a package.json appeared — the widget is meant to stay toolchain-free",
        )
        for name, src in self.sources.items():
            with self.subTest(file=name):
                self.assertNotIn("require(", src)
                self.assertNotIn("import ", src.split("//")[0][:200])


class TestEachSurfaceIsAnsweredDeliberately(unittest.TestCase):
    """The call card's corner controls are the server's decision, not the
    stylesheet's — and from 0.9.111 the server is asked twice.

    Before 0.9.95 they were three unrelated mechanisms in the widget, and the
    settings gear was hidden by a rule that existed only for embeds — so the
    call page and an embed offered different controls, which nobody had
    decided. They may differ now, which is the opposite of an accident: the
    operator answers a two-column matrix. What has not changed is that the
    widget may only ever SUBTRACT from what it is sent, for reasons this side
    cannot see (a host page that pinned a theme, an embed with no panel).
    """

    def test_the_help_button_follows_its_setting(self):
        from api import live as api_live

        self.assertTrue(api_live.corner_controls(
            {"show_caller_help": True})["help"])
        self.assertFalse(api_live.corner_controls(
            {"show_caller_help": False})["help"])

    def test_the_defaults_leave_an_existing_deployment_alone(self):
        # Thirteen new switches arrived at once. Every one of them defaults
        # on, because turning something off has to be somebody's decision and
        # not an upgrade's — an operator who pulls this image and reads
        # nothing must see the card they saw yesterday.
        import settings as settings_store
        from api import live as api_live

        cfg = {k: v for k, (_env, v) in settings_store.FIELDS.items()}
        for embed in (False, True):
            with self.subTest(embed=embed):
                controls = api_live.corner_controls(cfg, embed=embed)
                self.assertTrue(controls["help"])
                self.assertTrue(controls["theme"])
                self.assertEqual(controls["settings"], not embed)
                self.assertEqual(
                    set(api_live.card_identity(cfg, embed=embed).values()),
                    {True})
        self.assertEqual(api_live.call_button_label(cfg, "Francesca"),
                         "Call the DJ")

    def test_each_surface_reads_its_own_answer(self):
        from api import live as api_live

        cfg = {
            "show_caller_help": True, "embed_caller_help": False,
            "show_theme_toggle": True, "embed_theme_toggle": False,
        }
        page = api_live.corner_controls(cfg)
        embed = api_live.corner_controls(cfg, embed=True)
        self.assertTrue(page["help"])
        self.assertFalse(embed["help"])
        self.assertTrue(page["theme"])
        self.assertFalse(embed["theme"])

    def test_an_embed_never_gets_a_gear(self):
        # Not a setting, and deliberately so: an embed does not load the
        # panel's code, so the gear would open nothing whichever way an
        # operator set it. The panel shows a dash in that cell for the same
        # reason.
        from api import live as api_live

        self.assertFalse(api_live.corner_controls(
            {"show_settings_gear": True}, embed=True)["settings"])
        self.assertTrue(api_live.corner_controls(
            {"show_settings_gear": True})["settings"])

    def test_pinning_a_theme_takes_the_toggle_away(self):
        from api import live as api_live

        for pinned in ("light", "dark"):
            with self.subTest(theme=pinned):
                self.assertFalse(api_live.corner_controls(
                    {"widget_theme": pinned, "show_theme_toggle": True})["theme"],
                    "a pinned theme leaves nothing to toggle")

    def test_auto_and_inherit_keep_the_toggle(self):
        from api import live as api_live

        # "inherit" is not a pinned theme: on the standalone page, where
        # there is no host to inherit from, it behaves as auto. Both gates
        # have to pass — the operator's switch AND there being two themes to
        # switch between.
        for choice in ("auto", "inherit", "", None):
            with self.subTest(theme=choice):
                self.assertTrue(api_live.corner_controls(
                    {"widget_theme": choice, "show_theme_toggle": True})["theme"])

    def test_the_widget_reads_the_keys_the_server_writes(self):
        # The widget subtracts from these by name. A rename on one side only
        # would silently hide a control rather than raising anything.
        from api import live as api_live

        call_js = (REPO / "web-widget" / "call.js"
                   ).read_text(encoding="utf-8")
        for key in api_live.corner_controls({}):
            with self.subTest(key=key):
                self.assertIn(f"c.{key} !== false", call_js,
                              f"call.js never reads controls.{key}")

    def test_the_widget_reads_the_card_keys_too(self):
        # Same trap, one payload along: a renamed card key would blank a line
        # of the card rather than raising.
        from api import live as api_live

        call_js = (REPO / "web-widget" / "call.js"
                   ).read_text(encoding="utf-8")
        for key in api_live.card_identity({}):
            with self.subTest(key=key):
                self.assertIn(f"parts.{key} === false", call_js,
                              f"call.js never reads card.{key}")


class TestTheCardIsOneHeightAndStaysThere(unittest.TestCase):
    """The card does not change size. Not at pickup, not per line of speech.

    This widget's main home is an embed in a station page's player column,
    and a card that grows there shoves the host's own layout around. 0.9.117
    briefly traded the reservation away — small idle, one growth at pickup —
    on the reading that §5 only forbids resizing per LINE. It moved a real
    station page, which settles the question: the rule here is one height,
    full stop.

    The thing that was actually wrong was the SIZE of what got reserved, not
    the reserving. So what is pinned here is both halves: everything holds
    its space, and the caption box holds TWO lines rather than the fourteen
    it once did.
    """

    @classmethod
    def setUpClass(cls):
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")

    def test_the_in_call_chrome_holds_its_space(self):
        # `visibility`, never `display` — the second one collapses the box and
        # the card changes height the moment a call starts. (The rig also
        # carries display:flex now, to flex the transcript to one footprint —
        # but the space-reserving visibility:hidden is the part under test.)
        self.assertRegex(
            self.css, r'\.rig \{\s+visibility: hidden;',
            "the rig must reserve its space with visibility:hidden")
        # The TICKER no longer reserves, and that is the point of the fixed
        # card: it used to hold two lines of empty grid so the frame could not
        # jump when the first caption arrived, and inside a line box that
        # scrolls that reservation was 36px of invisible content — an idle
        # card with nothing in it grew a scrollbar (measured: scrollHeight 255
        # against a 219px box). The card's own fixed height keeps the promise
        # now, which is what the rig assertion above pins.
        self.assertIn(".ticker[hidden] { display: none; }", self.css)
        self.assertIn(".pill[hidden] { display: none; }", self.css)
        # The chips collapse rather than reserve, wherever they live — and
        # since 0.10.136 they live on the track's rail, not in the identity
        # row, so the row that must always be able to say who answers is not
        # sharing its width with them.
        self.assertIn(".nprail .chips", self.css)
        self.assertNotIn(".who-row .chips", self.css)

    def test_the_line_area_is_the_only_thing_that_flexes(self):
        # The invariant has never been the number, it is that the frame does
        # not resize as speech arrives. Until the player redesign that was
        # bought with a RESERVED height (--lines-h) that three separate rules
        # had to agree on; it is bought now with a fixed card and one elastic
        # band, which is stronger — a nine-line read-back and a full text
        # thread scroll in here instead of growing anything.
        # Anchor on the BASE rule (2-space indent, its own line), not a
        # descendant selector that merely ends in ".linebox {" — the chat mode
        # legitimately overrides this to grow with the conversation, and that
        # override must not be mistaken for the base reservation.
        block = self.css.split("\n  .linebox {")[1].split("}")[0]
        self.assertIn("flex: 1", block)
        self.assertIn("min-height: 0", block)
        self.assertIn("overflow-y: auto", block)
        self.assertNotIn("height: auto", block)
        # The reserved-height machinery is gone, not merely unused: a stale
        # --lines-h would be a second answer to the same question.
        self.assertNotIn("--lines-h:", self.css)
        self.assertNotIn("--action-h:", self.css)

    def test_the_level_band_sits_a_step_below_the_call_button(self):
        # The instrument is read, not pressed; at the full control height it
        # was as loud as the one action on the face (operator's web view,
        # 2026-10-02). The mid-call volume box beside it shares the height so
        # the band stays one row.
        duplex = self.css.split("  .meters .duplex {")[1].split("}")[0]
        vol = self.css.split("  .rig.on .meters .vol {")[1].split("}")[0]
        for rule in (duplex, vol):
            self.assertIn("height: calc(var(--control-h) - 8px)", rule)

    def test_the_embeds_instrument_keeps_the_cards_inset(self):
        # `padding: 5px 0 0` zeroed the band's own side padding too, so the
        # instrument ran edge to edge on the station page while the Call row
        # under it kept the card's inset (operator's embed, 2026-10-02).
        self.assertIn(
            "body.compact .meters { padding-top: 5px; padding-bottom: 0; }",
            self.css)
        self.assertNotIn("body.compact .meters { padding: 5px 0 0; }", self.css)

    def test_an_idle_embed_gives_its_meter_row_to_the_stage(self):
        # A band of empty dashes between the stage and the doors in a host
        # page's column (design pass, 2026-10-02). Keyed on the idle mode,
        # like the talk row, so the call brings it back inside the same 400;
        # the doors then open the dock band.
        self.assertIn('body.compact .card[data-mode="idle"] .rig > .meters '
                      '{ display: none; }', self.css)
        doors = self.css.split(
            'body.compact .card[data-mode="idle"] .rig > .actionrow {')[1].split("}")[0]
        self.assertIn("border-top: 1px solid var(--hairline)", doors)
        self.assertIn("margin-top: var(--dock-gap)", doors)

    def test_a_riding_title_fades_its_leading_edge_only_while_it_rides(self):
        # The far end of the ride cut the title hard at the left wall —
        # "EAKY WITH YOU" on the station page (2026-10-02). The fade rides
        # the slide's own clock and is zero while the title rests.
        self.assertIn("@property --marq-lead {", self.css)
        marq = self.css.split("  @keyframes marqlead {")[1].split("\n  }")[0]
        self.assertIn("0%, 14% { --marq-lead: 0px; }", marq)
        self.assertIn(
            "animation: marqlead var(--marq-t, 9s) linear infinite alternate;",
            self.css)

    def test_reading_back_a_finished_call_scrolls_rather_than_grows(self):
        # It used to open the box to 200px, which was safe only because there
        # was no call left for the resize to interrupt. The box scrolls now, so
        # the drawer costs the card nothing and the rule is gone.
        self.assertNotIn(".linebox.open { height", self.css)

    def test_the_action_row_is_the_last_row_of_the_card(self):
        # Bottom-up: the Call button (and in-call, the state it becomes) is
        # the card's last row on every surface — so an embed's button lines
        # up with the host page's own bottom row — with the talk bar above
        # it, the meters band (which carries the volume since 0.9.134 — a
        # row of its own was ~41px of air on every embed) above that, and
        # the words on top.
        html = (REPO / "web-widget" / "index.html").read_text(encoding="utf-8")
        order = [html.index(m) for m in ('id="stateRow"', 'id="lineBox"',
                                         'class="meters"',
                                         'class="talkrow"', 'class="actionrow"')]
        self.assertEqual(order, sorted(order),
                         "card order must be state, words, meters+volume, "
                         "talk row, action row")
        self.assertNotIn('class="callrow"', html,
                         "the volume's own row is dead; it lives in .meters")
        self.assertIn('id="volSlider"',
                      html.split('class="meters"')[1].split("talkrow")[0],
                      "the volume control must sit inside the meters band")
        self.assertIn(".rig > .linebox, .rig > .meters, .rig > .actionrow "
                      "{ visibility: visible; }", self.css)

    def test_the_compact_card_fits_a_station_page_column(self):
        # The real page this embeds in gives its player column 400px and
        # stretches its own marquee to match the frame — every pixel this
        # card reported over ~356 (400 minus the host's caption row) came
        # back as BLANK SPACE between the sleeve and "Up next" on a live
        # station page, twice.
        #
        # That used to be defended by a budget of individual savings — a 30px
        # eyebrow, a hidden tagline, 14px bars — each of which a future band
        # could quietly spend. The embed is a FIXED 320 now, so the budget is
        # the height itself and there is nothing left to overspend.
        self.assertIn("THE HEIGHT BUDGET", self.css)
        card = self.css.split("body.compact .card {")[1].split("}")[0]
        # A DECLARED fixed height, and one a host column can live with. The
        # exact number is not the invariant and has moved once already: 320
        # was the spec's, and the operator called the resulting embed too
        # short after seeing it — at 320 the conversation box is 111px.
        #
        # The old ~356 ceiling came from a station page that gave its player
        # column 400px; 380 spends 24 of the 44 that were spare. Past ~400
        # that page starts showing blank space again, so this is the ceiling
        # the number may not cross without the operator seeing it first.
        import re
        m = re.search(r"height: (\d+)px", card)
        self.assertTrue(m, "the embed must declare a fixed height")
        self.assertLessEqual(int(m.group(1)), 400,
                             "past 400 the station page shows blank space "
                             "under the card again")
        self.assertGreaterEqual(int(m.group(1)), 320)
        # flex:none, or the frame's own column stretches it back out and the
        # fixed height means nothing.
        self.assertIn("flex: none", card)
        self.assertIn("body.compact .bars { height: 14px; }", self.css)

    def test_the_post_call_chrome_lives_inside_the_line_area(self):
        # The transcript drawer and the how-was-it buttons used to be bands
        # below the box: every call's end grew the card and moved the host
        # page — the exact thing the reserved line area exists to prevent.
        html = (REPO / "web-widget" / "index.html").read_text(encoding="utf-8")
        box = html.split('id="lineBox"')[1].split('class="meters"')[0]
        for inside in ('id="endedBar"', 'id="rateBar"', 'id="guestGate"'):
            with self.subTest(element=inside):
                self.assertIn(inside, box,
                              f"{inside} must sit inside the line area, not "
                              "grow the card as a band of its own")

    def test_an_idle_card_says_nothing(self):
        # "Not connected" sat on every idle card — a permanent grey sentence
        # restating what the eyebrow and the Call button already say, and on
        # a host page it read as something being wrong. The element stays for
        # transient messages; the idle filler is gone.
        html = (REPO / "web-widget" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("Not connected", html)
        self.assertIn("#status:has(#statusText:empty) { display: none; }",
                      self.css)

    def test_the_volume_slider_is_not_the_browsers_own(self):
        # `accent-color` on a native range is a fat rounded bar with a big
        # round knob: at full volume, a bright solid stripe across the widest
        # row of the card, out-shouting the Call button next to it. It is a
        # setting nobody changes. It takes the same 3px trough every other
        # level in this card uses.
        # Checked against the RANGE, not the whole file: a checkbox is a
        # different control with none of this problem, and the Open Lines
        # design uses accent-color on one deliberately. What must never
        # happen is a rule reaching the slider with it.
        import re

        for rule in re.findall(r"([^{}]+)\{([^{}]*)\}", self.css):
            selector, body = rule[0], rule[1]
            if "accent-color" not in body:
                continue
            low = selector.lower()
            self.assertNotIn("range", low,
                             "accent-color on a range: %s" % selector.strip())
            self.assertNotIn("plvol", low,
                             "accent-color on the volume slider: %s" % selector.strip())
        self.assertIn("::-webkit-slider-runnable-track", self.css)
        self.assertIn("::-moz-range-progress", self.css)
        # webkit cannot style the filled half of a range, so the fill is a
        # gradient stop fed from JS. Without this the trough is always empty.
        call_js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        self.assertIn("setProperty('--vol'", call_js)
        self.assertIn("var(--vol, 100%)", self.css)

    def test_no_rule_grows_the_card_when_a_call_starts(self):
        # The 0.9.117 shape, named so it cannot come back by accident: bands
        # that appear on `.rig.on` are bands that were not there before it.
        for gone in (".card:has(.rig.on) .linebox",
                     ".card:has(.rig.on) .ticker[hidden]",
                     ".rig { display: none; }"):
            with self.subTest(rule=gone):
                self.assertNotIn(gone, self.css)


class TestThePlayerTabsAreATablist(unittest.TestCase):
    """Left/Right on a focused player tab fell through to the card's swipe
    and flipped the whole face, and the bodies had no tabpanel role, so a
    screen reader heard four tabs controlling nothing (review, 2026-11-28,
    B12)."""

    def setUp(self):
        self.html = (REPO / "web-widget" / "index.html").read_text(encoding="utf-8")
        self.js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")

    def test_every_tab_names_its_panel_and_every_panel_its_tab(self):
        for tab, body in (("plTabNext", "plNextBody"), ("plTabPast", "plPastBody"),
                          ("plTabBooth", "plBoothLogBody"),
                          ("plTabLyrics", "plLyricsBody")):
            t = self.html.split(f'id="{tab}"')[1][:200]
            self.assertIn(f'aria-controls="{body}"', t, tab)
            b = self.html.split(f'id="{body}"')[1][:200]
            self.assertIn('role="tabpanel"', b, body)
            self.assertIn(f'aria-labelledby="{tab}"', b, body)

    def test_the_tablist_keeps_its_arrows_from_the_swipe(self):
        keys = self.js.split(".pltabs[role=\"tablist\"]")[1][:900]
        self.assertIn("e.stopPropagation()", keys)
        self.assertIn("'Home'", keys)
        swipe = self.js.split("The keyboard's swipe")[1][:600]
        self.assertIn("t.closest('[role=\"tablist\"]')", swipe)

    def test_only_the_picked_tab_is_in_the_tab_order(self):
        paint = self.js.split("function paintQueueTabs")[1][:3000]
        self.assertIn("btn.tabIndex = face === name ? 0 : -1", paint)


class TestTheServiceWorkerStaysOutOfTheWay(unittest.TestCase):
    """A phone-in answered from a cache is not a phone-in.

    sw.js is the one file here that can break the app without breaking the
    page: it sits between the widget and the server and can go on doing so
    long after anyone remembers installing it. A cached /live paints a DJ who
    went off air hours ago; a cached /token mints nothing. So the list of
    paths it refuses to touch is a contract, not a preference — it is checked
    here because the widget has no runner of its own to check it.
    """

    @classmethod
    def setUpClass(cls):
        cls.sw = (REPO / "web-widget" / "sw.js").read_text(encoding="utf-8")
        cls.index = (REPO / "web-widget" / "index.html").read_text(encoding="utf-8")
        cls.call_js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")

    def test_nothing_live_is_ever_cached(self):
        # /live and /token are the two that would be actively wrong. /panel is
        # here because the operator's surface is not part of the installed app
        # and has no business in its cache.
        for path in ("/live", "/token", "/call-ended", "/panel", "/settings"):
            with self.subTest(path=path):
                self.assertIn(
                    f"'{path}'", self.sw,
                    f"{path} is not in the worker's never-touch list — it "
                    "would be answered from a cache")

    def test_only_the_home_page_becomes_the_offline_shell(self):
        # /panel.html and /embed-test.html are served by the same add_static
        # and are not in NEVER, so the navigate branch used to write
        # whichever same-origin page was opened LAST under the '/' key. Open
        # the operator's page once in the profile that carries the installed
        # app, and the app came up wearing the settings form with no signal
        # (2026-09-17).
        nav = self.sw.split("req.mode === 'navigate'")[1].split("\n    return;")[0]
        self.assertIn("url.pathname === '/'", nav,
                      "the navigate branch caches any same-origin page "
                      "under the '/' key again")
        self.assertIn("res.ok && home", nav,
                      "the put is not gated on the home page")
        self.assertIn("home ?", nav,
                      "the offline fallback still answers '/' for every "
                      "navigation — a page an older worker cached would go "
                      "on being served as the app")

    def test_the_cache_name_moved_with_the_rule(self):
        # Changing WHAT is cached without changing the cache name leaves
        # every installed copy answering out of the old entries — here, the
        # wrong page still sitting under '/'.
        # v5 (review, 2026-11-28, B13): the trim below, and the bump that
        # throws away the tagged copies built up before it.
        self.assertIn("const CACHE = 'talkwave-v5';", self.sw,
                      "the offline-shell rule changed and the cache name "
                      "did not, so an installed app keeps the old '/'")

    def test_a_new_tag_lets_the_old_one_go(self):
        # Every release's call.js?v=… sat beside the last, under one cache
        # name, for the life of the install (review, 2026-11-28, B13).
        tagged = self.sw.split("url.searchParams.has('v')) {")[1][:500]
        self.assertIn("trimOlder(c, url)", tagged)
        trim = self.sw.split("async function trimOlder")[1][:400]
        self.assertIn("ku.pathname === url.pathname", trim)
        self.assertIn("ku.search !== url.search", trim)

    def test_the_worker_only_installs_on_the_real_page(self):
        # An embed on somebody else's site installing a worker for this origin
        # is a surprise nobody asked for, and it outlives the frame.
        self.assertIn("!framed", self.call_js.split("serviceWorker'")[1][:400])

    def test_the_page_is_actually_installable(self):
        # Each of these is individually load-bearing: no manifest and the
        # browser never offers to install; no apple-touch-icon and iOS puts a
        # screenshot on the home screen instead of the icon.
        for needle in ('rel="manifest"', "apple-touch-icon",
                       'name="theme-color"', "viewport-fit=cover"):
            with self.subTest(needle=needle):
                self.assertIn(needle, self.index)

    def test_the_manifest_is_valid_json_and_points_at_real_icons(self):
        import json

        m = json.loads((REPO / "web-widget" / "manifest.webmanifest").read_text(
            encoding="utf-8"))
        self.assertEqual(m["start_url"], "/")
        self.assertTrue(m["icons"], "a manifest with no icons is not installable")
        for icon in m["icons"]:
            with self.subTest(icon=icon["src"]):
                self.assertTrue(
                    (REPO / "web-widget" / icon["src"].lstrip("/")).is_file(),
                    f"{icon['src']} is in the manifest but not in web-widget/")
        # Maskable is the one that stops Android drawing a white ring around
        # the icon, and it is easy to drop in a refactor because nothing
        # visibly breaks on any other platform.
        self.assertIn("maskable", [i.get("purpose") for i in m["icons"]])

    def test_the_offline_shell_is_what_the_page_actually_loads(self):
        # sw.js precaches a hand-written list, and the page's own <link> and
        # <script> tags are the truth — the same reason api/widget.py tags
        # assets by reading the page rather than from a list of names. The
        # two drifted once: skins.css was added to the page at 0.99.2 and
        # never to the shell, so an installed app opened with no signal came
        # up without the sheet that carries the operator's skin (2026-09-17).
        import re

        shell = re.search(r"const SHELL = \[(.*?)\];", self.sw, re.S)
        self.assertIsNotNone(shell, "sw.js has no SHELL list to pin")
        in_shell = set(re.findall(r"'(/[^']*)'", shell.group(1)))
        loads = {"/" + a for a in re.findall(
            r'(?:src|href)="/([\w.-]+\.(?:js|css))"', self.index)}
        self.assertTrue(loads, "index.html loads no local script or sheet?")
        missing = sorted(loads - in_shell)
        self.assertEqual(
            missing, [],
            "loaded by index.html but missing from sw.js's offline shell — "
            "the installed app opens without it when there is no signal: "
            "%r" % (missing,))
        self.assertIn("/", in_shell, "the page itself must be in the shell")


class TestThePreviewCannotDisagreeWithTheCard(unittest.TestCase):
    """The panel's preview resolves the look through the same code a caller
    does.

    The alternative was the panel working out in JavaScript which corner
    controls appear, which lines each surface paints and what the Call button
    says — three rules that already exist in api/live.py. Two copies agree
    until one of them changes, and a preview that is quietly wrong about the
    thing you opened it to check is worse than no preview at all.
    """

    def test_live_and_the_preview_answer_from_one_function(self):
        from api import live as api_live

        cfg = dict(settings_store.load())
        look = api_live.look_payload(cfg, "Francesca")
        for key in ("controls", "embedControls", "card", "embedCard",
                    "avatarStyle", "speakerDefault", "callLabel", "theme"):
            with self.subTest(key=key):
                self.assertIn(key, look)

    def test_the_real_live_payload_is_built_from_it(self):
        # Spread into the payload rather than restated. If someone ever
        # re-inlines these keys, /live and the preview can drift apart again.
        src = (AGENT_WORKER / "api" / "live.py").read_text(encoding="utf-8")
        self.assertIn("**look_payload(cfg", src)

    def test_a_patch_changes_the_answer_without_saving_anything(self):
        from api import live as api_live

        cfg = dict(settings_store.load())
        cfg["avatar_style"] = "square"
        self.assertEqual(api_live.look_payload(cfg)["avatarStyle"], "square")
        # And the stored config is untouched — the handler copies before it
        # updates, so a preview can never become a save by accident.
        self.assertNotEqual(settings_store.load().get("avatar_style"), "square")

    def test_the_preview_frame_is_inert(self):
        # It is a real call card inside the settings page. Pressing Call in it
        # would ring the actual DJ from inside the settings form.
        call_js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        self.assertIn("!room && !previewMode", call_js)

    def test_a_preview_message_is_same_origin_only(self):
        # It can change what the card OFFERS, unlike swtv:theme which is
        # colour. A station page embedding the widget must never be able to
        # send it.
        call_js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        block = call_js.split("swtv:preview")[1][:400]
        self.assertIn("e.origin !== location.origin", block)
        self.assertIn("!previewMode", block)


class TestTheCallerCanChooseWhichWayOut(unittest.TestCase):
    """A live microphone puts the phone into its voice-call audio session,
    which routes to the earpiece — so music playing out loud goes private the
    moment the DJ answers. Wrong for a radio phone-in someone is listening to
    in a car.

    There is no one API for this and iOS Safari publishes none at all, so the
    button is the half that always works. What is guarded here is that the
    default is a setting, that it reaches the widget, and that the button is
    hidden rather than dead where nothing can move the audio.
    """

    def test_the_default_reaches_the_widget(self):
        from api import live as api_live

        self.assertTrue(api_live.look_payload({"default_to_speaker": True})
                        ["speakerDefault"])
        self.assertFalse(api_live.look_payload({"default_to_speaker": False})
                         ["speakerDefault"])

    def test_loudspeaker_is_the_default(self):
        # A phone-in is not a private call. Changing this changes what every
        # existing deployment does on the next call, so it is pinned.
        self.assertTrue(settings_store.FIELDS["default_to_speaker"][1])

    def test_the_widget_reads_it(self):
        call_js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        self.assertIn("d.speakerDefault !== false", call_js)

    def test_the_button_is_offered_on_a_phone_and_nowhere_else(self):
        # A laptop has no earpiece for the audio to be moved to, and in an
        # embed a row of call-handling buttons is furniture the host page did
        # not ask for. A control that provably cannot do anything is also
        # worse than no control: the caller presses it, nothing happens, and
        # they conclude the call is broken rather than that their browser is
        # old.
        call_js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        self.assertIn("b.hidden = !offerSpeakerButton()", call_js)
        block = call_js.split("function offerSpeakerButton()")[1][:220]
        self.assertIn("!framed", block)
        self.assertIn("pointer: coarse", block)

    def test_an_embed_on_a_phone_still_gets_the_loudspeaker(self):
        # Whether the platform can be ASKED and whether this surface shows a
        # BUTTON are two questions. An embed on a phone has exactly the same
        # earpiece problem — it just does not get a control for it.
        call_js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        route = call_js.split("async function routeAudio(")[1][:700]
        self.assertNotIn("offerSpeakerButton", route)
        self.assertNotIn("framed", route)

    def test_the_button_needs_a_device_not_just_a_function(self):
        # Chrome on Android ships setSinkId while the Android platform
        # cannot re-route an individual stream, and it lists no audiooutput
        # devices — so a button drawn off function existence alone sat dead
        # on the operator's phone (2026-08-17). The offer rides a probe of
        # what the device list actually contains — and a route needs TWO
        # ends: a lone unnamed "default" output satisfied the first probe
        # and put the dead button back on the operator's PWA (2026-08-18),
        # where the press found no earpiece to name and "did nothing to
        # toggle". The probe runs again once the mic permission lands,
        # because that is when device labels become readable at all.
        call_js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        block = call_js.split("function offerSpeakerButton()")[1][:220]
        self.assertIn("canRoute === true", block)
        probe = call_js.split("async function probeRouting()")[1][:700]
        self.assertIn("audiooutput", probe)
        self.assertIn(".length >= 2", probe)
        after_mic = call_js.split("setMicrophoneEnabled(true)")[1][:500]
        self.assertIn("probeRouting()", after_mic)

    def test_a_refused_route_does_not_relabel_the_button(self):
        # The label follows the AUDIO: flipping it on a refused route is the
        # button claiming the sound moved when it did not.
        call_js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        route = call_js.split("async function routeAudio(")[1]
        route = route[:route.index("\n  }")]
        self.assertIn("if (moved) onSpeaker = want", route)

    def test_wanting_the_loudspeaker_does_not_ask_for_play_and_record(self):
        # The Audio Session spec says play-and-record is the type that may be
        # routed to the receiver. Asking for it while wanting the speaker is
        # the exact bug this whole thing exists to fix, and it reads as
        # correct — it is the "I am on a call" type.
        call_js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        block = call_js.split("navigator.audioSession.type =")[1][:120]
        self.assertIn("'playback' : 'play-and-record'", block)


class TestTheStatusChipDescribesTheCallNotTheSDK(unittest.TestCase):
    """What the chip says is for the caller, not for whoever is debugging.

    "On air" sat on a card whose header already reads ON AIR NOW, so it read
    as the station's state — which does not change during a call — rather than
    as the reason the DJ has stopped talking. And before the DJ has said a
    word, "Thinking" and "Connecting" describe machinery: from the caller's
    end everything up to first speech is one thing, a phone ringing somewhere.

    There is no JS test harness in this repo (see web-widget/CLAUDE.md), so
    this is a text check. It cannot prove the logic runs; it can stop the
    wording being reverted by accident, which is what it is for.
    """

    def setUp(self):
        self.js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")

    def test_the_on_air_hold_says_working_the_booth(self):
        self.assertIn("onair: 'Working the booth'", self.js)

    def test_everything_before_first_speech_says_reaching_the_booth(self):
        self.assertIn("Reaching the booth", self.js)
        self.assertIn("djHasSpoken", self.js)

    def test_the_ringing_latch_is_cleared_at_both_ends_of_a_call(self):
        # Three writes: the declaration, the reset when a call starts, and the
        # reset in endCall. Missing the second means a second call never
        # rings; missing the third leaves the chip mid-call after the line has
        # dropped. Counted rather than parsed — there is no JS harness here —
        # so the number is stated with what it is made of.
        self.assertEqual(self.js.count("djHasSpoken = false"), 3)
        self.assertIn("let djOnAir = false, lastAgentState = 'idle', djHasSpoken = false;",
                      self.js)
        self.assertIn("djOnAir = false; djHasSpoken = false;", self.js)   # endCall

    def test_a_call_whose_audio_never_came_up_is_not_called_ended(self):
        # A media path that never establishes fires Disconnected a beat BEFORE
        # connect() rejects, so the echo painted "Call ended" and the catch
        # found the call over and never said "no audio path" — every desktop
        # call from the operator's own wifi, 2026-10-01. Until setup finishes
        # the echo defers to the catch, and ends the call itself only if no
        # rejection follows (or a setup that never threw would hang the card).
        start = self.js.index("room.on(LivekitClient.RoomEvent.Disconnected")
        handler = self.js[start:start + 300]
        self.assertIn("if (settled) { endCall(true); return; }", handler)
        self.assertIn("setTimeout(() => { if (myGen === callGen) endCall(true); }",
                      handler)
        # Settled only once the whole setup has run — the mic, the note, the
        # waiting line — because a publish can fail after connect() resolved.
        self.assertLess(self.js.index("Connected — waiting for the DJ", start),
                        self.js.index("settled = true;", start))
        self.assertIn("'Reached the studio, but no audio path — try mobile data'",
                      self.js)


class TestTheCallButtonSaysWhatTheOperatorChose(unittest.TestCase):
    """The label is resolved server-side so the two surfaces cannot drift, and
    so "use the DJ's name" follows the live roster without the widget knowing
    the rule."""

    def test_the_default_is_unchanged(self):
        from api import live as api_live

        self.assertEqual(api_live.call_button_label({}, "Francesca"),
                         "Call the DJ")

    def test_a_typed_label_wins_over_the_default(self):
        from api import live as api_live

        self.assertEqual(
            api_live.call_button_label({"call_button_mode": "custom",
                                        "call_button_label": "Ring the booth"},
                                       "Francesca"),
            "Ring the booth")

    def test_the_name_replaces_the_typed_label(self):
        # They are alternatives, not layers. They used to be a checkbox beside
        # a text box, where ticking the box left whatever you had typed sitting
        # in an enabled field that no longer did anything. One picker now, so
        # there is nothing left to quietly combine.
        from api import live as api_live

        self.assertEqual(
            api_live.call_button_label(
                {"call_button_mode": "name",
                 "call_button_label": "Ring the booth"},
                "Francesca"),
            "Call Francesca")

    def test_a_missing_name_falls_back_rather_than_saying_call(self):
        # "Call " with nothing after it is worse than the generic label, and
        # the persona name is genuinely absent when nobody is on air.
        from api import live as api_live

        self.assertEqual(
            api_live.call_button_label({"call_button_mode": "name"}, ""),
            "Call the DJ")

    def test_a_typed_label_does_nothing_unless_it_was_chosen(self):
        # The text survives switching the picker back to the default, so it is
        # still there if you switch back. It must not paint the button while
        # something else is selected.
        from api import live as api_live

        self.assertEqual(
            api_live.call_button_label({"call_button_mode": "default",
                                        "call_button_label": "Ring the booth"},
                                       "Francesca"),
            "Call the DJ")


class TestTheCallButtonSurvivesTheUpgrade(unittest.TestCase):
    """An upgrade may never change what a caller sees.

    `call_button_uses_name` became one option of `call_button_mode` in
    0.9.115. Without a migration every operator who had set either half of the
    old pair would have silently reverted to "Call the DJ" — and would have
    found out from somebody looking at the card, which is the same class of
    failure as a setting that does nothing.
    """

    def test_the_old_checkbox_becomes_the_name_option(self):
        import settings as settings_store

        self.assertEqual(
            settings_store._migrate({"call_button_uses_name": True})
            .get("call_button_mode"), "name")

    def test_an_old_typed_label_becomes_the_custom_option(self):
        import settings as settings_store

        self.assertEqual(
            settings_store._migrate({"call_button_label": "Ring the booth"})
            .get("call_button_mode"), "custom")

    def test_an_old_file_with_neither_set_stays_on_the_default(self):
        import settings as settings_store

        self.assertNotIn(
            "call_button_mode",
            settings_store._migrate({"call_button_uses_name": False,
                                     "call_button_label": ""}))

    def test_a_new_file_is_left_alone(self):
        # The legacy keys can survive in a file written before the upgrade.
        # Once the operator has chosen explicitly, that choice wins.
        import settings as settings_store

        self.assertEqual(
            settings_store._migrate({"call_button_mode": "default",
                                     "call_button_uses_name": True})
            .get("call_button_mode"), "default")


class TestTheStationsOwnColoursReachTheCard(unittest.TestCase):
    """"The station's own colours" is a translation, and it happens here.

    The station names its palette --bg / --ink / --accent; the widget names it
    --pine / --alpenglow / --coral, and neither is going to change — the
    station's names are what its own player is written against, and the
    widget's are what HOST-STYLE-GUIDE publishes for host pages. So there is
    one map, in one direction, and this is what stops it going stale.
    """

    THEMES = {
        "effective": "vinyl",
        "active": "signal",
        "themes": [
            {"id": "signal", "name": "Signal", "mode": "dark",
             "tokens": {"--bg": "#000000", "--accent": "#00ff00"}},
            {"id": "vinyl", "name": "Vinyl", "mode": "light",
             "tokens": {
                 "--bg": "#efe4cf", "--surface": "#f7efdf", "--ink": "#2a1a10",
                 "--muted": "#8a6f55", "--accent": "oklch(0.62 0.16 70)",
                 "--display-font": "instrument-serif",
             }},
        ],
    }

    def test_the_on_air_show_beats_the_station_default(self):
        # `effective` is the station's own answer to "what should a client
        # paint right now", and a show's own themeId outranks the station
        # picker while it is on air. Painting `active` would leave the call
        # card in the station's colours next to a player that had moved.
        from api import live as api_live

        self.assertEqual(api_live.station_palette(self.THEMES)["id"], "vinyl")

    def test_tokens_arrive_under_this_widgets_names(self):
        from api import live as api_live

        tokens = api_live.station_palette(self.THEMES)["tokens"]
        self.assertEqual(tokens["--pine"], "#efe4cf")
        self.assertEqual(tokens["--granite"], "#f7efdf")
        self.assertEqual(tokens["--alpenglow"], "#2a1a10")
        self.assertEqual(tokens["--sage"], "#8a6f55")
        self.assertEqual(tokens["--coral"], "oklch(0.62 0.16 70)")

    def test_a_failed_first_poll_does_not_cost_the_page_its_first_paint(self):
        # The operator's configured theme is applied by the FIRST /live read
        # and by nothing else — along with the skin, the door order, the
        # theme glyph, the music handoff, the abilities read and the
        # player's auto-open, which all hang off the same flag. `first` used
        # to be `!live`, and refreshLive's own catch sets `live = {}` on a
        # real outage: a page whose first poll failed could never answer it
        # true again, so every one of those ran NEVER, and the card wore the
        # default theme and door order until a reload (2026-09-17).
        call_js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        self.assertNotIn("const first = !live;", call_js)
        self.assertIn("const first = !lastLiveAt;", call_js)
        # And the order is the whole of it: lastLiveAt is written only by a
        # GOOD poll, so reading it after the write answers false on the very
        # first one.
        body = call_js.split("async function refreshLive")[1]
        self.assertLess(body.index("const first = !lastLiveAt;"),
                        body.index("lastLiveAt = Date.now();"),
                        "the stamp is written before `first` reads it, so "
                        "the first good poll is not the first paint")

    def test_nothing_the_widget_does_not_name_comes_through(self):
        # The station's set includes fonts. This widget ships no font files
        # and makes no third-party request for one, so a --display-font
        # arriving from a theme must not become a font-family the browser
        # then goes looking for.
        from api import live as api_live

        tokens = api_live.station_palette(self.THEMES)["tokens"]
        self.assertNotIn("--display-font", tokens)
        for name in tokens:
            self.assertIn(name, set(api_live._STATION_TOKENS.values()))

    def test_the_mode_comes_across(self):
        # It decides the handful of tokens the station has no counterpart for
        # — the green that means the line is open, the shadow — and what the
        # browser paints its own scrollbars in.
        from api import live as api_live

        self.assertEqual(api_live.station_palette(self.THEMES)["mode"], "light")

    def test_a_value_that_is_not_a_colour_is_dropped(self):
        # These are written straight into inline style on :root. A station is
        # trusted and can still be misconfigured, and a token that poisons
        # every embed's stylesheet is not a failure anyone traces to a theme.
        from api import live as api_live

        out = api_live.station_palette({
            "effective": "x",
            "themes": [{"id": "x", "mode": "dark", "tokens": {
                "--bg": "#101010",
                "--ink": "red; } body { display: none } .x {",
                "--accent": "<script>",
            }}],
        })
        self.assertEqual(out["tokens"], {"--pine": "#101010"})

    def test_a_station_that_says_nothing_useful_gets_no_palette(self):
        # The card still has to paint. Falling back to the neutral base is the
        # honest answer for a station that will not say what colour it is.
        from api import live as api_live

        self.assertIsNone(api_live.station_palette({}))
        self.assertIsNone(api_live.station_palette({"effective": "gone", "themes": []}))
        self.assertIsNone(api_live.station_palette(
            {"effective": "x", "themes": [{"id": "x", "tokens": {}}]}))

    def test_the_toggle_stays_while_the_station_is_painting(self):
        # It used to be dropped, because the palette's inline tokens outrank
        # every data-theme rule and the toggle would visibly do nothing. The
        # operator who chose station colours reported the toggle "not
        # surfacing" as a bug — so the widget now clears the inline tokens on
        # toggle (shared.js) and the control works instead of being hidden.
        from api import live as api_live

        cfg = {"show_theme_toggle": True, "embed_theme_toggle": True,
               "widget_theme": "station"}
        self.assertTrue(api_live.corner_controls(cfg)["theme"])
        self.assertTrue(api_live.corner_controls(cfg, embed=True)["theme"])
        # The widget's half of the bargain: the toggle must clear the inline
        # tokens, or it is back to flipping an attribute nothing responds to.
        shared = (REPO / "web-widget" / "shared.js").read_text(encoding="utf-8")
        self.assertIn("removeProperty", shared)
        # And the poll must not re-apply the palette over an explicit
        # choice — the viewer's stored pick (including 'station' itself, a
        # viewer option since the cycle) is applied first and returns.
        call_js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        fn = call_js.split("function applyConfiguredTheme")[1][:700]
        self.assertIn("store.getItem('callinTheme')", fn)
        self.assertIn("applyThemeChoice(stored)", fn)


class TestSoundPacks(unittest.TestCase):
    """Bundled sound assets: a pack is a folder, not a code change.

    The tier that did not exist before — uploads worked and synthesis worked,
    so shipping a default ring meant writing oscillator code in the widget.
    """

    def setUp(self):
        import sounds

        self.sounds = sounds
        self._real_dir = sounds.ASSETS_DIR
        self.tmp = Path(tempfile.mkdtemp())
        sounds.ASSETS_DIR = self.tmp

    def tearDown(self):
        self.sounds.ASSETS_DIR = self._real_dir
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _pack(self, name: str, files=(), label: str | None = None) -> Path:
        folder = self.tmp / name
        folder.mkdir(parents=True, exist_ok=True)
        for f in files:
            (folder / f).write_bytes(b"not really audio")
        if label:
            (folder / "label.txt").write_text(label, encoding="utf-8")
        return folder

    def test_with_no_assets_at_all_nothing_changes(self):
        # The product has always worked with zero audio files and must keep
        # doing so: every sound resolves to "", which the widget synthesizes.
        self.assertEqual(self.sounds.asset_url("classic", "ring"), "")
        self.assertEqual(self.sounds.assets_for("classic"), {})
        self.assertEqual(
            sorted(p for p, _ in self.sounds.packs()),
            sorted(self.sounds.SYNTHESIZED))

    def test_a_new_folder_becomes_a_new_pack(self):
        self._pack("vintage", ["ring.mp3"])
        self.assertIn(("vintage", "Vintage"), self.sounds.packs())
        self.assertEqual(
            self.sounds.asset_url("vintage", "ring"), "/pack-sounds/vintage/ring.mp3")

    def test_a_pack_can_name_itself(self):
        self._pack("old-bell", ["ring.mp3"], label="Old Bell — 1950s exchange")
        self.assertIn(("old-bell", "Old Bell — 1950s exchange"), self.sounds.packs())

    def test_a_folder_name_without_a_label_is_tidied(self):
        self._pack("old-bell", ["ring.mp3"])
        self.assertIn(("old-bell", "Old Bell"), self.sounds.packs())

    def test_the_shelf_folder_is_not_offered_as_a_pack(self):
        # assets/sounds/library is the SHELF's home; it once leaked into the
        # Sound set dropdown as a "Library" pack whose every sound silently
        # fell back to Exchange.
        (self.tmp / "library").mkdir()
        (self.tmp / "library" / "clip.wav").write_bytes(b"")
        self.assertNotIn("library", [p for p, _ in self.sounds.packs()])

    def test_every_synthesized_pack_has_a_browser_voice(self):
        # The dropdown offers what sounds.SYNTHESIZED lists, but the BROWSER
        # synthesizes from shared.js's PACKS — an id in one and not the other
        # is a Sound set that falls back to Exchange without saying so
        # (shared.js: `PACKS[soundConfig.pack] || PACKS.classic`).
        js = widget_js()["shared.js"]
        for pid in self.sounds.SYNTHESIZED:
            with self.subTest(pack=pid):
                self.assertIn(f"{pid}: {{", js)

    def test_a_partial_pack_only_covers_what_it_ships(self):
        # One file is a valid pack; everything else stays synthesized.
        self._pack("sparse", ["ring.mp3"])
        self.assertEqual(self.sounds.assets_for("sparse"), {"ring": "/pack-sounds/sparse/ring.mp3"})
        self.assertEqual(self.sounds.asset_url("sparse", "hangup"), "")

    def test_a_folder_named_after_a_builtin_supplies_files_for_it(self):
        # Not a new pack — the curated label is kept and only the one sound
        # is replaced.
        self._pack("classic", ["ring.mp3"])
        ids = [p for p, _ in self.sounds.packs()]
        self.assertEqual(ids.count("classic"), 1)
        self.assertIn(("classic", self.sounds.SYNTHESIZED["classic"]), self.sounds.packs())
        self.assertEqual(self.sounds.asset_url("classic", "ring"), "/pack-sounds/classic/ring.mp3")
        self.assertEqual(self.sounds.asset_url("classic", "pickup"), "")

    def test_mp3_wins_when_a_pack_ships_several_encodings(self):
        # Every browser plays mp3; ogg and friends are less reliable.
        self._pack("multi", ["ring.ogg", "ring.mp3", "ring.wav"])
        self.assertEqual(self.sounds.asset_url("multi", "ring"), "/pack-sounds/multi/ring.mp3")

    def test_a_pack_name_cannot_escape_the_assets_directory(self):
        for evil in ("../../etc", "..", "a/b", ""):
            with self.subTest(pack=evil):
                self.assertIsNone(self.sounds.file_for(evil, "ring"))

    def test_only_the_five_known_sounds_resolve(self):
        self._pack("vintage", ["ring.mp3", "voicemail.mp3"])
        self.assertIsNone(self.sounds.file_for("vintage", "voicemail"))

    def test_the_panel_dropdown_reads_packs_from_disk(self):
        # settings.schema_payload is what the panel builds its Sound set
        # dropdown from — a new folder has to reach it with no code change.
        self._pack("vintage", ["ring.mp3"])
        choices = settings_store.schema_payload()["fields"]["sound_pack"]["choices"]
        self.assertIn(["vintage", "Vintage"], [list(c) for c in choices])


class TestTheCardOnlyOffersDoorsTheTierOpens(_TempStores):
    """The mint has always refused a door above the caller's tier; the card
    offered it anyway and the refusal was a dead end — the operator, signed
    out on their own phone, armed ON AIR and got "This line can't put callers
    on the air" with no path to the code, several times in one evening
    (2026-08-18, rooms callin-o-*). /live now carries per-caller verdicts
    (onAirCalls.mine, voicemailMine, chatMine) computed per request, so the
    widget keeps an unreachable door off the card; the sign-in chip is the
    climb."""

    def setUp(self):
        super().setUp()
        import admin_auth
        from pathlib import Path
        self._old_auth = admin_auth.AUTH_PATH
        admin_auth.AUTH_PATH = Path(self._tmp.name) / "admin-auth.json"

    def tearDown(self):
        import admin_auth
        admin_auth.AUTH_PATH = self._old_auth
        super().tearDown()

    def _live_for(self, key="", payload=None):
        from api.live import _for_this_caller

        headers = {"X-Call-Key": key} if key else {}
        req = types.SimpleNamespace(headers=headers, remote="9.9.9.9")
        return _for_this_caller(req, payload if payload is not None else {
            "canAsk": {}, "askTiers": {},
            "onAirCalls": {"offered": True, "calls": True,
                           "voicemail": True, "tier": "guest"},
        })

    def test_a_stranger_is_not_offered_a_guest_only_air_door(self):
        import admin_auth

        admin_auth.set_guest_password("guest99")
        # The guest lane has to exist for the code to climb into — same
        # reason the climb test opens it (the 0.10.80 admin-only default).
        settings_store.save({"front_access": "guest",
                             "allow_on_air": "guest",
                             "allow_voicemail": "open"})
        stranger = self._live_for()
        self.assertFalse(stranger["onAirCalls"]["mine"])
        self.assertTrue(stranger["voicemailMine"])
        # The same caller with the code IS offered it — the climb works.
        self.assertTrue(self._live_for("guest99")["onAirCalls"]["mine"])

    def test_the_verdicts_ride_even_with_the_help_switched_off(self):
        # _for_this_caller returns early when the ask list is off (canAsk
        # None). The verdicts must be computed BEFORE that return, or a
        # deployment with the help button off silently loses the door gating
        # — the exact shape of setting that ships unreachable.
        settings_store.save({"allow_on_air": "admin"})
        out = self._live_for(payload={"canAsk": None,
                                      "onAirCalls": {"calls": True}})
        self.assertFalse(out["onAirCalls"]["mine"])

    def test_the_shared_payload_is_not_scribbled_on(self):
        # /live's payload is cached across every caller for thirty seconds;
        # the verdict is one caller's. Writing it into the nested dict would
        # hand caller A's answer to caller B.
        settings_store.save({"allow_on_air": "admin"})
        payload = {"canAsk": None, "onAirCalls": {"calls": True}}
        self._live_for(payload=payload)
        self.assertNotIn("mine", payload["onAirCalls"])


class TestSigningInClimbsTheTier(_TempStores):
    """A caller on an open line can hold a guest code or the admin password to
    unlock the commands the operator gated above `anyone`. The server resolves
    the tier from X-Call-Key on /live and says whether there is a tier left to
    climb to (`signinAvailable`) — the chip only appears when signing in would
    actually change something."""

    def setUp(self):
        super().setUp()
        # admin_auth keeps its store path in a module global read once from the
        # env — point it at THIS test's temp dir so the guest/admin codes one
        # test sets can't leak into the next (the store is otherwise shared for
        # the whole run, and "no codes set" then reads whatever ran before).
        import admin_auth
        from pathlib import Path
        self._old_auth = admin_auth.AUTH_PATH
        admin_auth.AUTH_PATH = Path(self._tmp.name) / "admin-auth.json"

    def tearDown(self):
        import admin_auth
        admin_auth.AUTH_PATH = self._old_auth
        super().tearDown()

    def _live_for(self, key=""):
        from api.live import _for_this_caller

        headers = {"X-Call-Key": key} if key else {}
        req = types.SimpleNamespace(headers=headers, remote="9.9.9.9")
        payload = {
            "canAsk": {"allow_announcements": False},
            "askTiers": {"allow_announcements": "guest", "allow_requests": "open"},
        }
        return _for_this_caller(req, payload)

    def test_no_higher_tier_no_offer(self):
        # No codes set: signing in could reach nothing, so it is never offered.
        out = self._live_for()
        self.assertFalse(out["signinAvailable"])
        self.assertEqual(out["callerTier"], "open")

    def test_a_stranger_is_offered_the_climb_and_a_code_makes_it(self):
        import admin_auth
        import settings as settings_store

        admin_auth.set_guest_password("guest99")
        # The admin-only default (0.10.80) has no guest lane to climb into —
        # this test is about the climb, so open the guest door.
        settings_store.save({"front_access": "guest"})
        # A stranger sees the offer and cannot announce...
        stranger = self._live_for()
        self.assertTrue(stranger["signinAvailable"])
        self.assertFalse(stranger["canAsk"]["allow_announcements"])
        # ...the guest code climbs them and unlocks it.
        guest = self._live_for("guest99")
        self.assertEqual(guest["callerTier"], "guest")
        self.assertTrue(guest["canAsk"]["allow_announcements"])

    def test_the_top_tier_is_never_offered_the_climb(self):
        import admin_auth

        from api import auth as api_auth
        admin_auth.set_password("adminpass123")
        # caller_tier reads the admin key; an admin has nowhere to climb.
        out = self._live_for("adminpass123")
        self.assertEqual(out["callerTier"], "admin")
        self.assertFalse(out["signinAvailable"])

    def test_an_open_line_still_offers_the_guest_climb(self):
        # The door and the tier are two questions (operator, 2026-08-15). From
        # 0.10.66 to 0.97.0 an open line refused to elevate a code-holder, so
        # the card could not offer a climb that the permissions matrix could
        # not describe either. A stranger on an open line with a code set is
        # exactly who "Sign in for more" is for.
        import admin_auth

        admin_auth.set_guest_password("guest99")
        settings_store.save({"front_access": "open"})
        self.assertTrue(self._live_for()["signinAvailable"])
        self.assertEqual(self._live_for("guest99")["callerTier"], "guest")

    def test_an_admin_only_line_offers_no_guest_climb(self):
        # The one mode where the code still does not elevate: nobody arrives
        # under admin at all, so a guest tier reached by side door would be one
        # the door does not admit. The admin password stays a door, so setting
        # one restores the offer.
        import admin_auth

        admin_auth.set_guest_password("guest99")
        settings_store.save({"front_access": "admin"})
        self.assertFalse(self._live_for()["signinAvailable"])
        self.assertEqual(self._live_for("guest99")["callerTier"], "open")
        admin_auth.set_password("adminpass123")
        self.assertTrue(self._live_for()["signinAvailable"])


class TestTheFinderIsNotAUsernameField(unittest.TestCase):
    """A password manager paired the panel's password box with the masthead
    finder as its "username" and autofilled it — which engaged the search
    results view and read as the page chips being broken (operator-reported,
    0.10.68). Two defences, both pinned: the vendor opt-out attributes in the
    markup, and the discard of any fill that arrives without focus."""

    def test_the_markup_asks_every_manager_to_skip_it(self):
        html = (REPO / "web-widget" / "panel.html").read_text(encoding="utf-8")
        i = html.index('id="settingsSearch"')
        tag = html[html.rindex("<input", 0, i):html.index("/>", i) + 2]
        for attr in ("data-1p-ignore", "data-bwignore",
                     'data-lpignore="true"', 'data-form-type="other"',
                     'autocomplete="off"'):
            self.assertIn(attr, tag, f"the finder lost {attr}")

    def test_an_unfocused_fill_is_discarded(self):
        js = (REPO / "web-widget" / "panel.js").read_text(encoding="utf-8")
        # The guard has to live in the finder's own handler, not merely
        # somewhere in a 5000-line file — but "within N characters of the
        # binder" is a measurement of how long the function happens to be,
        # and 0.98.22 broke this test by growing it, with the guard still
        # sitting right there in oninput. Read to the END of the IIFE instead.
        start = js.index("bindSettingsSearch")
        end = js.index("})();", start)
        self.assertIn("document.activeElement !== box", js[start:end],
                      "the finder must discard a fill that arrives without "
                      "focus — autofill does not listen to attributes alone")


class TestTheCallPageOffersFirstRunSetup(_TempStores):
    """Until an admin password exists the whole box is open to whoever walks
    up — so the FIRST page anyone reaches says it and takes one (operator's
    ask, 0.10.72 era). /live carries needsSetup per-request; the banner never
    shows in an embed, and the flag goes false forever once a hash exists."""

    def setUp(self):
        super().setUp()
        import admin_auth
        from pathlib import Path
        self._old_auth = admin_auth.AUTH_PATH
        admin_auth.AUTH_PATH = Path(self._tmp.name) / "admin-auth.json"
        self._old_key = os.environ.pop("CALLIN_ADMIN_KEY", None)

    def tearDown(self):
        import admin_auth
        admin_auth.AUTH_PATH = self._old_auth
        if self._old_key is not None:
            os.environ["CALLIN_ADMIN_KEY"] = self._old_key
        super().tearDown()

    def _live(self):
        from api.live import _for_this_caller

        req = types.SimpleNamespace(headers={}, remote="9.9.9.9")
        return _for_this_caller(req, {"canAsk": {}, "askTiers": {}})

    def test_an_unconfigured_box_asks_and_a_configured_one_never_does(self):
        import admin_auth

        self.assertTrue(self._live()["needsSetup"])
        admin_auth.set_password("hunter2hunter2")
        self.assertFalse(self._live()["needsSetup"])

    def test_the_env_break_glass_counts_as_configured(self):
        # ADMIN_KEY is read from the environment once, at boot — which is
        # when an operator sets it — so the test patches the module constant
        # rather than pretending the env can change under a running process.
        from api import auth as api_auth

        old = api_auth.ADMIN_KEY
        api_auth.ADMIN_KEY = "operator-break-glass"
        try:
            self.assertFalse(self._live()["needsSetup"])
        finally:
            api_auth.ADMIN_KEY = old

    def test_the_banner_exists_and_stays_out_of_embeds(self):
        html = (REPO / "web-widget" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="setupNudge"', html)
        js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        self.assertIn("!framed && !!(d && d.needsSetup)", js,
                      "the setup ask must be gated out of embeds — a host "
                      "page's visitors are not the operator")


class TestNoStyleUsesAnUndefinedToken(unittest.TestCase):
    """The chat text box shipped invisible because its CSS used tokens that do
    not exist (--field, --ink, --soft-border): `var(--field)` with no --field
    defined resolves to nothing, so the input rendered transparent and
    borderless on a transparent card. A whole feature was unusable and green.

    This reads style.css the way a browser would: every `var(--x)` must name a
    custom property that is DEFINED somewhere in the sheet. It would have
    failed the moment that input was written."""

    def test_the_quiet_label_grey_reads_on_every_surface(self):
        # --sage-dim carries the small labels — YOU, DJ, JUST PLAYED, UNTIL…
        # — and sat at 3.3-3.9:1 in both default themes, under the 4.5:1 floor
        # for text that size (design review, 2026-10-02). Computed from the
        # sheet's own palettes, so a later tweak that slips under fails here.
        import re

        css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")

        def lum(hexv):
            chans = []
            for i in (0, 2, 4):
                c = int(hexv[i:i + 2], 16) / 255
                chans.append(c / 12.92 if c <= 0.04045
                             else ((c + 0.055) / 1.055) ** 2.4)
            return 0.2126 * chans[0] + 0.7152 * chans[1] + 0.0722 * chans[2]

        def ratio(a, b):
            hi, lo = sorted((lum(a), lum(b)), reverse=True)
            return (hi + 0.05) / (lo + 0.05)

        palettes = 0
        for m in re.finditer(r"--sage-dim:\s*#([0-9a-fA-F]{6})", css):
            block = css[css.rfind("{", 0, m.start()):css.find("}", m.end())]
            tokens = dict(re.findall(r"--([a-z-]+):\s*#([0-9a-fA-F]{6})", block))
            for ground in ("pine", "granite", "granite-hi"):
                self.assertIn(ground, tokens, "a palette without its grounds")
                self.assertGreaterEqual(
                    ratio(m.group(1), tokens[ground]), 4.5,
                    f"--sage-dim #{m.group(1)} on --{ground} #{tokens[ground]}")
            palettes += 1
        self.assertEqual(palettes, 4, "the dark and light palettes, both copies")

    def test_every_var_reference_is_defined(self):
        import re

        # panel.css loads AFTER style.css on the panel page, so its var()
        # references may resolve against either sheet — but style.css must
        # stand alone (the call page never loads panel.css).
        css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        panel = (REPO / "web-widget" / "panel.css").read_text(encoding="utf-8")
        for name, sheet, defs in (("style.css", css, css),
                                  ("panel.css", panel, css + panel)):
            defined = set(re.findall(r"(--[a-z0-9-]+)\s*:", defs,
                                     re.IGNORECASE))
            used = set(re.findall(r"var\(\s*(--[a-z0-9-]+)", sheet,
                                  re.IGNORECASE))
            # A var() may carry its own fallback — `var(--x, #fff)` — which
            # is legitimately defined-or-fallback; strip those.
            with_fallback = set(re.findall(
                r"var\(\s*(--[a-z0-9-]+)\s*,", sheet, re.IGNORECASE))
            missing = sorted((used - defined) - with_fallback)
            self.assertEqual(
                missing, [],
                "these CSS custom properties are used via var() but defined "
                f"nowhere reachable from {name} — they render as nothing: "
                f"{missing}")


class TestThePanelStylesStayOffTheCallPage(unittest.TestCase):
    """The 0.99.2 cut: ~3,200 panel-only lines left style.css after its own
    header's '193 panel-only lines' claim had drifted seventeen-fold, with
    every caller and embed downloading, parsing and matching none of it.
    These hold the cut in both directions — the panel's styling stays in
    panel.css, and panel.css never reaches a caller."""

    def test_style_css_carries_no_panel_scoping(self):
        css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        self.assertNotIn(
            "body.panelpage", css,
            "panel-page scoping is back in the shared sheet — the cut "
            "leaked backwards; it belongs in panel.css")

    def test_the_panel_page_loads_the_panel_sheet_after_the_shared_one(self):
        html = (REPO / "web-widget" / "panel.html").read_text(encoding="utf-8")
        self.assertIn('href="/panel.css"', html)
        self.assertLess(html.index('href="/style.css"'),
                        html.index('href="/panel.css"'),
                        "panel.css must load after style.css — the cascade "
                        "is shared base, then the operator's page")

    def test_no_caller_surface_references_the_panel_sheet(self):
        for name in ("index.html", "embed.js", "call.js", "shared.js",
                     "sw.js"):
            src = (REPO / "web-widget" / name).read_text(encoding="utf-8")
            self.assertNotIn("panel.css", src,
                             f"{name} references the operator's stylesheet "
                             "— a caller would download the panel again")


class TestTheCardIsOnlyEverInOneMode(unittest.TestCase):
    """Opening the text line used to leave the call's meters, its push-to-talk
    bar and the Call/Message doors all on screen under the input row: the card
    grew to ~525px and the place to type was buried among controls for a call
    nobody was on, with the input itself invisible (it inherited .rig's
    reserved-hidden visibility). All operator-reported. The card now carries a
    data-mode and the stylesheet shows only that mode's controls. These pin the
    pieces that made the regression possible."""

    @classmethod
    def setUpClass(cls):
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        cls.call_js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        cls.index = (REPO / "web-widget" / "index.html").read_text(encoding="utf-8")

    def test_chat_mode_hides_every_call_control(self):
        import re

        # The bands that made the card huge in chat: if any stops being
        # hidden in chat mode, the input is back among controls for a call.
        # .staterow is not one of them any more — the chips moved into the
        # identity row, which chat mode keeps.
        for band in (".meters", ".talkrow", ".actionrow"):
            self.assertRegex(
                self.css,
                r'\.card\[data-mode="chat"\][^{]*' + re.escape(band),
                f"chat mode no longer hides {band} — the text line will show "
                "the call's controls again")

    def test_voicemail_keeps_the_bar_but_drops_speaker_and_mute(self):
        import re

        # Voicemail is push-to-talk (operator's ask), so the talk bar stays —
        # hiding the whole row left a "MIC OFF" card with nothing to hold. What
        # a recording does NOT need is Speaker and Mute (no DJ audio to route,
        # the bar is already the mic), and the DJ meter and volume (nothing is
        # playing back). Those are hidden; the row and the caller's own YOU
        # meter remain.
        self.assertNotRegex(
            self.css,
            r'\.card\[data-mode="voicemail"\]\s+\.talkrow\s*\{[^}]*display:\s*none',
            "voicemail must NOT hide the whole talk bar — that is the MIC-OFF "
            "regression with no control to hold")
        for hidden in ("#spkBtn", "#muteBtn", ".meters .dj", ".meters .vol"):
            self.assertRegex(
                self.css,
                r'\.card\[data-mode="voicemail"\][^}]*' + re.escape(hidden),
                f"voicemail should hide {hidden} — it has no use on a recording")

    def test_the_chat_input_declares_its_own_visibility(self):
        # The input lives in .rig, which is reserved-hidden between calls; the
        # text line is the ONE control meaningful off a call, so its row must
        # override that or it ships present-but-invisible — the exact bug.
        self.assertRegex(
            self.css,
            r'\.rig\s*>\s*\.chatrow\s*\{[^}]*visibility:\s*visible',
            "the chat input row no longer overrides .rig's hidden visibility — "
            "the text box will be invisible again")

    def test_each_state_switches_the_mode(self):
        # One switch drives the CSS: openChat -> chat, startCall -> call or
        # voicemail, and the idle paths back to idle. Miss one and that state
        # keeps the previous mode's controls.
        self.assertIn("setCardMode('chat')", self.call_js)
        self.assertIn("setCardMode(asVoicemail ? 'voicemail' : 'call')", self.call_js)
        self.assertIn("setCardMode('idle')", self.call_js)

    def test_the_card_starts_in_idle_mode(self):
        # First paint has no JS-set mode yet; the markup declares idle so the
        # chat/voicemail hide-rules have something to key against from load.
        self.assertRegex(self.index, r'data-mode="idle"')

    def test_one_footprint_whatever_the_entrance(self):
        # A caller who calls, leaves a message or texts meets the SAME object at
        # the same size — an embed must not jar or resize between modes. The
        # working area (.rig) is a flex column with a consistent min-height, and
        # the transcript flexes to fill it, so chat's fewer control bands become
        # more transcript rather than a shorter card.
        self.assertRegex(
            self.css,
            r'\.rig \{[^}]*display:\s*flex[^}]*flex-direction:\s*column',
            "the rig must be a flex column so the transcript can flex to fill")
        # This used to also require a min-height on the working area. The
        # player redesign buys the footprint at the card instead — fixed size,
        # every band flex:none, one elastic box — so a reserved height on the
        # rig is a second answer to the same question.
        self.assertRegex(
            self.css, r'\n  \.linebox \{[^}]*flex:\s*1',
            "the line box must absorb the working area's spare room")
        self.assertRegex(
            self.css, r'\n  \.linebox \{[^}]*min-height:\s*0',
            "without min-height:0 a flex child refuses to shrink below its "
            "content and the card grows after all")

    def test_a_refused_call_returns_the_card_to_idle(self):
        # The card flips to .oncall + Hang up the instant Call/Voicemail is
        # pressed (no ringing phase), so a 429/401 refusal MUST undo that or the
        # card sits on Hang up over an engaged-tone message (tester-caught).
        # 2200, not 1400: the 403 branch grew its way-to-the-code fix
        # (openSignin + the comment saying why) and pushed the idle reset
        # deeper into the block it has always been in.
        js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        refusal = js.split("res.status === 429 || res.status === 401", 1)[1][:2200]
        self.assertIn("classList.remove('oncall')", refusal)
        self.assertIn("setCardMode('idle')", refusal)
        self.assertIn("hangBtn.hidden = true", refusal)


class TestEveryDoorReadsForItself(unittest.TestCase):
    """The single button_style (words / emoji / both for the whole row) could
    not say "Call worded, the two secondary doors as bare icons", which is what
    a tight embed wants. It is six switches now — a word tick and an icon tick
    per feature — carried on /live, with the widget falling back to the word if
    a door is left with neither so a button is never blank. The icon is a line
    drawing in the button's own ink, not an emoji glyph the theme cannot
    touch."""

    def test_live_carries_each_doors_two_switches(self):
        from api import live as api_live

        payload = api_live.look_payload({
            "call_show_words": True, "call_show_emoji": False,
            "vm_show_words": False, "vm_show_emoji": True,
            "chat_show_words": True, "chat_show_emoji": True,
        })
        self.assertTrue(payload["callShowWords"])
        self.assertFalse(payload["callShowEmoji"])
        self.assertFalse(payload["vmShowWords"])
        self.assertTrue(payload["vmShowEmoji"])
        self.assertTrue(payload["chatShowWords"])
        self.assertTrue(payload["chatShowEmoji"])

    def test_words_are_on_by_default_for_every_door(self):
        # The 0.10.80 default reading (operator's fresh-install review):
        # Call keeps its word — the card's one promise — and the two
        # secondary doors sit beside it as drawn icons.
        self.assertTrue(settings_store.FIELDS["call_show_words"][1])
        self.assertFalse(settings_store.FIELDS["call_show_emoji"][1])
        for f in ("vm_show_words", "chat_show_words"):
            self.assertFalse(settings_store.FIELDS[f][1], f"{f} should default off")
        for f in ("vm_show_emoji", "chat_show_emoji"):
            self.assertTrue(settings_store.FIELDS[f][1], f"{f} should default on")

    def test_a_door_left_with_neither_falls_back_to_its_word(self):
        # showParts is the widget's guard: both switches off must not blank the
        # button. An embed that turned both off should still be usable.
        call_js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        self.assertIn("if (!words && !emoji) words = true", call_js)

    def test_an_icon_only_door_still_has_a_name(self):
        # The two defaults above ship Text and Voicemail as BARE ICONS, and
        # setBtn clears the button's text before painting one. The glyph is
        # aria-hidden on purpose, so what was left had no accessible name at
        # all: read off the deployment 2026-08-16, chatBtn and vmBtn had no
        # text, no aria-label, no title and no SVG title — two of the three
        # ways into this product announced to a screen reader as "button".
        # Not a configuration anyone chose; it is what a fresh install does.
        call_js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        self.assertIn("el.setAttribute('aria-label', text)", call_js,
                      "setBtn must name the door it just painted")

    def test_the_icon_is_a_currentColor_line_drawing(self):
        # An emoji glyph is a colour block the theme cannot touch (a yellow
        # phone on a slate card); the icon inherits the button's ink instead.
        call_js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        self.assertIn('stroke="currentColor"', call_js)
        self.assertIn("BTN_ICONS", call_js)

    def test_the_old_single_button_style_is_fully_gone(self):
        # A half-migration — the select removed but the field or the /live key
        # left behind — is how a setting ends up reachable from nowhere. None
        # of the three may mention it.
        self.assertNotIn("button_style", settings_store.FIELDS)
        call_js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        self.assertNotIn("buttonStyle", call_js)
        panel_html = (REPO / "web-widget" / "panel.html").read_text(encoding="utf-8")
        self.assertNotIn('id="button_style"', panel_html)


class TestTheDoorsShareTheRowEvenly(unittest.TestCase):
    """The idle doors size to their CONTENT: a WORDED door takes the slack so
    its label fits, an ICON-ONLY door hugs its glyph and gives that room up.
    Equal thirds was wrong when the doors differ — "Call Danny Boy" clipped
    while two bare icons sat at the same width (operator-reported from an
    embed). A hidden door still gives up its width entirely (the :not([hidden])
    guard), which is what kept the row honest in the first place."""

    @classmethod
    def setUpClass(cls):
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")

    def test_worded_doors_take_the_slack(self):
        # flex-basis auto + grow: a worded door widens to fit its label.
        self.assertRegex(
            self.css,
            r'\.actionrow #callBtn:not\(\.ringing\)[^{]*\{[^}]*flex:\s*1 1 auto',
            "a worded door must grow to fit its label")

    def test_an_icon_only_door_hugs_its_icon(self):
        # An icon-only door does not grow — it must not eat the space a worded
        # door beside it needs.
        self.assertRegex(
            self.css,
            r'\.actionrow #callBtn\.icononly[^{]*\{[^}]*flex:\s*0 1 auto',
            "an icon-only door must hug its icon (flex-grow 0)")

    def test_a_hidden_door_gives_up_its_width(self):
        # The display rule must be guarded so a hidden door is display:none,
        # not a full-width invisible box stealing the row.
        self.assertIn("#callBtn:not([hidden])", self.css)
        self.assertIn("#vmBtn:not([hidden])", self.css)


class TestTheLockedPanelShowsNothingButTheGate(unittest.TestCase):
    """A password-protected /settings used to render the whole DASHBOARD — The
    Line on/off, the call / voicemail / text switches, what's on air — to anyone
    who could reach the URL, before they logged in. That is station state a
    stranger has no business reading. The panel starts LOCKED and, while locked,
    shows nothing but the way-back bar and the login gate."""

    @classmethod
    def setUpClass(cls):
        cls.html = (REPO / "web-widget" / "panel.html").read_text(encoding="utf-8")
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        cls.js = (REPO / "web-widget" / "panel.js").read_text(encoding="utf-8")

    def test_the_panel_starts_locked(self):
        # Locked from load so a protected panel never flashes its dashboard
        # before the 401 lands.
        self.assertRegex(self.html, r'id="panel"[^>]*class="[^"]*\blocked\b'
                                    r'|class="[^"]*\blocked\b[^"]*"[^>]*id="panel"')

    def test_locked_hides_everything_but_the_bar_and_the_gate(self):
        # The comprehensive rule — hides every direct child except the panelbar
        # and the gate — so a new section can't leak by being forgotten.
        self.assertRegex(
            self.css,
            r'#panel\.locked\s*>\s*\*:not\(\.panelbar\):not\(#loginGate\)'
            r'\s*\{[^}]*display:\s*none',
            "the locked panel must hide all children but the bar and the gate")

    def test_a_real_payload_drops_the_curtain(self):
        # loadSettings success removes .locked — otherwise an already-authed
        # operator's panel would stay behind the starts-locked curtain forever.
        self.assertIn("classList.remove('locked')", self.js)


class TestTheTextLineIsShapedForTyping(unittest.TestCase):
    """The input box gets its own full row with Close/Send beneath, not the
    old [Close][input][Send] where the box was squeezed into the middle third
    and the two buttons towered over the message (operator-reported: "the input
    box should be a full row, those buttons are too large"). And the terminal
    control is on the card from the instant a call/voicemail is initiated — no
    button phasing through Ringing -> Answering while the caller waits."""

    @classmethod
    def setUpClass(cls):
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        cls.js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")

    def test_the_input_takes_its_own_row(self):
        # 100% basis on the input is what drops the buttons to the next line.
        self.assertRegex(
            self.css, r'\.chatrow input\s*\{[^}]*flex:\s*1 1 100%',
            "the chat input must span the row (flex-basis 100%) so Close/Send "
            "fall beneath it rather than squeezing it into the middle")

    def test_close_and_send_are_the_one_control_height(self):
        # One height for every button and input on a surface. The card used to
        # carry four (44 / 52 / 31 / 26), which is what made a row of controls
        # read as three unrelated things.
        self.assertRegex(
            self.css, r'\.chatrow button\s*\{[^}]*height:\s*var\(--control-h\)')

    def test_the_end_control_is_there_from_the_press(self):
        # startCall shows Hang up / End message and flips to .oncall BEFORE it
        # awaits the token — the state chip carries "Reaching the booth", so
        # the button never has to phase through Ringing -> Answering.
        start = self.js.split("async function startCall(", 1)[1]
        start = start.split("await fetch('/token'", 1)[0]
        self.assertIn("hangBtn.hidden = false", start)
        self.assertIn("'oncall'", start)
        self.assertIn("End message", start)   # voicemail's terminal label


class TestTheAskMenuOffersEveryPermission(unittest.TestCase):
    """The "What can I ask?" popup is built from ASKS in shared.js, and a
    caller permission with no example there is a capability the operator
    switched on that no caller is ever told about — takeover and skip both
    shipped that way once (the NEVER list even claimed a caller could never
    skip, three sections below the switch that lets them). This pins the menu
    to the permission set: every TIERED permission a caller can hold must
    have at least one ASKS entry, so a new gated tool cannot ship invisible."""

    def test_every_tiered_permission_has_an_ask(self):
        import re

        src = (REPO / "web-widget" / "shared.js").read_text(encoding="utf-8")
        needs = set(re.findall(r"need:\s*'([a-z_]+)'", src))
        for perm in settings_store.TIERED_PERMISSIONS:
            # allow_chat is the MODE (the surface itself), not something a
            # caller asks the DJ to do — it has no ask, by design.
            if perm == "allow_chat":
                continue
            self.assertIn(
                perm, needs,
                f"{perm} is a caller permission with no example in the "
                '"What can I ask?" menu — a capability nobody is told about')


class TestPushToTalkIsPerSurfaceAndOnByDefault(unittest.TestCase):
    """The bar is the caller's microphone, and whether it exists is the
    operator's per-surface answer, carried on /live like the corner controls.
    On by default since 0.10.9 — an open mic feeds the DJ the caller's whole
    room, and a beta tester's fresh install read the old default as broken
    (mic hot from pickup, a spacebar that did nothing). Open-mic is the
    opt-out now, per surface."""

    def test_defaults_on_on_both_surfaces(self):
        # The declared default itself, not a hand-built cfg — look_payload only
        # reflects what it is handed, so handing it {} would test nothing.
        self.assertTrue(settings_store.FIELDS["show_push_to_talk"][1])
        self.assertTrue(settings_store.FIELDS["embed_push_to_talk"][1])

    def test_each_surface_is_answered_separately(self):
        from api import live as api_live

        payload = api_live.look_payload(
            {"show_push_to_talk": True, "embed_push_to_talk": False})
        self.assertTrue(payload["ptt"])
        self.assertFalse(payload["embedPtt"])

    def test_the_widget_reads_both_keys(self):
        # The same drift trap as the corner controls: a key renamed on one
        # side silently loses the feature rather than raising anything.
        call_js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        self.assertIn("d.embedPtt : d.ptt", call_js)

    def test_the_mic_starts_closed_on_a_ptt_call(self):
        # Enabled first (that is the permission prompt and the track), then
        # closed straight away — a caller on a push-to-talk line whose mic
        # opens hot has been betrayed by the one promise the bar makes.
        # UNLESS they already pressed the bar during the ring: a latch made
        # early is a decision, and the post-connect close stomping it is how
        # a lit bar ended up muted on a real call.
        call_js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        # 1500, up from 1200: the speaker probe's re-run sits between the
        # permission and the PTT close since 0.98; the pin is about order.
        start = call_js.split("await room.connect(url, token);")[1][:1500]
        self.assertIn("setMicrophoneEnabled(true)", start)
        self.assertIn("setMicOpen(false)", start)
        self.assertIn("!pttOpen", start)

    def test_mic_switches_are_serialized_and_verified(self):
        # Concurrent setMicrophoneEnabled calls resolve in whatever order the
        # SDK pleases; the reported failure was a lit bar over a muted mic.
        # One queue driving toward the LATEST intent, and a reconcile that
        # tells the CALLER when the hardware still disagrees.
        call_js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        self.assertIn("micOp = micOp.then", call_js)
        self.assertIn("pub.isMuted", call_js)
        self.assertIn("tap the bar again", call_js)

    def test_the_quiet_caller_nudge_knows_about_the_bar(self):
        # "Check your microphone" to somebody deliberately holding it closed
        # reads as the DJ not knowing its own phone. The ladder moved to
        # call/clocks.py at 0.10.146 with the rest of the timer-driven turns.
        source = (AGENT_WORKER / "call" / "clocks.py").read_text(encoding="utf-8")
        self.assertIn("push to talk", source)
        self.assertIn("show_push_to_talk", source)

    def test_the_hold_bar_owns_its_touch_on_mobile(self):
        # A held touch on mobile only stayed engaged ~1s: `touch-action:
        # manipulation` let the browser claim the gesture for scrolling and
        # fire pointercancel mid-hold, and the release handler shut the mic.
        # The bar must take the WHOLE gesture (touch-action:none) and block the
        # long-press callout that cancels the pointer the same way.
        css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        pttbar = css.split(".card .pttbar {", 1)[1].split("}")[0]
        self.assertIn("touch-action: none", pttbar)
        self.assertNotIn("touch-action: manipulation", pttbar)
        self.assertIn("-webkit-touch-callout: none", pttbar)
        # And the context menu (the other way a long press cancels the hold) is
        # swallowed on the bar.
        js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        self.assertIn("'contextmenu'", js)


class TestAHostThemeIsADefaultNotADecree(unittest.TestCase):
    """The operator embedded the widget on their own station page with
    data-theme="dark" and then reported the theme toggle missing: pinning the
    starting look and confiscating the control were one lever. They are two
    now — data-theme seeds the widget, data-lock-theme is the decree."""

    @classmethod
    def setUpClass(cls):
        cls.embed = (REPO / "web-widget" / "embed.js").read_text(encoding="utf-8")
        cls.shared = (REPO / "web-widget" / "shared.js").read_text(encoding="utf-8")

    def test_embed_sends_the_soft_param_by_default(self):
        self.assertIn('"&themeDefault="', self.embed)
        self.assertIn('data-lock-theme', self.embed)

    def test_only_a_real_force_hides_the_toggle(self):
        # themeForcedByHost keys on ?theme= alone; a default must leave the
        # toggle wired up.
        self.assertIn("themeForcedByHost = !!params.get('theme')", self.shared)
        self.assertIn("|| themeDefault", self.shared)

    def test_the_dj_show_line_cannot_dress_the_ticker(self):
        # "show" is both the DJ-show line's class and the ticker's visibility
        # class. The bare `.show` selector dressed every lit transcript line
        # as a bold uppercase micro-label — seen on a real embed. Scoped now,
        # and this pins it scoped.
        css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        import re

        bare = [m for m in re.finditer(r"(?m)^\s*\.show\s*[,{]", css)]
        self.assertEqual([], bare,
                         "a bare .show selector will restyle the lit ticker")


class TestTheStubAnswersWhatTheWidgetAsksFor(unittest.TestCase):
    """A path the widget fetches must be answered by the dev stub, or be
    listed here as a known gap with a reason.

    tools/panel_dev_server.py is the only backend the browser harness has, and
    an unknown path there is a 404 with nothing on screen to say so. That is
    how /player/abilities hid: the widget had fetched it since the operator
    side of the player landed, the stub never learned, and the harness drove a
    card whose skip, un-heart and command buttons could not appear — so the
    press-everything sweep could not reach them and the fault that WAS there
    (three controls painting while hidden) went unmeasured for two weeks
    (2026-09-17).

    The list below is a BASELINE to shrink, not a target. Each entry is a path
    the harness therefore cannot drive; adding a fixture and deleting the line
    is always the better move than adding a line.
    """

    # path -> why the stub does not answer it yet
    KNOWN_GAPS = {
        "/auth/guest": "the guest-code gate; the stub opens the line instead",
        "/auth/password": "the panel's own sign-in, which the stub has no "
                          "password for",
        "/calls/": "one call record by id — the stub serves the list only",
        "/player/booth-log": "the player's booth tab reads the station's "
                             "48-hour action log",
        "/player/command": "operator mode runs a real chat turn through the "
                           "DJ's brain",
        "/prompt": "the assembled system prompt, which needs a station",
        "/settings/secrets": "the key store's status; the stub has no secrets",
        "/settings/sounds/": "one uploaded clip by name; the stub serves the"
                             " shelf and the category write, not the file",
        "/test/admin": "a station-credentials probe",
        "/vm-greeting": "a rendered greeting clip",
        "/voicemail/draft": "the studio's upload, which needs the mastering "
                            "chain",
        "/voicemail/draft/": "and its per-draft read",
    }

    def test_every_path_the_widget_fetches_is_stubbed_or_listed(self):
        import re

        stub = (REPO / "tools" / "panel_dev_server.py").read_text(
            encoding="utf-8")
        served = {"/" + p.name
                  for p in (REPO / "web-widget").iterdir() if p.is_file()}
        js = chr(10).join(widget_js(exclude=()).values())
        fetched = set(re.findall(r"""fetch\(\s*['"`](/[^'"`?${]*)""", js))

        missing = sorted(
            p for p in fetched
            if p not in served
            and f'"{p}"' not in stub and f"'{p}'" not in stub
            and p not in self.KNOWN_GAPS)
        self.assertEqual(
            missing, [],
            "the widget fetches these and the dev stub answers 404, so the "
            "browser harness cannot drive whatever they feed. Add a fixture "
            "to tools/panel_dev_server.py, or add the path to KNOWN_GAPS "
            "with the reason: %r" % (missing,))

    def test_no_gap_is_listed_that_has_since_been_stubbed(self):
        # The list is a baseline to shrink; a row that outlived its gap would
        # quietly excuse the next real one.
        stub = (REPO / "tools" / "panel_dev_server.py").read_text(
            encoding="utf-8")
        stale = sorted(p for p in self.KNOWN_GAPS
                       if f'"{p}"' in stub or f"'{p}'" in stub)
        self.assertEqual(
            stale, [],
            "these are stubbed now — drop them from KNOWN_GAPS so the list "
            "keeps meaning something: %r" % (stale,))


class TestTheWidgetActuallyParses(unittest.TestCase):
    """Every .js in web-widget/, syntax-checked for real.

    0.9.128 shipped an unescaped apostrophe in one string literal in call.js.
    The whole IIFE died, every embed froze at "Checking…" with no height
    reporting, and 582 tests stayed green while it happened — the contract
    test READS these files but nothing ever PARSED one. `node --check` is
    that parse. CI's runner has node, so no broken widget reaches an image;
    locally the test skips if node is missing, and the talkwave-verify skill
    is the local backstop: load both pages, read the console.
    """

    def test_every_widget_script_parses(self):
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed here — CI enforces this check")
        for path in sorted((REPO / "web-widget").glob("*.js")):
            with self.subTest(script=path.name):
                proc = subprocess.run(
                    [node, "--check", str(path)],
                    capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(
                    0, proc.returncode,
                    f"{path.name} does not parse:\n{proc.stderr.strip()}",
                )


class TestTheListenersVolumeIsTheirOwn(unittest.TestCase):
    """The operator's default volume is a DEFAULT, not a rule the poll enforces.

    It was applied on every paintLive, and /live is polled every 20 seconds
    while the card is idle — so a listener who turned the music down in the
    station player watched it snap back to the configured level (100% out of
    the box) within the poll, again and again, for as long as they listened.
    A call was the only thing that stopped it, `room` being the only guard,
    which is why it only ever showed up while listening to music.

    Two things keep it a default: the seed runs only when the configured
    value CHANGES, so an operator's edit still reaches an open card, and
    never once this listener has moved a fader of their own.
    """

    def _seed(self, js):
        i = js.index("setSounds(d.sounds);")
        return js[i:js.index("paintListenChip();", i)]

    def test_the_poll_does_not_re_apply_the_default_every_time(self):
        seed = self._seed(widget_js()["call.js"])
        self.assertIn("cfgVolume !== lastCfgVolume", seed,
                      "the operator's default is re-applied on every poll — "
                      "a listener's own volume cannot survive 20 seconds")
        self.assertIn("volTouched", seed,
                      "nothing checks whether the listener set this volume "
                      "themselves")

    def test_both_faders_are_the_listeners_hand(self):
        js = widget_js()["call.js"]
        for fader in ("volSlider", "plVol"):
            with self.subTest(fader=fader):
                handler = js[js.index("$('%s').oninput" % fader):]
                handler = handler[:handler.index("};")]
                self.assertIn("volTouched = true", handler,
                              "%s moves the volume without claiming it, so "
                              "the next poll takes it back" % fader)

    def test_the_operators_own_preview_still_lands(self):
        seed = self._seed(widget_js()["call.js"])
        self.assertIn("previewMode", seed,
                      "the panel's preview of this very setting must apply "
                      "whatever the preview frame's fader has been doing")


class TestThePaletteTravelsForTheCycle(unittest.TestCase):
    """The theme control cycles light / dark / station colours / match the
    page, and the station stop only exists when /live carries the palette.
    It used to be resolved only when the OPERATOR chose station colours;
    re-gating it that way would silently drop the viewer's third stop on
    every deployment where the operator picked something else."""

    def test_the_palette_is_not_gated_on_the_operators_choice(self):
        live_py = (AGENT_WORKER / "api" / "live.py").read_text(encoding="utf-8")
        i = live_py.index("station_palette(await station.themes())")
        setup = live_py[:i].rsplit("palette = None", 1)[-1]
        self.assertNotIn("widget_theme", setup,
                         "palette resolution re-gated on the colour setting")

    def test_the_widget_only_offers_the_stop_when_it_exists(self):
        js = widget_js()["call.js"]
        options = js[js.index("function themeOptions"):]
        options = options[:options.index("\n  }")]
        self.assertIn("stationTheme", options)
        self.assertIn("tokens", options)


class TestAVoicemailOnlyLineHasOneDoor(unittest.TestCase):
    """The operator watched both failures on their live page: a voicemail-
    only card still offering "Call Francesca" (which can only ring out into
    a refusal), and that refusal's cleanup restoring the Call button by hand
    while forgetting the message button — one failed call left the card
    without its one working door until a reload."""

    @classmethod
    def setUpClass(cls):
        cls.js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")

    def test_the_idle_buttons_paint_from_one_place(self):
        self.assertIn("function paintIdleButtons", self.js)
        # The poll and the refusal path both use it — the refusal path
        # hand-restoring buttons is the exact bug.
        self.assertIn("if (!room) paintIdleButtons(d);", self.js)
        self.assertIn("paintIdleButtons(live || {})", self.js)

    def test_voicemail_only_hides_the_call_button(self):
        branch = self.js.split("vmOnly && vmButton")[1][:300]
        self.assertIn("callBtn.hidden = true", branch)

    def test_a_refused_call_resets_the_voicemail_flag(self):
        refusal = self.js.split("res.status === 429 || res.status === 401")[1]
        self.assertIn("vmCall = false", refusal[:1600])


class TestTheKillSwitchOutranksEveryDoor(unittest.TestCase):
    """The operator drew the hierarchy out loud: THE LINE is the master, and
    the two transmission modes hang off it. Paused, the card offers nothing
    — not even the machine — and says why in a sentence; the panel greys the
    two mode cards; both modes off is the same closed line reached the other
    way. The server half (a paused line refusing the voicemail mint) is
    pinned in test_voicemail."""

    @classmethod
    def setUpClass(cls):
        js = widget_js()
        cls.js = js["call.js"]
        cls.panel = js["panel.js"]

    def test_a_paused_or_all_off_line_paints_closed(self):
        # Anchored inside paintIdleButtons: a bare split matched the
        # DECLARATION (`let lineClosedNow = false`) instead of the
        # assignment, which this test only got to say once it was actually
        # registered in test_sidecar.
        painter = self.js.split("function paintIdleButtons")[1]
        closed = painter.split("lineClosedNow = ")[1][:140]
        self.assertIn("d.callsPaused", closed)
        self.assertIn("d.liveCalls === false && !machineOn", closed)
        branch = painter.split("if (lineClosedNow) {")[1][:500]
        self.assertIn("callBtn.disabled = true", branch)

    def test_the_closed_card_says_why_in_a_sentence(self):
        # "Line closed" alone left callers wondering whose fault it was.
        self.assertIn("The booth isn't taking calls at the moment", self.js)

    def test_a_paused_line_never_offers_the_machine(self):
        # ONE painter since the 2026-11-15 review: the off-air card hands its
        # doors to paintIdleButtons instead of keeping a copy of the rules, so
        # the kill switch is asked in one place for both.
        self.assertIn("machineOn && !lineClosedNow", self.js)
        off_air = self.js.split("function paintOffAir")[1]
        off_air = off_air[:off_air.index("function paintIdleButtons")]
        self.assertIn("if (!room) paintIdleButtons(d);", off_air)
        closed = self.js.split("function paintIdleButtons")[1].split(
            "lineClosedNow = ")[1][:140]
        self.assertIn("d.callsPaused", closed)

    def test_the_panel_greys_the_mode_cards_while_paused(self):
        self.assertIn("$(id).disabled = paused", self.panel)

    def test_the_card_section_carries_the_line_override_note(self):
        # The preview is a real card, so a paused line previews as closed —
        # the note is what stops that reading as the preview being broken.
        self.assertIn("previewLineNote", self.panel)


class TestTheLauncherIsAPhoneInThePocket(unittest.TestCase):
    """data-mode="launcher": a pill that opens the widget in a fixed panel.
    Two promises worth pinning: collapsing hides and never unmounts —
    tearing the frame down would hang up a live call — and the snippet
    builder writes its data- attributes on the DIV, where embed.js actually
    reads them (they shipped on the script tag once, silently doing
    nothing)."""

    def test_collapse_hides_and_never_unmounts(self):
        js = (REPO / "web-widget" / "embed.js").read_text(encoding="utf-8")
        self.assertIn("data-mode", js)
        close_fn = js.split("function close()")[1][:500]
        self.assertIn('display = "none"', close_fn)
        self.assertNotIn("remove()", close_fn)
        self.assertNotIn("iframe = null", close_fn)

    def test_the_snippet_attrs_land_on_the_div(self):
        pjs = (REPO / "web-widget" / "panel.js").read_text(encoding="utf-8")
        snippet = pjs.split("function paintEmbedSnippet")[1][:1200]
        self.assertIn("'<div id=\"subwave-callin\"' + attrs", snippet)


class TestTheEmbedIsJustTheCard(unittest.TestCase):
    """The 10px inset showed as a white ring on any host whose color-scheme
    the browser decided disagreed with ours — the frame's backdrop paints
    opaque and the inset frames the card in it. Edge to edge, square, the
    card IS the frame."""

    @classmethod
    def setUpClass(cls):
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")

    def test_no_inset_and_no_rounded_corners_in_a_frame(self):
        # Read the RULE, not a fixed slice of characters after it — a slice
        # measures comment length, so writing down why a declaration is there
        # could push the declaration out of the window and fail the test.
        block = self.css.split("body.compact {")[1].split("}")[0]
        self.assertIn("padding: 0", block)
        card = self.css.split("body.compact .card {")[1].split("}")[0]
        self.assertIn("border-radius: 0", card)

    def test_the_overlay_offset_carries_no_dead_inset(self):
        self.assertIn("body.overlay-up { padding-top: var(--overlay-px, 0px); }",
                      self.css)


class TestTheEffectHasADial(unittest.TestCase):
    """voice_effect_level, 0-100: the effect at full character down to a
    hint of radio. The caller's chain and the panel's Test with effect run
    the same interpolation — a preview at a different intensity than the
    call would be a lie."""

    def test_the_level_travels_with_the_effect(self):
        import settings as settings_store
        from api.live import look_payload

        # 60 since 0.10.4: full character on every effect read as a costume
        # party; 60 keeps the colour audible with the words in front.
        self.assertEqual(60, settings_store.FIELDS["voice_effect_level"][1])
        self.assertEqual(40, look_payload(
            {"voice_effect": "cb", "voice_effect_level": 40},
            "X")["voiceEffectLevel"])
        # Out-of-range values are clamped, not trusted.
        self.assertEqual(100, look_payload(
            {"voice_effect_level": 400}, "X")["voiceEffectLevel"])

    def test_both_ends_interpolate_the_same_way(self):
        call_js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        panel_js = (REPO / "web-widget" / "panel.js").read_text(encoding="utf-8")
        shared_maths = "lp + (16000 - spec.lp) * (1 - t)"
        self.assertIn(shared_maths, call_js)
        self.assertIn(shared_maths, panel_js)
        self.assertIn("voiceEffectLevel", call_js)


class TestThePanelReadsAtAGlance(unittest.TestCase):
    """Three operator reports in one sitting: matrix help doubled the page's
    height as a band per row; the section tags said "on" in the same grey as
    "off"; and the panel's theme control was a two-state toggle beside a
    card offering four stops."""

    @classmethod
    def setUpClass(cls):
        cls.js = (REPO / "web-widget" / "panel.js").read_text(encoding="utf-8")
        cls.css = ((REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
               + "\n"  # panel-subject tests read BOTH sheets since the 0.99.2 cut
               + (REPO / "web-widget" / "panel.css").read_text(encoding="utf-8"))

    def test_matrix_help_lives_in_the_label_cell(self):
        self.assertIn("'hint inlabel'", self.js)
        self.assertIn(".plabel .hint.inlabel", self.css)

    def test_the_tags_carry_their_state(self):
        self.assertIn("el.dataset.state", self.js)
        self.assertIn('.tag[data-state="on"]', self.css)
        self.assertIn('.tag[data-state="off"]', self.css)

    def test_the_dashboard_says_what_needs_doing(self):
        # 0.10.76: transmission shares the dashboard with a needs-attention
        # column, and the picker pins any page holding an item. The needs
        # derive from the SAME signals the tiles read (computeNeeds), so the
        # dashboard cannot disagree with itself.
        self.assertIn("function computeNeeds", self.js)
        self.assertIn("function paintNeeds", self.js)
        self.assertIn(".needrow", self.css)
        self.assertIn("a.attn::after", self.css)
        self.assertIn(".dashsplit", self.css)

    def test_the_panel_cycle_matches_the_cards(self):
        # Same four stops, same DRAWN icons, same stored key — two surfaces,
        # one mental model. 0.10.67 replaced the typed glyphs (the ☀ read as
        # a star, the station's ✳ as nothing at all) with one THEME_ICONS
        # table published by shared.js, so both cycles draw from it and
        # cannot drift.
        shared = (REPO / "web-widget" / "shared.js").read_text(encoding="utf-8")
        for key in ("light:", "dark:", "station:", "device:"):
            self.assertIn(key, shared.split("const THEME_ICONS")[1][:2000])
        for surface in (self.js,
                        (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")):
            self.assertIn("THEME_ICONS.station", surface)
            # The same stored KEY — that is what makes the two cycles one
            # mental model. HOW each surface reaches it differs by design
            # since 2026-09-17: the call page goes through Callin's storage
            # shim, because a blocked jar in a cross-site embed throws and
            # takes the whole widget down with it, while /settings is the
            # operator's own first-party page and reads the jar directly.
            self.assertIn("getItem('callinTheme')", surface)
        self.assertIn("panelThemeOptions", self.js)


class TestTheBeepIsPreviewableAndWavOnly(unittest.TestCase):
    """The beep's dropdown offered every upload, including the m4a the
    server can only ever turn into the tone — and there was no way to hear
    the default without placing a call."""

    def test_the_dropdown_filters_to_wav(self):
        # Anchored to the filter itself, not an occurrence count of the
        # slot name — a Play button added elsewhere once shifted the split.
        js = (REPO / "web-widget" / "panel-sounds.js").read_text(encoding="utf-8")
        i = js.index("const eligible = slot === 'vm_beep'")
        self.assertIn("\\.wav$", js[i:i + 200])

    def test_the_beep_is_previewable_from_its_card(self):
        # The per-moment test buttons became the ▶ on each slot card; the
        # beep's ▶ must still route through its OWN preview — its default is
        # synthesized server-side, and the browser sound engine can't play it.
        js = (REPO / "web-widget" / "panel-sounds.js").read_text(encoding="utf-8")
        self.assertIn("function previewBeep", js)
        play = js.split("play.onclick", 1)[1][:200]
        self.assertIn("previewBeep()", play)


class TestTheUrlRowsOnlyExistInUrlMode(unittest.TestCase):
    """Operator-reported from the deployed board: the .row skin sets its own
    display, an author display beats the UA's [hidden] rule, and all six URL
    rows sat fully visible under the slot cards — the whole sound section
    read as duplicated."""

    def test_the_hidden_attribute_wins_for_sloturl_rows(self):
        css = ((REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
               + "\n"  # panel-subject tests read BOTH sheets since the 0.99.2 cut
               + (REPO / "web-widget" / "panel.css").read_text(encoding="utf-8"))
        self.assertIn(".row.sloturl[hidden]", css)
        html = (REPO / "web-widget" / "panel.html").read_text(encoding="utf-8")
        # Every URL row ships hidden; paintSlotCards() is the only unhider.
        self.assertEqual(6, html.count('class="row sloturl" hidden'))


class TestTheStylesheetParsesToTheEnd(unittest.TestCase):
    """A single unclosed brace mid-file silently kills every rule after it —
    a duplicated selector line once dropped the whole compact block and the
    measuring rules, and the embed re-inflated to 896px with zero errors
    anywhere. Brace balance is a crude parser, but it catches exactly the
    editing accident that happened."""

    def test_braces_balance(self):
        for name in ("style.css", "panel.css"):
            css = (REPO / "web-widget" / name).read_text(encoding="utf-8")
            self.assertEqual(css.count("{"), css.count("}"),
                             f"{name} has unbalanced braces — every rule "
                             "after the break is silently dead in the browser")
        # The canary: the LAST load-bearing rule must still be reachable,
        # so a balanced-but-broken file still has to keep it intact.
        css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        self.assertIn("body.measuring", css)

    def test_no_comment_is_left_open_or_closed_twice(self):
        # The other half of the same accident, and the braces check cannot see
        # it: editing the prose above a rule left a `*/` in the middle of a
        # comment, so the tail of that comment became live CSS and the parser
        # ate the rule underneath it. Braces still balanced, 23 modules still
        # green, and .skinart was simply not in the browser's stylesheet
        # (2026-08-14, caught by looking at the page rather than the suite).
        for name in ("style.css", "skins.css", "panel.css"):
            css = (REPO / "web-widget" / name).read_text(encoding="utf-8")
            depth, i, faults = 0, 0, []
            while i < len(css):
                nxt_open, nxt_close = css.find("/*", i), css.find("*/", i)
                if nxt_open == -1 and nxt_close == -1:
                    break
                if nxt_open != -1 and (nxt_close == -1 or nxt_open < nxt_close):
                    if depth:
                        faults.append(("nested /*", css.count("\n", 0, nxt_open) + 1))
                    depth, i = 1, nxt_open + 2
                else:
                    if not depth:
                        faults.append(("stray */", css.count("\n", 0, nxt_close) + 1))
                    depth, i = 0, nxt_close + 2
            self.assertEqual(faults, [], f"{name}: comment faults at these lines "
                                         f"— the CSS after each one is not what "
                                         f"you think it is: {faults}")
            self.assertFalse(depth, f"{name} ends inside an unclosed comment")


# --- reading a stylesheet well enough to answer "which rule wins" ---------
#
# Written for TestHiddenActuallyHides below, which used to ask a much weaker
# question — does a `[hidden]` rule naming any of this element's classes
# exist ANYWHERE in the sheet — and passed four shipped faults because of it.
# Answering "does it WIN" needs three things a regex over the text cannot
# give: source order, specificity, and rules that are inside an @media block.


def _css_rules(*sheets: str) -> list[tuple[int, str, str, str]]:
    """(order, selector, body, enclosing at-rule) for every rule.

    Order runs across the sheets in the order the page loads them, because
    that is what decides a tie. Brace-aware rather than a split on "}": the
    split folds an @media opener into the selector of the rule inside it, so
    every display rule in a media query was invisible to the check below.
    """
    rules: list[tuple[int, str, str, str]] = []
    for sheet in sheets:
        text = re.sub(r"/\*.*?\*/", "", sheet, flags=re.S)
        buf, stack = "", []
        for ch in text:
            if ch == "{":
                stack.append(buf.strip())
                buf = ""
            elif ch == "}":
                sel = stack.pop() if stack else ""
                if sel and not sel.startswith("@"):
                    at = next((o for o in reversed(stack)
                               if o.startswith("@")), "")
                    rules.append((len(rules), sel, buf, at))
                buf = ""
            else:
                buf += ch
    return rules


def _specificity(sel: str) -> tuple[int, int, int]:
    """(ids, classes, elements) for one selector — close, not exact.

    Both sides of every comparison it is used for are class-based rules in
    the same stylesheet, so the approximation costs nothing that matters. The
    point is that a comparison HAPPENS.
    """
    ids = len(re.findall(r"#[\w-]+", sel))
    attrs = len(re.findall(r"\[[^\]]*\]", sel))
    rest = re.sub(r"\[[^\]]*\]", " ", sel)
    pseudo_els = len(re.findall(r"::[\w-]+", rest))
    rest = re.sub(r"::[\w-]+", " ", rest)
    # :not()/:is()/:has() take the specificity of what is inside them;
    # :where() takes none. Drop the wrappers, keep the contents.
    rest = re.sub(r":where\([^)]*\)", " ", rest)
    rest = re.sub(r":(?:not|is|has)\(", " ", rest).replace(")", " ")
    classes = len(re.findall(r"\.[\w-]+", rest))
    pseudo_cls = len(re.findall(r":[\w-]+", rest))
    tags = len(re.findall(r"(?:^|[\s>+~])[a-zA-Z][\w-]*", rest))
    return (ids, classes + attrs + pseudo_cls, tags + pseudo_els)


def _subjects(rules, declares, *, on_hidden: bool):
    """The rules whose SUBJECT could match a shipped-hidden element.

    Ancestor context is dropped from the match on both sides — over-matching
    is a spot rule somebody writes once, under-matching is another shipped
    ghost — but it still counts towards specificity, which is how the real
    cascade reads it.

    Each one comes back with the key that decides the cascade: `!important`
    first, then specificity, then source order.
    """
    out = []
    for order, sel, body, at in rules:
        decl = declares.search(body)
        if not decl:
            continue
        important = int("!important" in body[decl.end():decl.end() + 40])
        for one in sel.split(","):
            one = one.strip()
            if not one:
                continue
            compound = one.split()[-1].split(">")[-1]
            # A [hidden] rule answers only where it fires; any other rule
            # carrying [hidden] or a state pseudo-class is conditional on
            # something this check cannot see, so it proves nothing either
            # way.
            if ("[hidden]" in compound) != on_hidden:
                continue
            if not on_hidden and ":" in compound:
                continue
            tag = (re.match(r"([a-z][\w-]*)", compound) or [None, ""])[1]
            ident = (re.search(r"#([\w-]+)", compound) or [None, ""])[1]
            classes = frozenset(re.findall(r"\.([A-Za-z][\w-]*)", compound))
            # Nothing weaker than the UA's own `[hidden] {display:none}` can
            # un-hide anything, so a bare tag rule is not a show.
            if not on_hidden and not (classes or ident):
                continue
            key = (important,) + _specificity(one) + (order,)
            out.append((key, tag, ident, classes, one.strip(), at))
    return out


def _matching(subjects, tag, ident, classes):
    for key, sub_tag, sub_id, sub_classes, sel, at in subjects:
        if sub_tag and sub_tag != tag:
            continue
        if sub_id and sub_id != ident:
            continue
        if not sub_classes <= classes:
            continue
        yield key, sel, at


def _ships_hidden(html: str):
    """(tag, id, classes, the class attribute as written) per hidden element."""
    for m in re.finditer(r"<(\w+)([^>]*)>", html):
        tag, attrs = m.group(1), m.group(2)
        cls = re.search(r'class="([^"]+)"', attrs)
        # The ATTRIBUTE, not the word: class="avatar hidden" names a CSS
        # class that hides by rule, not the browser attribute.
        bare = attrs.replace(cls.group(0), "") if cls else attrs
        # NOT \b: a word boundary treats the dash in aria-hidden as one, so
        # every decorative element carrying aria-hidden="true" read as
        # shipping hidden and was reported unhideable. Latent until the first
        # one with a class rule behind it (.skinart, 0.10.139).
        if not re.search(r"(?<![-\w])hidden\b", bare):
            continue
        ident = re.search(r'id="([\w-]+)"', attrs)
        yield (tag, ident.group(1) if ident else "",
               frozenset(cls.group(1).split()) if cls else frozenset(),
               cls.group(1) if cls else "")


class TestHiddenActuallyHides(unittest.TestCase):
    """An author `display` beats the UA's [hidden] rule, and this codebase
    has now paid for that five separate times: .guestgate (spot-fixed long
    ago), the six URL rows sitting fully visible under the slot cards, the
    empty picker menu floating as a ghost box, the calls toolbar's latent
    copy of the same fault, and .facebar — which had a spot rule the whole
    time and lost to the landscape rail five classes to two, so a hidden
    face bar painted 56x390 down the side of a landscape phone (measured in
    the browser, 2026-09-17). Every element the markup ships hidden whose
    class also sets a display must carry a `.cls[hidden]` spot rule that
    WINS — found mechanically, so the sixth one cannot ship.

    All four got past the first version of this test, which asked whether a
    `[hidden]` rule naming any of the element's classes existed ANYWHERE in
    the sheet. That is not the question a browser asks. A spot rule only
    answers a display rule it actually BEATS — same subject, and then
    !important, specificity and source order in that order — and a rule
    inside an @media block, which the old text split could not even see,
    answers only inside that block. This version asks it that way.
    """

    # A display that is not `none`: a rule that would UN-hide.
    SHOWS = re.compile(r"display\s*:(?!\s*none\b)")
    # What answers one. `visibility: hidden` counts: .pill reserves its space
    # on purpose, and that is the accepted fix there.
    CLEARS = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden")

    def test_every_shipped_hidden_element_can_actually_hide(self):
        style = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        # panel.html loads panel.css AFTER style.css, so a display rule in
        # there wins every tie against one here — and the old check never
        # opened the file.
        panel = (REPO / "web-widget" / "panel.css").read_text(encoding="utf-8")

        unhideable = []
        for page, sheets in (("index.html", (style,)),
                             ("panel.html", (style, panel))):
            rules = _css_rules(*sheets)
            shows = _subjects(rules, self.SHOWS, on_hidden=False)
            hides = _subjects(rules, self.CLEARS, on_hidden=True)
            html = (REPO / "web-widget" / page).read_text(encoding="utf-8")
            for tag, ident, classes, written in _ships_hidden(html):
                for key, sel, at in _matching(shows, tag, ident, classes):
                    answered = [
                        h for h, _s, h_at in _matching(hides, tag, ident,
                                                       classes)
                        # A spot rule inside a media query answers a display
                        # rule inside the same one, and nothing else.
                        if h > key and (not h_at or h_at == at)
                    ]
                    if answered:
                        continue
                    where = f" (in {at})" if at else ""
                    unhideable.append(
                        f'{page}: <{tag} class="{written}"> is shown by '
                        f'`{sel}`{where}')

        self.assertEqual(
            [], sorted(set(unhideable)),
            "these ship hidden but a display rule beats the UA's [hidden] "
            "rule for them — add a `.cls[hidden]` spot rule that outranks the "
            f"rule named: {sorted(set(unhideable))}")


class TestTheCallerIsNotRescuedMidAnnouncement(_TempStores):
    """MAX_HOLD_MS was 20s, set when the worker's own ceiling was 90s. Both
    halves of that reasoning are gone — the unconfirmed ceiling is 15s since
    0.10.113 and a measured voice.end ends a hold on the spot — and what 20s
    did instead was fire in the middle of every normal on-air hold. Measured
    on a call 2026-08-13: 30.4s of speech, a 35.7s hold, and at 20s the caller
    was handed the microphone and told "the booth is taking a while up there"
    while the DJ still had fifteen seconds on the air. From the caller's seat
    that is the DJ coming back early, and it was the widget doing it.
    """

    def test_the_backstop_clears_a_real_announcement(self):
        import re

        from tests.support import REPO

        js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        m = re.search(r"const MAX_HOLD_MS = (\d+);", js)
        self.assertTrue(m, "MAX_HOLD_MS is gone or renamed")
        secs = int(m.group(1)) / 1000.0
        # The longest thing the DJ can legitimately air is a station segment,
        # whose fallback hold in call/tools/broadcast.py is 60s.
        self.assertGreaterEqual(secs, 60.0,
                                "the escape hatch fires during a normal hold")
        # Still a backstop, not an eternity.
        self.assertLessEqual(secs, 120.0)



# --------------------------------------------------------------------- skins
#
# Sixteen skins would be sixteen times the testing if a skin could reach the
# card. It cannot: skins.css is custom properties only, and these tests are
# what makes that a fact rather than an intention. The card's own geometry —
# the fixed 620×544, the one control height, the height reported to embed.js —
# is then out of a skin's reach BY CONSTRUCTION, which is the only reason this
# feature is affordable to own.

def _skins_css() -> str:
    return (REPO / "web-widget" / "skins.css").read_text(encoding="utf-8")


def _skin_blocks() -> dict[str, str]:
    """{skin id: the body of its block}. Comments stripped first, so a colour
    written in prose inside a comment can never read as a declaration."""
    css = re.sub(r"/\*.*?\*/", "", _skins_css(), flags=re.S)
    return {m.group(1): m.group(2) for m in
            re.finditer(r':root\[data-skin="([a-z0-9]+)"\]\s*\{(.*?)\}', css, re.S)}


class TestASkinCannotReachPastItsTokens(unittest.TestCase):
    """The one rule in skins.css: custom properties, and nothing else.

    This is the whole containment story. A skin that could write `height` or
    `padding` could break the fixed card, the embed's reported height, or the
    single control height — three things that took the player redesign and two
    releases to make true. Rather than re-checking those on sixteen skins, the
    stylesheet is not allowed to say anything that could affect them.
    """

    def test_every_declaration_is_a_custom_property(self):
        offenders = []
        for skin, body in _skin_blocks().items():
            for decl in body.split(";"):
                decl = decl.strip()
                if not decl:
                    continue
                prop = decl.split(":", 1)[0].strip()
                if not prop.startswith("--"):
                    offenders.append(f"{skin}: {decl[:60]}")
        self.assertEqual(
            offenders, [],
            "skins.css may only declare custom properties — anything else can "
            "reach the card's layout, which is exactly what skins are not "
            f"allowed to do: {offenders}")

    def test_the_file_contains_no_selector_but_a_skin_root(self):
        # An @media, an @keyframes or a bare `.card` rule would all escape the
        # containment above by being outside a skin block entirely.
        css = re.sub(r"/\*.*?\*/", "", _skins_css(), flags=re.S)
        css = re.sub(r':root\[data-skin="[a-z0-9]+"\]\s*\{.*?\}', "", css, flags=re.S)
        self.assertEqual(
            css.strip(), "",
            "skins.css has something in it that is not a :root[data-skin] "
            "block; skins may not declare selectors, media queries or "
            "keyframes of their own")

    def test_no_skin_sets_a_token_the_card_never_reads(self):
        # A misspelled --skin-radiius does nothing, silently, and the skin
        # ships three-quarters applied. Every --skin-* name a skin sets must
        # be one style.css actually declares a default for.
        style = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        known = set(re.findall(r"(--skin-[a-z-]+)\s*:", style))
        self.assertTrue(known, "style.css declares no --skin-* tokens at all")
        unknown = sorted({
            name for body in _skin_blocks().values()
            for name in re.findall(r"(--skin-[a-z-]+)\s*:", body)} - known)
        self.assertEqual(unknown, [], f"tokens no rule in style.css reads: {unknown}")

    def test_every_animation_a_skin_asks_for_exists(self):
        # A skin cannot declare @keyframes, so one naming an animation
        # style.css never defined is a skin whose artefact silently sits still.
        style = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        defined = set(re.findall(r"@keyframes\s+([A-Za-z0-9_-]+)", style))
        for skin, body in _skin_blocks().items():
            m = re.search(r"--skin-art-anim:\s*([A-Za-z0-9_-]+)", body)
            if m and m.group(1) != "none":
                self.assertIn(m.group(1), defined,
                              f"{skin} asks for an animation nothing defines")


class TestALabelsCaseAndTrackingAreTheHostsToSet(unittest.TestCase):
    """A host in sentence case could recolour the card and change its font,
    but its labels still came out in spaced capitals: the words were typed
    in capitals in the markup and every letter-spacing was a literal, so no
    token could reach either (home.yosemite.my, 2026-12-15). Labels are now
    written in normal case and DRAWN in capitals by --skin-label-case, and
    every label's tracking reads --skin-label-tracking with its own shipped
    value as the fallback — so the default card is unchanged and a host
    sending `{"--skin-label-case": "none", "--skin-label-tracking": "0"}`
    gets "Private", "On air" at normal spacing."""

    @classmethod
    def setUpClass(cls):
        cls.js = widget_js()["call.js"]
        cls.html = (REPO / "web-widget" / "index.html").read_text(encoding="utf-8")
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")

    def test_the_tracking_token_falls_through_to_each_rules_own_value(self):
        # `initial` is the guaranteed-invalid value: every var() fallback
        # applies, which is what keeps the default card pixel-identical. A
        # real value here would flatten .03em-.3em into one.
        self.assertIn("--skin-label-tracking: initial;", self.css)
        self.assertIn("--skin-label-case: uppercase;", self.css)

    def test_no_label_spacing_is_a_bare_literal(self):
        # The skin's own drawn word (.skinword) is artwork, not a label.
        css = re.sub(r"/\*.*?\*/", "", self.css, flags=re.S)
        css = re.sub(r"\.skinword \{.*?\}", "", css, flags=re.S)
        bare = re.findall(r"letter-spacing:\s*(\.\d+em)", css)
        self.assertEqual(bare, [], "a positive letter-spacing no host can "
                         "reach — write var(--skin-label-tracking, <value>)")

    def test_the_route_switch_capitals_come_from_the_token(self):
        rule = self.css.split(".routeswitch .rcell {")[1].split("}")[0]
        self.assertIn("text-transform: var(--skin-label-case);", rule)
        self.assertNotIn("text-transform: uppercase", rule)

    def test_the_labels_are_not_typed_in_capitals(self):
        for shouted in ("</span>PRIVATE</button>", "</span>ON AIR</button>",
                        ">ON AIR</span>"):
            self.assertNotIn(shouted, self.html)
        self.assertNotIn("'ON AIR'", self.js)
        self.assertNotIn("'PRIVATE'", self.js)


class TestTheNarrowEmbedInCallHoldsItsColumn(unittest.TestCase):
    """home.yosemite.my embeds the card at ~315px with Inter and a 10px
    control radius (2026-12-15). Mid-call the state chip read "Reaching the
    …", "Hold to talk" ran past the column the boxes above and Hang up below
    kept, and the Vol box, the meter box and the chips stayed square while
    the buttons took the host's radius."""

    @classmethod
    def setUpClass(cls):
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")

    def _rule(self, selector):
        return self.css.split("\n  " + selector + " {")[1].split("}")[0]

    def test_the_talk_row_keeps_the_bands_side_padding(self):
        # The dock bleeds with a negative margin and pays it back as side
        # padding; a `padding:` shorthand on an embed row zeroes that.
        self.assertNotIn("body.compact .talkrow { padding: 5px 0 0; }", self.css)
        self.assertIn("body.compact .talkrow { padding-top: 5px; padding-bottom: 0; }",
                      self.css)

    def test_the_state_chips_take_a_second_row_before_truncating(self):
        chips = self._rule(".nprail .chips")
        self.assertIn("flex-wrap: wrap", chips)
        self.assertNotIn("flex-wrap: nowrap", chips)
        rail = self._rule(".nprail")
        self.assertIn("min-height: 30px", rail)
        self.assertNotRegex(rail, r"(?<!-)height: 30px")

    def test_every_in_call_box_takes_the_control_radius(self):
        for selector in (".pill", ".routeswitch", ".duplex",
                         ".rig.on .meters .vol", ".chatrow input",
                         ".guestgate input"):
            self.assertIn("border-radius: var(--skin-radius-ctl)",
                          self._rule(selector), selector)

    def test_no_label_is_capitalised_past_the_token(self):
        # .skinword is the skin's own drawn word, artwork rather than a label.
        css = re.sub(r"/\*.*?\*/", "", self.css, flags=re.S)
        css = re.sub(r"\.skinword \{.*?\}", "", css, flags=re.S)
        self.assertNotIn("text-transform: uppercase", css)


class TestTheCompactCardFillsTheFrameItIsGiven(unittest.TestCase):
    """home.yosemite.my gives the compact card a fixed ~424px slot at ~315px
    wide (2026-12-15): the card stopped at 400 with a gap under it, the dock
    drew a darker band 14px wider than the column on both sides, and the
    song line sat flush on the Private / On air switch."""

    @classmethod
    def setUpClass(cls):
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        cls.js = widget_js()["call.js"]

    def test_the_card_grows_into_a_taller_frame_but_reports_its_own_height(self):
        self.assertIn("body.compact { min-height: 100vh; }", self.css)
        self.assertIn("body.compact .card { flex: 1 0 auto; }", self.css)
        # The 400 it asks for is still the basis, and what is measured.
        base = self.css.split("\n  body.compact .card {")[1].split("}")[0]
        self.assertIn("height: 400px", base)
        # Measuring drops the stretch, so the report never echoes the frame.
        self.assertIn("body.measuring { min-height: 0 !important; }", self.css)
        self.assertIn("body.measuring .card { flex: 0 0 auto; }", self.css)
        # Same specificity, so source order decides: the stretch must come
        # before the measuring rule, or a measured card would still fill the
        # frame and report the frame's height back to it.
        self.assertLess(self.css.index("body.compact .card { flex: 1 0 auto; }"),
                        self.css.index("body.measuring .card { flex: 0 0 auto; }"))

    def test_a_borrowed_overlay_height_is_not_filled(self):
        self.assertIn("body.compact.overlaid .card { flex-grow: 0; }", self.css)
        self.assertIn("document.body.classList.toggle('overlaid', px > 0);", self.js)

    def test_the_embeds_dock_sits_in_the_column(self):
        rule = self.css.split("body.compact .rig > .vmstudio {")[1].split("}")[0]
        for decl in ("background: transparent",
                     "margin-left: 0; margin-right: 0; padding-left: 0; padding-right: 0"):
            self.assertIn(decl, rule)

    def test_the_song_line_has_room_above_the_switch(self):
        self.assertIn(
            'body.compact .card.routed[data-mode="idle"] .routeswitch { margin-top: 8px; }',
            self.css)


class TestEverySkinOfferedActuallyExists(unittest.TestCase):
    """The offer and the stylesheet, in both directions.

    A skin in the dropdown with no block behind it selects, saves, and paints
    the default card — the operator picks Neon and nothing happens, with no
    error anywhere. A block with no offer is a skin nobody can reach. Both are
    the silent-unreachable shape this repo has shipped twice.
    """

    def test_the_dropdown_and_the_stylesheet_agree(self):
        offered = {v for v, _ in settings_store.STATIC_CHOICES["widget_skin"]}
        drawn = set(_skin_blocks())
        # `default` is the shipped card — style.css's own :root — so it is
        # deliberately NOT a block in skins.css.
        self.assertNotIn("default", drawn,
                         "there must be no `default` block: the default card is "
                         "style.css, and a block claiming to be it would be a "
                         "second copy that can drift")
        self.assertEqual(offered - {"default"}, drawn)

    def test_the_default_is_the_card_as_it_shipped(self):
        # The most consequential line in the change: every deployment that
        # never opens this setting must look exactly as it did before.
        self.assertEqual(settings_store.FIELDS["widget_skin"][1], "default")

    def test_the_card_carries_the_artefact_and_the_stylesheet(self):
        html = (REPO / "web-widget" / "index.html").read_text(encoding="utf-8")
        self.assertIn('href="/skins.css"', html,
                      "the call page does not load skins.css, so no skin can "
                      "ever apply")
        self.assertIn('class="skinart"', html,
                      "the idle artefact's element is missing; --skin-art has "
                      "nothing to paint on")

    def test_the_artefact_is_idle_only_and_cannot_move_the_layout(self):
        # The two promises that make the artefact free: it is behind
        # everything, and it is gone the moment a call starts.
        css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        m = re.search(r"\.skinart\s*\{(.*?)\}", css, re.S)
        self.assertTrue(m, ".skinart has no rule")
        body = m.group(1)
        self.assertIn("position: absolute", body)
        self.assertIn("z-index: -1", body)
        self.assertIn("pointer-events: none", body)
        self.assertIn("display: none", body)
        self.assertIn('.card[data-mode="idle"] .skinart { display: block; }', css,
                      "the artefact is not restricted to the idle card, so it "
                      "would sit behind a live transcript")


class TestWhoYouAreTalkingToDoesNotChangeUnderYou(unittest.TestCase):
    """A show handover mid-conversation used to rewrite the card's DJ.

    Operator-reported 2026-08-14: a takeover during a text chat — often one
    the caller had just asked for — swapped the name, show and tagline on the
    next 20-second poll, while the voice they were actually talking to,
    resolved once when the conversation began, carried on unchanged. The card
    was the half that was lying. Everything else still follows the station;
    the operator's words were "I don't mind if the UI colour changes".
    """

    @staticmethod
    def _block(js, opener, closer):
        """The body between `opener` and the first line equal to `closer`."""
        start = js.index(opener) + len(opener)
        return js[start:js.index(closer, start)]

    @staticmethod
    def _guarded(js):
        """Every region held back while a conversation is running. There is
        more than one — the identity text and the photograph are painted in
        different parts of the poll — and reading only the first is how the
        avatar went unguarded for five versions."""
        return re.findall(r"if \(!inConversation\(\)\) \{(.*?)\n      \}", js, re.S)

    def test_the_identity_is_only_repainted_from_an_idle_card(self):
        js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        guarded = "".join(self._guarded(js))
        for el in ("djName", "djShow", "djTagline"):
            self.assertIn(el, guarded, f"{el} escaped the guard")

    def test_the_photograph_is_held_with_the_name(self):
        # Operator screenshot, 0.10.145: the name and show stayed put for the
        # length of a chat and the PHOTO changed, so the card showed one DJ's
        # name over another DJ's face. The initials fallback had it worse —
        # monogram() reads the live name, so a new persona with no picture put
        # their initials in the ring beside the previous DJ's name.
        js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        guarded = "".join(self._guarded(js))
        for el in ("djAvatar", "monogram(", "img.src"):
            self.assertIn(el, guarded, f"{el} escaped the guard")

    def test_the_record_and_the_palette_are_not_frozen_with_it(self):
        # The point is narrow. Freezing the whole card would stop the record,
        # the clock and the station's colours following the show, which is
        # exactly what the operator asked to keep.
        js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        guarded = "".join(self._guarded(js))
        for el in ("npTrack", "followStationPalette", "paintNowPlaying"):
            self.assertNotIn(el, guarded, f"{el} was frozen along with the DJ")

    def test_a_text_line_counts_as_a_conversation(self):
        # `room` alone would have missed the text line, which is the surface
        # the report came from — the predicate reads the card's mode instead.
        js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        body = self._block(js, "function inConversation() {", "\n  }")
        self.assertIn("dataset.mode", body)
        self.assertNotIn("room", body)


class TestTheDoorsSitWhereTheOperatorPutThem(unittest.TestCase):
    """The caller's three buttons, in the operator's order.

    The stored value is a comma list somebody dragged into place, so it can be
    short, long, misspelled or repeat itself — and every one of those is a
    different kind of wrong on the card. It is cleaned server-side so the card
    is never the thing deciding what a bad setting means.
    """

    def _order(self, stored):
        from api.look import door_order

        return door_order({"door_order": stored})

    def test_the_default_is_the_order_the_card_already_had(self):
        # Nothing moves for a deployment that never touches this.
        self.assertEqual(settings_store.FIELDS["door_order"][1], "call,chat,vm")
        self.assertEqual(self._order("call,chat,vm"), ["call", "chat", "vm"])

    def test_an_operators_order_is_kept(self):
        self.assertEqual(self._order("vm,call,chat"), ["vm", "call", "chat"])

    def test_a_door_the_stored_order_never_mentions_still_appears(self):
        # The upgrade case, and the one that matters: a door added after the
        # operator last saved must not vanish from every card until somebody
        # opens the panel again.
        self.assertEqual(self._order("chat,call"), ["chat", "call", "vm"])
        self.assertEqual(self._order(""), ["call", "chat", "vm"])

    def test_rubbish_cannot_duplicate_or_lose_a_door(self):
        for stored in ("vm,vm,vm", "call,nonsense,chat", "  VM , call ,,",
                       "call,call,chat,vm,vm", None):
            with self.subTest(stored=stored):
                got = self._order(stored)
                self.assertEqual(sorted(got), ["call", "chat", "vm"],
                                 "a door was lost or duplicated")

    def test_the_widget_orders_by_flex_not_by_moving_nodes(self):
        # Reparenting fights the rules that show and hide these buttons, and a
        # 20-second poll that reparents is a poll that can move a button under
        # a finger. An `order` write is idempotent.
        js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        self.assertIn("function applyDoorOrder(", js)
        body = js[js.index("function applyDoorOrder("):]
        body = body[:body.index("\n  }")]
        self.assertIn("style.order", body)
        for bad in ("appendChild", "insertBefore", "prepend"):
            self.assertNotIn(bad, body, f"the order is applied by {bad}")

    def test_the_panel_can_set_it_without_a_mouse(self):
        # An order you can only set by dragging is an order some people cannot
        # set at all.
        js = (REPO / "web-widget" / "panel.js").read_text(encoding="utf-8")
        self.assertIn("doormove", js)
        self.assertIn("move earlier", js)
        self.assertIn("move later", js)


class TestASkinCannotLoseTheStateChannel(unittest.TestCase):
    """On the card, `--ok` is not decoration.

    It colours LINES ARE OPEN, the connection dot, the "listening" chip and the
    Call button once the line is live — while `--coral` is the button you press
    and `--amber` is ringing. A skin that paints two of those the same colour
    has not changed a shade, it has removed a signal: live and ringing, or live
    and "this is the control", stop being tellable apart.

    Three skins are monochrome ON PURPOSE and are listed rather than excused —
    they carry state by shape and label instead, which is a design decision
    somebody made, not an accident to be caught later.
    """

    MONOCHROME = {"eink", "mac"}

    def test_live_is_never_the_same_colour_as_the_accent_or_the_warning(self):
        clashes = []
        for skin, body in _skin_blocks().items():
            if skin in self.MONOCHROME:
                continue
            got = {name: value for name, value in
                   re.findall(r"--(ok|coral|amber):\s*(#[0-9a-fA-F]{3,8})", body)}
            if "ok" not in got:
                continue        # inherits the default palette's, which is fine
            for other in ("coral", "amber"):
                if got.get(other, "").lower() == got["ok"].lower():
                    clashes.append(f"{skin}: --ok and --{other} are both {got['ok']}")
        self.assertEqual(
            clashes, [],
            "these skins paint two different states the same colour, so a "
            f"caller cannot tell them apart: {clashes}")

    def test_the_monochrome_list_only_names_skins_that_exist(self):
        # A list of exceptions that outlives the thing it excuses is how a rule
        # quietly stops applying.
        self.assertLessEqual(self.MONOCHROME, set(_skin_blocks()))


class TestTheCornerControlsAreAllOneSize(unittest.TestCase):
    """Five controls in that row, and they have to look like five of a kind.

    The four in index.html carry `width="13" height="13"` on the tag. The
    LINK's icon cannot: it comes from shared.js and the panel's picker draws
    the very same markup at 16px and 17px, so the size has to come from CSS at
    each site. Miss the card's rule and an inline <svg> with only a viewBox has
    no intrinsic size and simply fills its box — which is what shipped in
    0.10.141: the radio stood a head taller than the four beside it, measured
    33px against 13px (operator screenshot).
    """

    def test_the_shared_icons_carry_no_size_of_their_own(self):
        js = (REPO / "web-widget" / "shared.js").read_text(encoding="utf-8")
        block = js[js.index("const LINK_ICONS = {"):]
        block = block[:block.index("\n  };")]
        # The OPENING TAG only — the shapes inside legitimately carry width and
        # height, in viewBox units.
        tags = re.findall(r"<svg[^>]*>", block)
        self.assertTrue(tags, "LINK_ICONS holds no svg markup")
        for tag in tags:
            # The BARE attribute: `stroke-width` is not a size, and a plain
            # substring match reads it as one — the same dash that made
            # aria-hidden look like hidden a few tests up.
            pinned = re.findall(r'(?<![-\w])(width|height)="', tag)
            self.assertEqual(pinned, [],
                             "a LINK_ICONS entry pins its own size, so the "
                             "panel cannot draw it at picker size")

    def test_every_surface_that_draws_them_says_how_big(self):
        css = ((REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
               + "\n"  # panel-subject tests read BOTH sheets since the 0.99.2 cut
               + (REPO / "web-widget" / "panel.css").read_text(encoding="utf-8"))
        for selector in (".card .gear svg",        # the card's corner row
                         ".iconpick svg",          # the panel's trigger
                         ".icongrid .iconbtn svg"):  # the panel's picker
            self.assertIn(selector, css,
                          f"{selector} has no size rule, so the icon will fill "
                          "its box instead")

    def test_the_card_draws_them_at_the_same_size_as_its_other_glyphs(self):
        # 13px is what the four inline SVGs in index.html are set to; this is
        # the number that has to agree, not just exist.
        html = (REPO / "web-widget" / "index.html").read_text(encoding="utf-8")
        css = ((REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
               + "\n"  # panel-subject tests read BOTH sheets since the 0.99.2 cut
               + (REPO / "web-widget" / "panel.css").read_text(encoding="utf-8"))
        inline = set(re.findall(r'<svg width="(\d+)" height="\1"', html))
        self.assertIn("13", inline, "the corner glyphs are no longer 13px")
        rule = css[css.index(".card .gear svg"):]
        rule = rule[:rule.index("}")]
        self.assertIn("13px", rule,
                      "the drawn corner icon is sized differently from the "
                      "glyphs beside it")


class TestTheStationPlayerKnowsItsPlace(unittest.TestCase):
    """The swipe-up player is the full page's own feature. The operator's
    switch travels on /live; an embed is never offered it (the host page
    there usually IS a player, and two would double the audio); and a live
    microphone always wins — on speakers the stream comes straight back in
    through the caller's mic and is transcribed as if they had said it,
    which is the exact bleed the tune-in volume help already warns about."""

    @classmethod
    def setUpClass(cls):
        cls.js = widget_js()["call.js"]
        cls.live_py = (AGENT_WORKER / "api" / "live.py").read_text(
            encoding="utf-8")

    def test_the_switch_travels_and_is_read(self):
        self.assertIn('"swipePlayer"', self.live_py)
        self.assertIn("d.swipePlayer", self.js)

    def test_the_listener_actions_ride_an_offering_features_door(self):
        # /player/like and /player/request WRITE to the station. They must
        # not exist while nothing offers them, and they answer to the same
        # guest door as the phone. The station side is public listener API
        # with its own per-IP limits — this door only ever narrows it. The
        # heart is offered by TWO surfaces since the card grew its own
        # (show_track_like), so the like endpoints name both switches; the
        # request box stays the player's own.
        src = (AGENT_WORKER / "api" / "player.py").read_text(encoding="utf-8")
        door = src.split("def _door")[1][:1200]
        self.assertIn('("swipe_player",)', door)   # the default offering
        self.assertIn("_guest_ok", door)
        for handler in ("handle_player_like_status", "handle_player_like"):
            body = src.split(f"async def {handler}")[1][:260]
            self.assertIn('_door(request, ("swipe_player", "show_track_like"))',
                          body)
        body = src.split("async def handle_player_request")[1][:220]
        self.assertIn("_door(request)", body)

    def test_the_queue_travels_only_while_the_player_is_on(self):
        # A /state read per /live rebuild is not free on a rate-limited
        # station — the phone card shows none of it, so it is only fetched
        # for deployments that actually switched the player on.
        self.assertIn('"upNext"', self.live_py)
        gate = self.live_py.split("up_next = []")[1][:260]
        self.assertIn('cfg.get("swipe_player")', gate)
        self.assertIn("d.upNext", self.js)
        # The booth line rides the same gate: it is the DJ's own words from
        # the station's /session feed, and only the player shows them.
        self.assertIn('"booth"', self.live_py)
        self.assertIn("d.booth", self.js)
        # JUST PLAYED rides the gate too — it is the same /state snapshot's
        # history, so it costs no extra station read, and only the player
        # shows it.
        self.assertIn('"justPlayed"', self.live_py)
        self.assertIn("d.justPlayed", self.js)

    def test_just_played_skips_the_record_still_on_air(self):
        # The station appends history at the live edge, so its head can be
        # the record NOW PLAYING already names — shown again under "just
        # played" it reads as a stutter. Only that record is skipped, and
        # only when both title and artist agree; a titleless row is noise
        # from the mixer and never shown.
        from api import live as live_mod
        snap = {"history": [
            {"title": "On Air Now", "artist": "The Cadets"},
            {"title": "Green Arrow", "artist": "Beegie Adair"},
            {"title": ""},
            {"title": "La Femme d'Argent", "artist": "Air"},
        ]}
        rows = live_mod._just_played(
            snap, {"title": "On Air Now", "artist": "The Cadets"})
        self.assertEqual(
            [("Green Arrow", "Beegie Adair"), ("La Femme d'Argent", "Air")],
            [(r["title"], r["artist"]) for r in rows])
        # A different record on air keeps the whole history — same title by
        # a DIFFERENT artist is a real repeat spin, not the live edge.
        rows = live_mod._just_played(
            snap, {"title": "On Air Now", "artist": "Someone Else"})
        self.assertEqual("On Air Now", rows[0]["title"])

    def test_the_record_travels_as_structure_and_the_art_is_proxied(self):
        # The sheet renders the same analysis strip the station's own player
        # does (genre · BPM · key · mood) — from /live, not from a second
        # fetch — and the art goes through our /cover proxy for the same
        # reason the avatar does: the station may be unreachable or plain
        # http from the caller's browser.
        self.assertIn('"nowPlaying"', self.live_py)
        self.assertIn('"/cover/', self.live_py)
        self.assertIn("d.nowPlaying", self.js)
        routes = (AGENT_WORKER / "token_server.py").read_text(encoding="utf-8")
        self.assertIn('add_get("/cover/{track_id}", handle_cover)', routes)

    def test_an_embed_is_offered_the_player_only_when_its_host_asks(self):
        # The three refusals were inline in playerOffered until the settings
        # page grew a transport; they are a named constant now because the
        # HANDOFF has to ask the same question (see the test below), and
        # they still stand there in full: no frame ever votes on it.
        surface = self.js.split("const playerSurface =")[1][:120]
        for refusal in ("!compact", "!framed", "!previewMode"):
            self.assertIn(refusal, surface)
        # Since 2026-09-01 the OFFER splits looks from sound: the settings
        # preview may SHOW the sheet (the operator had no eyes on any
        # player setting), so the visual gate refuses only compact.
        visual = self.js.split("const playerVisual =")[1][:80]
        self.assertIn("!compact", visual)
        gate = self.js.split("function playerOffered")[1][:400]
        self.assertIn("playerVisual", gate)
        # Since 2026-12-15 an embed may carry the player — but only when its
        # host asked (data-cards → ?cards=). With no param a frame that is
        # not the preview is still refused, which is the old rule exactly.
        self.assertIn("cardAsked('player')", gate)
        asked = _body(self.js, "  function cardAsked(id) {")
        self.assertIn("hostCards ? hostCards.has(id) : (!framed || previewMode)",
                      asked)
        # SOUND is its own gate now, apart from the handoff: an embed that
        # asked plays, the preview never does.
        sound = self.js.split("const playerSound =")[1][:120]
        for need in ("playerVisual", "!previewMode", "cardAsked('player')"):
            self.assertIn(need, sound)
        start = _body(self.js, "  function startPlayerAudio() {")
        self.assertIn("if (!playerSound) return;", start)

    def test_a_surface_with_no_player_never_touches_the_handoff(self):
        # The music crossing between / and /settings travels as an intent in
        # sessionStorage, and sessionStorage is per-TAB, not per-document. The
        # settings page paints a real call card in an iframe — same tab, same
        # storage, and previewMode means it can never show a player. It was
        # clearing the operator's own intent the moment the panel painted it,
        # so the music stopped at the door it was built to cross.
        #
        # Every place this file reads or writes the handoff has to be behind
        # playerSurface for that reason, and the same rule keeps an embed on
        # somebody else's page out of it.
        for site in ("readPlayerHandoff()", "writePlayerHandoff("):
            with self.subTest(site=site):
                for call in self._callsites(site):
                    self.assertIn(
                        "playerSurface", call,
                        f"{site} reached without the playerSurface gate — the "
                        "panel's preview frame shares this tab's storage")

    def _callsites(self, needle):
        # The dozen lines above each call site: enough to see the guard
        # that stands over it, and cheap enough to be obviously right.
        lines = self.js.splitlines()
        out = []
        for i, line in enumerate(lines):
            if needle in line and ("function " + needle[:-1]) not in line:
                out.append(chr(10).join(lines[max(0, i - 12):i + 1]))
        assert out, f"no call sites found for {needle}"
        return out

    def test_the_gesture_only_offers_a_stream_that_resolved(self):
        # A chip that opens onto silence is worse than no chip: the switch
        # alone is not enough, the stream URL has to have resolved too.
        gate = self.js.split("function playerOffered")[1][:400]
        self.assertIn("d.stream && d.stream.url", gate)

    def test_a_live_microphone_stops_the_music(self):
        # The music must be silent before the mic opens, or the stream comes
        # back in through it and is transcribed as the caller's own words.
        #
        # This asserted `closePlayer(false)` until 0.98.26 — the sheet and the
        # audio dying together. That was the IMPLEMENTATION, and it was the
        # bug: destroying the element meant the way back had to build a new
        # one, which has none of the play permission the caller's first tap
        # earned, so the music never came back (operator-reported). parkPlayer
        # pauses and KEEPS it, which silences the mic path just as well, and
        # closePlayer(true) then takes the sheet without touching the audio.
        # What is pinned is the silence, not how it is reached.
        call = self.js.split("async function startCall")[1][:3200]
        self.assertIn("parkPlayer()", call)
        self.assertIn("closePlayer(true)", call)
        park = self.js.split("function parkPlayer")[1][:300]
        self.assertIn(".pause()", park)
        # The studio DUCKS instead (operator's ask — the tune-in move): the
        # bed drops to the operator's percentage at the dial and never
        # reaches the mic at full level — and a QUIET card gets the station
        # piped in at that level, so the machine always has the broadcast
        # under it.
        dial = self.js.split("function vmDial()")[1][:1400]
        self.assertIn("playerDucked = true", dial)
        self.assertIn("vmBedOwn = true", dial)

    def test_the_sheet_is_not_a_rig_row(self):
        # .rig reserves visibility for the call's own rows — a band inside it
        # that never says `visibility: visible` has geometry and paints
        # NOTHING. The first player build shipped exactly that: every rect
        # and offsetParent probe passed, and the operator's phone showed a
        # blank card (2026-08-17). The sheet lives on the card itself.
        html = (REPO / "web-widget" / "index.html").read_text(encoding="utf-8")
        rig_open = html.index('id="rig"')
        player_at = html.index('id="playerView"')
        actionrow = html.index('class="actionrow"', rig_open)
        self.assertGreater(
            player_at, actionrow,
            "the player sheet sits among the rig's rows again — .rig's "
            "visibility reservation will blank it")
        # Between the rig's last row and the sheet, BOTH the actionrow and
        # the rig itself must have closed — one </div> means the sheet is
        # still a rig child, inheriting the reservation.
        self.assertGreaterEqual(
            html[actionrow:player_at].count("</div>"), 2,
            "the player sheet is still inside the rig")
        css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        block = css[css.index("\n  .player {"):]
        block = block[:block.index("}")]
        self.assertIn("position: absolute", block,
                      "the player is no longer an overlay sheet — if it "
                      "rejoins the card's flow, it inherits somebody's "
                      "visibility again")


class TestTheCardOffersTheCountAndTheHeart(unittest.TestCase):
    """The phone card's own listener count and track heart (2026-08-18, the
    operator's ask — both on by default). The count rides the ON AIR line and
    the heart rides the track's own row, because the card's height is a
    promise; neither may add a row."""

    @classmethod
    def setUpClass(cls):
        cls.js = widget_js()["call.js"]
        cls.live_py = (AGENT_WORKER / "api" / "live.py").read_text(
            encoding="utf-8")
        cls.html = (REPO / "web-widget" / "index.html").read_text(
            encoding="utf-8")

    def test_both_travel_and_are_read(self):
        self.assertIn('"listeners"', self.live_py)
        self.assertIn('"cardLike"', self.live_py)
        self.assertIn("d.listeners", self.js)
        self.assertIn("d.cardLike", self.js)

    def test_both_ride_their_switches(self):
        gate = self.live_py.split('"listeners"')[1][:220]
        self.assertIn('cfg.get("show_listener_count", True)', gate)
        gate = self.live_py.split('"cardLike"')[1][:160]
        self.assertIn('cfg.get("show_track_like", True)', gate)

    def test_a_known_count_paints_even_at_zero_but_unknown_paints_nothing(self):
        # The one-listener floor ("0 listening talks a caller out of ringing")
        # was reversed by the operator on 2026-08-18: the count is a bare
        # number behind a broadcast mark now, zero included — a quiet-hour
        # zero next to a glyph reads as a meter, not a verdict. What still
        # must never paint is an ABSENT count: null means the station would
        # not say, or the row is off, and 📡 null is gibberish.
        self.assertIn("d.listeners >= 0", self.js)
        self.assertIn("typeof d.listeners === 'number'", self.js)

    def test_the_heart_shares_the_tracks_row(self):
        # A new row would change the card's height — the one thing the card
        # promises never to do (TestTheCardIsOneHeightAndStaysThere).
        row = self.html.split('class="trackrow"')[1][:220]
        self.assertIn('id="npTrack"', row)
        self.assertIn('id="npHeart"', row)

    def test_the_heart_is_add_only_for_listeners(self):
        # Matching the station's public like: there is no un-like for
        # LISTENERS. Since 2026-09-01 a key that clears the unfavorite
        # permission may un-press (the operator's own record, via the admin
        # write) — so the add-only rule holds exactly when the server's
        # abilities answer says no.
        block = self.js.split("$('npHeart').addEventListener")[1][:900]
        self.assertIn("if (cardLiked) {", block)
        self.assertIn("plAbilities && plAbilities.unlike", block)
        self.assertIn("/player/unlike", block)


class TestNothingIsReachableOnlyByRecognisingIt(unittest.TestCase):
    """The 0.98.22 review's sharpest finding: `live_calls_enabled`,
    `voicemail_enabled` and `chat_enabled` are declared settings with real
    labels, and they rendered in no section, matched no search and appeared
    in no list built from the markup — their only control is a dashboard
    card, so the only way to reach one was to recognise it. Each door's page
    now says whether the door is open and names the switch that opens it.

    The card stays the control. What is pinned here is that the LINE cannot
    drift from the field it reads."""

    @classmethod
    def setUpClass(cls):
        cls.js = (REPO / "web-widget" / "panel.js").read_text(encoding="utf-8")
        cls.html = (REPO / "web-widget" / "panel.html").read_text(encoding="utf-8")

    def _doors(self):
        import re

        block = self.js.split("const DOOR_STATES = [")[1].split("];")[0]
        return re.findall(r"\['([a-z0-9_]+)', '([a-z0-9_]+)'", block, re.I)

    def test_each_door_line_names_a_real_setting(self):
        doors = self._doors()
        self.assertEqual(len(doors), 3, "expected one line per door")
        for element, field in doors:
            self.assertIn(field, settings_store.SCHEMA,
                          f"the {element} line reads a setting that does not exist")
            self.assertIn(f'id="{element}"', self.html,
                          f"{element} has no paragraph in panel.html to paint")

    def test_the_line_says_the_switch_by_its_own_label(self):
        # Naming it is the point: "Enable voicemail" and "Take text chats"
        # appear nowhere else on screen, so without this the finder still
        # could not match the words the schema calls these settings.
        self.assertIn("SCHEMA.fields[field] || {}).label", self.js)

    def test_a_paused_line_outranks_an_open_door(self):
        # The kill switch outranks every door. A page whose door is on while
        # the line is paused must not claim anything is answering.
        block = self.js.split("function paintDoorStates")[1][:1800]
        self.assertIn("'held'", block)
        self.assertIn("paused", block)


class TestThePanelSaysWhereThingsAre(unittest.TestCase):
    """Before 0.98.22 the panel could tell you a setting existed and never
    where it lived. Search hid the page bands on purpose, so a result read
    "The machine" and stopped; nothing below page level had an address, so
    `#turns` — the section's own id and the obvious guess — silently landed
    on the dashboard; and there was no index of any kind. Each of the three
    is one function, and each fails invisibly if it is removed."""

    @classmethod
    def setUpClass(cls):
        cls.js = (REPO / "web-widget" / "panel.js").read_text(encoding="utf-8")
        cls.html = (REPO / "web-widget" / "panel.html").read_text(encoding="utf-8")
        cls.css = ((REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
               + "\n"  # panel-subject tests read BOTH sheets since the 0.99.2 cut
               + (REPO / "web-widget" / "panel.css").read_text(encoding="utf-8"))

    def test_a_section_id_is_a_valid_address(self):
        block = self.js.split("function currentPage")[1][:700]
        self.assertIn("SCHEMA.groups || []).find", block,
                      "a section id must resolve to the page holding it")
        self.assertIn("function sectionFromHash", self.js)
        self.assertIn("function revealSection", self.js)

    def test_every_result_carries_its_page(self):
        self.assertIn("const breadcrumb", self.js)
        self.assertIn("crumb.className = 'crumb'", self.js)
        # And only while searching: on its own page the crumb would repeat
        # the band standing directly above it.
        self.assertIn(".panelpage .crumb { display: none; }", self.css)
        self.assertIn(".panelpage.finding .crumb", self.css)

    def test_the_finder_reads_more_than_the_rows(self):
        # "password" hid the Access section, because the filter read four row
        # classes and the Change-password control is a button in a testrow.
        self.assertIn("function secHay", self.js)
        self.assertIn("function ownText", self.js)
        # Two strengths of section hit: naming the section opens it, finding
        # the word in its prose only brings it onto the results page.
        self.assertIn("hay.name", self.js)
        self.assertIn("hay.prose", self.js)
        # Word boundaries: "rate" used to return eight sections through
        # moderate, separate and accurate.
        self.assertIn("function hitsWord", self.js)
        # And the schema's synonyms, which is what makes "avatar" land.
        self.assertIn("(m.alias || '')", self.js)

    def test_a_result_whose_switch_is_off_says_so(self):
        self.assertIn("function markPrerequisite", self.js)
        self.assertIn("needsOff", self.js)
        self.assertIn("attr(data-needs-off)", self.css)
        # The governing row is pulled into the results beside its dependants
        # — a needle for the dependant never matches the switch.
        self.assertIn("const gov = need && rowOfField(need[0]);", self.js)

    def test_one_reader_decides_whether_a_prerequisite_is_met(self):
        # applyVisibility owned the only copy until the finder needed the
        # same answer. Two copies of this drift the first time a new `needs`
        # shape is added.
        self.assertIn("function needsMet", self.js)
        self.assertEqual(self.js.count("function needsMet"), 1)

    def test_a_one_section_page_is_the_section(self):
        self.assertIn("function soloPage", self.js)
        self.assertIn("secs.length !== 1", self.js)
        self.assertIn("details.sec.solo > summary", self.css)


class TestTheMusicComesBackAfterACall(unittest.TestCase):
    """The player was silenced for a call and came back STOPPED, every time
    (operator-reported). The mechanism was right and the audio was wrong: a
    call destroyed the element and the way back built a brand new Audio(),
    and a brand new element has none of the play permission the caller's
    first tap earned. A call ends inside a promise callback — LiveKit's
    disconnect, or the DJ hanging up — which is outside the gesture window
    whatever the caller pressed, so the fresh element's play() was refused
    and onBlocked turned the refusal into a lit PLAY button.

    The element is PARKED now: paused, kept, and handed back. What is pinned
    here is that it is never thrown away on the call path, because throwing
    it away is what broke this."""

    @classmethod
    def setUpClass(cls):
        cls.js = widget_js()["call.js"]

    def test_a_call_parks_the_player_rather_than_destroying_it(self):
        start = self.js.index("if (playerEl) playerResume = true;")
        window = self.js[start:start + 260]
        self.assertIn("parkPlayer()", window,
                      "a call must park the player, not destroy it")
        # closePlayer(false) is the destroying one. On this path it must keep
        # the audio, because parkPlayer has already silenced it.
        self.assertIn("closePlayer(true)", window)
        self.assertNotIn("closePlayer(false)", window)

    def test_parking_pauses_and_keeps_the_element(self):
        block = self.js.split("function parkPlayer")[1][:400]
        self.assertIn("playerParked = playerEl", block)
        self.assertIn(".pause()", block)
        # src='' is what makes an element unrecoverable. It must not happen
        # here — that is the whole fix.
        self.assertNotIn("src = ''", block)

    def test_the_way_back_reuses_the_parked_element(self):
        block = self.js.split("function resumePlayer")[1][:1200]
        self.assertIn("const el = playerParked", block)
        self.assertIn("el.play()", block)
        # The src IS reassigned, or a paused live stream resumes behind the
        # broadcast and stays behind for the session.
        self.assertIn("el.src = s.url", block)
        # And a refusal still has somewhere to go rather than dying silent.
        self.assertIn("startPlayerAudio()", block)

    def test_stop_discards_the_park(self):
        # Pressing STOP during a call is the caller saying they do not want
        # it back; without this the call's end would restart music they had
        # just turned off.
        block = self.js.split("function stopPlayerAudio")[1][:300]
        self.assertIn("playerResume = false", block)
        self.assertIn("unparkPlayer()", block)


class TestEveryStateChipHasAWriterAndEveryWriterAChip(unittest.TestCase):
    """A chip nothing writes is a section that never says where it stands.

    The folded section list is how an operator reads this page: 32 of 35
    sections tell you their state from the summary line. Three did not —
    Closing the call, Voice effects and Text line shipped with the slot in
    the markup and no writer anywhere. Text line was the one that stung: it
    hangs off a master switch the DASHBOARD already reports as off, while its
    own header said nothing at all.

    And the same fault from the other end: `setTag('tagLimits', ...)` built
    "ends by 900s · checks in at 40s" on every paint and wrote it to an id
    the markup does not have, so the call's own length ceiling was computed
    and thrown away — while tagClosing, the section those two fields actually
    live in, sat blank. One question, asked both ways: does every slot have a
    writer, and does every writer have a slot.

    Found 2026-09-20 in a page-by-page read of the panel (docs/adr/
    review-ledger.md). Nothing was broken, which is exactly why nobody saw
    it: a blank chip looks like a section with nothing to say.
    """

    @classmethod
    def setUpClass(cls):
        from tests.support import REPO

        cls.html = (REPO / "web-widget" / "panel.html").read_text(encoding="utf-8")
        cls.js = (REPO / "web-widget" / "panel.js").read_text(encoding="utf-8")
        cls.slots = set(re.findall(r'id="(tag[A-Za-z]+)"', cls.html))
        # Written by setTag (the state-colouring path) or assigned directly.
        # The direct ones are counts rather than states — "23 of 36 available"
        # has no state word to colour — so they are written, just not tagged.
        cls.written = set(re.findall(r"setTag\('(tag[A-Za-z]+)'", cls.js))
        cls.assigned = {m for m in re.findall(r"\$\('(tag[A-Za-z]+)'\)", cls.js)}

    def test_the_scan_found_both_sides(self):
        # A regex that matched nothing would pass every assertion below.
        self.assertGreater(len(self.slots), 25, "no tag slots found in panel.html")
        self.assertGreater(len(self.written), 25, "no setTag calls found in panel.js")

    def test_every_chip_in_the_markup_is_written_by_something(self):
        blank = sorted(self.slots - self.written - self.assigned)
        self.assertEqual(
            blank, [],
            "these sections ship a state chip that nothing ever fills, so they "
            "are the only ones on the page that cannot be read folded. Call "
            f"setTag for them — first word is the state: {blank}")

    def test_no_writer_points_at_a_chip_that_is_not_there(self):
        missing = sorted(self.written - self.slots)
        self.assertEqual(
            missing, [],
            "setTag writes these on every paint and the markup has no such id, "
            "so the text is built and thrown away. Repoint the call, or add the "
            f"slot: {missing}")


class TestSectionTagsCanShowTheirState(unittest.TestCase):
    """Found while verifying Open Lines' own tag, and it was never about Open
    Lines: EVERY section tag on the panel rendered the same grey.

    setTag() has always written data-state, but the rules reading it sat
    unscoped as `.tag[data-state="on"]` — (0,2,0) against
    `details.sec > summary .tag`'s (0,2,2). The summary rule took both the
    colour and the opacity, so the state never showed anywhere. Measured with
    four tags live in the "on" state, all computing rgb(92,87,79).
    """

    @classmethod
    def setUpClass(cls):
        import re

        from tests.support import REPO

        raw = ((REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
               + "\n"  # panel-subject tests read BOTH sheets since the 0.99.2 cut
               + (REPO / "web-widget" / "panel.css").read_text(encoding="utf-8"))
        # Comments stripped: this file explains its own traps by quoting the
        # selectors involved, and a test that counts rules must not count the
        # prose describing them. (It caught itself doing exactly that.)
        cls.css = re.sub(r"/\*.*?\*/", "", raw, flags=re.S)

    def test_the_state_rules_are_scoped_to_outrank_the_summary(self):
        for state, colour in (("on", "--sage"), ("off", "--sage-dim")):
            with self.subTest(state=state):
                rule = ('details.sec > summary .tag[data-state="%s"]' % state)
                self.assertIn(rule, self.css,
                              "unscoped, this rule loses to the summary rule")
                after = self.css.split(rule, 1)[1].split("}", 1)[0]
                self.assertIn(colour, after)

    def test_the_dead_unscoped_rules_are_gone(self):
        # Left in place they read as working code and invite the next person
        # to "fix" the state by editing a rule that has never applied. Counted
        # rather than matched on whitespace: the scoped rule contains the
        # unscoped selector as a substring, so one occurrence is the fix and
        # two means the dead rule is back.
        for state in ("on", "off"):
            with self.subTest(state=state):
                self.assertEqual(
                    self.css.count('.tag[data-state="%s"]' % state), 1,
                    "an unscoped copy is back; it can never apply")

    def test_the_on_state_beats_the_summary_opacity_too(self):
        # The summary sets opacity .85. Colour alone would have left the "on"
        # tag dimmed against a background it is meant to stand out from.
        rule = 'details.sec > summary .tag[data-state="on"]'
        body = self.css.split(rule, 1)[1].split("}", 1)[0]
        self.assertIn("opacity: 1", body)


class TestThePanelKeepsItsOwnRules(unittest.TestCase):
    """The panel-design skill has ~40 rules; the suite checked four of them.
    These are the ones whose violation is INVISIBLE in review — you cannot
    see a stray radius or a twelfth font size by reading one section, only by
    reading every section at once.

    Each of these caught something real when it was written:
      * the skill's radius rule still described the panel from before the
        newspaper redesign, so following it would have rounded a panel of
        squares;
      * eleven font sizes were in use, five of them within 2px;
      * one checkbox in 34 sections wore the dropdown-row skin;
      * a rule that zeroes an edge on a phone has to put the safe-area inset
        back, or the card's top row lands under the status bar — which it did,
        on a real iPhone.
    """

    @classmethod
    def setUpClass(cls):
        css = ((REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
               + "\n"  # panel-subject tests read BOTH sheets since the 0.99.2 cut
               + (REPO / "web-widget" / "panel.css").read_text(encoding="utf-8"))
        # The panel's own block. Everything before it is the CALL CARD, which
        # is a different surface with a different guide and its own tokens —
        # the 8/10/12 scale is still correct there.
        cls.panel_css = css[css.index("PANEL NEWSPAPER REDESIGN"):]
        cls.css = css
        cls.html = (REPO / "web-widget" / "panel.html").read_text(encoding="utf-8")

    def test_the_panel_is_square(self):
        import re

        # Squares since the newspaper redesign (talkwave-panel-spec.md §2).
        # 10px survives on the one contained surface that still reads as a
        # card; anything else is a rounded corner on a page of right angles.
        allowed = {"0", "0 !important", "10px", "inherit"}
        strays = sorted({m.group(1).strip() for m
                         in re.finditer(r"border-radius:\s*([^;]+)", self.panel_css)}
                        - allowed)
        self.assertFalse(
            strays,
            "rounded corners in a square panel: %s — the 8/10/12 scale belongs "
            "to the call card, not here" % strays)

    def test_the_panel_keeps_its_type_scale(self):
        import re

        # The sizes actually in use, which are the scale. A twelfth is not
        # forbidden — it has to be a DECISION, added here in the same commit.
        scale = {"9px", "9.5px", "10.5px", "11px", "11.5px", "12px",
                 "12.5px", "13px", "15px", "17px", "19px"}
        used = {m.group(1) for m
                in re.finditer(r"font-size:\s*([0-9.]+px)", self.panel_css)}
        self.assertFalse(
            sorted(used - scale),
            "font sizes outside the panel's scale: %s — reach for one already "
            "there, or add it here and say why" % sorted(used - scale))

    def test_the_card_keeps_its_type_scale(self):
        import re

        # The panel has had this guard since the newspaper redesign; the
        # CARD never did, and drifted to twenty-one sizes with eight pairs
        # inside half a pixel of each other — 8.5/9/9.5/10/10.5/11/11.5/
        # 12/12.5/13/13.5 was a ladder, not a scale (front-end review,
        # 2026-09-02). The half-steps were folded into their neighbours,
        # which moved no body text by more than 0.5px. 44/46 are the mono
        # avatar's glyph, not type.
        # 25 is the DISPLAY step, added by the three-faces redesign
        # (2026-09-03): the phone's hero name and the player's song title are
        # one size on a full-bleed phone, and 22 — the step above the body
        # scale — is what they were before the hero stopped being a centred
        # portrait with room for nothing else. It reaches two rules, both of
        # them a face's headline, and neither on the 620x544 card.
        # That last clause was true of the STYLESHEET and nothing else until
        # 2026-09-05: fitTitle set the size inline and walked down from a
        # hardcoded 25 on every surface, so the card wore 25 anyway and this
        # scan — which reads CSS and cannot see an inline size — had no way
        # to notice (spec review). The ladder there is now 25/22/19/17/15,
        # every rung a step on this scale, and the surface's own
        # --hero-title says which rung it starts on: 19 on this card.
        # 40 is the WIDE SCREEN's headline step (2026-12-21): the record's
        # title and a DJ's name on the desktop/tablet console, the canvas's
        # board A — a 1440px frame, where 25 read as a caption. It reaches
        # only rules under `.card.wide`, and fitTitle's ladder starts there
        # only where --hero-title says 40.
        scale = {"9.5px", "10px", "11px", "12px", "13px", "14px", "15px",
                 "17px", "19px", "22px", "25px", "40px", "44px", "46px"}
        css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        used = {m.group(1) for m in re.finditer(r"font-size:\s*([0-9.]+px)", css)}
        for m in re.finditer(r"font:\s*[^;]*?([0-9.]+px)", css):
            if "clamp(" not in m.group(0):
                used.add(m.group(1))
        self.assertFalse(
            sorted(used - scale),
            "font sizes outside the card's scale: %s — reach for one already "
            "there, or add it here and say why" % sorted(used - scale))

    def test_the_touch_surface_answers_a_press(self):
        # Twenty-nine hover rules and not one :active — on a phone, which
        # cannot hover, every press was unacknowledged until its result
        # arrived (front-end review, 2026-09-02).
        css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        self.assertIn(".card button:active:not(:disabled)", css)
        # And iOS only fires :active on a non-anchor when the document
        # itself carries a touch listener.
        call_js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        self.assertIn("touchstart", call_js)

    def test_a_checkbox_wears_the_checkbox_skin(self):
        import re

        # `<div class="row"><label for=x>…</label><input type=checkbox>` is a
        # checkbox dressed as a dropdown row. One of these survived 34
        # sections until 0.98.24.
        #
        # The SANCTIONED exception (0.98.59, operator's ask): a section
        # MASTER whose checkbox is hidden fieldonly and driven by the
        # ledger's segmented pair — the row must carry an .olseg costume
        # for the same field, or it is the old bug back.
        bad = []
        for m in re.finditer(
                r'<div class="row(?! narrow)[^"]*">\s*<label for="([a-z0-9_]+)">'
                r'[^<]*</label>\s*<input type="checkbox"([^>]*)>', self.html):
            field, attrs = m.group(1), m.group(2)
            if ('class="fieldonly"' in attrs
                    and f'data-for="{field}"' in self.html[m.end():m.end() + 300]):
                continue
            bad.append(field)
        self.assertFalse(
            bad, "checkboxes wearing the dropdown-row skin: %s — use "
                 "<label class=\"check\">, or a fieldonly box behind an "
                 ".olseg pair for a section master" % bad)

    def test_a_subhead_never_repeats_the_label_under_it(self):
        import re

        # A heading that says the same six words as the first row beneath it
        # is one of the two spent twice.
        bad = []
        for m in re.finditer(
                r'<h4 class="subhead">([^<]+)</h4>\s*<div class="row[^"]*">'
                r'\s*<label for="[a-z0-9_]+">([^<]+)</label>', self.html):
            if m.group(1).strip().lower() == m.group(2).strip().lower():
                bad.append(m.group(1).strip())
        self.assertFalse(bad, "subheads repeating their first label: %s" % bad)

    def test_an_edge_that_is_zeroed_puts_the_inset_back(self):
        # index.html is viewport-fit=cover, so the page owns the edges an
        # iPhone keeps clear. Any rule that takes the padding off the phone
        # layout has to hand the safe area back, or the card's top row lands
        # under the clock — reported on a real phone, 0.98.25.
        # The whole rule block, not a byte budget: 400 chars stopped fitting
        # the moment the padding grew a why-comment (0.98.62), and the claim
        # is about the block's CONTENT, not its length.
        block = self.css.split(
            "body:not(.panelpage):not(.compact) .card {")[1].split("}")[0]
        self.assertIn("env(safe-area-inset-bottom)", block,
                      "the full-bleed phone card must clear the home indicator")
        # The TOP inset moved INTO the eyebrow (2026-08-31): the card's top
        # padding is zero so the ON AIR band sits flush like the player's,
        # and the notch clearance rides inside the row itself. The invariant
        # is unchanged — the top edge honours the inset — the honouring rule
        # just lives on the row that touches that edge.
        eyebrow = self.css.split(
            "body:not(.panelpage):not(.compact) .card .eyebrow {")[1] \
            .split("}")[0]
        self.assertIn("env(safe-area-inset-top)", eyebrow,
                      "the flush top band must clear the notch itself")

    def test_every_field_carries_help(self):
        # The eleven wording fields shipped with none until 0.98.24. Help is
        # the only place a field says when the caller sees it.
        bare = sorted(n for n, m in settings_store.SCHEMA.items()
                      if not m.get("help"))
        self.assertFalse(bare, "settings with no help text: %s" % bare)

    def test_every_text_field_offers_its_default(self):
        # An empty box should still answer "what happens if I leave this".
        bare = sorted(n for n, m in settings_store.SCHEMA.items()
                      if m["kind"] == "text" and not m.get("placeholder"))
        self.assertFalse(bare, "text settings with no placeholder: %s" % bare)


class TestTheFacesSitSideBySide(unittest.TestCase):
    """The phone and the player are cards SIDE BY SIDE (operator, 2026-09-02:
    "swipe left and right to switch between them, and the small selector row
    on the bottom"). Until then the player was a sheet pulled down over the
    phone by a ribbon, with a second ribbon, a foot grabber and a travelling
    curtain for the player-first page. All of that is gone, and this holds
    the new shape: the sheet parks off the RIGHT edge, the card carries the
    faces row with one static tab per card, and nothing reaches for the
    pull-down's ids any more."""

    @classmethod
    def setUpClass(cls):
        cls.js = widget_js()["call.js"]
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        cls.html = (REPO / "web-widget" / "index.html").read_text(encoding="utf-8")

    def test_the_player_parks_beside_the_phone_not_above_it(self):
        base = self.css.split("\n  .player {")[1].split("}")[0]
        self.assertIn("transform: translateX(103%)", base)
        self.assertNotIn("translateY", base)
        self.assertIn(".card.playeropen .player { transform: translateX(0); }",
                      self.css)
        # The finger paints the same axis the transition runs on.
        self.assertIn("'translateX(' + ((1 - pct) * 100).toFixed(2) + '%)'",
                      self.js)

    def test_the_faces_row_names_every_card_on_offer(self):
        for el in ('id="faceBar"', 'id="facePhone"', 'id="facePlayer"'):
            self.assertIn(el, self.html)
        # One definition of which cards exist, and the row is painted from
        # it wherever the listen chip already repaints.
        self.assertIn("function faceDefs()", self.js)
        self.assertIn("paintFaceBar();", self.js.split("function paintListenChip")[1][:900])
        # The row makes room at the card's foot only while it is there.
        self.assertIn(".card.faces { padding-bottom: 46px; }", self.css)
        self.assertIn(".card.faces .player, .card.faces .guide { bottom: 38px; }",
                      self.css)

    def test_the_first_card_is_called_lines(self):
        # The operator renamed the Phone tab "Lines" (2026-12-15): it is where
        # calls, texts and voicemail live, not only the phone. The id stays
        # facePhone — the scripts and the drill harness key on it — and the
        # word is what dressFace lifts into the label under the icon.
        self.assertIn('id="facePhone" aria-current="true">Lines</button>',
                      self.html)
        self.assertNotIn(">Phone</button>", self.html)
        self.assertIn('aria-label="To Lines — calls and texts"', self.html)

    def test_the_swipe_owns_one_axis_for_the_whole_gesture(self):
        # A scroll through the queue must never turn into a page turn
        # halfway down: the axis is decided once, in the first pixels.
        swipe = self.js.split("function bindFaceSwipe")[1]
        self.assertIn("axis = 'wait'", swipe)
        self.assertIn("if (Math.abs(dy) > Math.abs(dx)", swipe)
        self.assertIn("axis = 'v'", swipe)
        # The fader and the request box keep their own finger.
        self.assertIn("closest('input, select, textarea')", swipe)

    def test_the_pull_down_is_gone_from_every_file(self):
        for name, text in (("call.js", self.js), ("style.css", self.css),
                           ("index.html", self.html)):
            for token in ("playerTab", "phoneTab", "plGrab", "plCurtain",
                          "plfirst", "plphonetab", "plcurtain"):
                with self.subTest(file=name, token=token):
                    self.assertNotIn(token, text)


class TestTheGuideCardRidesItsOwnSwitch(_TempStores):
    """The third card is the operator's to switch on. Off, the row never
    names it, /live never says so, and /guide is a 404 rather than an empty
    week that reads as a station with no schedule. On, the widget reads
    /guide once per five minutes and paints the week from it."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.js = widget_js()["call.js"]
        cls.html = (REPO / "web-widget" / "index.html").read_text(encoding="utf-8")
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        cls.live_py = (AGENT_WORKER / "api" / "live.py").read_text(encoding="utf-8")

    def test_the_switch_is_off_until_the_operator_says_and_travels_on_live(self):
        import settings as settings_store

        self.assertFalse(settings_store.load().get("show_guide"))
        self.assertIn('"guideCard": bool(cfg.get("show_guide"))', self.live_py)
        self.assertIn("d.guideCard", self.js)

    def test_the_route_is_in_the_table_and_answers_404_while_off(self):
        import asyncio

        from aiohttp import web

        from api import guide
        from tests.support import _FakeRequest

        routes = (AGENT_WORKER / "token_server.py").read_text(encoding="utf-8")
        self.assertIn('add_get("/guide", handle_guide)', routes)
        with self.assertRaises(web.HTTPNotFound):
            asyncio.run(guide.handle_guide(_FakeRequest()))

    def test_a_station_that_did_not_answer_is_not_an_empty_week(self):
        # The handler swallowed a failed station read and answered 200 with
        # no shows, so the card — which keeps "Couldn't reach the station's
        # schedule" for exactly this — said "The station hasn't published
        # its week yet" over an eighteen-show grid whenever the station was
        # slow (operator's phone, 2026-12-14). A failed read is a 503, which
        # is what the card's `!r.ok` listens for, and it is never cached.
        import asyncio
        from unittest import mock

        from api import guide
        from tests.support import _FakeRequest

        class _Down:
            async def schedule(self):
                raise TimeoutError("station slow")

            async def now_playing(self):
                return {}

            async def aclose(self):
                pass

        guide._guide_cache["data"] = None
        with mock.patch.object(guide.settings_store, "load",
                               return_value={"show_guide": True}), \
                mock.patch.object(guide, "StationClient", _Down):
            resp = asyncio.run(guide.handle_guide(_FakeRequest()))
        self.assertEqual(resp.status, 503)
        self.assertIsNone(guide._guide_cache["data"])
        self.assertIn("if (!r.ok) throw new Error('guide ' + r.status);",
                      self.js.split("async function loadGuide")[1][:900])

    def test_a_new_show_on_air_drops_the_cached_week(self):
        # The week is cached five minutes with `onAir` inside it, so for up to
        # that long after a handover the guide named the show that had just
        # finished, beside a header naming the new one (2026-12-21).
        from api import guide

        def air(sid):
            return {"context": {"activeShow": {"id": sid, "name": sid}}}

        was = dict(guide._guide_cache)
        self.addCleanup(guide._guide_cache.update, was)
        week = guide.shape({}, air("late"))
        self.assertEqual(week["onAir"]["id"], "late")
        guide._guide_cache.update(data=week, at=1.0)
        guide.follow_the_air(air("late"))
        self.assertIs(guide._guide_cache["data"], week)
        guide.follow_the_air(None)   # a read that failed is not a handover
        self.assertIs(guide._guide_cache["data"], week)
        guide.follow_the_air(air("early"))
        self.assertIsNone(guide._guide_cache["data"])

    def test_the_card_has_its_frames_and_its_tab(self):
        for el in ('id="guideView"', 'id="guideToday"', 'id="guideList"',
                   'id="guideEmpty"', 'id="faceGuide"'):
            self.assertIn(el, self.html)
        # The third face is in the one list the row and the swipe read.
        defs = self.js.split("function faceDefs()")[1][:600]
        self.assertIn("id: 'guide'", defs)
        self.assertIn("guideOffered()", defs)
        self.assertIn("fetch('/guide'", self.js)
        # Built as nodes, never markup: the station's words are not tags.
        painter = self.js.split("function guideRow")[1].split("function paintFaceProgress")[0]
        self.assertNotIn("innerHTML", painter)
        self.assertIn("textContent", painter)

    def test_the_chevrons_are_drawn_not_typed(self):
        # ▸, ▾ and ▴ are the font's SMALL triangles — a four-pixel speck
        # beside ON AIR NOW and over PUT ON AIR (operator, 2026-10-01:
        # "comically small"). One stroked mark for the rows, the shelf's
        # heading and the hero's fold, built as nodes like the face icons.
        chev = self.js.split("function guideChev()")[1][:900]
        self.assertIn("createElementNS", chev)
        self.assertNotIn("innerHTML", chev)
        for glyph in ("▸", "\\u25B8", "▾", "▴"):
            self.assertNotIn(glyph, self.js)
        row = self.js.split("function guideRow")[1][:2200]
        self.assertIn("chev.appendChild(guideChev());", row)
        self.assertIn("fold.appendChild(guideChev());", self.js)
        # A box the mark fills, so each turn happens about its centre.
        box = self.css.split(".card .gdchev, .card .gdshelfchev {")[1].split("}")[0]
        self.assertIn("width: 12px; height: 12px;", box)

    def test_the_day_reads_forward_from_midnight(self):
        # Operator, 2026-09-03: the strip is a DAY view, so it starts at
        # 12 AM and proceeds. It used to scroll itself to the block on air,
        # which hid the morning behind the left edge.
        block = self.js.split("const todays = runs.filter")[1][:400]
        self.assertIn("12 AM first, then the day", block)
        self.assertIn("today.scrollLeft = 0;", self.js)
        self.assertNotIn("inline: 'center'", self.js)

    def test_the_strip_keeps_its_own_sideways_drag(self):
        # Every swipe across the day's hours turned the page instead of
        # scrolling them (operator, 2026-09-03).
        swipe = self.js.split("function bindFaceSwipe")[1][:1800]
        # BOTH strips. .gdtoday was the only one named, and the sheet hides
        # it on all four surfaces — so the real sideways scroller, the week
        # grid, had no exemption at all and dragging it rightward paged to
        # the player instead of scrolling the hours back (2026-09-17).
        self.assertIn("closest('.gdtoday, .gdgrid')", swipe)
        strip = self.css.split("  .gdtoday {")[1].split("}")[0]
        self.assertIn("touch-action: pan-x", strip)
        self.assertIn("overflow-x: auto", strip)

    def test_one_saying_per_fact_in_the_guides_furniture(self):
        # Four things said the same thing: the header's meta, the strip's
        # label, its "on air until", and the hero (operator, 2026-09-03:
        # "a little crazy"). The header names the card, the strip names the
        # day, and the hero is the only place that says what is on.
        self.assertNotIn("guideMeta", self.js)
        self.assertNotIn('id="guideMeta"', self.html)
        self.assertIn("if (headMeta) headMeta.textContent = now.label;", self.js)
        hero = self.js.split("const tail = document.createElement")[1][:400]
        self.assertIn("'until ' + until", hero)

    def test_the_guides_header_wears_the_cards_own_chips(self):
        for el in ('id="gdHelpBtn"', 'id="gdThemeBtn"', 'id="gdSigninBtn"',
                   'id="gdGearBtn"'):
            self.assertIn(el, self.html)
        # Offered by the same answers the card's own corner reads, so one
        # switch governs both and there is no second copy to drift.
        for name in ("gdHelpBtn", "gdThemeBtn", "gdGearBtn", "gdSigninBtn"):
            self.assertIn("set('" + name + "'", self.js)

    def test_the_week_leads_and_the_shelf_follows(self):
        # A show on the roster with no hour on the schedule was listed
        # among the ones actually airing, which reads as a station running
        # seventeen shows when twelve are on (operator, 2026-09-03). The
        # week leads; the rest sit under their own quiet heading, and the
        # operator can leave them out of the card entirely.
        import settings as settings_store

        self.assertTrue(settings_store.load().get("guide_shelved_shows"))
        self.assertIn('"guideShelved": bool(cfg.get("guide_shelved_shows", True))',
                      self.live_py)
        self.assertIn('id="guideShelf"', self.html)
        self.assertIn('id="guide_shelved_shows"',
                      (REPO / "web-widget" / "panel.html").read_text(encoding="utf-8"))
        block = self.js.split("const airs = new Set(runs.map")[1][:2600]
        self.assertIn("shows.filter((s) => airs.has(s.id))", block)
        self.assertIn("shows.filter((s) => !airs.has(s.id))", block)
        self.assertIn("guideShelved !== false", block)
        self.assertIn("Not on the schedule", block)
        # There WAS a count above the list — "N shows this week", named
        # from the week rather than the roster so twelve shows could not
        # read as seventeen. The three-faces redesign hid its row in CSS
        # without removing the write, so it was computed on every poll and
        # seen by nobody, and this assertion went on passing over a blank
        # spot because it greps the source. Retired at the operator's word
        # (2026-09-05): the split itself is what answered the 2026-09-03
        # complaint, and the shelf below carries its own count. The Up
        # today head stays; it never held this number.
        # The whole section folds, and starts folded: these shows are not
        # this week's business, so they cost one line until asked for.
        self.assertIn("let guideShelfOpen = false;", self.js)
        self.assertIn("shelf.classList.toggle('min', !guideShelfOpen);", block)
        self.assertIn("guideShelfOpen = shelf.classList.toggle('min') === false;",
                      block)
        self.assertIn(".gdshelf.min .gdrow { display: none; }", self.css)

    def test_the_way_back_up_never_sits_on_the_end_of_the_week(self):
        # The floating button was covering the shelved section's own
        # heading (operator, 2026-09-03), so the scroll area keeps a foot
        # the height of the button plus its offset.
        block = self.css.split("  .gdscroll {")[1].split("}")[0]
        self.assertIn("padding: 0 16px 56px", block)

    def test_the_station_says_what_is_on_not_the_clock(self):
        # The grid says what is SCHEDULED; the station's own now-playing
        # says what is PLAYING, and a takeover parts them. Reading the
        # clock alone named the scheduled show while another was on — a
        # show listed for a different time, shown as current (operator,
        # 2026-09-03). The clock is the fallback for a station that will
        # not say.
        facts = self.js.split("function guideFacts()")[1].split("\n  }\n")[0]
        self.assertIn("const stationId = (g.onAir && g.onAir.id) || '';", facts)
        self.assertIn("const liveId = stationId || (ownMix || !clock ? '' : clock.id);", facts)
        self.assertIn("stationId && (!clock || clock.id !== stationId)", facts)
        # Nothing in the strip is lit then: lighting the scheduled block
        # would be the lie this fixes.
        self.assertIn("if (r === onAir && !offSchedule) b.classList.add('on');", self.js)
        # Named a takeover when the station says a pin is up.
        self.assertIn("f.pin ? 'Takeover' : 'Off schedule'", self.js)
        self.assertIn('"override": _override(raw)',
                      (AGENT_WORKER / "api" / "guide.py").read_text(encoding="utf-8"))

    def test_an_open_guide_follows_the_air(self):
        # It painted on open and held its read for five minutes, so
        # sitting on it through a show change showed the old one until you
        # left and came back. Every poll repaints from what it has; a poll
        # that says the SHOW changed throws the read away.
        block = self.js.split("function guideFollowsTheAir")[1][:600]
        # …and so does a poll after a read that FAILED. A guide opened in
        # the seconds after a redeploy got a 503, painted the empty week's
        # "hasn't published its week yet" over a seventeen-show grid, and
        # kept it for as long as it stayed open, because only a show change
        # asked again (operator's phone, 2026-09-05). The flag is the
        # second trigger on the same line.
        self.assertIn("if (changed || guideFailed) loadGuide(true);", block)
        self.assertIn("else if (guideData) paintGuide();", block)
        self.assertIn("guideFailed = true;", self.js.split("async function loadGuide")[1][:900])
        self.assertIn("guideFollowsTheAir();", self.js.split("function paintListenChip")[1][:1200])
        # And a repaint must not close the row somebody is reading.
        self.assertIn("const guideOpenRows = new Set();", self.js)
        self.assertIn("guideOpenRows.has(show.id)", self.js)

    def test_the_on_air_card_opens_folded_everywhere(self):
        # It USED to open itself when the scroller had 420px of room —
        # landscape left about 270 and the card alone was 639, so it arrived
        # filling the letterbox. Two things retired that rule (operator's
        # phone, 2026-09-05): a real show's open hero is 908px, taller than
        # a phone's whole scroller, so opened by default it buried the
        # listing the guide exists for; and the measurement depended on
        # WHEN it ran — a paint while the face was still hidden read 0px
        # and folded for the session, so one phone showed both defaults.
        # Folded with the chevron is the design; open is the reader's
        # press, and that press still outranks it for the session.
        self.assertIn("let guideHeroOpen = null;", self.js)
        self.assertIn("if (guideHeroOpen === null) guideHeroOpen = false;", self.js)
        self.assertNotIn("sc.clientHeight >= 420", self.js)

    def test_the_week_can_be_read_as_a_grid(self):
        # Operator, 2026-09-03: a button that paints the schedule as a grid.
        # Seven day rows over one hour ruler, the hour now marked, and a
        # block is a way INTO the show rather than a dead tile.
        # 2026-09-08: the mark runs down ALL SEVEN, not just today's — "the
        # line for current time only goes through todays but would be better
        # if it stripes down all the weeks". It is a column every row is
        # read against, so it is built once and appended per row; the
        # stylesheet gives today's the strength and the rest its shadow.
        for el in ('id="guideGrid"', 'id="guideViewDay"', 'id="guideViewWeek"'):
            self.assertIn(el, self.html)
        self.assertIn("function paintGuideGrid", self.js)
        self.assertIn("function setGuideView", self.js)
        grid = self.js.split("function paintGuideGrid")[1][:5200]
        # Every run that TOUCHES a day is drawn on it, clipped — a show
        # from last night fills this morning instead of leaving it blank.
        self.assertIn("r.start < end && r.end > start", grid)
        self.assertIn("Math.max(0, r.start - start)", grid)
        self.assertIn("function nowMark", self.js)
        mark = self.js.split("function nowMark")[1][:300]
        self.assertIn("gdnowmark", mark)
        self.assertIn("(now.hour + 0.5) / 24 * 100", mark)
        # Appended INSIDE the per-day loop, so every row carries one — the
        # `dayIndex === now.dayIndex` guard that made it today's alone is
        # what this replaced.
        self.assertIn("cells.appendChild(nowMark(now));", grid)
        self.assertNotIn("if (dayIndex === now.dayIndex) {", self.js)
        self.assertIn(".gdgridrow.today .gdnowmark { opacity: .85; }", self.css)
        self.assertIn("setGuideView('day'); openInList(r.id)", grid)
        self.assertIn(".gdcells {", self.css)
        self.assertIn("grid-template-columns: repeat(24, var(--gd-hour))", self.css)

    def test_the_grid_says_how_much_of_the_day_is_on_screen(self):
        # Rotating is not always on offer — a folded phone, a screen in a
        # car (operator, 2026-09-03) — so the span is a control, and it
        # names hours rather than a zoom level. The hour's width follows
        # from the span and the room, so the grid fills its width exactly.
        for el in ('id="guideSpan6"', 'id="guideSpan12"', 'id="guideSpan24"'):
            self.assertIn(el, self.html)
        self.assertIn("const GUIDE_SPANS = [6, 12, 24];", self.js)
        self.assertIn("room / effectiveSpan()", self.js)
        # The default is re-decided from the room, never written into the
        # reader's choice: the grid measures 0 while hidden, and filling it
        # in on the first paint locked a rotated phone to six hours.
        span = self.js.split("function effectiveSpan")[1][:300]
        self.assertIn("if (guideSpanChoice) return guideSpanChoice;", span)
        self.assertIn("guideRoom() >= 620 ? 12 : 6", span)
        # Turning a phone on its side changes the room.
        self.assertIn("if (guideOpen && guideView === 'week') "
                      "{ applyGuideSpan(); repaintGuideGrid(); }", self.js)

    def test_a_block_too_narrow_for_its_name_carries_a_short_form(self):
        # "U…" tells a reader nothing, so a block used to carry the full
        # name or nothing at all — and at six hours across a phone that is a
        # week of coloured bars with the key scrolled off the bottom: "i
        # want to be able to see the schedule names or initials in the areas
        # without any key" (operator, 2026-09-08).
        #
        # The name steps DOWN through forms that are each still readable AS
        # a name — never a cut-off stub. The ladder is what this pins.
        self.assertIn("function fitsChars", self.js)
        self.assertIn("function blockLabel", self.js)
        # The hour's width is passed IN: paintGuideGrid measures it before
        # it empties the grid, because measuring afterwards cost the reader
        # their scroll position on every poll.
        self.assertIn("const shortened = blockLabel(label, span, hourPx);",
                      self.js)
        ladder = self.js.split("function blockLabel")[1][:900]
        # 1. the whole name, 2. the name without the tagline the station
        # hangs off it after a middle dot, 3. the significant words,
        # 4. the first of them, 5. the initials — and nothing at all in a
        # block too narrow to hold even two characters.
        self.assertIn("if (room < 2) return '';", ladder)
        self.assertIn("if (full.length <= room) return full;", ladder)
        self.assertIn("full.split('" + chr(92) + "u00b7')[0].trim()", ladder)
        self.assertIn("GUIDE_STOPWORDS.includes(w.toLowerCase())", ladder)
        self.assertIn("kept.map((w) => w[0]).join('').toUpperCase()", ladder)
        # No time inside a block — its place and the ruler say when.
        self.assertNotIn("gdcelltime", self.js)
        self.assertNotIn("gdcelltime", self.css)
        # The key still decodes the ones that fit nothing, and each entry
        # opens its show.
        self.assertIn("On the air this week", self.js)
        self.assertIn(".card .gdkeyrow {", self.css)

    def test_a_show_keeps_one_colour_and_it_comes_from_a_token(self):
        # The station names no colour, so it is derived from the id and the
        # same tone dresses the list's dot and the grid's block. Every tone
        # is mixed from a palette token: nothing here may hardcode a colour
        # (style.css's theming contract).
        self.assertIn("function showTone", self.js)
        self.assertIn("function toneDot", self.js)
        import re
        tones = re.findall(r"\.card \.gdcell\[data-tone=\"\d+\"\] \{ background: ([^;]+);",
                           self.css)
        self.assertEqual(12, len(tones), tones)
        # Assigned IN ORDER over the shows that actually air, so a week
        # inside twelve shows never repeats a colour — a hash put three of
        # the operator's shows in the same red.
        self.assertIn("function airingOrder", self.js)
        self.assertIn("setToneOrder(airingOrder(runs, shows))", self.js)
        for t in tones:
            with self.subTest(tone=t):
                self.assertTrue(t.startswith("color-mix(in srgb, var(--"), t)
                self.assertNotIn("#", t)

    def test_a_host_face_opens_to_a_portrait(self):
        # The pictures are the point of the booth, and 34px of them was a
        # hint (operator, 2026-09-03). The press rides a WRAPPER, because a
        # face that fails swaps the img for initials and a binding on the
        # img went with it.
        self.assertIn("function bindFaceZoom", self.js)
        self.assertIn("bindFaceZoom(fig, p)", self.js)
        self.assertIn(".card .gdzoom.big {", self.css)
        # And it must never toggle the row it sits in.
        zoom = self.js.split("function bindFaceZoom")[1][:600]
        self.assertIn("e.stopPropagation()", zoom)

    def test_the_lit_block_follows_the_stations_clock_not_the_readers(self):
        block = self.js.split("function stationNow")[1][:900]
        self.assertIn("timeZone: tz", block)
        self.assertIn("weekday: 'short'", block)

    def test_the_week_is_one_line_so_a_show_can_cross_midnight(self):
        # The operator's guide shows "10 PM – 6 AM" as one block; a grid
        # read day by day would show two halves. The week is flattened to
        # 168 hours and its ends joined, and everything the card says
        # about time — the strip, "next", the grouped schedule — reads
        # from those runs.
        self.assertIn("const WEEK_H = 168;", self.js)
        wrap = self.js.split("function weekRuns")[1][:900]
        self.assertIn("last.end = WEEK_H + first.end", wrap)
        for fn in ("function nextAiring", "function scheduleGroups", "function echoed"):
            self.assertIn(fn, self.js)
        # The angle rides /guide from now-playing, not from the schedule.
        self.assertIn('"onAir": _on_air(now)',
                      (AGENT_WORKER / "api" / "guide.py").read_text(encoding="utf-8"))

    def test_the_show_on_air_gets_the_hero_and_the_list_marks_it(self):
        # The card reads top to bottom the way the operator asked
        # (2026-09-02): the strip, then the show ON AIR open in full, then
        # the program guide listing every show with the current one
        # outlined. The hero and the rows share one body builder, so the
        # two can never say different things about a show.
        for el in ('id="guideHero"', 'id="guideTop"', 'id="guideScroll"'):
            self.assertIn(el, self.html)
        self.assertIn("function guideHero", self.js)
        self.assertIn("function guideBody", self.js)
        hero = self.js.split("function guideHero")[1][:3000]
        self.assertIn("guideBody(show, cast, angle, runs, now, 'gdherobody')", hero)
        # 2026-09-08: the row grew the takeover control, so the slice that
        # reaches its body builder is longer than it was.
        row = self.js.split("function guideRow")[1][:4200]
        self.assertIn("guideBody(show, cast, angle, runs, now)", row)
        self.assertIn("(live ? ' live' : '')", row)
        self.assertIn(".card .gdrow.live { border-color: var(--coral); }", self.css)

    def test_the_show_on_air_folds_out_of_the_weeks_way(self):
        # It is the tallest thing on the card — 973px against a 812px
        # phone — so reading the week past it meant scrolling (operator,
        # 2026-09-03). Folded it keeps the band, the name and its line.
        # The choice survives a repaint: a poll or a span change must not
        # spring it open under the reader.
        self.assertIn("guideHeroOpen ? '' : ' min'", self.js)
        self.assertIn("guideHeroOpen = box.classList.toggle('min') === false;",
                      self.js)
        # Folded is clamped, not gone (2026-09-04): everything but the
        # show's description hides. The old `.gdherobox.min .gdherobody`
        # display:none was overridden by this block and went in the 11-28
        # dead-rule sweep; this is the rule that actually folds it.
        self.assertIn(
            ".card .gdherobox.min .gdherobody > *:not(.gddesc) { display: none; }",
            self.css)

    def test_the_way_back_up_surfaces_once_the_week_is_scrolled_into(self):
        block = self.js.split("function paintGuideTop")[1][:300]
        self.assertIn("sc.scrollTop < 240", block)
        # Centred, not tucked into the corner (operator, 2026-09-03).
        top = self.css.split("  .card .gdtop {")[1].split("}")[0]
        self.assertIn("left: 50%; transform: translateX(-50%)", top)
        self.assertNotIn("right: 16px", top)
        click = self.js.split("function bindGuideTop")[1][:900]
        # A smooth scroll needs frames; a tab that is not being painted
        # gets none, so the press must still land.
        self.assertIn("sc.scrollTop === was", click)

    def test_the_faces_are_the_cards_footer_band(self):
        # Operator, 2026-09-03: the rounded tray "looks a bit weak and
        # mismatched". It wore the shape this project uses for a SETTING
        # (the panel's On/Off master) and floated over a card whose grammar
        # is full-bleed bands. It is the eyebrow's twin now: flush to the
        # card's edges, one hairline rule, no boxes.
        band = self.css.split("  .facebar {")[1].split("}")[0]
        self.assertIn("left: 0; right: 0; bottom: 0", band)
        self.assertIn("border-top: 1px solid var(--hairline)", band)
        face = self.css.split(".card .facebar .face {")[1].split("}")[0]
        self.assertIn("flex: 1 1 0", face)
        self.assertIn("border: 0", face)
        self.assertNotIn("faceseg", self.css)

    def test_the_row_keeps_the_cards_rounded_corners(self):
        # The card only clips while a sheet is up, so on the phone face the
        # row's square foot stood out past the card's corners at desktop
        # width (operator's web view, 2026-10-02). Clipped, not overflow-
        # hidden — the sliding rule rides 1px above the row — and only where
        # the row sits inside the card (not the phone's fixed foot, not the
        # landscape rail).
        self.assertIn(
            "clip-path: inset(-3px 0 0 0 round 0 0 var(--skin-radius) "
            "var(--skin-radius));", self.css)
        self.assertIn("@media (min-width: 501px) and (orientation: portrait),\n"
                      "         (min-width: 501px) and (min-height: 561px) {",
                      self.css)

    def test_the_lit_rule_follows_the_finger_across_the_band(self):
        # What makes the band a PAGER rather than three buttons: the rule
        # tracks the drag, and only settles when the swipe does.
        self.assertIn('id="faceInd"', self.html)
        self.assertIn("function paintFaceIndicator", self.js)
        move = self.js.split("paintFaceIndicator(from + (to - from)")[1][:120]
        self.assertTrue(move.startswith(" * (incoming ? shown : 1 - shown))"), move)
        # A repaint mid-drag must not snap it back to the face being left.
        self.assertIn("if (!faceDragging) {", self.js)
        self.assertIn(".faceind.dragging { transition: none; }", self.css)

    def test_a_placeholder_picture_becomes_initials(self):
        # The station answers 200 with a 1x1 for a persona that has no
        # picture (p_50fe86 on the operator's own station), so onerror
        # never fires and one pixel gets stretched across the circle. The
        # card's DJ ring already knew this; the guide's faces do now.
        block = self.js.split("const fallback = () =>")[1][:300]
        self.assertIn("img.onerror = fallback", block)
        self.assertIn("naturalWidth <= 1", block)
        # And NOT lazy: these rows are built only when the card opens, and
        # a lazy image in an overlay the browser is not painting never
        # loads at all.
        self.assertNotIn("img.loading = 'lazy'", self.js)


def _phone_surface_block(css: str) -> str:
    """The <=500px block that carries the phone's token values.

    style.css has several `max-width: 500px` media blocks — the faces row's
    own is the first one in the file — so a test that wants the SURFACES
    block has to say which it means.
    """
    for chunk in css.split("@media (max-width: 500px) {")[1:]:
        # The token line is the block's first statement, so a short look is
        # enough to tell it from the faces block earlier in the file.
        if "--sleeve:" in chunk[:1500]:
            # To the next top-level block, not a character count: a fixed
            # 9000 went stale the first time the block grew past it.
            return chunk.split("\n  @media")[0]
    raise AssertionError("the phone surfaces block is gone")


class TestTheCardWearsOneSurfaceFamily(unittest.TestCase):
    """The phone card is a GROUND with things standing on it, and there is
    one answer to "what does a raised thing look like".

    --pine is the ground and --granite is everything raised on it: the dock
    band, the level meter, the action row. The stage, the route cells and the
    station row's heart were the ground's own colour with a border round
    them — which reads as one surface until a station palette colours --bg
    and leaves --surface alone, and then the whole top of the card wears the
    station's tint while the dock under it does not: "the theme color bleeds
    into the transcript box and the off air on air card and the heart
    button… inconsistent with the area below it" (operator, 2026-09-08).
    """

    @classmethod
    def setUpClass(cls):
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")

    def _phone_block(self):
        # The <=500px SURFACES block — where the card takes the page's ground.
        # (There is more than one such media block; this is the one that
        # answers with the phone's own token values.)
        return _phone_surface_block(self.css)

    def test_the_stage_the_route_and_the_heart_take_the_docks_surface(self):
        block = self._phone_block()
        self.assertIn("background-color: var(--pine);", block)   # the card
        rule = block.split(
            "body:not(.panelpage):not(.compact) .card .linebox,")[1].split("}")[0]
        self.assertIn(".card.routed .routeswitch .rcell:not(.on)", rule)
        self.assertIn(".card .stationrow .nplike", rule)
        self.assertIn("background-color: var(--granite);", rule)

    def test_a_chosen_route_keeps_its_own_colour(self):
        # `:not(.on)` and not a bare `.rcell`: the selected cell wears the
        # route's own fill, and a surface rule at this specificity would
        # paint straight over it.
        block = self._phone_block()
        self.assertNotIn(
            "body:not(.panelpage):not(.compact) .card.routed .routeswitch .rcell {",
            block)

    def test_the_embed_is_left_alone(self):
        # 348x320 has no dock band to match, and the compact card's own
        # ground is --granite already, so the well would vanish into it.
        block = self._phone_block()
        for sel in ("body:not(.panelpage):not(.compact) .card .linebox,",
                    "body:not(.panelpage):not(.compact) .card .stationrow .nplike"):
            self.assertIn(sel, block)


class TestThePlayersDockIsTwoBandsThatLineUp(unittest.TestCase):
    """The request row over the strip and its transport, and they read as a
    grid or as a mess.

    Operator, 2026-09-08: the phone button is a second door to a place the
    faces ribbon already goes; the fader stopped at SEND's left edge instead
    of the request field's right one; and the level's eleven bars needed 63px
    of a 40px well, clipped by the `overflow: hidden` that hid the fault.
    Design pass, 2026-10-02: two rows, not three — PAUSE joined the strip
    and carries the level, and the queue got the transport row's height.
    """

    @classmethod
    def setUpClass(cls):
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")

    def test_the_transport_and_send_share_one_tail_width(self):
        dock = self.css.split("  .card .pldock {\n    --dock-tail: 88px;")[1].split("}")[0]
        self.assertIn("display: grid;", dock)
        self.assertIn("grid-template-columns: minmax(0, 1fr) "
                      "minmax(var(--dock-tail), max-content);", dock)
        self.assertIn(
            ".card .pldock .plreq #plReqSend { width: var(--dock-tail); padding: 0; }",
            self.css)

    def test_the_fader_reaches_the_request_fields_edge(self):
        # By construction now: the request row's gap IS the dock's column
        # gap, so the fader — the strip's last item — ends where the field
        # does at whatever gap a surface picks. The 4px that made two
        # different gaps agree went with the level's box, and so did the
        # 620x544 card's 320px cap, which left a fader-sized hole in the
        # strip (operator's web view, 2026-10-02).
        self.assertIn(".card .pldock .plreq { gap: inherit; }", self.css)
        self.assertNotIn(".pldock .plvu { margin-left: 4px; }", self.css)
        self.assertNotIn(".pldock .plvu { margin-left: auto; }", self.css)
        self.assertNotIn("#plVol { max-width: 320px; }", self.css)

    def test_the_queue_opens_on_the_face_that_has_rows(self):
        # An empty Up next greeted the reader with "Nothing queued" while
        # three records sat behind Just played (design review, 2026-10-02).
        # 'next' stays the resting face whenever it has rows, and a tab the
        # reader picks holds; the figure beside a label shows only when
        # there is something to count.
        js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        html = (REPO / "web-widget" / "index.html").read_text(encoding="utf-8")
        tabs = js.split("function paintQueueTabs")[1].split("function paintPlayerButtons")[0]
        self.assertIn("plTab = (!plQueueCounts.next && plQueueCounts.past) ? 'past' : 'next';",
                      tabs)
        self.assertIn("if (!plTabPicked) {", tabs)
        for tab in ("plTabNext", "plTabPast", "plTabBooth"):
            handler = tabs.split(f"$('{tab}').onclick")[1].split("};")[0]
            self.assertIn("plTabPicked = true", handler, tab)
        self.assertIn('Up next<span class="plcount" id="plNextCount"></span></button>', html)
        self.assertIn('Just played<span class="plcount" id="plPastCount"></span></button>', html)
        self.assertIn(".card .pltabs .pltab .plcount:empty { display: none; }", self.css)

    def test_a_record_with_no_length_counts_on_its_own_lines(self):
        # The counting clock of a record the station gave no length for sat
        # alone on the playhead's row — an amber figure over nothing. It rides
        # the record's lines now; the row is for a bar with two ends.
        js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        html = (REPO / "web-widget" / "index.html").read_text(encoding="utf-8")
        self.assertLess(html.index('id="plAlbum"'), html.index('id="plClock"'))
        self.assertLess(html.index('id="plClock"'), html.index('id="plTags"'))
        self.assertIn("['plTrack', 'plAlbum', 'plClock', 'plTags']", js)
        paint = js.split("function paintNowPlaying")[1].split("\n  }\n")[0]
        self.assertIn("const inline = !running && ticking;", paint)
        self.assertIn("if (prog) prog.hidden = !running;", paint)
        self.assertIn("clk.hidden = !inline;", paint)
        self.assertIn(".card .plclock[hidden] { display: none; }", self.css)

    def test_an_empty_booth_is_a_full_width_bar(self):
        # The desktop block's `align-self: start` shrank the well to its own
        # label while the booth was quiet (operator's web view, 2026-10-02).
        # The height stays reserved and nothing stands in for the words —
        # the label centres in it instead.
        well = self.css.split(
            "  .plscroll > .plpanel:not(.plqueue) {")[1].split("}")[0]
        self.assertIn("align-self: stretch", well)
        self.assertIn("min-height: var(--well-h)", well)
        self.assertIn(
            ".plscroll > .plpanel:not(.plqueue):has(> .plpanelbody:empty) {"
            "\n    justify-content: center;", self.css)

    def test_the_level_rides_in_the_transport(self):
        # Where the pause glyph stood, in the button's own ink, and only
        # while the stream plays; stopped, the triangle. Five of the eleven
        # bars — the eleven needed 42px, and the button has a word to carry.
        html = (REPO / "web-widget" / "index.html").read_text(encoding="utf-8")
        play = html.split('<button id="plPlayBtn"')[1].split("</button>")[0]
        self.assertIn('id="plVu"', play)
        self.assertNotIn("plpi-pause", html)
        self.assertNotIn('id="plVu"', html.split('<div class="plctl">')[1].split("</div>")[0])
        # The markup in the order it is read, so a keyboard walks it as seen.
        self.assertLess(html.index('class="plreq"'), html.index('class="plctl"'))
        self.assertLess(html.index('class="plctl"'), html.index('id="plPlayBtn"'))
        self.assertIn(".card .pldock #plPlayBtn .plvu { display: none; }", self.css)
        self.assertIn(".card .player.playing .pldock #plPlayBtn .plvu {", self.css)
        self.assertIn(".card .pldock #plPlayBtn .plvu span { background: currentColor; }",
                      self.css)
        self.assertIn(".card .pldock #plPlayBtn .plvu span:nth-child(n+6) "
                      "{ display: none; }", self.css)

    def test_the_phone_button_stands_down_beside_the_faces_row(self):
        self.assertIn(".card.faces .pldock #plPhoneBtn { display: none; }",
                      self.css)
        # …and only there. An embed and a player-only card have no ribbon,
        # so the button is still the way back.
        self.assertNotIn("\n  .pldock #plPhoneBtn { display: none; }", self.css)

    def test_an_installed_window_scrolls_rather_than_clips(self):
        # The one player surface without the valve: at 790x567 the queue's
        # tabs began at 353px of a 312px middle with overflow hidden, the rows
        # unreachable (2026-10-04).
        self.assertIn("""  @media (display-mode: standalone) and (min-width: 501px),
         (display-mode: minimal-ui) and (min-width: 501px) {
    body:not(.compact) .card .plscroll { overflow-y: auto; scrollbar-width: thin; }""",
                      self.css)

    def test_a_short_installed_window_takes_the_desktop_cards_bands(self):
        # A laptop's installed app is the desktop card's shape, not a phone's,
        # and the phone's numbers need ~780px of window.
        head = self.css.split("    body:not(.compact) .card {\n      --ident-h: 88px;")[0]
        query = head[head.rindex("@media"):]
        self.assertIn("(min-width: 701px) and (display-mode: standalone) and "
                      "(max-height: 779px)", query)
        self.assertIn("(min-width: 701px) and (not (display-mode: standalone))", query)

    def test_the_monogram_scales_with_its_sleeve(self):
        # A fixed 44px put two CJK characters in a stack taller than the
        # desktop card's 76px sleeve whenever a record had no art.
        mono = self.css.split("  .plmono {")[1].split("}")[0]
        self.assertIn("font-size: min(44px, calc(var(--sleeve, 120px) * .36));", mono)
        self.assertIn("white-space: nowrap", mono)

    def test_the_record_is_centred_on_the_phone(self):
        # "the player album art and title should be centered. its weird
        # anchored to the left" (operator, 2026-09-08). The panels under it
        # keep the listing's left-aligned grammar.
        block = _phone_surface_block(self.css)
        art = block.split("body:not(.compact) .card .plartblock {")[1].split("}")[0]
        self.assertIn("align-items: center", art)
        self.assertIn("body:not(.compact) .card .plartblock .plmeta,", block)
        self.assertIn("text-align: center; }", block)
        self.assertIn(
            "body:not(.compact) .card .plartblock .pltags "
            "{ justify-content: center; }", block)

    def test_the_queue_got_the_room_from_the_bands_above_it(self):
        # Up next / Just played / Requests was being cut off, and every
        # number here is one the operator named: a smaller sleeve, a smaller
        # title, less air round the playhead.
        block = _phone_surface_block(self.css)
        self.assertIn("--sleeve: 120px; --well-h: 92px;", block)
        # 19, was 22 (operator, 2026-10-01: "the title of the song is too
        # large and the name and album are slightly too small") — the artist
        # and the record come up the step the title comes down.
        self.assertIn("--hero-title: 19px;", block)
        self.assertIn("--pl-artist: 15px; --pl-release: 13px;", block)
        self.assertIn("body:not(.compact) .card .plprog { height: 32px; }", block)
        # 8/0 over 32px cells, was 10/8 over 38 (operator, 2026-11-28: the
        # tab row "can be a little less tall") — 57px down to 41, and the
        # 16px went to this same list.
        self.assertIn("body:not(.compact) .card .pltabs "
                      "{ padding: 8px 16px 0; }", block)
        self.assertIn("body:not(.compact) .card .pltabs .pltab {\n"
                      "      height: 32px; background: none;", block)

    def test_the_list_is_reachable_where_its_floor_does_not_fit(self):
        # In a phone BROWSER the bar takes the height the installed app gets,
        # and Up next was clipped behind the dock with nothing to scroll to:
        # a 63px group at 360x640, 64 of 104px of list at 360x698 (measured
        # 2026-10-01). The group keeps its two rows; the sheet scrolls only
        # when even those do not fit.
        short = self.css.split(
            "@media (max-width: 700px) and (min-height: 640px) {")[1].split("\n  }")[0]
        self.assertIn("body:not(.compact) .plscroll { overflow-x: hidden; "
                      "overflow-y: auto; }", short)
        self.assertIn("min-height: min-content;", short)
        self.assertNotIn("min-height: 0;", short)
        # …measured from the two rows, not the whole list: an auto height
        # made the floor every record and the sheet scrolled at every size.
        block = _phone_surface_block(self.css)
        self.assertIn("height: calc(var(--plrow-h) * 2); flex: 1 1 auto;", block)

    def test_the_docks_gave_their_room_to_what_is_above_them(self):
        # Operator, 2026-10-01: the pause, send and volume rows "should be
        # smaller and shorter to allow more room for the elements above
        # them", and Call the booth and the You | DJ meter with them. One
        # control height for the phone still — the 620x544 card's 38 — so
        # both docks come down together, and their spacing with them.
        block = _phone_surface_block(self.css)
        self.assertIn("--seg-h: 38px; --control-h: 38px;", block)
        self.assertIn("--dock-gap: 10px; --dock-pad: 10px;", block)
        # The strip was a step under the rows it sat over; it shares the
        # transport's row now (2026-10-02), and one row is one height.
        self.assertNotIn(".pldock .plheart { width: 32px; }", block)
        squares = self.css.split("  .card .pldock .plheart {")[1].split("}")[0]
        self.assertIn("width: var(--control-h); height: var(--control-h);", squares)
        self.assertIn("body:not(.compact) .card .pldock "
                      "{ padding: var(--dock-pad) 16px; }", block)


class TestTheStageSpeaksInOneVoice(unittest.TestCase):
    """The phone face's stage: what the route costs, then what the booth is
    asking — two label-and-sentence steps, both sentences in the box's one
    body voice.

    Operator, 2026-10-01: the open-lines question was "just too bolded and
    sticks out too much. it should look like the other text in that area",
    and ALSO ON THE LINE with its list of doors was "not needed".
    """

    @classmethod
    def setUpClass(cls):
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        cls.js = widget_js()["call.js"]

    def test_a_rule_is_only_drawn_over_something(self):
        # With nothing in the middle the rule was a hairline over an empty
        # box (operator's embed, 2026-10-02).
        self.assertIn(
            ".idleboard .stagerule:has(+ .stagemid:empty) { display: none; }",
            self.css)

    def test_the_embed_shows_the_question_only_where_it_fits(self):
        # The question waits for room in the embed's box (fitStage), and
        # unmeasured it stays off. The one-line label stays either way:
        # hiding it too left the rule introducing nothing — on the station
        # page with open lines up.
        self.assertIn("body.compact .idleboard .stage:not(.roomy) .opensubj "
                      "{ display: none; }", self.css)
        self.assertNotIn("body.compact .idleboard .openhead,", self.css)
        fit = self.js.split("function fitStage")[1].split("function openLine")[0]
        self.assertIn("if (compact) stage.classList.add('roomy');", fit)
        self.assertIn("stage.classList.remove('roomy');", fit)

    def test_the_question_wears_the_sentence_above_it(self):
        say = self.css.split("  .idleboard .stagesay {")[1].split("}")[0]
        subj = self.css.split("  .idleboard .opensubj {")[1].split("}")[0]
        for rule in (say, subj):
            self.assertIn("font: 13px/1.45 var(--font-body)", rule)
            self.assertIn("color: var(--sage)", rule)
        # The amber label over it says whose question it is; the sentence
        # does not have to shout it as well.
        self.assertNotIn("700", subj)

    def test_also_on_the_line_is_gone(self):
        stage = self.js.split("function buildStage")[1].split("function openLine")[0]
        self.assertNotIn("Also on the line", stage)
        self.assertNotIn("alsoOnTheLine", self.js)
        self.assertNotIn("stagefoot", self.js)
        self.assertNotIn(".stagefoot", self.css)

    def test_the_stage_comes_back_after_a_call(self):
        # "Call ended" over an empty box (operator's web view, 2026-10-02).
        # Between the status line and the post-call strip, on every surface
        # — but not the centred board, which sits over the box rather than
        # in its flow.
        board = self.js.split("function paintBoard")[1].split("function buildStage")[0]
        busy = board.split("const busy =")[1].split(";")[0]
        self.assertNotIn("endedBar", busy)
        stage, centred = board.split("fitStage(box);")
        self.assertNotIn("afterCall", stage.split("const afterCall")[1])
        self.assertIn("if (afterCall) { box.hidden = true; return; }", centred)

    def test_the_post_call_strip_wraps_rather_than_cuts(self):
        # "TRANSCRIPT · 4 LINES" needs ~206px and the rating ~164; a 360px
        # phone's strip has 290, and the toggle was cut to "4 LI". The
        # rating's label stays (operator), so the rating takes a second line.
        after = self.css.split("  .after { position: absolute;")[1].split("}")[0]
        self.assertIn("flex-wrap: wrap", after)
        self.assertNotIn(".rate .rlabel { display: none", self.css)

    def test_a_short_box_gives_up_whole_steps(self):
        # On the 725x649 card the open line was drawn straight through
        # TRANSCRIPT and HOW WAS IT? (measured 2026-10-02). The route's
        # premise goes first, then the stage; nothing paints through.
        fit = self.js.split("function fitStage")[1].split("function openLine")[0]
        steps = [fit.index(s) for s in ("stage.classList.add('short')",
                                        "stage.classList.remove('roomy')",
                                        "if (after) box.hidden = true;")]
        self.assertEqual(steps, sorted(steps))
        self.assertIn("paintBoard(live)", fit)      # refit on a turn or unfold
        self.assertIn(".idleboard .stage.short > .stagetop,\n"
                      "  .idleboard .stage.short > .stagerule { display: none; }",
                      self.css)


class TestTheCallsSoundIsOpenedByTheCall(unittest.TestCase):
    """On Android, the call's audio graph lives in a context opened AFTER the
    microphone went live.

    Chrome there fixes a stream's kind when it opens — call audio with a mic
    live, media without — and the context was opened at the Call press, so
    the whole call went out as media. The mic moves Bluetooth earbuds or a
    car onto hands-free and parks the media link, and the ring, the DJ and
    the station came out of the phone's loudspeaker (operator, 2026-10-01:
    "plays the music just fine on my earbuds but once i make a callin to the
    booth it changes to just be speaker phone. similar experience when in my
    car"). Driven end to end against a fake LiveKit with an Android user
    agent: every source lands in the context born after the mic, in both
    pickup orders, and a desktop call is untouched.
    """

    @classmethod
    def setUpClass(cls):
        cls.js = widget_js()["call.js"]

    def test_the_move_runs_once_the_mic_is_live_and_before_its_meter(self):
        start = self.js.split("async function startCall")[1]
        live = start.index("await room.localParticipant.setMicrophoneEnabled(true);")
        move = start.index("moveCallSoundOntoTheCall();")
        meter = start.index("anYou = analyserFor(mic?.track?.mediaStreamTrack);")
        self.assertLess(live, move)
        self.assertLess(move, meter)

    def test_it_is_androids_alone(self):
        # Nowhere else splits a page's sound by kind, and on an iPhone a
        # context opened outside a tap may never start.
        self.assertIn("const SOUND_OPENS_BY_KIND = /Android/i.test(", self.js)
        fn = self.js.split("function moveCallSoundOntoTheCall")[1][:900]
        self.assertIn("if (!SOUND_OPENS_BY_KIND || ctxOpenedInCall) return;", fn)

    def test_a_pickup_that_beat_the_mic_comes_across_whole(self):
        # The DJ's meter included: an analyser left in the closed context
        # read silence for the rest of the call.
        fn = self.js.split("function moveCallSoundOntoTheCall")[1][:900]
        self.assertIn("if (fx || stationMix || djTrack) rebuildGraph();", fn)
        rebuild = self.js.split("function rebuildGraph()")[1][:1200]
        self.assertIn("anDj = analyserFor(djTrack.mediaStreamTrack);", rebuild)
        # The route-change ladder's rung 2 is the same rewire.
        ladder = self.js.split("async function checkAudioAlive")[1][:1400]
        self.assertIn("rebuildGraph();", ladder)

    def test_it_is_given_back_when_the_call_ends(self):
        # Call audio with no call up goes to the EARPIECE on Android — the
        # next ring would be a whisper. Both ways a call ends.
        end = self.js.split("function endCall(remote)")[1][:1800]
        self.assertIn("retireCallSound();", end)
        catch = self.js.split("if (myGen !== callGen || callEnded) return;")[1][:2400]
        self.assertIn("retireCallSound();", catch)
        retire = self.js.split("function retireCallSound()")[1][:500]
        # …unless the next call has already begun, whose own call it is.
        self.assertIn("if (gen !== callGen || !ctxOpenedInCall) return;", retire)


class TestALongTitleStepsDownToFitItsLines(unittest.TestCase):
    """The player's song title, sized to the lines it has (fitTitle).

    A long name used to fall back to the TOP of the ladder — "On the Nature
    of Daylight (Entropy)" at 22px, the loudest thing on the sheet — and was
    still cut off mid-word beside the sleeve on a turned phone (operator,
    2026-10-01: "the title of the song is too large").
    """

    @classmethod
    def setUpClass(cls):
        js = widget_js()["call.js"]
        cls.fit = js.split("function fitTitle")[1].split("function buildPlayerHero")[0]

    def test_one_line_only_from_the_top_two_steps(self):
        # The bottom step never buys a single line: at 411px it drew that
        # name at 15, the artist line's own size, where 360px drew it at 19.
        self.assertIn("for (const px of steps.slice(0, 2)) {", self.fit)

    def test_then_the_largest_step_that_holds_the_whole_name(self):
        # Half a line of slack: the heavy face overhangs its 1.1 line box by
        # ~2px with nothing cut, and a strict compare picked the bottom step
        # for every long name (measured in the stub). A cut line is a whole
        # line over.
        self.assertIn("el.scrollHeight - el.clientHeight < px / 2", self.fit)
        self.assertIn("const size = pick || steps[steps.length - 1];", self.fit)

    def test_a_turned_phone_fits_it_again(self):
        # The fit ran only when the NAME changed, so a step picked for the
        # upright 328px stood beside the sleeve's 216 once the phone turned.
        self.assertIn("window.addEventListener('resize'", self.fit)
        self.assertIn("delete t.dataset.fit;", self.fit)


class TestLandscapeSpendsTheAxisItHas(unittest.TestCase):
    """Rotated, the card is starved of height and given width — so nothing
    may waste the width, and nothing may need more height than the screen.

    Every claim here is an operator note from 2026-09-08, measured in the
    stub at 891x411 before and after.
    """

    @classmethod
    def setUpClass(cls):
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")

    def _band(self):
        return self.css.split(
            "@media (orientation: landscape) and (max-height: 560px) {")[2]

    def test_the_page_is_the_card_and_not_a_screenful_more(self):
        # `min-height` is a floor, not a ceiling: where the browser's 100vh
        # and 100dvh disagree the body stayed at the taller of the two while
        # the card inside it was 100dvh, so the page had a screenful of
        # nothing under the card and scrolled to show it — "regarding
        # landscape on the phone i have to scroll down to see the full page".
        first = self.css.split(
            "@media (orientation: landscape) and (max-height: 560px) {")[1]
        self.assertIn(
            "body:not(.compact) { padding: 0; min-height: 0; height: 100dvh; }",
            first)
        # And NOT `overflow: hidden` with it: voicemail on a 411px-tall
        # screen genuinely totals more than the viewport, and clipping the
        # Hang up row is worse than a short scroll to reach it.
        self.assertNotIn(
            "body:not(.compact) { padding: 0; min-height: 0; height: 100dvh; "
            "overflow: hidden; }", self.css)

    def test_the_levels_fill_the_context_column(self):
        # Identity, station row, then ninety-eight measured pixels of nothing
        # before the route switch — "the wasted space to the left below the
        # album name… so it better fits the transcript box on the right".
        band = self._band()
        self.assertIn('"meters line"', band)
        self.assertNotIn('"sw   meters"', band)
        meters = band.split(
            "body:not(.compact):not(.panelpage) .card.faces .meters {")[1].split("}")[0]
        self.assertIn("grid-area: meters", meters)
        # It no longer opens the dock band — the dock is the right column's.
        self.assertIn("border-top: 0", meters)

    def test_the_booth_well_cannot_paint_over_the_record(self):
        # `align-self: end` in a row that had collapsed under the well's own
        # minimum overflowed UPWARDS: the booth's label behind the sleeve and
        # the playhead's fill through the middle of the quote.
        band = self._band()
        self.assertIn(
            "grid-template-rows: minmax(0, auto) auto minmax(var(--well-h), 1fr);",
            band)
        well = band.split(
            "body:not(.compact):not(.panelpage) .card.faces "
            ".plscroll > .plpanel:not(.plqueue) {")[1].split("}")[0]
        self.assertIn("align-self: stretch", well)
        self.assertNotIn("align-self: end", well)

    def test_the_booth_well_says_as_much_as_its_column_holds(self):
        # The 620x544 card's block clamps this quote to two lines so the
        # queue below it has room, and every landscape width above 700 is
        # inside that block — so a well with 98px of column showed 39px of
        # words and 59px of nothing. Beside the queue rather than above it
        # the well has nobody to take room from.
        band = self._band()
        head = ("body:not(.compact):not(.panelpage) .card.faces" + chr(10)
                + "      .plscroll > .plpanel:not(.plqueue) .plpanelbody {")
        body = band.split(head)[1].split("}")[0]
        self.assertIn("overflow-y: auto", body)
        # `safe`, because a flex box centring content taller than itself
        # pushes the FIRST line out of the scrollable range.
        self.assertIn("align-items: safe center", body)
        qhead = ("body:not(.compact):not(.panelpage) .card.faces" + chr(10)
                 + "      .plscroll .plpanelbody .plquote {")
        quote = band.split(qhead)[1].split("}")[0]
        self.assertIn("-webkit-line-clamp: none", quote)

    def test_the_queue_column_takes_the_columns_height(self):
        # The 620x544 card's block sets `.plqgroup { align-self: start }` and
        # every landscape width above 700 is inside it, so the list stopped
        # at the bottom of itself and left the sheet's lower right empty.
        band = self._band()
        group = band.split(
            "body:not(.compact):not(.panelpage) .card.faces "
            ".plscroll > .plqgroup {")[1][:900]
        self.assertIn("align-self: stretch;", group)

    def test_the_two_segmented_controls_do_not_sit_on_each_other(self):
        # Both were placed in row 1 of the right column, both right-aligned,
        # so 6H|12H|24H was drawn through DAY|WEEK — and with the DAY cell
        # buried there was no way back out of the week view.
        band = self._band()
        # 117, the measured 116.3 rounded up (2026-11-28).
        self.assertIn("--gdspans-w: 117px;", band)
        self.assertIn(".gdscroll > .gdtodayhead:has(~ .gdspans:not([hidden]))",
                      band)
        self.assertIn("padding-right: calc(14px + var(--gdspans-w) + 12px);", band)

    def test_the_week_takes_the_whole_width(self):
        # In week view the hero is `.gdaway`, so the 318px context column was
        # 318px of black beside a grid squeezed into half the screen.
        band = self._band()
        self.assertIn(".gdscroll:has(> .gdgrid:not([hidden])) {", band)
        self.assertIn("grid-template-columns: minmax(0, 1fr);", band)

    def _rule(self, band, selector):
        return band.split(selector + " {")[1].split("}")[0]

    def test_send_is_never_drawn_under_the_transport(self):
        # The request field held a 180px floor (--lreq) inside a box that was
        # itself allowed to shrink below it, so on a 756px cover screen the
        # box gave, its contents did not, and SEND was drawn under PAUSE
        # (operator's phone, 2026-10-01). The box's floor is its own
        # min-content now — SEND and its gap, with the field's width zeroed
        # — and the field is what gives.
        band = self._band()
        pre = "body:not(.compact):not(.panelpage) .card.faces .pldock "
        self.assertNotIn("--lreq", self.css)
        self.assertIn("min-width: min-content",
                      self._rule(band, pre + ".plreq"))
        self.assertIn("width: 0; min-width: 0;",
                      self._rule(band, pre + ".plreq input"))
        # …and the row's two halves stand under the sheet's two columns, so
        # the field starts where the queue does. The dock is a grid with
        # the request row first everywhere else (2026-10-02); on its side it
        # stays one flex row, and the strip leads it.
        self.assertIn("flex: 0 1 318px", self._rule(band, pre + ".plctl"))
        self.assertIn("order: -1;", self._rule(band, pre + ".plctl"))
        self.assertIn("display: flex; flex-direction: row;",
                      self._rule(band, pre.rstrip()))
        self.assertIn("grid-template-columns: 318px minmax(0, 1fr);", band)

    def test_the_route_switch_is_the_call_rows_twin(self):
        # Side by side they are one band read across the card, and they were
        # drawn as two: a shorter switch in smaller type, on a floor 14px
        # lower (operator, 2026-10-01: "similar to size and composition to
        # the call the booth row to its right").
        band = self._band()
        pre = "body:not(.compact):not(.panelpage) .card.faces"
        sw = self._rule(band, pre + " .routeswitch")
        self.assertIn("height: var(--control-h)", sw)
        self.assertIn("margin: 0 0 var(--dock-pad)", sw)
        self.assertIn("height: var(--control-h); font-size: 11px;",
                      self._rule(band, pre + ".routed .routeswitch .rcell"))

    def test_the_record_gets_its_column(self):
        # "the left row doesn't do justice to the song name and title": the
        # name came down to the phone's 19 and is fitted to its lines
        # (fitTitle), the artist and record came up a step, and the chips
        # hold one whole row instead of a second one cut in half.
        band = self._band()
        self.assertIn("--hero-title: 19px;", band)
        self.assertIn("--pl-artist: 15px; --pl-release: 13px;", band)
        self.assertIn("max-height: 20px; overflow: hidden;", self._rule(
            band, "body:not(.compact):not(.panelpage) .card.faces "
                  ".plscroll .pltags"))


class TestTheGuideOffersTheTakeover(_TempStores):
    """The operator's ask, 2026-09-08: "on the schedule should have a button
    to switch DJ's right now, basically a show takeover… and for all items
    including those not on the schedule. If a usertype has permission to
    change the dj/takeover, then they should have permission to do this from
    this page".

    So the gate is the SETTING, not the panel's admin write check — the same
    `allow_takeover` the DJ's own subwave_takeover_show rides — and the
    widget is told the answer rather than working it out.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.js = widget_js()["call.js"]
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        cls.live_py = (AGENT_WORKER / "api" / "live.py").read_text(encoding="utf-8")
        cls.override_py = (AGENT_WORKER / "api" / "override.py").read_text(
            encoding="utf-8")

    def test_live_carries_this_callers_own_answer(self):
        # Beside openLinesTrigger and ABOVE the early return, not beside
        # canAsk: canAsk exists only when the help button is on, and this
        # offer must not depend on an unrelated setting.
        self.assertIn('out["takeoverMine"] = settings_store.tier_reaches(',
                      self.live_py)
        self.assertIn('cfg_now.get("allow_takeover"), tier)', self.live_py)
        head = self.live_py.split("def _for_this_caller")[1]
        self.assertLess(head.index('out["takeoverMine"]'),
                        head.index('if payload.get("canAsk") is None:'))

    def test_the_widget_reads_the_flag_and_never_guesses(self):
        self.assertIn("function takeoverOffered", self.js)
        fn = self.js.split("function takeoverOffered")[1][:200]
        self.assertIn("takeoverMine", fn)
        # The row is built from it, and the shelved shows use the same
        # builder — "for all items including those not on the schedule".
        row = self.js.split("function guideRow")[1][:4200]
        self.assertIn("if (takeoverOffered()) {", row)
        self.assertIn("guideRow(show, personas, runs, now, '', false)", self.js)

    def test_the_pinned_show_carries_the_way_back(self):
        # Keyed to the PIN, not to what is on air: a takeover lands at the
        # next track boundary, and until then the thing just done would have
        # no row to be undone from.
        row = self.js.split("function guideRow")[1][:4200]
        self.assertIn("const pin = guidePin();", row)
        self.assertIn("pin.showId === show.id", row)
        self.assertIn("if (pinned) sub.appendChild(takeoverBtn(show.id, true));", row)
        self.assertIn("else if (!live) sub.appendChild("
                      "takeoverBtn(show.id, false));", row)

    def test_it_rides_the_second_line_and_not_the_show_name(self):
        # It began beside the flag and the chevron on the title line, and at
        # 360px "THE TRAIL AHEAD" came out "THE TRAIL AH..." — the show's own
        # name given up for a control. The line under it carries a genre and
        # a DJ and then a third of the row in white space.
        self.assertIn("const subt = document.createElement('span'); "
                      "subt.className = 'gdrowsubt';", self.js)
        line = self.css.split("  .card .gdrowsub {")[1].split("}")[0]
        self.assertIn("display: flex", line)
        text = self.css.split("  .card .gdrowsub .gdrowsubt {")[1].split("}")[0]
        self.assertIn("flex: 0 1 auto; min-width: 0;", text)
        self.assertIn("text-overflow: ellipsis", text)
        self.assertIn(".card .gdrowsub .gdtake { margin-left: auto; }", self.css)

    def test_the_press_says_what_actually_happened(self):
        btn = self.js.split("function takeoverBtn")[1][:2400]
        # A pin is not instant and the button must not claim it is.
        self.assertIn("'At the break'", btn)
        self.assertIn("const TAKEOVER_MINUTES = 60;", self.js)
        # The row underneath is a button too.
        self.assertIn("e.stopPropagation();", btn)
        # The caller's code rides it, like every other write the card makes.
        self.assertIn("keyHeaders({ 'Content-Type': 'application/json' })", btn)
        # And the week is re-read, so the button finds itself changed.
        self.assertIn("loadGuide(true);", btn)

    def test_the_endpoint_checks_the_same_gate_for_itself(self):
        self.assertIn("def _takeover_allowed", self.override_py)
        gate = self.override_py.split("def _takeover_allowed")[1][:1400]
        # The phone's own door first — a code-gated line will not even say
        # who is asking — then the permission against the caller's tier.
        self.assertIn("if not _guest_ok(request):", gate)
        self.assertIn('settings_store.load().get("allow_takeover"), '
                      "caller_tier(request))", gate)
        # Whoever may set one may lift one; the admin check still passes.
        self.assertIn(
            "if not (_write_allowed(request) or _takeover_allowed(request)):",
            self.override_py)

    def test_the_window_is_clamped_here_rather_than_refused_there(self):
        # The station answers 400 for an out-of-range window, which reaches
        # a caller as "that didn't work" for a number we could have fixed.
        setter = self.override_py.split("async def handle_override_set")[1]
        self.assertIn("max(StationClient.TAKEOVER_MIN_MINUTES,", setter)
        self.assertIn("min(StationClient.TAKEOVER_MAX_MINUTES, asked or 60))",
                      setter)
        # showId must be STATED — `null` is Default programming and absent
        # is a mistake, and the two must not read the same.
        self.assertIn('if "showId" not in body:', setter)

    def test_a_pin_drops_the_weeks_cache(self):
        # /guide is held five minutes, which is right for a listing that
        # changes weekly and wrong the moment this server is what changed it.
        guide_py = (AGENT_WORKER / "api" / "guide.py").read_text(encoding="utf-8")
        self.assertIn("def forget()", guide_py)
        self.assertIn('_guide_cache["data"] = None', guide_py)
        self.assertIn("guide.forget()", self.override_py)

    def test_the_control_wears_the_cards_own_vocabulary(self):
        rule = self.css.split("  .card .gdtake {")[1].split("}")[0]
        # An outline, never a fill — the card allows one filled button per
        # state and the guide's is not this.
        self.assertIn("background: transparent", rule)
        self.assertIn("border: 1px solid var(--coral)", rule)
        # Coral is the station's side of the line; the hand-back undoes it.
        self.assertIn(".card .gdtake.back { border-color: var(--cool); "
                      "color: var(--cool); }", self.css)
        # A 24px control still needs a thumb's worth of box.
        self.assertIn(".card .gdherofold, .card .gdshelfcap, .card .gdtake,",
                      self.css)
        self.assertIn(".card .gdherofold::after, .card .gdtake::after,", self.css)


class TestNotOnTheScheduleReadsAsAHeading(unittest.TestCase):
    """"the not on the schedule bar at the bottom is kinda hard to noticed,
    maybe use similar accent colors as the program guide header" (operator,
    2026-09-08). PROGRAMME GUIDE and PROGRAMMING are both a coral label with
    a coral pip; alpenglow ink on granite made this the one section heading
    on the face that was not."""

    @classmethod
    def setUpClass(cls):
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")

    def test_the_bar_wears_the_faces_accent(self):
        # The rule that actually paints is the SHELF-scoped one — the base
        # `.card .gdshelfcap` is out-specified by it, and dressing that one
        # instead changes nothing on screen.
        rule = self.css.split("  .card .gdshelf .gdshelfcap {")[1].split("}")[0]
        self.assertIn("color: var(--coral)", rule)
        self.assertIn("border-left: 2px solid var(--coral)", rule)
        self.assertIn("color-mix(in srgb, var(--coral) 40%, var(--edge))", rule)
        # The count stays quiet: the heading is the thing to be found.
        self.assertIn(".card .gdshelf .gdshelfn {\n"
                      "    margin-left: auto; color: var(--sage-dim); "
                      "font-weight: 400;\n  }", self.css)


class TestAShowHasALinkOfItsOwn(unittest.TestCase):
    """"would be good to be able to share a link to the guide page for a
    specific dj… copy a share link (icon) on the guide page and it will bring
    to that dj writeup" (operator, 2026-11-15). The rows open in place, so
    there was no address for one — the link is the card's own URL with a
    `#show/<id>` fragment, and arriving on it opens the guide on that row."""

    @classmethod
    def setUpClass(cls):
        cls.js = widget_js()["call.js"]
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        cls.sw = (REPO / "web-widget" / "sw.js").read_text(encoding="utf-8")

    def test_the_link_is_a_fragment_on_the_cards_own_address(self):
        # A fragment never reaches the server, so the service worker's one
        # cached page ('/') still answers it offline; and the query a host
        # page configured the card with is left out — the link is for a
        # reader, not an embed.
        self.assertIn("const SHOW_HASH = '#show/';", self.js)
        link = self.js.split("function showLink(id) {")[1].split("}")[0]
        self.assertIn("location.origin + location.pathname + SHOW_HASH", link)
        self.assertIn("encodeURIComponent(id)", link)
        self.assertNotIn("location.search", link)
        self.assertIn("const home = url.pathname === '/';", self.sw)

    def test_every_open_show_carries_the_button(self):
        # In the BODY, which the listing rows and the on-air hero both build
        # through — so the show on air has one too, and a collapsed row does
        # not wear a control.
        body = self.js.split("function guideBody(show, cast, angle, runs, now, cls) {")[1][:300]
        self.assertIn("body.appendChild(shareRow(show));", body)
        share = self.js.split("function shareRow(show) {")[1].split(
            "function guideBody(")[0]
        self.assertIn("b.className = 'gdshare'", share)
        self.assertIn("showLink(show.id)", share)
        # The row is itself a button: a press on the share control must not
        # fold the write-up it is sharing.
        self.assertIn("e.stopPropagation();", share)
        # Clipboard first; the old select-and-copy where a plain http LAN
        # address is refused the API; the share sheet last.
        order = [share.index("navigator.clipboard.writeText(url)"),
                 share.index("document.execCommand('copy')"),
                 share.index("navigator.share(")]
        self.assertEqual(order, sorted(order))
        self.assertIn("say('Link copied', 'done')", share)

    def test_the_button_is_an_icon_and_says_nothing(self):
        # "i dont need it to say share. i just need the share icon" (operator,
        # 2026-11-15). No text node: the words live in the label, and the
        # glyph itself becomes a tick while the link is on the clipboard.
        share = self.js.split("function shareRow(show) {")[1].split(
            "function guideBody(")[0]
        self.assertNotIn("textContent", share)
        self.assertIn("b.setAttribute('aria-label', label);", share)
        self.assertIn("cls === 'done' ? SHARE_DONE : SHARE_MARK", share)
        self.assertIn("const SHARE_ASK = 'Copy a link to this show';", self.js)
        rule = self.css.split("  .card .gdshare {")[1].split("}")[0]
        self.assertIn("width: 28px; height: 24px;", rule)
        self.assertNotIn("font:", rule)

    def test_arriving_on_the_link_opens_the_guide_on_that_show(self):
        self.assertIn("let guideWanted = showFromHash();", self.js)
        # On the first good /live, after the operator's starting face — the
        # link outranks it — and never over a call in progress.
        first = self.js.split("if (first) {")[1].split("} else {")[0]
        # Nor on the full-screen player, which reads the address itself.
        self.assertIn("if (guideWanted && guideOffered() && !inConversation() "
                      "&& !wideWanted()) showFace('guide');", first)
        self.assertLess(first.index("playerStartApplied = true"),
                        first.index("guideWanted && guideOffered()"))
        # The row opens once the week is painted, and only once: a poll must
        # not keep re-opening a row the reader has since closed. An empty
        # (failed) read keeps the want for the retry.
        paint = self.js.split("function paintGuide() {")[1].split(
            "function castOf(")[0]
        self.assertIn("if (guideWanted && shows.length) "
                      "{ openInList(guideWanted); guideWanted = ''; }", paint)
        # A reader already on the page gets the same from a pasted link.
        self.assertIn("window.addEventListener('hashchange'", self.js)

    def test_a_shelved_show_unfolds_its_shelf(self):
        # A show with no hour this week lives under "Not on the schedule",
        # folded to its heading. Opening the row inside a folded section
        # shows the reader nothing.
        fn = self.js.split("function openInList(id) {")[1].split(
            "// One picture, or the initials")[0]
        self.assertIn("$('guideShelf')", fn)
        self.assertIn("guideShelfOpen = true;", fn)
        self.assertIn("shelf.classList.remove('min');", fn)
        # One at a time, the row's own rule.
        self.assertIn("guideOpenRows.clear();", fn)

    def test_the_button_is_quiet_chrome(self):
        rule = self.css.split("  .card .gdshare {")[1].split("}")[0]
        self.assertIn("border: 1px solid var(--edge)", rule)
        self.assertIn("color: var(--sage)", rule)
        self.assertNotIn("--coral", rule)     # nothing on the station moves
        self.assertIn(".card .gdshare.done { color: var(--cool); "
                      "border-color: var(--cool); }", self.css)


class TestSigningOutAsksFirst(unittest.TestCase):
    """"when logging out it should have an are you sure popup. and the icon
    for that should be a bit better. Its a little confusing and blends in"
    (operator, 2026-11-15). One press on a grey padlock used to forget the
    code on the spot; both surfaces now ask, and the card's glyph is a way
    out in the caller's colour."""

    @classmethod
    def setUpClass(cls):
        js = widget_js()
        cls.js, cls.panel_js = js["call.js"], js["panel.js"]
        cls.html = (REPO / "web-widget" / "index.html").read_text(encoding="utf-8")
        cls.panel = (REPO / "web-widget" / "panel.html").read_text(encoding="utf-8")
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")

    def test_the_card_asks_before_it_forgets_the_code(self):
        for el in ('id="confirmPop"', 'id="confirmText"', 'id="confirmYes"',
                   'id="confirmNo"'):
            self.assertIn(el, self.html)
        handler = self.js.split("$('lockBtn').onclick = async () => {")[1][:420]
        self.assertIn("await askConfirm(", handler)
        self.assertLess(handler.index("if (!sure) return;"),
                        handler.index("rememberCallKey('');"))
        # Escape and the scrim are a no; the safe answer takes the focus.
        ask = self.js.split("function askConfirm(text, yesWord, noWord) {")[1].split(
            "$('lockBtn').onclick")[0]
        self.assertIn("if (e.key === 'Escape') done(false);", ask)
        self.assertIn("if (e.target === pop) done(false);", ask)
        self.assertIn("no.focus();", ask)

    def test_a_hidden_dialog_is_really_hidden(self):
        # Trap one of the card's design system: a rule that sets a display
        # outranks the UA's [hidden], so the twin is not optional.
        self.assertIn("  .confirmpop[hidden] { display: none; }", self.css)
        rule = self.css.split("  .confirmpop {")[1].split("}")[0]
        self.assertIn("position: fixed", rule)

    def test_the_glyph_is_a_way_out_in_the_callers_colour(self):
        lock = self.html.split('id="lockBtn"')[0].rsplit("<button", 1)[1] \
            + self.html.split('id="lockBtn"')[1].split("</button>")[0]
        self.assertIn('class="gear signout"', lock)
        self.assertNotIn("<rect", lock)                 # the padlock's body
        self.assertIn('d="M12 7H5.5"', lock)            # the arrow, leaving
        self.assertIn("  .card .gear.signout { color: var(--cool); }", self.css)
        # Sign-in is its mirror — an arrow INTO a door — on all three heads.
        # It used to be the same drawing as a log-out icon.
        self.assertEqual(self.html.count('d="M8 7H2"'), 3)
        self.assertNotIn('d="M11.5 7H5.5"', self.html)

    def test_the_panel_asks_too(self):
        for el in ('id="signoutAsk"', 'id="signoutYes"', 'id="signoutNo"'):
            self.assertIn(el, self.panel)
        press = self.panel_js.split("$('logoutBtn').onclick = () => {")[1].split("};")[0]
        self.assertIn("ask.hidden = false;", press)
        self.assertNotIn("localStorage.removeItem", press)
        # Both credentials go, and only from the yes.
        out = self.panel_js.split("function signOutHere() {")[1].split("\n  }\n")[0]
        self.assertIn("signedOut();", out)
        self.assertIn("rememberCallKey('');", out)
        self.assertIn("$('signoutYes').onclick = signOutHere;", self.panel_js)
        # The dashboard's copy of the button goes through the same question.
        self.assertIn("$('dashLogoutBtn').onclick = () => $('logoutBtn').click();",
                      self.panel_js)


def _body(src: str, head: str, end: str = "\n  }\n") -> str:
    """One function out of a widget script: from its opening line to the
    first line that closes it at the same indent. Text, not a parse — there
    is no JS toolchain here — so the head is the whole opening line."""
    return src.split(head)[1].split(end)[0]


def _code(src: str) -> str:
    """The same text with its `//` comment lines taken out. The comments in
    these files quote the code they replaced, deliberately, and a check that
    something is GONE must not find it in the sentence saying why."""
    return "\n".join(line for line in src.splitlines()
                     if not line.strip().startswith("//"))


class TestAHoldDoesNotOutliveItsCall(unittest.TestCase):
    """setOnAir(true) disables Mute and the talk bar while the DJ has the
    station mic, and only setOnAir(false) ever gave them back. A call that
    ENDS mid-hold never reaches it: endCall resets djOnAir by hand, so the
    next call's all-clear sees no change and returns on its first line —
    and that caller had a dead Mute and a dead "Hold to talk" for a call
    nobody had put on hold (review, 2026-11-15)."""

    @classmethod
    def setUpClass(cls):
        cls.js = widget_js()["call.js"]
        cls.end = _code(_body(cls.js, "  function endCall(remote) {"))

    def test_ending_a_call_gives_both_controls_back(self):
        self.assertIn("if (pttBar) pttBar.disabled = false;", self.end)
        self.assertIn("muteBtn.disabled = false;", self.end)

    def test_the_bar_stops_saying_on_hold(self):
        # paintPtt reads djOnAir for the bar's face, so it has to run AFTER
        # the reset — before it, the bar would be repainted "You're on hold".
        self.assertLess(self.end.index("djOnAir = false; djHasSpoken = false;"),
                        self.end.index("paintPtt();"))

    def test_the_next_calls_all_clear_is_why_endcall_has_to(self):
        # The early return is right — it is what keeps a repeated attribute
        # from replaying the hold — and it is exactly why the restore cannot
        # be left to the next call.
        self.assertIn("if (on === djOnAir) return;",
                      _body(self.js, "  function setOnAir(on) {")[:80])

    def test_a_failed_connect_drops_the_hold_too(self):
        # The connect-failure reset is not endCall. A caller who dials in
        # mid-link is held before the greeting, so a room that joined, was
        # held, and then failed on a blocked mic kept the hold: found driving
        # the stub, where a failed connect left Mute disabled (2026-11-15).
        js = widget_js()["call.js"]
        reset = js.split("THE HOLD GOES WITH THE ATTEMPT")[1].split("room = null;")[0]
        self.assertIn("djOnAir = false;", reset)
        self.assertIn("clearTimeout(holdTimer);", reset)
        self.assertIn("classList.remove('onair')", reset)
        self.assertIn("bar.disabled = false;", reset)
        self.assertIn("muteBtn.disabled = false;", reset)


class TestAGuestKeepsTheirCodeAfterAWrongPassword(unittest.TestCase):
    """Sign-in used to store whatever was typed, ask /live what it bought,
    and on a miss call rememberCallKey('') — forgetting the code that was
    there BEFORE. A guest who mistyped the admin password lost their guest
    tier, and on a private line the phone with it (review, 2026-11-15)."""

    @classmethod
    def setUpClass(cls):
        js = widget_js()
        cls.js, cls.shared = js["call.js"], js["shared.js"]
        cls.signin = _code(_body(cls.js, "  async function submitSignin() {"))

    def test_a_miss_forgets_nothing(self):
        self.assertNotIn("rememberCallKey('')", self.signin)

    def test_the_typed_key_is_judged_before_it_is_stored(self):
        self.assertEqual(self.signin.count("rememberCallKey("), 1)
        store = self.signin.index("rememberCallKey(pw);")
        self.assertLess(self.signin.index("await tierOfKey(pw)"), store)
        self.assertLess(self.signin.index("if (after > before) {"), store)

    def test_the_question_is_asked_without_touching_the_jar(self):
        probe = _body(self.js, "  async function tierOfKey(key) {")
        self.assertIn("fetch('/live', { headers: { 'X-Call-Key': key } })", probe)
        self.assertNotIn("rememberCallKey", probe)
        self.assertNotIn("store.", probe)
        # A key nobody could check has unlocked nothing.
        self.assertIn("catch (e) { return 'open'; }", probe)

    def test_putting_the_old_code_back_would_have_restarted_its_clock(self):
        # Why the fix is "never store it" rather than "store, then restore":
        # the one writer stamps NOW on every write, and that stamp is what
        # the shared-machine expiry reads. Restoring by hand would renew a
        # kiosk session every time somebody typed a wrong password.
        remember = _body(self.shared, "  function rememberCallKey(code) {")
        self.assertIn("store.setItem(CALL_KEY_AT, String(Date.now()));", remember)


class TestTheOffAirCardIsAWholePaint(unittest.TestCase):
    """paintOffAir stopped at the identity lines and two buttons, and
    paintLive returns the moment it has run — so a card left open through a
    show ending kept the route switch and its stage, Text the booth, a heart
    for a record that had stopped, ON THE STATION over an empty title and
    LINES ARE OPEN with an example of what to ask. Its own copy of the door
    rules wrote "Leave a message" as bare text and asked for neither the
    door code nor the caller's tier (review, 2026-11-15)."""

    @classmethod
    def setUpClass(cls):
        cls.js = widget_js()["call.js"]
        cls.off = _code(_body(cls.js, "  function paintOffAir(reason) {"))
        cls.doors = _code(_body(cls.js, "  function paintIdleButtons(d) {"))

    def test_every_band_the_on_air_paint_draws_is_answered(self):
        for line in ("$('djMono').classList.add('hidden');",
                     "if (band) band.hidden = true;",
                     "showWhenLoaded($('npArt'), '');",
                     "paintCardHeart({ cardLike: false });",
                     "paintGuestGate();",
                     "paintIdleLine(d);"):
            with self.subTest(line=line):
                self.assertIn(line, self.off)

    def test_the_doors_come_from_the_one_painter(self):
        self.assertIn("if (!room) paintIdleButtons(d);", self.off)
        self.assertIn("{ onAir: false, reachable: !offline }", self.off)
        # No second copy of the rules, and no bare label behind setBtn's back.
        self.assertNotIn("callBtn.", self.off)
        self.assertNotIn("'Leave a message'", self.off)
        self.assertNotIn("$('vmBtn')", self.off)

    def test_an_older_payload_paints_as_it_always_did(self):
        # `=== false`: a server that does not send the two facts, or a card
        # that has not read /live yet, must not be painted as an empty booth.
        self.assertIn("const offline = d.reachable === false;", self.doors)
        self.assertIn("const offAir = offline || d.onAir === false;", self.doors)

    def test_the_route_and_the_text_line_come_down_with_the_show(self):
        self.assertIn("&& oaDoors.mine !== false && !offAir;", self.doors)
        self.assertIn("const chatButton = !!d.chatEnabled && !lineClosedNow && !offAir",
                      self.doors)

    def test_the_machine_keeps_the_operators_words_and_its_gates(self):
        button = self.doors.split("const vmButton =")[1].split(";")[0]
        for gate in ("!offline", "!needsCode", "d.voicemailMine !== false"):
            with self.subTest(gate=gate):
                self.assertIn(gate, button)
        self.assertIn("} else if (vmHere && !vmButton "
                      "&& !(offAir && d.voicemailMine === false)) {", self.doors)
        morph = self.doors.split("} else if (vmHere && !vmButton")[1].split(
            "} else if (offAir) {")[0]
        self.assertIn("setBtn(callBtn, 'vm', 'mail',", morph)
        self.assertIn("word('vm_button', 'Leave a message')", morph)

    def test_an_empty_booth_says_so_on_the_button(self):
        self.assertIn("callBtn.textContent = 'Nobody to call';", self.doors)
        # Offline outranks every switch: nothing answers, the machine included.
        self.assertLess(self.doors.index("if (offline) {"),
                        self.doors.index("} else if (lineClosedNow) {"))
        # And a code is only asked for off air when the machine is behind it.
        self.assertIn("} else if (needsCode && (!offAir || machineOn)) {", self.doors)

    def test_the_board_never_says_open_over_an_empty_booth(self):
        board = self.js.split("function paintBoard")[1].split("function buildStage")[0]
        self.assertIn("const anyLive = onAir && ways.some((w) => w[1]);", board)

    def test_both_cards_say_their_sentence_from_one_place(self):
        line = _body(self.js, "  function paintIdleLine(d) {")
        self.assertIn("if (room || inConversation()) return;", line)
        self.assertIn("paintBoard(d);", line)
        self.assertIn("paintIdleLine(d);",
                      _code(_body(self.js, "  function paintLive(d, first) {")))


class TestSpaceBelongsToTheButtonThatHasFocus(unittest.TestCase):
    """Space is the hold on both talk bars, heard on the window. Both
    listeners stood down only for INPUT and TEXTAREA and then called
    preventDefault — so a keyboard user focused on Hang up, Mute or "Send to
    booth" who pressed Space opened the mic or started a take, and the
    button never fired (review, 2026-11-15)."""

    @classmethod
    def setUpClass(cls):
        cls.js = widget_js()["call.js"]
        cls.theirs = _body(cls.js, "  function spaceIsTheirs(e, bar) {")
        cls.ptt = _code(_body(cls.js, "  (function bindPtt() {", "\n  })();\n"))
        cls.studio = _code(_body(cls.js, "  (function bindVmRec() {", "\n  })();\n"))

    def test_a_focused_control_keeps_its_key(self):
        for what in ("input", "textarea", "select", "button", "a, ",
                     '[role="button"]'):
            with self.subTest(control=what):
                self.assertIn(what, self.theirs)

    def test_the_bar_itself_is_still_the_hold(self):
        self.assertIn("return !!t && t !== bar;", self.theirs)

    def test_both_listeners_ask_the_one_question(self):
        self.assertIn("if (spaceIsTheirs(e, bar)) return;", self.ptt)
        self.assertIn("if (spaceIsTheirs(e, btn)) return;", self.studio)
        self.assertNotIn("t.tagName === 'INPUT'", _code(self.js))

    def test_the_key_is_not_taken_before_it_is_asked_for(self):
        for name, block in (("call", self.ptt), ("studio", self.studio)):
            with self.subTest(surface=name):
                down = block.split("addEventListener('keydown', (e) => {")[1]
                self.assertLess(down.index("spaceIsTheirs"),
                                down.index("e.preventDefault();"))

    def test_a_release_answers_to_the_press_not_to_where_focus_went(self):
        # Asking the target again on the way up would leave the mic open
        # behind a caller who tabbed onto a button mid-sentence.
        up = self.ptt.split("addEventListener('keyup', (e) => {")[1].split("});")[0]
        self.assertIn("if (e.code !== 'Space' || !spaceHeld) return;", up)
        self.assertNotIn("spaceIsTheirs", up)
        self.assertIn("setMicOpen(false);", up)


class TestTheCardSpeaksToAScreenReader(unittest.TestCase):
    """index.html had no live region at all: "No answer", "That code is not
    right" and "your request went in" were printed and never said. One
    polite region now, off screen — and deliberately NOT the transcript,
    which the smooth reveal rewrites a dozen times a sentence (review,
    2026-11-15)."""

    MIRRORED = ("statusText", "guestMsg", "setupPwMsg", "plReqMsg", "plOpFlash")

    @classmethod
    def setUpClass(cls):
        cls.js = widget_js()["call.js"]
        cls.html = (REPO / "web-widget" / "index.html").read_text(encoding="utf-8")
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")

    def test_the_page_has_one_polite_region(self):
        self.assertIn('<div class="srsay" id="srSay" role="log" '
                      'aria-live="polite"></div>', self.html)
        self.assertEqual(self.html.count("aria-live="), 1)

    def test_the_region_is_clipped_never_hidden(self):
        # A region that is not rendered when its text arrives is not
        # announced — which is why the visible lines cannot be it: each is
        # display:none while empty.
        rule = self.css.split("  .srsay {")[1].split("}")[0]
        self.assertIn("clip-path: inset(50%)", rule)
        self.assertNotIn("display", rule)
        self.assertNotIn("visibility", rule)
        # Pinned to the corner, so it cannot add a pixel to the page or to
        # the height an embed reports.
        self.assertIn("position: absolute; top: 0; left: 0;", rule)
        self.assertIn("  #status:has(#statusText:empty) { display: none; }", self.css)

    def test_the_cards_own_lines_are_mirrored_into_it(self):
        wired = "[" + ", ".join(f"'{i}'" for i in self.MIRRORED) + "].forEach((id) => {"
        self.assertIn(wired, self.js)
        for el in self.MIRRORED:
            with self.subTest(el=el):
                self.assertIn(f'id="{el}"', self.html)

    def test_a_line_the_poll_rewrites_is_said_once(self):
        mirror = self.js.split("['statusText', 'guestMsg'")[1][:1000]
        self.assertIn("if (now === was) return;", mirror)

    def test_the_transcript_is_never_the_region(self):
        for el in ("captions", "ticker"):
            with self.subTest(el=el):
                tag = re.search(rf'<div[^>]*id="{el}"[^>]*>', self.html).group(0)
                self.assertNotIn("aria-live", tag)
                self.assertNotIn("role=", tag)
                self.assertNotIn(f"'{el}'", self.js.split(
                    "['statusText', 'guestMsg'")[1][:120])
        # …and the reveal itself says nothing on its way to the whole line.
        self.assertNotIn("say(", _body(self.js, "  function smoothTo(el, text) {"))

    def test_a_finished_text_is_read_once_and_whole(self):
        add = _body(self.js, "  function addCaption(id, who, text, final, force) {")
        # Typed text only: on a voice call the DJ's voice has already said
        # it, and a reader repeating it would talk into the open microphone.
        self.assertIn("if (final && who === 'dj' && chatOpen) say(", add)

    def test_a_receipt_is_read_out(self):
        line = _body(self.js, "  function addSystemLine(icon, label, detail, force) {")
        self.assertIn("say(label + (detail ? ' — ' + detail : ''));", line)

    def test_a_resumed_chat_is_not_read_back(self):
        hold = self.js.index("sayHeld = true;")
        replay = self.js.index("(msg.turns || []).forEach(")
        self.assertLess(hold, replay)
        self.assertLess(replay, self.js.index("sayHeld = false;", replay))
        self.assertIn("if (!sayBox || !t || sayHeld || previewMode) return;", self.js)


class TestTheInstalledWindowWearsTheCardsColour(unittest.TestCase):
    """index.html ships two theme-color metas keyed on the OS scheme and
    nothing rewrote them: the installed app's title bar stayed OS-dark over
    a card the viewer had turned light, and never took a station palette
    (review, 2026-11-15)."""

    @classmethod
    def setUpClass(cls):
        cls.js = widget_js()["call.js"]
        cls.html = (REPO / "web-widget" / "index.html").read_text(encoding="utf-8")
        cls.sync = _body(cls.js, "  function syncThemeColor() {")

    def test_the_colour_is_read_back_from_the_page(self):
        # Not worked out from the choice: theme, skin and palette reach the
        # background by three routes, and the computed colour cannot disagree
        # with what is on screen.
        self.assertIn("getComputedStyle(document.body).backgroundColor", self.sync)

    def test_both_metas_get_it(self):
        self.assertEqual(self.html.count('<meta name="theme-color"'), 2)
        self.assertIn("document.querySelectorAll('meta[name=\"theme-color\"]')",
                      self.sync)

    def test_every_route_a_colour_arrives_by_ends_in_it(self):
        for head in ("  function applyThemeChoice(choice) {",
                     "  function applyTokens(tokens) {"):
            with self.subTest(route=head.strip()):
                self.assertIn("syncThemeColor();", _body(self.js, head))
        # The operator's configured theme and skin, on the first /live…
        first = _code(_body(self.js, "  function paintLive(d, first) {"))
        self.assertLess(first.index("applyConfiguredTheme(d.theme, d.stationTheme);"),
                        first.index("syncThemeColor();"))
        # …the cached palette, before it…
        self.assertIn("  paintThemeGlyph();\n  syncThemeColor();\n  refreshLive();\n",
                      self.js)
        # …and the OS flipping under "follow the device".
        self.assertIn("osScheme.addEventListener('change', syncThemeColor);", self.js)

    def test_a_frame_and_a_see_through_page_are_left_alone(self):
        self.assertIn("if (framed) return;", self.sync)
        self.assertIn(r"/^rgba\(.*,\s*0\)$/.test(bg)", self.sync)


class TestTheLauncherPillKnowsWhatTheCardWillSay(unittest.TestCase):
    """The embed's trigger read the pause switch and the machine and nothing
    else, so it said "Call the DJ" over a card that opens on "Nobody on
    air", on "Station offline", or on a box asking for a code (review,
    2026-11-15)."""

    @classmethod
    def setUpClass(cls):
        cls.embed = (REPO / "web-widget" / "embed.js").read_text(encoding="utf-8")
        cls.state = _code(_body(cls.embed, "    function triggerState(d) {",
                                "\n    }\n"))

    def test_it_reads_the_three_facts_it_was_missing(self):
        for fact in ("d.reachable === false", "d.onAir === false",
                     "d.guestRequired"):
            with self.subTest(fact=fact):
                self.assertIn(fact, self.state)

    def test_it_resolves_in_the_cards_order(self):
        order = [self.state.index(s) for s in (
            "if (d.reachable === false)", "if (closed)",
            "if (d.guestRequired)", "if (d.onAir === false)")]
        self.assertEqual(order, sorted(order))

    def test_off_air_the_machine_is_the_only_door(self):
        self.assertIn("return machineOn && d.voicemailMine !== false", self.state)
        self.assertIn('{ dead: true, text: "Nobody on air" }', self.state)
        self.assertIn('{ dead: true, text: "Station offline" }', self.state)

    def test_a_private_line_says_so_and_stays_pressable(self):
        # The pill cannot see a code stored inside the frame's origin, so it
        # says the one thing true either way — and the card is where a code
        # goes, so it must still open.
        self.assertIn('if (d.guestRequired) return { dead: false, '
                      'text: "🔒 Private line" };', self.state)

    def test_a_dead_pill_never_strands_a_call(self):
        # The trigger is also the only way back to a collapsed panel, and a
        # show can end while that panel is holding a call.
        self.assertIn("trigger.disabled = st.dead && !iframe;", self.embed)


class TestStudioPlaybackStopsAndCleansUp(unittest.TestCase):
    """The review's Play minted a fresh object URL per press and revoked
    none, said "Play" while playing, and restarted the clip on a second
    press instead of stopping it (review, 2026-11-15)."""

    @classmethod
    def setUpClass(cls):
        cls.js = widget_js()["call.js"]
        cls.html = (REPO / "web-widget" / "index.html").read_text(encoding="utf-8")
        cls.stop = _body(cls.js, "  function vmStopPlayback() {")
        cls.press = _code(_body(cls.js, "  $('vmPlayBtn').onclick = () => {",
                                "\n  };\n"))

    def test_one_url_at_a_time_and_it_is_given_back(self):
        self.assertEqual(_code(self.js).count("URL.createObjectURL(vmClip)"), 1)
        self.assertIn("vmPlayUrl = URL.createObjectURL(vmClip);", self.press)
        self.assertIn("if (vmPlayUrl) { URL.revokeObjectURL(vmPlayUrl); "
                      "vmPlayUrl = ''; }", self.stop)

    def test_a_second_press_stops_rather_than_restarts(self):
        self.assertLess(
            self.press.index("if (vmPlayer) { vmStopPlayback(); return; }"),
            self.press.index("URL.createObjectURL(vmClip)"))

    def test_the_button_says_which_of_the_two_it_will_do(self):
        paint = _body(self.js, "  function vmPaintPlay(playing) {")
        self.assertIn("$('vmPlayWord').textContent = playing ? 'Stop' : 'Play';", paint)
        self.assertIn("b.setAttribute('aria-pressed', playing ? 'true' : 'false');",
                      paint)
        self.assertIn('<button id="vmPlayBtn" type="button" aria-pressed="false">',
                      self.html)
        self.assertIn('<span id="vmPlayWord">Play</span>', self.html)

    def test_every_way_playback_ends_goes_through_the_one_stop(self):
        # The clip running out, a new take, send and cancel.
        self.assertIn("p.onended = p.onerror = over;", self.press)
        for head in ("  async function vmStartRec() {",
                     "  function vmCloseStudio(sent) {"):
            with self.subTest(path=head.strip()):
                self.assertIn("vmStopPlayback();", _body(self.js, head))
        self.assertNotIn("vmPlayer.pause(); vmPlayer = null; }", _code(self.js))

    def test_a_stopped_clip_cannot_end_the_next_one(self):
        # pause() rejects the old clip's play() promise a beat LATER — by
        # which time a second press may have started the take again.
        self.assertIn("const over = () => { if (vmPlayer === p) vmStopPlayback(); };",
                      self.press)
        self.assertIn("p.play().catch(over);", self.press)


class TestAnEmbedCarriesItsHostsSkin(unittest.TestCase):
    """shared.js has said since the skins shipped that ?skin= is there for
    "an embed carrying the host's data-skin" — and embed.js never read the
    attribute (review, 2026-11-15). Wired the way data-theme travels."""

    SHAPE = r"^[a-z0-9][a-z0-9-]{0,31}$"

    @classmethod
    def setUpClass(cls):
        cls.embed = (REPO / "web-widget" / "embed.js").read_text(encoding="utf-8")
        cls.js = widget_js()

    def test_the_attribute_is_read_and_travels_in_the_url(self):
        self.assertIn('var skin = skinName(el.getAttribute("data-skin"));', self.embed)
        self.assertIn('+ (skin ? "&skin=" + encodeURIComponent(skin) : "")',
                      self.embed)

    def test_every_frame_shape_gets_it(self):
        # The factory's own signature, the inline card, and the panel shapes.
        # (data-cards rides the same three, after the skin.)
        self.assertEqual(self.embed.count(
            "makeIframe(origin, compact, theme, lockTheme, captions, skin, cards)"), 3)
        self.assertNotIn("makeIframe(origin, compact, theme, lockTheme, captions)",
                         self.embed)
        self.assertIn("mountPanel(el, origin, compact, theme, lockTheme, captions, "
                      "mode, skin, cards);", self.embed)

    def test_only_a_plain_skin_name_is_passed_on(self):
        name = _body(self.embed, "  function skinName(raw) {")
        # Read the way applySkin reads it, plus a shape check — this one
        # travels in a URL and lands as an attribute on the widget's <html>.
        self.assertIn('String(raw || "").trim().toLowerCase()', name)
        self.assertIn("/" + self.SHAPE + "/.test(name)", name)
        self.assertIn('name !== "default"', name)
        apply = _body(self.js["shared.js"], "  function applySkin(name) {")
        self.assertIn("String(name || '').trim().toLowerCase()", apply)
        self.assertIn("clean === 'default'", apply)

    def test_every_skin_that_ships_fits_the_shape(self):
        skins = (REPO / "web-widget" / "skins.css").read_text(encoding="utf-8")
        names = set(re.findall(r'data-skin="([^"]+)"', skins))
        self.assertGreater(len(names), 10)
        for skin in sorted(names):
            with self.subTest(skin=skin):
                self.assertRegex(skin, self.SHAPE)

    def test_the_frame_treats_it_as_decided(self):
        self.assertIn("const skinForced = !!params.get('skin');", self.js["shared.js"])
        self.assertIn("if (!skinForced) applySkin(d.skin);", self.js["call.js"])


class TestAnEmbedCanCarryTheWholePlayer(unittest.TestCase):
    """The operator asked for "options for the full player experience —
    calls and guide" on the embed (2026-12-15). An embed was the compact
    phone and nothing else; data-cards asks for the player and/or the guide
    beside it, as on the call page. Driving it found two faults this pins:
    a full card in a frame shrank to its content height and fell into the
    rotated-phone layout, and the panel's launcher preview clipped the
    card's top edge with a height left over from the inline frame."""

    CARDS = {"player", "guide"}

    @classmethod
    def setUpClass(cls):
        cls.embed = (REPO / "web-widget" / "embed.js").read_text(encoding="utf-8")
        js = widget_js()
        cls.call, cls.panel = js["call.js"], js["panel.js"]
        cls.html = (REPO / "web-widget" / "panel.html").read_text(encoding="utf-8")

    def test_the_attribute_is_read_and_travels_in_the_url(self):
        self.assertIn('var cards = cardList(el.getAttribute("data-cards"));',
                      self.embed)
        self.assertIn('+ (cards ? "&cards=" + encodeURIComponent(cards) : "");',
                      self.embed)

    def test_only_the_two_cards_that_exist_pass_in_one_order(self):
        # A typo or a repeat must neither reach the URL nor reorder the row;
        # "all" is both; "phone" is always there, so it is never sent.
        body = _body(self.embed, "  function cardList(raw) {")
        self.assertIn('["player", "guide"].filter(', body)
        self.assertIn('asked.indexOf("all") !== -1', body)
        self.assertNotIn('"phone"', body)

    def test_asking_for_a_card_means_the_full_card(self):
        # A compact card has no room for a second face (playerVisual is
        # !compact), so a host that asks gets the full card whatever its
        # data-compact says.
        self.assertIn("if (cards) compact = false;", self.embed)
        panel = _body(self.embed, "  function mountPanel(", "\n  }\n")
        self.assertIn("frameHeight = compact ? 480 : 544", panel)

    def test_the_player_frame_may_play(self):
        # Audio that starts after the press that asked for it (back on after
        # a call) needs autoplay delegated to a cross-origin frame; the phone
        # alone keeps the one permission it always had.
        self.assertIn('"microphone; autoplay" : "microphone"', self.embed)

    def test_the_widget_offers_only_what_was_asked(self):
        self.assertIn("params.has('cards')", self.call)
        for face, fn in (("guide", "guideOffered"), ("player", "playerOffered")):
            with self.subTest(face=face):
                gate = self.call.split("function " + fn)[1][:300]
                self.assertIn("cardAsked('%s')" % face, gate)

    def test_the_operators_switches_still_decide(self):
        # A host can only ASK: each offer still needs the operator's switch.
        self.assertIn("!!d.swipePlayer",
                      self.call.split("function playerOffered")[1][:300])
        self.assertIn("!!d.guideCard",
                      self.call.split("function guideOffered")[1][:300])

    def test_a_full_card_in_a_frame_never_reports_less_than_the_page_card(self):
        # Under 600px wide the full card is 100dvh — the frame's own height —
        # so reporting its content height (338px, driving it) made the frame
        # wider than tall: the rotated-phone layout, with a scrollbar where
        # the player should be.
        notify = _body(self.call, "  function notifyHeight() {")
        self.assertIn("if (!compact && !previewMode) h = Math.max(h, FULL_CARD_PX);",
                      notify)
        px = re.search(r"const FULL_CARD_PX = (\d+);", self.call)
        css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        card = css.split("  .card {\n")[1].split("}")[0]
        self.assertIn("height: %spx" % px.group(1), card,
                      "FULL_CARD_PX has drifted from the page card's height")

    def test_every_option_in_the_panel_is_one_the_embed_accepts(self):
        sel = self.html.split('<select id="embedCards">')[1].split("</select>")[0]
        values = re.findall(r'<option value="([^"]*)"', sel)
        self.assertEqual("", values[0], "the phone alone stays the default")
        for v in values[1:]:
            with self.subTest(value=v):
                self.assertLessEqual(set(v.split(",")), self.CARDS)
        self.assertIn("player,guide", values)

    def test_the_snippet_and_the_preview_both_carry_it(self):
        snippet = _body(self.panel, "  function paintEmbedSnippet() {")
        self.assertIn("""attrs.push(' data-cards="' + cards + '"')""", snippet)
        url = _body(self.panel, "  function embedPreviewUrl(base) {")
        self.assertIn("'compact=0&cards='", url)
        self.assertIn("embedPreviewUrl('/?preview=1&')", self.panel)

    def test_the_launcher_preview_cannot_keep_a_stale_height(self):
        # Inline → launcher left the inline frame's 609px on the pop-up and
        # the mock page clipped the card's header off. The compact pop-up is
        # the stylesheet's box; the full one follows the card's report.
        shape = _body(self.panel, "  function paintPreviewShape() {")
        self.assertIn("frame.style.height = shaped && !full ? ''", shape)

    def test_the_docs_and_the_setting_say_so(self):
        doc = (REPO / "docs" / "embedding.md").read_text(encoding="utf-8")
        self.assertIn('`data-cards="player,guide"`', doc)
        from settings_schema import SCHEMA
        self.assertNotIn("never an embed", SCHEMA["swipe_player"]["help"])
        self.assertIn("Embed frame → Cards", SCHEMA["swipe_player"]["help"])


class TestTheThemeGlyphMeansOneThingFromTheFirstFrame(unittest.TestCase):
    """shared.js drew the theme button's DESTINATION at boot; call.js
    repaints it as the theme you are ON once /live lands. Same button, two
    meanings, a read apart — and a card whose first /live failed kept the
    first one for good (review, 2026-11-15). "The theme you are on" is the
    rule, on both pages, from the first frame."""

    @classmethod
    def setUpClass(cls):
        js = widget_js()
        cls.js, cls.shared, cls.panel = js["call.js"], js["shared.js"], js["panel.js"]
        boot = _body(cls.shared, "  (function theme() {", "\n  })();\n")
        cls.glyph = boot.split("const glyph = () => {")[1].split("\n    };\n")[0]

    def test_boot_draws_the_theme_you_are_on(self):
        self.assertIn("const on = store.getItem('callinTheme') || '';", self.glyph)
        self.assertIn("THEME_ICONS[on] : THEME_ICONS.device", self.glyph)
        # Not the old question — which way a tap would go.
        self.assertNotIn("prefers-color-scheme", self.glyph)
        self.assertNotIn("? THEME_ICONS.light : THEME_ICONS.dark", self.shared)

    def test_a_stored_value_can_only_pick_a_drawing(self):
        self.assertIn("['light', 'dark', 'station'].includes(on)", self.glyph)

    def test_both_pages_repaint_by_the_same_rule(self):
        self.assertIn("btn.innerHTML = G[here];",
                      _body(self.js, "  function paintThemeGlyph() {"))
        self.assertIn("'': THEME_ICONS.device }[here])",
                      _body(self.panel, "  function panelPaintGlyph() {"))

    def test_the_card_does_not_wait_for_live_to_say_it(self):
        self.assertIn("  paintThemeGlyph();\n  syncThemeColor();\n  refreshLive();\n",
                      self.js)

    def test_a_stored_station_pick_is_the_current_theme_before_live(self):
        # Otherwise the boot paint draws the device monitor and /live swaps
        # it for the mast: the same flip, one stop further round the cycle.
        self.assertIn("|| (!live && store.getItem('callinTheme') === 'station')) "
                      "opts.push('station');",
                      _body(self.js, "  function themeOptions() {"))


class TestTheCardCatchesUpWithTheStation(unittest.TestCase):
    """Operator's report, 2026-11-27: a request took a while to reach Up next,
    and a new song a while to reach the card. The card polled every 20s and
    knew nothing else. It now refreshes just after the record is due to end,
    and bursts its polls after anything the listener or the DJ did to the
    queue. Driven in the stub (a refresh at +2.5s, bursts at +6.5s, +10.5s);
    held here at the source."""

    @classmethod
    def setUpClass(cls):
        cls.js = widget_js()["call.js"]
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")

    def test_the_record_end_arms_a_refresh(self):
        self.assertIn("function armTrackEndRefresh", self.js)
        self.assertIn("armTrackEndRefresh(rec ? (rec.trackStartedAt", self.js)

    def test_the_queue_changes_the_listener_makes_burst_the_poll(self):
        req = self.js.split("async function plSendRequest")[1][:2500]
        self.assertIn("burstLive(", req)
        act = self.js.split("msg.type === 'action'")[1][:600]
        self.assertIn("burstLive(", act)

    def test_a_short_burst_never_cuts_a_longer_one(self):
        burst = self.js.split("function burstLive")[1][:600]
        self.assertIn("Math.max(burstUntil", burst)

    def test_the_lyrics_window_is_not_mistaken_for_an_empty_queue(self):
        # The empty-queue rule centres a body with no .plrow as a flex ROW;
        # caught the lyrics and laid every line out as a column one word
        # wide (found in the stub, 2026-11-27).
        self.assertIn(":not(.pllyrics):not(:has(.plrow))", self.css)

    def test_the_lyrics_tab_only_offers_itself_with_words(self):
        self.assertIn("tl.hidden = !lyrHas()", self.js)

    def test_a_first_read_between_records_asks_again_soon(self):
        # The player opened on "Live broadcast" — no title, art or queue
        # tabs — and stood like that for the full twenty seconds whenever
        # the page's FIRST /live landed between two records, because there
        # is no held record to fall back on yet (operator's phone,
        # 2026-12-14).
        poll = self.js.split("async function refreshLive")[1][:3200]
        self.assertIn(
            "if (first && d.onAir && !(d.nowPlaying && d.nowPlaying.title) && !d.track) {",
            poll)
        self.assertIn("burstLive(15, 3000);", poll)


class TestBackPeelsALayerInsteadOfClosingTheApp(unittest.TestCase):
    """Installed, the card is one history entry, so the phone's Back button
    closed the whole app — and the music — with the ask list open or a show
    unfolded on the guide (operator's phone, 2026-12-14, twice). Back closes
    one layer at a time and leaves in one press from home. Driven on the
    phone; held here at the source."""

    @classmethod
    def setUpClass(cls):
        cls.block = widget_js()["call.js"].split("(function backButton()")[1][:3600]

    def test_only_the_installed_app_spends_history(self):
        # In a tab Back is the browser's; an embed has no history to spend.
        self.assertIn("if (framed || !history.pushState) return;", self.block)
        self.assertIn("if (!installedApp()) return;", self.block)
        # The full-screen player's addresses are the other way round: a tab
        # only, so the two never spend the same history.
        wide = widget_js()["call.js"].split("function wideAddress()")[1][:200]
        self.assertIn("if (installedApp() || !history.pushState) return;", wide)

    def test_the_layers_come_off_in_order(self):
        order = [self.block.index(s) for s in (
            "$('confirmPop')", "'portraitPop'", "askPop && !askPop.hidden",
            "inConversation()", "showFace(home)")]
        self.assertEqual(order, sorted(order))

    def test_a_conversation_holds_the_window(self):
        # Back is not how a call ends.
        self.assertIn("if (inConversation()) return () => {};", self.block)

    def test_the_spare_entry_exists_only_while_there_is_something_to_peel(self):
        # No entry at home, so Back there still leaves in ONE press; and a
        # layer closed by its own button takes its entry back out.
        self.assertIn("if (want && !armed) {", self.block)
        self.assertIn("} else if (!want && armed) {", self.block)
        self.assertIn("history.back();", self.block)

    def test_a_second_layer_is_stepped_back_onto_not_added(self):
        # The first attempt added a fresh entry after each Back, and Chrome
        # skips an entry added with no touch behind it — so the SECOND press
        # closed the app anyway (measured on the phone, 2026-12-14). The
        # spare entry is still one step ahead; go forward onto it.
        pop = self.block.split("addEventListener('popstate'")[1][:900]
        self.assertIn("if (layer()) { ours = true; history.forward(); }", pop)
        self.assertNotIn("pushState", pop)


class TestAShortWindowKeepsWhatTheCallerNeeds(unittest.TestCase):
    """Two faults of one shape, both found on the operator's phone
    (2026-12-14): a window too short for the card's bands, and the band that
    lost was the one the caller was using."""

    @classmethod
    def setUpClass(cls):
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")

    def test_a_landscape_call_keeps_hang_up_on_screen(self):
        # 402px of card in a 330px window: HOLD TO TALK cut in half and
        # HANG UP below the fold. On a call the two rows are one band.
        rule = self.css.split(
            'body:not(.compact):not(.panelpage) .card.faces[data-mode="call"] {')[1][:420]
        self.assertIn('"meters talk act"', rule)
        self.assertIn("318px minmax(0, 1fr) minmax(0, 1fr)", rule)

    def test_the_keyboard_does_not_take_the_conversation(self):
        # 399px left with the keyboard up, and the transcript was 19px.
        block = self.css.split(
            "@media (max-height: 480px) and (max-width: 500px) {")[1][:900]
        self.assertIn('.card[data-mode="chat"] .stationrow', block)
        self.assertIn('.card.faces[data-mode="chat"] .facebar', block)
        self.assertIn("--portrait: 40px;", block)


class TestOnAirMeansTheCallAndNothingElse(unittest.TestCase):
    """The header said ON AIR about the station directly above a switch that
    said OFF AIR about the call, and idle nothing on the card was filled
    (operator's phone, 2026-12-14). The header speaks for the station, the
    switch for the call, and the private line's Call button is the one
    filled thing."""

    @classmethod
    def setUpClass(cls):
        cls.js = widget_js()["call.js"]
        cls.html = (REPO / "web-widget" / "index.html").read_text(encoding="utf-8")
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")

    def test_the_header_speaks_for_the_station(self):
        self.assertIn("$('eyebrowText').textContent = 'Station live';", self.js)
        self.assertNotIn("$('eyebrowText').textContent = 'On air';", self.js)

    def test_the_switch_and_the_in_call_chip_say_private(self):
        # Written in normal case; --skin-label-case draws the capitals
        # (TestALabelsCaseAndTrackingAreTheHostsToSet).
        self.assertIn("</span>Private</button>", self.html)
        self.assertNotIn("</span>Off air</button>", self.html)
        self.assertNotIn("</span>OFF AIR</button>", self.html)
        self.assertIn("t.textContent = on ? 'On air' : 'Private';", self.js)

    def test_the_private_call_is_filled_in_the_callers_colour(self):
        rule = self.css.split(
            ".card.routed:not(.cta-live) .actionrow #callBtn:not([hidden]):not(:disabled) {")[1][:160]
        self.assertIn("background: var(--cool-fill);", rule)
        self.assertIn("color: var(--on-accent);", rule)
        # Its own fill in every theme block that names the coral one.
        self.assertEqual(self.css.count("--cool-fill:"), self.css.count("--coral-fill:"))


class TestTheBoothNoteSitsUnderItsRecord(unittest.TestCase):
    """The player's IN THE BOOTH box is gone (operator, 2026-12-14: the sheet
    "is getting crowded"). The DJ's note is a comment on a pick, usually the
    record coming up or the one just played, and in a box of its own it read
    as a comment on the record on air. The server names the record; the
    lists carry the note under it."""

    @classmethod
    def setUpClass(cls):
        cls.js = widget_js()["call.js"]
        cls.html = (REPO / "web-widget" / "index.html").read_text(encoding="utf-8")
        cls.css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")

    def _about(self, text, track, up_next=(), played=()):
        from api.booth import _booth_about
        return _booth_about({"text": text, "kind": "pick"}, track,
                            list(up_next), list(played))

    def test_a_note_about_the_last_record_says_so(self):
        out = self._about(
            "\u201cHead Over Heels\u201d by Tears for Fears \u2014 its gentle textures carry on.",
            {"title": "Lovely", "artist": "Lemongrass"},
            played=[{"title": "Head Over Heels", "artist": "Tears for Fears"}])
        self.assertEqual(out["about"], {"where": "played",
                                        "title": "Head Over Heels",
                                        "artist": "Tears for Fears"})
        # The row already names the record; the note does not say it again.
        self.assertEqual(out["body"], "Its gentle textures carry on.")

    def test_the_record_on_air_and_the_queue_are_found_too(self):
        now = self._about("\u201cLovely\u201d by Lemongrass \u2014 a soft one.",
                          {"title": "Lovely", "artist": "Lemongrass"})
        self.assertEqual(now["about"]["where"], "now")
        nxt = self._about("\u201cGr 1 B\u201d by Nils Frahm \u2014 next up.",
                          {"title": "Lovely"},
                          up_next=[{"title": "Gr 1 B", "artist": "Nils Frahm"}])
        self.assertEqual(nxt["about"]["where"], "next")

    def test_a_short_title_in_passing_is_not_a_match(self):
        out = self._about("What a lovely evening, home at last.",
                          {"title": "Lovely"}, up_next=[{"title": "Home"}])
        self.assertNotIn("about", out)

    def test_no_note_stays_no_note(self):
        from api.booth import _booth_about
        self.assertIsNone(_booth_about(None, {}, [], []))

    def test_the_box_is_gone_and_the_lists_carry_the_note(self):
        self.assertNotIn("plBoothBody", self.html)
        self.assertNotIn("plBoothBody", self.js)
        self.assertNotIn("plBoothMeta", self.js)
        self.assertIn("note.under('next', nx)", self.js)
        self.assertIn("note.under('played', px)", self.js)
        self.assertIn(".plqgroup .plpanelbody .plnote {", self.css)

    def test_a_note_changes_the_list_it_is_painted_in(self):
        # Both lists rebuild only when their signature changes, so the note
        # has to be part of it or a new note never reaches the screen.
        self.assertIn("JSON.stringify([note.sig, list.map(", self.js)
        self.assertIn("[note.sig, past.map(", self.js)

    def test_an_empty_queue_with_a_note_is_not_centred_beside_it(self):
        self.assertIn(":not(:has(.plrow)):not(:has(.plnote))", self.css)


class TestTheGuideHasOneSetOfFacts(unittest.TestCase):
    """The card's guide and the wide screen's lineup, guide page and DJ page draw different
    things on purpose, and used to work out the same facts twice: what is on air, what is next,
    whether a pin is up. The copies parted twice in one day (2026-12-21) - the wide lineup
    flagged the show already on air as Next while the card beside it named the one after, and a
    later airing of the live show wore On air - and a read on 2026-12-31 found three more places
    they still disagreed (a show the station names and the week does not list, an own-mix
    takeover, a show taken off its slot). `guideFacts()` is the one place those are answered.

    tools/widget_check.py (check_guide_agrees) DRIVES both surfaces on one week and compares
    what they name; this holds the source, so a second derivation fails before a browser runs.
    """

    @classmethod
    def setUpClass(cls):
        cls.js = widget_js()["call.js"]
        cls.facts = cls.js.split("  function guideFacts() {")[1].split("\n  }\n")[0]
        cls.rest = cls.js.replace(cls.facts, "")

    def test_what_is_on_air_is_read_in_one_place(self):
        # The station's own answer for the guide. `g.onAir` and `guideData.onAir` are the two
        # spellings the copies used; /live's `d.onAir` (is anybody in the booth) is another fact.
        for spelling in ("g.onAir", "guideData.onAir"):
            self.assertNotIn(spelling, self.rest,
                             "the show on air is being read outside guideFacts() again")
        self.assertIn("g.onAir", self.facts)

    def test_the_pin_is_read_in_one_place(self):
        pin = self.js.split("  function guidePin() {")[1].split("\n  }\n")[0]
        self.assertIn("typeof o.showId === 'string'", pin)
        self.assertEqual(self.js.count(".override"), 1,
                         "the takeover pin is read outside guidePin() again - the card once "
                         "read it as 'names a show' and the wide screen as 'is a pin'")
        self.assertIn("const pin = guidePin();", self.facts)

    def test_the_clock_and_the_week_are_worked_out_once(self):
        # The schedule turned into runs, and the run the clock holds: guideFacts, and the DJ
        # page's hour grid, which reads slots and never runs.
        self.assertEqual(self.js.count("echoed(weekRuns("), 1)
        self.assertEqual(self.js.count("onAt(runs, now.abs)"), 1)
        self.assertIn("echoed(weekRuns(weekSlots(g.grid || {})))", self.facts)

    def test_next_is_decided_once_and_both_surfaces_read_it(self):
        self.assertIn("const nextRun = ahead.find((r) => r.id !== liveId) || null;", self.facts)
        self.assertNotIn("ahead.find((r) => r.id !== ", self.rest)
        # The card's flag, the wide lineup, the wide Next up card and the wide guide's rows.
        self.assertIn("const nextId = f.nextRun ? f.nextRun.id : '';", self.js)
        self.assertEqual(self.js.count("w.nextRun"), 3)

    def test_both_surfaces_paint_from_the_same_call(self):
        card = self.js.split("  function paintGuide() {")[1][:1200]
        wide = self.js.split("  function paintWideGuide() {")[1][:1200]
        self.assertIn("const f = guideFacts();", card)
        self.assertIn("const w = guideFacts();", wide)
        self.assertIn("guideFacts()", self.js.split("  function scheduledShowEnd() {")[1][:300])

    def test_the_day_and_the_empty_week_are_worded_once(self):
        self.assertEqual(self.js.count("'Tomorrow'"), 1)
        self.assertEqual(self.js.count("hasn't published its week yet.\""), 1)
        self.assertEqual(self.js.count("guideEmptyWords()"), 3)   # defined, card, wide
