"""The late match: a request the station resolves AFTER the tool has answered.

Split out of test_music_tools.py at 0.99.56 along the seam its ledger entry
named — the one class here drives call/tools/late_match.py, the background
poller, and nothing else in that module needs it.
"""

from __future__ import annotations

import asyncio
import unittest


class TestALateMatchStillReachesTheCaller(unittest.TestCase):
    """The station's resolver can land after the request tool has already
    answered. Observed on a real call (2026-08-08): the station matched
    "Spiders" by Moby some time after the tool's inline look, so the DJ said
    "something is lined up" and could not name it — the caller had to ask.
    The tool now answers immediately and a background task keeps asking, so
    the DJ can volunteer the pick when it lands."""

    def _bits(self, statuses, dj_history=()):
        """A station that answers request_status from a script, a session that
        records what the DJ is told to say, and a record that keeps receipts."""

        class _Station:
            def __init__(self):
                self.calls = 0

            async def request_status(self, rid):
                i = min(self.calls, len(statuses) - 1)
                self.calls += 1
                return statuses[i]

        class _Item:
            def __init__(self, role, content):
                self.role, self.content = role, content

        class _Session:
            agent_state = "listening"
            user_state = "idle"
            history = type("H", (), {
                "items": [_Item("assistant", t) for t in dj_history]})()

            def __init__(self):
                self.said = []

            async def generate_reply(self, **kw):
                self.said.append(kw)

        class _Record:
            def __init__(self):
                self.problems, self.receipts = [], []

            def problem(self, what):
                self.problems.append(what)

            def tool(self, name, result=""):
                self.receipts.append((name, result))

        return _Station(), _Session(), _Record()

    def _run(self, station, session, rec, delays=(0.01, 0.01)):
        from call.tools import late_match

        asyncio.run(late_match._surface_late_match(
            station, "r1", get_session=lambda: session, record=rec,
            delays=delays))

    def test_a_late_match_is_announced_queued_not_playing(self):
        station, session, rec = self._bits([
            {}, {"track": {"title": "Spiders", "artist": "Moby"},
                 "queuePosition": 2}])
        self._run(station, session, rec)

        self.assertEqual(len(session.said), 1)
        note = session.said[0]["user_input"]
        # The same trick as the greeting: a bracketed situation note, never
        # spoken and never a caller turn — see handoff.is_prime.
        self.assertTrue(note.startswith("[") and note.endswith("]"))
        self.assertIn("Spiders", note)
        self.assertIn("not playing", session.said[0]["instructions"])
        # And the receipt is in the record even though the tool had already
        # returned.
        self.assertTrue(any("Spiders" in r for _, r in rec.receipts))

    def test_a_late_refusal_is_passed_on(self):
        # SUB/WAVE 1.36: a request always ends, and some end in `timeout` or
        # `provider-error` after the tool has told the caller it is being
        # matched. Saying nothing left the caller expecting a song.
        station, session, rec = self._bits([
            {"status": "pending"},
            {"status": "failed", "outcome": "timeout", "message":
             "The request took too long to resolve — try naming the title "
             "and artist."}])
        self._run(station, session, rec)
        self.assertEqual(1, len(session.said))
        note = session.said[0]["user_input"]
        self.assertIn("could NOT place it", note)
        self.assertIn("took too long", note)
        self.assertEqual([], rec.problems)

    def test_a_booth_reply_is_relayed_not_called_a_refusal(self):
        # 'answered' is the booth replying in words with nothing queued — a
        # reply to pass on, not a reason it "could NOT place it".
        station, session, rec = self._bits([
            {"status": "pending"},
            {"status": "resolved", "track": None,
             "ack": "Love that one, I'll work something like it in later."}])
        self._run(station, session, rec)
        note = session.said[0]["user_input"]
        self.assertIn("answered the earlier request in words", note)
        self.assertNotIn("could NOT place it", note)

    def test_a_refusal_with_no_reason_invents_none(self):
        station, session, rec = self._bits([
            {"status": "pending"}, {"status": "failed", "outcome": "timeout"}])
        self._run(station, session, rec)
        note = session.said[0]["user_input"]
        self.assertIn("the station gave no reason", note)
        self.assertNotIn("close enough", note)

    def test_a_refusal_already_heard_is_not_told_again(self):
        # The caller asked "did it go in?" and subwave_request_status already
        # handed the DJ the no: the late follower must stay quiet.
        from call.actions import CallActions
        from call.tools import late_match

        station, session, rec = self._bits([
            {"status": "pending"}, {"status": "failed", "message": "No match."}])
        actions = CallActions(5)
        actions.settled_rids.add("r1")
        asyncio.run(late_match._surface_late_match(
            station, "r1", get_session=lambda: session, record=rec,
            delays=(0.01, 0.01), actions=actions))
        self.assertEqual([], session.said)
        self.assertTrue(rec.receipts, "the record still says what happened")

    def test_the_working_flag_is_held_only_early(self):
        # Past the first stretch, a long resolve must not stop the idle
        # watcher checking on a caller who has gone quiet.
        from call.tools import late_match

        held = []

        class _Actions:
            def mark_working(self, secs):
                held.append(secs)

        class _Station:
            async def request_status(self, rid):
                return {"status": "pending"}
        orig = late_match._WORKING_FOR_SECS
        late_match._WORKING_FOR_SECS = 0.015
        try:
            asyncio.run(late_match._poll(_Station(), "r1", (0.01, 0.01, 0.01),
                                         _Actions()))
        finally:
            late_match._WORKING_FOR_SECS = orig
        self.assertEqual(2, len(held))

    def test_the_poll_reaches_the_stations_ceiling(self):
        # 1.36's resolution ceiling is the agent deadline + 45s (165s on the
        # operator's station); the poll must not give up well short of it.
        from call.tools import late_match

        self.assertGreaterEqual(sum(late_match._LATE_MATCH_DELAYS), 165)

    def test_a_track_the_dj_already_named_is_not_reannounced(self):
        # Exactly the motivating call: the caller asked, the DJ read the
        # answer off station state — announcing it again reads as the DJ
        # forgetting the conversation.
        station, session, rec = self._bits(
            [{"track": {"title": "Spiders", "artist": "Moby"}}],
            dj_history=["It's \"Spiders\" by Moby — bloody perfect, innit?"])
        self._run(station, session, rec)
        self.assertEqual(session.said, [])
        # The receipt still lands; only the announcement is skipped.
        self.assertTrue(rec.receipts)

    def test_a_match_that_never_lands_is_a_problem_line(self):
        # The other half of the operator's complaint: a request whose title
        # never surfaced should be findable without reading every transcript.
        station, session, rec = self._bits([{}])
        self._run(station, session, rec)
        self.assertEqual(session.said, [])
        self.assertTrue(any("never said what it matched" in p
                            for p in rec.problems))

    def test_a_busy_line_is_never_talked_over(self):
        from call.tools import late_match

        station, session, rec = self._bits(
            [{"track": {"title": "Spiders", "artist": "Moby"}}])
        session.user_state = "speaking"          # caller mid-word, forever
        beats = late_match._QUIET_BEATS
        try:
            late_match._QUIET_BEATS = 1
            self._run(station, session, rec)
        finally:
            late_match._QUIET_BEATS = beats
        self.assertEqual(session.said, [])

    def test_a_finished_call_is_left_alone(self):
        # The poller can outlive the call; a session that is already gone
        # must end it quietly.
        station, _, rec = self._bits(
            [{"track": {"title": "Spiders", "artist": "Moby"}}])
        from call.tools import late_match

        asyncio.run(late_match._surface_late_match(
            station, "r1", get_session=lambda: None, record=rec,
            delays=(0.01,)))
        self.assertTrue(rec.receipts)            # the receipt still lands

    def test_library_tools_can_read_the_session_late(self):
        # Same shape as the hang-up tool: tools are built before the
        # AgentSession exists, so the announcer is handed a reader.
        import inspect

        from call.tools.music import build_library_tools

        params = inspect.signature(build_library_tools).parameters
        for name in ("get_session", "air", "record"):
            self.assertIn(name, params)


