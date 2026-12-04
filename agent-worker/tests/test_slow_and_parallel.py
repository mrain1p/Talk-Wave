"""What happens during an await: a station that is slow, a model that fans
out, a public endpoint asked a thousand questions.

The action limit, the duplicate guard and the receipts are all written after
a station await, so they are only as good as what happens DURING one; the
card's /live build and the key check behind it run on the one event loop,
so a slow read or an expensive hash there is every phone's wait. Started
from the 11-28 quality review (E3, E4, H1, H4) — the modules these would
otherwise join were each at their ceiling, and this is its own subject.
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


class TestJunkKeysCannotHoldTheServerStill(unittest.TestCase):
    """/live is public and reads the tier of whatever X-Call-Key arrives. The
    11-15 verdict cache made a REPEATED junk key free, but a new random key
    was a fresh PBKDF2 per slot on the loop — up to four per request with
    both headers — and nothing paced them (review, 2026-11-28, H1).
    """

    def setUp(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest import mock

        import admin_auth
        from api import auth

        d = tempfile.mkdtemp()
        p = mock.patch.object(admin_auth, "AUTH_PATH", Path(os.path.join(d, "a.json")))
        p.start()
        self.addCleanup(p.stop)
        self.admin_auth, self.auth = admin_auth, auth
        admin_auth.set_password("the-real-password")
        admin_auth.forget_verified()
        auth._tier_hashes.clear()
        self.addCleanup(auth._tier_hashes.clear)
        d = mock.patch.object(admin_auth, "_derive", wraps=admin_auth._derive)
        self.derive = d.start()
        self.addCleanup(d.stop)

    class _Req:
        def __init__(self, ip, **headers):
            self.headers = headers
            self.remote = ip

    def test_a_stream_of_new_keys_from_one_address_is_paced(self):
        for i in range(40):
            self.auth.caller_tier(self._Req("203.0.113.9", **{
                "X-Call-Key": f"junk-{i}", "X-Admin-Key": f"junk-{i}"}))
        per = self.auth._TIER_HASHES_PER_IP
        # One question per key (the two headers carried the same one), and
        # at most `per` new questions; each asks the admin slot once.
        self.assertLessEqual(self.derive.call_count, per)

    def test_a_signed_in_key_is_still_answered_while_the_pace_is_spent(self):
        self.assertTrue(self.admin_auth.verify("the-real-password"))
        for i in range(40):
            self.auth.caller_tier(self._Req("203.0.113.9",
                                            **{"X-Call-Key": f"junk-{i}"}))
        tier = self.auth.caller_tier(self._Req(
            "203.0.113.9", **{"X-Admin-Key": "the-real-password"}))
        self.assertEqual(tier, "admin", "a cached verdict was throttled")

    def test_one_address_does_not_spend_another_s_pace(self):
        for i in range(10):
            self.auth.caller_tier(self._Req("203.0.113.9",
                                            **{"X-Call-Key": f"junk-{i}"}))
        tier = self.auth.caller_tier(self._Req(
            "198.51.100.4", **{"X-Admin-Key": "the-real-password"}))
        self.assertEqual(tier, "admin")


class TestASlowStationIsNotTheSumOfItsReads(unittest.TestCase):
    """The /live build read the station one call after another under the
    build lock, so a station slow at each read made every card wait for the
    sum; and the 3s quick window rebuilt hardest exactly when the station
    was down (review, 2026-11-28, H4)."""

    def test_the_card_reads_go_out_together(self):
        import inspect

        from api import live
        src = inspect.getsource(live._build_live)
        self.assertIn("asyncio.gather(", src)
        head = src[:src.index("asyncio.gather(")]
        for read in ("station.health()", "station.now_playing()",
                     "station.state()", "station.session_feed()"):
            self.assertNotIn(f"await {read}", head + src, read)

    def test_the_quick_window_closes_while_the_station_is_down(self):
        from api import live_cache as lc

        saved = dict(lc._live_cache)
        self.addCleanup(lambda: (lc._live_cache.clear(),
                                 lc._live_cache.update(saved)))
        lc._live_cache.update({"at": 100.0, "quick_until": 200.0,
                               "data": {"reachable": True}})
        self.assertEqual(lc.live_ttl(150.0), lc._LIVE_QUICK_TTL)
        lc._live_cache["data"] = {"reachable": False}
        self.assertEqual(lc.live_ttl(150.0), lc._LIVE_TTL)
        lc._live_cache["quick_until"] = 0.0
        self.assertEqual(lc.live_ttl(150.0), lc._LIVE_TTL)


class TestLyricsAnswerForTheRecordTheyAreFor(unittest.TestCase):
    """/player/lyrics took its stamp before the read, started a station read
    per tab that missed, kept a read a track change had overtaken, and never
    said which record its words were for (review, 2026-11-28, B11/H5/H6)."""

    class _Req(dict):
        headers: dict = {}

    def setUp(self):
        from api import live_cache, player

        self.player, self.lc = player, live_cache
        saved = dict(live_cache._lyrics_cache)
        door = player._door
        player._door = lambda request, *a, **k: None
        live_cache._lyrics_cache.update(data=None, at=0.0, gen=0)

        def restore():
            player._door = door
            live_cache._lyrics_cache.clear()
            live_cache._lyrics_cache.update(saved)
            player._lyrics_flight["task"] = None
        self.addCleanup(restore)

    def _station(self, lyrics, on_air=None, during=None, delay=0.02):
        calls = []

        class _St:
            async def now_playing(self):
                return {"nowPlaying": on_air or {"title": "Dreams",
                                                  "subsonic_id": "s1"},
                        "stream": {"bufferSeconds": 0}}

            async def _lyrics_read(self):
                calls.append(1)
                await asyncio.sleep(delay)
                if during:
                    during()
                return lyrics

            async def aclose(self):
                pass

        return _St, calls

    def _ask(self, st, n=1):
        import json
        from unittest import mock

        async def go():
            return await asyncio.gather(*(
                self.player.handle_player_lyrics(self._Req()) for _ in range(n)))

        with mock.patch("station.StationClient", st):
            resps = asyncio.run(go())
        return [json.loads(r.body.decode("utf-8")) for r in resps]

    WORDS = {"songId": "s1", "lines": [{"startMs": None, "text": "words"}]}

    def test_tabs_that_miss_together_share_one_read(self):
        st, calls = self._station(self.WORDS)
        outs = self._ask(st, n=4)
        self.assertEqual(len(calls), 1)
        self.assertTrue(all(o["lines"] for o in outs))

    def test_the_answer_names_its_record(self):
        st, _ = self._station(self.WORDS)
        self.assertEqual(self._ask(st)[0]["title"], "Dreams")

    def test_words_for_a_song_no_longer_on_air_are_asked_again(self):
        st, _ = self._station({"songId": "s0", "lines": [
            {"startMs": None, "text": "the last record"}]})
        d = self._ask(st)[0]
        self.assertEqual(d["lines"], [])
        self.assertTrue(d["pending"])

    def test_a_read_overtaken_by_a_track_change_is_not_kept(self):
        def track_play():
            self.lc._lyrics_cache["data"] = None
            self.lc._lyrics_cache["gen"] = self.lc._lyrics_cache.get("gen", 0) + 1

        st, _ = self._station(self.WORDS, during=track_play)
        self._ask(st)
        self.assertIsNone(self.lc._lyrics_cache["data"],
                          "the old record's words were held for the new one")

    def test_the_hold_starts_when_the_answer_arrives(self):
        import time
        st, _ = self._station(self.WORDS, delay=0.2)
        before = time.time()
        self._ask(st)
        self.assertGreaterEqual(self.lc._lyrics_cache["at"], before + 0.15)

    def test_the_card_checks_the_record_and_asks_again_after_a_failure(self):
        from tests.support import REPO
        js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        body = js[js.index("async function fetchLyrics"):]
        body = body[:body.index("function paintLyrics")]
        self.assertIn("got.title !== forTitle", body)
        self.assertIn("failed ||", body)


class TestATextMessageReadsTheStationsConfigOnce(unittest.TestCase):
    """Each of the prompt's three station-config helpers opened its own
    StationConfig, so a text message read /settings two or three times, with
    none of the failed-read memory shared: a station down for a minute cost
    every message three timeouts (review, 2026-11-28, E5)."""

    def test_one_config_serves_the_whole_build(self):
        from unittest import mock

        import brain
        from tests.test_brain import TestThePreviewShowsTheSamePromptTheCallGets as T

        made = []

        class _Counted(T._FakeConfig):
            def __init__(self, *a, **kw):
                made.append(self)

            async def music_lean(self, pid):
                return ""

            async def also_speaks(self, pid):
                return []

        import settings as settings_store
        with mock.patch.object(settings_store, "load",
                               return_value={"allow_skills": "open"}), \
                mock.patch("station_config.StationConfig", _Counted):
            asyncio.run(brain.build_system_prompt(
                T._FakeStation(), {"id": "p_cliff", "name": "Cliff"}))
        self.assertEqual(len(made), 1, f"{len(made)} configs for one prompt")
