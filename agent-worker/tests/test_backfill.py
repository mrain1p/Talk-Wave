"""Fixes that shipped without a test, pinned after the fact.

Found by a sweep of the fix commits on 2026-12-16: each class below names the commit whose
behaviour it holds, and each was checked by reverting that fix locally and watching it fail.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import unittest
from unittest import mock

import httpx
from aiohttp import web

import settings as settings_store
from tests.support import AGENT_WORKER, _TempStores


class TestTheAudioJanitorRunsOnAClock(unittest.TestCase):
    """5147019: the TTL sweeps of on-air clips and soundbite drafts were only ever called
    from the write paths, so a clip stranded by a crash stayed on disk until somebody made
    the NEXT on-air call. The janitor sweeps on a clock, and it has to be registered."""

    def test_the_web_app_registers_it(self):
        import token_server
        from api.onair import audio_janitor

        self.assertIn(audio_janitor, list(token_server.build_app().cleanup_ctx))

    def test_one_tick_sweeps_both_and_a_raising_sweep_does_not_end_the_loop(self):
        from api.onair import audio_janitor

        calls = {"chunks": 0, "drafts": 0}

        def broken():
            calls["chunks"] += 1
            raise OSError("disk went away")

        def drafts():
            calls["drafts"] += 1
            return 0

        async def run():
            gen = audio_janitor({})
            await gen.__anext__()
            for _ in range(200):
                if calls["drafts"] >= 2:
                    break
                await asyncio.sleep(0.01)
            await gen.aclose()

        with mock.patch.dict(os.environ, {"AUDIO_JANITOR_INTERVAL": "0.01"}), \
                mock.patch("onair.chunks.sweep", broken), \
                mock.patch("voicemail.review.sweep", drafts):
            asyncio.run(run())
        # Two ticks means the clip sweep's exception did not take the loop with it.
        self.assertGreaterEqual(calls["chunks"], 2)
        self.assertGreaterEqual(calls["drafts"], 2)


class _Ctx:
    def __init__(self):
        self.shutdown = []

    def add_shutdown_callback(self, fn):
        self.shutdown.append(fn)


class _Floor:
    """Answers each take from a script of won/lost."""

    def __init__(self, wins):
        self.wins = list(wins)
        self.takes = 0

    def take(self, why):
        floor = self

        class _Hold:
            async def __aenter__(self):
                floor.takes += 1
                return floor.wins.pop(0) if floor.wins else True

            async def __aexit__(self, *exc):
                return False

        return _Hold()


class TestTheWrapCueRetriesABusyFloor(unittest.TestCase):
    """5215801: measured on both live on-air calls of 2026-08-18, the cue fired zero times.
    Each had a turn in flight at the 30s mark, the single floor.take lost, and the segment
    stopped unannounced. A lost race now retries while more than 6s are left."""

    def _run(self, lefts, floor):
        from call import clocks

        session = mock.MagicMock()
        session.generate_reply = mock.AsyncMock()
        seq = list(lefts)
        relay = mock.MagicMock()
        relay.seconds_left = lambda: seq.pop(0) if seq else 0.0
        real_sleep = asyncio.sleep

        async def instant(_secs):
            await real_sleep(0)

        async def go():
            with mock.patch.object(clocks.asyncio, "sleep", instant):
                clocks.attach_on_air_wrap(_Ctx(), session, relay, floor)
                task = [t for t in asyncio.all_tasks()
                        if t is not asyncio.current_task()][0]
                for _ in range(100):
                    if task.done():
                        break
                    await real_sleep(0)
                done = task.done()
                task.cancel()
                return done

        return asyncio.run(go()), session

    def test_a_lost_race_with_time_left_retries_and_later_wraps(self):
        floor = _Floor([False, False, True])
        done, session = self._run([0.0, 25.0, 20.0, 15.0], floor)
        self.assertTrue(done)
        self.assertEqual(floor.takes, 3)
        session.generate_reply.assert_awaited_once()

    def test_a_window_that_closes_after_being_live_ends_the_watch_unwrapped(self):
        floor = _Floor([])
        done, session = self._run([0.0, 45.0, 40.0, 0.0], floor)
        self.assertTrue(done, "the watcher kept running after the window closed")
        self.assertEqual(floor.takes, 0)
        session.generate_reply.assert_not_awaited()


class TestTheHandBackWaitsForTheGap(_TempStores):
    """008dbd9: the station holds its own talk to the track boundary (#1562) but exempts
    manual lines, which is every line this sidecar sends. The post-call hand-back, and only
    it, now waits for the record to end, up to a ceiling past which the mention is stale."""

    NOW = 1_800_000_000.0

    def _left(self, track):
        import station

        client = station.StationClient(base_url="http://192.0.2.1")

        async def go():
            try:
                with mock.patch.object(client, "now_playing",
                                       mock.AsyncMock(return_value={"nowPlaying": track})), \
                        mock.patch.object(station.time, "time", return_value=self.NOW):
                    return await client.seconds_until_gap()
            finally:
                await client.aclose()

        return asyncio.run(go())

    def test_the_gap_reads_epoch_millis_and_iso_starts_alike(self):
        from datetime import datetime, timezone

        start = self.NOW - 60
        iso = datetime.fromtimestamp(start, timezone.utc).isoformat().replace("+00:00", "Z")
        for started in (start, start * 1000, iso):
            with self.subTest(started=started):
                self.assertAlmostEqual(
                    self._left({"startedAt": started, "duration": 200}), 140.0, places=3)

    def test_a_failed_or_absurd_read_is_no_gap(self):
        self.assertEqual(self._left({"startedAt": self.NOW, "duration": 0}), 0.0)
        self.assertEqual(self._left({"duration": 200}), 0.0)
        self.assertEqual(self._left({"startedAt": self.NOW - 500, "duration": 200}), 0.0)
        self.assertEqual(self._left({"startedAt": self.NOW, "duration": 99999}), 0.0)

    def _wait(self, left):
        import station

        class _Cfg:
            async def talk_between_tracks_only(self):
                return True

            async def aclose(self):
                pass

        client = station.StationClient(base_url="http://192.0.2.1")
        slept = []

        async def nap(secs):
            slept.append(secs)

        async def go():
            try:
                with mock.patch("station_config.StationConfig", _Cfg), \
                        mock.patch.object(client, "seconds_until_gap",
                                          mock.AsyncMock(return_value=left)), \
                        mock.patch.object(station.asyncio, "sleep", nap):
                    await client._wait_for_gap()
            finally:
                await client.aclose()

        asyncio.run(go())
        return slept

    def test_it_holds_under_the_ceiling_and_sends_at_once_past_it(self):
        import station

        self.assertEqual(self._wait(42.0), [42.0])
        self.assertEqual(self._wait(station.StationClient.GAP_WAIT_CEILING_SECS + 1), [])
        self.assertEqual(self._wait(0.0), [])

    def test_dj_say_waits_only_when_asked(self):
        import station

        client = station.StationClient(base_url="http://192.0.2.1")
        ok = httpx.Response(200, json={"spoken": "hi"},
                            request=httpx.Request("POST", "http://192.0.2.1/dj/say"))

        async def go(hold):
            waited = mock.AsyncMock()
            with mock.patch("station_config.admin_credentials", return_value=("u", "p")), \
                    mock.patch.object(client._client, "post", mock.AsyncMock(return_value=ok)), \
                    mock.patch.object(client, "_wait_for_gap", waited), \
                    mock.patch.object(station, "note_aired_by_us"):
                await client.dj_say("hello", hold_for_gap=hold)
            return waited.await_count

        try:
            self.assertEqual(asyncio.run(go(False)), 0)
            self.assertEqual(asyncio.run(go(True)), 1)
        finally:
            asyncio.run(client.aclose())

    def test_the_post_call_hand_back_holds_for_the_gap(self):
        from call import handoff

        said = {}

        class _Station:
            async def dj_say(self, text, **kw):
                said.update(kw, text=text)
                return {"ok": True}

            async def aclose(self):
                pass

        item = lambda role, text: mock.MagicMock(role=role, content=text)  # noqa: E731
        session = mock.MagicMock()
        session.history.items = [item("user", "hi"), item("assistant", "hey"),
                                 item("user", "play Dreams"), item("assistant", "done")]
        cfg = {"callback_enabled": True, "callback_min_turns": 2}
        with mock.patch.object(handoff, "StationClient", _Station), \
                mock.patch("call.providers.stream_reply",
                           mock.AsyncMock(return_value=("Thanks for the call", None))):
            asyncio.run(handoff.send_on_air_callback(session, None, {"name": "DJ"}, cfg))
        self.assertTrue(said.get("hold_for_gap"))

    def test_no_other_sender_holds_for_the_gap(self):
        # A caller mid-conversation cannot be left listening to a record while their own
        # line sits in a queue here; only the hand-back runs after anybody is listening.
        holders = []
        for path in AGENT_WORKER.rglob("*.py"):
            rel = path.relative_to(AGENT_WORKER).as_posix()
            if rel.startswith(("tests/", ".venv")) or rel in ("station.py", "test_sidecar.py"):
                continue
            if re.search(r"hold_for_gap\s*=\s*True", path.read_text(encoding="utf-8")):
                holders.append(rel)
        self.assertEqual(holders, ["call/handoff.py"])


class _Chat:
    def __init__(self, events=(), slow=False):
        self.id = "c1"
        self.events, self.slow = list(events), slow

    async def ask(self, text, emit):
        emit({"type": "done", "text": "SPOKEN REPLY Fleetwood, sure thing"})
        for e in self.events:
            emit(e)
        if self.slow:
            await asyncio.sleep(5)


class _Shelf:
    def __init__(self, chat):
        self.chat = chat

    def sweep(self, cfg):
        pass

    def get_or_open(self, cid, tier, cfg):
        return self.chat


class _Request(dict):
    pass


def _relay_answer(status, body):
    async def relay(request, method, path, payload=None):
        relay.sent = payload
        return web.json_response(body, status=status)
    relay.sent = None
    return relay


class _PlayerCase(_TempStores):
    def _post(self, handler, body, chat=None, relay=None, cfg=None):
        from api import player

        notes = []
        req = _Request(player_tier="guest")
        with mock.patch.object(player, "_door", return_value=None), \
                mock.patch.object(player, "_tier_refusal", return_value=None), \
                mock.patch.object(player, "json_body", mock.AsyncMock(return_value=body)), \
                mock.patch.object(player, "_cors", lambda r, resp: resp), \
                mock.patch.object(player, "_queue_moving"), \
                mock.patch.object(player, "_relay", relay or _relay_answer(200, {})), \
                mock.patch.object(settings_store, "load", return_value=cfg or {}), \
                mock.patch("chat.session.SHELF", _Shelf(chat or _Chat())), \
                mock.patch("call.daylog.note", lambda *a, **k: notes.append((a, k))):
            resp = asyncio.run(handler(req))
        return json.loads(resp.body.decode("utf-8")), resp.text, notes


class TestTheCommandLineAnswersInReceipts(_PlayerCase):
    """16949b1 / cd34c36 / 3ab0603: the operator's command line answers in cards, never in
    the DJ's voice. An unresolved command falls to the station's request box; a refusal
    carries the station's sentence; a slow one says so in `note`, not as the generic
    refusal the strip flashed for a command that merely ran long (2026-09-17)."""

    def _command(self, **kw):
        from api import player

        return self._post(player.handle_player_command, {"text": "play Dreams"}, **kw)

    def test_a_landed_action_is_returned_and_nothing_is_handed_off(self):
        relay = _relay_answer(200, {})
        card = {"type": "action", "icon": "🎵", "label": "Requested", "detail": "Dreams"}
        out, raw, _ = self._command(chat=_Chat([card]), relay=relay)
        self.assertEqual(out["actions"], [{"icon": "🎵", "label": "Requested",
                                           "detail": "Dreams"}])
        self.assertNotIn("fallback", out)
        self.assertIsNone(relay.sent)
        self.assertNotIn("SPOKEN REPLY", raw)

    def test_no_action_hands_off_to_the_request_box_as_one_card(self):
        relay = _relay_answer(200, {"success": True})
        out, raw, _ = self._command(relay=relay)
        self.assertEqual(relay.sent, {"text": "play Dreams"})
        self.assertEqual(out["fallback"], "request")
        self.assertEqual(len(out["actions"]), 1)
        self.assertNotIn("refused", out)
        self.assertNotIn("SPOKEN REPLY", raw)

    def test_a_refusal_carries_the_stations_own_sentence(self):
        relay = _relay_answer(429, {"error": "Requests are temporarily closed."})
        out, raw, _ = self._command(relay=relay)
        self.assertIs(out["refused"], True)
        self.assertEqual(out["note"], "Requests are temporarily closed.")
        self.assertEqual(out["actions"], [])
        self.assertNotIn("SPOKEN REPLY", raw)

    def test_a_timeout_is_a_note_not_a_refusal(self):
        out, raw, _ = self._command(chat=_Chat(slow=True),
                                    cfg={"chat_reply_timeout_secs": 0.05})
        self.assertEqual(out["fallback"], "timeout")
        self.assertTrue(out["note"])
        self.assertNotIn("refused", out)
        self.assertNotIn("SPOKEN REPLY", raw)


class TestNoPlayerRequestWritesItsWordsToTheDayLog(_PlayerCase):
    """Found by this sweep: the command line's request hand-off wrote the typed text into
    the 48h day log the DJ reads back, which /player/request has refused to do since
    e314bdc, and allow_player_commands can open that box to guest and open tiers."""

    SECRET = "zebra-quartz-caller-words"

    def test_neither_request_path_logs_the_body(self):
        from api import player

        for handler in (player.handle_player_request, player.handle_player_command):
            with self.subTest(handler=handler.__name__):
                _, _, notes = self._post(handler, {"text": self.SECRET, "name": "Sam"},
                                         relay=_relay_answer(200, {"success": True}))
                self.assertTrue(notes, "the request left no receipt at all")
                self.assertNotIn(self.SECRET, repr(notes))


class TestTheBlankOptionDescribesTheLayerBeneath(_TempStores):
    """8a7842f: having picked Google, the provider dropdown's blank option read "Default —
    google", a default that does not exist, because it was labelled from the resolved value
    and that includes the operator's own choice. beneath() leaves the stored layer out."""

    def test_a_stored_choice_does_not_show_through(self):
        settings_store.save({"llm_provider": "google", "stt_provider": "deepgram"})
        with mock.patch.dict(os.environ):
            os.environ.pop("LLM_PROVIDER", None)
            os.environ.pop("STT_PROVIDER", None)
            under = settings_store.beneath()
        self.assertEqual(under["llm_provider"], "")
        self.assertEqual(under["stt_provider"], "local")

    def test_the_environment_does(self):
        settings_store.save({"llm_provider": "google"})
        with mock.patch.dict(os.environ, {"LLM_PROVIDER": "openai"}):
            self.assertEqual(settings_store.beneath()["llm_provider"], "openai")


class TestTheBoothLineIsTheDJsTrackCommentary(unittest.TestCase):
    """30ad7c4: the player's IN THE BOOTH panel showed whatever was said last, which on the
    operator's live feed was request banter. The commentary on the record is role dj + kind
    pick; any dj turn stands in only when no pick has words."""

    def test_the_newest_pick_beats_newer_banter(self):
        from api.live import _booth_line

        msgs = [{"role": "dj", "kind": "pick", "text": "A rainy late-night record."},
                {"role": "dj", "kind": "request", "text": "Shout out to Sam!"},
                {"role": "listener", "text": "play more"}]
        self.assertEqual(_booth_line(msgs)["text"], "A rainy late-night record.")

    def test_any_dj_turn_stands_in_when_no_pick_has_words(self):
        from api.live import _booth_line

        msgs = [{"role": "dj", "kind": "pick", "text": "  "},
                {"role": "dj", "kind": "request", "text": "Shout out to Sam!"},
                {"role": "listener", "text": "play more"}]
        self.assertEqual(_booth_line(msgs)["text"], "Shout out to Sam!")
        self.assertIsNone(_booth_line([{"role": "listener", "text": "hi"}]))


class _Stream:
    def __init__(self, chunks):
        self.chunks = list(chunks)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.chunks:
            raise StopAsyncIteration
        return self.chunks.pop(0)

    async def aclose(self):
        pass


def _chunk(content=None, calls=None):
    return mock.MagicMock(delta=mock.MagicMock(content=content, tool_calls=calls))


class TestTheModelCheckTellsReachingAgainFromSilence(_TempStores):
    """f8068a8: three Gemini models scored "replied with nothing" on the follow-up round.
    They were calling the same tools again, and round two threw its tool calls away before
    anyone counted them, a different fault from going quiet with a different fix."""

    def test_tool_calls_and_no_words_in_round_two_is_tools_again(self):
        from api import diagnostics

        call = mock.MagicMock()
        call.name = "request_song"
        rounds = [_Stream([_chunk(calls=[call])]), _Stream([_chunk(calls=[call])])]
        model = mock.MagicMock()
        model.chat = lambda **kw: rounds.pop(0)
        with mock.patch.object(diagnostics, "_write_allowed", return_value=True), \
                mock.patch.object(diagnostics, "json_body", mock.AsyncMock(return_value={})), \
                mock.patch.object(diagnostics, "_cors", lambda r, resp: resp), \
                mock.patch.object(diagnostics, "_credentials_travel_to",
                                  return_value=(True, "")), \
                mock.patch.object(diagnostics, "_a_calls_worth_of_context",
                                  mock.AsyncMock(return_value=("", [], {}))), \
                mock.patch("call.providers.build_llm", return_value=model):
            resp = asyncio.run(diagnostics.handle_test_llm(_Request()))
        self.assertEqual(json.loads(resp.body)["followUp"], "tools-again")


if __name__ == "__main__":
    unittest.main()
