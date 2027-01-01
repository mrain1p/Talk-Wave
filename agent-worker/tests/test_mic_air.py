"""A call on the station's live mic: the stream, the handover between the two processes, the
relay's choice of door, and the one press that sets it up.

SUB/WAVE 1.37's live mic (S20) is the station's own door for a voice on air. Until this the
only way a call reached the air was the mixer's telnet, a door the station never offered.
Nothing here opens a socket: the station is a fake, the mic a recorder.
"""

from __future__ import annotations

import asyncio
import io
import math
import os
import struct
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest import mock

import secrets_store
import settings as settings_store
from onair import chunks, micpath, micspool, oggopus
from onair import relay as relay_mod
from tests.support import _TempStores


def _tone_wav(path: Path, secs: float = 0.2, rate: int = 24_000) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(
            struct.pack("<h", int(9000 * math.sin(2 * math.pi * 440 * i / rate)))
            for i in range(int(secs * rate))))
    return path


class _Store(_TempStores):
    """The on-air store in a temp dir, and the secrets store with it."""

    def setUp(self):
        super().setUp()
        self._air = tempfile.TemporaryDirectory()
        self._old_dir = chunks.SERVE_DIR
        chunks.SERVE_DIR = Path(self._air.name) / "onair"
        self._forget_token()
        self.addCleanup(self._put_back)

    @staticmethod
    def _forget_token():
        # A saved secret is pushed into the environment, and the store reads the
        # environment when nothing is stored: one test's pairing must not be the next one's.
        os.environ.pop("SUBWAVE_MIC_TOKEN", None)
        secrets_store._overridden.pop("SUBWAVE_MIC_TOKEN", None)

    def _put_back(self):
        chunks.SERVE_DIR = self._old_dir
        self._forget_token()
        self._air.cleanup()

    def clip(self, name: str = "c.wav", secs: float = 0.2) -> Path:
        return _tone_wav(Path(self._air.name) / name, secs)


class TestTheMicStreamIsRealOggOpus(unittest.TestCase):
    """The station relays our pages straight into its mixer, so a page that is not valid Ogg
    is a mic the mixer drops with no word back."""

    def test_a_decoder_reads_back_what_was_fed(self):
        import av

        stream = oggopus.OpusOggStream()
        data = stream.headers()
        for _ in range(50):
            data += stream.feed(oggopus.SILENCE)
        decoded = av.open(io.BytesIO(data))
        audio = decoded.streams.audio[0]
        self.assertEqual("opus", audio.codec_context.name)
        samples = sum(f.samples for f in decoded.decode(audio))
        # A second of frames, less the encoder's lookahead and the frame it still holds.
        self.assertGreater(samples, 40 * oggopus.FRAME_SAMPLES)

    def test_every_page_carries_a_checksum_the_reader_would_accept(self):
        packet = b"x" * 300
        page = oggopus.page(packet, serial=7, seq=3, granule=960)
        self.assertEqual(b"OggS", page[:4])
        self.assertEqual(oggopus._crc(page[:22] + bytes(4) + page[26:]),
                         struct.unpack("<I", page[22:26])[0])
        self.assertTrue(page.endswith(packet))

    def test_a_clip_at_any_rate_becomes_whole_frames_at_the_mics_rate(self):
        with tempfile.TemporaryDirectory() as tmp:
            pcm = oggopus.pcm48k_from_wav(_tone_wav(Path(tmp) / "c.wav", 0.25, 24_000))
        self.assertEqual(0, len(pcm) % oggopus.FRAME_BYTES)
        self.assertAlmostEqual(0.25, len(pcm) / 2 / oggopus.RATE, delta=0.03)


