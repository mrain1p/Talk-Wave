"""The relay's other way to air: the station's live mic instead of the mixer's telnet.

The relay (onair/relay.py) decides WHAT airs and when a turn may still be taken back. This is
only the last step, chosen once per call at arm time: a finished turn goes into the mic
session (onair/micspool.py) for the web process to stream (api/mic_air.py), where the telnet
path pushes a clip URL at the mixer.

Which path a call takes (`on_air_path`):

    auto    the mic when it can be used, else the mixer's telnet (the default, so a
            deployment that never paired keeps airing exactly as it did)
    mic     the mic or nothing: a call that cannot have it goes ahead off air, and says why
    mixer   the telnet path, always

"Can be used" is three facts, read fresh per call: a paired token, a build that can encode,
and a station whose mic is switched on. The station's own limit on one break
(`mic.maxSeconds`) caps the on-air window, because the station ends a break at its limit
whatever we meant to say.

The window here counts AUDIO handed over, not the clock. The mic opens at a track change,
which may be minutes after the call armed it, and the turns wait in order until then: the
call airs whole, later, rather than losing whatever was said while a song finished.
"""

from __future__ import annotations

import asyncio
import logging

import secrets_store
from onair import micspool, oggopus

log = logging.getLogger("callin.onair")

# Leave the station's limit this much room: api/mic_air.py closes a break two seconds before
# the station would, and a turn that cannot finish inside that is better not started.
LIMIT_MARGIN_SECS = 3.0
# How long the arm's answer is waited for before the call carries on regardless. The streamer
# polls the store a few times a second and the station answers an arm at once.
ARM_WAIT_SECS = 6.0


def wanted(cfg: dict) -> str:
    path = str(cfg.get("on_air_path") or "auto").strip().lower()
    return path if path in ("auto", "mic", "mixer") else "auto"


class MicPath:
    def __init__(self, room: str, cfg: dict, limit_secs: float, window_secs: float) -> None:
        self.room = room
        self.start = ("fade" if str(cfg.get("on_air_mic_start") or "change") == "fade"
                      else "change")
        self.window = (min(window_secs, limit_secs - LIMIT_MARGIN_SECS)
                       if limit_secs > 0 else window_secs)
        self.begun = False
        self.sent_secs = 0.0

    async def begin(self) -> tuple[bool, str]:
        """Ask for the mic and wait briefly for the station's answer. (True, where it will
        open) or (False, why not). No answer in time is not a refusal: the streamer may be a
        beat behind, and a turn handed to a session that then fails is reported by send()."""
        if not await asyncio.to_thread(micspool.begin, self.room, start=self.start,
                                       budget_secs=self.window):
            return False, "the on-air store could not be written"
        self.begun = True
        waited = 0.0
        while waited < ARM_WAIT_SECS:
            st = micspool.status(self.room)
            if st.get("state") == "closed":
                self.begun = False
                return False, str(st.get("reason") or "the station refused the mic")
            if st.get("state") in ("armed", "open"):
                before = str(st.get("before") or "")
                return True, (f"at the change into \"{before}\"" if before
                              else "at the next track change")
            await asyncio.sleep(0.25)
            waited += 0.25
        return True, "at the next track change"

    def fits(self, seconds: float) -> bool:
        return self.sent_secs + float(seconds or 0) <= self.window

    def left(self) -> float:
        return max(0.0, self.window - self.sent_secs)

    def send(self, chunk: dict) -> bool:
        """One turn to the session. False when the mic has already closed under it."""
        if micspool.status(self.room).get("state") == "closed":
            return False
        if not micspool.add(self.room, chunk["wav"], chunk["kind"], chunk["seconds"],
                            chunk["seq"]):
            return False
        self.sent_secs += float(chunk["seconds"] or 0)
        return True

    def why_closed(self) -> str:
        return str(micspool.status(self.room).get("reason")
                   or "the station's mic stopped taking the call")

    def finish(self, why: str, *, kill: bool) -> None:
        """No more turns. `kill` stops the break now; otherwise what was handed over plays
        out and the mic closes behind it."""
        if not self.begun:
            return
        (micspool.kill if kill else micspool.end)(self.room, why)


async def choose(station, cfg: dict, room: str, window_secs: float) -> tuple[MicPath | None, str]:
    """The mic path for this call, or (None, why it is not being used)."""
    if wanted(cfg) == "mixer":
        return None, "this line is set to the mixer path"
    if not secrets_store.get("subwave_mic_token"):
        return None, "Talk Wave is not paired with the station's mic"
    if not oggopus.available():
        return None, "this build cannot encode audio for the mic"
    try:
        got = await station.mic_status()
    except Exception as e:                                         # noqa: BLE001
        log.info("mic status read failed: %s", e)
        got = {}
    if got.get("unsupported"):
        return None, "this station's software has no live mic"
    if not got:
        return None, "the station's mic could not be read"
    if not got.get("enabled"):
        return None, "the live mic is switched off in SUB/WAVE"
    if str(got.get("state") or "idle") != "idle":
        return None, "somebody else has the station's mic"
    return MicPath(room, cfg, float(got.get("limitSec") or 0), window_secs), ""
