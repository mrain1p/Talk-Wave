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

How the break starts (`on_air_mic_start`): at the next song change, by fading the song now,
or — on a station with talk-over (SUB/WAVE 1.39, `talkOver` on `GET /dj/mic`) — OVER the
song, at once, the music turned down under the voices. A line set to talk-over on a station
that cannot do it does not get a break that stops the music instead: it falls to the mixer
path, which is the same sound.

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


# What the STATION's DJ is asked to say around a mic break, so a call on this path is bracketed
# the way one on the mixer path always was (onair/relay.py's intro and outro): the audience
# is told a caller is coming, and thanked on the way out. The words differ only where the
# truth does. A break that waits for the song is TEASED ("right after this song"), because
# the line airs now, over the record, and the call airs minutes later; one that fades the
# song is introduced as happening now.
_SHAPE = (" In one short sentence — do not invent their name or what they want.")
_NOW_LIVE = ("A listener is coming on the air, live, right now. Tell the audience a caller "
             "is on the line and hand over." + _SHAPE)
_NOW_TAPE = ("A call with a listener just wrapped, and the recording is about to play on the "
             "air. Set it up: a caller was on the line and here is how it went." + _SHAPE)
INTROS = {
    ("live", "over"): _NOW_LIVE,
    ("tape", "over"): _NOW_TAPE,
    ("live", "fade"): _NOW_LIVE,
    ("live", "change"): "A listener is on the line, and their call goes out on the air right "
                        "after this song. Tell the audience a caller is coming up next." + _SHAPE,
    ("tape", "fade"): _NOW_TAPE,
    ("tape", "change"): "A call with a listener just wrapped, and the recording plays on the "
                        "air right after this song. Tell the audience it is coming up "
                        "next." + _SHAPE,
}
OUTRO = ("The live caller segment on air just ended. In one short sentence, thank the caller "
         "and carry the show on — do not summarise the conversation.")


def wanted(cfg: dict) -> str:
    path = str(cfg.get("on_air_path") or "auto").strip().lower()
    return path if path in ("auto", "mic", "mixer") else "auto"


def start_of(cfg: dict) -> str:
    """How a mic break starts: 'change', 'fade' or 'over'. Read here and nowhere else."""
    start = str(cfg.get("on_air_mic_start") or "change").strip().lower()
    return start if start in ("change", "fade", "over") else "change"


def depth_of(cfg: dict) -> str:
    depth = str(cfg.get("on_air_mic_duck") or "normal").strip().lower()
    return depth if depth in ("light", "normal", "deep") else "normal"


def paired() -> bool:
    return bool(secrets_store.get("subwave_mic_token"))


class MicPath:
    def __init__(self, room: str, cfg: dict, limit_secs: float, window_secs: float) -> None:
        self.room = room
        self.start = start_of(cfg)
        self.depth = depth_of(cfg)
        self.window = (min(window_secs, limit_secs - LIMIT_MARGIN_SECS)
                       if limit_secs > 0 else window_secs)
        self.begun = False
        self.sent_secs = 0.0
        # No bed under a talk-over: the song itself is under the voices.
        self.bed = bool(cfg.get("on_air_mic_bed", True)) and self.start != "over"
        # Seconds until the song on air ends, when the station said: what "after this song"
        # means in minutes, for the DJ (wait_note).
        self.eta_secs: float | None = None

    def wait_note(self, tape: bool) -> str:
        """What the DJ is told about WHEN this airs, or '' when it airs at once (the fade
        start, where the standing live/taped briefing is already true)."""
        if self.start != "change":
            return ""
        when = "once the song playing on the station finishes"
        if self.eta_secs and 20 < self.eta_secs < 900:
            mins = max(1, round(self.eta_secs / 60))
            when += f", in about {mins} minute{'' if mins == 1 else 's'}"
        if tape:
            return ("\n\nThe recording goes out through the station's own microphone, "
                    "between two songs: after the call ends it waits for the song then "
                    "playing to finish.")
        return ("\n\nOne thing about the timing: this call goes out through the station's "
                f"own microphone, between two songs. It starts airing {when}, from the "
                "beginning and in order, so the audience hears it a little later than you say "
                "it. If the caller asks, tell them they are on right after this song — do not "
                "say they are live this second.")

    async def begin(self, tape: bool = False) -> tuple[bool, str]:
        """Ask for the mic and wait briefly for the station's answer. (True, where it will
        open) or (False, why not). No answer in time is not a refusal: the streamer may be a
        beat behind, and a turn handed to a session that then fails is reported by send()."""
        if not await asyncio.to_thread(
                micspool.begin, self.room, start=self.start, budget_secs=self.window,
                intro=INTROS[("tape" if tape else "live", self.start)], outro=OUTRO,
                bed=self.bed, depth=self.depth):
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
                return True, ("over the song on air" if self.start == "over"
                              else f"at the change into \"{before}\"" if before
                              else "at the next track change")
            await asyncio.sleep(0.25)
            waited += 0.25
        return True, ("over the song on air" if self.start == "over"
                      else "at the next track change")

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
    if not paired():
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
    if start_of(cfg) == "over" and got.get("talkOver") is not True:
        # Never quietly a break that stops the music: the operator asked for the call over
        # the song, and the mixer path is that sound.
        return None, ("this station cannot put the mic over the music yet (SUB/WAVE 1.39, "
                      "with its mixer restarted)")
    path = MicPath(room, cfg, float(got.get("limitSec") or 0), window_secs)
    if path.start == "change":
        path.eta_secs = await _song_left(station)
    return path, ""


async def _song_left(station) -> float | None:
    """Seconds until the track on air ends, from /now-playing's own start stamp and length,
    or None when the station does not say. Only ever used to put a number of minutes in the
    DJ's briefing, so anything doubtful is None rather than a guess."""
    import time

    try:
        track = ((await station.now_playing()) or {}).get("nowPlaying") or {}
        length = float(track.get("duration") or 0)
        stamp = track.get("timestamp")
        started = (float(stamp) / (1000.0 if float(stamp) > 1e11 else 1.0)
                   if isinstance(stamp, (int, float)) else None)
        if started is None and isinstance(stamp, str) and stamp:
            from datetime import datetime

            started = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except Exception:                                              # noqa: BLE001
        return None
    if not (length > 0 and started):
        return None
    left = started + length - time.time()
    return left if left > 0 else None
