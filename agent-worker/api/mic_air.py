"""The process that holds the station's live mic, and plays a call into it.

SUB/WAVE's live mic (S20, `WS /dj/mic`, 1.37) is the station's own door for a voice on air:
armed by a paired device, opened by the station at a track change with the music held,
closed on a word. It replaces the relay's telnet push for a call that airs between records,
and it is why this lives in the WEB process: the mic may open minutes after the caller rang,
and a taped call airs entirely after the hangup, long after the call's worker has gone. The
worker hands finished turns across the on-air store (onair/micspool.py) and this loop does
the rest.

One session, start to finish:

    connect with the paired token     the socket takes a token with the `mic` scope
    {type:'arm'}                      the station queues a hold at the next change
    start == 'fade'                   the station's own fade ends the song now, so that
                                      change arrives in seconds instead of minutes
    state 'open'                      the hold reached air: a fresh Ogg Opus stream starts
    the turns, in order, in real time a frame every 20 ms; silence between turns, because
                                      300 ms without audio closes the mic
    END and nothing left, or the      {type:'close'}: the hold ends and the next track
    budget spent, or KILL             starts

A talk-over (SUB/WAVE 1.39, start == 'over') is the same socket with no hold:

    {type:'arm', over:true, depth}    the station turns the song down to that depth and
                                      answers 'open' at once; no 'armed', no waiting
    refused as 'speech'               the station's own voice is on air: asked again in a
                                      few seconds, a handful of times
    {type:'close'}                    the music comes back up

Around the break the STATION's DJ brackets it, as it always has on the mixer path: an intro
before (said now and waited out when the song is faded; a "coming up after this song" tease
when the break waits for the change) and a thank-you after the mic closes. And under the
voices goes the station's own bed, quietly, because a held programme with nothing under two
people talking is a different sound from the call over a record that listeners know.

The station closes a mic by itself too (its limit, a stalled stream, the mixer refusing),
and says why; that reason is what the session's status carries back.

What the audience hears is the same tightened conversation the telnet relay airs, on the
station's official path: the music held instead of ducked, the station's own DJ silent while
the mic is armed or open, and no link into the record after.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time

from aiohttp import ClientSession, WSMsgType, web

import secrets_store
import settings as settings_store
from log_setup import describe
from onair import chunks, micspool, oggopus

log = logging.getLogger("callin.token")

# How far ahead of real time the stream runs. The mixer's input buffers 0.25 s and holds at
# most 1.25 s (radio.liq), so a small lead rides out a slow event-loop tick without piling up.
LEAD_SECS = 0.15
# Silence after the last turn, so its tail is not cut by the close.
TAIL_FRAMES = 12
# How long the station gets to answer an arm, and a close.
ANSWER_SECS = 10.0
# Stop this long before the station's own limit: a break the station ends is logged there
# as one that ran out, and ours should end on a word.
LIMIT_MARGIN_SECS = 2.0
POLL_SECS = 0.25

# The bed under the call, against full scale: about where the station sits its music under a
# voice (its duck is 0.22), a little lower because this bed never stops.
BED_GAIN = 0.18
_BED_TTL = 3600.0
_bed = {"at": 0.0, "pcm": b""}
# How long the station DJ's intro is waited out before the song is faded, and how long with no
# voice push at all before giving up on hearing one (a station that sends us no webhooks).
INTRO_WAIT_SECS = 30.0
NO_PUSH_SECS = 12.0

# A talk-over is refused while the station's own voice is on air ("try again in a few
# seconds", perminder-klair/subwave#2684). Asked again this often, this many times: a minute
# in all. Eight tries (24 s) was the first guess and the first live test outlasted it — the
# station's links run about 30 s, and that clip never aired (2026-12-23). And asked every
# second, not every three: the station still answers `speech` for a few seconds after its
# voice.end push, and at 3 s a try the first real call sat through two refusals, six seconds
# of bare song between the DJ's intro and the caller ("dead air", operator, 2026-12-30).
SPEECH_RETRY_SECS = 1.0
SPEECH_TRIES = 60
# The thank-you is ASKED FOR before the break ends, by about as long as the station took to
# get the intro on air (its model and its TTS: 23 s and 25 s on the operator's station, which
# was 26 s of song between a call's last word and the DJ's thanks). Only a share of that
# lead is taken, so a station that answers faster the second time talks into the call's tail
# by nothing or by a breath, and one with no measured lead asks at the close, as before.
OUTRO_LEAD_SHARE = 0.7
OUTRO_LEAD_MAX_SECS = 30.0

_ready = {"at": 0.0, "ok": False, "why": "", "limit": 0}
_READY_TTL = 30.0


def mic_ws_url() -> str:
    base = settings_store.station_base_url()
    return ("wss://" + base[8:] if base.startswith("https://")
            else "ws://" + base.removeprefix("http://")) + "/dj/mic"


async def mic_ready(force: bool = False) -> dict:
    """Whether a call could go to air through the mic right now: {ok, why, limit}.

    Three things, each said by name when it is the one missing: a paired token, a build that
    can encode, and a station whose mic is switched on. Held for half a minute; the dashboard
    asks on every poll."""
    now = time.time()
    if not force and now - _ready["at"] < _READY_TTL:
        return dict(_ready)
    from station import StationClient

    why, limit = "", 0
    if not secrets_store.get("subwave_mic_token"):
        why = "Talk Wave is not paired with the station's mic"
    elif not oggopus.available():
        why = "this build cannot encode audio for the mic"
    else:
        st = StationClient()
        try:
            got = await st.mic_status()
        finally:
            await st.aclose()
        limit = int(got.get("limitSec") or 0)
        if got.get("unsupported"):
            why = "this station's software has no live mic"
        elif not got:
            why = "the station's mic could not be read"
        elif not got.get("enabled"):
            why = "the live mic is switched off in SUB/WAVE"
    _ready.update(at=now, ok=not why, why=why, limit=limit)
    return dict(_ready)


class _Mic:
    """One socket to the station's mic, and what it last said."""

    def __init__(self, ws) -> None:
        self.ws = ws
        self.state, self.reason, self.before, self.until = "", "", None, None
        self._changed = asyncio.Event()

    async def read(self) -> None:
        async for msg in self.ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                d = msg.json()
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("type") == "state":
                self.state = str(d.get("state") or "")
                self.reason = str(d.get("reason") or self.reason or "")
                self.before = d.get("before", self.before)
                self.until = d.get("until", self.until)
                self._changed.set()
        self.state, self.reason = "closed", self.reason or "disconnected"
        self._changed.set()

    async def wait_for(self, states: tuple, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while self.state not in states:
            self._changed.clear()
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._changed.wait(), left)
        return True


