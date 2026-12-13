"""A line placed at the change into the caller's own record.

SUB/WAVE 1.36 (#2520) lets a `/dj/say` wait in the queue (`before`, a queued
row's `qid`) and air at the change into that track, in place of its link. On a
call that is the dedication: "play Easy for my mum" put the request in, and the
shoutout went out at once, minutes before the song it belonged to. Placed, it
is said as their record starts, which is when a dedication means anything.

The row is found by the track THIS call queued (`CallActions.last_queued`):
/state does not carry a request's id on its rows, but it does carry the track
id beside the row's own `qid`. The first waiting copy is the one — a row that
has started is `current`, not upcoming, and the station would refuse it anyway.

Only a `qid` that /state handed over is ever sent. A station before 1.36 has no
qid on its rows and would ignore `before` and air the line now; reading the
row first is the capability test, with no extra request to make it.
"""
from __future__ import annotations

import asyncio

from station import StationClient

from ..actions import CallActions

# How long a placed line waits for the request it belongs to: the request
# tool polls its receipt once after 2s, and the late matcher at 3s and 8s.
_RECEIPT_WAITS = (1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0)


# What the station's 409 `reason` means, for the DJ (routes/dj.ts DROP_REFUSALS).
_REFUSED = {
    "not-queued": "their record is no longer in the queue",
    "airing": "their record has already started",
    "break-armed": "a talk break is already lined up in front of their record",
    "mixer-busy": "the mixer was busy at that moment",
}


async def caller_record_row(station: StationClient, actions: CallActions,
                            waits: tuple = _RECEIPT_WAITS) -> tuple[str, str, str]:
    """(qid, title, "") for the row of the record this call queued, or
    ("", title, why) when there is nothing to place the line in front of.

    A model asked for "Easy, for my mum" sends the request and the dedication
    in ONE parallel group, so the line usually arrives before the request's
    receipt has said what was queued. Nothing recorded yet is therefore
    waited on briefly — only ever when the DJ asked to place the line, which
    means it believes a record is coming."""
    for pause in waits:
        if actions.last_queued:
            break
        await asyncio.sleep(pause)
    rec = actions.last_queued or {}
    tid, title = str(rec.get("id") or ""), str(rec.get("title") or "")
    if not tid:
        return "", "", "nothing from this call is waiting in the queue"
    try:
        state = await station.state()
    except Exception:                                          # noqa: BLE001
        state = {}
    rows = (state or {}).get("upcoming")
    if not isinstance(rows, list):
        return "", title, "the station's queue could not be read"
    for row in rows:
        if not isinstance(row, dict):
            continue
        if str(row.get("subsonic_id") or row.get("id") or "") != tid:
            continue
        qid = str(row.get("qid") or "")
        if not qid:
            return "", title, "this station's software can't hold a line for later"
        return qid, title, ""
    return "", title, "their record is no longer waiting in the queue"


def refused_why(result: dict) -> str:
    """The station's placement refusal as a clause."""
    return (_REFUSED.get(str(result.get("reason") or ""))
            or str(result.get("error") or "the station would not hold it"))


def already_placed(title: str) -> str:
    """A second line for a record that already has one held."""
    song = f"\"{title}\"" if title else "their record"
    return (
        f"A line is ALREADY held for {song} and airs as it starts — nothing "
        "more was sent and no action was spent. Don't send another; if they "
        "are asking, just tell them it's set."
    )


def placed_reply(title: str, result: dict) -> str:
    """What the DJ is told when the line is held for the caller's record."""
    secs = (result.get("placed") or {}).get("durationSec")
    length = (f" (about {round(float(secs))} seconds)"
              if isinstance(secs, (int, float)) and secs > 0 else "")
    song = f"\"{title}\"" if title else "their record"
    return (
        f"Held for the right moment: the line{length} airs as {song} starts, "
        "in your own voice, in place of the usual link — NOT now. Tell the "
        "caller it goes out just before their song plays. Nothing is on air "
        "this second, so keep talking with them; don't say it has been heard."
    )
