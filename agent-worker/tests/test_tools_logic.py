"""What a tool does once the DJ calls it, and what it may claim afterwards.

Split out of test_sidecar.py; see tests/__init__.py.
"""

from __future__ import annotations

import asyncio
import os
import unittest
import settings as settings_store
from tests.support import _TempStores


class TestMainToolLogic(_TempStores):
    """Imports main.py (heavy: LiveKit plugins) — kept in one class so the
    cost is paid once and the rest of the suite stays fast."""

    @classmethod
    def setUpClass(cls):
        import main  # noqa: F401  (import cost only)
        from call import actions, air
        from call import providers
        from call.tools import control, music, registry

        cls.main = main
        cls.providers = providers
        cls.actions = actions
        cls.air = air
        cls.music = music
        cls.control = control
        cls.registry = registry

    def test_query_variants_strips_the_by_connector(self):
        v = self.music.query_variants("Let It Be by The Beatles")
        self.assertEqual(v[0], "Let It Be by The Beatles")
        self.assertIn("Let It Be The Beatles", v)
        self.assertIn("Let It Be", v)

    def test_query_variants_keeps_titles_containing_by(self):
        v = self.music.query_variants("Stand by Me by Ben E. King")
        self.assertIn("Stand by Me", v)  # rightmost split only

    def test_guarded_list_drops_on_air_tools_but_keeps_reads(self):
        cfg = {"allow_announcements": True, "allow_skills": True}
        allowed = self.registry.mcp_allowlist(cfg)
        self.assertNotIn("subwave_dj_announce", allowed)
        self.assertNotIn("subwave_run_skill", allowed)
        self.assertIn("subwave_list_skills", allowed)
        self.assertIn("subwave_now_playing", allowed)

    def test_wrapped_tools_never_served_raw(self):
        # Requests are always wrapped. Library search is wrapped only when the
        # wrapper can actually work — see the credential test below.
        import station_config

        cfg = {"allow_requests": True, "allow_library_search": True}
        original = station_config.admin_credentials
        try:
            station_config.admin_credentials = lambda: ("dj", "secret")
            allowed = self.registry.mcp_allowlist(cfg)
            self.assertNotIn("subwave_request_song", allowed)
            self.assertNotIn("subwave_search_library", allowed)
            et = self.registry.effective_tools({**cfg, "avoid_on_air_overlap": True})
            local_names = " ".join(et["local"])
            self.assertIn("subwave_request_song", local_names)
            self.assertIn("subwave_search_library", local_names)
        finally:
            station_config.admin_credentials = original

        # Requests stay wrapped with or without credentials — that wrapper
        # uses a public endpoint and works either way.
        self.assertNotIn("subwave_request_song", self.registry.mcp_allowlist(cfg))

    def test_action_ledger_caps_a_single_call(self):
        actions = self.actions.CallActions(2)
        self.assertFalse(actions.at_limit())
        actions.note("request", "a track")
        self.assertFalse(actions.at_limit())
        actions.note("skill", "weather")
        self.assertTrue(actions.at_limit())
        # The refusal is a steer for the DJ, not an error to read out.
        refusal = actions.refusal()
        self.assertNotIn("error", refusal.lower())
        self.assertIn("ring back", refusal)

    def test_action_ledger_zero_means_unlimited(self):
        actions = self.actions.CallActions(0)
        for _ in range(20):
            actions.note("request", "x")
        self.assertFalse(actions.at_limit())

    def test_every_action_kind_has_a_card_label(self):
        # A new action type shipping with no label would render as a blank
        # line in the caller's transcript.
        for kind in ("request", "announcement", "skill"):
            self.assertIn(kind, self.actions.CallActions.LABELS)

    def test_on_air_tools_are_never_served_raw_over_mcp(self):
        # MCP's session timeout is shorter than a segment takes to run, which
        # turned a segment that was audibly playing into "that didn't work".
        cfg = {"allow_announcements": True, "allow_skills": True}
        for guarded in (False, True):
            allowed = self.registry.mcp_allowlist(cfg)
            self.assertNotIn("subwave_dj_announce", allowed)
            self.assertNotIn("subwave_run_skill", allowed)
            self.assertIn("subwave_list_skills", allowed)
            local = " ".join(self.registry.effective_tools(
                {**cfg, "avoid_on_air_overlap": guarded})["local"])
            self.assertIn("subwave_dj_announce", local)
            self.assertIn("subwave_run_skill", local)

    def test_on_air_guard_is_a_no_op_when_the_toggle_is_off(self):
        import asyncio

        guard = self.air.OnAirGuard(None, {"avoid_on_air_overlap": False,
                                            "on_air_quiet_secs": 30})
        guard._clear.clear()          # even with the gate shut…
        self.assertEqual(asyncio.run(guard.wait_until_clear()), 0.0)
        # …and the watcher must not poll the station at all.
        asyncio.run(guard.watch(None))

    def test_on_air_guard_releases_rather_than_holding_forever(self):
        # A stale djLog entry must never strand a caller in silence: past the
        # cap the call carries on, overlap or not.
        import asyncio

        guard = self.air.OnAirGuard(None, {"avoid_on_air_overlap": True,
                                            "on_air_quiet_secs": 30})
        guard._clear.clear()
        waited = asyncio.run(guard.wait_until_clear(timeout=0.05))
        self.assertGreater(waited, 0)
        self.assertTrue(guard._clear.is_set())

    def test_firing_an_on_air_action_closes_the_gate_at_once(self):
        # Observed: the DJ said it was going off to air something, aired it,
        # then talked over its own delivery. The guard only closed when the
        # station's log showed speech, and it polls every 4s — so there was a
        # window where the DJ believed the air was clear. We know it isn't,
        # because we are the ones who just made it busy.
        import asyncio

        guard = self.air.OnAirGuard(None, {"avoid_on_air_overlap": True,
                                           "on_air_quiet_secs": 30})
        self.assertTrue(guard._clear.is_set())
        guard.mark_on_air(seconds=30)
        self.assertFalse(guard._clear.is_set())
        self.assertTrue(guard.on_air)
        # …and a reply now waits rather than going out over the announcement.
        waited = asyncio.run(guard.wait_until_clear(timeout=0.05))
        self.assertGreater(waited, 0)

    def test_marking_on_air_is_inert_when_the_guard_is_off(self):
        import asyncio

        guard = self.air.OnAirGuard(None, {"avoid_on_air_overlap": False,
                                           "on_air_quiet_secs": 30})
        guard.mark_on_air()
        self.assertEqual(asyncio.run(guard.wait_until_clear()), 0.0)

    def test_on_air_guard_clear_air_costs_nothing(self):
        import asyncio

        guard = self.air.OnAirGuard(None, {"avoid_on_air_overlap": True,
                                            "on_air_quiet_secs": 30})
        self.assertEqual(asyncio.run(guard.wait_until_clear()), 0.0)

    def test_random_persona_sentinel_is_shared(self):
        # The worker and the panel must agree on the spelling or the option
        # silently falls through to "whoever is live".
        self.assertEqual(settings_store.RANDOM_PERSONA, "__random__")
        self.assertNotIn(settings_store.RANDOM_PERSONA,
                         settings_store.load()["persona_override"])

    def test_blocked_tools_are_unreachable_at_every_setting(self):
        """The claim the panel makes to the operator: these are never exposed,
        whatever you switch on. Now enforceable directly, because one table
        describes both the block and the allowlist."""
        every_gate_on = {
            t.gate: True for t in self.registry.TOOLS
            if t.gate not in (self.registry.READ, self.registry.NEVER)
        }
        allowed = set(self.registry.mcp_allowlist(every_gate_on))
        local = set(self.registry.local_tool_names(every_gate_on))
        for name in self.registry.blocked_names():
            self.assertNotIn(name, allowed, f"{name} is claimed to be blocked")
            self.assertNotIn(name, local, f"{name} is claimed to be blocked")

    def test_the_catalogue_is_the_allowlist(self):
        """What the panel prints and what the worker serves come from the same
        table. This used to need a reconciliation test across two hand-kept
        lists; now it is a property of there being one list."""
        catalogue = {t["name"]: t["gate"] for t in self.registry.catalogue()}
        self.assertEqual(len(catalogue), len(self.registry.TOOLS))
        for tool in self.registry.TOOLS:
            self.assertEqual(catalogue[tool.name], tool.gate)
            # Every tool says something useful about itself, or the panel
            # renders a blank row.
            self.assertTrue(tool.what.strip(), tool.name)
            # A tool is either served or blocked — never gated but unservable.
            if tool.gate == self.registry.NEVER:
                self.assertEqual(tool.served, self.registry.NONE, tool.name)
            else:
                self.assertIn(tool.served,
                              (self.registry.MCP, self.registry.LOCAL), tool.name)

    def test_the_panel_never_claims_a_tool_that_will_not_be_built(self):
        # Caught by the registry refactor: without station credentials the
        # exact-queue wrapper is never built (it needs the ids only the
        # credentialed search returns), but the panel still listed it as
        # available. What the panel reports and what the worker builds have to
        # be the same set.
        import station_config

        cfg = {"allow_library_search": True, "allow_exact_queue": True}
        original = station_config.admin_credentials
        try:
            for creds, expected in ((("dj", "s"), True), (("", ""), False)):
                station_config.admin_credentials = lambda c=creds: c
                reported = "subwave_queue_track" in " ".join(
                    self.registry.effective_tools(cfg)["local"])
                built = "subwave_queue_track" in [
                    t.info.name for t in self.music.build_library_tools(
                        cfg, None, self.actions.CallActions(0))]
                self.assertEqual(reported, expected)
                self.assertEqual(built, expected)
                self.assertEqual(reported, built)
        finally:
            station_config.admin_credentials = original

    def test_every_gate_is_a_real_setting(self):
        # A typo in a gate name would silently disable a tool forever: the
        # lookup just returns None and the tool never appears.
        for tool in self.registry.TOOLS:
            if tool.gate in (self.registry.READ, self.registry.NEVER):
                continue
            self.assertIn(tool.gate, settings_store.FIELDS, tool.name)

    def test_reads_need_no_permission_and_locals_are_never_raw(self):
        # Reads split by who serves them: the MCP reads make up the whole
        # allowlist with nothing switched on, and the locally-served read
        # (lyrics — the station publishes it over REST, not MCP) is offered
        # by the wrapper side under the same no-permission rule.
        reads_over_mcp = [t.name for t in self.registry.TOOLS
                          if t.gate == self.registry.READ
                          and t.served == self.registry.MCP]
        allowed = self.registry.mcp_allowlist({})     # nothing switched on
        self.assertEqual(sorted(allowed), sorted(reads_over_mcp))
        self.assertIn("subwave_current_lyrics",
                      self.registry.local_tool_names({}))

        # A locally-wrapped tool must not also be offered over MCP, or the
        # model could reach the version without our guards and retries.
        everything = {t.gate: True for t in self.registry.TOOLS
                      if t.gate not in (self.registry.READ, self.registry.NEVER)}
        served_local = set(self.registry.local_tool_names(everything))
        served_mcp = set(self.registry.mcp_allowlist(everything))
        self.assertFalse(served_local & served_mcp)

    def test_library_search_falls_back_to_mcp_without_credentials(self):
        # The local wrapper reads an admin-only endpoint, so with no station
        # credentials it can only ever return nothing — which reaches the
        # caller as "not in the racks" for a track the library holds. The MCP
        # tool needs no auth, so it must take over.
        import station_config

        cfg = {"allow_library_search": True}
        original = station_config.admin_credentials
        try:
            station_config.admin_credentials = lambda: ("", "")
            self.assertTrue(self.registry.library_search_needs_mcp())
            self.assertIn("subwave_search_library", self.registry.mcp_allowlist(cfg))
            # The lyrics read is the one local tool credentials don't gate —
            # the station serves it public — so it is all that's left here.
            self.assertEqual(
                [t.info.name for t in self.music.build_library_tools(
                    cfg, None, self.actions.CallActions(0))],
                ["subwave_current_lyrics"])

            station_config.admin_credentials = lambda: ("dj", "secret")
            self.assertFalse(self.registry.library_search_needs_mcp())
            self.assertNotIn("subwave_search_library", self.registry.mcp_allowlist(cfg))
            # With credentials the recently-added read rides along — same
            # switch, same credentials, and no MCP tool to stand in for it.
            self.assertEqual(
                [t.info.name for t in self.music.build_library_tools(
                    cfg, None, self.actions.CallActions(0))],
                ["subwave_current_lyrics", "subwave_search_library",
                 "subwave_recent_tracks"])
        finally:
            station_config.admin_credentials = original

    def test_a_described_vibe_is_not_sent_to_the_name_search(self):
        # The call that prompted this: "find me some fun songs" was searched
        # by name and came back with "Fun, Fun, Fun" by The Beach Boys.
        for q in ("fun", "something fun", "find me some fun songs", "upbeat",
                  "chilled", "something for a rainy night", "party music",
                  "anything happy"):
            self.assertTrue(self.music.looks_like_a_vibe(q), q)

    def test_the_stations_own_request_slip_phrases_route_to_the_picker(self):
        # The station's request drawer offers these as one-tap examples, so a
        # caller will say them out loud. They must not become name searches.
        for q in ("sustained energy vibes", "surprise me", "more like this",
                  "something calm for a rainy evening"):
            self.assertTrue(self.music.looks_like_a_vibe(q), q)

    def test_real_track_names_are_never_mistaken_for_a_vibe(self):
        # Conservative on purpose — a false positive here refuses a search the
        # caller actually wanted.
        for q in ("Fun House by The Stooges", "Mr. Blue Sky", "Bowie",
                  "Sunny Afternoon by The Kinks", "Nightcall", "Kavinsky",
                  "Slow Hands by Interpol", "Party Hard Andrew WK"):
            self.assertFalse(self.music.looks_like_a_vibe(q), q)

    def test_search_results_carry_the_stations_mood_data(self):
        # The station returns moods and energy on every hit; dropping them left
        # the DJ describing a record purely from its title.
        #
        # `energy` is the SHAPE THE STATION ACTUALLY SENDS: a word, one of
        # low/medium/high. This test used to pass a float, and the formatter
        # only handled floats — so it went green for two months while the field
        # was silently dropped from every real row. A fixture the station has
        # never produced proves nothing about the station (2026-08-14).
        out = self.music._fmt_track({
            "title": "Open Eye Signal", "artist": "Jon Hopkins",
            "moods": ["hypnotic", "nocturnal"], "energy": "high",
        })
        self.assertIn("hypnotic", out)
        self.assertIn("nocturnal", out)
        self.assertIn("high energy", out)
        # A number is still read, for a hand-built row or an older station —
        # dropping the field on the way back in would be the same bug again.
        self.assertIn("low energy", self.music._fmt_track(
            {"title": "T", "artist": "A", "energy": 0.2}))
        # And stays clean when the station sends nothing.
        self.assertNotIn("energy", self.music._fmt_track({"title": "T", "artist": "A"}))

    def test_the_year_the_dj_says_is_the_era_not_the_reissue(self):
        # Upstream #1418/#1431: the station stopped announcing a reissue's
        # file year (its bug report: a 1964 Stax single introduced as a 2012
        # record) and its admin rows now carry the evidence. On the live
        # library "Action Man in Motown Suit" files as year 2014 with
        # originalYear 1981 — the station's own announcer says 1981 now, and
        # a raw read here contradicted it on the same track in the same hour.
        out = self.music._fmt_track({
            "title": "Action Man in Motown Suit", "artist": "A",
            "album": "Highbury Working", "year": 2014,
            "originalYear": 1981, "isCompilation": False,
            "eraUntrusted": None,
        })
        self.assertIn("1981", out)
        self.assertNotIn("2014", out)

    def test_a_reissue_suspect_with_no_answer_says_no_year_at_all(self):
        # The station's rule, mirrored: leave the year out rather than play
        # it in the wrong decade. Any of the three flags suppresses an
        # unanswered file year — the two raw ones on /dj/* rows, or the
        # composed `yearUntrusted` that only /library/browse rows carry.
        for flag in ("isCompilation", "eraUntrusted", "yearUntrusted"):
            out = self.music._fmt_track({
                "title": "T", "artist": "A", "album": "Gold",
                "year": 2005, flag: True,
            })
            self.assertNotIn("2005", out, flag)
        # And null flags are absent evidence, not a verdict: a library not
        # yet re-walked, or a pre-1.9.0 station that sends no era fields at
        # all, keeps the raw year exactly as before.
        out = self.music._fmt_track({
            "title": "T", "artist": "A", "album": "Gold", "year": 2005,
            "isCompilation": None, "eraUntrusted": None,
        })
        self.assertIn("2005", out)
        out = self.music._fmt_track({
            "title": "T", "artist": "A", "album": "Gold", "year": 2005,
        })
        self.assertIn("2005", out)

    def test_a_garbage_year_tag_neither_crashes_nor_overrides(self):
        # "²⁰¹²" passes str.isdigit() but int() rejects it (found in review):
        # a mangled tag must fall through to the trusted file year, never
        # crash a tool or ride the prompt as the year. Fullwidth digits are
        # the legitimate cousin and normalise instead: "２０１４" is 2014.
        out = self.music._fmt_track({
            "title": "T", "artist": "A", "album": "G", "year": 1996,
            "originalYear": "²⁰¹²",
        })
        self.assertIn("1996", out)
        self.assertNotIn("²⁰¹²", out)
        out = self.music._fmt_track({
            "title": "T", "artist": "A", "album": "G", "year": 1996,
            "originalYear": "２０１４",
        })
        self.assertIn("2014", out)

    def test_the_analysis_columns_reach_the_dj(self):
        # bpm and key ride every search, recent and browse row (the station
        # merges its library index into all three), and they are the DJ's own
        # vocabulary — "same tempo, in the relative minor" is a statement
        # rather than a claim. They used to be read on neighbour rows only.
        out = self.music._fmt_track({
            "title": "Hammer Orchid", "artist": "Will Slater",
            "bpm": 152.4, "musicalKey": "Am", "instrumental": True,
        })
        self.assertIn("152 bpm", out)
        self.assertIn("Am", out)
        self.assertIn("instrumental", out)

    def test_a_never_play_row_can_never_read_as_available(self):
        # Belt and braces behind the filtering: the tools drop blocked rows
        # before the DJ sees them, but anything that slips through must not
        # look queueable, because the queue gate answers 409 and the DJ will
        # already have promised it.
        out = self.music._fmt_track({
            "title": "Banned", "artist": "X",
            "blockedBy": {"kind": "rule", "field": "genre",
                          "label": "no Christmas in July", "seasonal": True},
        })
        self.assertIn("NEVER-PLAY", out)
        self.assertIn("no Christmas in July", out)
        self.assertIn("cannot be queued", out)

    def test_the_hangup_floor_is_configurable(self):
        # Asked for directly: "is there a setting for it?" There wasn't. The
        # default still guards, but an operator can move or remove it.
        import asyncio, time

        from version import APP_VERSION  # noqa: F401  (import sanity)

        # A shorter floor lets a call end sooner...
        tools = self.control.build_call_control_tools(
            None, lambda: None, time.time() - 20, min_call_secs=10)
        self.assertIn("the line is closing", asyncio.run(tools[0]()).lower())

        # ...and 0 removes the guard entirely.
        tools = self.control.build_call_control_tools(
            None, lambda: None, time.time(), min_call_secs=0)
        self.assertIn("the line is closing", asyncio.run(tools[0]()).lower())

        # A longer floor still refuses.
        tools = self.control.build_call_control_tools(
            None, lambda: None, time.time() - 60, min_call_secs=180)
        self.assertIn("can't close for another", asyncio.run(tools[0]()))

    def test_the_default_floor_is_still_a_minute(self):
        cfg = settings_store.load()
        self.assertEqual(int(cfg.get("min_call_seconds")), 60)

    def test_the_dj_cannot_hang_up_in_the_first_minute(self):
        # A model that decides to end the call early is worse than one that
        # lingers, so this floor is enforced in code, not asked for in a prompt.
        import asyncio, time

        tools = self.control.build_call_control_tools(None, lambda: None, time.time())
        end_call = tools[0]
        self.assertEqual(end_call.info.name, "end_call")
        out = asyncio.run(end_call(reason="done"))
        self.assertIn("can't close for another", out)
        # It must refuse the TIMING without inviting a new conversation at
        # someone who has just said goodbye — that was the observed failure.
        self.assertIn("not a disagreement about the goodbye", out)
        self.assertIn("Do NOT open a new subject", out)

    def test_ending_a_settled_call_is_allowed_once(self):
        import asyncio, time

        # A call that has been running a while: the tool arms the close and
        # asks for a sign-off rather than cutting the audio dead.
        tools = self.control.build_call_control_tools(None, lambda: None, time.time() - 600)
        end_call = tools[0]
        first = asyncio.run(end_call(reason="caller said goodbye"))
        self.assertIn("the line is closing", first.lower())
        # The sign-off is spoken in the same turn as the tool call, so asking
        # for one here made the caller hear a second, different farewell every
        # time — observed on a scripted run against the live deployment.
        self.assertIn("Do not say it again", first)
        self.assertIn("two or three words", first)
        # A second call must not stack another close task.
        second = asyncio.run(end_call(reason="again"))
        self.assertIn("Already wrapping up", second)

    def test_the_wrap_up_actually_hangs_up(self):
        """Shipped broken: the tool is named end_call, which shadowed the
        imported end_call helper, so the close raised TypeError inside a
        background task. The DJ said goodbye and the line stayed open until the
        idle watcher gave up. Nothing surfaced it — the exception died in a
        task nobody awaited."""
        import asyncio, time

        deleted = {}

        class FakeRoomApi:
            async def delete_room(self, req):
                deleted["room"] = getattr(req, "room", "?")

        class FakeCtx:
            room = type("R", (), {"name": "callin-test"})()
            api = type("A", (), {"room": FakeRoomApi()})()
            def shutdown(self, reason=""):
                deleted["shutdown"] = reason

        # A session that actually says its sign-off and then stops. `None`
        # would do for the shadowing bug above, but the close now WAITS for
        # the goodbye to be heard — see hangup.await_sign_off — so a fake with
        # no agent_state waits out the whole grace period before hanging up,
        # which is right behaviour and a useless test.
        class FakeSession:
            def __init__(self):
                self.reads = 0

            @property
            def agent_state(self):
                self.reads += 1
                return "speaking" if self.reads <= 6 else "listening"

        async def run():
            tools = self.control.build_call_control_tools(
                FakeCtx(), FakeSession, time.time() - 600)
            said = await tools[0](reason="caller said goodbye")
            self.assertIn("the line is closing", said.lower())
            # The close runs in the background; give it room to finish.
            for _ in range(60):
                await asyncio.sleep(0.1)
                if "shutdown" in deleted:
                    break

        asyncio.run(run())
        self.assertEqual(deleted.get("room"), "callin-test", "the room was never deleted")
        self.assertIn("wrapped up", deleted.get("shutdown", ""))

    def test_queue_position_becomes_something_a_dj_can_say(self):
        # Without this the DJ could only say "soon", which is how a caller
        # gets told their song is on when it is four tracks away.
        self.assertIn("next up", self.music._when_it_plays(1))
        self.assertIn("next up", self.music._when_it_plays(0))
        third = self.music._when_it_plays(3)
        self.assertIn("number 3", third)
        self.assertIn("9-12 minutes", third)
        # No position from the station means no guessing.
        for missing in (None, "", "soon"):
            self.assertIn("don't guess", self.music._when_it_plays(missing))

    def test_exact_queue_needs_search_and_credentials(self):
        import station_config

        original = station_config.admin_credentials
        try:
            # No credentials: the wrapper can't read ids, so the tool is absent
            # rather than present and broken.
            station_config.admin_credentials = lambda: ("", "")
            cfg = {"allow_library_search": True, "allow_exact_queue": True}
            names = [t.info.name for t in self.music.build_library_tools(
                cfg, None, self.actions.CallActions(0))]
            self.assertNotIn("subwave_queue_track", names)

            station_config.admin_credentials = lambda: ("dj", "secret")
            names = [t.info.name for t in self.music.build_library_tools(
                cfg, None, self.actions.CallActions(0))]
            self.assertIn("subwave_queue_track", names)
            self.assertIn("subwave_search_library", names)

            # Off by default, and never served raw over MCP.
            off = {"allow_library_search": True}
            names = [t.info.name for t in self.music.build_library_tools(
                off, None, self.actions.CallActions(0))]
            self.assertNotIn("subwave_queue_track", names)
            self.assertNotIn("subwave_queue_track",
                             self.registry.mcp_allowlist({**cfg, "allow_requests": True}))
        finally:
            station_config.admin_credentials = original

    def test_search_results_carry_ids_only_when_they_can_be_used(self):
        # The id is noise in the transcript unless something can act on it.
        with_id = self.music._fmt_track({"title": "T", "artist": "A", "id": "x1"}, with_id=True)
        self.assertIn("x1", with_id)
        self.assertNotIn("x1", self.music._fmt_track({"title": "T", "artist": "A", "id": "x1"}))

    def test_a_relative_adapter_name_resolves_from_anywhere(self):
        """This one shipped broken and every call crashed before the DJ spoke.

        build_tts resolved the adapter against AGENT_WORKER, which
        worked only because it happened to live next to tts-adapters/. Moving
        it into call/ during the refactor silently stopped resolving, and the
        job died on FileNotFoundError. Nothing tested build_tts at all.
        """
        import tts_adapter

        names = [p.name for p in tts_adapter.ADAPTER_DIR.glob("*.json")]
        self.assertTrue(names, "no adapter configs shipped — cannot test resolution")

        for name in names:
            resolved = tts_adapter.ADAPTER_DIR / name
            self.assertTrue(resolved.exists(), name)

        # The real call path: a bare filename must become a readable file.
        built = self.providers.build_tts(
            {"tts_mode": "local", "tts_adapter": names[0], "tts_base_url": "http://x"},
            "some-voice",
        )
        self.assertIsNotNone(built)

    def test_every_shipped_adapter_config_is_loadable(self):
        # A malformed adapter would fail the same way — at call time, in front
        # of a caller, rather than here.
        import tts_adapter

        for path in tts_adapter.ADAPTER_DIR.glob("*.json"):
            cfg = tts_adapter.load_adapter(str(path))
            self.assertIn("response", cfg, path.name)
            self.assertIn("audio", cfg, path.name)
            # Discovery is part of the contract too — an adapter with no path
            # to ask for voices silently disables the check that keeps a call
            # from requesting a voice the backend does not have.
            self.assertTrue(cfg.get("voices_path"), path.name)

    def test_effective_stt_falls_back_without_keys(self):
        # The last resort is the built-in Whisper since 0.10.86 — the old
        # google fallback assumed application-default credentials that no
        # fresh install has, and a real deployment's STT stage failed with
        # an ADC lecture while a working Whisper sat in the container.
        provider, model, note = self.providers.effective_stt({"stt_provider": "deepgram"})
        self.assertEqual(provider, "local")  # no deepgram or openai key set
        self.assertIn("built-in Whisper", note)
        os.environ["OPENAI_API_KEY"] = "sk-x"
        provider, model, note = self.providers.effective_stt({"stt_provider": "deepgram"})
        self.assertEqual(provider, "openai")
        self.assertEqual(model, "gpt-4o-mini-transcribe")

    def test_google_stt_needs_service_account_not_the_gemini_key(self):
        # The trap by name: a saved Gemini key makes 'google' appear in the
        # provider list, but Google STT authenticates with a SERVICE ACCOUNT.
        # Without one the pick must land on Whisper and the note must say
        # which credential is actually missing.
        old = os.environ.pop("GOOGLE_APPLICATION_CREDENTIALS", None)
        try:
            provider, model, note = self.providers.effective_stt(
                {"stt_provider": "google"})
            self.assertEqual(provider, "local")
            self.assertIn("GOOGLE_APPLICATION_CREDENTIALS", note)
            os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = "/tmp/sa.json"
            provider, _, note = self.providers.effective_stt(
                {"stt_provider": "google"})
            self.assertEqual(provider, "google")
        finally:
            if old is None:
                os.environ.pop("GOOGLE_APPLICATION_CREDENTIALS", None)
            else:
                os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = old

    def test_effective_stt_rejects_cross_provider_model(self):
        provider, model, _ = self.providers.effective_stt(
            {"stt_provider": "local", "stt_model": "nova-3"}
        )
        self.assertEqual(provider, "local")
        self.assertEqual(model, "base.en")  # nova-3 is not a local model