# The station's reasons for a mic it closed or refused (routes/mic.ts MicCloseReason, and the
# arm's own answers), in words for the call's record.
_WHY = {
    "off": "the live mic is switched off in SUB/WAVE",
    "mixer": "the station's mixer has no live mic (restart it after switching the mic on)",
    "busy": "somebody else has the station's mic",
    "limit": "the station's mic limit ran out",
    "audio-stopped": "the station heard our audio stop",
    "no-audio": "the station heard no audio from us",
    "disconnected": "the connection to the station's mic dropped",
    "expired": "the station waited too long for a track change",
    "closed": "closed",
    "speech": "the station's own DJ was talking, and stayed on too long to wait for",
    "break": "the station has a talk break on air or due, so the mic could not go over the music",
}
# A talk-over refused as `mixer` is a different fault from a mic refused as `mixer`: the mic
# works, the mixer is from before 1.39.
_WHY_OVER = {"mixer": "the station's mixer cannot put the mic over the music yet (update "
                      "SUB/WAVE's broadcast image and restart the mixer)"}


def _why(mic: "_Mic", over: bool, default: str) -> str:
    key = mic.reason or mic.state
    return (over and _WHY_OVER.get(key)) or _WHY.get(key, mic.reason or default)


async def _arm(name: str, ws, mic: "_Mic", sess: dict) -> str:
    """Ask for the mic. '' when the station took the ask (armed, or open at once for a
    talk-over), else why not."""
    over = sess.get("start") == "over"
    ask = {"type": "arm", **({"over": True, "depth": str(sess.get("depth") or "normal")}
                             if over else {})}
    for attempt in range(SPEECH_TRIES if over else 1):
        mic.state, mic.reason = "", ""
        await ws.send_json(ask)
        if not await mic.wait_for(("armed", "open", "closed", "busy"), ANSWER_SECS):
            return "the station did not answer the arm"
        if mic.state not in ("closed", "busy"):
            if attempt:
                log.info("live mic for %s waited out the station's DJ: asked %d times",
                         name, attempt + 1)
            return ""
        if not (over and mic.reason == "speech") or attempt == SPEECH_TRIES - 1:
            break
        if _stop_asked(name):
            return "pulled off air"
        await asyncio.sleep(SPEECH_RETRY_SECS)
    return _why(mic, over, "refused")


