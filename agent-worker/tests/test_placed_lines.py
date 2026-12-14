"""A dedication placed at the change into the caller's own record.

SUB/WAVE 1.36 (#2520): `/dj/say` with `before` (a queued row's qid) waits in
the queue and airs as that track starts. Before it, "play Easy for my mum"
put the shoutout on air at once, minutes ahead of the song it was for.
"""
from __future__ import annotations

import os

os.environ.setdefault("LOG_TO_FILE", "0")

import asyncio
import unittest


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
    """1.36 when rows carry a qid; 1.35 when they don't."""

    def __init__(self, rows=None, refuse: str = ""):
        self.rows = rows if rows is not None else []
        self.refuse = refuse
        self.said = []
        self.modes = []

    async def state(self):
        return {"current": None, "upcoming": list(self.rows)}

    async def dj_say(self, message, mode="styled", kind="callin", before=""):
        self.said.append((message, before))
        self.modes.append(mode)
        if before and self.refuse:
            return {"ok": False, "placement_refused": True,
                    "reason": self.refuse, "error": "nope"}
        if before:
            return {"ok": True, "spoken": message,
                    "placed": {"id": "pl1", "before": before, "durationSec": 6.2}}
        return {"ok": True, "spoken": message}


def _announce(station, queued=None):
    from call.actions import CallActions
    from call.tools.broadcast import build_on_air_tools

    actions, guard = CallActions(5), _Guard()
    actions.last_queued = queued
    built = build_on_air_tools({"allow_announcements": True}, station,
                               actions, guard, guarded=True)
    return {t.info.name: t for t in built}["subwave_dj_announce"], actions, guard


_ROWS = [{"qid": "q-other", "subsonic_id": "t9", "title": "Other"},
         {"qid": "q-easy", "subsonic_id": "t1", "title": "Easy"}]


