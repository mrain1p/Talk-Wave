"""Voicemail: the answering machine's promises, held to.

The design constraints that shape every test here: a missing clip must never
mean a silent pickup, and a message the station refuses must land in the
operator's list rather than vanishing. The classic machine records nothing as
audio; the soundbite flow (review.py, master.py) deliberately reverses that —
it HOLDS a caller's clip so it can be aired — and the tests below hold it to
the terms of that reversal: briefly, deletably, and never as an orphan.
"""

from __future__ import annotations

import asyncio
import math
import struct
import tempfile
import unittest
from pathlib import Path


class _VmDirs(unittest.TestCase):
    """Point the voicemail stores at a temp dir, the _TempStores way."""

    def setUp(self):
        from voicemail import deliver, greetings

        self.greetings = greetings
        self.deliver = deliver
        self.tmp = Path(tempfile.mkdtemp())
        self._old_dir = greetings.VOICEMAIL_DIR
        self._old_msgs = deliver.MESSAGES_PATH
        greetings.VOICEMAIL_DIR = self.tmp
        deliver.MESSAGES_PATH = self.tmp / "messages.json"

    def tearDown(self):
        self.greetings.VOICEMAIL_DIR = self._old_dir
        self.deliver.MESSAGES_PATH = self._old_msgs


class TestGreetingClipsFollowWhatTheyWereRenderedFrom(_VmDirs):
    """The cache key is the operator's own design: re-render only when the
    inputs changed — the text, the voice, the backend — never per message."""

    def test_the_key_moves_with_every_input_and_nothing_else(self):
        g = self.greetings
        base = g.render_key("hello", "-Cliff1", "local", "a.json")
        self.assertEqual(base, g.render_key("hello", "-Cliff1", "local", "a.json"))
        for changed in (
            g.render_key("hullo", "-Cliff1", "local", "a.json"),
            g.render_key("hello", "Lily", "local", "a.json"),
            g.render_key("hello", "-Cliff1", "cloud", "a.json"),
            g.render_key("hello", "-Cliff1", "local", "b.json"),
        ):
            self.assertNotEqual(base, changed)

    def test_staging_a_greeting_keeps_the_voicemail_dir_private(self):
        # The ledger's follow-up (2026-08-29): write_clip set the SHARED
        # voicemail dir to 0755, silently undoing deliver.py's 0700 on
        # every staging — so the messages store's privacy hardening was
        # only as durable as the time to the next greeting render. The dir
        # must come out of a staging owner-only; the clip file itself stays
        # world-readable because a greeting is public by nature.
        import os
        import stat

        if os.name != "posix":
            self.skipTest("POSIX mode bits are not enforced on this OS")
        g = self.greetings
        g.write_clip("p1", g.render_key("hi", "v", "local", ""),
                     "hi", "v", b"\x00\x00" * 240, 24000)
        mode = stat.S_IMODE(os.stat(g.VOICEMAIL_DIR).st_mode)
        self.assertEqual(mode & 0o077, 0,
                         f"voicemail dir is group/other-accessible after a "
                         f"staging: {oct(mode)}")

    def test_a_written_clip_is_current_until_its_inputs_change(self):
        g = self.greetings
        key = g.render_key("hello", "v", "local", "")
        self.assertTrue(g.needs_render("p1", key))
        g.write_clip("p1", key, "hello", "v", b"\x00\x00" * 240, 24000)
        self.assertFalse(g.needs_render("p1", key))
        self.assertTrue(g.needs_render("p1", g.render_key("new", "v", "local", "")))

    def test_a_blank_greeting_is_the_derived_sentence_not_silence(self):
        g = self.greetings
        text = g.greeting_text({}, "Yosemite FM", "Danny Boy")
        self.assertIn("Yosemite FM", text)
        self.assertIn("Danny Boy", text)
        self.assertIn("beep", text)
        self.assertEqual("my words",
                         g.greeting_text({"voicemail_greeting": "my words"},
                                         "x", "y"))

    def test_a_missing_clip_falls_back_to_any_staged_voice(self):
        # A wrong voice beats silence — and the ack clips must not be
        # mistaken for greetings by the fallback.
        g = self.greetings
        self.assertIsNone(g.staged_clip("p9"))
        g.write_clip("p1", "k", "hello", "v", b"\x00\x00" * 240, 24000)
        (self.tmp / "p1-ack.wav").write_bytes(b"RIFF")
        fallback = g.staged_clip("p9")
        self.assertIsNotNone(fallback)
        self.assertFalse(fallback.name.endswith("-ack.wav"))

    def test_a_roster_change_drops_the_old_voice(self):
        g = self.greetings
        g.write_clip("gone", "k", "hello", "v", b"\x00\x00" * 240, 24000)
        g.write_clip("stays", "k", "hello", "v", b"\x00\x00" * 240, 24000)
        (self.tmp / "stays-ack.wav").write_bytes(b"RIFF")
        g.drop_stale(["stays"])
        self.assertFalse(g.clip_path("gone").is_file(),
                         "a stranger's old voice must not answer the phone")
        self.assertTrue(g.clip_path("stays").is_file())
        self.assertTrue((self.tmp / "stays-ack.wav").is_file(),
                        "the ack clip belongs to a persona that still exists")

    def test_the_clip_is_a_wav_that_carries_its_own_rate(self):
        from voicemail.capture import read_wav

        g = self.greetings
        g.write_clip("p1", "k", "hello", "v", b"\x01\x02" * 480, 22050)
        pcm, rate = read_wav(g.clip_path("p1"))
        self.assertEqual(22050, rate)
        self.assertEqual(b"\x01\x02" * 480, pcm)


class _FakeStation:
    def __init__(self, fail=False):
        self.fail = fail
        self.said = []
        self.requests = []

    async def submit_request(self, text, name=""):
        # A refusal RETURNS, it does not raise — station.submit_request answers
        # {'error': ...} and that is the whole signal (the contract lives in
        # test_tools_surface.py). This fake used to raise, which is why the
        # delivery path's exception-only handling looked correct: a refused
        # voicemail request was filed as delivered.
        if self.fail:
            return {"error": "station said no"}
        self.requests.append(text)
        return {"message": "queued third"}

    async def dj_say(self, text, mode="styled", kind="callin"):
        if self.fail:
            raise RuntimeError("station said no")
        self.said.append((text, kind))
        return {"ok": True}


class TestAMessageIsNeverLost(_VmDirs):
    """Whatever the delivery mode and whatever the station does, the message
    lands in the operator's list — held is the floor, not a branch."""

    def _deliver(self, cfg, station, text="play some Bowie"):
        return asyncio.run(self.deliver.deliver(station, cfg, text, "Danny"))

    def test_hold_is_the_default_and_keeps_the_text(self):
        receipt = self._deliver({}, _FakeStation())
        self.assertIn("held", receipt)
        msgs = self.deliver.held_messages()
        self.assertEqual(1, len(msgs))
        self.assertEqual("play some Bowie", msgs[0]["text"])

    def test_a_request_rides_the_station_and_still_lands_in_the_list(self):
        station = _FakeStation()
        receipt = self._deliver({"voicemail_destination": "request"}, station)
        self.assertIn("request", receipt)
        self.assertEqual(["play some Bowie"], station.requests)
        self.assertEqual("request", self.deliver.held_messages()[0]["delivered"])

    def test_a_refused_request_is_held_not_lost(self):
        receipt = self._deliver({"voicemail_destination": "request"},
                                _FakeStation(fail=True))
        self.assertIn("held", receipt)
        msgs = self.deliver.held_messages()
        self.assertEqual("hold", msgs[0]["delivered"])
        self.assertIn("failed", msgs[0]["note"])
        # The station's own words, not just "failed": the operator is the one
        # who has to act on this, and "the station refused" without saying
        # what it said is a note nobody can do anything with.
        self.assertIn("station said no", msgs[0]["note"])

    def test_a_refusal_the_station_returned_is_still_a_refusal(self):
        # The delivery path only ever handled an EXCEPTION, and
        # submit_request refuses by returning {'error': ...} — so a refused
        # request was filed delivered='request', the day-log said queued and
        # the caller's card said sent. Three surfaces agreeing on a track
        # that was never queued.
        self._deliver({"voicemail_destination": "request"},
                      _FakeStation(fail=True))
        msg = self.deliver.held_messages()[0]
        self.assertNotEqual("request", msg["delivered"],
                            "a refusal was recorded as a delivery")

    def test_an_ok_false_answer_is_a_refusal_too(self):
        # The other shape the station's refusals come in.
        class _Refuses(_FakeStation):
            async def submit_request(self, text, name=""):
                return {"ok": False}

        receipt = self._deliver({"voicemail_destination": "request"},
                                _Refuses())
        self.assertIn("held", receipt)
        self.assertEqual("hold", self.deliver.held_messages()[0]["delivered"])

    def test_the_message_store_is_owner_only(self):
        # Security sitting, 2026-08-28: a voicemail is a stranger's spoken
        # message, the same private content call/record.py keeps at
        # 0700/0600 — but this store shipped 0755/0644, world-readable on
        # the shared volume. Now it mirrors the record store. (Skipped
        # where the OS does not carry POSIX mode bits.)
        import os
        import stat

        if os.name != "posix":
            self.skipTest("POSIX mode bits are not enforced on this OS")
        self._deliver({}, _FakeStation())
        path = self.deliver.MESSAGES_PATH
        mode = stat.S_IMODE(os.stat(path).st_mode)
        self.assertEqual(mode & 0o077, 0,
                         f"messages.json is group/other-readable: {oct(mode)}")

    def test_air_goes_out_with_its_own_kind(self):
        station = _FakeStation()
        self._deliver({"voicemail_destination": "air"}, station)
        self.assertEqual(1, len(station.said))
        self.assertEqual("voicemail", station.said[0][1])

    def test_a_native_script_message_is_not_receipted_as_read_out(self):
        # The booth's TTS boundary drops Han/Kana/Hangul before speaking
        # (upstream #1455, mirrored in station.booth_spoken_text) — a Korean
        # message "airs" as its English framing only, and both the receipt
        # and the operator's held copy must say so rather than claim the
        # words went out.
        station = _FakeStation()
        receipt = self._deliver({"voicemail_destination": "air"}, station,
                                text="사랑해요 for the night crew")
        self.assertIn("Latin remainder", receipt)
        self.assertIn("native-script",
                      self.deliver.held_messages()[0]["note"])
        # And a plain Latin message keeps the plain receipt.
        receipt = self._deliver({"voicemail_destination": "air"}, station)
        self.assertNotIn("Latin remainder", receipt)

    def test_the_list_cannot_grow_without_bound(self):
        for i in range(self.deliver.MAX_MESSAGES + 25):
            self.deliver.hold(f"m{i}", "dj")
        msgs = self.deliver.held_messages()
        self.assertEqual(self.deliver.MAX_MESSAGES, len(msgs))
        self.assertEqual(f"m{self.deliver.MAX_MESSAGES + 24}", msgs[-1]["text"])


