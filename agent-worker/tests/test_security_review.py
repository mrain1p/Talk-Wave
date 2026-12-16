"""The 2026-12-16 security review, held: each gap it found, and the test that keeps it shut.

None of these was a break-in. Each was a place where the code did less than the panel or
docs/security.md said it did: a permission a route never consulted, a limit a second door
walked around, a public read that answered a question the lockout was meant to guard.
"""

from __future__ import annotations

import asyncio
import inspect
import os
import re
import unittest
from unittest import mock

import settings as settings_store
from tests.support import AGENT_WORKER, REPO, _FakeRequest, _TempStores


def _src(rel: str) -> str:
    return (AGENT_WORKER / rel).read_text(encoding="utf-8")


class TestThePlayersButtonsAnswerToThePermissionMatrix(_TempStores):
    """The heart and the request box checked their view switch and nothing else. Likes or
    requests set to guest, admin or off were still open to anyone who posted directly."""

    def test_the_two_abilities_follow_their_two_rows(self):
        from api.player import _abilities

        cfg = {**settings_store.load(), "allow_favorite": "guest", "allow_requests": "off"}
        self.assertFalse(_abilities(cfg, "open")["like"])
        self.assertTrue(_abilities(cfg, "guest")["like"])
        self.assertFalse(_abilities(cfg, "admin")["request"])

    def test_the_shipped_defaults_change_nothing(self):
        from api.player import _abilities

        got = _abilities(settings_store.load(), "open")
        self.assertTrue(got["like"] and got["request"])

    def test_both_handlers_ask(self):
        from api import player

        self.assertIn('_tier_refusal(request, settings_store.load(), "like")',
                      inspect.getsource(player.handle_player_like))
        self.assertIn('_tier_refusal(request, settings_store.load(), "request")',
                      inspect.getsource(player.handle_player_request))


class TestTheDayLogCarriesNoCallerWords(unittest.TestCase):
    """The like copied `title` from the request body into the day log, which the DJ reads
    back on later calls: 80 characters of a stranger's choosing, in an admin's prompt."""

    def test_no_receipt_is_named_from_the_request_body(self):
        self.assertEqual(_src("api/player.py").count('(body or {}).get("title")'), 0)
        self.assertEqual(_src("api/player.py").count("await _title_on_air("), 2)

    def test_the_name_is_the_stations_and_only_for_the_record_on_air(self):
        from api import player

        class _Station:
            async def now_playing(self):
                return {"nowPlaying": {"id": "s1", "title": "Harvest Moon"}}

            async def aclose(self):
                pass

        with mock.patch("station.StationClient", _Station):
            self.assertEqual(asyncio.run(player._title_on_air("s1")), "Harvest Moon")
            self.assertEqual(asyncio.run(player._title_on_air("")), "Harvest Moon")
            # A different record than the one on air: no name beats the wrong name.
            self.assertEqual(asyncio.run(player._title_on_air("s2")), "")