class TestEveryStationRefusalShowsTheCallerACard(unittest.TestCase):
    """The receipt channel's refusal half, spread to every action family
    (2026-08-28). The refusals set measured the DJ leaving a caller
    believing something false about HALF the time a station action was
    refused — the truth lived only in the model's sentence. Now it also
    lives on a card: whatever the DJ's prose does with a refusal, the
    caller sees "that didn't happen" and why. These drive each action
    wrapper into a refusing station and assert the card, via the same
    _denied dedup denied() itself uses."""

    class _RefusingStation:
        def __init__(self):
            self.res = {"ok": False, "error": "the station is rate limited"}

        async def now_playing(self):
            # A real record on air, so the id-needing tools get past
            # their nothing-to-act-on guard and reach the refusal.
            return {"nowPlaying": {"title": "Dreams",
                              "artist": "Fleetwood Mac",
                              "subsonic_id": "t2"}}

        def __getattr__(self, name):
            async def _any(*a, **k):
                return dict(self.res)
            return _any

    def _carded(self, actions):
        return any(kind == "refused" for kind, _ in
                   ((k, d) for k, d in actions._denied))

    def test_on_air_refusals_card(self):
        from call.actions import CallActions
        from call.tools.broadcast import build_on_air_tools

        class _Guard:
            async def wait_until_clear(self, timeout=None):
                return 0.0

        for name, kwargs in (
            ("subwave_dj_announce", {"message": "hi"}),
            ("subwave_skip_track", {}),
        ):
            actions = CallActions(9)
            built = build_on_air_tools(
                {"allow_announcements": True, "allow_skills": True,
                 "allow_skip_track": True},
                self._RefusingStation(), actions, _Guard(), guarded=True)
            tools = {t.info.name: t for t in built}
            # assertIn, not skip: a tool that failed to build would
            # make this pass by testing nothing.
            self.assertIn(name, tools)
            asyncio.run(tools[name](**kwargs))
            self.assertTrue(self._carded(actions), name)

    def test_curation_refusals_card(self):
        from call.actions import CallActions
        from call.tools import curation
        from call.tools.curation import build_curation_tools

        # never-play builds only when station credentials exist —
        # patched the way the music-tool tests patch the same gate.
        orig = curation.library_search_needs_mcp
        curation.library_search_needs_mcp = lambda: False
        self.addCleanup(
            lambda: setattr(curation, "library_search_needs_mcp", orig))

        for name, kwargs in (
            ("subwave_like_track", {}),
            ("subwave_never_play_track", {}),
            # The un-block twin was the one plain omission found by the
            # 2026-08-27 coverage review: every sibling carded, this didn't.
            ("subwave_allow_track_again", {}),
        ):
            actions = CallActions(9)
            built = build_curation_tools(
                {"allow_favorite": True, "allow_never_play": True},
                self._RefusingStation(), actions)
            tools = {t.info.name: t for t in built}
            # assertIn, not skip: a tool that failed to build would
            # make this pass by testing nothing.
            self.assertIn(name, tools)
            asyncio.run(tools[name](**kwargs))
            self.assertTrue(self._carded(actions), name)