class TestAnAnonymousMessageGetsNoMoreThanAnAnonymousCaller(_VmDirs):
    """_triage's own docstring is the claim: "an action the tiers would not
    grant an open caller is not available to an anonymous message either."
    It was not true. deliver() was handed the raw store while air.py and
    preview.py both resolved, and the reads tested `!= "off"` — so the
    shipped defaults (allow_announcements and allow_skills are "guest")
    passed for a stranger, who is refused the same actions on the phone.
    """

    def _cfg_seen_by_triage(self, tier):
        seen = {}

        async def fake_triage(station, cfg, text):
            seen.update(cfg)
            return "hold", ""

        real = self.deliver._triage
        self.deliver._triage = fake_triage
        try:
            asyncio.run(self.deliver.deliver(
                _FakeStation(),
                {"voicemail_destination": "triage",
                 "allow_announcements": "guest", "allow_skills": "guest"},
                "play some Bowie", "Danny", tier=tier))
        finally:
            self.deliver._triage = real
        return seen

    def test_a_stranger_does_not_inherit_a_guest_permission(self):
        seen = self._cfg_seen_by_triage("open")
        self.assertIs(seen["allow_announcements"], False)
        self.assertIs(seen["allow_skills"], False)

    def test_a_guest_who_typed_the_code_still_gets_theirs(self):
        seen = self._cfg_seen_by_triage("guest")
        self.assertIs(seen["allow_announcements"], True)
        self.assertIs(seen["allow_skills"], True)

    def test_the_reads_are_plain_truth_tests_not_string_compares(self):
        # Pinned at the source because the failure is silent both ways: a raw
        # tier name is truthy so `!= "off"` reads "guest" as ON, and against
        # a RESOLVED cfg `str(False or "open")` is "open", which reads as ON
        # too. Only a plain truth test is right in both worlds.
        import inspect

        src = inspect.getsource(self.deliver._triage)
        self.assertNotIn('or "off"', src)
        self.assertIn("cfg.get(\"allow_announcements\")", src)

    def test_the_room_name_is_where_a_voicemail_tier_travels(self):
        import settings as settings_store

        self.assertEqual(settings_store.tier_from_vm_room("vm-o-0123456789ab"), "open")
        self.assertEqual(settings_store.tier_from_vm_room("vm-g-0123456789ab"), "guest")
        self.assertEqual(settings_store.tier_from_vm_room("vm-a-0123456789ab"), "admin")
        # Fails closed on anything else, including a LIVE call's room: the
        # two families are minted apart and only this one is a voicemail.
        for room in ("", None, "vm-x-0123456789ab", "callin-a-0123456789ab",
                     "something-else"):
            with self.subTest(room=room):
                self.assertEqual(settings_store.tier_from_vm_room(room), "open")


class TestAVoicemailRequestIsVisibleWhenTheCallerRingsBack(_VmDirs):
    """The day-log is the cross-call ledger: what the station did, and for
    whom, beyond the call it happened on. A live caller's request writes one;
    a voicemail request wrote nothing, so the DJ would tell the same caller on
    ringing back that nothing was queued — the per-call evasion call/daylog.py
    was built to kill (Casino night, 2026-08-26).
    """

    def setUp(self):
        super().setUp()
        import os

        self._old_daylog = os.environ.get("DAYLOG_PATH")
        os.environ["DAYLOG_PATH"] = str(self.tmp / "day-log.json")

    def tearDown(self):
        import os

        if self._old_daylog is None:
            os.environ.pop("DAYLOG_PATH", None)
        else:
            os.environ["DAYLOG_PATH"] = self._old_daylog
        super().tearDown()

    def test_a_delivered_request_lands_in_the_ledger_with_its_tier(self):
        from call import daylog

        station = _FakeStation()
        asyncio.run(self.deliver.deliver(
            station, {"voicemail_destination": "request"},
            "play some Bowie", "Danny", tier="guest"))
        entries = daylog.recent()
        self.assertEqual(1, len(entries), "a queued voicemail request left no "
                                          "trace for the caller who rings back")
        self.assertEqual("request", entries[0]["kind"])
        self.assertEqual("guest", entries[0]["tier"])
        # A neutral label since the 2026-11-15 review — this used to assert
        # the caller's own words ("Bowie") were stored, which is the breach
        # TestAVoicemailRequestLeavesNoCallerWordsInTheDayLog now pins shut.
        self.assertEqual("a voicemail song request", entries[0]["what"])

    def test_a_refused_request_writes_nothing(self):
        from call import daylog

        asyncio.run(self.deliver.deliver(
            _FakeStation(fail=True), {"voicemail_destination": "request"},
            "play some Bowie", "Danny", tier="guest"))
        self.assertEqual([], daylog.recent(),
                         "the ledger records what the station DID, never what "
                         "was attempted — a refusal is not a queued track")


class TestTheMachineAnswersThroughTheRightRefusals(unittest.TestCase):
    """Voicemail exists FOR the refusals a live call meets: lines-busy must
    not close it, while the kill switch, the caller cooldown and the daily
    ceilings still do. Paused used to answer through too, until the operator
    drew the hierarchy: the kill switch is the LINE, and both transmission
    modes hang off it — a paused line that still took messages made the
    dashboard's one big switch a lie. The match is on the caller-facing
    wording, so this pins both sides."""

    def test_the_line_state_refusals_are_the_ones_matched(self):
        from api import tokens

        self.assertTrue(tokens._refusal_is_line_state(
            "The booth line is tied up with another caller. Give it a minute and try again."))
        for still_refused in (
            "The booth isn't taking calls at the moment — the line's closed for now.",
            "You've only just hung up — give it 30s before ringing back.",
            "The switchboard has been lit up this hour. Try the booth again a little later.",
        ):
            self.assertFalse(tokens._refusal_is_line_state(still_refused))

    def test_the_wording_this_matches_is_the_wording_check_usage_uses(self):
        # The match is textual, so the strings live in two places; this is
        # the test that fails if either side is reworded alone.
        import inspect

        from api import tokens

        source = inspect.getsource(tokens._check_usage)
        self.assertIn("tied up", source)


class TestTheBeepIsRealAudio(unittest.TestCase):
    def test_shape_and_length(self):
        from voicemail.capture import beep_pcm

        pcm = beep_pcm(24000)
        self.assertEqual(int(24000 * 0.4) * 2, len(pcm))
        self.assertTrue(any(b for b in pcm), "a beep of zeros is silence")


class TestAVoicemailIsACallEntryToo(_VmDirs):
    """The operator's shape: messages appear in Recent calls alongside live
    calls, labelled as the machine's, transcript only — while the Voicemail
    section's list stays the working queue."""

    def test_the_entry_is_written_and_labelled(self):
        import json
        import os

        from call import record as call_record
        from voicemail.capture import write_call_entry

        import time

        # A live clock, not a fixed one: write() prunes to the newest N, and
        # a record stamped in the past is the first thing pruned when the
        # shared CALLS_PATH already holds a suite's worth of newer ones.
        write_call_entry("vm-g-abc123def456", {"id": "p1", "name": "Danny"},
                         {"record_calls": True, "record_keep": 0},
                         "play some Bowie", "held for the operator",
                         time.time())
        # Matched by the room's hex suffix, the same way /call-feedback finds
        # a record — CALLS_PATH is shared across the whole suite run, and
        # "the newest file" is whichever unrelated test wrote last.
        files = [f for f in call_record.CALLS_DIR.glob("*.json")
                 if "abc123def456" in f.name]
        self.assertTrue(files, "no call entry written")
        data = json.loads(files[-1].read_text(encoding="utf-8"))
        self.assertEqual("voicemail", data.get("kind"))
        self.assertEqual("guest", data["config"]["callerTier"])
        self.assertEqual("caller", data["turns"][-1]["who"])
        self.assertIn("Bowie", data["turns"][-1]["text"])
        self.assertEqual("voicemail_delivery", data["tools"][0]["name"])
        for f in files:
            os.unlink(f)

    def test_recording_off_means_no_entry(self):
        from call import record as call_record
        from voicemail.capture import write_call_entry

        before = len(list(call_record.CALLS_DIR.glob("*.json")))
        write_call_entry("vm-o-abc123def456", {}, {"record_calls": False},
                         "hello", "held", 1754500000.0)
        self.assertEqual(before,
                         len(list(call_record.CALLS_DIR.glob("*.json"))))

    def test_the_viewer_labels_it(self):
        from tests.support import REPO

        viewers = (REPO / "web-widget" / "panel-viewers.js").read_text(encoding="utf-8")
        self.assertIn("voicemail", viewers)


class TestEachPersonaCanHaveItsOwnLine(_VmDirs):
    """The operator edits one persona's greeting in place; the cache key
    carries the text, so only that clip re-renders."""

    def test_override_wins_and_clears(self):
        g = self.greetings
        base = g.greeting_text_for("p1", {}, "Yosemite FM", "Danny")
        self.assertIn("Danny", base)
        g.set_override("p1", "Danny here — say your piece.")
        self.assertEqual("Danny here — say your piece.",
                         g.greeting_text_for("p1", {}, "Yosemite FM", "Danny"))
        # Another persona is untouched.
        self.assertIn("Rosie", g.greeting_text_for("p2", {}, "x", "Rosie"))
        g.set_override("p1", "")
        self.assertEqual(base, g.greeting_text_for("p1", {}, "Yosemite FM", "Danny"))


class TestTheMachineHasATierDoor(unittest.TestCase):
    """allow_voicemail is a caller tier like every other permission: 'off'
    admits nobody, and the ladder is the caller ladder."""

    def test_the_gate_reads_the_setting_and_fails_closed(self):
        import inspect

        from api import tokens

        source = inspect.getsource(tokens.handle_token)
        self.assertIn("allow_voicemail", source)
        # The ladder moved to settings.tier_reaches (0.10.20); fail-closed
        # is TestTheLadderLivesInOnePlace's claim now.
        self.assertIn("tier_reaches", source)

    def test_the_defaults_leave_upgrades_unchanged(self):
        import settings as settings_store

        self.assertEqual("open", settings_store.FIELDS["allow_voicemail"][1])
        self.assertEqual(24, settings_store.FIELDS["guest_session_hours"][1])
        self.assertFalse(settings_store.FIELDS["show_voicemail_button"][1])
        self.assertFalse(settings_store.FIELDS["embed_voicemail_button"][1])