class TestALateNoCorrectsTheScheduledCard(unittest.TestCase):
    """A request the station took as 'pending' put up SONG REQUEST SCHEDULED
    and spent an action on the promise of a match. When the station later
    refused it (or the booth answered in words and queued nothing), the DJ
    said so — and the card stayed up, a receipt for a song that was never
    coming, with the slot still spent. One correcting card per carded
    request, the slot refunded, and nothing for a request that never carded.
    """

    _REFUSED = {"status": "failed", "outcome": "no-match",
                "message": "Nothing close enough in the crates."}

    def _station(self, final):
        class _Station:
            async def submit_request(self, text, requester):
                return {"requestId": "r1"}

            async def request_status(self, rid):
                return dict(final)
        return _Station()

    def _request_pending(self, actions):
        """Drive subwave_request_song down its 'pending' (ack-only) path,
        with the background follower held back so the test runs it."""
        from unittest import mock

        from call.tools import music

        class _Pending:
            async def submit_request(self, text, requester):
                return {"requestId": "r1"}

            async def request_status(self, rid):
                return {"status": "pending", "ack": "got it"}

        def _hold(coro):
            coro.close()

        with mock.patch.object(music, "_INLINE_POLL_SECS", 0), \
                mock.patch.object(music, "spawn", _hold), \
                mock.patch.object(music, "library_search_needs_mcp",
                                  lambda: False):
            tools = music.build_library_tools(
                {"allow_requests": True}, _Pending(), actions)
            tool = next(t for t in tools
                        if t.info.name == "subwave_request_song")
            asyncio.run(tool(request="Africa by Toto"))
        return tools

    def _cards(self, actions):
        cards = []
        actions.on_note = cards.append
        return cards

    def _follow(self, actions, final):
        from call.tools import late_match

        asyncio.run(late_match._surface_late_match(
            self._station(final), "r1", get_session=lambda: None,
            delays=(0.01,), actions=actions))

    def test_a_late_refusal_posts_one_correction_and_refunds(self):
        from call.actions import CallActions

        actions = CallActions(5)
        cards = self._cards(actions)
        self._request_pending(actions)
        self.assertEqual(["request"], [c["kind"] for c in cards])
        self.assertEqual(1, actions.count)

        # No session to speak through: the card must still go up.
        self._follow(actions, self._REFUSED)
        self.assertEqual(["request", "request fell through"],
                         [c["kind"] for c in cards])
        self.assertIn("crates", cards[-1]["detail"])
        self.assertEqual(1, actions.refunded, "the refused request kept its slot")
        self.assertFalse(actions.at_limit())
        # `count` only rises: a rise is how call/landed and api/chat tell a
        # landing happened this turn (review, 2026-12-13).
        self.assertEqual(1, actions.count)

    def test_a_booth_reply_corrects_without_quoting_it_as_a_reason(self):
        from call.actions import CallActions

        actions = CallActions(5)
        cards = self._cards(actions)
        self._request_pending(actions)
        self._follow(actions, {"status": "resolved", "track": None,
                               "ack": "Love it, something like it later."})
        self.assertEqual("request fell through", cards[-1]["kind"])
        self.assertIn("booth replied", cards[-1]["detail"])

    def test_the_status_read_then_the_follower_is_still_one_card(self):
        from call.actions import CallActions
        from call.tools import reads

        actions = CallActions(5)
        cards = self._cards(actions)
        self._request_pending(actions)
        status = reads.request_status_tool(self._station(self._REFUSED),
                                           actions)
        out = asyncio.run(status())
        self.assertIn("did not go in", out)
        self._follow(actions, self._REFUSED)
        self.assertEqual(1, sum(c["kind"] == "request fell through"
                                for c in cards))
        self.assertEqual(1, actions.refunded, "refunded twice, or not at all")

    def test_a_request_that_never_carded_gets_no_correction(self):
        # Refused inline: the tool said so and noted nothing, so there is
        # no SCHEDULED card to take back and no slot to return.
        from call.actions import CallActions

        actions = CallActions(5)
        actions.note("album", "Hounds of Love")        # an unrelated slot
        cards = self._cards(actions)
        self._follow(actions, self._REFUSED)
        self.assertEqual([], cards)
        self.assertEqual(1, actions.count)