class TestTheStudioObeysTheMachinesLimits(_TempStores):
    """Record-and-send had no pause, no ceiling and no pace, beside a voicemail call that
    has all three."""

    def setUp(self):
        super().setUp()
        from api import tokens

        self.tokens = tokens
        for store in (tokens._recent_mints, tokens._takes, tokens._caller_last, tokens._live_calls):
            store.clear()
        self.addCleanup(tokens._recent_mints.clear)
        self.addCleanup(tokens._takes.clear)

    def _ask(self, cfg, sending=False, ip="1.2.3.4"):
        return self.tokens.soundbite_refusal(
            _FakeRequest(ip), {**settings_store.load(), **cfg}, sending=sending)

    def test_a_paused_line_takes_no_soundbites(self):
        self.assertIn("closed", self._ask({"calls_paused": True}) or "")

    def test_a_send_counts_against_the_hour_and_the_next_is_refused(self):
        cfg = {"calls_per_hour": 2, "calls_per_day": 0, "caller_cooldown_secs": 0}
        self.assertIsNone(self._ask(cfg, sending=True))
        self.assertIsNone(self._ask(cfg, sending=True))
        self.assertTrue(self._ask(cfg, sending=True))

    def test_a_take_is_not_counted_and_the_cooldown_does_not_stop_a_retake(self):
        cfg = {"calls_per_hour": 1, "calls_per_day": 0, "caller_cooldown_secs": 600}
        self.tokens._caller_last["1.2.3.4"] = __import__("time").time()
        self.assertIsNone(self._ask(cfg))
        self.assertIsNone(self._ask(cfg))
        self.assertEqual(self.tokens._recent_mints, [])

    def test_takes_are_paced_per_caller(self):
        cfg = {"calls_per_hour": 0, "calls_per_day": 0, "caller_cooldown_secs": 0}
        for _ in range(self.tokens._TAKES_PER_CALLER):
            self.assertIsNone(self._ask(cfg))
        self.assertIn("takes", self._ask(cfg) or "")
        self.assertIsNone(self._ask(cfg, ip="5.6.7.8"))

    def test_both_routes_ask(self):
        src = _src("api/voicemail.py")
        self.assertIn("tokens.soundbite_refusal(request, settings_store.load(), sending=False)", src)
        self.assertIn("tokens.soundbite_refusal(request, settings_store.load(), sending=True)", src)


class TestThePublishedSecretIsRefused(unittest.TestCase):
    """The secret in livekit.example.yaml signs every join token, and the tier rides in the
    room that token names. A deployment still on it hands out admin-tier calls."""

    def test_the_placeholder_stops_the_process_with_the_fix_in_the_sentence(self):
        from api import env

        with mock.patch.dict(os.environ, {"LIVEKIT_API_SECRET": env.PUBLISHED_SECRET}):
            with self.assertRaises(SystemExit) as stop:
                env.refuse_published_secret()
        self.assertIn("livekit.yaml", str(stop.exception))

    def test_a_real_secret_and_no_secret_both_start(self):
        from api import env

        for value in ("a-long-random-secret-nobody-published", ""):
            with mock.patch.dict(os.environ, {"LIVEKIT_API_SECRET": value}):
                self.assertIsNone(env.refuse_published_secret())

    def test_it_is_the_string_the_example_file_ships(self):
        from api import env

        self.assertIn(f"devkey: {env.PUBLISHED_SECRET}",
                      (REPO / "livekit.example.yaml").read_text(encoding="utf-8"))

    def test_both_entrypoints_ask_before_they_serve(self):
        for rel, before in (("main.py", "cli.run_app("), ("token_server.py", "web.run_app(")):
            with self.subTest(entry=rel):
                tail = _src(rel)[_src(rel).index('if __name__ == "__main__":'):]
                self.assertLess(tail.index("refuse_published_secret()"), tail.index(before))


class TestGuessingAtThePublicReadCoolsDown(unittest.TestCase):
    """/live answers open, guest or admin for whatever key it is sent. Paced at a flat six
    a minute it was good for 8,600 guesses a day per address."""

    def setUp(self):
        from api import tier_pace as auth

        self.auth = auth
        auth._tier_hashes.clear()
        auth._tier_cooling.clear()
        self.addCleanup(auth._tier_hashes.clear)
        self.addCleanup(auth._tier_cooling.clear)

    def _spend(self, ip):
        with self.assertLogs("callin.token", level="WARNING"):
            for _ in range(self.auth._TIER_HASHES_PER_IP):
                self.auth._tier_hash_missed(ip)

    def test_a_spent_allowance_cools_the_address_past_the_window(self):
        self._spend("9.9.9.9")
        until = self.auth._tier_cooling["9.9.9.9"][0]
        with mock.patch.object(self.auth.time, "monotonic",
                               return_value=until - 1):
            self.assertFalse(self.auth._tier_hash_allowed("9.9.9.9"))

    def test_each_spent_allowance_doubles_the_wait_up_to_an_hour(self):
        waits = []
        for _ in range(7):
            self.auth._tier_hashes.clear()
            self._spend("9.9.9.9")
            until, _strikes, at = self.auth._tier_cooling["9.9.9.9"]
            waits.append(round(until - at))
        self.assertEqual(waits[:3], [120, 240, 480])
        self.assertEqual(waits[-1], 3600)

    def test_a_crowd_of_guessers_does_not_downgrade_a_clean_address(self):
        for n in range(5):
            self._spend(f"9.9.9.{n}")
        self.assertTrue(self.auth._tier_hash_allowed("1.2.3.4"))