class TestTheStationAnswersWhenNobodyIsOnAir(_VmDirs):
    """A named DJ who is not actually there is a small lie the caller can
    hear. With no persona, the machine speaks as the station itself, and the
    greeting templates take {station}, {dj} and {show} without a typo ever
    crashing a pickup into the beep."""

    def test_no_dj_means_the_station_greeting(self):
        text = self.greetings.greeting_text({}, "Yosemite FM", "")
        self.assertIn("Yosemite FM", text)
        self.assertNotIn("on the air", text)

    def test_placeholders_fill_and_unknowns_vanish(self):
        cfg = {"voicemail_greeting":
               "You are through to {show} on {station}. {dj} cannot pick up. {typo}"}
        text = self.greetings.greeting_text(cfg, "Yosemite FM", "Danny",
                                            "The Night Shift")
        self.assertIn("The Night Shift", text)
        self.assertIn("Danny", text)
        self.assertNotIn("{", text)
        self.assertNotIn("  ", text)

    def test_the_station_clip_beats_a_strangers_voice(self):
        g = self.greetings
        g.write_clip("other", "k", "hi", "v", b"\x00\x00" * 240, 24000)
        g.write_clip(g.STATION_ID, "k", "hi", "v", b"\x00\x00" * 240, 24000)
        self.assertEqual(g.clip_path(g.STATION_ID),
                         g.staged_clip("nobody-home"))


class TestTheLineHasModes(unittest.TestCase):
    """Take live calls and the voicemail switch together are the line's mode:
    phone, phone with a machine, voicemail-only, or closed. The half that can
    rot silently is the refusal — a hand-built client asking for a live call
    on a voicemail-only line must get the same answer the widget shows."""

    def test_a_voicemail_only_line_refuses_a_live_mint(self):
        import inspect

        from api import tokens

        source = inspect.getsource(tokens.handle_token)
        gate = source[source.index("live_calls_enabled") - 400:]
        self.assertIn('voicemail_policy', gate.split("live_calls_enabled")[0],
                      "the gate must read the RESOLVED policy — the master "
                      "switch and the when-select through one resolver, or "
                      "the two call sites drift")
        self.assertIn("taking messages tonight", gate)

    def test_the_defaults_leave_upgrades_unchanged(self):
        import settings as settings_store

        self.assertTrue(settings_store.FIELDS["live_calls_enabled"][1])
        # Fresh since 0.10.80 (the operator's fresh-install review): written
        # in persona at pickup, staged clip as the instant fallback — safe to
        # default because the fallback ladder means a slow backend still
        # answers promptly (TestAFreshGreetingIsBudgeted holds that line).
        self.assertEqual("fresh",
                         settings_store.FIELDS["voicemail_greeting_mode"][1])

    def test_the_card_is_told_which_line_it_is(self):
        from api.live import look_payload

        self.assertFalse(
            look_payload({"live_calls_enabled": False}, "X")["liveCalls"])
        self.assertTrue(look_payload({}, "X")["liveCalls"])


class TestAFreshGreetingIsBudgeted(unittest.TestCase):
    """'Fresh each call' is a model line plus a TTS render at pickup — the
    exact cost staging exists to avoid — so the caller of it owns a hard
    clock, and anything short of success falls back to the staged clip."""

    def test_the_fresh_branch_has_a_clock(self):
        import inspect

        from voicemail import capture

        source = inspect.getsource(capture.answer)
        branch = source[source.index("voicemail_greeting_mode"):]
        self.assertIn("asyncio.wait_for", branch)
        self.assertIn("_fresh_greeting", branch)
        # The fallback order survives: a missed budget still reaches the
        # staged clip, never straight to the beep.
        self.assertIn("staged_clip", branch)
        self.assertLess(branch.index("asyncio.wait_for"),
                        branch.index("staged_clip"))

    def test_a_strange_model_answer_falls_back_to_the_template(self):
        import inspect

        from voicemail import capture

        source = inspect.getsource(capture._fresh_greeting)
        self.assertIn("greeting_text_for", source,
                      "the template must be the floor under the model line")
        self.assertIn("8 <= len(line)", source)


class TestTheCeilingActuallyHangsUp(unittest.TestCase):
    """The message loop always stopped at the ceiling, but ctx.shutdown()
    alone ends the JOB, not the room — the caller stayed connected to an
    agent-less room with the timer counting past 30 seconds, which the
    operator read (correctly) as the limit not being honored."""

    def test_the_vm_leg_deletes_the_room(self):
        import inspect

        from voicemail import capture

        source = inspect.getsource(capture.answer)
        self.assertIn("delete_room", source)
        self.assertLess(source.index("delete_room"),
                        source.index('ctx.shutdown(reason="voicemail'))

    def test_the_card_counts_against_the_machines_clock(self):
        from tests.support import AGENT_WORKER, REPO

        js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        timer = js[js.index("function startTimer"):][:500]
        self.assertIn("voicemailMaxSeconds", timer)
        self.assertIn("vmCall", timer)
        live_py = (AGENT_WORKER / "api" / "live.py").read_text(encoding="utf-8")
        self.assertIn("voicemailMaxSeconds", live_py)