class TestATextCallersCorrectionWaitsForTheirNextTurn(unittest.TestCase):
    """Review, 2026-12-13: on the text line the per-turn card sink is stale
    once the reply has flushed, so a late correction posted then was lost.
    Between turns it waits on the ledger; the next turn delivers it."""

    def test_a_card_raised_between_turns_waits(self):
        from call.actions import CallActions

        actions = CallActions(5)
        seen = []
        actions.on_note = seen.append          # a stale sink from last turn
        actions.carded_rids.add("r1")
        actions.in_turn = False
        actions.request_fell_through("r1", "No match.")
        self.assertEqual([], seen)
        self.assertEqual(["request fell through"],
                         [c["kind"] for c in actions.late_cards])

    def test_the_next_turn_delivers_it_once(self):
        # call/followups.py: begin_turn hands waiting cards to the new
        # turn's sink, then end_turn parks the next ones again.
        from call.actions import CallActions
        from call.followups import ActionFollowUps

        actions = CallActions(5)
        self.assertIsInstance(actions, ActionFollowUps)
        actions.carded_rids.add("r1")
        actions.end_turn()
        actions.request_fell_through("r1", "No match.")
        seen = []
        actions.begin_turn(seen.append)
        actions.begin_turn(seen.append)
        self.assertEqual(["request fell through"], [c["kind"] for c in seen])
        self.assertTrue(actions.in_turn)

    def test_on_a_call_it_goes_straight_out(self):
        from call.actions import CallActions

        actions = CallActions(5)
        seen = []
        actions.on_note = seen.append
        actions.carded_rids.add("r1")          # in_turn None: a call
        actions.request_fell_through("r1", "No match.")
        self.assertEqual(["request fell through"], [c["kind"] for c in seen])
        self.assertEqual([], actions.late_cards)