class TestADedicationWaitsForTheCallersSong(unittest.TestCase):

    def test_it_is_held_for_the_row_this_call_queued(self):
        station = _Station(_ROWS)
        tool, actions, guard = _announce(station, {"id": "t1", "title": "Easy"})
        out = asyncio.run(tool(message="For Mum", before_their_record=True))
        self.assertEqual([("For Mum", "q-easy")], station.said)
        self.assertIn("airs as \"Easy\" starts", out)
        self.assertIn("NOT now", out)
        # Nothing is on air yet, so the floor is NOT held.
        self.assertEqual([], guard.held)
        self.assertEqual(1, actions.count)

    def test_a_held_line_is_read_as_written(self):
        # Live drill, 2026-12-13: styled let the station's writer turn a
        # one-line birthday wish into 28 seconds about the dog and a glovebox.
        station = _Station(_ROWS)
        tool, _, _ = _announce(station, {"id": "t1", "title": "Easy"})
        asyncio.run(tool(message="Happy birthday, Jen!", mode="styled",
                         before_their_record=True))
        self.assertEqual(["raw"], station.modes)

    def test_without_the_flag_it_airs_now_as_ever(self):
        station = _Station(_ROWS)
        tool, _, guard = _announce(station, {"id": "t1", "title": "Easy"})
        asyncio.run(tool(message="Shoutout to Ana"))
        self.assertEqual([("Shoutout to Ana", "")], station.said)
        self.assertEqual(1, len(guard.held))

    def test_a_shoutout_now_is_said_to_air_over_the_record(self):
        # Drill, 2026-12-13: 2 runs of 3 promised it "as the track fades".
        # And no "unless … between tracks" escape: a call's line is a manual
        # trigger, exempt from that window (review, 2026-12-13).
        station = _Station(_ROWS)
        tool, _, _ = _announce(station, None)
        out = asyncio.run(tool(message="Shoutout to Ana"))
        self.assertIn("airs over the record playing now", out)
        self.assertNotIn("between tracks", out)

    def test_a_station_without_qids_is_never_sent_before(self):
        # 1.35 ignores `before` and would air the line at once: the qid's
        # absence on /state is the capability test, so nothing is sent with it.
        station = _Station([{"subsonic_id": "t1", "title": "Easy"}])
        tool, _, _ = _announce(station, {"id": "t1", "title": "Easy"})
        out = asyncio.run(tool(message="For Mum", before_their_record=True))
        self.assertEqual([("For Mum", "")], station.said)
        # The song is still coming: the line airs before it.
        self.assertIn("ahead of your song, not with it", out)

    def test_a_refused_placement_airs_now_and_says_why(self):
        station = _Station(_ROWS, refuse="airing")
        tool, _, guard = _announce(station, {"id": "t1", "title": "Easy"})
        out = asyncio.run(tool(message="For Mum", before_their_record=True))
        self.assertEqual([("For Mum", "q-easy"), ("For Mum", "")], station.said)
        self.assertIn("already started", out)
        self.assertEqual(1, len(guard.held))

    def test_a_second_line_for_the_same_record_is_not_sent(self):
        # Drill, 2026-12-13: "so she'll hear it?" — the DJ reassured, the
        # promise guard read that as an unbacked claim, and a SECOND birthday
        # line was placed before the same song.
        station = _Station(_ROWS)
        tool, actions, _ = _announce(station, {"id": "t1", "title": "Easy"})
        asyncio.run(tool(message="Happy birthday Jen", before_their_record=True))
        out = asyncio.run(tool(message="Happy birthday, Jen!",
                               before_their_record=True))
        self.assertEqual(1, len(station.said))
        self.assertIn("ALREADY held", out)
        self.assertEqual(1, actions.count)

    def test_the_fallback_does_not_read_as_a_refusal(self):
        # The line DID air. A result the shared refusal reader flags makes the
        # live guard nudge the DJ for saying so truthfully.
        import spoken_rules

        station = _Station(_ROWS, refuse="airing")
        tool, _, _ = _announce(station, {"id": "t1", "title": "Easy"})
        out = asyncio.run(tool(message="For Mum", before_their_record=True))
        self.assertIn("over your song", out)
        self.assertFalse(spoken_rules.reads_as_a_refusal(out))

    def test_the_fallback_leads_with_the_dedication(self):
        # gemini-3.1-flash-lite, 2026-12-13: with the miss PREFIXED onto
        # "tell the caller briefly that you're on air for a moment, then
        # stay quiet", it kept the tail and never mentioned the dedication.
        # The must-say leads now, and the generic tail is gone.
        station = _Station(_ROWS, refuse="airing")
        tool, _, _ = _announce(station, {"id": "t1", "title": "Easy"})
        out = asyncio.run(tool(message="For Mum", before_their_record=True))
        self.assertTrue(out.startswith("SAY THIS FIRST"), out)
        self.assertIn("Your dedication is going out right now", out)
        self.assertNotIn("on air for a moment", out)
        self.assertNotIn("airs over the record playing now", out)
        self.assertIn("seconds while it airs", out)

    def test_the_quote_follows_where_the_line_lands(self):
        # Review, 2026-12-13: one fixed "just AHEAD of their song" was false
        # for a song never queued (nothing to be ahead of) and for one
        # already playing (the line goes out over it).
        playing = _Station(_ROWS, refuse="airing")
        tool, _, _ = _announce(playing, {"id": "t1", "title": "Easy"})
        out = asyncio.run(tool(message="For Mum", before_their_record=True))
        self.assertIn("over your song", out)
        self.assertNotIn("ahead of your song", out)

        from call.actions import CallActions
        from call.tools import placed
        from call.tools.broadcast import build_on_air_tools

        orig = placed._RECEIPT_WAITS
        placed._RECEIPT_WAITS = ()
        try:
            built = build_on_air_tools({"allow_announcements": True},
                                       _Station(_ROWS), CallActions(5),
                                       _Guard(), guarded=True)
            tool = {t.info.name: t for t in built}["subwave_dj_announce"]
            out = asyncio.run(tool(message="For Mum", before_their_record=True))
        finally:
            placed._RECEIPT_WAITS = orig
        self.assertIn("Don't tie it to a song", out)
        self.assertNotIn("your song", out.split("Don't tie")[0])

    def test_the_text_line_is_not_told_to_go_quiet(self):
        # Review, 2026-12-13: guarded=False (the chat line) got the phone's
        # "stay quiet for N seconds and come back" — a typed turn can't.
        from call.actions import CallActions
        from call.tools.broadcast import build_on_air_tools

        actions = CallActions(5)
        actions.last_queued = {"id": "t1", "title": "Easy"}
        built = build_on_air_tools({"allow_announcements": True},
                                   _Station(_ROWS, refuse="airing"), actions,
                                   _Guard(), guarded=False)
        tool = {t.info.name: t for t in built}["subwave_dj_announce"]
        out = asyncio.run(tool(message="For Mum", before_their_record=True))
        self.assertIn("HANDED TO THE BOOTH", out)
        self.assertNotIn("stay quiet", out)

    def test_it_waits_for_a_request_sent_in_the_same_turn(self):
        # The model sends the request and the dedication as one parallel
        # group: the line arrives before the receipt says what was queued.
        from call.actions import CallActions
        from call.tools.placed import caller_record_row

        actions = CallActions(5)

        async def both():
            async def receipt():
                await asyncio.sleep(0.01)
                actions.last_queued = {"id": "t1", "title": "Easy"}
            asyncio.get_running_loop().create_task(receipt())
            return await caller_record_row(_Station(_ROWS), actions,
                                           waits=(0.02, 0.02))
        self.assertEqual(("q-easy", "Easy", ""), asyncio.run(both()))

    def test_only_a_new_queue_entry_is_remembered(self):
        # A 'standing' receipt (no position) added nothing; the line must not
        # be placed before a copy someone else queued.
        from call.actions import CallActions

        actions = CallActions(5)
        actions.remember_queued({"id": "t1", "title": "Easy"}, None)
        self.assertIsNone(actions.last_queued)
        actions.remember_queued({"title": "no id"})
        self.assertIsNone(actions.last_queued)
        actions.remember_queued({"id": "t1", "title": "Easy"}, 3)
        self.assertEqual({"id": "t1", "title": "Easy"}, actions.last_queued)

    def test_nothing_queued_by_this_call_is_said_plainly(self):
        from call.actions import CallActions
        from call.tools.placed import caller_record_row

        qid, _, why = asyncio.run(caller_record_row(
            _Station(_ROWS), CallActions(5), waits=()))
        self.assertEqual("", qid)
        self.assertIn("nothing from this call", why)