class TestTheHandoverBetweenTheTwoProcesses(_Store):
    """The worker hands turns over through data/ and the web process plays them: a clip is
    only ever seen whole, in order, and nothing of a caller's voice outlives the break."""

    def test_turns_come_out_in_the_order_they_went_in(self):
        self.assertTrue(micspool.begin("room-1", start="fade", budget_secs=120))
        self.assertEqual(["room-1"], micspool.sessions())
        self.assertEqual("fade", micspool.session("room-1")["start"])
        for seq in (1, 2):
            self.assertTrue(micspool.add("room-1", self.clip(f"{seq}.wav"), "caller", 0.2, seq))
        first = micspool.next_clip("room-1", 0)
        self.assertEqual(1, first["seq"])
        self.assertTrue(first["wav"].is_file())
        self.assertEqual(2, micspool.next_clip("room-1", 1)["seq"])
        self.assertIsNone(micspool.next_clip("room-1", 2))

    def test_a_closed_session_leaves_a_verdict_and_no_voice(self):
        micspool.begin("room-1", start="change", budget_secs=60)
        micspool.add("room-1", self.clip(), "caller", 0.2, 1)
        micspool.finish("room-1", "the call ended", aired=1)
        self.assertEqual([], micspool.sessions())
        self.assertEqual("the call ended", micspool.status("room-1")["reason"])
        self.assertEqual([], list((micspool.root() / "room-1").glob("*.wav")))

    def test_a_room_name_cannot_walk_out_of_the_store(self):
        micspool.begin("../../etc", start="change", budget_secs=60)
        self.assertTrue(all(micspool.root() in p.parents for p in micspool.root().iterdir()))


class _MicStation:
    def __init__(self, mic=None):
        self.mic = {"enabled": True, "limitSec": 300, "state": "idle"} if mic is None else mic
        self.says = []

    async def mic_status(self):
        return self.mic

    async def dj_say(self, instruction, mode="styled", kind="callin"):
        self.says.append(instruction)
        return {"ok": True}


class TestWhichDoorACallTakes(_Store):
    """Automatic takes the mic only when all three facts hold, and says which one does not."""

    def _choose(self, station, **cfg):
        return asyncio.run(micpath.choose(station, cfg, "room-1", 300.0))

    def test_an_unpaired_line_keeps_the_path_it_always_had(self):
        path, why = self._choose(_MicStation())
        self.assertIsNone(path)
        self.assertIn("not paired", why)

    def test_a_paired_line_with_the_mic_on_takes_the_mic(self):
        secrets_store.save({"subwave_mic_token": "tok"})
        path, _ = self._choose(_MicStation(), on_air_mic_start="fade")
        self.assertEqual("fade", path.start)
        # The station ends a break at its limit, so ours stops short of it.
        self.assertEqual(300 - micpath.LIMIT_MARGIN_SECS, path.window)

    def test_each_missing_fact_is_named(self):
        secrets_store.save({"subwave_mic_token": "tok"})
        for mic, said in (({"enabled": False, "limitSec": 180}, "switched off"),
                          ({"unsupported": True}, "no live mic"),
                          ({}, "could not be read"),
                          ({"enabled": True, "state": "open"}, "somebody else")):
            path, why = self._choose(_MicStation(mic))
            self.assertIsNone(path)
            self.assertIn(said, why)

    def test_a_call_over_the_song_needs_a_station_that_can_do_it(self):
        # SUB/WAVE 1.39's talk-over. A station without it must not get a break that stops
        # the music instead: the operator asked for the call over the record (2026-12-21).
        secrets_store.save({"subwave_mic_token": "tok"})
        mic = {"enabled": True, "limitSec": 300, "state": "idle"}
        path, why = self._choose(_MicStation(mic), on_air_mic_start="over")
        self.assertIsNone(path)
        self.assertIn("over the music", why)
        path, _ = self._choose(_MicStation({**mic, "talkOver": True}),
                               on_air_mic_start="over", on_air_mic_duck="deep")
        self.assertEqual(("over", "deep", False), (path.start, path.depth, path.bed))
        self.assertEqual("", path.wait_note(False))
        self.assertEqual("normal", micpath.depth_of({"on_air_mic_duck": "0.5"}))
        self.assertEqual("change", settings_store.FIELDS["on_air_mic_start"][1])

    def test_the_mixer_setting_never_asks_the_station(self):
        secrets_store.save({"subwave_mic_token": "tok"})
        path, _ = self._choose(None, on_air_path="mixer")
        self.assertIsNone(path)

    def test_the_station_limit_caps_the_window(self):
        secrets_store.save({"subwave_mic_token": "tok"})
        path, _ = self._choose(_MicStation({"enabled": True, "limitSec": 180, "state": "idle"}))
        self.assertEqual(177.0, path.window)
        self.assertTrue(path.fits(170))
        path.sent_secs = 170
        self.assertFalse(path.fits(10))


class _Record:
    def __init__(self):
        self.tools, self.problems = [], []

    def tool(self, name, result=""):
        self.tools.append(result)

    def problem(self, what):
        self.problems.append(what)