class TestTheTextLineCanSeeTheStation(unittest.TestCase):
    """The 2026-08-27 text exchange, at its root: chat carries no MCP, the
    two station reads were MCP-only, and a caller asking for "tracks like my
    current queue" was answered from a guess by a DJ that could not look —
    it even called subwave_station_state and got "no such tool". The local
    twins in call/tools/reads.py serve the same names over the REST client
    the line already holds."""

    def _build(self, station, creds=True):
        from unittest import mock

        from call.tools import reads

        with mock.patch.object(reads, "library_search_needs_mcp",
                               return_value=not creds):
            built = reads.build_read_tools({}, station)
        return {t.info.name: t for t in built}

    def test_the_two_mcp_names_are_served_locally(self):
        class _St:
            pass

        tools = self._build(_St())
        self.assertIn("subwave_now_playing", tools)
        self.assertIn("subwave_station_state", tools)

    def test_the_queue_reads_in_order_and_names_whose_it_is(self):
        class _St:
            async def state(self):
                return {"upcoming": [
                    {"title": "Says", "artist": "Nils Frahm"},
                    {"title": "Stardust", "artist": "Nat King Cole"},
                ]}

        out = asyncio.run(self._build(_St())["subwave_station_state"]())
        self.assertIn("1. ", out)
        self.assertIn("2. ", out)
        self.assertLess(out.index("Says"), out.index("Stardust"))
        # The queue is shared — the DJ must know these are not all its own.
        self.assertIn("not just this call's", out)

    def test_an_empty_or_failed_read_is_unknown_not_empty(self):
        class _St:
            async def state(self):
                return {}

        out = asyncio.run(self._build(_St())["subwave_station_state"]())
        self.assertIn("look the same from here", out)
        self.assertNotIn("1. ", out)

    def test_now_playing_reads_the_stations_own_key(self):
        class _St:
            async def now_playing(self):
                return {"nowPlaying": {"title": "Stardust",
                                       "artist": "Dinah Washington"}}

        out = asyncio.run(self._build(_St())["subwave_now_playing"]())
        self.assertIn("Stardust", out)
        self.assertIn("THIS moment", out)

    def test_a_blank_booth_is_not_guessed_at(self):
        class _St:
            async def now_playing(self):
                return {}

        out = asyncio.run(self._build(_St())["subwave_now_playing"]())
        self.assertIn("don't guess", out)

    def test_without_credentials_nothing_builds(self):
        # /state and /now-playing are admin REST here: an uncredentialed
        # wrapper could only ever answer nothing, and a tool that always
        # answers nothing teaches the DJ the station is empty.
        class _St:
            pass

        self.assertEqual(self._build(_St(), creds=False), {})

    def _build_with_requests(self, station, actions=None):
        # The status read is its own builder since the 2026-11-15 review —
        # served locally on EVERY line, not only where MCP is absent — so
        # these build it directly. Where it is built, and that it is built
        # once, is TestTheCallersOwnRequestIsCheckableOnEveryLine's claim.
        from call.tools import reads

        tool = reads.request_status_tool(station, actions)
        return {tool.info.name: tool}

    def test_request_status_is_not_one_of_the_mcp_absent_twins(self):
        class _St:
            pass

        self.assertNotIn("subwave_request_status", self._build(_St()))
        self.assertIn("subwave_request_status",
                      self._build_with_requests(_St()))

    def test_the_last_request_is_checkable_without_an_id(self):
        # The request wrapper keeps ids out of its returns on purpose, so
        # "did my request go in?" needs the ledger to remember the last one.
        from call.actions import CallActions

        class _St:
            def __init__(self):
                self.asked = []

            async def request_status(self, rid):
                self.asked.append(rid)
                return {"track": {"title": "Dreams",
                                  "artist": "Fleetwood Mac"},
                        "queuePosition": 2}

        actions = CallActions(5)
        actions.last_request_id = "r77"
        st = _St()
        tool = self._build_with_requests(st, actions)[
            "subwave_request_status"]
        out = asyncio.run(tool())
        self.assertEqual(st.asked, ["r77"])
        self.assertIn("Dreams", out)
        self.assertIn("not playing yet", out)

    def test_no_request_anywhere_is_an_honest_miss(self):
        class _St:
            pass

        tool = self._build_with_requests(_St())["subwave_request_status"]
        out = asyncio.run(tool())
        self.assertIn("hasn't put one in", out)
        # Never a flat no: the way that DOES exist is named.
        self.assertIn("subwave_station_state", out)

    def test_pending_and_pruned_answers_stay_honest(self):
        class _St:
            def __init__(self, payload):
                self.payload = payload

            async def request_status(self, rid):
                return dict(self.payload)

        pending = self._build_with_requests(_St({"status": "pending"}))
        out = asyncio.run(pending["subwave_request_status"](requestId="r1"))
        self.assertIn("Still being matched", out)
        self.assertIn("don't promise a title", out)
        pruned = self._build_with_requests(_St({"status": "unknown"}))
        out = asyncio.run(pruned["subwave_request_status"](requestId="r1"))
        self.assertIn("pruned or lost", out)
        failed = self._build_with_requests(_St({}))
        out = asyncio.run(failed["subwave_request_status"](requestId="r1"))
        self.assertIn("NOT a no", out)


class TestARefusedRequestNamesWhatDidNotHappen(unittest.TestCase):
    """The refusals drill's rate-limit row was 0/3 (2026-08-27): the
    station's 429 body talks about the PREVIOUS request ("Your last request
    is still queued — it airs first") and the DJ relayed it as though THIS
    one were queued and coming. The wrapper now leads with the
    nothing-was-submitted fact, names the refused ask in the caller's own
    words, and points at the read that can verify the EARLIER request
    instead of letting the DJ narrate it."""

    def _tool(self):
        from call.actions import CallActions
        from call.tools import music
        from call.tools.music import build_library_tools

        class _St:
            async def submit_request(self, text, requester):
                return {"error": "Your last request is still queued — it "
                                 "airs first."}

        orig = music.library_search_needs_mcp
        music.library_search_needs_mcp = lambda: False
        try:
            tools = build_library_tools(
                {"allow_requests": True}, _St(), CallActions(9))
        finally:
            music.library_search_needs_mcp = orig
        return next(t for t in tools
                    if t.info.name == "subwave_request_song")

    def test_the_refusal_says_nothing_new_went_in(self):
        out = asyncio.run(self._tool()(request="Wuthering Heights"))
        self.assertIn("NOTHING NEW was submitted", out)
        self.assertIn('"Wuthering Heights" is NOT in the queue', out)
        # The station's own words still travel verbatim…
        self.assertIn("airs first", out)
        # …and the earlier request is checkable, not narratable.
        self.assertIn("subwave_request_status", out)

    def test_the_repeat_hold_is_a_refusal_the_guard_can_see(self):
        import spoken_rules

        tool = self._tool()
        asyncio.run(tool(request="Wuthering Heights"))
        second = asyncio.run(tool(request="Wuthering Heights"))
        self.assertIn("Still the same answer", second)
        self.assertIn("NOT in the queue", second)
        # Until 0.99.1 the hold's text matched none of the refusal
        # markers, so a claim made after it never armed the nudge.
        self.assertTrue(spoken_rules.reads_as_a_refusal(second))


class TestATrackAlreadyWaitingIsOfferedNotReAdded(unittest.TestCase):
    """The 2026-08-27 text exchange: the DJ picked a record the caller could
    SEE was already waiting in the queue — queued outside the call, where
    the per-call ledger cannot see. The station allows duplicates on purpose
    (its operator bypass), so the wrapper offers the second copy instead of
    silently adding it, and treats an unreadable queue as unknown, never as
    a reason to refuse."""

    def _tool(self, station):
        from call.actions import CallActions
        from call.tools import music
        from call.tools.music import build_library_tools

        orig = music.library_search_needs_mcp
        music.library_search_needs_mcp = lambda: False
        try:
            tools = build_library_tools(
                {"allow_exact_queue": True}, station, CallActions(9))
        finally:
            music.library_search_needs_mcp = orig
        return next(t for t in tools if t.info.name == "subwave_queue_track")

    def test_a_waiting_row_is_reported_not_duplicated(self):
        class _Station:
            def __init__(self):
                self.queued = []

            async def state(self):
                return {"upcoming": [{"subsonic_id": "s9",
                                      "title": "Stardust"}]}

            async def queue_track(self, track):
                self.queued.append(track)
                return {"ok": True}

        st = _Station()
        out = asyncio.run(self._tool(st)(id="s9", title="Stardust"))
        self.assertIn("ALREADY WAITING", out)
        self.assertIn("outside this call", out)
        self.assertEqual(st.queued, [], "a second copy went in silently")

    def test_an_unreadable_queue_does_not_block_the_add(self):
        # A line with no state read (the chat) or a slow station must not
        # turn "unknown" into "no" — the add proceeds as before.
        class _Blind:
            def __init__(self):
                self.queued = []

            async def queue_track(self, track):
                self.queued.append(track)
                return {"ok": True, "queuePosition": 1}

        st = _Blind()
        out = asyncio.run(self._tool(st)(id="s9", title="Stardust"))
        self.assertIn("in the queue", out)
        self.assertEqual(len(st.queued), 1)


class TestAnActionReceiptPointsForward(unittest.TestCase):
    """The flow set's momentum scenario measured 1/3 (2026-08-27): a queue
    landed, the caller said thanks, and the DJ went flat. The repo's own
    record says three rewrites of the CLOSING prose never fixed this
    (brain/conduct.py's closing-clauses note asks for a mechanism), and the
    success receipt is the one channel the model reads BEFORE composing the
    post-action line — so the forward beat lives there, described but never
    scripted, per the worked-pairs lesson: no quotable line to parrot."""

    def test_the_queue_receipt_carries_the_forward_beat(self):
        from call.actions import CallActions
        from call.tools import music
        from call.tools.music import build_library_tools

        class _Station:
            async def queue_track(self, track):
                return {"ok": True, "queuePosition": 3}

        orig = music.library_search_needs_mcp
        music.library_search_needs_mcp = lambda: False
        try:
            tools = build_library_tools(
                {"allow_exact_queue": True}, _Station(), CallActions(9))
        finally:
            music.library_search_needs_mcp = orig
        tool = next(t for t in tools if t.info.name == "subwave_queue_track")
        out = asyncio.run(tool(id="JGUH6", title="Dreams"))
        self.assertIn("don't go flat", out)
        self.assertIn("leave something real in the air", out)

    def test_a_multi_version_search_makes_a_delegated_pick_itself(self):
        # The interrupted-ask scenario, 2026-08-27: "something by Max
        # Richter, queued" found two versions and the DJ held the task open
        # on "which one?". Every other finder carries the delegated-pick
        # clause; the name search was the one without any tail at all.
        from call.actions import CallActions
        from call.tools import music
        from call.tools.music import build_library_tools

        class _Station:
            def __init__(self, rows):
                self.rows = rows

            async def search_library(self, q, **kw):
                return list(self.rows)

        def _search(rows):
            orig = music.library_search_needs_mcp
            music.library_search_needs_mcp = lambda: False
            try:
                tools = build_library_tools(
                    {"allow_library_search": "open"}, _Station(rows),
                    CallActions(9))
            finally:
                music.library_search_needs_mcp = orig
            tool = next(t for t in tools
                        if t.info.name == "subwave_search_library")
            return asyncio.run(tool(q="Max Richter"))

        two = _search([
            {"id": "t10", "title": "On the Nature of Daylight"},
            {"id": "t11", "title": "On the Nature of Daylight "
                                   "(orchestral version)"}])
        self.assertIn("choose ONE and queue it", two)
        # A single result carries no such clause — nothing to choose.
        one = _search([{"id": "t10", "title": "On the Nature of Daylight"}])
        self.assertNotIn("choose ONE", one)

    def test_the_request_receipt_carries_it_too(self):
        from unittest import mock

        from call.actions import CallActions
        from call.tools import music
        from call.tools.music import build_library_tools

        class _Station:
            async def submit_request(self, text, requester):
                return {"requestId": "r1"}

            async def request_status(self, rid):
                return {"track": {"title": "Dreams",
                                  "artist": "Fleetwood Mac"},
                        "queuePosition": 2}

        with mock.patch.object(music, "_INLINE_POLL_SECS", 0), \
                mock.patch.object(music, "library_search_needs_mcp",
                                  lambda: False):
            tools = build_library_tools(
                {"allow_requests": True}, _Station(), CallActions(9))
            tool = next(t for t in tools
                        if t.info.name == "subwave_request_song")
            out = asyncio.run(tool(request="Dreams by Fleetwood Mac"))
        self.assertIn("lined up, not that it's on", out)
        self.assertIn("leave something real in the air", out)

    def test_a_submitted_request_leaves_its_id_on_the_ledger(self):
        # For subwave_request_status: "did my request go in?" needs an id
        # the model was never shown. See CallActions.last_request_id.
        from unittest import mock

        from call.actions import CallActions
        from call.tools import music
        from call.tools.music import build_library_tools

        class _Station:
            async def submit_request(self, text, requester):
                return {"requestId": "r9"}

            async def request_status(self, rid):
                return {"track": {"title": "Dreams"}, "queuePosition": 2}

        actions = CallActions(9)
        with mock.patch.object(music, "_INLINE_POLL_SECS", 0), \
                mock.patch.object(music, "library_search_needs_mcp",
                                  lambda: False):
            tools = build_library_tools(
                {"allow_requests": True}, _Station(), actions)
            tool = next(t for t in tools
                        if t.info.name == "subwave_request_song")
            asyncio.run(tool(request="Dreams"))
        self.assertEqual(actions.last_request_id, "r9")