class TestAllowedOriginsDecidesWhoMayFrameTheCard(_TempStores):
    def _headers(self, path, origins):
        from aiohttp import web

        from api import widget

        class _Req:
            pass

        req = _Req()
        req.path = path

        async def handler(_r):
            return web.Response(text="ok")

        with mock.patch.object(widget.wire, "allowed_origins", return_value=origins):
            return asyncio.run(widget._assets(req, handler)).headers

    def test_the_card_names_itself_and_the_list(self):
        got = self._headers("/", ["https://radio.example.org"])
        self.assertEqual(got["Content-Security-Policy"],
                         "frame-ancestors 'self' https://radio.example.org")

    def test_an_empty_list_is_this_page_only_and_a_star_is_anyone(self):
        self.assertEqual(self._headers("/", [])["Content-Security-Policy"], "frame-ancestors 'self'")
        self.assertNotIn("Content-Security-Policy", self._headers("/", ["*"]))

    def test_the_panel_still_refuses_every_frame(self):
        self.assertEqual(self._headers("/settings", ["*"])["Content-Security-Policy"],
                         "frame-ancestors 'none'")


class TestThePictureProxyServesPicturesOnly(unittest.TestCase):
    def test_a_bare_dot_dot_is_not_fetched(self):
        from aiohttp import web

        from api import art

        for ident in ("..", "."):
            with self.assertRaises(web.HTTPNotFound):
                asyncio.run(art._station_image("cover", ident, "cover", "image/jpeg", 60))

    def test_only_an_image_of_sane_size_is_passed_on(self):
        src = inspect.getsource(__import__("api.art", fromlist=["x"])._station_image)
        self.assertIn('not kind.startswith("image/")', src)
        self.assertIn('kind == "image/svg+xml"', src)       # an image that can carry script
        self.assertIn("len(r.content) > _MAX_IMAGE", src)
        self.assertIn('"X-Content-Type-Options": "nosniff"', src)


class TestAStoredKeyTravelsToTheSavedAddressOnly(unittest.TestCase):
    def test_the_plain_http_twin_of_a_saved_https_address_is_not_it(self):
        from api.credentials import _is_saved_host

        saved = "https://station.example.org:8443/api"
        self.assertTrue(_is_saved_host("https://station.example.org:8443/other", saved))
        self.assertFalse(_is_saved_host("http://station.example.org:8443/api", saved))

    def test_a_draft_with_no_host_is_not_nothing_supplied(self):
        from api.credentials import _is_saved_host

        self.assertFalse(_is_saved_host("http:evil.example.net", "https://station.example.org"))
        self.assertTrue(_is_saved_host("", "https://station.example.org"))
        self.assertTrue(_is_saved_host("  ", "https://station.example.org"))


class TestAnUnansweredSocketIsOnAClock(unittest.TestCase):
    def test_the_leash_is_a_deadline_and_a_chat_ends_it(self):
        from api import chat

        async def run():
            before = chat._Unanswered.open_now
            slot = chat._Unanswered()
            self.assertEqual(chat._Unanswered.open_now, before + 1)
            first = slot.leash(None)
            slot.hello_by -= 5          # five seconds on, whatever frames arrived
            self.assertLess(slot.leash(None), first - 4)
            self.assertEqual(slot.leash(object()), 0)
            self.assertEqual(chat._Unanswered.open_now, before)
            slot.leave()                # the finally: must not count it out twice
            self.assertEqual(chat._Unanswered.open_now, before)

        asyncio.run(run())

    def test_a_full_house_is_refused_before_the_upgrade(self):
        from api import chat

        class _Req:
            headers: dict = {}

        with mock.patch.object(chat._Unanswered, "open_now", chat._UNANSWERED_MAX):
            self.assertEqual(chat._refuse_socket(_Req()).status, 503)
        self.assertIsNone(chat._refuse_socket(_Req()))