class TestACallAirsThroughTheMic(_Store):
    """The relay keeps deciding what airs; only the last step changes. No spoken intro or
    outro on this path, and a hangup leaves the turns to play out behind it."""

    def setUp(self):
        super().setUp()
        secrets_store.save({"subwave_mic_token": "tok"})
        old = settings_store.load
        settings_store.load = lambda: {"allow_on_air": "open"}
        self.addCleanup(lambda: setattr(settings_store, "load", old))
        # The streamer is another process; here its answer is written by hand.
        patch = mock.patch.object(micpath, "ARM_WAIT_SECS", 0.0)
        patch.start()
        self.addCleanup(patch.stop)

    def _relay(self, station=None, **cfg):
        self.station, self.record = station or _MicStation(), _Record()
        return relay_mod.CallRelay(self.station, cfg, room="room-1", tier="open",
                                   record=self.record)

    def test_live_turns_go_to_the_session_and_the_station_dj_says_nothing(self):
        async def run():
            r = self._relay(on_air_delay_secs=30)
            self.assertTrue(await r.open())
            await r.feed(self.clip("a.wav"), "dj", 0.2)
            await r.feed(self.clip("b.wav"), "caller", 0.2)
            await r.close("the call ended")
        asyncio.run(run())
        self.assertEqual([], self.station.says)
        self.assertEqual("change", micspool.session("room-1")["start"])
        self.assertEqual([1, 2], [micspool.next_clip("room-1", n)["seq"] for n in (0, 1)])
        self.assertTrue(micspool.ended("room-1"))
        self.assertFalse(micspool.killed("room-1"))
        self.assertTrue(any("mic armed" in t for t in self.record.tools))

    def test_a_taped_call_asks_for_the_mic_only_at_hangup(self):
        async def run():
            r = self._relay(on_air_call_mode="after")
            await r.open()
            await r.feed(self.clip("a.wav"), "caller", 0.2)
            self.assertEqual([], micspool.sessions())
            await r.close("the call ended")
        asyncio.run(run())
        self.assertEqual(1, micspool.next_clip("room-1", 0)["seq"])
        self.assertTrue(micspool.ended("room-1"))

    def test_a_dump_stops_the_break_instead_of_letting_it_play_out(self):
        async def run():
            r = self._relay()
            await r.open()
            await r.feed(self.clip("a.wav"), "caller", 0.2)
            await r.feed(self.clip("b.wav"), "dj", 0.2)
            await r.dump()
        asyncio.run(run())
        self.assertTrue(micspool.killed("room-1"))

    def test_a_mic_that_closed_under_the_call_takes_it_off_air_with_the_reason(self):
        async def run():
            r = self._relay()
            await r.open()
            await r.feed(self.clip("a.wav"), "caller", 0.2)
            micspool.write_status("room-1", state="closed",
                                  reason="the station's mic limit ran out")
            await r.feed(self.clip("b.wav"), "dj", 0.2)
            return r
        r = asyncio.run(run())
        self.assertFalse(r.active)
        self.assertTrue(any("mic limit ran out" in t for t in self.record.tools))

    def test_a_paired_line_that_falls_back_says_why_in_the_record(self):
        # Found on air, 2026-12-21: Automatic skipped the mic once and the call went out over
        # the mixer with no word of it anywhere.
        async def run():
            r = self._relay(_MicStation({"enabled": True, "limitSec": 300, "state": "open"}))
            await r.open()
        asyncio.run(run())
        self.assertTrue(any("mic was not used (somebody else" in t for t in self.record.tools))

    def test_a_line_set_to_the_mic_alone_stays_off_air_rather_than_use_the_mixer(self):
        async def run():
            r = self._relay(_MicStation({"enabled": False, "limitSec": 180}),
                            on_air_path="mic")
            return await r.open()
        self.assertFalse(asyncio.run(run()))
        self.assertTrue(any("switched off" in p for p in self.record.problems))


class _FakeWs:
    def __init__(self):
        self.sent = []

    async def send_bytes(self, data):
        self.sent.append(bytes(data))