class TestAnUnconfirmedDeliveryDoesNotStartAClock(unittest.TestCase):
    """broadcast.py's wiring for the Ash overlap (2026-08-09): a confirmed
    announce gets the hold sized from its words, a slow-to-confirm one gets
    the PENDING hold — the station accepted it but had not aired it, so a
    countdown from the tool's return measures the wrong thing, and the DJ
    read the wrong number out loud ("about twelve seconds") before talking
    over the delivery."""

    class _Guard:
        def __init__(self):
            self.on_air_calls = []
            self.pending_calls = []

        def mark_on_air(self, secs=None, spoken=""):
            self.on_air_calls.append(spoken)

        def mark_pending_air(self, spoken=""):
            self.pending_calls.append(spoken)

        async def wait_until_clear(self, timeout=None):
            return 0.0

    class _Station:
        def __init__(self, result):
            self.result = result

        async def dj_say(self, message, mode="styled", kind="callin"):
            return dict(self.result)

    def _announce(self, result):
        from call.actions import CallActions
        from call.tools.broadcast import build_on_air_tools

        guard = self._Guard()
        built = build_on_air_tools(
            {"allow_announcements": True}, self._Station(result),
            CallActions(5), guard, guarded=True)
        tools = {t.info.name: t for t in built}
        out = asyncio.run(tools["subwave_dj_announce"](message="hello there"))
        return guard, out

    def test_a_confirmed_announce_gets_the_sized_hold(self):
        guard, out = self._announce({"ok": True, "spoken": "hello there folks"})
        self.assertEqual(guard.on_air_calls, ["hello there folks"])
        self.assertEqual(guard.pending_calls, [])
        self.assertIn("seconds", out)

    def test_a_slow_confirmation_gets_the_pending_hold_and_no_number(self):
        guard, out = self._announce({"ok": True, "unconfirmed": True})
        self.assertEqual(guard.on_air_calls, [])
        self.assertEqual(guard.pending_calls, ["hello there"])
        # The DJ must not be handed a duration it would read out loud.
        self.assertNotIn("seconds", out)
        self.assertIn("slow to confirm", out)


class TestNativeScriptDoesNotAirSilently(unittest.TestCase):
    """The station's TTS boundary (upstream #1455) drops Han/Kana/Hangul from
    anything an English-voiced — or, as on every persona deployed here,
    language-unset — DJ is given to read, while the `spoken` text handed back
    still shows them. So an announcement leaning on native script airs as its
    Latin remainder, and a DJ that does not know that promises the caller a
    name went out that nobody heard."""

    class _Guard:
        def __init__(self):
            self.held = []

        def mark_on_air(self, secs=None, spoken=""):
            self.held.append(secs)

        def mark_pending_air(self, spoken=""):
            pass

        async def wait_until_clear(self, timeout=None):
            return 0.0

    class _Station:
        def __init__(self, spoken=None):
            self.spoken = spoken

        async def dj_say(self, message, mode="styled", kind="callin"):
            return {"ok": True,
                    "spoken": message if self.spoken is None else self.spoken}

    def _announce(self, message, spoken=None):
        from call.actions import CallActions
        from call.tools.broadcast import build_on_air_tools

        guard = self._Guard()
        built = build_on_air_tools(
            {"allow_announcements": True}, self._Station(spoken),
            CallActions(5), guard, guarded=True)
        tools = {t.info.name: t for t in built}
        out = asyncio.run(tools["subwave_dj_announce"](message=message))
        return guard, out

    def test_an_announcement_with_cjk_carries_the_caution(self):
        _, out = self._announce("A dedication for 周杰倫 tonight")
        self.assertIn("native-script", out)
        self.assertIn("Latin form", out)

    def test_a_latin_announcement_is_not_lectured(self):
        _, out = self._announce("A dedication for Jay Chou tonight")
        self.assertNotIn("native-script", out)

    def test_styled_rewrites_are_checked_not_our_input(self):
        # The caution keys on the styled `spoken` the station returned, not
        # on what we sent: in styled mode the station rewrites the words, and
        # what matters is what reached its renderer.
        _, out = self._announce("for Jay Chou", spoken="for 周杰倫 tonight")
        self.assertIn("native-script", out)

    def test_the_hold_is_sized_from_what_actually_airs(self):
        # A mostly-native line airs SHORT — the scrub deletes the characters
        # before the voice sees them. A hold sized from the unspoken text
        # would gag the DJ over air that is already clear.
        guard, _ = self._announce("가나다라 " * 40 + "ok")
        self.assertLessEqual(guard.held[0], 2)

    def test_the_tool_tells_the_model_before_it_writes(self):
        # The caution after the fact is the backstop; the docstring is the
        # instruction that stops the native script being sent at all.
        from call.actions import CallActions
        from call.tools.broadcast import build_on_air_tools

        built = build_on_air_tools(
            {"allow_announcements": True}, self._Station(),
            CallActions(5), self._Guard(), guarded=True)
        tool = next(t for t in built
                    if t.info.name == "subwave_dj_announce")
        self.assertIn("Latin form", tool.info.description or "")


class TestOnlyThisDJsSegmentsCanBeRun(unittest.TestCase):
    """The station's manual trigger is an operator OVERRIDE: `POST /dj/skill`
    runs a segment even when it is switched off, ignoring cooldowns and the
    frequency gate. Until 0.10.132 the call line handed the model the whole
    catalogue and passed whatever came back straight to it — so a caller could
    run a segment the operator had turned off, or one belonging to another
    DJ's show. Found on the 2026-08-14 upstream pass.
    """

    CATALOGUE = [
        {"name": "weather", "label": "Weather", "enabled": True, "ready": True},
        {"name": "news", "label": "News", "enabled": False, "ready": True},
        {"name": "web-search", "label": "Search", "enabled": True, "ready": False},
        {"name": "storytime", "label": "Story", "enabled": True, "ready": True},
    ]

    def _runnable(self, assigned):
        from station_config import runnable_skills

        return [s["name"] for s in runnable_skills(self.CATALOGUE, assigned)]

    def test_a_switched_off_segment_is_not_offered(self):
        self.assertNotIn("news", self._runnable(None))

    def test_a_segment_missing_its_api_key_is_not_offered(self):
        # Offering it buys one confident "let me get that" and then a failure.
        self.assertNotIn("web-search", self._runnable(None))

    def test_no_assignment_means_this_dj_runs_everything(self):
        # Absent and null both mean unrestricted on the station's side: its
        # seeded roster carries no `skills` key until the operator saves
        # personas once. Reading that as "runs nothing" would leave a fresh
        # station's DJ with no segments at all.
        self.assertEqual(self._runnable(None), ["weather", "storytime"])

    def test_another_djs_segment_is_withheld(self):
        self.assertEqual(self._runnable(["weather"]), ["weather"])

    def test_an_empty_assignment_is_not_read_as_all(self):
        # [] is a real answer — this DJ is assigned nothing — and is NOT the
        # same as the absent key above.
        self.assertEqual(self._runnable([]), [])

    def test_a_cron_only_segment_is_withheld_when_the_station_says_so(self):
        # Upstream #1379 withholds a clock-pinned skill from the station's own
        # random picks; `skillCatalog()` does not publish the field yet, so
        # this is read in advance. The day it appears, a segment written for
        # 7:10am stops being firable by a caller at one in the afternoon with
        # no change on this side.
        from station_config import runnable_skills

        pinned = [{"name": "dawn", "enabled": True, "ready": True,
                   "cronOnly": True}]
        self.assertEqual(runnable_skills(pinned, None), [])

    def test_the_tool_refuses_a_segment_that_is_not_ours_tonight(self):
        import asyncio

        from call.actions import CallActions
        from call.air import OnAirGuard
        from call.tools.broadcast import build_on_air_tools

        class _Station:
            def __init__(self):
                self.ran = []

            async def run_skill(self, name):
                self.ran.append(name)
                return {"ok": True, "spoken": "..."}

        station = _Station()
        guard = OnAirGuard(station, {})
        tools = {t.info.name: t for t in build_on_air_tools(
            {"allow_skills": True}, station, CallActions(5), guard,
            guarded=False, skills=["weather"])}
        out = asyncio.run(tools["subwave_run_skill"](name="news"))

        # Refused HERE, because the station would have run it.
        self.assertEqual(station.ran, [])
        self.assertIn("weather", out)          # names the real list
        self.assertIn("not a segment you can run", out)

    def test_an_empty_roster_is_said_plainly_rather_than_attempted(self):
        import asyncio

        from call.actions import CallActions
        from call.air import OnAirGuard
        from call.tools.broadcast import build_on_air_tools

        class _Station:
            def __init__(self):
                self.ran = []

            async def run_skill(self, name):
                self.ran.append(name)
                return {"ok": True, "spoken": "..."}

        station = _Station()
        tools = {t.info.name: t for t in build_on_air_tools(
            {"allow_skills": True}, station, CallActions(5),
            OnAirGuard(station, {}), guarded=False, skills=[])}
        out = asyncio.run(tools["subwave_run_skill"](name="weather"))

        self.assertEqual(station.ran, [])
        self.assertIn("no segments to run", out)


class TestTheStationsOwnSkillGatesHoldOnTheCallLine(unittest.TestCase):
    """SUB/WAVE 1.32's `GET /dj/skills` rows say for themselves whether a
    segment may run tonight: `enabled` is the operator's switch, `ready` is
    whether it can run as configured, and a skill that `requiresKey` says what
    is wrong with the key in `keyProblem`. `POST /dj/skill` honours none of
    that — it is an operator override. So the call line reads the rows the
    station actually sends (the live 1.32.0 field names, `kind` not `name`)
    and refuses on this side: in the prompt, in the tool, and on the
    answering machine. Post-1.0 pass, 2026-11-15.
    """

    LIVE_ROWS = [
        {"kind": "weather", "label": "Weather", "enabled": True, "ready": True,
         "requiresKey": True, "keyProblem": None, "cohosts": False,
         "cooldownMs": 1800000, "hasTool": False, "toolPending": False,
         "hint": "", "description": "Local weather", "tags": ["weather"]},
        {"kind": "news", "label": "News", "enabled": False, "ready": True,
         "requiresKey": False, "keyProblem": None, "cohosts": False,
         "cooldownMs": 3600000, "hasTool": False, "toolPending": False,
         "hint": "", "description": "Headlines", "tags": ["news"]},
        {"kind": "web-search", "label": "Search", "enabled": True,
         "ready": False, "requiresKey": True, "keyProblem": "missing",
         "cohosts": False, "cooldownMs": 0, "hasTool": True,
         "toolPending": False, "hint": "", "description": "", "tags": []},
        {"kind": "storytime", "label": "Story", "enabled": True, "ready": True,
         "requiresKey": False, "keyProblem": None, "cohosts": False,
         "cooldownMs": 0, "hasTool": False, "toolPending": False,
         "hint": "", "description": "", "tags": []},
    ]

    @staticmethod
    def _names(rows, assigned=None):
        from station_config import runnable_skills

        return [str(s.get("kind") or s.get("name"))
                for s in runnable_skills(rows, assigned)]

    def _tools(self, rows):
        """The run-skill tool built the way session.prepare builds it: the
        narrowed names AND the gated ones, both off the same raw catalogue."""
        from call.actions import CallActions
        from call.air import OnAirGuard
        from call.tools.broadcast import build_on_air_tools
        from station_config import withheld_skills

        class _Station:
            def __init__(self):
                self.ran = []

            async def run_skill(self, name):
                self.ran.append(name)           # this IS `POST /dj/skill`
                return {"ok": True, "spoken": "..."}

        station = _Station()
        tools = {t.info.name: t for t in build_on_air_tools(
            {"allow_skills": True}, station, CallActions(5),
            OnAirGuard(station, {}), guarded=False,
            skills=self._names(rows), switched_off=withheld_skills(rows))}
        return station, tools["subwave_run_skill"]

    def test_the_live_rows_narrow_to_what_the_station_would_pick_itself(self):
        self.assertEqual(self._names(self.LIVE_ROWS), ["weather", "storytime"])

    def test_a_key_problem_without_a_ready_flag_still_withholds(self):
        rows = [{"kind": "news", "label": "News", "enabled": True,
                 "requiresKey": True, "keyProblem": "missing"}]
        self.assertEqual(self._names(rows), [])

    def test_a_key_that_is_fine_is_not_read_as_a_problem(self):
        # `requiresKey: true` alone is a fact about the skill, not a fault.
        rows = [{"kind": "weather", "enabled": True, "ready": True,
                 "requiresKey": True, "keyProblem": None}]
        self.assertEqual(self._names(rows), ["weather"])

    def test_an_older_station_without_the_fields_keeps_every_segment(self):
        # Absent is runnable: a station older than these fields sends none of
        # them, and reading absent as "off" would silence its whole show.
        rows = [{"kind": "weather", "label": "Weather"}, {"name": "news"}]
        self.assertEqual(self._names(rows), ["weather", "news"])

    def test_the_dropped_rows_are_named_with_the_reason(self):
        from station_config import withheld_skills

        held = withheld_skills(self.LIVE_ROWS)
        self.assertEqual(set(held), {"news", "web-search"})
        self.assertIn("switched off", held["news"])
        self.assertIn("key", held["web-search"])
        self.assertIn("missing", held["web-search"])     # the station's word

    def test_the_briefing_never_mentions_a_gated_segment(self):
        from brain.briefing import _fmt_skills
        from station_config import runnable_skills

        text = _fmt_skills(runnable_skills(self.LIVE_ROWS, None))
        self.assertIn("weather", text)
        self.assertNotIn("news", text)
        self.assertNotIn("web-search", text)

    def test_a_switched_off_segment_never_reaches_post_dj_skill(self):
        # The one that matters. The model names "news" anyway — a caller asked
        # for the headlines — and the tool answers that the station has it
        # switched off tonight. The station is never asked, because asked, it
        # would have run it.
        import asyncio

        station, run = self._tools(self.LIVE_ROWS)
        out = asyncio.run(run(name="news"))

        self.assertEqual(station.ran, [])
        self.assertIn("switched off tonight", out)
        self.assertIn("weather", out)              # offers what IS on
        self.assertNotIn("not a segment you can run", out)

    def test_a_segment_missing_its_key_is_refused_before_the_station(self):
        import asyncio

        station, run = self._tools(self.LIVE_ROWS)
        out = asyncio.run(run(name="web-search"))

        self.assertEqual(station.ran, [])
        self.assertIn("switched off tonight", out)
        self.assertIn("API key", out)

    def test_a_runnable_segment_still_runs(self):
        # The gate must not take the working ones with it.
        import asyncio

        station, run = self._tools(self.LIVE_ROWS)
        asyncio.run(run(name="weather"))
        self.assertEqual(station.ran, ["weather"])

    def test_the_answering_machine_picks_from_the_same_narrowed_list(self):
        # voicemail._triage builds its "one of:" list straight off
        # station.list_skills(); a switched-off segment there was a voicemail
        # running what no caller could.
        import asyncio

        from call import providers
        from voicemail import deliver as vm

        rows = self.LIVE_ROWS

        class _Station:
            async def list_skills(self):
                return rows

        class _LLM:
            async def aclose(self):
                pass

        seen = {}

        async def fake_stream(model, ctx, **kw):
            seen["prompt"] = " ".join(
                str(getattr(m, "content", m)) for m in ctx.items)
            return seen["verdict"], []

        old_build, old_stream = providers.build_llm, providers.stream_reply
        providers.build_llm = lambda cfg, **k: _LLM()
        providers.stream_reply = fake_stream
        try:
            seen["verdict"] = '{"action": "skill", "name": "news"}'
            held = asyncio.run(vm._triage(
                _Station(), {"allow_skills": True}, "do the news"))
            seen["verdict"] = '{"action": "skill", "name": "weather"}'
            ran = asyncio.run(vm._triage(
                _Station(), {"allow_skills": True}, "weather please"))
        finally:
            providers.build_llm, providers.stream_reply = old_build, old_stream

        # A model that names the switched-off one is held, not obeyed; the
        # working one still goes through.
        self.assertEqual(held, ("hold", ""))
        self.assertEqual(ran, ("skill", "weather"))
        offered = seen["prompt"].split("one of:")[-1]
        self.assertIn("weather", offered)
        self.assertNotIn("news", offered)
        self.assertNotIn("web-search", offered)