class TestTheBeepCanBeTheOperators(unittest.TestCase):
    """sound_vm_beep is the one server-played sound: uploads only, and
    anything unplayable falls back to the tone — never to silence, because
    the line is open and a caller is waiting to be told to speak."""

    def test_upload_only_and_missing_fails_soft(self):
        from voicemail import capture

        self.assertIsNone(capture.custom_beep({}, 24000))
        self.assertIsNone(capture.custom_beep(
            {"sound_vm_beep": "https://x/beep.wav"}, 24000))
        self.assertIsNone(capture.custom_beep(
            {"sound_vm_beep": "upload:not-there.wav"}, 24000))

    def test_an_ordinary_wav_is_converted_not_rejected(self):
        # The first beep uploaded in the wild was 44.1kHz — and rejecting it
        # for its rate produced the worst kind of failure: the tone played,
        # nothing said why, and the setting looked ignored. Stereo, 8-bit
        # and off-rate files all convert; only what wave can't read at all
        # falls back to the tone.
        import struct as _struct
        import tempfile
        import wave as _wave

        from api import sounds as api_sounds
        from voicemail import capture

        tmp = Path(tempfile.mkdtemp())
        old = api_sounds.SOUNDS_DIR
        api_sounds.SOUNDS_DIR = tmp
        try:
            with _wave.open(str(tmp / "beep.wav"), "wb") as w:
                w.setnchannels(2)
                w.setsampwidth(2)
                w.setframerate(44100)
                w.writeframes(_struct.pack("<%dh" % (44100 * 2),
                                           *([3000, -3000] * 44100)))
            cfg = {"sound_vm_beep": "upload:beep.wav"}
            out = capture.custom_beep(cfg, 24000)
            self.assertTrue(out)
            # One second of stereo 44.1k comes out as one second of mono
            # 16-bit at the line's rate, within resampling slack.
            self.assertAlmostEqual(len(out), 24000 * 2, delta=200)

            (tmp / "fake.wav").write_bytes(b"ID3\x04not a wav at all")
            self.assertIsNone(capture.custom_beep(
                {"sound_vm_beep": "upload:fake.wav"}, 24000))
        finally:
            api_sounds.SOUNDS_DIR = old

    def test_a_long_file_is_capped(self):
        # A beep that runs for minutes is a jingle holding the line hostage.
        import tempfile
        import wave as _wave

        from api import sounds as api_sounds
        from voicemail import capture

        tmp = Path(tempfile.mkdtemp())
        old = api_sounds.SOUNDS_DIR
        api_sounds.SOUNDS_DIR = tmp
        try:
            with _wave.open(str(tmp / "long.wav"), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(24000)
                w.writeframes(b"\x00\x01" * (24000 * 20))
            out = capture.custom_beep(
                {"sound_vm_beep": "upload:long.wav"}, 24000)
            self.assertLessEqual(len(out), 24000 * 2 * 8 + 200)
        finally:
            api_sounds.SOUNDS_DIR = old

    def test_the_voicemail_verdict_is_the_operators_choice(self):
        # This used to pin "no verdict buttons after a voicemail" — the fear
        # being the machine fishing for a compliment over "Message left". In
        # 0.10.48 the operator asked for thumbs per door, so the claim moves:
        # the machine may ask, but ONLY behind its own switch (never the
        # call's), and only when a message was actually left.
        from tests.support import REPO

        js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        self.assertIn("if (wasVm) {", js)
        self.assertIn("showVmReceipt();", js)
        vm_half = js.split("if (wasVm) {", 1)[1].split("} else {", 1)[0]
        self.assertIn("askVmFeedback", vm_half)
        self.assertNotIn("live.askFeedback", vm_half)
        self.assertIn(".cap.you", vm_half)      # only after a message left
        # The call branch still reads the call's own switch, not the machine's.
        else_half = js.split("if (wasVm) {", 1)[1].split("} else {", 1)[1]
        self.assertIn("live.askFeedback", else_half.split("}", 1)[0])

    def test_the_beep_dropdown_says_what_the_default_is(self):
        # "Sound set default" answered the wrong question: the operator
        # asked WHICH sound that is. The beep's default is no set's — it is
        # synthesized by the server — and the label has to say so.
        from tests.support import REPO

        js = (REPO / "web-widget" / "panel-sounds.js").read_text(encoding="utf-8")
        self.assertIn("Classic tone — synthesized (default)", js)
        self.assertIn("'vm_beep'", js.split("SOUND_SLOTS = ")[1][:120])


class TestTheBeepVerdictIsVisible(unittest.TestCase):
    """The worker fails an unplayable beep to the tone SILENTLY — correct on
    a live pickup, maddening from the panel, where the setting just looks
    ignored. The status endpoint tries the real conversion and says so."""

    def test_the_status_payload_carries_the_verdict(self):
        import inspect

        from api import voicemail as api_vm

        source = inspect.getsource(api_vm.handle_voicemail_status)
        self.assertIn("_wav_as_mono16", source)
        self.assertIn('"beep"', source)

    def test_the_panel_paints_it(self):
        from tests.support import REPO

        js = (REPO / "web-widget" / "panel.js").read_text(encoding="utf-8")
        self.assertIn("vmBeepNote", js)
        self.assertIn("cannot play", js)


class TestTheDjOnlySpeaksOnce(unittest.TestCase):
    """A mid-call reconnect re-fires TrackSubscribed; attaching again
    without tearing down the first element left two playbacks of the same
    voice a few ms apart — 'the DJ speaking twice, slightly off sync',
    reported from a live call."""

    def test_the_pickup_handler_is_reentrant(self):
        from tests.support import REPO

        js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        handler = js.split("RoomEvent.TrackSubscribed")[1]
        before_attach = handler[:handler.index("track.attach()")]
        self.assertIn("djEl.srcObject = null", before_attach)
        self.assertIn("dropEffect()", before_attach)


class TestTheBeepIsACueNotAGate(unittest.TestCase):
    """Both halves are operator reports. The quiet clock restarts at the
    beep (it once ran from before the greeting, and the machine hung up the
    moment it beeped); the mic does NOT wait for it — the widget's old
    mic-until-the-beep gate threw away everything said over the greeting,
    and real messages arrived as their last two words."""

    def test_the_quiet_clock_restarts_at_the_beep(self):
        import inspect

        from voicemail import capture

        source = inspect.getsource(capture.answer)
        beep_call = source.index("custom_beep(cfg, rate) or beep_pcm(rate)")
        reset = source.index("last_event.update(at=time.monotonic()", beep_call)
        loop = source.index("while True:", beep_call)
        self.assertLess(reset, loop,
                        "the quiet clock must restart after the beep and "
                        "before the bounded loop")

    def test_the_worker_announces_the_beep(self):
        import inspect

        from voicemail import capture

        self.assertIn('topic="vm-beep"', inspect.getsource(capture.answer))

    def test_the_delivery_receipt_obeys_the_receipts_setting(self):
        # action_cards went booth-wide in 0.10.92: "off" withholds the
        # machine's "Message delivered" card too. The gate has to sit ABOVE
        # the publish — the delivery itself and the held message must never
        # depend on whether the caller is shown the paperwork.
        import inspect

        from voicemail import capture

        src = inspect.getsource(capture.answer)
        deliver = src.index("vm_deliver.deliver(")
        gate = src.index('cfg.get("action_cards")')
        publish = src.index('"Message delivered"')
        self.assertLess(deliver, gate,
                        "delivery must not be inside the receipt gate")
        self.assertLess(gate, publish,
                        "the receipt publish must sit behind the setting")

    def test_the_caller_sees_the_machine_hearing_them(self):
        # A voicemail card sat silent while someone spoke — no sign a word was
        # registering (operator, 2026-08-10). The worker now publishes what it
        # hears on its own topic; the widget renders it as the caller's line.
        import inspect

        from voicemail import capture

        from tests.support import REPO

        src = inspect.getsource(capture.answer)
        self.assertIn('topic="vm-heard"', src)
        widget = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        self.assertIn("'vm-heard'", widget)

    def test_the_widget_listens_from_pickup(self):
        # The beep used to GATE the caller's mic, so everything said over
        # the greeting was thrown away — the operator's real messages
        # arrived as their last two words ("…thank you."). Mic live from
        # pickup now, like the worker's STT always was; the beep is a cue.
        from tests.support import REPO

        js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        self.assertIn("'vm-beep'", js)          # still announced, still heard
        # Voicemail is push-to-talk now (operator's ask): the mic-close after
        # connect applies to it too, so the !vmCall guard is gone. The
        # regression this STILL defends is the one that made voicemail open-mic
        # in the first place — a closed mic with NO visible control ("MIC OFF,
        # nothing to hold", empty message). The close is safe now only because
        # the bar is present and a TAP latches the mic open, leaving a message
        # exactly like an open mic. See the pickup branch and the CSS below.
        # 1000, up from 700: the speaker probe's re-run (and its why) sits
        # between the permission and the PTT close since 0.98, and the pin is
        # about ORDER, not adjacency.
        after_mic = js.split("setMicrophoneEnabled(true);", 1)[1][:1000]
        self.assertIn("pttOn() && !pttOpen", after_mic)
        self.assertNotIn("!vmCall && pttOn()", after_mic)
        # The voicemail pickup keeps the bar when PTT is on (only an open-mic
        # card, PTT switched off, drops it) — so the closed mic has a control.
        self.assertIn("if (pttOn()) {", js)
        # And the beep handler never forces the mic open (that would un-mute a
        # caller who pressed Mute during the greeting).
        self.assertNotIn("setMicOpen(true)",
                         js.split("topic !== 'vm-beep'", 1)[1][:900])

    def test_a_thinking_pause_does_not_end_the_message(self):
        # 3.5s cut real messages off at the first pause for thought.
        from voicemail import capture

        self.assertGreaterEqual(capture._SETTLE_SECS, 6.0)


def _tone_wav(path: Path, freqs: list[float], secs: float, *, rate: int = 16000,
              channels: int = 1, gain: float = 0.5,
              lead_silence: float = 0.0, tail_silence: float = 0.0) -> None:
    """A synthetic 'caller': sine content between stretches of silence."""
    import wave

    def _samples(n_secs: float, loud: bool) -> list[int]:
        n = int(rate * n_secs)
        if not loud:
            return [0] * n
        out = []
        for i in range(n):
            v = sum(math.sin(2 * math.pi * f * i / rate) for f in freqs)
            out.append(int(32767 * gain * v / max(1, len(freqs))))
        return out

    body = (_samples(lead_silence, False) + _samples(secs, True)
            + _samples(tail_silence, False))
    frames = b"".join(struct.pack("<h", v) * channels for v in body)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(frames)


def _tone_power(samples: list[int], freq: float, rate: int = 16000) -> float:
    """Energy at one frequency — a single DFT bin, enough to compare bands."""
    re = sum(v * math.cos(2 * math.pi * freq * i / rate)
             for i, v in enumerate(samples))
    im = sum(v * math.sin(2 * math.pi * freq * i / rate)
             for i, v in enumerate(samples))
    return (re * re + im * im) / max(1, len(samples)) ** 2


class TestMasteringMakesAClipTheAirCanCarry(unittest.TestCase):
    """The chain exists because the first caller clip ever aired was decoded
    end to end by the mixer and heard by nobody — speech's 18 dB crest factor
    let it sit 7 dB under the music while its peaks claimed it was loud."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def _master(self, src: str, dst: str = "out.wav", max_secs: float = 30.0):
        from voicemail import master as m

        return m.master(self.tmp / src, self.tmp / dst, max_secs)

    def test_anything_in_becomes_the_one_format_the_air_takes(self):
        import wave

        # 44.1k stereo with dead air both sides — the shape a browser upload
        # actually has, not the shape the chain would prefer.
        _tone_wav(self.tmp / "in.wav", [440.0, 880.0], 1.0, rate=44100,
                  channels=2, lead_silence=0.6, tail_silence=0.8)
        stats = self._master("in.wav")
        with wave.open(str(self.tmp / "out.wav"), "rb") as w:
            self.assertEqual((w.getnchannels(), w.getsampwidth(),
                              w.getframerate()), (1, 2, 16000))
        # Trimmed to the speech plus margins, not the 2.4s the file held.
        self.assertLess(stats["seconds"], 1.6)
        self.assertGreater(stats["seconds"], 0.8)
        self.assertLessEqual(stats["peakDb"], -0.5)

    def test_input_level_does_not_change_the_outcome(self):
        # The systematic promise made to the operator: normalise INTO the
        # drive, so a quiet phone and a hot phone land at the same level and
        # only the noise floor differs.
        _tone_wav(self.tmp / "quiet.wav", [500.0], 1.0, gain=0.05)
        _tone_wav(self.tmp / "hot.wav", [500.0], 1.0, gain=0.9)
        quiet = self._master("quiet.wav", "q-out.wav")
        hot = self._master("hot.wav", "h-out.wav")
        self.assertLess(abs(quiet["rmsDb"] - hot["rmsDb"]), 1.5)

    def test_the_band_pass_keeps_the_voice_and_drops_the_fight(self):
        import wave

        # Rumble far louder than the voice going in; the voice must win
        # coming out — that reversal IS the band-pass doing its job.
        _tone_wav(self.tmp / "in.wav", [100.0], 1.5, gain=0.8)
        with wave.open(str(self.tmp / "in.wav"), "rb") as w:
            rumble_only = w.readframes(w.getnframes())
        _tone_wav(self.tmp / "voice.wav", [1000.0], 1.5, gain=0.2)
        with wave.open(str(self.tmp / "voice.wav"), "rb") as w:
            voice_only = w.readframes(w.getnframes())
        mixed = [a + b for a, b in
                 zip(struct.unpack("<%dh" % (len(rumble_only) // 2), rumble_only),
                     struct.unpack("<%dh" % (len(voice_only) // 2), voice_only))]
        with wave.open(str(self.tmp / "mix.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(struct.pack(
                "<%dh" % len(mixed),
                *[max(-32768, min(32767, v)) for v in mixed]))
        self._master("mix.wav")
        with wave.open(str(self.tmp / "out.wav"), "rb") as w:
            out = list(struct.unpack("<%dh" % (w.getnframes()),
                                     w.readframes(w.getnframes())))
        self.assertGreater(_tone_power(out, 1000.0),
                           _tone_power(out, 100.0) * 4)

    def test_silence_is_refused_not_aired(self):
        _tone_wav(self.tmp / "in.wav", [500.0], 0.0, lead_silence=3.0)
        with self.assertRaises(ValueError):
            self._master("in.wav")

    def test_the_ceiling_is_the_callers_not_the_files(self):
        _tone_wav(self.tmp / "in.wav", [500.0], 10.0)
        stats = self._master("in.wav", max_secs=2.0)
        self.assertLessEqual(stats["seconds"], 2.5)

    def test_the_adapter_can_read_a_finished_clips_length(self):
        from voicemail import master as m

        _tone_wav(self.tmp / "in.wav", [500.0], 1.0)
        self._master("in.wav")
        self.assertAlmostEqual(m.wav_seconds(self.tmp / "out.wav"),
                               1.0, delta=0.4)

    def test_the_clean_style_keeps_the_voice_the_costume_threw_away(self):
        # The operator's verdict on hearing themselves aired (2026-08-18):
        # "I've never heard my voice sound so bad on a phone call." The
        # costume decimates to 16k and cuts at 3400; clean must do neither —
        # the clip keeps its own rate and a 5 kHz component survives, which
        # is exactly the content the phone chain is proven (above) to drop.
        import wave

        from voicemail import master as m

        _tone_wav(self.tmp / "in.wav", [500.0, 5000.0], 1.0, rate=44100)
        stats = m.master(self.tmp / "in.wav", self.tmp / "clean.wav", 30.0,
                         style="clean")
        with wave.open(str(self.tmp / "clean.wav"), "rb") as w:
            self.assertEqual(w.getframerate(), 44100,
                             "clean resampled a clip it promised to leave be")
            out = list(struct.unpack("<%dh" % (w.getnframes()),
                                     w.readframes(w.getnframes())))
        # Both tones went in at equal strength; clean keeps them comparable.
        # (The phone chain provably drops the high one — the band-pass test
        # above is that proof — so this ratio IS the difference between the
        # two styles.)
        self.assertGreater(
            _tone_power(out, 5000.0, rate=44100),
            _tone_power(out, 500.0, rate=44100) * 0.1,
            "the 5 kHz component did not survive the clean chain")
        self.assertLessEqual(stats["peakDb"], -0.5)

    def test_clean_levels_a_quiet_clip_like_a_hot_one(self):
        # Same systematic promise the phone chain makes: input level must not
        # change the outcome, only the noise floor.
        from voicemail import master as m

        _tone_wav(self.tmp / "quiet.wav", [500.0], 1.0, gain=0.05)
        _tone_wav(self.tmp / "hot.wav", [500.0], 1.0, gain=0.9)
        quiet = m.master(self.tmp / "quiet.wav", self.tmp / "q.wav", 30.0,
                         style="clean")
        hot = m.master(self.tmp / "hot.wav", self.tmp / "h.wav", 30.0,
                       style="clean")
        self.assertLess(abs(quiet["rmsDb"] - hot["rmsDb"]), 1.5)

    def test_clean_still_refuses_silence(self):
        from voicemail import master as m

        _tone_wav(self.tmp / "in.wav", [500.0], 0.0, lead_silence=3.0)
        with self.assertRaises(ValueError):
            m.master(self.tmp / "in.wav", self.tmp / "out.wav", 30.0,
                     style="clean")


class TestADraftIsHeldBrieflyAndLeavesNoOrphans(unittest.TestCase):
    """The soundbite flow stores a stranger's voice — the first thing in this
    codebase that does. These tests are the terms: every exit deletes it, and
    the sweep catches what a crash leaves."""

    def setUp(self):
        from voicemail import review

        self.review = review
        self.tmp = Path(tempfile.mkdtemp())
        self._old = review.DRAFTS_DIR
        review.DRAFTS_DIR = self.tmp

    def tearDown(self):
        self.review.DRAFTS_DIR = self._old

    def _draft(self, at: float | None = None) -> dict:
        src = self.tmp / "mastered.wav"
        src.write_bytes(b"RIFFfakewav")
        d = self.review.create(src, {"seconds": 1.0}, "guest")
        if at is not None:
            d["at"] = at
            self.review._write_sidecar(d["id"], d)
        return d

    def test_the_move_into_the_store_can_cross_filesystems(self):
        # The mastered clip is born in the container's /tmp; the drafts live
        # on the /data bind mount. Path.replace is a bare rename and EXDEV'd
        # on the first real upload (2026-08-17) after every test had passed
        # here, where both paths share a device — so the requirement is
        # pinned at the source: shutil.move, which copies across the seam.
        import inspect

        from voicemail import review

        src = inspect.getsource(review.create)
        self.assertIn("shutil.move", src)
        self.assertNotIn(".replace(", src)

    def test_create_moves_the_clip_and_annotate_writes_back(self):
        src = self.tmp / "mastered.wav"
        src.write_bytes(b"RIFFfakewav")
        d = self.review.create(src, {"seconds": 1.0}, "guest")
        self.assertFalse(src.exists(), "the mastered clip must be MOVED — "
                         "a second copy is a copy nobody deletes")
        self.assertTrue(self.review.audio_path(d["id"]).is_file())
        self.review.annotate(d["id"], transcript="play landslide",
                             action={"kind": "queue", "trackId": "abc"})
        back = self.review.get(d["id"])
        self.assertEqual(back["transcript"], "play landslide")
        self.assertEqual(back["action"]["trackId"], "abc")

    def test_the_draft_audio_is_owner_only(self):
        # The sidecar beside it has been 0600 since the 2026-08-28 sitting,
        # and 0.99.11 said the draft was "no longer readable by anyone but
        # the box's own user" — true of the transcript, false of the audio,
        # which stayed 0644 on the shared volume. The clip IS the stranger's
        # voice; only this process reads it (the caller's playback, and
        # air.py's one upload at send). Both halves, one mode. (Skipped where the OS has no POSIX
        # mode bits.)
        import os
        import stat

        if os.name != "posix":
            self.skipTest("POSIX mode bits are not enforced on this OS")
        d = self._draft()
        for path in (self.review.audio_path(d["id"]),
                     self.review._sidecar(d["id"])):
            mode = stat.S_IMODE(os.stat(path).st_mode)
            self.assertEqual(mode & 0o077, 0,
                             f"{path.name} is group/other-readable: {oct(mode)}")

    def test_every_exit_deletes_both_files(self):
        d = self._draft()
        self.review.delete(d["id"])
        self.assertIsNone(self.review.get(d["id"]))
        self.assertFalse(self.review.audio_path(d["id"]).exists())
        # And a hostile id never reaches the filesystem.
        self.assertIsNone(self.review.get("../../settings"))
        self.review.delete("../../settings")   # must simply do nothing

    def test_the_sweep_removes_expired_drafts_and_orphaned_audio(self):
        import time as _time

        # fresh first: create() runs the sweep itself, so a draft backdated
        # before another create would already be gone — which is the sweep
        # doing its job, not the sweep being provable.
        fresh = self._draft()
        old = self._draft(at=_time.time() - self.review.DRAFT_TTL_SECS - 5)
        (self.tmp / "orphan.wav").write_bytes(b"RIFF")   # crash leftover
        removed = self.review.sweep()
        self.assertGreaterEqual(removed, 2)
        self.assertIsNone(self.review.get(old["id"]))
        self.assertIsNotNone(self.review.get(fresh["id"]))
        self.assertFalse((self.tmp / "orphan.wav").exists())


# What a SUB/WAVE 1.36 station with ffmpeg answers GET /dj/drop with.
_DROP_CAP = {"available": True, "maxSec": 88.5,
             "formats": ["mp3", "wav", "ogg", "oga", "flac", "m4a", "aac",
                         "opus"], "places": True}


class _AdapterStation:
    """Records what the adapter asks of the station, answers as told.
    (Not _FakeStation — this module already has one with another shape.)

    `events` is the ORDER the station was asked for things in, because the
    order is what listeners hear: ("say", timeout), ("drop", filename),
    ("queue", title). `cap` is GET /dj/drop's answer (None = a station
    before 1.36), `drop` is POST /dj/drop's."""

    def __init__(self, queue_ok: bool = True, say_ok: bool = True,
                 cap: dict | None = _DROP_CAP, drop: dict | None = None):
        self.says: list[str] = []
        self.queued: list[dict] = []
        self.events: list[tuple] = []
        self.drops: list[tuple[str, bytes]] = []
        self._queue_ok = queue_ok
        self._say_ok = say_ok
        self._cap = cap
        self._drop = drop if drop is not None else {
            "ok": True, "status": 200, "durationSec": 2.4, "deferred": False}

    async def dj_say(self, text, mode="styled", kind="callin", timeout=None):
        self.says.append(text)
        self.events.append(("say", timeout))
        return {"ok": self._say_ok, "spoken": text}

    async def drop_capability(self):
        self.events.append(("capability",))
        return self._cap

    async def dj_drop(self, audio, filename="soundbite.wav", before=""):
        self.drops.append((filename, bytes(audio)))
        self.events.append(("drop", filename))
        return dict(self._drop)

    async def queue_track(self, track):
        self.queued.append(track)
        self.events.append(("queue", track.get("title")))
        return ({"ok": True} if self._queue_ok
                else {"ok": False, "error": "blocklist says no"})

    async def submit_request(self, text, name=""):
        return {"ok": True}

    async def pin_show(self, show_id, minutes):
        self.pinned = (show_id, minutes)
        return {"ok": True}


