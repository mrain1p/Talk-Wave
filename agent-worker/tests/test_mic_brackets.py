"""A call on the station's mic keeps what a call on the mixer path always had: the station
DJ's intro and thank-you, something under the voices, and the truth about when it airs.

Split from test_mic_air.py, whose subject is the mic itself (the stream, the handover, the
setup); these defend how the break SOUNDS and what the caller and the DJ are told.
"""

from __future__ import annotations

import asyncio
import os
import struct
import tempfile
import time
from unittest import mock

import settings as settings_store
from onair import micpath, micspool, oggopus
from tests.test_mic_air import _FakeWs, _Store


class TestTheCallKeepsItsBracketsAndItsBed(_Store):
    """The operator's bar for this path (2026-12-21): change as little as possible from how a
    call sounds on the mixer path. So the station's DJ still introduces the caller and thanks
    them, something still plays under the voices, and the only new thing said to anyone is the
    wait, and only when there is one."""

    def test_the_intro_says_now_or_after_this_song_whichever_is_true(self):
        self.assertIn("right now", micpath.INTROS[("live", "fade")])
        self.assertIn("after this song", micpath.INTROS[("live", "change")])
        self.assertIn("after this song", micpath.INTROS[("tape", "change")])
        self.assertIn("about to play", micpath.INTROS[("tape", "fade")])

    def test_the_ask_carries_the_brackets_and_the_bed(self):
        with mock.patch.object(micpath, "ARM_WAIT_SECS", 0.0):
            path = micpath.MicPath("room-1", {"on_air_mic_start": "fade"}, 300, 300)
            asyncio.run(path.begin(tape=True))
        ask = micspool.session("room-1")
        self.assertEqual(micpath.INTROS[("tape", "fade")], ask["intro"])
        self.assertEqual(micpath.OUTRO, ask["outro"])
        self.assertTrue(ask["bed"])
        self.assertTrue(settings_store.FIELDS["on_air_mic_bed"][1])

    def test_the_dj_hears_about_the_wait_only_when_there_is_one(self):
        fade = micpath.MicPath("r", {"on_air_mic_start": "fade"}, 300, 300)
        self.assertEqual("", fade.wait_note(tape=False))
        wait = micpath.MicPath("r", {}, 300, 300)
        wait.eta_secs = 130
        note = wait.wait_note(tape=False)
        self.assertIn("in about 2 minutes", note)
        self.assertIn("right after this song", note)
        wait.eta_secs = None
        self.assertNotIn("minute", wait.wait_note(tape=False))

    def test_the_song_left_is_read_from_the_stations_own_clock_or_not_at_all(self):
        import time

        class _St:
            def __init__(self, track):
                self.track = track

            async def now_playing(self):
                return {"nowPlaying": self.track}

        left = asyncio.run(micpath._song_left(_St({"duration": 200,
                                                   "timestamp": (time.time() - 80) * 1000})))
        self.assertAlmostEqual(120, left, delta=3)
        for doubtful in ({}, {"duration": 200}, {"duration": 10, "timestamp": 1000}):
            self.assertIsNone(asyncio.run(micpath._song_left(_St(doubtful))))

    def test_the_bed_plays_under_the_voice_and_through_the_pauses(self):
        quiet = oggopus.scaled(struct.pack("<4h", 1000, -1000, 20000, -20000), 0.5)
        self.assertEqual((500, -500, 10000, -10000), struct.unpack("<4h", quiet))
        both = oggopus.mixed(struct.pack("<2h", 30000, -30000), struct.pack("<2h", 10000, -10000))
        self.assertEqual((32767, -32768), struct.unpack("<2h", both))

    def test_a_stream_with_a_bed_never_sends_bare_silence(self):
        from api import mic_air

        fed = []

        class _Enc:
            def headers(self):
                return b"H"

            def feed(self, pcm):
                fed.append(pcm)
                return b"p"

        micspool.begin("room-1", start="change", budget_secs=30)
        micspool.end("room-1")
        mic = mic_air._Mic(_FakeWs())
        mic.state = "open"
        bed = struct.pack("<h", 1234) * oggopus.FRAME_SAMPLES * 3
        with mock.patch.object(mic_air, "LEAD_SECS", 60.0), \
                mock.patch.object(oggopus, "OpusOggStream", _Enc):
            asyncio.run(mic_air._stream("room-1", mic, 30.0, bed))
        self.assertTrue(fed)
        self.assertTrue(all(f != oggopus.SILENCE for f in fed))

    def test_the_card_is_told_when_a_call_will_wait_for_the_song(self):
        from api import live, mic_air

        cfg = {"allow_on_air": "open", "on_air_calls_enabled": True}
        ready = mock.AsyncMock(return_value={"ok": True})
        with mock.patch.object(mic_air, "mic_ready", ready):
            door = asyncio.run(live._on_air_door(cfg))
            faded = asyncio.run(live._on_air_door({**cfg, "on_air_mic_start": "fade"}))
        self.assertEqual("mic", door["via"])
        self.assertTrue(door["waits"])
        self.assertFalse(faded["waits"])


class TestTheIntroIsHeardOutByTheStationsOwnPush(_Store):
    """The wait before the mic is asked for reads the push file the hook receiver writes, in
    the receiver's words. It read the station's event names instead from the day it was
    written, matched nothing, and sat out a fixed 30 s on every call: bare song between the
    DJ's intro and the caller (heard by the operator on air, 2026-12-30). Written through the
    real receiver here, so the two cannot drift apart again."""

    def test_the_wait_ends_when_the_station_says_the_line_has_aired(self):
        from api import hook_receiver, mic_air

        async def go():
            since = time.time() - 9.0
            waiting = asyncio.create_task(mic_air._voice_done(since))
            await asyncio.sleep(0.3)
            hook_receiver._remember_air("voice.start", {"voiceId": "v1", "text": "hello",
                                                        "durationMs": 400})
            await asyncio.sleep(0.4)
            self.assertFalse(waiting.done())        # still speaking: the mic stays shut
            hook_receiver._remember_air("voice.end", {"voiceId": "v1"})
            return await asyncio.wait_for(waiting, 2.0)

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
                os.environ, {"CALLIN_HOOK_SECRET_PATH": os.path.join(tmp, "hook-secret.json")}):
            t0 = time.monotonic()
            lead = asyncio.run(go())
        self.assertLess(time.monotonic() - t0, 3.0)
        # How long the station took to start speaking: what the thank-you is asked ahead by.
        self.assertGreater(lead, 8.0)
        self.assertLess(lead, 12.0)
