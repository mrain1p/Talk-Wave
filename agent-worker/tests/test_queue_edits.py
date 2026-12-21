"""Editing what plays next: moving a waiting track, pulling the exact row, and ending a song.

SUB/WAVE 1.36 gave the operator's console a queue that can be edited in place (Play next,
one-place moves, a remove that names the row, `subwave-pro#26` S2) and a fade-out press (S7).
Until then a caller's "can mine go on next?" had no honest yes, a cancel by title could take
another caller's copy of the same record, and a skip was a hard cut every listener heard.
"""

from __future__ import annotations

import asyncio
import json
import unittest
from unittest import mock


def _client_over(handler):
    import httpx

    import station as station_mod

    client = station_mod.StationClient(base_url="http://station")
    client._client = httpx.AsyncClient(base_url="http://station",
                                       transport=httpx.MockTransport(handler))
    return client


def _run(handler, method, **kw):
    async def go():
        client = _client_over(handler)
        try:
            with mock.patch("station_config.admin_credentials", return_value=("admin", "pw")):
                return await getattr(client, method)(**kw)
        finally:
            await client.aclose()
    return asyncio.run(go())


class TestAMoveNamesTheRowAndTheOrderItWasReadFrom(unittest.TestCase):
    """POST /dj/queue/move takes `qid`, `to` and `expectRev`, and refuses a stale revision with
    the order now. A station before 1.36 has no route: a capability gap, not a fault."""

    def _move(self, status, body, qid="q1", rev="r1"):
        import httpx

        seen = []

        def handler(request):
            seen.append((request.url.path, json.loads(request.content)))
            return httpx.Response(status, json=body)

        return _run(handler, "move_queued", qid=qid, to="next", expect_rev=rev), seen

    def test_the_press_carries_the_row_the_step_and_the_revision(self):
        got, seen = self._move(200, {"ok": True, "moved": True, "queueRev": "r2", "upcoming": []})
        self.assertEqual([("/dj/queue/move", {"qid": "q1", "to": "next", "expectRev": "r1"})],
                         seen)
        self.assertTrue(got["ok"])
        self.assertTrue(got["moved"])

    def test_a_stale_revision_comes_back_with_the_order_now(self):
        got, _ = self._move(409, {"error": "x", "reason": "queue-changed", "queueRev": "r9",
                                  "upcoming": [{"qid": "q1"}]})
        self.assertFalse(got["ok"])
        self.assertEqual("queue-changed", got["reason"])
        self.assertEqual("r9", got["queueRev"])
        self.assertEqual([{"qid": "q1"}], got["upcoming"])

    def test_committed_is_the_same_too_late_as_the_cancel(self):
        got, _ = self._move(409, {"reason": "committed"})
        self.assertEqual("already-playing", got["reason"])

    def test_an_older_station_says_it_cannot_reorder(self):
        got, _ = self._move(404, {"error": "Not found"})
        self.assertEqual("unsupported", got["reason"])

    def test_no_revision_sends_nothing(self):
        # A /state with no queueRev is a station before 1.36: never a blind edit.
        got, seen = self._move(200, {"ok": True}, rev="")
        self.assertEqual([], seen)
        self.assertEqual("unsupported", got["reason"])


class TestACancelNamesTheRowWhenItCan(unittest.TestCase):
    """A track id is not unique in a shared queue; the row's qid is."""

    def _cancel(self, status, body, qid):
        import httpx

        seen = {}

        def handler(request):
            seen["query"] = dict(request.url.params)
            return httpx.Response(status, json=body)

        return _run(handler, "cancel_queued_track", track_id="t1", qid=qid), seen

    def test_the_qid_rides_the_query(self):
        got, seen = self._cancel(200, {"removed": True}, "q7")
        self.assertEqual({"qid": "q7"}, seen["query"])
        self.assertTrue(got["ok"])

    def test_without_one_it_is_the_bare_remove(self):
        _, seen = self._cancel(200, {"removed": True}, "")
        self.assertEqual({}, seen["query"])

    def test_a_checked_remove_too_late_still_reads_as_too_late(self):
        got, _ = self._cancel(409, {"reason": "committed"}, "q7")
        self.assertEqual("already-playing", got["reason"])
        got, _ = self._cancel(409, {"reason": "already-playing"}, "q7")
        self.assertEqual("already-playing", got["reason"])


class TestASkipFadesBeforeItCuts(unittest.TestCase):
    """POST /dj/fade (SUB/WAVE 1.36, S7) ends the song the way the station's own console does.
    The hard /dj/skip stays the fallback for every station or moment the fade cannot serve."""

    def _skip(self, fade_status, fade_body):
        import httpx

        paths = []

        def handler(request):
            paths.append(request.url.path)
            if request.url.path == "/dj/fade":
                return httpx.Response(fade_status, json=fade_body)
            return httpx.Response(200, json={"ok": True, "next": "queued"})

        return _run(handler, "skip_track", expect_id="t2"), paths

    def test_a_fade_that_starts_is_the_whole_skip(self):
        got, paths = self._skip(200, {"ok": True, "fade": {"durationSec": 4}})
        self.assertEqual(["/dj/fade"], paths)
        self.assertTrue(got["ok"])
        self.assertTrue(got["faded"])

    def test_a_station_without_the_fade_gets_the_hard_skip(self):
        for status, body in ((404, {"error": "Not found"}),
                             (503, {"reason": "mixer-too-old"}),
                             (409, {"reason": "blend-queued"}),
                             (409, {"reason": "nothing-on-air"})):
            got, paths = self._skip(status, body)
            self.assertEqual(["/dj/fade", "/dj/skip"], paths, body)
            self.assertTrue(got["ok"])

    def test_a_song_already_leaving_is_not_cut_twice(self):
        for reason in ("ending", "already-fading"):
            got, paths = self._skip(409, {"reason": reason})
            self.assertEqual(["/dj/fade"], paths)
            self.assertTrue(got["ok"])
            self.assertTrue(got["ending"])

    def test_a_song_that_already_changed_skips_nothing(self):
        got, paths = self._skip(409, {"reason": "track-changed", "error": "moved on"})
        self.assertEqual(["/dj/fade"], paths)
        self.assertFalse(got["ok"])
        self.assertEqual("track-changed", got["reason"])