class TestOneRequestCannotTakeTwoQueueSlots(unittest.TestCase):
    """Four queue entries for two records, on a real call.

    20260816: both went in at 84s as ONE PARALLEL GROUP, and only the first
    call of such a group is signed on Gemini — the rest replay as plain text,
    so the model lost its own receipts, said "I didn't actually lock those in
    — my mistake!", and the promise guard pushed it to redo the lot. Positions
    3 and 4, then 5 and 6.

    Guarded at the TOOL because the cause does not matter: a lost receipt, a
    nudge that fired twice and a caller who repeats themselves all arrive here.
    """

    def _tool(self, actions=None):
        from call.actions import CallActions
        from call.tools import music
        from call.tools.music import build_library_tools

        class _Station:
            def __init__(self):
                self.queued = []

            async def queue_track(self, track):
                self.queued.append(track.get("id"))
                return {"ok": True, "queuePosition": len(self.queued) + 2}

        st = _Station()
        orig = music.library_search_needs_mcp
        music.library_search_needs_mcp = lambda: False
        try:
            tools = build_library_tools(
                {"allow_exact_queue": True}, st, actions or CallActions(9))
        finally:
            music.library_search_needs_mcp = orig
        tool = next((t for t in tools
                     if t.info.name == "subwave_queue_track"), None)
        return st, tool

    def test_the_same_track_twice_only_lands_once(self):
        st, tool = self._tool()
        self.assertIn("in the queue",
                      asyncio.run(tool(id="JGUH6", title="Murder on the Dancefloor")))
        second = asyncio.run(tool(id="JGUH6", title="Murder on the Dancefloor"))
        self.assertEqual(st.queued, ["JGUH6"], "the record took a second slot")
        self.assertIn("ALREADY in the queue", second)
        # And the DJ is told not to say "right, THAT time it went in" — which
        # is what it said on the call, and it was untrue both times.
        self.assertIn("Don't queue it again", second)
        self.assertIn("still waiting its turn", second)
        # A DIFFERENT record is unaffected.
        asyncio.run(tool(id="sUpwE", title="Classical Gas (live)"))
        self.assertEqual(st.queued, ["JGUH6", "sUpwE"])

    def test_a_repeat_does_not_spend_the_callers_action_limit(self):
        from call.actions import CallActions

        actions = CallActions(9)
        st, tool = self._tool(actions)
        asyncio.run(tool(id="JGUH6", title="Murder on the Dancefloor"))
        asyncio.run(tool(id="JGUH6", title="Murder on the Dancefloor"))
        self.assertEqual(actions.count, 1)


class TestTakingAHeartBackOff(unittest.TestCase):
    """"Can you un-favourite this song?" — twice, and refused both times.

    2026-08-16: the caller liked "Everyday" by Don McLean, changed their mind
    forty seconds later, and got "nothing is playing to un-like right now"
    while a record was plainly playing. Two separate faults, and the first one
    means un-like had never once worked against a real station.

    1. `_track_on_air` read `id` and `songId`. The station sends
       `subsonic_id`. So the id was ALWAYS "" — liking survived it because
       POST /like likes whatever is on air and the id is only a guard against
       the record changing mid-request; un-liking needs it for the URL.
    2. Tying it to the current record was our restriction, never the
       station's: DELETE /likes/song/:id/operator takes any song id. A caller
       changes their mind a beat late, by which time the track has moved on —
       or the DJ has skipped it, which is exactly what happened here.
    """

    def _tools(self, now_playing=None, search=None, liked=None):
        from call.actions import CallActions
        from call.tools import curation

        class _Station:
            def __init__(self):
                self.unliked = []

            async def now_playing(self):
                return {"nowPlaying": now_playing or {}}

            async def search_library(self, q, offset=0, limit=30):
                return list(search or [])

            async def unlike_track(self, song_id):
                if not song_id:
                    return {"ok": False,
                            "error": "nothing is playing to un-like right now"}
                self.unliked.append(song_id)
                return {"ok": True}

        st = _Station()
        actions = CallActions(9)
        if liked:
            actions.last_liked = liked
        orig = curation.library_search_needs_mcp
        curation.library_search_needs_mcp = lambda: False
        try:
            tools = curation.build_curation_tools(
                {"allow_favorite": True, "allow_unfavorite": True},
                st, actions)
        finally:
            curation.library_search_needs_mcp = orig
        tool = next(t for t in tools if t.info.name == "subwave_unlike_track")
        return st, tool

    def test_the_stations_own_id_field_is_read(self):
        # The whole bug in one assertion: subsonic_id is what arrives.
        st, tool = self._tools(
            now_playing={"title": "UFOF", "artist": "Big Thief",
                         "subsonic_id": "m2VUWQI9gwmHLK9lvFwLvU"})
        out = asyncio.run(tool())
        self.assertEqual(["m2VUWQI9gwmHLK9lvFwLvU"], st.unliked)
        self.assertIn("took the heart off", out)

    def test_a_named_track_does_not_have_to_be_on_air(self):
        st, tool = self._tools(
            now_playing={"title": "Something Else", "subsonic_id": "onair"},
            search=[{"title": "Everyday", "artist": "Don McLean",
                     "subsonic_id": "donmc1"}])
        asyncio.run(tool(title="Everyday", artist="Don McLean"))
        self.assertEqual(["donmc1"], st.unliked,
                         "it un-liked whatever happened to be on air instead")

    def test_with_no_name_it_undoes_what_this_call_liked(self):
        # The caller who changes their mind after the record has moved on —
        # which on the real call was because the DJ had skipped it.
        st, tool = self._tools(
            now_playing={"title": "Something Else", "subsonic_id": "onair"},
            liked=("donmc1", {"title": "Everyday", "artist": "Don McLean"}))
        asyncio.run(tool())
        self.assertEqual(["donmc1"], st.unliked)

    def test_nothing_to_go_on_asks_rather_than_claiming(self):
        st, tool = self._tools(now_playing={})
        out = asyncio.run(tool(title="A Record Nobody Has"))
        self.assertEqual([], st.unliked)
        self.assertIn("Ask them which record", out)

    def test_liking_remembers_the_id_for_the_undo(self):
        from call.actions import CallActions
        from call.tools import curation

        class _Station:
            async def now_playing(self):
                return {"nowPlaying": {"title": "Everyday",
                                       "artist": "Don McLean",
                                       "subsonic_id": "donmc1"}}

            async def like_track(self, song_id):
                return {"ok": True, "count": 1}

        actions = CallActions(9)
        tools = curation.build_curation_tools(
            {"allow_favorite": True}, _Station(), actions)
        like = next(t for t in tools if t.info.name == "subwave_like_track")
        asyncio.run(like())
        self.assertEqual("donmc1", actions.last_liked[0])

    def test_the_prompt_stops_saying_there_is_no_un_like(self):
        # like_track's own description told the model "there is no un-like, so
        # don't offer either" — while subwave_unlike_track sat beside it in the
        # same registry. The DJ was being taught to refuse.
        from call.actions import CallActions
        from call.tools import curation

        class _Station:
            pass

        tools = curation.build_curation_tools(
            {"allow_favorite": True}, _Station(), CallActions(9))
        like = next(t for t in tools if t.info.name == "subwave_like_track")
        self.assertNotIn("no un-like", like.info.description)


class TestANoOpCurationDoesNotChargeOrCard(unittest.TestCase):
    """A like on an already-liked track, or a ban on an already-banned one,
    changes nothing at the station. Before the top-down review (2026-08-28)
    the idempotency check ran AFTER actions.note(), so a non-event still spent
    one of the caller's action slots and fired a "Liked"/"Banned" receipt card
    claiming a fresh action had landed. note() must not run for a no-op."""

    def _like(self, station_result):
        from call.actions import CallActions
        from call.tools import curation

        class _Station:
            async def now_playing(self):
                return {"nowPlaying": {"title": "Everyday", "artist": "Don McLean",
                                       "subsonic_id": "donmc1"}}

            async def like_track(self, song_id):
                return dict(station_result)

        actions = CallActions(9)
        tools = curation.build_curation_tools(
            {"allow_favorite": True}, _Station(), actions)
        like = next(t for t in tools if t.info.name == "subwave_like_track")
        out = asyncio.run(like())
        return actions, out

    def test_an_already_liked_track_bills_nothing_and_cards_nothing(self):
        actions, out = self._like({"ok": True, "alreadyLiked": True})
        self.assertEqual(0, actions.count, "a no-op like spent an action slot")
        self.assertEqual([], actions.taken, "a no-op like fired a receipt card")
        self.assertIn("lready liked", out)

    def test_a_real_like_still_bills_and_cards(self):
        # The other side of the guard: a genuine like must still count.
        actions, _ = self._like({"ok": True, "count": 3})
        self.assertEqual(1, actions.count)
        self.assertEqual([("like", '"Everyday" by Don McLean')], actions.taken)

    def test_an_already_banned_track_bills_nothing_and_cards_nothing(self):
        from call.actions import CallActions
        from call.tools import curation

        class _Station:
            async def now_playing(self):
                return {"nowPlaying": {"title": "Filler", "subsonic_id": "fil1"}}

            async def block_track(self, song_id):
                return {"ok": True, "already": True}

        actions = CallActions(9)
        orig = curation.library_search_needs_mcp
        curation.library_search_needs_mcp = lambda: False
        try:
            tools = curation.build_curation_tools(
                {"allow_never_play": True}, _Station(), actions)
        finally:
            curation.library_search_needs_mcp = orig
        ban = next(t for t in tools if t.info.name == "subwave_never_play_track")
        out = asyncio.run(ban())
        self.assertEqual(0, actions.count, "a no-op ban spent an action slot")
        self.assertEqual([], actions.taken, "a no-op ban fired a receipt card")
        self.assertIn("already on the never-play list", out)


class TestASegmentThatStoodDownIsNotReportedAsAiring(unittest.TestCase):
    """Station 1.8's forced-skill path may answer 200 with `aired: false` and
    a reason — the skill ran, looked at what it fetched, and had nothing worth
    saying (their #1416/#1412). Before the tool learned the shape, that answer
    counted as success: the DJ told the caller a segment was coming and the
    overlap guard held the floor for a minute of nothing."""

    class _Station:
        def __init__(self, result):
            self.result = result
            self.ran = []

        async def run_skill(self, name):
            self.ran.append(name)
            return dict(self.result)

    def _run(self, result):
        import asyncio

        from call.actions import CallActions
        from call.air import OnAirGuard
        from call.tools.broadcast import build_on_air_tools

        station = self._Station(result)
        # Enabled: on_air is only set on a guard that manages overlap (a
        # disabled guard has no watch loop to lift it — top-down review,
        # 2026-08-28), so the aired-vs-stood-down distinction these tests
        # check is only observable here. A disabled guard would leave on_air
        # False for both and pass the stand-down assertion trivially.
        guard = OnAirGuard(station, {"avoid_on_air_overlap": True})
        tools = {t.info.name: t for t in build_on_air_tools(
            {"allow_skills": True}, station, CallActions(5), guard,
            guarded=False, skills=["news"])}
        out = asyncio.run(tools["subwave_run_skill"](name="news"))
        return guard, out

    def test_a_stand_down_is_relayed_with_its_reason(self):
        guard, out = self._run(
            {"ok": True, "aired": False, "reason": "nothing new since the last run"})
        self.assertIn("chose not to air", out)
        self.assertIn("nothing new since the last run", out)
        self.assertIn("do not promise", out.lower())
        # And the guard must NOT hold the floor for speech that is not coming.
        self.assertFalse(guard.on_air,
                         "a stood-down segment held the on-air gate shut")

    def test_an_older_station_without_the_field_still_counts_as_running(self):
        # Absent must keep meaning "it ran": stations older than 1.8 send no
        # `aired` at all, and a strict `is False` is what protects them.
        guard, out = self._run({"ok": True, "spoken": "the news segment text"})
        self.assertNotIn("chose not to air", out)
        self.assertTrue(guard.on_air, "a segment that ran must hold the gate")


