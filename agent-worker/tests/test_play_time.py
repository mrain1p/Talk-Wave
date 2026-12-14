"""When the caller's record plays: the station's own clock, not a guess.

Split from test_music_tools.py (2026-12-13), which is on the house rules'
splitting list: this class defends call/tools/music.when_it_plays and the
/state `airsAt` read behind it (SUB/WAVE #2472).
"""

from __future__ import annotations

import asyncio
import unittest


class TestAPlayTimeIsTheStationsOwn(unittest.TestCase):
    """"Number 2, roughly 6-8 minutes" was a guess at 3-4 minutes a track.
    /state's upcoming rows carry `airsAt`, the station's running-order clock
    (the fade-start since SUB/WAVE 1.36, #2472), and that is what to say."""

    def _iso(self, minutes):
        from datetime import datetime, timedelta, timezone
        t = datetime.now(timezone.utc) + timedelta(minutes=minutes)
        return t.isoformat().replace("+00:00", "Z")

    def test_the_stations_forecast_is_said_in_minutes(self):
        from call.tools.music import _when_it_plays

        out = _when_it_plays(3, self._iso(7.2))
        self.assertIn("number 3 in the queue", out)
        self.assertIn("about 7 minutes", out)
        self.assertIn("can still move it", out)

    def test_under_a_minute_and_next_up(self):
        from call.tools.music import _when_it_plays

        out = _when_it_plays(1, self._iso(0.3))
        self.assertIn("next up", out)
        self.assertIn("under a minute", out)

    def test_no_forecast_keeps_the_old_guess(self):
        from call.tools.music import _when_it_plays

        self.assertIn("roughly 6-8 minutes", _when_it_plays(2))
        self.assertIn("roughly 6-8 minutes", _when_it_plays(2, "nonsense"))
        # A forecast in the past is not a forecast.
        self.assertIn("roughly 6-8 minutes", _when_it_plays(2, self._iso(-5)))

    def test_the_row_at_the_queue_position_is_read(self):
        from call.tools.music import when_it_plays

        soon, later = self._iso(4), self._iso(12)

        class _Station:
            async def state(self):
                return {"upcoming": [
                    {"subsonic_id": "t1", "airsAt": soon},
                    {"subsonic_id": "t2", "airsAt": "x"},
                    {"subsonic_id": "t1", "airsAt": later}]}
        out = asyncio.run(when_it_plays(_Station(), 3, "t1"))
        self.assertIn("about 12 minutes", out)

    def test_an_unreadable_state_falls_back_to_the_guess(self):
        from call.tools.music import when_it_plays

        class _Station:
            async def state(self):
                raise RuntimeError("down")
        self.assertIn("roughly 6-8", asyncio.run(when_it_plays(_Station(), 2, "t1")))
