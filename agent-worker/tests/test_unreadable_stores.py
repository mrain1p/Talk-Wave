"""A store that is there and cannot be read is not an empty store.

Every store under data/ is read, changed and written back, and every reader answers "empty"
for a file it cannot read. Until 2026-12-16 the write half believed it: one save over an
unreadable settings.json replaced every stored setting with the one key in the patch.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import jsonstore
import secrets_store
import settings as settings_store
from tests.support import _TempStores


def _unopenable(path):
    """Make `path` raise PermissionError on open, the way a mode-000 file on a Synology
    share does. chmod cannot say this on Windows and root ignores it on Linux, so the open
    itself is what is faked — for this one path only."""
    real_open = open
    target = os.path.abspath(str(path))

    def fake(file, *args, **kwargs):
        mode = args[0] if args else kwargs.get("mode", "r")
        if os.path.abspath(str(file)) == target and "r" in mode:
            raise PermissionError(13, "Permission denied", str(file))
        return real_open(file, *args, **kwargs)

    return mock.patch("builtins.open", fake)


class TestAnUnreadableStoreIsNotWrittenOver(unittest.TestCase):
    """The idiom itself: jsonstore.write_atomic(..., guard=True)."""

    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.addCleanup(self._d.cleanup)
        self.path = Path(self._d.name) / "store.json"

    def test_a_file_that_cannot_be_opened_is_left_alone(self):
        self.path.write_text('{"keep": "me"}', encoding="utf-8")
        with _unopenable(self.path):
            with self.assertRaises(jsonstore.StoreUnreadable) as caught:
                jsonstore.write_atomic(self.path, {"only": "this"}, guard=True)
        self.assertEqual({"keep": "me"}, json.loads(self.path.read_text(encoding="utf-8")))
        # The operator reads this sentence in the panel: it has to say what to do.
        self.assertIn("permissions", str(caught.exception))
        self.assertIn("nothing was saved", str(caught.exception))

    def test_the_refusal_is_an_oserror(self):
        # So a caller that already survives a failed write survives this one unchanged.
        self.assertTrue(issubclass(jsonstore.StoreUnreadable, OSError))

    def test_a_damaged_file_is_kept_aside_and_the_save_goes_ahead(self):
        # Refusing here would lock the operator out of saving for good, over a file nobody
        # can use. The bytes are kept, so nothing is lost either way.
        self.path.write_text('{"half": "a fi', encoding="utf-8")
        jsonstore.write_atomic(self.path, {"fresh": 1}, guard=True)
        self.assertEqual({"fresh": 1}, json.loads(self.path.read_text(encoding="utf-8")))
        aside = list(self.path.parent.glob("store.json.damaged-*"))
        self.assertEqual(1, len(aside))
        self.assertEqual('{"half": "a fi', aside[0].read_text(encoding="utf-8"))

    def test_the_wrong_shape_counts_as_damaged(self):
        self.path.write_text("[1, 2]", encoding="utf-8")
        jsonstore.write_atomic(self.path, {"fresh": 1}, guard=True)
        self.assertEqual(1, len(list(self.path.parent.glob("store.json.damaged-*"))))

    def test_an_empty_file_after_a_power_cut_costs_nothing(self):
        self.path.write_text("", encoding="utf-8")
        jsonstore.write_atomic(self.path, {"fresh": 1}, guard=True)
        self.assertEqual({"fresh": 1}, json.loads(self.path.read_text(encoding="utf-8")))

    def test_a_first_write_and_an_ordinary_one_are_untouched(self):
        jsonstore.write_atomic(self.path, {"a": 1}, guard=True)
        jsonstore.write_atomic(self.path, {"a": 2}, guard=True)
        self.assertEqual({"a": 2}, json.loads(self.path.read_text(encoding="utf-8")))
        self.assertEqual([self.path], list(self.path.parent.iterdir()))

    def test_two_processes_do_not_share_a_temp_file(self):
        # data/ has the web process and every call's job process writing. On one shared
        # `<name>.tmp`, one writer's replace could move the other's half-written temp
        # into place. The name carries the pid, and nothing is left behind.
        seen = []
        real_open = open

        def spy(file, *args, **kwargs):
            seen.append(Path(str(file)).name)
            return real_open(file, *args, **kwargs)

        with mock.patch("builtins.open", spy):
            jsonstore.write_atomic(self.path, {"a": 1})
        self.assertIn(f"store.json.{os.getpid()}.tmp", seen)
        self.assertEqual([self.path], list(self.path.parent.iterdir()))

    def test_a_failed_write_leaves_no_temp_file_behind(self):
        with self.assertRaises(TypeError):
            jsonstore.write_atomic(self.path, {"a": object()})
        self.assertEqual([], list(self.path.parent.iterdir()))


class TestASaveCannotWipeWhatItCouldNotRead(_TempStores):
    """The stores that hold what an operator cannot retype: settings and API keys."""

    def test_settings_survive_a_save_over_an_unreadable_file(self):
        settings_store.save({"greeting": "Ring the booth", "max_call_seconds": 420})
        before = Path(settings_store.SETTINGS_PATH).read_text(encoding="utf-8")
        with _unopenable(settings_store.SETTINGS_PATH):
            # What the panel saw: defaults, because the read half says "empty".
            self.assertNotEqual("Ring the booth", settings_store.load().get("greeting"))
            with self.assertRaises(jsonstore.StoreUnreadable):
                settings_store.save({"max_call_seconds": 540})
        self.assertEqual(before, Path(settings_store.SETTINGS_PATH).read_text(encoding="utf-8"))
        self.assertEqual("Ring the booth", settings_store.load().get("greeting"))

    def test_api_keys_survive_a_save_over_an_unreadable_file(self):
        secrets_store.save({"openai_api_key": "sk-test-not-a-real-key"})
        with _unopenable(secrets_store.SECRETS_PATH):
            with self.assertRaises(jsonstore.StoreUnreadable):
                secrets_store.save({"deepgram_api_key": "dg-test-not-a-real-key"})
        self.assertEqual("sk-test-not-a-real-key", secrets_store.get("openai_api_key"))

    def test_a_settings_file_that_is_not_an_object_reads_as_defaults(self):
        # `[]` or `null` from a hand edit used to raise out of _migrate, past the except,
        # into every load() in both processes — and it ended the hush janitor's loop.
        for junk in ("[]", "null", '"text"', "7"):
            Path(settings_store.SETTINGS_PATH).write_text(junk, encoding="utf-8")
            self.assertIsInstance(settings_store.load(), dict, junk)

    def test_the_panel_is_told_instead_of_the_file_being_replaced(self):
        import asyncio

        from api import settings as api_settings

        class Request:
            headers: dict = {}
            remote = "1.2.3.4"

            async def json(self):
                return {"max_call_seconds": 540}

        settings_store.save({"greeting": "Ring the booth"})
        request = Request()
        with mock.patch.object(api_settings, "_write_allowed", return_value=True), \
                _unopenable(settings_store.SETTINGS_PATH):
            response = asyncio.run(api_settings.handle_post_settings(request))
        self.assertEqual(503, response.status)
        self.assertIn("nothing was saved", json.loads(response.body)["error"])
        self.assertEqual("Ring the booth", settings_store.load().get("greeting"))


class TestTheSmallerStoresAreGuardedToo(unittest.TestCase):
    """The premise shelf, the held voicemails and the sound notes share the shape. Each
    is asked the same question: does its write say `guard=True`."""

    def test_every_read_modify_write_store_guards_its_write(self):
        from tests.support import AGENT_WORKER

        for rel in ("settings.py", "secrets_store.py", "openlines/premises.py",
                    "voicemail/deliver.py", "api/sounds.py"):
            src = (AGENT_WORKER / rel).read_text(encoding="utf-8")
            calls = [c for c in src.split("write_atomic(")[1:] if "import" not in c[:20]]
            self.assertTrue(calls, rel)
            for call in calls:
                self.assertIn("guard=True", call.split(")\n")[0] + ")",
                              f"{rel} writes its store back without the guard")

    def test_a_held_message_is_dropped_rather_than_written_over_the_list(self):
        from voicemail import deliver

        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "messages.json"
            path.write_text(json.dumps([{"text": f"m{i}"} for i in range(50)]),
                            encoding="utf-8")
            with mock.patch.object(deliver, "MESSAGES_PATH", path), _unopenable(path), \
                    self.assertLogs("callin.voicemail", level="ERROR"):
                deliver.hold("one more", "DJ")
            self.assertEqual(50, len(json.loads(path.read_text(encoding="utf-8"))))
