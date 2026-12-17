"""Cut the call DJ off when its OWN announcement reaches the caller.

The hold has always gated one thing: the DJ's reply to something the caller SAID
(CallAgent.on_user_turn_completed waits on the guard). When the DJ itself puts a line on air - a
shoutout, a dedication, a segment - it keeps talking in the same breath: the tool returns, the
model writes its follow-up, and that follow-up is not a caller turn, so nothing makes it wait. The
tool's answer ASKS for one brief "I'm on air for a moment" and then silence, and the model does
not always oblige. Room 0189f5bba9ed, 2026-12-17: the Marcus shoutout was queued at 04:58:17 and
audible to the caller from about 04:58:24 for 23 seconds, and the call DJ's "That's gone out to
Marcus for you. Hopefully, that helps take the edge off his week a little. I'm still wait-" ran
until 04:58:38 - straight over the station reading it. The operator heard two DJs at once.

The watch loop's hand-over (interrupt, then a hand line) never fires for our own actions, because
mark_on_air closes the gate directly and the loop never sees an edge. This is that edge: once, at
the instant our own voice reaches the caller's ear, whatever the call DJ is still saying or still
writing is cut. No hand line - the tool's answer already had it say one. The come-back at the
hold's end (call/comeback.py) picks the conversation up again, as it does after any break.
"""

from __future__ import annotations

import logging

log = logging.getLogger("callin.agent")


def cut_own_reply(guard, session, state: dict | None, now: float) -> bool:
    """Interrupt the DJ if our own announcement has just become audible. True when it cut."""
    vid = guard._ours_audible(state, now)
    if not vid:
        return False
    guard._cut_id = vid
    if str(getattr(session, "agent_state", "") or "") not in ("speaking", "thinking"):
        return False
    try:
        session.interrupt()
    except Exception as e:                                         # noqa: BLE001
        log.debug("could not cut the DJ for its own announcement: %s", e)
        return False
    log.info("our own announcement is reaching the caller - cut the call DJ's line under it")
    if getattr(guard, "air_log", None):
        guard.air_log.said("cut under our own announcement")
    return True
