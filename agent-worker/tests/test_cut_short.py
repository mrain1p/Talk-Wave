"""Something was cut short, and somebody still has to be told the truth about it.

A call that failed before the DJ picked up, a text-line turn that timed out inside a station
write, a request whose body was not what the handler assumed. Each used to end with nothing
written down, or with a sentence that was wrong (review, 2026-12-16).
"""

from __future__ import annotations

import asyncio
import types
import unittest
from unittest import mock


class TestACallNobodyAnsweredStillLeavesARecord(unittest.TestCase):
    """The record is written by a shutdown callback that is only registered once the
    session has started. A call that died in prepare() or start() — no provider picked, a
    missing key — rang for 40 seconds on the caller's side and left /calls empty."""

    def _call(self, started=False, cfg=None, record=True):
        rec = mock.Mock() if record else None
        return types.SimpleNamespace(record=rec, cfg=cfg if cfg is not None else {},
                                     _started=started)

    def test_it_is_written_with_the_reason(self):
        from call import unanswered

        call = self._call(cfg={"record_keep": 40})
        with self.assertLogs("callin.agent", level="ERROR"):
            unanswered.note(call, ValueError("no AI provider is configured"))
        call.record.problem.assert_called_once()
        self.assertIn("no AI provider is configured", call.record.problem.call_args[0][0])
        call.record.write.assert_called_once_with(
            reason="failed before the DJ answered", keep=40)

    def test_a_started_call_is_left_to_its_own_shutdown(self):
        # Past _attach_behaviours the shutdown callback owns the write. The problem line
        # still goes on the record it is about to write.
        from call import unanswered

        call = self._call(started=True)
        with self.assertLogs("callin.agent", level="ERROR"):
            unanswered.note(call, RuntimeError("tts would not build"))
        call.record.problem.assert_called_once()
        call.record.write.assert_not_called()

    def test_an_operator_who_turned_records_off_gets_nothing_on_disk(self):
        from call import unanswered

        call = self._call(cfg={"record_calls": False})
        with self.assertLogs("callin.agent", level="ERROR"):
            unanswered.note(call, RuntimeError("x"))
        call.record.write.assert_not_called()

    def test_it_never_raises_into_the_job(self):
        from call import unanswered

        with self.assertLogs("callin.agent", level="ERROR"):
            unanswered.note(self._call(record=False), RuntimeError("died in _resolve"))
        broken = self._call()
        broken.record.write.side_effect = OSError("disk full")
        with self.assertLogs("callin.agent", level="WARNING"):
            unanswered.note(broken, RuntimeError("x"))

    def test_the_worker_wraps_both_steps_and_the_failure_still_propagates(self):
        import inspect

        import main
        from call import unanswered

        body = inspect.getsource(main.entrypoint)
        block = body[body.index("with unanswered.noted(call):"):body.index("await call.greet()")]
        self.assertIn("await call.prepare(", block)
        self.assertIn("await call.start()", block)

        call = self._call()
        with self.assertLogs("callin.agent", level="ERROR"), self.assertRaises(ValueError):
            with unanswered.noted(call):
                raise ValueError("no AI provider is configured")
        call.record.write.assert_called_once()