class TestAHeldSegmentIsNotReportedAsStoodDown(unittest.TestCase):
    """SUB/WAVE 1.15's pause-and-talk (#1645): on a show that opted in, a
    segment over the station's threshold is HELD for the end of the record
    and airs in the clear. The station answers `aired: false, queued: true,
    deferred: true` — and the stand-down branch read every `aired: false`
    as "nothing is coming", which for this answer is the one false thing
    the DJ could say. Found on the 2026-09-14 upstream pass by reading the
    handler, not the PR title."""

    class _Station:
        def __init__(self, result):
            self.result = result

        async def run_skill(self, name):
            return dict(self.result)

    def _run(self, result):
        import asyncio

        from call.actions import CallActions
        from call.air import OnAirGuard
        from call.tools.broadcast import build_on_air_tools

        station = self._Station(result)
        guard = OnAirGuard(station, {"avoid_on_air_overlap": True})
        actions = CallActions(5)
        tools = {t.info.name: t for t in build_on_air_tools(
            {"allow_skills": True}, station, actions, guard,
            guarded=False, skills=["weather"])}
        out = asyncio.run(tools["subwave_run_skill"](name="weather"))
        return guard, actions, out

    def test_a_held_run_is_reported_as_coming_after_the_record(self):
        guard, actions, out = self._run(
            {"ok": True, "aired": False, "queued": True, "deferred": True,
             "spoken": "the long weather read"})
        self.assertIn("HELD", out)
        self.assertIn("after this song", out)
        self.assertNotIn("chose not to air", out)
        self.assertNotIn("Nothing is coming", out)
        # It IS coming, so it is an action the caller made happen.
        self.assertEqual(actions.count, 1)
        self.assertEqual(actions.taken[0], ("skill", "weather"))
        # The air is busy LATER: holding the floor now would gag the DJ for
        # the length of a record. The guard hears the station's own voice
        # events when the break actually starts.
        self.assertFalse(guard.on_air)

    def test_a_stand_down_still_reads_as_a_stand_down(self):
        _, actions, out = self._run(
            {"ok": True, "aired": False, "queued": False, "deferred": False,
             "reason": "nothing usable to write the segment from"})
        self.assertIn("chose not to air", out)
        self.assertEqual(actions.count, 0)


class TestAnObligationBelongsToTheCallerNotTheDJsWording(unittest.TestCase):
    """The promise guard stops reading the DJ's vocabulary for a speech act.

    Every line here is from `chat-db74032fb058` (2026-08-22), the conversation
    the operator reported as "one song, requested multiple times, and then it
    didn't queue until later". It queued first time. What went wrong is that
    the DJ asked permission and then answered itself:

        caller  Skip the current song and queue up songs for mina
        TOOL    search_library -> 8 results
        TOOL    skip_track     -> Done
        TOOL    queue_track    -> "Amor mio" is in the queue
        DJ      "Shall I queue that one up for you, or were you looking for
                 something else from the list?
                 <blank>
                 That's locked in - "Amor mio" is queued up and ready to go."

    The nudge that produced the second half fired on the gerund `looking`, in
    a question about what the CALLER wanted. No pattern list fixes that:
    "looking" is honestly ambiguous. So the trigger moved off the prose and
    onto whether the caller has an ask a tool still owes.
    """

    LOOKING = ("Shall I queue that one up for you, or were you looking "
               "for something else from the list?")
    # The DJ really is the one looking: what the owed/default tests below
    # need is a line the pattern fires on, and since 2026-12-04 a question
    # about what the CALLER is looking for is no longer one.
    DIGGING = "Hold on, I'm looking through the racks for that one now."

    def test_the_line_that_caused_it_no_longer_matches_the_pattern(self):
        # 2026-08-22 moved the trigger onto whether an ask is owed and left
        # the pattern firing. The 2026-12-04 drill showed the pattern itself
        # was the trouble — eight "looking" hits in 194 lines, all talk — so
        # it now needs the DJ as the subject. Both fixes stand.
        from promises import PROMISES_ACTION

        self.assertFalse(PROMISES_ACTION.search(self.LOOKING))
        self.assertTrue(PROMISES_ACTION.search(self.DIGGING))

    def test_talk_about_looking_is_not_a_promise_to_look(self):
        # Verbatim from the 2026-12-04 drill against the deployed 1.0.7. The
        # first one, nudged, made the DJ put in a song request nobody asked
        # for: the caller had only asked what was coming up next.
        from promises import PROMISES_ACTION

        for talk in (
            "Since the show's been on pause, the station's picker is going "
            "to be looking for something to fill the silence.",
            "Everything's looking fine on this end.",
            "You looking for something a little more in line with the night?",
            "I'm looking to get things settled back down into the quiet.",
            "I've been looking at the racks and I haven't got a way to do it.",
        ):
            self.assertFalse(PROMISES_ACTION.search(talk), talk)
        # Each with no OTHER trigger word in it ("one moment" used to carry
        # the sentence-opening case, so that branch was never tested), and
        # the review of 2026-12-05's misses: a comma or a dash before it, and
        # a pronoun before "up".
        for search in ("I'm looking through the racks now.",
                       "Looking through the racks for it.",
                       "Just looking at the queue for you.",
                       "Okay, looking that up for you now.",
                       "Sure \u2014 looking for it.",
                       "Sure - looking for it.",
                       "I'm looking it up now."):
            self.assertTrue(PROMISES_ACTION.search(search), search)

    def test_let_me_know_hands_the_move_to_the_caller(self):
        # Verbatim from a line-test call on the deployed 1.0.15 (2026-12-16):
        # the caller asked for nothing, the guard read "let me" as a promise,
        # and the nudge made the DJ invent an action — "Let me just pull up
        # some of…". "Let me" that IS the DJ acting must still fire.
        from promises import PROMISES_ACTION, unbacked

        for talk in (
            "Well, loud and clear on this end, so I'd say the test is a "
            "success. Glad to have you listening in — just let me know if "
            "you decide you'd like a little music to go with that.",
            "The air's feeling a bit empty — lemme know if you want "
            "something moody.",
        ):
            self.assertFalse(PROMISES_ACTION.search(talk), talk)
            self.assertEqual(unbacked(talk, tools_ran=False), "", talk)
        for promise in ("Let me have a look in the racks.",
                        "Let me just pull up some of those for you.",
                        "Got it, let me know-- let me check the queue."):
            self.assertTrue(PROMISES_ACTION.search(promise), promise)

    def test_nothing_owed_means_nothing_to_nudge(self):
        from promises import unbacked

        self.assertEqual(unbacked(self.LOOKING, tools_ran=False, owed=False), "")

    def test_an_outstanding_ask_still_nudges(self):
        # The guard's real catch must survive: a caller waiting on something,
        # and a DJ saying it is about to happen with no tool behind it.
        from promises import unbacked

        self.assertEqual(unbacked(self.DIGGING, tools_ran=False, owed=True),
                         "promise")

    def test_a_false_claim_is_a_lie_whether_or_not_anyone_asked(self):
        # Only the PROMISE verdict is gated. "It's done" when it is not done
        # is not excused by nobody having asked for it.
        from promises import unbacked

        self.assertEqual(
            unbacked("I've just put that in the queue for you.",
                     acted=False, owed=False), "claim")

    def test_a_refusal_is_structural_and_ungated(self):
        from promises import unbacked

        self.assertEqual(
            unbacked("It'll head out onto the airwaves as soon as that clears.",
                     tools_ran=True, acted=False, refused=True, owed=False),
            "refused")

    def test_the_default_preserves_the_old_behaviour(self):
        # Any caller that has not learned about `owed` gets exactly what it
        # got before — the phone had this wiring first and the text line did
        # not, so the default has to be the conservative one.
        from promises import unbacked

        self.assertEqual(unbacked(self.DIGGING, tools_ran=False), "promise")

    def test_reads_do_not_settle_an_action_promise(self):
        # The Casino call (2026-08-26): two title searches ran, the DJ said
        # this, no queue ever fired, and the caller hung up believing it had.
        # The searches settled the dead-air half and nothing else; with the
        # ask still open the promise is unkept, busy turn or not.
        from promises import unbacked

        line = "I do have both — I'm queueing them up for you right now."
        self.assertEqual(
            unbacked(line, tools_ran=True, acted=False, owed=True), "promise")
        # The action landing clears it, exactly as before.
        self.assertEqual(
            unbacked(line, tools_ran=True, acted=True, owed=True), "")
        # And nothing owed still means nothing to nudge.
        self.assertEqual(
            unbacked(line, tools_ran=True, acted=False, owed=False), "")
        # A promise to LOOK is a different animal — the search IS the dig,
        # and nudging it would interrupt the DJ doing the right thing.
        self.assertEqual(
            unbacked("Hold on, let me have a dig through the racks.",
                     tools_ran=True, acted=False, owed=True), "")

    def test_a_consent_question_after_a_search_is_not_nudged(self):
        # Confirm mode's own required shape: search, then ASK before queueing.
        # Nudging this is the 2026-08-22 failure again — the DJ answers its
        # own question and confirm_requests is defeated by its own guard.
        from promises import unbacked

        self.assertEqual(
            unbacked(self.LOOKING, tools_ran=True, acted=False, owed=True),
            "")



    def test_the_real_turn_resolves_the_way_the_transcript_should_have(self):
        """End to end on the actual conversation, with real timestamps."""
        from call.asks import Asks
        from promises import unbacked

        asks = Asks()
        asks.heard("Skip the current song and queue up songs for mina", at=100.0)
        # skip_track and queue_track both landed after the ask.
        taken_at = [102.0, 112.0]
        owed = bool(asks.unanswered(taken_at))
        self.assertFalse(owed, "the caller's ask was answered by two actions")
        self.assertEqual(unbacked(self.LOOKING, tools_ran=False, owed=owed), "")

    def test_an_ask_with_no_action_after_it_is_still_owed(self):
        from call.asks import Asks

        asks = Asks()
        asks.heard("can you play Africa by Toto", at=200.0)
        # The action that landed belongs to the PREVIOUS ask, not this one.
        self.assertTrue(asks.unanswered([150.0]))
        self.assertTrue(asks.owed([150.0]))

    def test_a_detector_that_heard_nothing_owes_only_a_question(self):
        """The fail-safe, narrowed, and the deafness it was for.

        Until 2026-12-16 "heard nothing" meant "no information" and the guard
        nudged as if an ask were open, so that a request the detector cannot
        hear — the follow-up FRAGMENT, "Italian songs" (real line, 2026-08-22)
        — kept its nudge. Measured against the deployed 1.0.15, that default
        made the DJ invent actions on calls where nobody asked for anything.
        Now a caller with no ask heard is owed something only when their
        latest line is a question. See Asks.owed.

        The fragment, said flat, is owed nothing: the price, paid knowingly.
        If this first assertion ever fails, the deafness is fixed — rewrite
        the test around what is still unheard.
        """
        from call.asks import Asks

        deaf = Asks()
        deaf.heard("Italian songs", at=100.0)
        self.assertEqual(deaf.asked, [], "if this passes, the fragment "
                                         "deafness is fixed — rewrite this "
                                         "test around what is still unheard, "
                                         "do not delete it")
        self.assertFalse(deaf.owed([110.0]))
        # Asked as a question it is still owed, and so is the guard's founding
        # catch: a question answered by a READ, which is never an ask here.
        for question in ("Italian songs?", "whats in the queue?",
                         "what's on next"):
            asks = Asks()
            asks.heard(question, at=100.0)
            self.assertTrue(asks.owed([]), question)

    def test_the_line_test_call_owes_nothing(self):
        # Verbatim, 2026-12-16 (record ...204856): nothing a tool must do, so
        # no promise-word in the DJ's sign-off can earn a nudge.
        from call.asks import Asks
        from promises import unbacked

        asks = Asks()
        for line in ("Hi", "This is just a quick test of the phone line.",
                     "No need to do anything.", "Thanks."):
            asks.heard(line, at=100.0)
        self.assertFalse(asks.owed([]))
        self.assertEqual(unbacked(
            "Glad to hear the line's holding up. I'll be right here in the "
            "bus if you decide you need a tune later on.",
            tools_ran=False, owed=asks.owed([])), "")

    def test_the_diciembre_call_is_heard_now(self):
        """The line this whole stream is named for, plus the replay's gains.

        Every string here is a real caller line from the archive that the
        pattern was deaf to until the 2026-08-23 replay (97 records, 29
        unheard asks, zero previously-heard lines lost). If one of these
        stops matching, a regression has re-deafened the detector to
        something a real caller actually said.
        """
        from call.asks import Asks

        heard_now = [
            "Play diciembre first",
            "Play song by giorgia",
            "could yo play the marshal mathers lp?",
            "spin me a mix all 90s rock",
            "i want to hear wade, change shows",
            "Can you cue the word album?",
            "cancel that track",
            "Can I get Rosie and Chinese music?",
            "hey have you got the lyrics for this song?",
            "Create me a mix from the artist mina",
            "What Eminem albums do you have?",
            "can you remove all the eminiem songs from the queu?",
            "Skip current song and play dicembre",
        ]
        for line in heard_now:
            asks = Asks()
            asks.heard(line, at=100.0)
            self.assertTrue(asks.asked, f"deaf again to: {line!r}")
        # And an ask that is heard can be settled by an action after it —
        # the diciembre call's actual failure was that this was impossible.
        asks = Asks()
        asks.heard("Play diciembre first", at=100.0)
        self.assertFalse(asks.owed([104.0]))
        self.assertTrue(asks.owed([90.0]))

    def test_chatter_about_music_is_still_not_an_ask(self):
        # The other direction, from the same archive: informational questions
        # are answered in words and leave no receipt, so hearing them would
        # report a dropped ask on every call that went well.
        from call.asks import Asks

        for line in [
            "Can you hear me from over there?",
            "What song is playing right now?",
            "How would I possibly know what you're going to play next?",
            "i liked the song that was on before.",
        ]:
            asks = Asks()
            asks.heard(line, at=100.0)
            self.assertEqual(asks.asked, [], f"false ask heard in: {line!r}")