class _SoundbiteDrafts(unittest.TestCase):
    """A drafts dir of its own, and a draft in it."""

    def setUp(self):
        from voicemail import air, review

        self.air = air
        self.review = review
        self.tmp = Path(tempfile.mkdtemp())
        self._old_dir = review.DRAFTS_DIR
        review.DRAFTS_DIR = self.tmp

    def tearDown(self):
        self.review.DRAFTS_DIR = self._old_dir

    def _draft(self, action: dict | None = None,
               seconds: float = 1.0) -> dict:
        src = self.tmp / "m.wav"
        src.write_bytes(b"RIFFfake")
        d = self.review.create(src, {"seconds": seconds}, "guest")
        return self.review.annotate(
            d["id"], transcript="play landslide for danny",
            action=action if action is not None else {})


class TestTheSoundbiteAirsWithReceipts(_SoundbiteDrafts):
    """The adapter's contract: the close the DJ speaks is chosen AFTER the
    station answered, and the caller-voice backend degrades to dj-reads out
    loud."""

    def test_dj_reads_is_honest_about_a_refused_action(self):
        station = _AdapterStation(queue_ok=False)
        draft = self._draft({"kind": "queue",
                             "track": {"id": "t1", "title": "Landslide",
                                       "artist": "Fleetwood Mac"}})
        result = asyncio.run(self.air.deliver(
            station, {"vm_air_backend": "dj-reads"}, draft))
        self.assertEqual(result["backend"], "dj-reads")
        self.assertFalse(result["ok"])
        self.assertIn("do NOT claim it worked", station.says[0])
        self.assertIn("refused", result["receipt"])

    def test_preview_resolves_to_a_track_and_falls_safe_everywhere_else(self):
        # The preview IS the receipts discipline moved earlier: a request the
        # library holds comes back pinned to its id; every other shape — no
        # hit, a read, no tool call at all — lands on no-action, never a guess.
        CFG = {"allow_requests": "open", "allow_exact_queue": "open"}
        hit = {"id": "t9", "title": "Landslide", "artist": "Fleetwood Mac"}

        # A request the library holds → pinned queue, by the library's own id.
        action = asyncio.run(self._resolve(
            "subwave_request_song", {"request": "landslide fleetwood mac"},
            hits=[hit], transcript="play landslide", cfg=CFG))
        self.assertEqual(action["kind"], "queue")
        self.assertEqual(action["track"]["id"], "t9",
                         "the preview must hold the LIBRARY's id — send "
                         "executes this record, never the words again")
        self.assertIn("Landslide", action["label"])

        # Same request, empty library → a request the station resolves at send.
        action = asyncio.run(self._resolve(
            "subwave_request_song", {"request": "landslide fleetwood mac"},
            hits=[], transcript="play landslide", cfg=CFG))
        self.assertEqual(action["kind"], "request")

        # A READ the model reached for stages nothing — there is no
        # conversation to hand the answer back to.
        action = asyncio.run(self._resolve(
            "subwave_search_library", {"q": "landslide"},
            hits=[hit], transcript="what have you got", cfg=CFG))
        self.assertEqual(action["kind"], "none")

        # No tool call at all — a plain message — stages nothing.
        action = asyncio.run(self._resolve(
            None, transcript="hi mum, just saying hello", cfg=CFG))
        self.assertEqual(action["kind"], "none")

        # An empty transcript never wakes the model.
        action = asyncio.run(self._resolve(
            "subwave_request_song", {"request": "x"}, transcript="   ",
            cfg=CFG, no_llm=True))
        self.assertEqual(action["kind"], "none")

    def test_a_vibe_message_stages_a_request_like_the_live_line(self):
        # The bug this defends: "play something a bit lighter" — a MOOD — came
        # back "no action asked for" (RID 280, 2026-08-17). The studio now runs
        # the caller's words through the live line's own subwave_request_song,
        # so a mood stages the SAME request the phone and text line make.
        action = asyncio.run(self._resolve(
            "subwave_request_song", {"request": "something a bit lighter"},
            hits=[], transcript="play something a bit lighter this morning",
            cfg={"allow_requests": "open", "allow_exact_queue": "open"}))
        self.assertEqual(action["kind"], "request",
                         "a mood must stage a request, not 'no action'")
        self.assertIn("lighter", action["text"])

    def test_music_and_exact_queue_ride_their_own_switches(self):
        # Consistent with the live line: a music ask rides allow_requests, and
        # an exact-id pin rides allow_exact_queue. Off, the tool is never built
        # so the capture routes nothing; on without exact-queue, a found track
        # is a REQUEST (the station picks), not a by-id queue that skips its
        # rate limit.
        hit = {"id": "t9", "title": "Landslide", "artist": "Fleetwood Mac"}

        # Requests OFF: request_song is not built, so even a model that names
        # it stages nothing — the gate is the tool set, not a downstream check.
        off = asyncio.run(self._resolve(
            "subwave_request_song", {"request": "landslide"}, hits=[hit],
            transcript="play landslide", cfg={"allow_requests": "off"}))
        self.assertEqual(off["kind"], "none")

        # Requests on, exact-queue OFF: a found track stages a REQUEST.
        req = asyncio.run(self._resolve(
            "subwave_request_song", {"request": "landslide"}, hits=[hit],
            transcript="play landslide", cfg={"allow_requests": "open"}))
        self.assertEqual(req["kind"], "request",
                         "without allow_exact_queue a named track is a "
                         "request, never a by-id queue")

        # Both on: the exact record is pinned by id — the receipts discipline.
        both = asyncio.run(self._resolve(
            "subwave_request_song", {"request": "landslide"}, hits=[hit],
            transcript="play landslide",
            cfg={"allow_requests": "open", "allow_exact_queue": "open"}))
        self.assertEqual(both["kind"], "queue")
        self.assertEqual(both["track"]["id"], "t9")

    def test_the_full_tool_suite_is_reachable_and_still_gated(self):
        # The point of the unification: ANY tool the caller's tier allows can
        # be staged, through the SAME wrapper the live line runs — and a tool
        # the tier does NOT allow is refused even if the model names it.
        on = asyncio.run(self._resolve(
            "subwave_skip_track", {}, transcript="skip this one",
            cfg={"allow_skip_track": "open"}))
        self.assertEqual(on["kind"], "tool")
        self.assertEqual(on["name"], "subwave_skip_track")
        self.assertIn("Skip", on["label"])
        # Off (never built): the same model call stages nothing.
        off = asyncio.run(self._resolve(
            "subwave_skip_track", {}, transcript="skip this one",
            cfg={"allow_skip_track": "off"}))
        self.assertEqual(off["kind"], "none",
                         "a tool the tier didn't build cannot be staged, even "
                         "if the model reaches for it")

    async def _resolve(self, tool=None, args=None, *, hits=(),
                       transcript="a message", cfg=None, station=None,
                       no_llm=False):
        """Run preview.resolve with a stubbed CAPTURE pass: the model 'calls'
        tool(args) and the resolver reads that back WITHOUT running it (the
        real capture reads tool_calls off the stream). tool=None means it calls
        nothing. The shared harness for the studio's resolver tests."""
        import json as _json

        import call.providers as providers
        from voicemail import preview

        calls = ([type("Call", (), {"name": tool,
                                    "arguments": _json.dumps(args or {})})()]
                 if tool else [])

        class _Stream:
            def __aiter__(s):
                async def _gen():
                    d = type("D", (), {"tool_calls": calls, "content": None})()
                    yield type("C", (), {"delta": d})()
                return _gen()

            async def aclose(s):
                pass

        class _LLM:
            def chat(self, chat_ctx=None, tools=None):
                return _Stream()

            async def aclose(self):
                pass

        class _St:
            async def search_library(self, q, *a, **k):
                return list(hits)

            async def schedule(self):
                return {"shows": [{"id": "s1", "name": "The Alibi Room",
                                   "personaId": "p1"}]}

            async def personas(self):
                return [{"id": "p1", "name": "Duke Sterling"}]

            async def list_skills(self):
                return []

        old = providers.build_llm
        try:
            providers.build_llm = (
                (lambda cfg, **k: (_ for _ in ()).throw(
                    AssertionError("the model must not be built for silence")))
                if no_llm else (lambda cfg, **k: _LLM()))
            return await preview.resolve(station or _St(), cfg or {}, transcript)
        finally:
            providers.build_llm = old

    def test_a_takeover_rides_the_live_lines_own_switch(self):
        # "Change the DJ" from a voicemail rides allow_takeover — the SAME
        # switch the live line uses — and keeps its pinned preview (the show
        # resolved to its id) so the caller approves exactly what airs.
        on = asyncio.run(self._resolve(
            "subwave_takeover_show", {"show": "duke"},
            transcript="put duke on", cfg={"allow_takeover": "open"}))
        self.assertEqual(on["kind"], "takeover")
        self.assertEqual(on["showId"], "s1")
        self.assertIn("Duke Sterling", on["label"])
        # Switch off: takeover_show is never built, so a model that names it
        # anyway resolves to nothing — the tool set is the gate.
        off = asyncio.run(self._resolve(
            "subwave_takeover_show", {"show": "duke"},
            transcript="put duke on", cfg={"allow_takeover": "off"}))
        self.assertEqual(off["kind"], "none")

        # Send-time: the adapter executes the pin, and refuses honestly when
        # the switch went off between preview and send.
        station = _AdapterStation()
        draft = self._draft({"kind": "takeover", "showId": "s1",
                             "show": "The Alibi Room", "who": "Duke Sterling"})
        result = asyncio.run(self.air.deliver(
            station, {"vm_air_backend": "dj-reads", "allow_takeover": True},
            draft))
        self.assertTrue(result["ok"])
        self.assertEqual(station.pinned, ("s1", 60))
        self.assertIn("Duke Sterling", result["receipt"])

        station2 = _AdapterStation()
        draft2 = self._draft({"kind": "takeover", "showId": "s1",
                              "show": "The Alibi Room", "who": "Duke"})
        result2 = asyncio.run(self.air.deliver(
            station2, {"vm_air_backend": "dj-reads"}, draft2))
        self.assertFalse(result2["ok"])
        self.assertFalse(hasattr(station2, "pinned"))
        self.assertIn("switched off", result2["receipt"])
        self.assertIn("do NOT claim it worked", station2.says[0])

    def test_a_staged_tool_replays_through_the_live_wrapper_and_re_gates(self):
        # The full suite, staged: a skip stored on the draft REPLAYS through the
        # exact wrapper the phone runs — station.skip_track() is called — and
        # send RE-GATES for the caller's tier, so a permission the operator
        # turned off between preview and send is refused, not aired.
        class _Skipper(_AdapterStation):
            def __init__(self):
                super().__init__()
                self.skipped = 0

            async def skip_track(self, expect_id=None):
                self.skipped += 1
                return {"ok": True}

        # Granted at this caller's tier (the draft is minted "guest"): it runs.
        st = _Skipper()
        draft = self._draft({"kind": "tool", "name": "subwave_skip_track",
                             "args": {}})
        result = asyncio.run(self.air.deliver(
            st, {"vm_air_backend": "dj-reads", "allow_skip_track": "guest"},
            draft))
        self.assertTrue(result["ok"])
        self.assertEqual(st.skipped, 1, "the staged tool ran the real wrapper")
        self.assertIn("skip", result["receipt"])

        # Switched to admin-only after the preview: the guest draft is refused
        # at send, and nothing airs.
        st2 = _Skipper()
        draft2 = self._draft({"kind": "tool", "name": "subwave_skip_track",
                              "args": {}})
        result2 = asyncio.run(self.air.deliver(
            st2, {"vm_air_backend": "dj-reads", "allow_skip_track": "admin"},
            draft2))
        self.assertFalse(result2["ok"])
        self.assertEqual(st2.skipped, 0, "a tool the tier lost is not aired")

    def test_the_studio_declares_its_own_visibility_in_the_rig(self):
        # The rig ships reserved-but-hidden (`visibility: hidden`) and every
        # band that should show must opt in — the chat input learned this
        # ("present but invisible", operator-reported) and the studio
        # relearned it: laid out, occupying its rows, no Record button
        # anywhere (operator's screenshot, 2026-08-17). offsetParent checks
        # saw nothing wrong, because offsetParent is blind to visibility —
        # which is why this is pinned at the stylesheet, not probed at runtime.
        from tests.support import REPO

        css = (REPO / "web-widget" / "style.css").read_text(encoding="utf-8")
        if ".rig {\n    visibility: hidden" not in css.replace("\r\n", "\n"):
            self.skipTest("the rig no longer reserves-hidden")
        self.assertIn(".rig > .vmstudio { visibility: visible; }",
                      css.replace("\r\n", "\n"))
        # Third firing of the same trap: the rail carries the studio's
        # RINGING/RECORDING chips and clock (and the idle card's LISTEN
        # chip), and sat laid-out-but-invisible under the reservation —
        # "i dont see the chips above the transcript box" (operator,
        # 2026-08-17).
        self.assertIn(".rig > .nprail { visibility: visible; }",
                      css.replace("\r\n", "\n"))

    def test_the_studio_answers_to_the_machines_own_tier_door(self):
        # The first build hard-refused the open tier, while the operator's
        # real line runs allow_voicemail=open — their strangers could record
        # a whole take and only learn at upload that nobody would accept it.
        # One door for both flows: the studio gate must walk the same
        # tier_reaches ladder the vm mint walks, and never carry a hardcoded
        # tier opinion of its own.
        import inspect

        from api import voicemail as api_vm

        src = inspect.getsource(api_vm._draft_gate)
        self.assertIn("tier_reaches", src)
        self.assertIn("allow_voicemail", src)
        self.assertNotIn('!= "open"', src)

    def test_the_search_retries_without_the_by_connector(self):
        # Found by the first live probe of the shipping prompt: the model's
        # query kept the caller's "by" ("Landslide by Fleetwood Mac"), the
        # station's every-word search returned nothing, and a track the
        # library holds five times over previewed as a mere request.
        class _ByStation:
            def __init__(self):
                self.queries = []

            async def search_library(self, q, *a, **k):
                self.queries.append(q)
                return ([{"id": "t1", "title": "Landslide",
                          "artist": "Fleetwood Mac"}]
                        if "by" not in q.lower().split() else [])

            async def list_skills(self):
                return []

        st = _ByStation()
        action = asyncio.run(self._resolve(
            "subwave_request_song", {"request": "Landslide by Fleetwood Mac"},
            station=st, transcript="play landslide",
            cfg={"allow_requests": "open", "allow_exact_queue": "open"}))
        self.assertEqual(action["kind"], "queue",
                         "the by-variant retry must reach the hit")
        self.assertGreater(len(st.queries), 1)