class TestTheStreamerPlaysTheTurnsAndStops(_Store):
    """The web process's half: every turn, in order, then the close — and the three ways a
    break ends early."""

    def _stream(self, budget=30.0, state="open", prepare=None):
        from api import mic_air

        micspool.begin("room-1", start="change", budget_secs=budget)
        micspool.add("room-1", self.clip("a.wav", 0.1), "caller", 0.1, 1)
        micspool.add("room-1", self.clip("b.wav", 0.1), "dj", 0.1, 2)
        if prepare:
            prepare()
        mic = mic_air._Mic(_FakeWs())
        mic.state = state
        with mock.patch.object(mic_air, "LEAD_SECS", 60.0):      # no real-time pacing here
            why, seq, aired = asyncio.run(mic_air._stream("room-1", mic, budget))
        return why, seq, aired, mic.ws.sent

    def test_both_turns_air_and_the_end_closes_it(self):
        why, seq, aired, sent = self._stream(prepare=lambda: micspool.end("room-1"))
        self.assertEqual("the call ended", why)
        self.assertEqual(2, seq)
        self.assertAlmostEqual(0.2, aired, delta=0.05)
        self.assertTrue(sent[0].startswith(b"OggS"))
        self.assertIn(b"OpusHead", sent[0])
        self.assertGreater(len(sent), 10)

    def test_a_kill_stops_it_mid_break(self):
        why, _, _, _ = self._stream(prepare=lambda: micspool.kill("room-1"))
        self.assertEqual("pulled off air", why)

    def test_the_budget_ends_a_break_that_would_run_on(self):
        why, _, aired, _ = self._stream(budget=0.1)
        self.assertEqual("the on-air window closed", why)
        self.assertLessEqual(aired, 1.1)

    def test_the_stations_own_close_is_reported_in_its_words(self):
        from api import mic_air

        micspool.begin("room-1", start="change", budget_secs=30)
        mic = mic_air._Mic(_FakeWs())
        mic.state, mic.reason = "closed", "limit"
        why, _, _ = asyncio.run(mic_air._stream("room-1", mic, 30.0))
        self.assertIn("limit ran out", why)

    def test_the_mic_address_follows_the_station_address(self):
        from api import mic_air

        for base, want in (("http://192.168.1.10:7700", "ws://192.168.1.10:7700/dj/mic"),
                           ("https://radio.example/api", "wss://radio.example/api/dj/mic")):
            with mock.patch.object(settings_store, "station_base_url", lambda b=base: b):
                self.assertEqual(want, mic_air.mic_ws_url())


class _SetupStation:
    def __init__(self, mic):
        self.mic, self.calls = dict(mic), []

    async def mic_status(self):
        return dict(self.mic)

    async def pair_for_mic(self, name="Talk Wave"):
        self.calls.append("pair")
        return {"ok": True, "token": "paired-token", "id": "t1"}

    async def set_mic_limit(self, seconds):
        self.calls.append(("limit", seconds))
        self.mic["limitSec"] = seconds
        return {"ok": True}

    async def aclose(self):
        pass


class TestOnePressSetsTheMicUp(_Store):
    """The press pairs and raises the station's limit to five minutes, and never switches the
    mic on: that rebuilds the station's mixer and is the operator's."""

    def _press(self, mic):
        from api import mic_setup
        from tests.support import _FakeRequest

        st = _SetupStation(mic)
        with mock.patch.object(mic_setup, "StationClient", lambda: st), \
                mock.patch.object(mic_setup, "_write_allowed", lambda r: True), \
                mock.patch("station_config.has_admin", lambda: True):
            resp = asyncio.run(mic_setup.handle_station_mic_setup(_FakeRequest()))
        import json

        return st, json.loads(resp.body)

    def test_it_pairs_stores_the_token_and_raises_the_limit(self):
        st, got = self._press({"enabled": False, "limitSec": 180, "state": "idle"})
        self.assertEqual(["pair", ("limit", 300)], st.calls)
        self.assertEqual("paired-token", secrets_store.get("subwave_mic_token"))
        self.assertTrue(got["paired"])
        self.assertFalse(got["ready"])
        self.assertIn("Switch the live mic on", got["left"])
        self.assertNotIn("paired-token", str(got))

    def test_a_second_press_changes_nothing(self):
        secrets_store.save({"subwave_mic_token": "kept"})
        st, got = self._press({"enabled": True, "limitSec": 420, "state": "idle"})
        self.assertEqual([], st.calls)
        self.assertEqual("kept", secrets_store.get("subwave_mic_token"))
        self.assertTrue(got["ready"])

    def test_the_window_and_the_limit_it_sets_are_the_same_number(self):
        from api import mic_setup

        self.assertEqual(mic_setup.MIC_LIMIT_SECS, settings_store.FIELDS["on_air_max_seconds"][1])
        self.assertEqual(float(mic_setup.MIC_LIMIT_SECS), relay_mod.on_air_window_secs({}))