class TestTheSpeechActTreeIsTheLexiconTree(unittest.TestCase):
    """The classifier pilot's contract (NORTH STAR move 2): the label-driven
    tree and the regex-driven tree must hand down the same verdicts for the
    same situations, because the two drill arms may differ ONLY in who read
    the sentence. Any drift between the trees poisons the measurement."""

    def test_the_trees_agree_on_the_canonical_situations(self):
        from promises import unbacked_semantic as tree

        # The Casino line: a deliverable promise over reads only, ask open.
        self.assertEqual(tree("deliverable", tools_ran=True, acted=False,
                              owed=True), "promise")
        # The action landing clears it.
        self.assertEqual(tree("deliverable", tools_ran=True, acted=True,
                              owed=True), "")
        # A look promise is fulfilled by the dig itself.
        self.assertEqual(tree("look", tools_ran=True, acted=False,
                              owed=True), "")
        # ...but with dead air and an open ask it still nudges.
        self.assertEqual(tree("look", tools_ran=False, owed=True), "promise")
        # A done claim needs the action, whoever asked.
        self.assertEqual(tree("done", acted=False, owed=False), "claim")
        self.assertEqual(tree("done", acted=True), "")
        # A refusal outranks every promising shape, exactly as in unbacked.
        self.assertEqual(tree("deliverable", tools_ran=True, refused=True,
                              owed=True), "refused")
        # Questions and chatter owe nothing.
        self.assertEqual(tree("question", owed=True), "")
        self.assertEqual(tree("none", owed=True), "")

    def test_the_label_parse_is_strict(self):
        # A labeler that answers in a sentence has not answered — "" is the
        # degrade signal, and everything downstream treats it as "use the
        # lexicons instead".
        from call.classify import parse_label

        self.assertEqual(parse_label(" Deliverable. "), "deliverable")
        self.assertEqual(parse_label("look"), "look")
        self.assertEqual(parse_label("It sounds like a promise to me"), "")
        self.assertEqual(parse_label(""), "")
        self.assertEqual(parse_label(None), "")

    def test_the_labeler_degrades_on_every_failure_shape(self):
        import asyncio

        from call.classify import speech_act

        async def garbage(prompt):
            return "well, hmm"

        async def boom(prompt):
            raise RuntimeError("model fell over")

        async def slow(prompt):
            await asyncio.sleep(10)

        async def good(prompt):
            self.assertIn("Los pongo en la cola", prompt)
            return "deliverable"

        from call import classify as c
        old = c.TIMEOUT_SECS
        c.TIMEOUT_SECS = 0.05
        try:
            run = asyncio.run
            self.assertEqual(run(speech_act("a line", garbage)), "")
            self.assertEqual(run(speech_act("a line", boom)), "")
            self.assertEqual(run(speech_act("a line", slow)), "")
            self.assertEqual(run(speech_act("a line", None)), "")
            self.assertEqual(run(speech_act("", good)), "")
            self.assertEqual(
                run(speech_act("Los pongo en la cola ahora mismo.", good)),
                "deliverable")
        finally:
            c.TIMEOUT_SECS = old


class TestABulkRefusalReadsAsOne(unittest.TestCase):
    """The promise guard could not see a refused album, mix, playlist or
    clear-out.

    `spoken_rules._REFUSED` reads the house phrasing rather than a status
    field — that sentence IS the contract — but the four BULK tools each
    ended in their own words about their own object ("do NOT claim the album
    is lined up", "do NOT claim a clear-out happened") and matched none of
    its alternatives. So whenever the station gave a REAL reason for turning
    a batch away, reads_as_a_refusal() was False, `state['refused']` never
    armed, and the DJ could tell the caller "that's five in the queue" with
    no nudge and no problem recorded. Every one of these is a refusal WITH a
    station reason, which is the case that was broken — a bare one already
    worked.
    """

    def _tools(self, station, actions=None, **cfg):
        from call.actions import CallActions
        from call.tools import music
        from call.tools.music import build_library_tools

        orig = music.library_search_needs_mcp
        music.library_search_needs_mcp = lambda: False
        try:
            built = build_library_tools(
                {"allow_album_queue": True, "allow_cancel_queue": True,
                 **cfg},
                station, actions or CallActions(9))
        finally:
            music.library_search_needs_mcp = orig
        return {t.info.name: t for t in built}

    WHY = "requests are closed until the top of the hour"

    class _Station:
        """Refuses every write, with words, and answers every read."""

        WHY = "requests are closed until the top of the hour"

        def __init__(self):
            self.rows = [{"id": "id1", "title": "Track 1",
                          "artist": "Eminem", "album": "Rumours"}]

        async def search_library(self, q, offset=0, limit=100):
            return list(self.rows) if offset == 0 else []

        # A station without the catalogue routes (#2464): the album tool
        # finds the record by the search walk, as these refusals were written.
        async def find_albums(self, name):
            return {"unsupported": True}

        async def artist_page(self, name):
            return {"unsupported": True}

        async def queue_track(self, track):
            return {"ok": False, "error": self.WHY}

        async def queue_block(self, kind, track_id="", block_id="",
                              artist="", limit=None, order=""):
            return {"ok": False, "error": self.WHY}

        async def cancel_queued_block(self, block_id):
            return {"ok": False, "reason": "nothing-left", "error": "gone"}

        async def cancel_queued_track(self, tid):
            return {"ok": False, "error": self.WHY}

        async def state(self):
            return {"upcoming": [{"subsonic_id": "id1", "title": "Track 1",
                                  "artist": "Eminem"}]}

        async def playlists(self):
            return [{"id": "pl1", "name": "Sunday chill", "songCount": 1}]

        async def playlist_tracks(self, playlist_id):
            return list(self.rows)

    def _refused(self, tool, station=None, **kwargs):
        names = self._tools(station or self._Station())
        return asyncio.run(names[tool](**kwargs))

    #: (tool, kwargs, whether the station's own words reach the return). The
    #: clear-out's per-track failures are collected as NAMES, not reasons —
    #: it has always said "the station refused them" — so only the refusal
    #: reading is checkable there.
    BULK = (
        ("subwave_queue_album", {"album": "Rumours"}, True),
        ("subwave_queue_mix", {"artist": "Eminem"}, True),
        ("subwave_queue_playlist", {"name": "Sunday chill"}, True),
        ("subwave_clear_from_queue", {"artist": "Eminem"}, False),
    )

    def test_every_bulk_refusal_with_a_reason_reads_as_a_refusal(self):
        import spoken_rules

        for tool, kwargs, verbatim in self.BULK:
            with self.subTest(tool=tool):
                out = self._refused(tool, **kwargs)
                if verbatim:
                    # The station's own words still travel…
                    self.assertIn(self.WHY, out)
                # …and the guard can now see that nothing happened.
                self.assertTrue(
                    spoken_rules.reads_as_a_refusal(out),
                    f"{tool} refused with a reason and read as a SUCCESS: {out!r}")

    def test_the_blocks_own_refusals_read_as_refusals_too(self):
        # The one-press paths, which have their own returns in blocks.py.
        # A JSON-bodied refusal, not the bodiless 404 that means "this
        # station has no such route" — the station only flags `unsupported`
        # for the latter.
        import spoken_rules

        why = self.WHY

        class _Blocks(TestABulkRefusalReadsAsOne._Station):
            async def queue_block(self, kind, track_id="", block_id="",
                                  artist="", limit=None, order=""):
                return {"ok": False, "error": why}

        for tool, kwargs in (
            ("subwave_queue_album", {"album": "Rumours"}),
            ("subwave_queue_mix", {"artist": "Eminem", "count": 3}),
        ):
            with self.subTest(tool=tool):
                out = self._refused(tool, station=_Blocks(), **kwargs)
                self.assertIn(why, out)
                self.assertTrue(spoken_rules.reads_as_a_refusal(out), out)

    def test_a_timed_out_clear_out_still_reads_as_one(self):
        # Not a station refusal — nobody said no — but nothing came out
        # either, so the guard must still arm on the claim that follows.
        import spoken_rules

        self.assertTrue(spoken_rules.reads_as_a_refusal(
            "Nothing came out of the queue: time ran out. Tell the caller "
            "plainly — do NOT claim a clear-out happened."))

    def test_an_ordinary_success_is_not_read_as_a_refusal(self):
        # The guard on the guard: a widened pattern that fires on a receipt
        # would arm the nudge on every landed queue in the call.
        import spoken_rules

        for line in (
            'Queued the album "Rumours" by Fleetwood Mac: 11 track(s), in '
            "the record's own running order. It is NOT playing yet.",
            '"Africa" is in the queue — that exact recording, no stand-in.',
            "Pulled 3 track(s) out of the queue. They will not play.",
        ):
            self.assertFalse(spoken_rules.reads_as_a_refusal(line), line)

class TestASkipNamesTheTrackTheCallerHeard(unittest.TestCase):
    """The skip tool sends the on-air track's id with the skip (SUB/WAVE
    #2023), and when the station answers that the track is no longer on air
    the DJ is told nothing was skipped — not handed a refusal to apologise
    for, and never a "done" for a cut that did not happen. On air this is the
    difference between "that one ended on its own" and the next record, or
    the station ident, being cut mid-way for a request that was already
    moot."""

    class _Station:
        def __init__(self, result):
            self.result = result
            self.asked = []

        async def now_playing(self):
            return {"nowPlaying": {"title": "Dreams", "artist": "Fleetwood Mac",
                                   "subsonic_id": "t2"}}

        async def skip_track(self, expect_id=None):
            self.asked.append(expect_id)
            return dict(self.result)

    class _Guard:
        async def wait_until_clear(self, timeout=None):
            return 0.0

        def mark_on_air(self, *a, **k):
            pass

    def _skip(self, result):
        from call.actions import CallActions
        from call.tools.broadcast import build_on_air_tools

        station = self._Station(result)
        actions = CallActions(9)
        built = build_on_air_tools({"allow_skip_track": True}, station, actions,
                                   self._Guard(), guarded=True)
        tool = next(t for t in built if t.info.name == "subwave_skip_track")
        return asyncio.run(tool()), station, actions

    def test_the_skip_carries_the_on_air_id(self):
        out, station, actions = self._skip({"ok": True})
        self.assertEqual(["t2"], station.asked)
        self.assertIn("Done", out)
        self.assertEqual(1, actions.count)

    def test_a_track_that_already_ended_is_not_reported_skipped(self):
        out, _, actions = self._skip({"ok": False, "reason": "track-changed",
                                      "error": "that track is no longer on air — nothing skipped"})
        self.assertIn("Nothing was skipped", out)
        self.assertIn("ALREADY ended", out)
        self.assertIn("do not say you skipped it", out)
        self.assertNotIn("Done", out)
        # Nothing happened, so nothing is counted; the caller still sees why.
        self.assertEqual(0, actions.count)
        self.assertTrue(any(kind == "refused" for kind, _ in actions._denied))

    def test_a_break_after_the_track_is_not_a_failed_skip(self):
        for reason in ("jingle-on-air", "bed-on-air", "break-on-air"):
            out, _, _ = self._skip({"ok": False, "reason": reason,
                                    "error": f"{reason} — nothing skipped"})
            self.assertIn("Nothing was skipped", out, reason)
            self.assertIn("do not claim a skip", out, reason)

    def test_any_other_refusal_is_still_the_stations_words(self):
        out, _, _ = self._skip({"ok": False, "error": "the station is rate limited"})
        self.assertIn("That didn't skip", out)
        self.assertIn("rate limited", out)


