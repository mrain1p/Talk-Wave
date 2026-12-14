"""What happens after a request has already answered.

The station resolves a request in the background, so `subwave_request_song`
routinely returns before anyone knows which record it picked. Waiting inline
for the answer is the wrong trade — the tool return is latency the caller hears
as silence — so the tool answers immediately and this module keeps asking.

Split out of music.py at 0.10.104: it is the only thing there that runs after
its tool has returned, it owns the "is the DJ free to say this yet" judgement,
and keeping it inline was pushing the module past the file ceiling for reasons
that had nothing to do with music.
"""

from __future__ import annotations

import asyncio
import logging

from station import StationClient

log = logging.getLogger("callin.agent")

# How long the station gets to say what a request matched, once the inline
# poll has already missed. Observed on a real call (2026-08-08): the station
# matched "Spiders" by Moby some time after the tool's 2s look, so the DJ told
# the caller "something is lined up" and could not name it — the caller had to
# ask, and the DJ had to go digging through station state to answer.
#
# Out to ~170s since SUB/WAVE 1.36 (2026-12-13): a request now always reaches
# an answer within the station's agent deadline plus a 45s fallback reserve
# (routes/request.ts requestResolutionTimeoutMs — 165s on the operator's
# station), with `timeout` / `provider-error` among the endings. Stopping at
# 50s left every slower answer, and every late failure, unheard.
_LATE_MATCH_DELAYS = (3.0, 5.0, 8.0, 13.0, 21.0, 30.0, 40.0, 50.0)

# For how long the poll holds the 'DJ is working' flag. The first stretch is
# the caller waiting on THIS; past it, a long-running resolve must not keep
# the idle watcher from checking on a caller who has gone quiet.
_WORKING_FOR_SECS = 50.0

# How long the announcer waits for a quiet moment before giving up, in
# half-second beats. A caller mid-sentence, a DJ mid-reply or a broadcast
# hold must not be talked over for the sake of naming a song.
_QUIET_BEATS = 40


def _already_named(session, title: str) -> bool:
    """Did the DJ already tell the caller which track it is?

    Exactly what happened on the call that motivated all this: the caller
    asked, the DJ read the answer off station state, and a late announcement
    on top of that would read as the DJ forgetting the conversation.
    """
    needle = str(title or "").casefold()
    if not needle:
        return False
    try:
        items = list(session.history.items)[-12:]
    except Exception:
        return False
    for item in items:
        if getattr(item, "role", None) != "assistant":
            continue
        content = getattr(item, "content", None)
        text = content if isinstance(content, str) else (
            getattr(item, "text_content", "") or "")
        if needle in str(text).casefold():
            return True
    return False


def _ignore(*_a) -> None:
    """remember_queued for a caller with no CallActions (tests, chat)."""


async def _poll(station: StationClient, rid: str, delays, actions):
    """Ask until the station answers. ('queued', st) for a placed or standing
    record, ('refused', st) when it said no — 'failed', or 'answered' in
    words with no track — and (None, {}) when it never said."""
    from .music import read_receipt

    waited = 0.0
    for delay in delays:
        # The caller is waiting on THIS, so hold the 'DJ is working' flag
        # across the early poll — otherwise the idle watcher reads the quiet
        # as the caller having left and asks "still there?" (the Zeppelin
        # call). Only the early poll: see _WORKING_FOR_SECS.
        if actions is not None and waited < _WORKING_FOR_SECS:
            actions.mark_working(delay + 10)
        await asyncio.sleep(delay)
        waited += delay
        try:
            st = await station.request_status(str(rid))
        except Exception:
            continue
        verdict = read_receipt(st)[0]
        if verdict == "failed":
            return "refused", st
        if verdict == "answered":
            return "answered", st
        if verdict in ("queued", "standing"):
            return "queued", st
    return None, {}


async def _quiet_moment(session, air) -> bool:
    """Wait for the DJ to be listening, the caller not mid-word and the
    broadcast off the microphone. False if one never comes."""
    for _ in range(_QUIET_BEATS):
        busy = (
            str(getattr(session, "agent_state", "") or "") != "listening"
            or str(getattr(session, "user_state", "") or "") == "speaking"
            or bool(getattr(air, "on_air", False))
        )
        if not busy:
            return True
        await asyncio.sleep(0.5)
    return False


