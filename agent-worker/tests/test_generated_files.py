"""Files in the repo that a script makes, held to the script that makes them.

The phone sounds under assets/sounds/library/ are two kinds: ten synthesized by
tools/make_library_sounds.py, which is deterministic on purpose so a diff on assets/ always
means the recipe changed, and fourteen public-domain recordings whose receipt is a `source`
field in the hand-kept catalog.json. Nothing checked either promise (2026-12-16 review): a
recipe edit without a regenerate, a WAV dropped in with no receipt, or a catalog entry for a
file that is gone would all have shipped quietly.
"""

from __future__ import annotations

import filecmp
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from tests.support import REPO

LIBRARY = REPO / "assets" / "sounds" / "library"

# Recorded clips that shipped before receipts were kept (6adb152, 2026-08-07: "two dial-up
# handshakes and the Wilhelm scream", sources unnamed). On 2026-12-16 none of them matched,
# by cross-correlation, any of Commons' public-domain or CC0 dial-up recordings or its CC0
# "Wilhelm Scream.ogg", so their origin is unknown. Offered a swap for the Commons versions,
# the operator kept them as they are (2026-12-16). They are listed here rather than waved
# through, and nothing else may join them: a new recorded clip needs its source.
AWAITING_RECEIPT = {
    "dial-up-1.wav": "origin unknown; kept by the operator, 2026-12-16",
    "dial-up-2.wav": "origin unknown; kept by the operator, 2026-12-16",
    "wilhelm.wav": "origin unknown; kept by the operator, 2026-12-16",
}


def _regenerate(into: Path) -> set[str]:
    spec = importlib.util.spec_from_file_location(
        "make_library_sounds", REPO / "tools" / "make_library_sounds.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.OUT = into
    mod.print = lambda *a, **k: None     # it narrates each file; the suite should not
    mod.main()
    return {p.name for p in into.glob("*.wav")}


class TestTheSoundLibraryMatchesWhatMakesIt(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.made_dir = Path(cls._tmp.name)
        cls.made = _regenerate(cls.made_dir)
        cls.shipped = {p.name for p in LIBRARY.glob("*.wav")}
        cls.catalog = json.loads((LIBRARY / "catalog.json").read_text(encoding="utf-8"))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_the_script_still_makes_something(self):
        self.assertGreaterEqual(len(self.made), 10, "the generator stopped writing files")

    def test_every_synthesized_clip_is_what_the_recipe_makes_today(self):
        for name in sorted(self.made):
            with self.subTest(clip=name):
                self.assertIn(name, self.shipped, "the recipe makes a clip that is not committed")
                self.assertTrue(
                    filecmp.cmp(self.made_dir / name, LIBRARY / name, shallow=False),
                    "the committed clip is not what the recipe makes: run "
                    "tools/make_library_sounds.py and commit the result with the recipe change")

    def test_the_catalog_and_the_folder_list_the_same_clips(self):
        self.assertEqual(sorted(set(self.catalog)), sorted(self.shipped))

    def test_every_recorded_clip_carries_its_receipt(self):
        for name in sorted(self.shipped - self.made - set(AWAITING_RECEIPT)):
            with self.subTest(clip=name):
                source = str(self.catalog.get(name, {}).get("source") or "")
                self.assertTrue(source, "a recorded clip with no source in catalog.json")
                self.assertRegex(source.lower(), r"public domain|cc0|pd\b|cc-zero",
                                 "the receipt does not name a licence that needs no attribution")

    def test_the_receipt_ledger_describes_the_repo_as_it_is(self):
        # A clip that leaves, or gains its receipt, comes off the list: the list may not
        # excuse anything that no longer needs excusing.
        for name in sorted(AWAITING_RECEIPT):
            with self.subTest(clip=name):
                self.assertIn(name, self.shipped - self.made)
                self.assertFalse(self.catalog.get(name, {}).get("source"))

    def test_every_suggestion_is_a_slot_that_exists(self):
        import sounds

        for name, entry in sorted(self.catalog.items()):
            if entry.get("suggests"):
                with self.subTest(clip=name):
                    self.assertIn(entry["suggests"], sounds.KINDS)


if __name__ == "__main__":
    unittest.main()