class TestTheStationClientPlacesALine(unittest.TestCase):
    """`before` reaches the body only when given, and a 409 is a refusal
    with the station's reason, not an exception."""

    def _client(self, status, body):
        import httpx
        from station import StationClient

        seen = {}

        def handler(request):
            import json
            seen["body"] = json.loads(request.content)
            return httpx.Response(status, json=body)

        c = StationClient(base_url="http://station.test")
        c._client = httpx.AsyncClient(base_url="http://station.test/api",
                                      transport=httpx.MockTransport(handler))
        return c, seen

    def _say(self, status, body, before):
        import station_config
        orig = station_config.admin_credentials
        station_config.admin_credentials = lambda: ("admin", "pw")
        try:
            c, seen = self._client(status, body)
            out = asyncio.run(c.dj_say("For Mum", before=before))
        finally:
            station_config.admin_credentials = orig
        return out, seen["body"]

    def test_before_rides_the_body(self):
        out, body = self._say(200, {"ok": True, "spoken": "x",
                                    "placed": {"id": "p", "before": "q1"}}, "q1")
        self.assertEqual("q1", body["before"])
        self.assertTrue(out["ok"])
        self.assertEqual("q1", out["placed"]["before"])

    def test_no_before_no_field(self):
        _, body = self._say(200, {"ok": True, "spoken": "x"}, "")
        self.assertNotIn("before", body)

    def test_a_409_is_a_placement_refusal(self):
        out, _ = self._say(409, {"error": "that track has started",
                                 "reason": "airing"}, "q1")
        self.assertFalse(out["ok"])
        self.assertTrue(out["placement_refused"])
        self.assertEqual("airing", out["reason"])


class TestAQueuedTrackCarriesTheStationsOwnRow(unittest.TestCase):
    """/dj/queue-track airs its body as the track. The model passes a trimmed
    copy of a row it was shown; the live drill (2026-12-13) aired "September
    — undefined" because the artist was left out."""

    ROW = {"id": "0GtO", "title": "September", "artist": "Earth, Wind & Fire",
           "album": "Best of", "duration": 216, "blockedBy": None,
           "likeCount": 3}

    def _queue(self, sent):
        import httpx
        import json
        import station_config
        from station import StationClient

        seen = {}

        def handler(request):
            if request.url.path.endswith("/dj/search"):
                return httpx.Response(200, json={"results": [self.ROW]})
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={"ok": True, "queuePosition": 2})

        async def go():
            c = StationClient(base_url="http://station.test")
            c._client = httpx.AsyncClient(base_url="http://station.test",
                                          transport=httpx.MockTransport(handler))
            await c.search_library("September")
            out = await c.queue_track(sent)
            await c.aclose()
            return out
        orig = station_config.admin_credentials
        station_config.admin_credentials = lambda: ("admin", "pw")
        try:
            asyncio.run(go())
        finally:
            station_config.admin_credentials = orig
        return seen["body"]

    def test_the_artist_comes_from_the_row_not_the_model(self):
        body = self._queue({"id": "0GtO", "title": "September by EWF"})
        self.assertEqual("Earth, Wind & Fire", body["artist"])
        self.assertEqual("September", body["title"])
        self.assertEqual(216, body["duration"])
        self.assertNotIn("likeCount", body)

    def test_an_id_never_read_is_sent_as_given(self):
        body = self._queue({"id": "zzz", "title": "Other", "artist": "X"})
        self.assertEqual({"id": "zzz", "title": "Other", "artist": "X"}, body)


if __name__ == "__main__":
    unittest.main()