class TestBeforeAPasswordExistsAnotherSitesRequestIsRefused(_TempStores):
    def _allowed(self, headers):
        from api import auth

        req = _FakeRequest("127.0.0.1")
        req.headers = headers
        req.host = "127.0.0.1:8100"
        with mock.patch.object(auth, "_auth_configured", return_value=False):
            return auth._write_allowed(req)

    def test_curl_and_the_page_itself_pass_and_another_sites_image_tag_does_not(self):
        self.assertTrue(self._allowed({}))
        self.assertTrue(self._allowed({"Sec-Fetch-Site": "same-origin"}))
        self.assertTrue(self._allowed({"Sec-Fetch-Site": "none"}))
        self.assertFalse(self._allowed({"Sec-Fetch-Site": "cross-site"}))


class TestSmallerPromisesKept(unittest.TestCase):
    def test_transcripts_off_keeps_the_words_out_of_the_log(self):
        from call import lifecycle

        self.assertNotIn("my address is", lifecycle._unkept("my address is 12 Elm Street"))
        self.assertIn("27 characters", lifecycle._unkept("my address is 12 Elm Street"))
        self.assertIn('words=bool(self.cfg.get("record_calls", True))', _src("call/session.py"))

    def test_the_password_file_is_never_created_readable(self):
        src = _src("admin_auth.py")
        self.assertIn("os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)", src)

    def test_the_update_flag_follows_a_link_into_this_repo_only(self):
        js = (REPO / "web-widget" / "panel.js").read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"\.href = (?:cover|rel)\.html_url", js)), 1)
        self.assertIn("if (cover && ownLink(cover.html_url))", js)
        self.assertIn("flag.href = ownLink(rel.html_url) ||", js)

    def test_the_like_tools_note_matches_its_default(self):
        self.assertEqual(settings_store.FIELDS["allow_favorite"][1], "open")
        self.assertNotIn("Off by default like every action", _src("call/tools/registry.py"))


