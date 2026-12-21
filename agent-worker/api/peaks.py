"""The record's real shape under the player's clock: GET /player/peaks.

SUB/WAVE 1.37 serves a listener's player the waveform of the track on air (`GET
/now-playing/peaks`, #2585/#2587): bars across the whole file, and the span of it this play
actually airs (`cueInMs`/`cueOutMs` — a trimmed silence, a length cap, a fade at a show
boundary). The card's clock counts from the start of what airs, so the bars are cut to that span
here and thinned to what a 300px bar can show; the card draws them as the shape of its progress
bar and fills them as the record plays.

Proxied for the same reason /cover and /player/lyrics are: the listener's browser often cannot
reach the station. One station read per record: the answer is the same for the whole play, so
it is held by song id, and a station without the route is remembered as one for a while instead
of being asked on every track.

The card names the record it is showing by title, and the answer names the record the bars are
for. The station's on-air edge runs ahead of what a listener hears by the stream's buffer, so
right at a change the two can differ; the card then draws nothing and asks again shortly.
"""

from __future__ import annotations

import logging
import math
import time

from aiohttp import web

from api.player import _door
from api.wire import _cors
from log_setup import describe

log = logging.getLogger("callin.token")

# Bars the card draws, and bars asked of the station (more, so cutting to the aired span keeps
# its resolution). The station caps a request at 2000.
CARD_BARS = 64
ASK_BARS = 256
# Answers held, newest last; a play is minutes long, and only the current one is ever asked.
_HELD_MAX = 6
# How long a station without the route is taken at its word.
_UNSUPPORTED_SECS = 600.0

_held: dict[str, dict] = {}
_unsupported_until = {"t": 0.0}


def aired_bars(answer: dict, n: int = CARD_BARS) -> list[float] | None:
    """The station's bars cut to the span this play airs and thinned to `n`, each the loudest
    of the bars it covers (a thin drop must not vanish), or None when there is nothing to draw."""
    peaks = answer.get("peaks")
    try:
        dur = float(answer.get("durationMs") or 0)
    except (TypeError, ValueError):
        dur = 0.0
    if not isinstance(peaks, list) or not peaks or dur <= 0:
        return None
    vals = []
    for p in peaks:
        try:
            vals.append(min(1.0, max(0.0, float(p))))
        except (TypeError, ValueError):
            vals.append(0.0)

    def ms(key, default):
        try:
            v = float(answer.get(key))
        except (TypeError, ValueError):
            return default
        return v if v > 0 else default

    cue_in, cue_out = ms("cueInMs", 0.0), min(ms("cueOutMs", dur), dur)
    a = min(len(vals) - 1, int(len(vals) * cue_in / dur))
    b = max(a + 1, math.ceil(len(vals) * cue_out / dur))
    span = vals[a:b]
    out = []
    for i in range(n):
        lo = int(i * len(span) / n)
        hi = max(lo + 1, int((i + 1) * len(span) / n))
        out.append(round(max(span[lo:hi]), 2))
    return out if any(out) else None


async def _for_on_air() -> dict:
    """{title, bars} for the record the station has on air; `final` when asking again during
    this play would not help (no library id, not measured, a station without the route)."""
    from station import StationClient

    st = StationClient()
    try:
        np = await st.now_playing()
        track = (np or {}).get("nowPlaying") or {}
        title = str(track.get("title") or "")
        song = str(track.get("subsonic_id") or track.get("id") or "")
        if not song or time.time() < _unsupported_until["t"]:
            return {"title": title, "bars": None, "final": True}
        if song in _held:
            return {"title": title, **_held[song]}
        got = await st.now_playing_peaks(song, ASK_BARS)
    except Exception as e:                                         # noqa: BLE001
        log.info("player peaks unavailable (%s)", describe(e))
        return {"title": "", "bars": None}
    finally:
        await st.aclose()
    if got.get("unsupported"):
        _unsupported_until["t"] = time.time() + _UNSUPPORTED_SECS
        return {"title": title, "bars": None, "final": True}
    if not got:
        # A 409 (it left the air between the two reads) or a hiccup: ask again, not held.
        return {"title": title, "bars": None}
    shape = {"bars": aired_bars(got), "final": True}
    _held[song] = shape
    while len(_held) > _HELD_MAX:
        _held.pop(next(iter(_held)))
    return {"title": title, **shape}


async def handle_player_peaks(request: web.Request) -> web.Response:
    """GET /player/peaks — the on-air record's waveform, cut to what airs."""
    refuse = _door(request)
    if refuse:
        return refuse
    return _cors(request, web.json_response(await _for_on_air()))