class TestTheCallersOwnVoiceAirsAsAVoiceDrop(_SoundbiteDrafts):
    """caller-voice since SUB/WAVE 1.36: the take is UPLOADED (POST /dj/drop)
    and the station orders intro, clip and close on its own voice
    serialiser. Until then it was a tokened URL pushed over the mixer's
    telnet with a 0.8s sleep to out-wait the say.txt poll — a push inside
    that window aired the caller ahead of the intro (2026-08-17)."""

    CFG = {"vm_air_backend": "caller-voice"}

    def _deliver(self, station, draft):
        return asyncio.run(self.air.deliver(station, dict(self.CFG), draft))

    def test_intro_then_the_drop_then_the_action_then_the_close(self):
        station = _AdapterStation()
        draft = self._draft({"kind": "queue",
                             "track": {"id": "t1", "title": "Landslide"}})
        result = self._deliver(station, draft)
        self.assertEqual(result["backend"], "caller-voice")
        self.assertTrue(result["ok"])
        order = [e[0] for e in station.events if e[0] != "capability"]
        self.assertEqual(order, ["say", "drop", "queue", "say"],
                         "listeners hear intro, caller, then the DJ's "
                         "reaction to what the station actually did")
        self.assertIn("voice drop, 2.4s", result["receipt"])
        self.assertIn("queued Landslide", result["receipt"])
        self.assertEqual(len(result["lines"]), 2, "intro and close, no more")

    def test_the_upload_is_the_drafts_own_wav(self):
        station = _AdapterStation()
        draft = self._draft()
        wav = self.review.audio_path(draft["id"]).read_bytes()
        self._deliver(station, draft)
        (filename, audio), = station.drops
        self.assertEqual(audio, wav)
        # Our copy goes the moment it is in memory — not after the drop and
        # the close have waited out their turns (review, 2026-12-13).
        self.assertFalse(self.review.audio_path(draft["id"]).exists())
        # The station picks the decoder by extension and nothing else.
        self.assertTrue(filename.endswith(".wav"), filename)

    def test_nothing_sleeps_between_the_intro_and_the_drop(self):
        # The station's serialiser keeps the order now; a sleep left behind
        # from the telnet era would only be dead air.
        import asyncio as _asyncio

        station = _AdapterStation()
        real_sleep = _asyncio.sleep

        async def _recorded(delay, *a, **k):
            station.events.append(("sleep", delay))
            return await real_sleep(0)

        _asyncio.sleep = _recorded
        try:
            self._deliver(station, self._draft())
        finally:
            _asyncio.sleep = real_sleep
        self.assertNotIn("sleep", [e[0] for e in station.events])

    def test_the_close_waits_as_long_as_the_drop_holds(self):
        # The close after a drop answers only once the drop's hold is past;
        # ACTION_TIMEOUT (45s) would read a long message's close as failed.
        from station import ACTION_TIMEOUT

        station = _AdapterStation(drop={"ok": True, "durationSec": 80.0})
        self._deliver(station, self._draft(seconds=80.0))
        intro, close = [e for e in station.events if e[0] == "say"]
        self.assertIsNone(intro[1])
        self.assertGreaterEqual(close[1], 110.0)
        self.assertGreater(close[1], ACTION_TIMEOUT)

    def _read_instead(self, station, seconds: float = 1.0) -> str:
        """Deliver, check it was the DJ's read with nothing uploaded and no
        intro, and hand back the receipt for the test's own claim."""
        result = self._deliver(station, self._draft(seconds=seconds))
        self.assertEqual(result["backend"], "dj-reads")
        self.assertEqual(station.drops, [], "nothing was uploaded")
        self.assertEqual(len(station.says), 1, "the read, and no intro")
        self.assertIn("caller-voice unavailable", result["receipt"])
        return result["receipt"]

    def test_a_station_without_drops_is_read_and_says_why(self):
        receipt = self._read_instead(_AdapterStation(cap=None))
        self.assertIn("SUB/WAVE 1.36", receipt)

    def test_drops_switched_off_are_read_and_say_why(self):
        receipt = self._read_instead(_AdapterStation(
            cap={"available": False, "reason": "ffmpeg not found"}))
        self.assertIn("ffmpeg not found", receipt)

    def test_a_message_longer_than_a_drop_is_read_and_says_why(self):
        # voicemail_max_seconds has no ceiling; the station's drop does.
        receipt = self._read_instead(
            _AdapterStation(cap=dict(_DROP_CAP, maxSec=60)), seconds=75.0)
        self.assertIn("runs 75.0s, over the 59.0s", receipt)

    def test_a_refused_drop_falls_back_to_the_read_out_loud(self):
        station = _AdapterStation(drop={"ok": False, "status": 400,
                                        "refused": True,
                                        "error": "could not decode audio"})
        result = self._deliver(station, self._draft())
        self.assertEqual(result["backend"], "dj-reads")
        self.assertEqual(len(station.says), 2, "the intro, then the read")
        self.assertIn("could not decode audio", result["receipt"])
        self.assertIn("the DJ read it instead", result["receipt"])

    def test_an_unconfirmed_drop_is_not_aired_twice(self):
        # A read timeout means the upload went out and the station most
        # likely aired it. Falling back to the read would put the caller's
        # message on air a second time.
        station = _AdapterStation(drop={"ok": True, "unconfirmed": True})
        result = self._deliver(station, self._draft(seconds=12.0))
        self.assertEqual(result["backend"], "caller-voice")
        self.assertEqual(len(station.says), 2, "intro and close — no read")
        self.assertIn("slow to confirm", result["receipt"])
        self.assertIn("12.0s", result["receipt"])

    def test_the_draft_dies_at_send_for_every_backend(self):
        # The telnet era kept a caller-voice draft alive for the mixer's
        # lazy fetch (deleted at send, it aired as a hole: 2026-08-17). The
        # upload is read inside deliver(), so nothing reads the draft after
        # it, and the public fetch route that served it is gone.
        import inspect

        from api import voicemail as api_vm

        send_src = inspect.getsource(api_vm.handle_vm_draft_send)
        self.assertNotIn('!= "caller-voice"', send_src)
        self.assertLess(send_src.index("vm_air.deliver("),
                        send_src.index("vm_review.delete(draft_id)"))
        self.assertFalse(hasattr(api_vm, "handle_vm_air_clip"))
        self.assertFalse(hasattr(self.review, "mint_air_token"))