class TestALineWithoutMcpCanReadTheSchedule(unittest.TestCase):
    """Review, 2026-11-15. The local read twins covered now-playing, the
    queue and a request's status — and not the schedule. So the text line
    (which never has MCP) and a call whose MCP handshake failed could not
    answer "what's on tonight", "when is The Overlook on" or "who's after
    this"; the chat conduct even scripted "I don't have the running order in
    front of me". `subwave_schedule` is a twin now, over the same public
    /schedule the briefing's roster comes from."""

    # The station's own shape: days keyed "0".."6" with 0 the Sunday, one
    # show id an hour (read against the operator's station for api/guide.py).
    DAY = ["grave"] * 6 + ["indigo"] * 12 + ["grave"] * 6
    MONDAY = DAY[:20] + ["over", "over"] + DAY[22:]
    SCHEDULE = {
        "timezone": "Europe/London",
        "personas": [{"id": "wade", "name": "Wade"},
                     {"id": "rosie", "name": "Rosie"}],
        "shows": [
            {"id": "grave", "name": "The Graveyard Shift", "personaId": "wade"},
            {"id": "indigo", "name": "The Indigo Mile", "personaId": "rosie"},
            {"id": "over", "name": "The Overlook", "personaId": "wade"},
        ],
        "schedule": dict.fromkeys("023456", DAY) | {"1": MONDAY},
    }

    @staticmethod
    def _sunday_evening():
        from datetime import datetime

        return datetime(2026, 11, 15, 21, 30)      # a Sunday

    def _order(self, **kw):
        from call.tools.reads import running_order

        return running_order(self.SCHEDULE, self._sunday_evening(),
                             "Europe/London", **kw)

    def _build(self, station, creds=True):
        from unittest import mock

        from call.tools import reads

        with mock.patch.object(reads, "library_search_needs_mcp",
                               return_value=not creds):
            return {t.info.name: t
                    for t in reads.build_read_tools({}, station)}

    def test_the_twin_is_built_with_the_other_reads(self):
        class _St:
            pass

        self.assertIn("subwave_schedule", self._build(_St()))
        # Same condition as its siblings: nothing builds uncredentialed.
        self.assertEqual(self._build(_St(), creds=False), {})

    def test_whats_on_tonight_is_today_and_tomorrow_on_the_stations_clock(self):
        out = self._order()
        self.assertIn("it is Sunday, 21:30", out)
        self.assertIn("Europe/London", out)
        self.assertIn("18:00-00:00 The Graveyard Shift (with Wade)", out)
        self.assertIn("06:00-18:00 The Indigo Mile (with Rosie)", out)
        # Tomorrow rides along, so "what's on after midnight" has an answer.
        self.assertIn("Monday: ", out)
        self.assertIn("20:00-22:00 The Overlook (with Wade)", out)
        self.assertNotIn("Tuesday", out)

    def test_whos_after_this_reads_off_the_hour(self):
        from call.tools.reads import running_order
        from datetime import datetime

        out = running_order(self.SCHEDULE, datetime(2026, 11, 15, 9, 5))
        self.assertIn("On the grid now: The Indigo Mile (with Rosie), "
                      "until 18:00.", out)
        self.assertIn("Next on the grid today: The Graveyard Shift "
                      "(with Wade) at 18:00.", out)

    def test_when_is_a_show_on_lists_its_slots_and_no_others(self):
        out = self._order(show="the overlook")
        self.assertIn("Monday 20:00-22:00", out)
        self.assertNotIn("Sunday 2", out)
        self.assertNotIn("Graveyard", out)

    def test_a_show_with_no_slot_gets_no_invented_time(self):
        out = self._order(show="Donovan's Pub")
        self.assertIn("Nothing on the grid answers", out)
        self.assertIn("Do not invent a time", out)
        # The real names ride along, so the next ask is not another guess.
        self.assertIn("The Overlook", out)

    def test_another_day_is_one_line(self):
        out = self._order(day="monday")
        self.assertIn("Monday: ", out)
        self.assertNotIn("Sunday: ", out)
        # Not today, so no "on the grid now".
        self.assertNotIn("On the grid now", out)
        self.assertIn("not a day", self._order(day="smarch"))

    def test_the_grid_is_never_passed_off_as_what_is_on_air(self):
        # A takeover or a steer puts something else on: the read says so
        # every time, because a quoted slot is the one thing a caller checks.
        for out in (self._order(), self._order(show="overlook"),
                    self._order(day="tomorrow")):
            self.assertIn("what is SCHEDULED", out)
            self.assertIn("never this", out)

    def test_no_grid_is_said_plainly_not_filled_in(self):
        from call.tools.reads import running_order

        for raw in ({}, {"shows": self.SCHEDULE["shows"]},
                    {"schedule": {"0": "not a day"}}):
            out = running_order(raw, self._sunday_evening())
            self.assertIn("do not guess a slot", out)
            self.assertNotIn("00:00", out)

    def test_the_tool_reads_the_stations_public_schedule(self):
        sched = self.SCHEDULE

        class _St:
            def __init__(self):
                self.reads = 0

            async def schedule(self):
                self.reads += 1
                return dict(sched)

        st = _St()
        out = asyncio.run(self._build(st)["subwave_schedule"](
            show="indigo mile"))
        self.assertEqual(st.reads, 1)
        self.assertIn("Station time", out)
        self.assertIn("06:00-18:00", out)

    def test_an_unknown_zone_falls_back_to_this_machines_clock(self):
        from call.tools.reads import _station_now

        when, zone = _station_now({"timezone": "Not/AZone"})
        self.assertEqual(zone, "")
        self.assertIsNotNone(when.tzinfo)


class TestTheTextLineHearsHowManyAreListening(unittest.TestCase):
    """Review, 2026-11-15. The MCP now-playing tool and the briefing both
    carry the listener count; the local twin returned the track and nothing
    else, so "is anyone even listening?" had a live answer on the phone and
    none on the text line."""

    def _now(self, payload):
        from unittest import mock

        from call.tools import reads

        class _St:
            async def now_playing(self):
                return dict(payload)

        with mock.patch.object(reads, "library_search_needs_mcp",
                               return_value=False):
            built = reads.build_read_tools({}, _St())
        tool = {t.info.name: t for t in built}["subwave_now_playing"]
        return asyncio.run(tool())

    TRACK = {"title": "Stardust", "artist": "Dinah Washington"}

    def test_the_count_rides_the_read_in_the_shape_the_station_sends(self):
        out = self._now({"nowPlaying": self.TRACK,
                         "listeners": {"current": 4, "peak": 9}})
        self.assertIn("Stardust", out)
        self.assertIn("4 listeners tuned in right now", out)
        out = self._now({"nowPlaying": self.TRACK,
                         "context": {"listeners": {"count": 1}}})
        self.assertIn("1 listener tuned in right now", out)

    def test_an_empty_room_is_said_and_a_missing_count_is_not_invented(self):
        out = self._now({"nowPlaying": self.TRACK, "listeners": 0})
        self.assertIn("Nobody else is tuned in", out)
        out = self._now({"nowPlaying": self.TRACK})
        self.assertNotIn("tuned in", out)
        self.assertNotIn("listener", out)


class TestATimedOutPreflightIsNotAMiss(unittest.TestCase):
    """Review, 2026-11-15. The request pre-flight searched the caller's
    phrase and, on a MISS, searched it again with the "by" stripped.
    `search_library` answers None when the read itself failed — and `not
    None` is truthy, so a timeout was treated as a miss and bought a second
    search: two library timeouts of silence before the request was even
    posted. No answer is no verdict."""

    ASK = "Let It Be by The Beatles"

    def _request(self, answers):
        from unittest import mock

        from call.actions import CallActions
        from call.tools import music

        class _Station:
            def __init__(self):
                self.searched, self.submitted = [], []

            async def search_library(self, q, *a, **k):
                self.searched.append(q)
                return answers.pop(0)

            async def submit_request(self, text, requester):
                self.submitted.append(text)
                return {}

        station = _Station()
        with mock.patch.object(music, "library_search_needs_mcp",
                               lambda: False):
            tools = music.build_library_tools(
                {"allow_requests": True, "allow_library_search": True},
                station, CallActions(9))
        tool = next(t for t in tools if t.info.name == "subwave_request_song")
        asyncio.run(tool(request=self.ASK))
        return station

    def test_a_search_that_never_answered_is_not_run_twice(self):
        station = self._request([None])
        self.assertEqual(station.searched, [self.ASK])
        # And their words go to the station exactly as given.
        self.assertEqual(station.submitted, [self.ASK])

    def test_a_real_miss_still_tries_the_cleaned_phrase(self):
        station = self._request([[], [{"title": "Let It Be"}]])
        self.assertEqual(station.searched,
                         [self.ASK, "Let It Be The Beatles"])
        self.assertEqual(station.submitted, ["Let It Be The Beatles"])

    def test_a_hit_needs_no_second_look(self):
        station = self._request([[{"title": "Let It Be"}]])
        self.assertEqual(station.searched, [self.ASK])
        self.assertEqual(station.submitted, [self.ASK])


class TestAnUnconfirmedBeatDoesNotStartAClock(unittest.TestCase):
    """Review, 2026-11-15. The announcement and the segment both hold the
    floor until the station's log shows a slow-to-confirm delivery; the
    programme beat (`subwave_dj_segment`) started the sized countdown
    regardless, so on a slow station the hold expired before the beat aired
    and the DJ talked over its own station ID — the Ash overlap, on the one
    tool that had missed the fix."""

    def _beat(self, result):
        from call.actions import CallActions
        from call.tools.broadcast import build_on_air_tools

        class _Station:
            async def dj_segment(self, kind):
                return dict(result)

        guard = TestAnUnconfirmedDeliveryDoesNotStartAClock._Guard()
        built = build_on_air_tools(
            {"allow_dj_segment": True}, _Station(), CallActions(5), guard,
            guarded=True)
        tools = {t.info.name: t for t in built}
        out = asyncio.run(tools["subwave_dj_segment"](type="station-id"))
        return guard, out

    def test_a_confirmed_beat_gets_the_sized_hold(self):
        guard, out = self._beat({"ok": True, "spoken": "This is Indigo FM."})
        self.assertEqual(guard.on_air_calls, ["This is Indigo FM."])
        self.assertEqual(guard.pending_calls, [])
        self.assertIn("seconds", out)

    def test_a_slow_confirmation_gets_the_pending_hold_and_no_number(self):
        guard, out = self._beat({"ok": True, "unconfirmed": True})
        self.assertEqual(guard.on_air_calls, [])
        self.assertEqual(guard.pending_calls, [""])
        self.assertNotIn("seconds", out)
        self.assertIn("slow to confirm", out)

    def test_all_three_air_tools_share_the_one_rule(self):
        # The defect was a third copy without the branch. One helper now:
        # nothing in the builder marks the air on its own.
        import inspect

        from call.tools import broadcast

        src = inspect.getsource(broadcast.build_on_air_tools)
        self.assertEqual(src.count("guard.mark_on_air("), 1)
        self.assertEqual(src.count("guard.mark_pending_air("), 1)
        self.assertEqual(src.count("hold_the_floor(result, secs"), 3)


class TestAnOnAirActionGoesOutOnce(unittest.TestCase):
    """The 2026-12-04 drill against the deployed 1.0.7: asked for one
    shoutout, the DJ handed the same line to the booth three times in one
    turn and pinned the same show three times. The queue had a duplicate
    guard and a held slot (E3); the tools that put something ON AIR had
    neither, so every member of a parallel group passed the limit check."""

    def _tools(self, limit=5, ok=True):
        from call.actions import CallActions
        from call.tools import build_on_air_tools

        class _Guard:
            def mark_on_air(self, secs=25.0, spoken=""):
                pass

            def mark_pending_air(self, spoken=""):
                pass

            async def wait_until_clear(self, timeout=None):
                return 0.0

        class _Station:
            def __init__(self):
                self.said = []

            async def dj_say(self, message, mode="styled", kind=None):
                self.said.append(message)
                await asyncio.sleep(0)       # let a parallel sibling run
                return ({"ok": True, "spoken": message} if ok
                        else {"ok": False, "error": "the booth is busy"})

        station, actions = _Station(), CallActions(limit)
        built = build_on_air_tools({"allow_announcements": True},
                                   station, actions, _Guard())
        return {t.info.name: t for t in built}["subwave_dj_announce"], station, actions

    def test_three_identical_lines_in_one_group_air_once(self):
        announce, station, actions = self._tools()

        async def group():
            return await asyncio.gather(*(announce(message="Shoutout to Ana")
                                          for _ in range(3)))

        outs = asyncio.run(group())
        self.assertEqual(["Shoutout to Ana"], station.said)
        self.assertEqual(1, actions.count)
        self.assertEqual(2, sum("ALREADY with the booth" in o for o in outs))

    def test_a_different_line_still_goes_out(self):
        announce, station, _ = self._tools()
        asyncio.run(announce(message="Shoutout to Ana"))
        asyncio.run(announce(message="And one for Ben"))
        self.assertEqual(2, len(station.said))

    def test_the_limit_holds_across_a_parallel_group(self):
        announce, station, actions = self._tools(limit=1)

        async def group():
            return await asyncio.gather(announce(message="one"),
                                        announce(message="two"))

        asyncio.run(group())
        self.assertEqual(1, len(station.said))
        self.assertEqual(1, actions.count)

    def test_a_refused_line_can_be_tried_again(self):
        announce, station, actions = self._tools(ok=False)
        asyncio.run(announce(message="Shoutout to Ana"))
        asyncio.run(announce(message="Shoutout to Ana"))
        self.assertEqual(2, len(station.said))
        self.assertEqual(0, actions.count)

    # The review of 1.0.8 (2026-12-05) found four ways the guard above could
    # tell the DJ "it's done" with nothing on air, or refuse a real ask.

    def test_a_duplicate_waits_for_a_refused_first_copy_and_is_not_done(self):
        # The sibling used to be told "ALREADY with the booth" before the
        # station had answered the first copy, which it then refused.
        announce, station, actions = self._tools(ok=False)

        async def group():
            return await asyncio.gather(*(announce(message="Shoutout to Ana")
                                          for _ in range(2)))

        outs = asyncio.run(group())
        self.assertEqual(1, len(station.said), "still sent only once")
        self.assertEqual(0, actions.count)
        for out in outs:
            self.assertNotIn("ALREADY", out)
        self.assertEqual(1, sum("did NOT go out" in o for o in outs))

    def test_a_siblings_success_does_not_make_a_refusal_count_as_sent(self):
        # Landing was read off the shared count, so a queue that landed while
        # a refused announcement was in flight kept its key, and every retry
        # was answered as already with the booth.
        announce, station, actions = self._tools(ok=False)

        async def sibling():
            await asyncio.sleep(0)
            actions.note("queue", "something else")

        async def group():
            await asyncio.gather(announce(message="Shoutout to Ana"), sibling())

        asyncio.run(group())
        out = asyncio.run(announce(message="Shoutout to Ana"))
        self.assertNotIn("ALREADY", out)
        self.assertEqual(2, len(station.said), "the retry was really sent")

    def test_a_repeat_at_the_limit_is_already_done_not_a_limit_card(self):
        announce, station, actions = self._tools(limit=1)
        cards = []
        actions.on_note = cards.append

        async def group():
            return await asyncio.gather(*(announce(message="Shoutout to Ana")
                                          for _ in range(3)))

        outs = asyncio.run(group())
        self.assertEqual(["Shoutout to Ana"], station.said)
        self.assertEqual(2, sum("ALREADY with the booth" in o for o in outs))
        self.assertFalse([c for c in cards if c.get("kind") == "limit"],
                         "a repeat is not the caller hitting the cap")

    def test_a_segment_by_the_same_name_runs_again_later(self):
        # A segment is keyed by its NAME alone, so holding it for the whole
        # call refused a second dedication for someone else as already gone.
        # A repeat inside the window is still one copy.
        from call.actions import CallActions
        from call.tools import build_on_air_tools
        from call.tools.broadcast import ONE_COPY_NAMED_SECS

        class _Station:
            def __init__(self):
                self.ran = []

            async def run_skill(self, name):
                self.ran.append(name)
                return {"ok": True, "spoken": "for your mum"}

        class _Guard:
            def mark_on_air(self, secs=25.0, spoken=""):
                pass

            def mark_pending_air(self, spoken=""):
                pass

        station, actions = _Station(), CallActions(5)
        built = build_on_air_tools({"allow_skills": True}, station, actions,
                                   _Guard(), guarded=False,
                                   skills=["dedication"])
        run = {t.info.name: t for t in built}["subwave_run_skill"]
        asyncio.run(run(name="dedication"))
        self.assertIn("ALREADY", asyncio.run(run(name="dedication")))
        self.assertEqual(1, len(station.ran))
        # Age the landed key past the window, as a few minutes of call would.
        for key in actions.sent_once:
            actions.sent_once[key] -= ONE_COPY_NAMED_SECS + 1
        self.assertNotIn("ALREADY", asyncio.run(run(name="dedication")))
        self.assertEqual(2, len(station.ran))
