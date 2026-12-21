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

The station closes a mic by itself too (its limit, a stalled stream, the mixer refusing),
and says why; that reason is what the session's status carries back.

What the audience hears is the same tightened conversation the telnet relay airs, on the
station's official path: the music held instead of ducked, the station's own DJ silent while
the mic is armed or open, and no link into the record after.
"""

from __future__ import annotations

import asyncio
import contextlib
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
}


def _stop_asked(name: str) -> str:
    """Why this session should stop now, or ''. The dump marker is read here as well as in
    the worker: a taped call plays out after its worker has gone."""
    if micspool.killed(name):
        return "pulled off air"
    if chunks.take_dump():
        return "dumped by the operator"
    return ""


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


async def _stream(name: str, mic: _Mic, budget_secs: float) -> tuple[str, int, float]:
    """The mic is open: play the turns. Returns (why it stopped, last turn aired, seconds)."""
    enc = oggopus.OpusOggStream()
    await mic.ws.send_bytes(enc.headers())
    t0 = time.monotonic()
    frames, seq, pcm, pos, tail, aired = 0, 0, b"", 0, 0, 0.0
    budget_frames = int(max(1.0, budget_secs) / oggopus.FRAME_SECS)
    while True:
        if mic.state == "closed":
            return _WHY.get(mic.reason, mic.reason or "the station closed the mic"), seq, aired
        why = _stop_asked(name) if frames % 12 == 0 else ""
        if why:
            return why, seq, aired
        if frames >= budget_frames:
            return "the on-air window closed", seq, aired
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
        page = enc.feed(frame)
        if page:
            await mic.ws.send_bytes(page)
        frames += 1
        ahead = t0 + frames * oggopus.FRAME_SECS - LEAD_SECS - time.monotonic()
        if ahead > 0:
            await asyncio.sleep(ahead)


async def air(name: str) -> None:
    """One session, from the ask to the verdict. Never raises: the verdict is the report."""
    from station import StationClient

    sess = micspool.session(name)
    token = secrets_store.get("subwave_mic_token")
    reason, seq, aired = "the mic could not be reached", 0, 0.0
    try:
        async with ClientSession() as http, http.ws_connect(
                mic_ws_url(), headers={"Authorization": f"Bearer {token}"},
                max_msg_size=64 * 1024) as ws:
            mic = _Mic(ws)
            reader = asyncio.create_task(mic.read())
            try:
                await ws.send_json({"type": "arm"})
                if not await mic.wait_for(("armed", "open", "closed", "busy"), ANSWER_SECS):
                    reason = "the station did not answer the arm"
                    return
                if mic.state in ("closed", "busy"):
                    reason = _WHY.get(mic.reason or mic.state, mic.reason or "refused")
                    return
                micspool.write_status(name, state="armed", before=mic.before)
                log.info("live mic armed for %s (before %r)", name, mic.before)
                if sess.get("start") == "fade":
                    st = StationClient()
                    try:
                        await st.fade_out_now()
                    finally:
                        await st.aclose()
                reason = await _wait_open(name, mic)
                if not reason:
                    micspool.write_status(name, state="open", until=mic.until)
                    log.info("live mic open for %s", name)
                    limit = float((await mic_ready()).get("limit") or 0)
                    budget = float(sess.get("budget") or 0) or limit
                    if limit:
                        budget = min(budget, limit - LIMIT_MARGIN_SECS)
                    reason, seq, aired = await _stream(name, mic, budget)
                if mic.state != "closed":
                    await ws.send_json({"type": "close"})
                    await mic.wait_for(("closed",), ANSWER_SECS)
            finally:
                reader.cancel()
    except Exception as e:                                         # noqa: BLE001
        reason = f"the mic could not be reached ({describe(e)})"
        log.warning("live mic session %s failed: %s", name, describe(e))
    finally:
        micspool.finish(name, reason, aired=seq, seconds=round(aired, 1))
        log.info("live mic closed for %s: %s (%.0fs on air)", name, reason, aired)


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