class TestATextTurnCutOffMidActionSaysSo(unittest.TestCase):
    """The reply timeout and a station write's own timeout are both 45 seconds by default.
    On a stalled station the turn's wait_for fires first and cancels the tool mid-POST: the
    station may well have queued, skipped or pinned. The tool's line was never written
    (`except Exception` does not see a cancellation), and the caller was told "give me
    another go", which sent it twice."""

    def test_the_interrupted_tool_writes_its_own_line(self):
        from chat import session as chat_session

        notes = []
        fake = types.SimpleNamespace(
            id="c1", owes_action=True, cut_off="",
            _note_tool=lambda name, result, args=None, failed=False: notes.append(
                (name, result, failed)))

        async def stalled(**_kw):
            await asyncio.Event().wait()

        call = types.SimpleNamespace(name="skip_track", arguments="{}")

        async def scenario():
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(
                    chat_session.ChatSession._run_tool(fake, {"skip_track": stalled}, call),
                    0.05)

        asyncio.run(scenario())
        self.assertEqual([("skip_track", chat_session.CUT_OFF, True)], notes)
        self.assertEqual("skip_track", fake.cut_off)
        # A promise is still owed: nothing confirmed that the action happened.
        self.assertTrue(fake.owes_action)

    def _timed_out_turn(self, inside_a_tool: bool):
        from api import chat as api_chat

        sent = []

        class Socket:
            async def send_json(self, payload):
                sent.append(payload)

        chat = types.SimpleNamespace(id="c1", lock=asyncio.Lock(), cut_off="", problems=[])

        async def turn(_put):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                if inside_a_tool:
                    chat.cut_off = "queue_track"
                raise

        async def scenario():
            with self.assertLogs("callin.chat", level="WARNING"):
                await api_chat._run_turn(Socket(), chat, turn,
                                         {"chat_reply_timeout_secs": 0.05})

        asyncio.run(scenario())
        return api_chat, chat, [p for p in sent if p.get("type") == "done"]

    def test_the_caller_is_not_told_to_ask_again(self):
        api_chat, chat, done = self._timed_out_turn(inside_a_tool=True)
        self.assertEqual([api_chat.SLOW_STATION], [p["text"] for p in done])
        self.assertIn("may still have gone through", api_chat.SLOW_STATION)
        self.assertEqual("", chat.cut_off, "the flag must not leak into the next turn")

    def test_a_slow_model_keeps_its_old_sentence(self):
        _api_chat, _chat, done = self._timed_out_turn(inside_a_tool=False)
        self.assertEqual(1, len(done))
        self.assertIn("Still digging", done[0]["text"])


class TestABodyThatIsNotAnObjectIsNotACrash(unittest.TestCase):
    """`[1]`, `"x"` and `null` are valid JSON. Every handler that called `.get()` on
    whatever request.json() answered was a 500 one curl away, including the public
    /call-feedback and both password routes."""

    def _request(self, answer):
        class Request:
            headers: dict = {}
            remote = "1.2.3.4"
            can_read_body = True

            async def json(self):
                if isinstance(answer, Exception):
                    raise answer
                return answer

        return Request()

    def test_anything_but_an_object_reads_as_empty(self):
        from api.wire import json_body

        for junk in ([1], "x", None, 7, ValueError("not json")):
            self.assertEqual({}, asyncio.run(json_body(self._request(junk))), repr(junk))
        self.assertEqual({"a": 1}, asyncio.run(json_body(self._request({"a": 1}))))

    def test_no_handler_calls_get_on_an_unchecked_body(self):
        # Every `await request.json()` left in api/ is followed, before the body is used,
        # by an isinstance check. A new handler either uses json_body or says why not.
        import re

        from tests.support import AGENT_WORKER

        loose = []
        for path in sorted((AGENT_WORKER / "api").glob("*.py")):
            src = path.read_text(encoding="utf-8")
            for m in re.finditer(r"(\w+) = await request\.json\(\)", src):
                after = src[m.end():m.end() + 700]
                if path.name == "wire.py" or f"isinstance({m.group(1)}, dict)" in after:
                    continue
                loose.append(f"{path.name}: {m.group(1)}")
        self.assertEqual([], loose, "request.json() used without checking it is an object")

    def test_the_password_routes_refuse_a_list(self):
        from api import auth as api_auth

        for handler in (api_auth.handle_set_password, api_auth.handle_guest_login):
            response = asyncio.run(handler(self._request(["admin"])))
            self.assertEqual(400, response.status, handler.__name__)


class TestAStationAnswerThatIsNotAnObjectIsAnEmptyRead(unittest.TestCase):
    """Every station read is asked for an object and `.get()`-ed. A 200 carrying `null` or
    a list (a proxy in the way, a route that changed shape) raised AttributeError out of
    snapshot() into the call's setup, which is the call that rings and is never answered.
    HTML and broken JSON were already caught; only valid non-object JSON got through."""

    def _read(self, method, body):
        import httpx

        import station as station_mod

        async def run():
            client = station_mod.StationClient(base_url="http://station")
            client._client = httpx.AsyncClient(
                base_url="http://station",
                transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=body)))
            try:
                return await getattr(client, method)()
            finally:
                await client.aclose()

        return asyncio.run(run())

    def test_null_and_a_list_read_as_nothing(self):
        for body in (None, [1, 2], "ok", 3):
            self.assertEqual({}, self._read("now_playing", body), repr(body))
            self.assertEqual([], self._read("personas", body), repr(body))

    def test_an_object_is_still_an_object(self):
        self.assertEqual({"nowPlaying": {"title": "x"}},
                         self._read("now_playing", {"nowPlaying": {"title": "x"}}))
