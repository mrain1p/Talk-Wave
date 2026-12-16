"""The "Who answers" setting reaches every door, through one resolver.

It pinned phone calls alone. The text line, the answering machine and the card each asked
the station who was live, so a pinned DJ answered the phone while the card and the text
line showed whoever was on air (2026-12-16 review; the operator ruled "yes, everywhere").
"""

from __future__ import annotations

import asyncio
import re
import unittest

import who_answers
from settings_schema import RANDOM_PERSONA
from tests.support import AGENT_WORKER

ROSTER = [{"id": "ash", "name": "Ash", "soul": "dry", "tagline": "late"},
          {"id": "brock", "name": "Brock"}]
LIVE = {"id": "cliff", "name": "Cliff", "soul": "", "tagline": ""}


class _Station:
    def __init__(self, roster=ROSTER, fail=False):
        self.roster, self.fail, self.roster_reads = roster, fail, 0

    async def personas(self):
        self.roster_reads += 1
        if self.fail:
            raise OSError("station is down")
        return self.roster

    async def resolve_live_persona(self):
        return dict(LIVE)


def _resolve(cfg, station=None, **kw):
    return asyncio.run(who_answers.resolve(station or _Station(), cfg, **kw))


class TestWhoAnswersIsOneAnswerForEveryDoor(unittest.TestCase):
    def test_nothing_set_is_whoever_is_live_and_costs_no_roster_read(self):
        st = _Station()
        self.assertEqual(_resolve({"persona_override": ""}, st)["id"], "cliff")
        self.assertEqual(st.roster_reads, 0)

    def test_a_pin_holds_whether_or_not_the_door_may_roll(self):
        for roll in (True, False):
            with self.subTest(roll=roll):
                self.assertEqual(_resolve({"persona_override": "ash"}, roll=roll)["id"], "ash")

    def test_a_pinned_dj_carries_what_the_card_indexes_by_name(self):
        got = _resolve({"persona_override": "brock"})
        self.assertEqual((got["name"], got["tagline"], got["soul"]), ("Brock", "", ""))

    def test_a_roll_is_for_a_conversation(self):
        got = _resolve({"persona_override": RANDOM_PERSONA})
        self.assertIn(got["id"], {"ash", "brock"})

    def test_a_door_with_no_conversation_stays_with_the_live_dj(self):
        # The card is one cached answer for every caller, and voicemail's greeting and
        # its recording are taken by two processes that would each roll their own.
        st = _Station()
        self.assertEqual(_resolve({"persona_override": RANDOM_PERSONA}, st, roll=False)["id"],
                         "cliff")
        self.assertEqual(st.roster_reads, 0)

    def test_a_pin_the_roster_no_longer_has_is_the_live_dj(self):
        self.assertEqual(_resolve({"persona_override": "gone"})["id"], "cliff")

    def test_a_roster_that_cannot_be_read_is_the_live_dj_not_an_error(self):
        with self.assertLogs("callin.station", level="WARNING"):
            got = _resolve({"persona_override": "ash"}, _Station(fail=True))
        self.assertEqual(got["id"], "cliff")

    def test_a_roster_of_junk_is_not_a_crash(self):
        self.assertIsNone(who_answers.pick({"persona_override": "ash"}, [None, "x", {}]))


class TestNoDoorAsksTheStationForItself(unittest.TestCase):
    """The fault was five doors each resolving the DJ their own way. A sixth would do it
    again without a test going red, so the direct read is listed and counted."""

    # Who may still ask the station who is live, and why.
    LIVE_ON_PURPOSE = {
        "who_answers.py": "the fallback every door ends on",
        "station.py": "defines it",
        "openlines/director.py": "the station's own DJ speaking on air, not a door",
        "api/diagnostics.py": "checks that report what the station is doing right now",
    }

    def test_only_the_listed_modules_read_the_live_dj_directly(self):
        found = set()
        for path in AGENT_WORKER.rglob("*.py"):
            rel = path.relative_to(AGENT_WORKER).as_posix()
            if rel.startswith(("tests/", "test_")) or rel == "scripted_call.py":
                continue
            if re.search(r"\.resolve_live_persona\(", path.read_text(encoding="utf-8")):
                found.add(rel)
        self.assertEqual(found - set(self.LIVE_ON_PURPOSE), set(),
                         "resolve through who_answers, or the operator's pin misses this door")
        self.assertEqual(set(self.LIVE_ON_PURPOSE) - found - {"station.py"}, set(),
                         "an entry here no longer reads the live DJ: delete it")

    def test_the_setting_is_read_in_one_place(self):
        readers = sorted(
            p.relative_to(AGENT_WORKER).as_posix() for p in AGENT_WORKER.rglob("*.py")
            if "tests" not in p.parts
            and re.search(r"""get\(["']persona_override["']\)""", p.read_text(encoding="utf-8")))
        self.assertEqual(readers, ["who_answers.py"])

    def test_each_door_resolves_through_it(self):
        doors = {
            "call/session.py": "who_answers.pick(self.cfg, snap[\"personas\"])",
            "chat/session.py": "who_answers.resolve(station, settings_store.load())",
            "voicemail/capture.py": "who_answers.resolve(station, cfg, roll=False)",
            "api/voicemail.py": "who_answers.resolve(station, cfg, roll=False)",
            "api/live.py": "who_answers.resolve(station, cfg, roll=False)",
        }
        for rel, call in doors.items():
            with self.subTest(door=rel):
                self.assertIn(call, (AGENT_WORKER / rel).read_text(encoding="utf-8"))
