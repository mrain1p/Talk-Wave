"""A call's ledger against a station that is slow or a model that fans out.

The action limit, the duplicate guard and the receipts are all written after
a station await, so they are only as good as what happens DURING one: a
parallel tool group lands in that window, and so does a station that never
answers. Started from the 11-28 quality review (E3, E4); test_music_tools.py
was at its ceiling and this is its own subject.
"""

from __future__ import annotations

import asyncio
import unittest


class TestAParallelGroupCannotOutrunTheLimit(unittest.TestCase):
    """The per-call limit and the duplicate guard both read the ledger before
    the station await, and the ledger is only written after it. A parallel
    group of three requests on a two-action line all passed the check, and
    two copies of one exact track both took a slot (review, 2026-11-28, E3).
    The slot and the id are claimed before the await now.
    """

    class _Station:
        def __init__(self):
            self.queued = []
            self.requests = 0

        async def state(self):
            await asyncio.sleep(0.01)
            return {"upcoming": []}

        async def queue_track(self, track):
            await asyncio.sleep(0.01)
            self.queued.append(track.get("id"))
            return {"ok": True, "queuePosition": 1}

        async def search_library(self, q, offset=0, limit=30):
            return []

        async def submit_request(self, text, name=""):
            self.requests += 1
            await asyncio.sleep(0.01)
            return {}

    def _tools(self, station, limit):
        from call.actions import CallActions
        from call.tools import music
        from call.tools.music import build_library_tools

        orig = music.library_search_needs_mcp
        music.library_search_needs_mcp = lambda: False
        try:
            tools = build_library_tools(
                {"allow_exact_queue": True, "allow_requests": True},
                station, CallActions(limit))
        finally:
            music.library_search_needs_mcp = orig
        return {t.info.name: t for t in tools}

    def test_three_parallel_requests_on_a_two_action_line(self):
        st = self._Station()
        tool = self._tools(st, 2)["subwave_request_song"]

        async def burst():
            return await asyncio.gather(*(tool(request=f"song {i}")
                                          for i in range(3)))

        outs = asyncio.run(burst())
        self.assertEqual(st.requests, 2, "the third went past the limit")
        self.assertEqual(sum("limit for one call" in o for o in outs), 1)

    def test_one_track_twice_in_one_group_takes_one_slot(self):
        st = self._Station()
        tool = self._tools(st, 9)["subwave_queue_track"]

        async def burst():
            return await asyncio.gather(tool(id="t1", title="Africa"),
                                        tool(id="t1", title="Africa"))

        asyncio.run(burst())
        self.assertEqual(st.queued, ["t1"])


class TestAFrozenStationIsNotAQueuedRequest(unittest.TestCase):
    """A /request the station never answered came back as {"unconfirmed":
    True}, which fell through to "Request is in" and spent an action — after
    45 seconds of silence (review, 2026-11-28, E4)."""

    def test_unconfirmed_is_said_as_unknown_and_costs_nothing(self):
        from call.actions import CallActions
        from call.tools import music
        from call.tools.music import build_library_tools

        class _Station:
            async def search_library(self, q, offset=0, limit=30):
                return []

            async def submit_request(self, text, name=""):
                return {"unconfirmed": True}

        actions = CallActions(9)
        orig = music.library_search_needs_mcp
        music.library_search_needs_mcp = lambda: False
        try:
            tools = build_library_tools({"allow_requests": True}, _Station(),
                                        actions)
        finally:
            music.library_search_needs_mcp = orig
        tool = next(t for t in tools if t.info.name == "subwave_request_song")
        out = asyncio.run(tool(request="Africa by Toto"))
        self.assertIn("NOT known", out)
        self.assertNotIn("Request is in", out)
        self.assertEqual(actions.count, 0)

    def test_the_request_slip_does_not_wait_like_a_segment(self):
        import station
        self.assertLess(station.REQUEST_TIMEOUT, station.ACTION_TIMEOUT)
        self.assertLessEqual(station.REQUEST_TIMEOUT, 10.0)