class TestTheStationClientTakesAVoiceDrop(unittest.TestCase):
    """POST /dj/drop as SUB/WAVE 1.36 defines it: multipart, the part named
    exactly `file`, the format read off the filename, admin Basic auth."""

    def _run(self, coro_fn, handler):
        import httpx

        import station_config
        from station import StationClient

        seen = []

        def _handler(request):
            seen.append(request)
            return handler(request)

        async def go():
            c = StationClient(base_url="http://station.test")
            await c._client.aclose()
            c._client = httpx.AsyncClient(
                base_url="http://station.test/api",
                transport=httpx.MockTransport(_handler))
            try:
                return await coro_fn(c)
            finally:
                await c.aclose()
        orig = station_config.admin_credentials
        station_config.admin_credentials = lambda: ("admin", "pw")
        try:
            return asyncio.run(go()), seen
        finally:
            station_config.admin_credentials = orig

    def _drop(self, status, body, **kw):
        import httpx

        return self._run(
            lambda c: c.dj_drop(b"RIFFclip", filename="soundbite-x.wav", **kw),
            lambda req: httpx.Response(status, json=body))

    def test_the_clip_rides_a_part_named_file_with_a_wav_name(self):
        out, seen = self._drop(200, {"ok": True, "durationSec": 3.1,
                                     "deferred": False})
        self.assertTrue(out["ok"])
        self.assertEqual(out["durationSec"], 3.1)
        req, = seen
        self.assertEqual(req.url.path, "/api/dj/drop")
        self.assertTrue(req.headers["content-type"]
                        .startswith("multipart/form-data"))
        self.assertTrue(req.headers["authorization"].startswith("Basic "))
        body = req.content
        self.assertIn(b'name="file"; filename="soundbite-x.wav"', body)
        self.assertIn(b"RIFFclip", body)
        self.assertNotIn(b'name="before"', body)
        # Long enough to wait out the speech queued ahead of the drop.
        self.assertGreaterEqual(req.extensions["timeout"]["read"], 150)

    def test_before_is_sent_only_when_given(self):
        _, seen = self._drop(200, {"ok": True, "durationSec": 3.1,
                                   "placed": {"id": "p"}}, before="q7")
        self.assertIn(b'name="before"', seen[0].content)

    def test_a_400_is_a_refusal_with_the_stations_words(self):
        out, _ = self._drop(400, {"error": "audio too short"})
        self.assertFalse(out["ok"])
        self.assertTrue(out["refused"])
        self.assertEqual(out["error"], "audio too short")

    def test_a_503_without_a_reason_is_a_station_with_no_ffmpeg(self):
        out, _ = self._drop(503, {})
        self.assertFalse(out["ok"])
        self.assertNotIn("reason", out)
        self.assertIn("ffmpeg", out["error"])

    def test_a_read_timeout_is_sent_but_unconfirmed(self):
        import httpx

        def slow(req):
            raise httpx.ReadTimeout("slow", request=req)

        out, _ = self._run(lambda c: c.dj_drop(b"RIFFclip"), slow)
        self.assertEqual(out, {"ok": True, "unconfirmed": True})

    def test_a_refusal_we_can_predict_costs_no_upload(self):
        import httpx

        ok = lambda req: httpx.Response(200, json={"ok": True})  # noqa: E731
        for audio, name in ((b"", "a.wav"), (b"RIFF", "a.bin")):
            out, seen = self._run(
                lambda c: c.dj_drop(audio, filename=name), ok)
            self.assertTrue(out["refused"], name)
            self.assertEqual(seen, [], f"{name} was uploaded anyway")

    def test_the_capability_read(self):
        import httpx

        cap = {"available": True, "maxSec": 88.5, "formats": ["wav"]}
        out, seen = self._run(lambda c: c.drop_capability(),
                              lambda req: httpx.Response(200, json=cap))
        self.assertEqual(out, cap)
        self.assertEqual(seen[0].method, "GET")
        # A station before 1.36: the controller's catch-all 404.
        out, _ = self._run(lambda c: c.drop_capability(),
                           lambda req: httpx.Response(
                               404, json={"error": "Not found"}))
        self.assertIsNone(out)

    def test_a_say_can_be_given_a_longer_timeout(self):
        import httpx

        out, seen = self._run(
            lambda c: c.dj_say("bye", mode="raw", timeout=120.0),
            lambda req: httpx.Response(200, json={"ok": True, "spoken": "x"}))
        self.assertTrue(out["ok"])
        self.assertEqual(seen[0].extensions["timeout"]["read"], 120.0)


class TestTheStudioGreetingIsRenderedOnceNotPerVisit(unittest.TestCase):
    """With nothing staged, /vm-greeting renders the DJ's line on demand —
    the operator heard ring, beep and NO voice on a fresh persona
    (2026-08-17). The render spends TTS money at a GUEST's say-so, so the
    handler must cache through the same index staging uses (needs_render →
    write_clip) behind a lock: a stranger can cost one render per persona,
    never one per visit."""

    def setUp(self):
        from tests.support import AGENT_WORKER

        self.api = (AGENT_WORKER / "api" / "voicemail.py").read_text(
            encoding="utf-8")
        self.greet = (AGENT_WORKER / "voicemail" / "greetings.py").read_text(
            encoding="utf-8")

    def test_the_fallback_goes_through_the_cache_and_a_lock(self):
        handler = self.api.split("async def handle_vm_greeting")[1]
        handler = handler.split("\nasync def ")[0]
        self.assertIn("ensure_clip", handler,
                      "the studio pickup no longer goes through "
                      "greetings.ensure_clip — the on-demand voice is gone")
        ensure = self.greet.split("async def ensure_clip")[1]
        for piece in ("needs_render", "write_clip", "_lock()", "staged_clip"):
            self.assertIn(piece, ensure,
                          f"ensure_clip no longer uses {piece} — either the "
                          "cache or the lock is gone, and either way a guest "
                          "can now spend unbounded TTS money")