class TestTheBrowserKeepsASessionNotThePassword(_TempStores):
    """The panel kept the operator's real password in localStorage, for good. It keeps a
    session: thirty days, dead when the password changes, and never usable as a password."""

    PW = "correct horse battery"

    def setUp(self):
        super().setUp()
        import admin_auth

        self.aa = admin_auth
        admin_auth.set_password(self.PW)

    def test_a_session_opens_the_panel_and_a_forgery_does_not(self):
        from api import auth

        token = self.aa.session_issue()
        self.assertTrue(self.aa.is_session(token))
        self.assertTrue(auth._key_valid(token))
        self.assertFalse(auth._key_valid(token[:-1] + ("0" if token[-1] != "0" else "1")))
        self.assertFalse(auth._key_valid("tws1.p.9999999999.aaaa.bbbb"))

    def test_it_ends_after_thirty_days(self):
        token = self.aa.session_issue()
        self.assertEqual(self.aa.SESSION_TTL_SECS, 30 * 86400)
        later = self.aa.time.time() + self.aa.SESSION_TTL_SECS + 5
        with mock.patch.object(self.aa.time, "time", return_value=later):
            self.assertFalse(self.aa.session_valid(token))

    def test_changing_the_password_ends_every_session(self):
        token = self.aa.session_issue()
        self.aa.set_password("a different password")
        self.assertFalse(self.aa.session_valid(token))

    def test_a_session_is_never_the_current_password(self):
        from api import auth

        token = self.aa.session_issue()
        self.assertFalse(auth._password_valid(token))
        self.assertTrue(auth._password_valid(self.PW))
        change = inspect.getsource(auth.handle_set_password)
        self.assertIn("if not _password_valid(current):", change)

    def test_an_ended_session_is_a_sign_in_prompt_and_not_a_strike(self):
        from api import auth

        class _Req(dict):
            headers: dict = {}
            remote = "7.7.7.7"
            transport = None

        req = _Req()
        with mock.patch.object(auth, "_auth_fail") as strike:
            self.assertFalse(auth._check_admin_key(req, "tws1.p.1.aaaa.bbbb"))
        strike.assert_not_called()
        self.assertIn("sign in again", req["auth_error"])

    def test_signing_in_trades_the_password_for_a_session(self):
        from api import auth, sessions

        class _Req(dict):
            headers: dict = {}
            remote = "7.7.7.8"
            transport = None

            def __init__(self, body):
                super().__init__()
                self._body = body

            async def json(self):
                return self._body

        import json

        good = asyncio.run(sessions.handle_session(_Req({"password": self.PW})))
        token = json.loads(good.body)["token"]
        self.assertTrue(auth._key_valid(token))
        bad = asyncio.run(sessions.handle_session(_Req({"password": "not the password"})))
        self.assertEqual(bad.status, 401)
        # A session cannot be traded for a longer one.
        again = asyncio.run(sessions.handle_session(_Req({"password": token})))
        self.assertEqual(again.status, 400)

    def test_the_break_glass_key_buys_a_session_that_dies_with_the_key(self):
        token = self.aa.session_issue(break_glass="recovery-key-one", by_break_glass=True)
        self.assertTrue(self.aa.session_valid(token, break_glass="recovery-key-one"))
        self.assertFalse(self.aa.session_valid(token, break_glass="recovery-key-two"))
        self.assertFalse(self.aa.session_valid(token))

    def test_the_panel_never_writes_a_password_to_storage(self):
        js = (REPO / "web-widget" / "panel.js").read_text(encoding="utf-8")
        writes = re.findall(r"localStorage\.setItem\(([^,]+),", js)
        self.assertIn("SESSION_KEY", writes)
        self.assertNotIn("LEGACY_PW_KEY", writes)
        self.assertNotIn("'callinAdminKey'", writes)
        # And a browser still holding one from before trades it in and lets it go.
        self.assertIn("if (legacy && !localStorage.getItem(SESSION_KEY)) "
                      "await signIn(legacy).catch(() => {});", js)


class TestTheCardOnlyOffersWhatTheCallerMayDo(_TempStores):
    """The heart and the request box obeyed their permissions when pressed (2026-12-16), but
    still showed to a caller below that tier: a button whose every press is refused."""

    def test_the_heart_read_says_off_to_a_caller_who_may_not_like(self):
        import json

        from api import player

        req = _FakeRequest()
        with mock.patch.object(player, "_door", return_value=None), \
                mock.patch("api.auth.caller_tier", return_value="open"), \
                mock.patch.object(player.settings_store, "load",
                                  return_value={"allow_favorite": "admin"}), \
                mock.patch.object(player, "_relay") as relay:
            resp = asyncio.run(player.handle_player_like_status(req))
        self.assertEqual(json.loads(resp.body), {"enabled": False})
        relay.assert_not_called()

    def test_a_caller_who_may_like_still_gets_the_stations_answer(self):
        from api import player

        async def _ok(*a, **k):
            return "relayed"

        with mock.patch.object(player, "_door", return_value=None), \
                mock.patch("api.auth.caller_tier", return_value="admin"), \
                mock.patch.object(player.settings_store, "load",
                                  return_value={"allow_favorite": "admin"}), \
                mock.patch.object(player, "_relay", side_effect=_ok):
            self.assertEqual(asyncio.run(player.handle_player_like_status(_FakeRequest())),
                             "relayed")

    def test_the_request_row_hides_only_on_an_explicit_no(self):
        js = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        paint = js.split("function paintOperatorSide() {", 1)[1].split("\n  }\n", 1)[0]
        self.assertIn("req.hidden = a.request === false && !a.command;", paint)