def _stop_asked(name: str) -> str:
    """Why this session should stop now, or ''. The dump marker is read here as well as in
    the worker: a taped call plays out after its worker has gone."""
    if micspool.killed(name):
        return "pulled off air"
    if chunks.take_dump():
        return "dumped by the operator"
    return ""


async def _load_bed() -> bytes:
    """The station's bed as 48 kHz PCM already at BED_GAIN, whole frames, held for an hour.
    b"" when the station has none: the call then airs over silence, as it would have."""
    if _bed["pcm"] and time.time() - _bed["at"] < _BED_TTL:
        return _bed["pcm"]
    from station import StationClient

    st = StationClient()
    try:
        raw = await st.first_bed()
    finally:
        await st.aclose()
    if not raw:
        return b""
    try:
        pcm = await asyncio.to_thread(
            lambda: oggopus.scaled(oggopus.pcm48k_from_bytes(raw), BED_GAIN))
    except Exception as e:                                         # noqa: BLE001
        log.info("the station's bed could not be decoded: %s", describe(e))
        return b""
    pcm = pcm[: len(pcm) // oggopus.FRAME_BYTES * oggopus.FRAME_BYTES]
    _bed.update(at=time.time(), pcm=pcm)
    return pcm


async def _station_says(instruction: str) -> bool:
    """One line from the station's own DJ, styled, as the relay's intro and outro are."""
    if not instruction:
        return False
    from station import StationClient

    st = StationClient()
    try:
        return bool((await st.dj_say(instruction, mode="styled", kind="callin")).get("ok"))
    except Exception as e:                                         # noqa: BLE001
        log.info("the station DJ's line around the mic break failed: %s", describe(e))
        return False
    finally:
        await st.aclose()


def _last_voice() -> tuple[str, float]:
    """(phase, when) of the last voice push the station sent us (api/hook_receiver.py)."""
    from api.hook_receiver import _air_path

    try:
        d = json.loads(_air_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "", 0.0
    if not isinstance(d, dict):
        return "", 0.0
    return str(d.get("phase") or ""), float(d.get("at") or 0)


async def _voice_done(since: float) -> float:
    """Wait for the DJ line asked for at `since` to finish airing, so a fade does not cut it
    and the mic does not open under it. The station's voice.end push says when; a station that
    pushes nothing is given a fixed while. Returns how long the station took to START
    speaking, or 0 when no push said: the lead the thank-you is later asked with.

    The phases are the receiver's words (`speaking`, `clear`), not the station's event names.
    This asked for `start` and `end` from the day the path was built, never matched, and so
    always sat out the whole fixed while: 5 to 16 s of bare song after the intro on every
    call, and no lead at all for the thank-you (found on air 2026-12-30)."""
    t0, heard, lead = time.monotonic(), False, 0.0
    while time.monotonic() - t0 < INTRO_WAIT_SECS + lead:
        phase, at = _last_voice()
        if at >= since:
            heard = True
            if phase == "speaking" and not lead:
                lead = max(0.0, at - since)
            if phase == "clear":
                await asyncio.sleep(0.2)
                return lead
        elif not heard and time.monotonic() - t0 > NO_PUSH_SECS:
            return 0.0
        await asyncio.sleep(0.2)
    return lead


async def _wait_open(name: str, mic: _Mic) -> str:
    """Armed, waiting for the station to open the mic. '' when it opened, else why not."""
    while mic.state != "open":
        why = _stop_asked(name)
        if why:
            return why
        if mic.state in ("closed", "busy"):
            return _WHY.get(mic.reason or mic.state, mic.reason or "the station closed the mic")
        if micspool.ended(name) and micspool.next_clip(name, 0) is None:
            return "the call ended with nothing to air"
        await mic.wait_for(("open", "closed"), POLL_SECS)
    return ""


async def _stream(name: str, mic: _Mic, budget_secs: float, bed: bytes = b"",
                  nearly_done=None, lead_secs: float = 0.0) -> tuple[str, int, float]:
    """The mic is open: play the turns, over `bed` when there is one. Returns (why it
    stopped, last turn aired, seconds). `nearly_done` is called once, when no more turns are
    coming and `lead_secs` or less of audio is left: the thank-you's early ask."""
    enc = oggopus.OpusOggStream()
    await mic.ws.send_bytes(enc.headers())
    t0 = time.monotonic()
    frames, seq, pcm, pos, tail, aired, under_at = 0, 0, b"", 0, 0, 0.0, 0
    budget_frames = int(max(1.0, budget_secs) / oggopus.FRAME_SECS)
    while True:
        if mic.state == "closed":
            return _WHY.get(mic.reason, mic.reason or "the station closed the mic"), seq, aired
        why = _stop_asked(name) if frames % 12 == 0 else ""
        if why:
            return why, seq, aired
        if frames >= budget_frames:
            return "the on-air window closed", seq, aired
        if nearly_done and seq and frames % 12 == 0 and micspool.ended(name):
            left = (len(pcm) - pos) / oggopus.FRAME_BYTES * oggopus.FRAME_SECS
            if left + await asyncio.to_thread(micspool.waiting_secs, name, seq) <= lead_secs:
                nearly_done()
                nearly_done = None
        frame = oggopus.SILENCE
        if pos >= len(pcm):
            clip = micspool.next_clip(name, seq)
            if clip:
                pcm = await asyncio.to_thread(oggopus.pcm48k_from_wav, clip["wav"])
                clip["wav"].unlink(missing_ok=True)
                seq, pos, tail = int(clip["seq"]), 0, 0
                micspool.write_status(name, state="open", aired=seq, until=mic.until)
            elif micspool.ended(name):
                tail += 1
                if tail > TAIL_FRAMES:
                    return "the call ended", seq, aired
        if pos < len(pcm):
            frame = pcm[pos:pos + oggopus.FRAME_BYTES]
            pos += oggopus.FRAME_BYTES
            aired += oggopus.FRAME_SECS
        if bed:
            under = bed[under_at:under_at + oggopus.FRAME_BYTES]
            under_at = (under_at + oggopus.FRAME_BYTES) % len(bed)
            frame = under if frame is oggopus.SILENCE else oggopus.mixed(frame, under)
        page = enc.feed(frame)
        if page:
            await mic.ws.send_bytes(page)
        frames += 1
        ahead = t0 + frames * oggopus.FRAME_SECS - LEAD_SECS - time.monotonic()
        if ahead > 0:
            await asyncio.sleep(ahead)


async def _break(name: str, sess: dict, ws, bed_task, nearly_done=None,
                 lead_secs: float = 0.0) -> tuple[str, int, float]:
    """One break on an open socket: arm, wait for the station to open the mic, play the turns,
    hand the mic back. Returns (why it ended, last turn aired, seconds on air)."""
    from station import StationClient

    start = sess.get("start")
    mic = _Mic(ws)
    reader = asyncio.create_task(mic.read())
    try:
        refused = await _arm(name, ws, mic, sess)
        if refused:
            return refused, 0, 0.0
        micspool.write_status(name, state="armed", before=mic.before)
        log.info("live mic armed for %s (%s, before %r)", name, start, mic.before)
        if start == "over":
            pass                    # open already: nothing to fade, nothing to tease
        elif start == "fade":
            st = StationClient()
            try:
                await st.fade_out_now()
            finally:
                await st.aclose()
        elif sess.get("intro"):
            # The tease, over the song that is still playing; not waited for.
            asyncio.create_task(_station_says(str(sess["intro"])))
        reason, seq, aired = await _wait_open(name, mic), 0, 0.0
        if not reason:
            micspool.write_status(name, state="open", until=mic.until)
            log.info("live mic open for %s", name)
            limit = float((await mic_ready()).get("limit") or 0)
            budget = float(sess.get("budget") or 0) or limit
            if limit:
                budget = min(budget, limit - LIMIT_MARGIN_SECS)
            bed = b""
            if bed_task:
                with contextlib.suppress(Exception):
                    bed = await asyncio.wait_for(bed_task, 5.0)
            reason, seq, aired = await _stream(name, mic, budget, bed, nearly_done, lead_secs)
        if mic.state != "closed":
            await ws.send_json({"type": "close"})
            await mic.wait_for(("closed",), ANSWER_SECS)
        return reason, seq, aired
    finally:
        reader.cancel()


async def air(name: str) -> None:
    """One session, from the ask to the verdict. Never raises: the verdict is the report."""
    sess = micspool.session(name)
    token = secrets_store.get("subwave_mic_token")
    reason, seq, aired = "the mic could not be reached", 0, 0.0
    intro, outro = str(sess.get("intro") or ""), str(sess.get("outro") or "")
    bed_task = asyncio.create_task(_load_bed()) if sess.get("bed") else None
    lead, thanked = 0.0, []

    def thank_early() -> None:
        # On a loop of its own, in a thread. Asked on this one, building the station client
        # held the stream still for longer than the 300 ms the station allows, and the mic
        # closed as `audio-stopped` with the call's last eight seconds unplayed (2026-12-30).
        thanked.append(asyncio.create_task(asyncio.to_thread(asyncio.run, _station_says(outro))))

    try:
        if intro and sess.get("start") in ("fade", "over"):
            # Said and heard out BEFORE the mic is asked for: the fade would cut it, an armed
            # mic that opened under it would put two voices on air at once, and a talk-over
            # asked for under it is refused as `speech`.
            asked = time.time()
            if await _station_says(intro):
                lead = min(OUTRO_LEAD_MAX_SECS,
                           OUTRO_LEAD_SHARE * float(await _voice_done(asked) or 0))
        async with ClientSession() as http, http.ws_connect(
                mic_ws_url(), headers={"Authorization": f"Bearer {token}"},
                max_msg_size=64 * 1024) as ws:
            reason, seq, aired = await _break(name, sess, ws, bed_task,
                                              thank_early if outro and lead > 3 else None, lead)
    except Exception as e:                                         # noqa: BLE001
        reason = f"the mic could not be reached ({describe(e)})"
        log.warning("live mic session %s failed: %s", name, describe(e))
    finally:
        if bed_task and not bed_task.done():
            bed_task.cancel()
        micspool.finish(name, reason, aired=seq, seconds=round(aired, 1))
        log.info("live mic closed for %s: %s (%.0fs on air)", name, reason, aired)
    # The thank-you, only after a break that put a caller on air: an outro to nobody is the
    # relay's own first lesson (onair/relay.py).
    if outro and seq > 0 and not thanked:
        await _station_says(outro)


async def run_mic_air(app: web.Application):
    """cleanup_ctx: watch the store for a call asking for the mic, and air it."""
    interval = float(os.environ.get("MIC_AIR_INTERVAL", "0.3"))
    # <= 0 disables the watcher, as the listener sampler's own switch does: the suite
    # builds the real app and must not start a loop that reaches for a station.
    if interval <= 0:
        yield
        return
    running: dict[str, asyncio.Task] = {}
    # Whatever was waiting when this process last stopped is not resumed. Its socket died with
    # that process, and re-arming now would put an old call on air at some later track change
    # with nobody expecting it. Closed with the reason, so the record of that call can say so.
    for stale in micspool.sessions():
        micspool.finish(stale, "Talk Wave restarted before this could air")

    async def loop() -> None:
        swept = 0.0
        while True:
            try:
                for name in micspool.sessions():
                    if name not in running or running[name].done():
                        running[name] = asyncio.create_task(air(name))
                if time.time() - swept > 60:
                    swept = time.time()
                    micspool.sweep()
            except Exception as e:                                 # noqa: BLE001
                log.debug("mic watcher tick failed: %s", describe(e))
            await asyncio.sleep(interval)

    task = asyncio.create_task(loop())
    yield
    task.cancel()
    for t in running.values():
        t.cancel()
