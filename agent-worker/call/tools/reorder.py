"""Moving a waiting track: "play mine next", "bump it up", "push that one back".

Until SUB/WAVE 1.36 the station had no reorder at all, so the only honest answer to "can it go
on next?" was a cancel and a re-queue to the back, which is the opposite. 1.36 gave the
operator's console Play next and one-place moves (`POST /dj/queue/move`, subwave-pro#26 S2),
and this is that press on the phone.

It rides the cancel switch (`allow_cancel_queue`, the panel's "Edit the queue") rather than a
switch of its own: the caution is the same one, a queue shared with every other caller, and a
move is the milder half of it (everyone else's record goes back a place; none is taken out).
An operator who lets callers pull tracks has already made the bigger grant.

Every edit names the queue revision it was read at, and the station refuses a stale one with
`queue-changed` and the order now. A queue moves on its own (a track ends, the picker commits
the next) between our /state read and the press, so one refusal of that kind is retried at once
against the order the refusal carried; a second is reported. A move that changes nothing
(already there) is not an action and spends no slot.
"""

from __future__ import annotations

from station import StationClient

from ..actions import CallActions
from .removal import _pick_to_cancel

# The station's steps (schemas/queue-edit.ts QUEUE_MOVE_STEPS), with the words a caller uses.
_STEPS = {
    "next": "next", "first": "next", "front": "next", "top": "next",
    "up": "up", "earlier": "up", "sooner": "up",
    "down": "down", "later": "down", "back": "down",
}

_SAID = {"next": "to the front of the queue", "up": "up one place", "down": "back one place"}


def _row_id(row: dict) -> str:
    return str(row.get("subsonic_id") or row.get("id") or "")


def _find_row(upcoming: list, id: str, title: str, actions: CallActions) -> dict:
    """The waiting row the caller means: an id, a title (this call's own rows first, the same
    shared-queue rule as the cancel), or with neither the record this call queued last."""
    if id:
        return next((r for r in upcoming if _row_id(r) == id), {})
    if title.strip():
        return _pick_to_cancel(upcoming, title, actions.queued_ids)
    mine = str((actions.last_queued or {}).get("id") or "")
    return next((r for r in upcoming if mine and _row_id(r) == mine), {})


def _place(upcoming, qid: str):
    """(1-based place, airsAt) of the row with this qid in the order the station answered."""
    for n, r in enumerate(upcoming if isinstance(upcoming, list) else [], start=1):
        if isinstance(r, dict) and str(r.get("qid") or "") == qid:
            return n, r.get("airsAt")
    return None, None


def build_reorder_tools(cfg: dict, station: StationClient, actions: CallActions) -> list:
    """The move tool. Caller (music.build_library_tools) has already decided the cancel switch
    is on and the credentials exist."""
    from livekit.agents import llm as lk_llm

    @lk_llm.function_tool(name="subwave_move_in_queue")
    async def move_in_queue(title: str = "", id: str = "", to: str = "next") -> str:
        """Move a track that is WAITING in the queue — "can mine go on next?", "bump it up",
        "push that one back a bit". `to` is "next" (the front, behind only the one track
        already on its way to air), "up" or "down" (one place). Leave title and id empty to
        move the record THIS caller queued most recently. It cannot touch the track on air or
        the one already cued up. The queue is shared: moving one up puts everyone else's back
        a place, so move only what the caller asks you to, never to tidy up."""
        step = _STEPS.get(str(to or "next").strip().lower())
        if not step:
            return ("Say where it goes: \"next\", \"up\" one place or \"down\" one place. "
                    "Ask the caller if you aren't sure.")
        if actions.at_limit():
            return actions.refusal()
        with actions.claim():
            return await _move(str(title or ""), str(id or "").strip(), step)

    def _refused(res: dict, named: str, step: str) -> str:
        """The station's no, in words the DJ can say. Nothing moved in any of them."""
        reason = str(res.get("reason") or "")
        if reason == "unsupported":
            actions.denied("unavailable", "this station can't reorder its queue")
            return ("This station's software can't reorder its queue, so nothing moved. "
                    "Tell the caller plainly; it will play where it is.")
        if reason == "already-playing":
            return (f"Too late to move \"{named}\" — it is already on its way to air, so "
                    "it plays next anyway. Tell the caller that.")
        if reason == "ai-pick":
            actions.denied("refused", res.get("error") or reason)
            return ("Nothing moved: that one is the station's own pick, and in Auto the "
                    "station keeps its own picks in their places. Only a caller's or the "
                    "operator's tracks move. Say so plainly.")
        if reason == "out-of-range":
            return (f"\"{named}\" can't go {_SAID[step]} from where it is — it's already "
                    "at that end of the queue. Nothing changed; tell the caller.")
        return actions.station_refused(res, f"\"{named}\" didn't move")

    async def _move(title: str, id: str, step: str) -> str:
        from .music import _when_it_plays

        state = await station.state()
        upcoming = [r for r in ((state or {}).get("upcoming") or []) if isinstance(r, dict)]
        row = _find_row(upcoming, id, title, actions)
        named = str(row.get("title") or title or "that track")
        if not row:
            if not (id or title.strip()):
                return ("Nothing this caller queued is waiting in the queue — it may have "
                        "played already. Ask which track they mean rather than guessing.")
            return (f"Nothing called \"{title or id}\" is waiting in the queue — it may have "
                    "played already, or it never went in. Tell the caller what you see; do "
                    "not say you moved it.")
        qid, rev = str(row.get("qid") or ""), str((state or {}).get("queueRev") or "")
        res = await station.move_queued(qid, step, rev)
        if res.get("reason") == "queue-changed" and res.get("queueRev"):
            # The queue moved on by itself between the read and the press. Once, against the
            # order the refusal carried, and only if the row is still in it.
            if _place(res.get("upcoming"), qid)[0]:
                res = await station.move_queued(qid, step, str(res["queueRev"]))
        if not res.get("ok"):
            return _refused(res, named, step)
        place, airs_at = _place(res.get("upcoming"), qid)
        when = _when_it_plays(place, airs_at)
        if not res.get("moved"):
            return (f"\"{named}\" is already there — nothing needed moving. {when}")
        actions.note("move", f"\"{named}\" {_SAID[step]}")
        behind = (" One track was already on its way to air, so it goes right after that."
                  if res.get("landedAfterCommitted") else "")
        return (f"Moved \"{named}\" {_SAID[step]}.{behind} {when} Say it plainly, and don't "
                "promise a time the queue can still change.")

    return [move_in_queue]
