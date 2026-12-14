"""What happens to a caller's action after its tool has answered.

Split out of call/actions.py (2026-12-13), which crossed the 600-line
ceiling when SUB/WAVE 1.36's follow-ups landed: the record a dedication is
held for, a request the station turns down after it was carded, and the text
line's cards that wait for the caller's next turn. CallActions inherits this;
nothing else should.
"""

from __future__ import annotations

import logging

log = logging.getLogger("callin.agent")


class ActionFollowUps:
    """The ledger's after-the-fact half. Uses CallActions' count, tier,
    LABELS, _room and _deliver."""

    def _init_followups(self) -> None:
        # The text line only: False between typed turns, True during one;
        # None on a call, which always has the room. A card a background task
        # raises between turns (the late follower's correction) has no live
        # sink then — the per-turn on_note is stale — so it waits here for
        # the next turn to deliver (review, 2026-12-13).
        self.in_turn: bool | None = None
        self.late_cards: list[dict] = []
        # {id, title} of the last single record THIS call put in the queue
        # (a request the station placed, or an exact queue), so a dedication
        # can be placed at the change into it (call/tools/placed.py).
        self.last_queued: dict | None = None
        # Queue rows (qid) that already have a line held before them: one
        # per record, so a reassurance cannot place a second one.
        self.placed_before: set[str] = set()
        # Request ids whose final answer (not placed, or a booth reply) the
        # DJ has already been handed by subwave_request_status, so the late
        # follower does not announce the same refusal again as news.
        self.settled_rids: set[str] = set()
        # Request ids that put up a "Song request scheduled" card while the
        # station was still matching them (the 'pending' answers in
        # call/tools/music.py), and those already corrected — so a late no
        # corrects its own card, once, and never one that was not shown.
        self.carded_rids: set[str] = set()
        self._fell_through: set[str] = set()

    def begin_turn(self, on_note) -> None:
        """A typed turn starts: its card sink, and any correction that was
        raised between turns delivered through it (see in_turn)."""
        self.on_note = on_note
        self.in_turn = True
        for card in self.late_cards:
            on_note(card)
        self.late_cards.clear()

    def end_turn(self) -> None:
        """A typed turn ended: until the next one, background cards wait."""
        self.in_turn = False

    def remember_queued(self, track: dict | None, position=0) -> None:
        """Note the single record this call just put in the queue, for a
        dedication placed before it. Only a NEW entry with an id counts: a
        receipt with no queue position ('standing') added nothing."""
        track = track if isinstance(track, dict) else {}
        if position is None or not track.get("id"):
            return
        self.last_queued = {"id": str(track["id"]),
                            "title": str(track.get("title") or "")}

    def request_fell_through(self, rid, why: str = "") -> None:
        """A carded request the station later did not place: correct it.

        Only for an id that carded ('pending' in music.py), and once per id:
        the status read and the late follower both learn the same no, and a
        request that failed inline never showed a card to correct. The slot
        comes back — the class rule is that a refusal costs the caller
        nothing, and note() charged it on the promise of a match. The day-log
        gets the NEUTRAL label only: `why` is the station's sentence, which
        can quote the caller's own words, and that log is read back to later
        callers (see call/daylog.py). The card carries it; the card dies with
        the call.
        """
        rid = str(rid or "")
        if not rid or rid not in self.carded_rids or rid in self._fell_through:
            return
        self._fell_through.add(rid)
        self.refunded = min(self.count, self.refunded + 1)
        icon, label = self.LABELS["request fell through"]
        log.info("caller action refunded: request %s fell through — %s",
                 rid, why)
        from . import daylog
        daylog.note("request fell through", "a caller's song request",
                    tier=self.tier)
        card = {"kind": "request fell through", "icon": icon, "label": label,
                "detail": str(why or "the station couldn't place it")[:200]}
        if self._room is None and self.in_turn is False:
            self.late_cards.append(card)
        else:
            self._deliver(card)