class TestAWholeBreakAgainstAStandInMic(_Store):
    """The conversation with the station's socket, start to finish, on loopback: the token on
    the upgrade, the arm, the open, audio that starts with the stream's own headers, the close.
    The stand-in speaks routes/mic.ts's messages (SUB/WAVE 1.38)."""

    def _run(self, refuse: str = "", start: str = "change", speech: int = 0,
             lead: float = 0.0, clip_secs: float = 0.3, **ask):
        from aiohttp import WSMsgType, web

        from api import mic_air

        seen = {"auth": "", "audio": b"", "text": [], "said": [], "arms": [], "threads": {}}

        async def mic(request):
            seen["auth"] = request.headers.get("Authorization", "")
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            await ws.send_json({"type": "state", "enabled": True, "state": "idle"})
            async for msg in ws:
                if msg.type == WSMsgType.BINARY:
                    seen["audio"] += msg.data
                    continue
                kind = msg.json().get("type")
                seen["text"].append(kind)
                if kind == "arm":
                    seen["arms"].append(msg.json())
                if kind == "arm" and len(seen["arms"]) <= speech:
                    await ws.send_json({"type": "state", "state": "closed", "reason": "speech"})
                elif kind == "arm" and msg.json().get("over") and not refuse:
                    await ws.send_json({"type": "state", "state": "open", "over": True})
                elif kind == "arm" and refuse:
                    await ws.send_json({"type": "state", "state": "closed", "reason": refuse})
                elif kind == "arm":
                    await ws.send_json({"type": "state", "state": "armed", "before": "Easy"})
                    await asyncio.sleep(0.05)
                    await ws.send_json({"type": "state", "state": "open",
                                        "until": "2030-01-01T00:00:00Z"})
                elif kind == "close":
                    await ws.send_json({"type": "state", "state": "closed", "reason": "closed"})
            return ws

        async def go():
            app = web.Application()
            app.router.add_get("/dj/mic", mic)
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            port = site._server.sockets[0].getsockname()[1]
            try:
                async def says(text):
                    seen["said"].append((text, list(seen["text"])))
                    seen["threads"][text] = threading.current_thread() is threading.main_thread()
                    return True

                with mock.patch.object(mic_air, "mic_ws_url",
                                       lambda: f"ws://127.0.0.1:{port}/dj/mic"), \
                        mock.patch.object(mic_air, "_station_says", says), \
                        mock.patch.object(mic_air, "_voice_done", mock.AsyncMock(return_value=lead)), \
                        mock.patch.object(mic_air, "SPEECH_RETRY_SECS", 0.01), \
                        mock.patch.object(mic_air, "mic_ready",
                                          mock.AsyncMock(return_value={"limit": 300})):
                    await asyncio.wait_for(mic_air.air("room-1"), 20)
            finally:
                await runner.cleanup()

        secrets_store.save({"subwave_mic_token": "tok-123"})
        micspool.begin("room-1", start=start, budget_secs=60, **ask)
        micspool.add("room-1", self.clip("a.wav", clip_secs), "caller", clip_secs, 1)
        micspool.end("room-1")
        asyncio.run(go())
        return seen, micspool.status("room-1")

    def test_a_faded_break_is_introduced_before_the_mic_is_asked_for(self):
        # The fade would cut the DJ's line, and a mic armed first could open under it.
        seen, _ = self._run(start="fade", intro="say hello", outro="say thanks")
        self.assertEqual(("say hello", []), seen["said"][0])
        self.assertEqual(("say thanks", ["arm", "close"]), seen["said"][-1])

    def test_a_break_that_waits_is_teased_once_the_mic_is_armed(self):
        seen, _ = self._run(start="change", intro="coming up", outro="say thanks")
        self.assertEqual(["coming up", "say thanks"], [s for s, _ in seen["said"]])
        self.assertIn("arm", seen["said"][0][1])

    def test_a_call_over_the_song_asks_for_the_depth_and_opens_at_once(self):
        seen, status = self._run(start="over", depth="light", intro="say hello", outro="thanks")
        self.assertEqual([{"type": "arm", "over": True, "depth": "light"}], seen["arms"])
        # The intro first: a talk-over asked for under the station's voice is refused.
        self.assertEqual(("say hello", []), seen["said"][0])
        self.assertEqual("the call ended", status["reason"])
        self.assertEqual(1, status["aired"])

    def test_a_station_dj_still_talking_is_waited_out_not_taken_as_a_no(self):
        seen, status = self._run(start="over", speech=2)
        self.assertEqual(3, len(seen["arms"]))
        self.assertEqual(1, status["aired"])

    def test_each_refusal_of_a_talk_over_is_said_in_words(self):
        for refuse, said in (("break", "talk break"), ("mixer", "over the music")):
            _, status = self._run(refuse=refuse, start="over")
            self.assertIn(said, status["reason"])
        _, status = self._run(start="over", speech=99)
        self.assertIn("DJ was talking", status["reason"])

    def test_the_thank_you_is_asked_for_before_the_last_word_when_the_station_is_slow(self):
        # 26 s of bare song sat between a call's last word and the DJ's thanks on the first
        # real call over a song (2026-12-30): the ask went out only after the mic had closed,
        # and the station takes that long to get a line on air.
        # A call long enough to ask from inside of: the ask runs on a thread of its own, and on
        # a busy machine that thread could start after a 0.3 s call was already over, which
        # blocked the 1.0.19 commit on a suite that was green minutes before.
        seen, _ = self._run(start="over", intro="say hello", outro="thanks", lead=20.0,
                            clip_secs=3.0)
        said = [s for s, _ in seen["said"]]
        self.assertEqual(1, said.count("thanks"))
        self.assertNotIn("close", dict(seen["said"])["thanks"])
        # And not on the loop that is streaming: asked there it held the audio still past the
        # station's 300 ms, and the mic closed with the call's last seconds unplayed.
        self.assertFalse(seen["threads"]["thanks"])
        # No measured lead: asked at the close, as it always was.
        seen, _ = self._run(start="over", intro="say hello", outro="thanks")
        self.assertIn("close", dict(seen["said"])["thanks"])

    def test_a_plain_arm_still_carries_nothing_extra(self):
        seen, _ = self._run()
        self.assertEqual([{"type": "arm"}], seen["arms"])

    def test_a_refused_mic_gets_no_thank_you_to_nobody(self):
        seen, _ = self._run(refuse="mixer", start="change", intro="coming up", outro="thanks")
        self.assertNotIn("thanks", [s for s, _ in seen["said"]])

    def test_the_turn_airs_and_the_mic_is_handed_back(self):
        seen, status = self._run()
        self.assertEqual("Bearer tok-123", seen["auth"])
        self.assertEqual(["arm", "close"], seen["text"])
        self.assertTrue(seen["audio"].startswith(b"OggS"))
        self.assertIn(b"OpusHead", seen["audio"][:80])
        self.assertEqual("closed", status["state"])
        self.assertEqual("the call ended", status["reason"])
        self.assertEqual(1, status["aired"])
        self.assertEqual([], list((micspool.root() / "room-1").glob("*.wav")))

    def test_a_refused_arm_is_reported_and_nothing_is_sent(self):
        seen, status = self._run(refuse="mixer")
        self.assertEqual(b"", seen["audio"])
        self.assertIn("mixer has no live mic", status["reason"])


class TestARestartDoesNotAirAnOldCall(_Store):
    """A session left waiting when the web process stopped must not be re-armed when it comes
    back: that would put a call on air minutes or hours later, at some track change, with the
    caller long gone and nobody expecting it."""

    def test_what_was_waiting_is_closed_with_the_reason(self):
        from api import mic_air

        micspool.begin("room-1", start="change", budget_secs=60)
        micspool.add("room-1", self.clip(), "caller", 0.2, 1)

        async def boot():
            with mock.patch.dict(os.environ, {"MIC_AIR_INTERVAL": "5"}):
                gen = mic_air.run_mic_air(None)
                await gen.__anext__()
                with self.assertRaises(StopAsyncIteration):
                    await gen.__anext__()
        asyncio.run(boot())
        self.assertEqual([], micspool.sessions())
        self.assertIn("restarted", micspool.status("room-1")["reason"])
        self.assertEqual([], list((micspool.root() / "room-1").glob("*.wav")))