class TestResamplingDoesNotAlias(unittest.TestCase):
    """A 12 kHz tone in a 48 kHz recording must DIE on the way to 16 kHz,
    not fold into the voice band as grit. Unfiltered linear decimation
    reflects it to 4 kHz inside the speech range, and the drive then
    amplifies exactly that — heard as "my voice sounds pretty bad" on the
    first live relay test (2026-08-17), on the studio and the call alike."""

    def _tone48(self, path, freq, secs=0.6):
        import math
        import struct
        import wave

        rate = 48000
        n = int(rate * secs)
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(struct.pack(
                "<%dh" % n,
                *[int(20000 * math.sin(2 * math.pi * freq * i / rate))
                  for i in range(n)]))

    def test_a_12k_tone_dies_where_a_1k_tone_survives(self):
        import math
        import tempfile
        from pathlib import Path

        from voicemail import master as m

        with tempfile.TemporaryDirectory() as td:
            hi, lo = Path(td) / "hi.wav", Path(td) / "lo.wav"
            self._tone48(hi, 12000)
            self._tone48(lo, 1000)
            rms = lambda xs: math.sqrt(sum(v * v for v in xs) / len(xs))  # noqa: E731
            hi_rms = rms(m.read_wav_any(hi, 30))
            lo_rms = rms(m.read_wav_any(lo, 30))
            # ~-19 dB from two low-pass passes; the unfiltered fold-down sat
            # near a THIRD of the in-band level, which is why it was audible.
            self.assertLess(hi_rms, lo_rms * 0.15,
                            "ultrasonics must be filtered out, not folded "
                            "into the voice band")


class TestTheStudioWearsTheSameSoundDial(unittest.TestCase):
    """One dial for every caller voice that reaches the air (the operator's
    parity ask, 2026-08-18): the studio's draft mastering reads
    on_air_caller_sound exactly like the live tee does, so the review card
    previews the sound that would actually go out. Pinned at the source
    because the draft behaviour tests exercise vm_review.create directly and
    never reach the handler's mastering line."""

    def test_the_draft_master_reads_the_dial(self):
        from tests.support import AGENT_WORKER

        src = (AGENT_WORKER / "api" / "voicemail.py").read_text(
            encoding="utf-8")
        call = src.split("vm_master.master", 1)[1][:220]
        self.assertIn('cfg.get("on_air_caller_sound")', call,
                      "the studio stopped reading the caller-sound dial")


class TestAVoicemailRequestLeavesNoCallerWordsInTheDayLog(_VmDirs):
    """Review, 2026-11-15. The day-log is read back to LATER callers under a
    no-caller-content contract (call/daylog.py: station-side labels only),
    and the live request wrapper has noted a neutral label since the
    2026-08-28 security sitting. The voicemail path still wrote the caller's
    transcribed message as the label — a dedication naming a person, read to
    whoever rang next and asked what the booth had been up to."""

    SECRET = "play something for my sister June in Fresno, she just lost Dad"

    def setUp(self):
        super().setUp()
        import os

        self._old_daylog = os.environ.get("DAYLOG_PATH")
        os.environ["DAYLOG_PATH"] = str(self.tmp / "day-log.json")

    def tearDown(self):
        import os

        if self._old_daylog is None:
            os.environ.pop("DAYLOG_PATH", None)
        else:
            os.environ["DAYLOG_PATH"] = self._old_daylog
        super().tearDown()

    def _deliver(self):
        from call import daylog

        station = _FakeStation()
        asyncio.run(self.deliver.deliver(
            station, {"voicemail_destination": "request"},
            self.SECRET, "Danny", tier="open"))
        return station, daylog

    def test_the_ledger_line_carries_none_of_the_message(self):
        _station, daylog = self._deliver()
        entries = daylog.recent()
        self.assertEqual(1, len(entries))
        for word in ("June", "Fresno", "sister", "Dad"):
            self.assertNotIn(word, entries[0]["what"])
            # And not in what the DJ is read, either.
            self.assertNotIn(word, daylog.as_lines())
        self.assertEqual("a voicemail song request", entries[0]["what"])

    def test_the_station_still_gets_the_callers_own_words(self):
        # The label is neutral; the REQUEST is not — the station's picker
        # matches on what the caller actually said.
        station, _daylog = self._deliver()
        self.assertEqual(station.requests, [self.SECRET])


class TestTheApprovalLineNamesTheRecordABanIsFor(unittest.TestCase):
    """Review, 2026-11-15. The never-play tool takes a title now, and the
    voicemail studio's approval line for it read "Never play the current
    track again" whatever the message asked for — a receipt for the wrong
    record, shown to the caller before they press send."""

    def test_a_named_ban_is_labelled_with_its_name(self):
        from voicemail.preview import _label_for

        self.assertIn("Africa", _label_for("subwave_never_play_track",
                                           {"title": "Africa"}))
        self.assertIn("Toto", _label_for("subwave_never_play_track",
                                         {"artist": "Toto"}))

    def test_an_unnamed_ban_is_still_the_current_track(self):
        from voicemail.preview import _label_for

        for args in ({}, {"title": "", "artist": ""}):
            self.assertEqual(_label_for("subwave_never_play_track", args),
                             "Never play the current track again")


class TestTheReviewCardSaysWhenTheStationKeepsTheTake(_SoundbiteDrafts):
    """In the caller's own voice the take itself goes to the station (POST
    /dj/drop) and stays there until the station's hourly clean-up — the
    one case where the recording outlives our draft store. The review card
    says so before send, and it learns which case it is from the draft
    response: ownVoice, by the caller's tier, the way send will decide."""

    def _create(self, cfg: dict) -> dict:
        import json
        from unittest import mock

        import api.auth
        import api.voicemail as api_vm
        from voicemail import master as vm_master
        from voicemail import preview as vm_preview

        class _Body:
            async def iter_chunked(self, n):
                yield b"RIFFfake-take"

        class _Req:
            headers: dict = {}
            content = _Body()
            remote = "127.0.0.1"
            transport = None

        class _Station:
            def __init__(self, **kw):
                pass

            async def aclose(self):
                pass

        def _master(raw, mastered, ceiling, sound):
            Path(mastered).write_bytes(b"RIFFmastered")
            return {"seconds": 1.0}

        async def _transcribe(cfg, path):
            return "say hi to danny"

        async def _resolve(station, cfg, transcript, tier):
            return {}

        with mock.patch.object(api_vm, "_draft_gate", lambda r: True), \
                mock.patch.object(api.auth, "caller_tier", lambda r: "open"), \
                mock.patch.object(api_vm.settings_store, "load",
                                  lambda: dict(cfg)), \
                mock.patch.object(api_vm, "StationClient", _Station), \
                mock.patch.object(vm_master, "master", _master), \
                mock.patch.object(vm_preview, "transcribe", _transcribe), \
                mock.patch.object(vm_preview, "resolve", _resolve):
            resp = asyncio.run(api_vm.handle_vm_draft_create(_Req()))
        return json.loads(resp.text)

    def test_own_voice_is_flagged(self):
        data = self._create({"vm_air_backend": "caller-voice"})
        self.assertIs(True, data["ownVoice"])

    def test_the_dj_reading_it_is_not(self):
        self.assertIs(False,
                      self._create({"vm_air_backend": "dj-reads"})["ownVoice"])
        self.assertIs(False, self._create({})["ownVoice"])

    def test_the_card_reads_it(self):
        # The other half: the review card shows the line only on ownVoice.
        from tests.support import REPO

        js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        card = js.split("vmLine('vm-take'")[1].split("vmPaintButtons(")[0]
        self.assertIn("data.ownVoice", card)
        self.assertIn("word('vm_keeps'", card)


class TestASoundbiteIsSentOnce(unittest.TestCase):
    """The draft stays on disk until its delivery ends, many seconds behind the station's
    voice serialiser, and nothing claimed it: a double tap or a client retry in that window
    found the draft again and queued a second delivery, so the clip aired twice
    (review, 2026-12-16)."""

    def _send_twice(self, hold):
        from unittest import mock

        import secrets_store
        from api import voicemail as api_vm
        from voicemail import air as vm_air
        from voicemail import review as vm_review

        delivered = []
        deleted = []

        class Request:
            headers: dict = {}
            remote = "1.2.3.4"
            match_info = {"draft_id": "abc123"}

        class Station:
            def __init__(self, **_kw):
                pass

            async def aclose(self):
                pass

        async def scenario():
            release = asyncio.Event()

            async def deliver(_station, _cfg, draft):
                delivered.append(draft)
                await release.wait()
                return {"ok": True, "backend": "caller-voice", "receipt": "aired"}

            with mock.patch.object(api_vm, "_draft_gate", return_value=True), \
                    mock.patch.object(api_vm, "StationClient", Station), \
                    mock.patch.object(secrets_store, "apply_to_env"), \
                    mock.patch.object(vm_review, "get", return_value={"transcript": "hi"}), \
                    mock.patch.object(vm_review, "delete", deleted.append), \
                    mock.patch.object(vm_air, "deliver", deliver), \
                    mock.patch.object(api_vm.vm_deliver, "hold", hold):
                first = await api_vm.handle_vm_draft_send(Request())
                await asyncio.sleep(0)          # the delivery is now in flight
                second = await api_vm.handle_vm_draft_send(Request())
                release.set()
                await asyncio.gather(*list(api_vm._SEND_TASKS))
                await asyncio.sleep(0)
                return first, second, set(api_vm._SENDING)

        first, second, still_claimed = asyncio.run(scenario())
        return first, second, still_claimed, delivered, deleted

    def test_a_second_tap_does_not_air_it_again(self):
        held = []
        first, second, still, delivered, deleted = self._send_twice(
            lambda *a, **k: held.append((a, k)))
        self.assertEqual(1, len(delivered), "the clip was delivered twice")
        # The same answer both times: from the caller's side it is the same send.
        self.assertEqual((202, 202), (first.status, second.status))
        self.assertEqual(first.body, second.body)
        self.assertEqual(1, len(held))
        self.assertEqual(["abc123"], deleted)
        self.assertEqual(set(), still, "the claim outlived its delivery")

    def test_a_record_that_fails_to_write_still_deletes_the_audio(self):
        # hold() sat bare between the delivery and the delete: when it raised, the
        # caller's voice stayed on disk until the sweep.
        def broken(*_a, **_k):
            raise OSError("disk full")

        with self.assertLogs("callin.voicemail", level="ERROR"):
            _first, _second, still, _delivered, deleted = self._send_twice(broken)
        self.assertEqual(["abc123"], deleted)
        self.assertEqual(set(), still)