class _QueueStation:
    def __init__(self, upcoming, answers, rev="r1"):
        self.upcoming, self.answers, self.rev = upcoming, list(answers), rev
        self.moves = []

    async def state(self):
        return {"upcoming": list(self.upcoming), "queueRev": self.rev}

    async def move_queued(self, qid, to, expect_rev):
        self.moves.append((qid, to, expect_rev))
        return self.answers.pop(0)


def _move_tool(station, actions=None):
    from call.actions import CallActions
    from call.tools.reorder import build_reorder_tools

    actions = actions or CallActions(5)
    return build_reorder_tools({"allow_cancel_queue": True}, station, actions)[0], actions


_ROWS = [{"qid": "qa", "subsonic_id": "a", "title": "Someone Else's"},
         {"qid": "qb", "subsonic_id": "b", "title": "Easy"}]


class TestPlayNextOnThePhone(unittest.TestCase):
    """The move tool: the caller's own record by default, a revision that moved first retried
    once, and nothing claimed the station did not do."""

    def test_with_no_name_it_moves_the_record_this_call_queued(self):
        st = _QueueStation(_ROWS, [{"ok": True, "moved": True, "upcoming": list(reversed(_ROWS))}])
        tool, actions = _move_tool(st)
        actions.remember_queued({"id": "b", "title": "Easy"})
        out = asyncio.run(tool())
        self.assertEqual([("qb", "next", "r1")], st.moves)
        self.assertIn("Moved \"Easy\" to the front", out)
        self.assertIn("next up", out)
        self.assertEqual([("move", "\"Easy\" to the front of the queue")], actions.taken)

    def test_a_queue_that_moved_first_is_retried_against_the_order_it_sent(self):
        st = _QueueStation(_ROWS, [
            {"ok": False, "reason": "queue-changed", "queueRev": "r2", "upcoming": _ROWS},
            {"ok": True, "moved": True, "upcoming": _ROWS},
        ])
        tool, _ = _move_tool(st)
        asyncio.run(tool(title="Easy", to="up"))
        self.assertEqual([("qb", "up", "r1"), ("qb", "up", "r2")], st.moves)

    def test_already_there_costs_no_action(self):
        st = _QueueStation(_ROWS, [{"ok": True, "moved": False, "upcoming": _ROWS}])
        tool, actions = _move_tool(st)
        out = asyncio.run(tool(title="Someone Else's"))
        self.assertIn("already there", out)
        self.assertEqual([], actions.taken)

    def test_the_stations_own_pick_is_said_to_stay_put(self):
        st = _QueueStation(_ROWS, [{"ok": False, "reason": "ai-pick", "error": "x"}])
        tool, actions = _move_tool(st)
        out = asyncio.run(tool(title="Easy"))
        self.assertIn("Nothing moved", out)
        self.assertEqual([], actions.taken)

    def test_an_older_station_is_a_card_not_a_claim(self):
        st = _QueueStation([{"subsonic_id": "b", "title": "Easy"}],
                           [{"ok": False, "reason": "unsupported", "error": "x"}], rev="")
        tool, actions = _move_tool(st)
        cards = []
        actions.on_note = cards.append
        out = asyncio.run(tool(title="Easy"))
        self.assertIn("can't reorder", out)
        self.assertEqual([], actions.taken)

    def test_a_name_that_is_not_waiting_moves_nothing(self):
        st = _QueueStation(_ROWS, [])
        tool, _ = _move_tool(st)
        out = asyncio.run(tool(title="Firestone"))
        self.assertEqual([], st.moves)
        self.assertIn("do not say you moved it", out)

    def test_it_rides_the_cancel_switch(self):
        from call.tools.registry import TOOLS

        row = next(t for t in TOOLS if t.name == "subwave_move_in_queue")
        self.assertEqual("allow_cancel_queue", row.gate)


class TestAheadOfMineOffersTheMoveWhenThereIsOne(unittest.TestCase):
    """"Cancel what's ahead of mine" (2026-11-28) still never pulls anything; on a line with
    the move tool the honest answer is to move theirs up instead."""

    def test_the_note_names_the_move_only_when_the_tool_exists(self):
        from call.ahead import Ahead

        off, on = Ahead(), Ahead(can_move=True)
        line = "cancel anything before them"
        self.assertNotIn("subwave_move_in_queue", off.hint_for(line))
        note = on.hint_for(line)
        self.assertIn("subwave_move_in_queue", note)
        self.assertIn("NOT asking you to remove their own picks", note)