async def _say_late(session, air, note: str, instructions: str) -> None:
    """One generated line at the next quiet moment, from a bracketed note.

    The bracketed user turn is the same trick the greeting uses: a generation
    prompted by instructions alone, on a history ending in the DJ's own turn,
    is exactly the shape weak models answer by re-saying that turn. The note
    is never spoken and never counts as a caller turn — see handoff.is_prime.
    """
    if not await _quiet_moment(session, air):
        return
    try:
        await session.generate_reply(user_input=note, instructions=instructions)
    except Exception as e:
        log.debug("late-match announcement failed (harmless): %s", e)


async def _settled_late(kind, st, rid, session, air, record, actions) -> None:
    """The station's final no, after the tool told the caller it was being
    matched. 'refused' is a failure (no-match, and since 1.36 timeout and
    provider-error) with the station's own sentence in `message`; 'answered'
    is the booth replying in WORDS with nothing queued — a reply to relay,
    not a reason (review, 2026-12-13). Said once: a caller who already asked
    and heard it through subwave_request_status is not told it again."""
    from .music import read_receipt

    ack = read_receipt(st)[2]
    if record:
        record.tool("subwave_request_song",
                    ("the booth answered in words after the tool returned: "
                     if kind == "answered" else
                     "turned down after the tool returned: ")
                    + (ack or "no reason given"))
    # The card first, and before the early return below: a call with no
    # session to speak through (and the text line) still had a SONG REQUEST
    # SCHEDULED card up for this, and the card is the half that outlives
    # what the DJ says. Once per id, and only if it was carded. On the text
    # line between turns it waits on the ledger and rides the next turn's
    # cards (CallActions.in_turn) — a typed caller who never sends another
    # message never sees it.
    fell = getattr(actions, "request_fell_through", None)
    if fell is not None:
        fell(rid, ack if kind == "refused"
             else "the booth replied instead of queueing a song")
    if session is None or str(rid) in getattr(actions, "settled_rids", ()):
        return
    if actions is not None:
        actions.settled_rids.add(str(rid))
    if kind == "answered":
        note = ("[The booth has just answered the earlier request in words "
                f"and queued NOTHING for it: {ack or '(no words given)'}]")
        how = ("Relay the booth's reply to the caller in one short line in "
               "your own voice. Don't promise a title or a time.")
    else:
        why = f"the station said: {ack}" if ack else "the station gave no reason"
        note = ("[The station has just answered the earlier request: it "
                f"could NOT place it — {why}. Nothing is queued for it.]")
        how = ("Tell the caller, in one short line in your own voice, that "
               "the request didn't go in after all — with the station's "
               "reason only if it gave one; never invent one. Don't promise "
               "it is coming; offer to try something else if it fits.")
    await _say_late(session, air, note, how)


async def _surface_late_match(
    station: StationClient, rid: str, get_session=None, air=None, record=None,
    delays=None, actions=None,
) -> None:
    """Keep asking the station what a request matched, and pass it on.

    Runs in the background after request_song has already answered. If the
    match lands, the DJ volunteers it at the next quiet moment; if the station
    turns it down late, the DJ says so (the tool had already told the caller
    it was being matched); if it never answers, the record says so — a
    request whose title never surfaced is the thing an operator reads the
    transcript to find.
    """
    from .music import _fmt_track, outcome_note, read_receipt, when_it_plays

    kind, st = await _poll(station, rid,
                           _LATE_MATCH_DELAYS if delays is None else delays,
                           actions)
    if kind is None:
        if record:
            record.problem(
                "A request went in but the station never said what it matched, "
                "so the caller was never told the track. Either the station's "
                "resolver is slow past the polling window or the request "
                "matched nothing — check the station's request queue."
            )
        return
    session = get_session() if get_session else None

    if kind in ("refused", "answered"):
        await _settled_late(kind, st, rid, session, air, record, actions)
        return

    _v, track, _ack, position = read_receipt(st)
    # 'substituted' / 'cooldown' change what is true about the pick
    # (music.outcome_note); the late note must carry it too, or the stand-in
    # is announced as the caller's own request.
    note = outcome_note(st)
    getattr(actions, "remember_queued", _ignore)(track, position)
    if record:
        record.tool("subwave_request_song",
                    f"matched after the tool returned: {_fmt_track(track)}")
    if session is None or _already_named(session, track.get("title")):
        return
    when = await when_it_plays(station, position, track.get("id"))
    await _say_late(
        session, air,
        f"[The station has just resolved the earlier request: it matched "
        f"{_fmt_track(track)}. " + (note + " " if note else "") + f"{when}]",
        "Pass the station's pick on to the caller — one short line in your "
        "own voice, and it's queued, not playing yet. If the conversation has "
        "moved on, drop it in lightly and come back to what you were talking "
        "about.")
