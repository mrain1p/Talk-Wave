"""The HTTP surface: who we believe a request is from, and the ceilings on minting a call.

Split out of test_sidecar.py; see tests/__init__.py.
"""

from __future__ import annotations

import asyncio
import json
import os
import types
import unittest
from tests.support import REPO, _FakeRequest, _TempStores


class TestListenerSamplesAreHonest(unittest.TestCase):
    """The ACTIVITY strip's listener curve must never flatter an outage: an
    unreachable station is a GAP in the series, not a zero, and the buffer
    prunes itself to the 30 days the month view can show."""

    def setUp(self):
        import tempfile
        from pathlib import Path

        from api import stats

        self.stats = stats
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self._old_path = stats.LISTENERS_PATH
        stats.LISTENERS_PATH = Path(self.tmp.name) / "listeners.json"
        stats._samples = []
        stats._loaded = True
        self.addCleanup(setattr, stats, "LISTENERS_PATH", self._old_path)
        self.addCleanup(setattr, stats, "_samples", [])
        self.addCleanup(setattr, stats, "_loaded", False)

    def test_a_missing_answer_is_a_gap_not_a_zero(self):
        self.stats.record_sample(3, now=1000.0)
        self.stats.record_sample(None, now=1300.0)
        self.stats.record_sample(5, now=1600.0)
        self.assertEqual([s["n"] for s in self.stats._samples], [3, 5])

    def test_the_buffer_prunes_to_the_month_view(self):
        old = 1000.0
        self.stats.record_sample(2, now=old)
        self.stats.record_sample(4, now=old + self.stats.KEEP_SECS + 60)
        self.assertEqual([s["n"] for s in self.stats._samples], [4])

    def test_both_station_shapes_parse_and_junk_does_not(self):
        c = self.stats._listener_count
        self.assertEqual(c({"listeners": {"current": 7}}), 7)
        self.assertEqual(c({"context": {"listeners": {"count": 2}}}), 2)
        self.assertIsNone(c({}))
        self.assertIsNone(c({"listeners": "seven"}))

    def test_the_buffer_survives_a_restart(self):
        self.stats.record_sample(6, now=2000.0)
        self.stats._samples = []
        self.stats._loaded = False
        self.stats._load()
        self.assertEqual([s["n"] for s in self.stats._samples], [6])


class TestHttpSurface(_TempStores):
    """The routes, exercised the way a browser reaches them.

    Everything else in this file tests a function. Nothing tested that the
    functions are actually *wired up* — so a route registered without its
    gate, a renamed path the widget still calls, or a middleware that stopped
    running would all pass a green suite and fail in the browser. The auth
    cases matter most: `admin_auth.verify` being correct is no comfort if
    `/settings` forgets to call it.
    """

    # Reads config, changes state, or costs money. Each must refuse a caller
    # who has no password once one is configured.
    PROTECTED = [
        ("GET", "/settings"),
        ("POST", "/settings"),
        ("GET", "/settings/sounds"),
        ("GET", "/prompt"),
        ("GET", "/calls"),
        ("GET", "/logs"),
        ("GET", "/station/override"),
        ("POST", "/station/override/clear"),
        # The station's own admin reads, relayed to Diagnostics: an IP list and
        # a library walk, neither of them a caller's business.
        ("GET", "/station/listeners"),
        ("GET", "/station/untagged"),
    ]
    # Reachable by anyone: the widget itself, and what it reads to render.
    PUBLIC = ["/health", "/", "/call.js", "/style.css", "/embed.js"]

    def _serve(self, coro):
        import asyncio

        from aiohttp.test_utils import TestClient, TestServer

        import admin_auth
        import token_server

        self.admin_auth = admin_auth

        async def go():
            client = TestClient(TestServer(token_server.build_app()))
            await client.start_server()
            try:
                return await coro(client, token_server)
            finally:
                await client.close()

        return asyncio.run(go())

    def test_the_station_views_say_why_they_are_empty(self):
        # Diagnostics → Who's listening now / Untagged songs. No login is a
        # sentence rather than a blank; a station refusal arrives with its own
        # reason; the untagged cursor is passed through untouched.
        from unittest import mock

        import station as station_mod

        async def conns(self):
            return {"count": 1, "connections": [{"ip": "203.0.113.7", "mount": "/stream.mp3"}]}

        async def icecast_refused(self):
            return {"error": "Icecast admin auth rejected"}

        seen = {}

        async def untagged(self, cursor="", limit=50):
            seen["cursor"] = cursor
            return {"rows": [{"id": "u1", "title": "T"}], "nextCursor": "abc"}

        async def check(client, ts):
            from api import auth as api_auth

            # The operator's own key, so a password another test set cannot
            # turn these into refusals.
            api_auth.ADMIN_KEY, key = "views-key", {"X-Admin-Key": "views-key"}
            out = {}
            try:
                with mock.patch("station_config.has_admin", return_value=False):
                    out["nologin"] = await (await client.get(
                        "/station/listeners", headers=key)).json()
                with mock.patch("station_config.has_admin", return_value=True):
                    with mock.patch.object(station_mod.StationClient,
                                           "listener_connections", conns):
                        out["ok"] = await (await client.get(
                            "/station/listeners", headers=key)).json()
                    with mock.patch.object(station_mod.StationClient,
                                           "listener_connections", icecast_refused):
                        out["refused"] = await (await client.get(
                            "/station/listeners", headers=key)).json()
                    with mock.patch.object(station_mod.StationClient,
                                           "untagged_tracks", untagged):
                        out["untagged"] = await (await client.get(
                            "/station/untagged?cursor=xyz", headers=key)).json()
            finally:
                api_auth.ADMIN_KEY = ""
            return out

        from api import station_views

        out = self._serve(check)
        self.assertEqual({"ok": False, "error": station_views.NEEDS_LOGIN}, out["nologin"])
        self.assertTrue(out["ok"]["ok"])
        self.assertEqual("203.0.113.7", out["ok"]["connections"][0]["ip"])
        self.assertEqual({"ok": False, "error": "Icecast admin auth rejected"}, out["refused"])
        self.assertEqual("xyz", seen["cursor"])
        self.assertEqual("abc", out["untagged"]["nextCursor"])

    def test_public_routes_answer_without_credentials(self):
        # Body length as well as status: a 200 carrying nothing would break
        # every embed while looking perfectly healthy in a status check.
        async def check(client, ts):
            out = {}
            for path in self.PUBLIC:
                r = await client.get(path)
                out[path] = (r.status, len(await r.read()))
            return out

        for path, (status, size) in self._serve(check).items():
            with self.subTest(path=path):
                self.assertEqual(status, 200, f"{path} should be public")
                if path != "/health":
                    self.assertGreater(size, 500, f"{path} served an empty body")

    def test_served_assets_match_the_files_on_disk(self):
        async def check(client, ts):
            out = {}
            for name in ("call.js", "style.css", "embed.js"):
                r = await client.get("/" + name)
                out[name] = len(await r.read())
            return out

        served = self._serve(check)
        for name, size in served.items():
            with self.subTest(asset=name):
                on_disk = (REPO / "web-widget" / name).stat().st_size
                self.assertEqual(size, on_disk, f"{name} decoded to {size}, file is {on_disk}")

    def test_the_panel_never_renders_in_a_frame(self):
        # "Never make /settings frameable" stood as prose from the day the
        # pages split (two-pages-on-purpose); 0.99.2 makes it a header on
        # BOTH addresses that serve the panel markup — /settings and the
        # static /panel.html the widget mount also exposes. The CALL page
        # must stay frameable forever (embeds are an iframe onto /), so it is
        # asserted just as hard that it never refuses: it names WHO may frame
        # it (itself, plus "Allowed origins"), which the 2026-12-16 security
        # review added. This asserted the header's absence until then, and
        # passed on the operator's machine only because the checkout's own
        # .env allows every origin: CI, which has no .env, was the one that saw it.
        async def check(client, ts):
            out = {}
            for path, hdrs in (("/settings", {"Accept": "text/html"}),
                               ("/panel.html", {}),
                               ("/", {}),
                               ("/index.html", {})):
                r = await client.get(path, headers=hdrs)
                out[path] = (r.headers.get("X-Frame-Options"),
                             r.headers.get("Content-Security-Policy") or "")
            return out

        from unittest import mock

        from api import wire

        with mock.patch.object(wire, "allowed_origins",
                               return_value=["https://radio.example.org"]):
            served = self._serve(check)
        for path in ("/settings", "/panel.html"):
            with self.subTest(path=path):
                self.assertEqual(served[path][0], "DENY")
                self.assertIn("frame-ancestors 'none'", served[path][1])
        for path in ("/", "/index.html"):
            with self.subTest(path=path):
                self.assertIsNone(
                    served[path][0],
                    f"{path} must stay frameable — embeds are an iframe onto it")
                self.assertEqual(served[path][1],
                                 "frame-ancestors 'self' https://radio.example.org")

    def test_health_reports_the_running_version(self):
        async def check(client, ts):
            return await (await client.get("/health")).json()

        from version import APP_VERSION

        self.assertEqual(self._serve(check)["version"], APP_VERSION)

    def test_protected_routes_refuse_once_a_password_is_set(self):
        # The real regression risk: a route added without the gate. Asserting
        # 401 specifically — "not 200" would also pass for a route that has
        # been renamed out of existence.
        async def check(client, ts):
            self.admin_auth.set_password("a-real-password")
            out = {}
            for method, path in self.PROTECTED:
                r = await client.request(method, path, json={})
                out[f"{method} {path}"] = r.status
            return out

        for route, status in self._serve(check).items():
            with self.subTest(route=route):
                self.assertEqual(status, 401, f"{route} answered {status}, not 401")

    def test_the_break_glass_key_opens_them_again(self):
        # Proves the previous test is measuring a gate rather than a 404.
        async def check(client, ts):
            from api import auth as api_auth

            self.admin_auth.set_password("a-real-password")
            api_auth.ADMIN_KEY = "break-glass"
            try:
                r = await client.get("/settings", headers={"X-Admin-Key": "break-glass"})
                return r.status
            finally:
                api_auth.ADMIN_KEY = ""

        self.assertEqual(self._serve(check), 200)

    def test_the_break_glass_key_opens_them_from_a_banned_address(self):
        # The test above never ran under a ban, which is the one place the
        # break-glass promise was false: every gate answered with the lockout
        # reason before it looked at the key (review, 2026-11-15). Through the
        # real server, from the address the test client actually arrives on.
        async def check(client, ts):
            from api import auth as api_auth

            self.admin_auth.set_password("a-real-password")
            api_auth.ADMIN_KEY = "break-glass"
            api_auth._auth_state.clear()
            try:
                first = await client.get(
                    "/settings", headers={"X-Admin-Key": "not-it"})
                peer = next(iter(api_auth._auth_state))
                api_auth._auth_state[peer].update(
                    banned=True, strikes=api_auth._AUTH_STRIKES_TO_BAN)
                stored = await client.get(
                    "/settings", headers={"X-Admin-Key": "a-real-password"})
                broke = await client.get(
                    "/settings", headers={"X-Admin-Key": "break-glass"})
                after = await client.get(
                    "/settings", headers={"X-Admin-Key": "a-real-password"})
                return (first.status, stored.status,
                        (await stored.json())["error"], broke.status,
                        after.status)
            finally:
                api_auth.ADMIN_KEY = ""
                api_auth._auth_state.clear()

        first, stored, why, broke, after = self._serve(check)
        self.assertEqual(first, 401)
        self.assertEqual(stored, 401, "a stored password walked through a ban")
        self.assertIn("blocked", why)
        self.assertEqual(broke, 200, "the break-glass key was refused under a ban")
        self.assertEqual(after, 401, "using the break-glass key lifted the ban")

    def test_a_wrong_password_is_refused(self):
        async def check(client, ts):
            self.admin_auth.set_password("a-real-password")
            r = await client.get("/settings", headers={"X-Admin-Key": "not-it"})
            return r.status

        self.assertEqual(self._serve(check), 401)

    def test_versioned_assets_are_immutable_and_bare_ones_revalidate(self):
        # The caching contract from 0.9.53. If this inverts, either everyone
        # re-downloads 150KB on every load, or they get a stale interface
        # after an update — the bug no-cache existed to prevent.
        async def check(client, ts):
            from api import widget as api_widget

            good = await client.get(f"/call.js?v={api_widget.asset_tag('call.js')}")
            bare = await client.get("/call.js")
            stale = await client.get("/call.js?v=0.0.1")
            page = await client.get("/")
            return {
                "versioned": good.headers.get("Cache-Control"),
                "bare": bare.headers.get("Cache-Control"),
                "stale": stale.headers.get("Cache-Control"),
                "html": page.headers.get("Cache-Control"),
            }

        got = self._serve(check)
        self.assertIn("immutable", got["versioned"])
        self.assertEqual(got["bare"], "no-cache")
        self.assertEqual(got["stale"], "no-cache")
        self.assertEqual(got["html"], "no-cache")

    def test_compression_is_negotiated_not_forced(self):
        # Forcing it would corrupt the response for a client that can't
        # decode; never offering it was the 0.9.53 bug.
        async def check(client, ts):
            asked = await client.get("/call.js", headers={"Accept-Encoding": "gzip, deflate"})
            plain = await client.get("/call.js", headers={"Accept-Encoding": "identity"})
            return {
                "encoding": asked.headers.get("Content-Encoding"),
                "vary": asked.headers.get("Vary"),
                "plain_encoding": plain.headers.get("Content-Encoding"),
                "plain_body": len(await plain.read()),
            }

        got = self._serve(check)
        self.assertIn(got["encoding"], ("gzip", "deflate"))
        self.assertEqual(got["vary"], "Accept-Encoding")
        self.assertIsNone(got["plain_encoding"])
        self.assertGreater(got["plain_body"], 10000)


class TestAStandingOverrideIsVisibleAndClearable(unittest.TestCase):
    """The dashboard's station-override box: a takeover outlives the call
    that set it, and until this card neither panel showed one standing. The
    pin is named from the same /schedule read that reports it, and the clear
    relays the station's own answer rather than claiming one."""

    def _payload(self, schedule):
        import asyncio

        from api import override

        class _St:
            async def schedule(self):
                return schedule

            async def aclose(self):
                pass

        orig = override.StationClient
        override.StationClient = _St
        try:
            return asyncio.run(override.override_payload())
        finally:
            override.StationClient = orig

    def test_no_override_reads_as_inactive(self):
        self.assertEqual(self._payload({"override": None, "shows": []}),
                         {"active": False})

    def test_a_takeover_is_named_from_the_same_read(self):
        p = self._payload({
            "override": {"showId": "s1", "startedAt": 1, "expiresAt": 2},
            "shows": [{"id": "s1", "name": "The Graveyard Shift"}],
        })
        self.assertTrue(p["active"])
        self.assertEqual(p["kind"], "takeover")
        self.assertEqual(p["show"], "The Graveyard Shift")



class TestTheGuidesTakeoverIsGatedByItsSetting(_TempStores):
    """POST /station/override — the guide card's "Put on air" button.

    The operator's rule for this power is a TIER, not the panel's password:
    "if a usertype has permission to change the dj/takeover, then they should
    have permission to do this from this page" (2026-09-08). So the gate is
    `allow_takeover` against the caller's own tier — the same setting the
    DJ's subwave_takeover_show rides — and these exercise it through the real
    router, because a permission that is only correct in a helper is no
    comfort if the route forgets to call it.
    """

    def _post(self, body, headers=None):
        import asyncio

        from aiohttp.test_utils import TestClient, TestServer

        import token_server

        async def go():
            client = TestClient(TestServer(token_server.build_app()))
            await client.start_server()
            try:
                r = await client.post("/station/override", json=body,
                                      headers=headers or {})
                return r.status, await r.json()
            finally:
                await client.close()

        return asyncio.run(go())

    def test_the_setting_off_refuses_everyone(self):
        import settings as settings_store

        settings_store.save({"allow_takeover": settings_store.TIER_OFF})
        status, body = self._post({"showId": "s1"})
        self.assertEqual(status, 403)
        self.assertIn("access level", body["error"])

    def test_admin_only_refuses_a_caller_who_typed_nothing(self):
        # The default. An open caller is not an operator, and the refusal is
        # about their level rather than about the station being unreachable —
        # so the phone's own door is open here and the tier is what refuses.
        import settings as settings_store

        settings_store.save({"allow_takeover": "admin", "front_access": "open"})
        status, _ = self._post({"showId": "s1"})
        self.assertEqual(status, 403)

    def test_the_granted_tier_gets_through_to_the_station(self):
        # Granted to everyone, the gate opens and the request reaches
        # pin_show — which refuses for want of station credentials in a test
        # box. 502, not 403: that is the difference between "you may not" and
        # "the station would not", and it is what proves the gate opened.
        import settings as settings_store

        # front_access too: this rides the PHONE's own door first, and a
        # fresh box has that shut until an admin password exists. That is the
        # gate being right, not the takeover's — so open it and measure the
        # one under test.
        settings_store.save({"allow_takeover": "open", "front_access": "open"})
        status, body = self._post({"showId": "s1", "minutes": 60})
        self.assertEqual(status, 502)
        self.assertFalse(body.get("ok"))

    def test_a_missing_show_is_a_mistake_and_says_so(self):
        # `showId: null` is Default programming (#1543) and absent is a bug
        # in the caller — the two must not read the same.
        import settings as settings_store

        settings_store.save({"allow_takeover": "open", "front_access": "open"})
        status, body = self._post({"minutes": 60})
        self.assertEqual(status, 400)
        self.assertIn("showId", body["error"])
        # An empty string is neither: not a show id, and not the station's
        # own mix. Refused rather than posted for the station to reject.
        self.assertEqual(self._post({"showId": "  "})[0], 400)

    def test_default_programming_is_a_pin_and_reaches_the_station(self):
        # `showId: null` pins the station's own mix over the grid, which
        # override_payload already reads back as a takeover — so it has to
        # travel as null rather than as "". 502 here, like the named show:
        # the gate opened and the station is what could not be reached.
        import settings as settings_store

        settings_store.save({"allow_takeover": "open", "front_access": "open"})
        status, body = self._post({"showId": None})
        self.assertEqual(status, 502)
        self.assertFalse(body.get("ok"))


class TestTheGuidesTakeoverIsLoggedByTheShowsName(_TempStores):
    """The day-log line a guide takeover leaves — what the player's Requests
    tab prints and the DJ's booth_log reads aloud."""

    _post = TestTheGuidesTakeoverIsGatedByItsSetting._post

    def _logged(self, body, schedule):
        """Pin through the real router against a station that takes it, and
        return the line the day-log kept."""
        from pathlib import Path
        from unittest import mock

        import settings as settings_store
        from api import override
        from call import daylog

        class _St(override.StationClient):
            def __init__(self):
                pass

            async def pin_show(self, show_id, minutes, until="fixed"):
                return {"ok": True}

            async def schedule(self):
                return schedule

            async def aclose(self):
                pass

        settings_store.save({"allow_takeover": "open", "front_access": "open"})
        old_path = os.environ.get("DAYLOG_PATH")
        os.environ["DAYLOG_PATH"] = str(Path(self._tmp.name) / "day-log.json")
        orig = override.StationClient
        override.StationClient = _St
        try:
            # The first-run lockdown shuts every door until an admin password
            # exists; this is about the log line, not the door.
            with mock.patch("api.auth._auth_configured", return_value=True):
                status, _ = self._post(body)
            self.assertEqual(status, 200)
            return daylog.recent(1)[0]["what"]
        finally:
            override.StationClient = orig
            if old_path is None:
                os.environ.pop("DAYLOG_PATH", None)
            else:
                os.environ["DAYLOG_PATH"] = old_path

    def test_the_log_names_the_show_not_its_id(self):
        # The button posts an id and the id is what this logged, so the
        # player's Requests tab printed "s_f10db9 for 60 min" (operator's
        # phone, 2026-10-01). The DJ's own takeover tool notes the name.
        what = self._logged(
            {"showId": "s_f10db9", "minutes": 60},
            {"shows": [{"id": "s_f10db9", "name": "THE OVERLOOK · After Dark"}]})
        self.assertEqual(what, "THE OVERLOOK · After Dark for 60 min")

    def test_a_show_the_schedule_cannot_name_never_logs_the_id(self):
        # The pin has already landed by the time the name is looked up; a
        # schedule that does not answer words it plainly rather than leaking
        # the id into a log the DJ reads aloud.
        what = self._logged({"showId": "s_f10db9", "minutes": 60}, {})
        self.assertEqual(what, "a show for 60 min")
        self.assertEqual(
            self._logged({"showId": None, "minutes": 60}, {}),
            "Default programming for 60 min")

    def _cleared(self, answer):
        """Hand back through the real router against a station that answers
        `answer`; the day-log's entries afterwards."""
        import asyncio
        from pathlib import Path
        from unittest import mock

        from aiohttp.test_utils import TestClient, TestServer

        import settings as settings_store
        import token_server
        from api import override
        from call import daylog

        class _St(override.StationClient):
            def __init__(self):
                pass

            async def clear_pinned_show(self):
                return answer

            async def aclose(self):
                pass

        async def go():
            client = TestClient(TestServer(token_server.build_app()))
            await client.start_server()
            try:
                r = await client.post("/station/override/clear", json={})
                return r.status
            finally:
                await client.close()

        settings_store.save({"allow_takeover": "open", "front_access": "open"})
        old_path = os.environ.get("DAYLOG_PATH")
        os.environ["DAYLOG_PATH"] = str(Path(self._tmp.name) / "day-log.json")
        orig = override.StationClient
        override.StationClient = _St
        try:
            with mock.patch("api.auth._auth_configured", return_value=True):
                self.assertEqual(asyncio.run(go()), 200)
            return daylog.recent(5)
        finally:
            override.StationClient = orig
            if old_path is None:
                os.environ.pop("DAYLOG_PATH", None)
            else:
                os.environ["DAYLOG_PATH"] = old_path

    def test_the_hand_back_is_logged_beside_the_pin(self):
        # The Requests tab showed a guide takeover going up and never coming
        # down: the guide's Hand back wrote nothing. Same words the DJ's own
        # cancel writes, so the two routes leave one shape of line.
        entries = self._cleared({"ok": True})
        self.assertEqual([(e["kind"], e["what"]) for e in entries],
                         [("takeover lifted", "back to the weekly schedule")])

    def test_a_refused_hand_back_logs_nothing(self):
        # The station said no — nothing came down, so nothing is written.
        self.assertEqual(self._cleared({"ok": False, "error": "no"}), [])

class TestUsageControls(unittest.TestCase):
    """The guard against runaway spend — every refusal must fire, phrased
    in-world, and 0 must mean unlimited."""

    def setUp(self):
        from api import live as api_live
        from api import tokens as api_tokens

        self.ts, self.live = api_tokens, api_live
        api_tokens._recent_mints[:] = []
        api_tokens._caller_last.clear()
        api_tokens._live_calls.clear()

    tearDown = setUp  # leave module state clean either way

    def test_concurrent_limit(self):
        import time
        self.ts._live_calls.update({"room-a": time.time(), "room-b": time.time()})
        msg = self.ts._check_usage(_FakeRequest(), {"max_concurrent_calls": 2})
        self.assertIn("tied up", msg)
        self.assertIsNone(
            self.ts._check_usage(_FakeRequest(), {"max_concurrent_calls": 0}))

    def test_per_hour_limit(self):
        import time
        self.ts._recent_mints.extend([time.time()] * 3)
        msg = self.ts._check_usage(_FakeRequest(), {"calls_per_hour": 3})
        self.assertIn("this hour", msg)
        self.assertIsNone(self.ts._check_usage(_FakeRequest(), {"calls_per_hour": 0}))

    def test_per_day_limit_counts_beyond_the_hour(self):
        # The hourly cap alone still permits 24x that in a day, so the daily
        # ceiling must count calls that have already aged out of the hour.
        import time
        old = time.time() - 7200          # two hours ago: outside the hour
        self.ts._recent_mints.extend([old] * 5)
        cfg = {"calls_per_hour": 10, "calls_per_day": 5}
        msg = self.ts._check_usage(_FakeRequest(), cfg)
        self.assertIn("today", msg)
        # …and the hourly limit is unaffected by those same old calls.
        self.assertIsNone(
            self.ts._check_usage(_FakeRequest(), {"calls_per_hour": 10}))
        self.assertIsNone(self.ts._check_usage(_FakeRequest(), {"calls_per_day": 0}))

    def test_pause_refuses_everything(self):
        msg = self.ts._check_usage(_FakeRequest(), {"calls_paused": True})
        self.assertIsNotNone(msg)
        self.assertNotIn("error", msg.lower())   # in-world, never a code

    def test_refusals_never_mention_the_mechanism(self):
        # A caller pressing Call should hear a busy station, not a rate limit.
        import time
        self.ts._live_calls["room-a"] = time.time()
        self.ts._recent_mints.append(time.time())
        self.ts._caller_last["1.2.3.4"] = time.time()
        banned = ("rate", "limit", "quota", "429", "token", "api")
        for cfg in ({"calls_paused": True}, {"max_concurrent_calls": 1},
                    {"calls_per_hour": 1}, {"calls_per_day": 1},
                    {"caller_cooldown_secs": 45}):
            msg = self.ts._check_usage(_FakeRequest(), cfg) or ""
            self.assertTrue(msg, cfg)
            for word in banned:
                self.assertNotIn(word, msg.lower(), f"{cfg} -> {msg}")

    def test_redial_cooldown_is_per_caller(self):
        import time
        self.ts._caller_last["1.2.3.4"] = time.time()
        msg = self.ts._check_usage(
            _FakeRequest("1.2.3.4"), {"caller_cooldown_secs": 45})
        self.assertIn("only just hung up", msg)
        # A different caller is unaffected.
        self.assertIsNone(self.ts._check_usage(
            _FakeRequest("5.6.7.8"), {"caller_cooldown_secs": 45}))

    def test_secure_origin_derivation(self):
        old = self.live.LIVEKIT_PUBLIC_URL
        try:
            self.live.LIVEKIT_PUBLIC_URL = "wss://192.168.1.10:8443"
            self.assertEqual(self.live._secure_origin(), "https://192.168.1.10:8443")
            self.live.LIVEKIT_PUBLIC_URL = "ws://localhost:7880"
            self.assertEqual(self.live._secure_origin(), "")
        finally:
            self.live.LIVEKIT_PUBLIC_URL = old


class TestCallerIdentityCannotBeChosen(unittest.TestCase):
    """Who the server thinks you are decides your cooldown, your lockout
    bucket, and whose address gets banned. All three were a header away.

    X-Forwarded-For is a list the CLIENT starts and proxies append to, so its
    leftmost entry is whatever the caller typed. Reading it meant rotating the
    header sat at "4 tries left" forever, and writing someone else's address
    into it put THEM in cooldown.
    """

    def _key(self, peer, xff=None, trusted=""):
        from api import wire as api_wire

        old = api_wire._TRUSTED_PROXIES_RAW
        api_wire._TRUSTED_PROXIES_RAW = trusted
        try:
            headers = {"X-Forwarded-For": xff} if xff else {}
            return api_wire._caller_key(
                types.SimpleNamespace(headers=headers, remote=peer)
            )
        finally:
            api_wire._TRUSTED_PROXIES_RAW = old

    def test_a_direct_caller_cannot_claim_another_address(self):
        # The peer is on the public internet, so nothing it says about who it
        # is counts for anything.
        self.assertEqual(
            self._key("8.8.8.8", xff="10.0.0.1", trusted="10.99.99.99"),
            "8.8.8.8",
        )

    def test_a_trusted_proxy_is_believed_but_only_for_what_it_appended(self):
        # The client wrote "1.2.3.4"; the proxy appended what it actually saw.
        # The rightmost entry is the proxy's, so that is the one that counts.
        self.assertEqual(
            self._key("10.99.99.99", xff="1.2.3.4, 8.8.4.4",
                      trusted="10.99.99.99"),
            "8.8.4.4",
        )

    def test_an_untrusted_peer_with_no_header_still_resolves(self):
        self.assertEqual(self._key("8.8.8.8", trusted="10.99.99.99"),
                         "8.8.8.8")

    def test_the_default_trusts_a_private_peer_so_the_bundled_proxy_works(self):
        # caddy reaches the container over the docker bridge; without this the
        # per-caller limits collapse into one shared bucket for every caller.
        self.assertEqual(self._key("172.18.0.4", xff="8.8.4.4"),
                         "8.8.4.4")

    def test_the_default_does_not_trust_a_public_peer(self):
        self.assertEqual(self._key("8.8.4.4", xff="10.0.0.1"),
                         "8.8.4.4")


class TestTheAuthLockoutKeyIsUnspoofable(unittest.TestCase):
    """The redial cooldown can afford the walkable caller_key; the brute-force
    lockout cannot. A LAN client hitting :8100 directly is a private peer, so
    the default trusts its X-Forwarded-For — which let it rotate its lockout
    bucket forever (defeating the throttle in front of the guest code and admin
    password) or drop a victim into cooldown. _auth_key believes the forwarded
    caller ONLY behind an explicit trusted proxy; otherwise the socket peer,
    which the client cannot choose (0.10.58 review)."""

    def _key(self, peer, xff=None, trusted=""):
        from api import wire as api_wire

        old = api_wire._TRUSTED_PROXIES_RAW
        api_wire._TRUSTED_PROXIES_RAW = trusted
        try:
            headers = {"X-Forwarded-For": xff} if xff else {}
            return api_wire._auth_key(
                types.SimpleNamespace(headers=headers, remote=peer))
        finally:
            api_wire._TRUSTED_PROXIES_RAW = old

    def test_a_lan_client_cannot_spoof_its_lockout_bucket(self):
        # Private peer, default (no explicit proxy list): the forwarded header
        # is IGNORED for auth — the socket peer is the key.
        self.assertEqual(self._key("172.18.0.9", xff="8.8.8.8"), "172.18.0.9")
        # And it cannot pin the bucket to a victim's address either.
        self.assertEqual(self._key("172.18.0.9", xff="9.9.9.9"), "172.18.0.9")

    def test_an_explicit_trusted_proxy_restores_per_caller_precision(self):
        # With the proxy named, the caller it OBSERVED (rightmost) is trusted.
        self.assertEqual(
            self._key("10.0.0.2", xff="1.2.3.4, 8.8.4.4", trusted="10.0.0.2"),
            "8.8.4.4")

    def test_a_public_peer_is_always_its_own_key(self):
        self.assertEqual(self._key("8.8.8.8", xff="10.0.0.1"), "8.8.8.8")


class TestAProxyNobodyNamedIsSaidOnce(unittest.TestCase):
    """Behind a reverse proxy with CALLIN_TRUSTED_PROXIES blank, every caller
    is the proxy as far as the lockout can tell — and nothing said so.

    The default is right and is not changed here: believing a forwarded
    address from any private peer would let a LAN client choose its own
    lockout bucket (TestTheAuthLockoutKeyIsUnspoofable). But the bundled
    Caddy is exactly that shape, compose never set the variable, and the
    cost — one person's wrong codes locking out everyone, the operator
    included — arrived with no line in any log (review, 2026-11-15). So the
    first request that LOOKS proxied says it, once, naming the peer.
    """

    def setUp(self):
        from api import wire as api_wire

        self.wire = api_wire
        self._old = (api_wire._TRUSTED_PROXIES_RAW, api_wire._proxy_hint_given)
        api_wire._TRUSTED_PROXIES_RAW = ""
        api_wire._proxy_hint_given = False

    def tearDown(self):
        self.wire._TRUSTED_PROXIES_RAW, self.wire._proxy_hint_given = self._old

    def _ask(self, peer, xff=None):
        headers = {"X-Forwarded-For": xff} if xff else {}
        return self.wire._auth_key(
            types.SimpleNamespace(headers=headers, remote=peer))

    def test_it_names_the_peer_and_the_exact_variable(self):
        with self.assertLogs("callin.token", "WARNING") as seen:
            self._ask("172.18.0.3", xff="203.0.113.9")
        self.assertEqual(len(seen.output), 1)
        self.assertIn("CALLIN_TRUSTED_PROXIES=172.18.0.3", seen.output[0])
        self.assertIn("lockout", seen.output[0])

    def test_it_is_said_once_per_process(self):
        # It fires on a request, so a line that repeated would be a way for a
        # stranger to fill the log.
        with self.assertLogs("callin.token", "WARNING"):
            self._ask("172.18.0.3", xff="203.0.113.9")
        with self.assertNoLogs("callin.token", "WARNING"):
            for i in range(20):
                self._ask(f"172.18.0.{i}", xff="203.0.113.9")

    def test_the_header_is_still_not_believed(self):
        # The warning is advice. The trust decision is untouched.
        with self.assertLogs("callin.token", "WARNING"):
            self.assertEqual(self._ask("172.18.0.3", xff="203.0.113.9"),
                             "172.18.0.3")

    def test_nothing_is_said_when_there_is_nothing_to_say(self):
        quiet = (
            ("172.18.0.3", None),               # no forwarded header: no proxy
            ("8.8.8.8", "203.0.113.9"),         # a public peer is just a client
            (None, "203.0.113.9"),
            ("not-an-address", "203.0.113.9"),
        )
        for peer, xff in quiet:
            with self.subTest(peer=peer, xff=xff):
                with self.assertNoLogs("callin.token", "WARNING"):
                    self._ask(peer, xff=xff)
                self.assertFalse(self.wire._proxy_hint_given)

    def test_a_named_proxy_is_believed_and_nothing_is_said(self):
        self.wire._TRUSTED_PROXIES_RAW = "172.18.0.3"
        with self.assertNoLogs("callin.token", "WARNING"):
            self.assertEqual(self._ask("172.18.0.3", xff="203.0.113.9"),
                             "203.0.113.9")

    def test_a_list_that_no_longer_covers_the_proxy_is_said_too(self):
        # The proxy's container came back on a new address: the variable is
        # set, looks done, and names nobody.
        self.wire._TRUSTED_PROXIES_RAW = "172.18.0.3"
        with self.assertLogs("callin.token", "WARNING") as seen:
            self.assertEqual(self._ask("172.18.0.99", xff="203.0.113.9"),
                             "172.18.0.99")
        self.assertEqual(len(seen.output), 1)
        self.assertIn("'172.18.0.3', which does not cover it", seen.output[0])
        self.assertIn("CALLIN_TRUSTED_PROXIES=172.18.0.99", seen.output[0])


class TestTheAccessLogNamesTheCallerNotTheProxy(unittest.TestCase):
    """Behind a proxy every access line began with the proxy's address, so the
    log could not say who made a request — while the lockout warnings beside
    it named somebody else. `%a` now shows the address the lockout keys on:
    the forwarded caller when CALLIN_TRUSTED_PROXIES vouches for the peer,
    and the socket otherwise, because a header from an unnamed peer would let
    a client write itself into the log as anyone (review, 2026-11-15)."""

    def setUp(self):
        import logging

        from api import wire as api_wire

        self.wire = api_wire
        self._old = (api_wire._TRUSTED_PROXIES_RAW, api_wire._proxy_hint_given)
        api_wire._proxy_hint_given = True       # not this class's subject
        self.lines = []
        outer = self

        class _Keep(logging.Handler):
            def emit(self, record):
                outer.lines.append(record.getMessage())

        self.logger = logging.Logger("access-under-test")
        self.logger.addHandler(_Keep())

    def tearDown(self):
        self.wire._TRUSTED_PROXIES_RAW, self.wire._proxy_hint_given = self._old

    def _line(self, peer, xff=None, trusted=""):
        import token_server

        self.wire._TRUSTED_PROXIES_RAW = trusted
        request = types.SimpleNamespace(
            headers={"X-Forwarded-For": xff} if xff else {}, remote=peer,
            method="GET", path_qs="/settings",
            version=types.SimpleNamespace(major=1, minor=1))
        response = types.SimpleNamespace(status=200, body_length=512)
        self.wire.ClientAccessLogger(
            self.logger, token_server.ACCESS_LOG_FORMAT).log(request, response, 0.01)
        return self.lines[-1]

    def test_a_named_proxy_gives_way_to_the_caller_it_forwarded(self):
        self.assertEqual(
            self._line("172.18.0.3", xff="203.0.113.9", trusted="172.18.0.3"),
            '203.0.113.9 "GET /settings HTTP/1.1" 200 512')

    def test_an_unnamed_peer_cannot_write_itself_in_as_anyone(self):
        self.assertEqual(
            self._line("172.18.0.3", xff="203.0.113.9"),
            '172.18.0.3 "GET /settings HTTP/1.1" 200 512')

    def test_a_direct_caller_is_logged_as_before(self):
        self.assertEqual(
            self._line("192.168.1.50"),
            '192.168.1.50 "GET /settings HTTP/1.1" 200 512')

    def test_the_server_is_started_with_it(self):
        import token_server

        src = (REPO / "agent-worker" / "token_server.py").read_text(encoding="utf-8")
        self.assertIn("access_log_class=wire.ClientAccessLogger", src)
        self.assertIn("access_log_format=ACCESS_LOG_FORMAT", src)
        self.assertIn("%a", token_server.ACCESS_LOG_FORMAT)


class TestCrossOriginUseIsAFrameAndOneGet(_TempStores):
    """What a page on another origin may send here, pinned so that changing it
    is a decision.

    The embed allowlist reads as if it made an allowed site an API client. It
    does not: a preflighted request may carry `Content-Type` and be a POST,
    and nothing else — so a browser will not let a cross-origin page send
    X-Call-Key or X-Admin-Key at all. Embeds work because they are an iframe
    onto this origin plus one simple `GET /live`. The comment and the docs
    said less than that; these values are the fact (review, 2026-11-15).
    Adding a key header would make every allowed origin somewhere the admin
    password can be typed.
    """

    def _headers(self, origin):
        from aiohttp import web

        from api import wire as api_wire

        import settings as settings_store

        settings_store.save({"allowed_origins": "https://radio.example.com"})
        resp = api_wire._cors(
            types.SimpleNamespace(headers={"Origin": origin}),
            web.Response(status=204))
        return resp.headers

    def test_the_grant_is_content_type_and_post_and_nothing_else(self):
        h = self._headers("https://radio.example.com")
        self.assertEqual(h["Access-Control-Allow-Origin"],
                         "https://radio.example.com")
        self.assertEqual(h["Access-Control-Allow-Headers"], "Content-Type")
        self.assertEqual(h["Access-Control-Allow-Methods"], "POST, OPTIONS")

    def test_no_key_header_is_ever_allowed_cross_origin(self):
        from api import wire as api_wire

        for header in ("X-Call-Key", "X-Admin-Key", "Authorization", "*"):
            with self.subTest(header=header):
                self.assertNotIn(header.lower(),
                                 api_wire.CORS_ALLOW_HEADERS.lower())
        self.assertNotIn("Access-Control-Allow-Credentials",
                         self._headers("https://radio.example.com"))

    def test_an_origin_nobody_allowed_gets_no_grant_at_all(self):
        self.assertNotIn("Access-Control-Allow-Origin",
                         self._headers("https://elsewhere.example"))

    def test_the_embed_script_asks_for_nothing_the_grant_withholds(self):
        # One simple GET, no custom headers: the only cross-origin request an
        # embed makes. A second fetch, or a header on this one, would need
        # the grant widened — which is the decision this class exists to force.
        js = (REPO / "web-widget" / "embed.js").read_text(encoding="utf-8")
        self.assertEqual(js.count("fetch("), 1)
        self.assertIn('fetch(origin + "/live")', js)
        self.assertNotIn("X-Call-Key", js)
        self.assertNotIn("X-Admin-Key", js)

    def test_the_embedding_page_says_the_same(self):
        doc = (REPO / "docs" / "embedding.md").read_text(encoding="utf-8")
        for said in ("`GET /live`", "`Content-Type`", "`X-Call-Key`",
                     "`X-Admin-Key`"):
            with self.subTest(said=said):
                self.assertIn(said, doc)


class TestTheEdgeHelpersHaveOneCopy(unittest.TestCase):
    """Three things the HTTP edge had two spellings of (review, 2026-11-15):
    which addresses are on our side of the router, how the station's listener
    count is read, and an import. The second copy is always the one that is
    wrong, and the address one was."""

    def test_the_network_label_knows_what_ipaddress_knows(self):
        from api.tokens import _network_of

        # Read as off-network by the string prefixes this used to match on.
        for ip in ("fc00::1", "fd12:3456::1", "fe80::1", "::1",
                   "169.254.10.1", "[fd00::2]"):
            with self.subTest(ip=ip):
                self.assertEqual(_network_of(ip), "same network")

    def test_a_string_that_only_looks_local_is_not(self):
        from api.tokens import _network_of

        # Read as SAME network by those prefixes: none of these is an address
        # in a private range, they merely begin like one.
        for ip in ("fdfoo", "10.evil.example", "192.168.evil.example",
                   "127.attacker.example", "fe80", "172.abc"):
            with self.subTest(ip=ip):
                self.assertEqual(_network_of(ip), "off-network")

    def test_carrier_nat_space_is_not_this_network(self):
        # 100.64.0.0/10 is carrier-grade NAT (and what Tailscale hands out).
        # `ipaddress` does not call it private and neither do we: the helper
        # also decides whose X-Forwarded-For is believed by default, and
        # "shared by strangers" is the honest reading of that range.
        from api import wire as api_wire
        from api.tokens import _network_of

        self.assertEqual(_network_of("100.64.0.1"), "off-network")
        self.assertFalse(api_wire.is_local_address("100.64.0.1"))
        self.assertFalse(api_wire._peer_is_a_trusted_proxy("100.64.0.1"))

    def test_the_label_and_the_trust_default_ask_the_same_helper(self):
        from api import wire as api_wire

        self.assertIs(api_wire.is_local_address("192.168.1.5"), True)
        self.assertIs(api_wire.is_local_address("8.8.8.8"), False)
        self.assertIsNone(api_wire.is_local_address("nonsense"))
        self.assertIsNone(api_wire.is_local_address(""))
        tokens = (REPO / "agent-worker" / "api" / "tokens.py").read_text(encoding="utf-8")
        self.assertIn("is_local_address(ip)", tokens)
        self.assertNotIn('ip.startswith(', tokens)

    def test_the_pipeline_check_reads_listeners_through_the_one_reader(self):
        import inspect

        from api import diagnostics, stats

        self.assertIs(diagnostics._listener_count, stats._listener_count)
        src = inspect.getsource(diagnostics.handle_test_env)
        self.assertIn("_listener_count(np", src)
        self.assertNotIn('.get("current")', src)

    def test_the_card_imports_the_password_store_once(self):
        live = (REPO / "agent-worker" / "api" / "live.py").read_text(encoding="utf-8")
        self.assertEqual(live.count("import admin_auth"), 1)


class TestThePlayerRelayForwardsWhatItObserved(unittest.TestCase):
    """Security sitting, 2026-08-28. The /player like/request proxy forwarded
    the caller's RAW X-Forwarded-For to the station, so a caller could spoof
    the listener IP the station throttles per-address. It now forwards
    _caller_key — the address the sidecar honestly observed, the same value
    its own cooldown trusts. Source-read because exercising the relay needs a
    live station endpoint the suite must never reach."""

    def test_the_relay_uses_the_observed_caller_not_the_raw_header(self):
        import inspect

        from api import player

        src = inspect.getsource(player._relay)
        self.assertIn("_caller_key(request)", src)
        self.assertNotIn('request.headers.get("X-Forwarded-For")', src,
                         "the relay is back to forwarding the spoofable "
                         "header the caller sent")


class TestAPasswordAttemptCannotChooseItsOwnLockoutBucket(_TempStores):
    """The lockout key was right where it was argued for and wrong in the two
    handlers that actually take a password. `_check_admin` used `_auth_key`;
    `/auth/password` and `/auth/guest-login` used `_caller_key`, which believes
    X-Forwarded-For from any private or loopback peer.

    Measured against the deployment before 0.97.25: eight wrong admin passwords
    with a rotating header every time all answered "4 tries left", while the
    same eight from one address tripped the cooldown at five. The throttle in
    front of the admin password was decorative for anything the peer-trust rule
    accepts — by default the whole LAN and every other container on the host.

    Driven THROUGH the handlers rather than asserted on the key, because the
    key was never the bug: TestTheAuthLockoutKeyIsUnspoofable passed the whole
    time it was being walked past.
    """

    class _Req(dict):
        """Enough of a request for the password handlers: headers, a body, and
        the dict slot they leave a caller-facing reason on."""

        def __init__(self, body, fwd):
            super().__init__()
            self.headers = {"X-Forwarded-For": fwd}
            self.host = "box.local"
            # A PRIVATE peer, which is the whole point: that is the case
            # _caller_key trusts and _auth_key does not.
            self.remote = "172.18.0.9"
            self._body = body

        async def json(self):
            return self._body

    def setUp(self):
        super().setUp()
        import tempfile
        from pathlib import Path

        import admin_auth
        from api import auth as api_auth

        self._auth_tmp = tempfile.TemporaryDirectory()
        self._old_auth_path = admin_auth.AUTH_PATH
        admin_auth.AUTH_PATH = Path(self._auth_tmp.name) / "admin-auth.json"
        admin_auth.set_password("the-real-password")
        api_auth._auth_state.clear()

    def tearDown(self):
        import admin_auth
        from api import auth as api_auth

        admin_auth.AUTH_PATH = self._old_auth_path
        api_auth._auth_state.clear()
        self._auth_tmp.cleanup()
        super().tearDown()

    def _error_from(self, resp):
        return json.loads(resp.body.decode())["error"]

    def _wrong_admin_password(self, fwd):
        from api import auth as api_auth

        return self._error_from(asyncio.run(api_auth.handle_set_password(
            self._Req({"current": "not-it", "new": "abcdefghij"}, fwd))))

    def _wrong_guest_code(self, fwd):
        from api import auth as api_auth

        return self._error_from(asyncio.run(api_auth.handle_guest_login(
            self._Req({"password": "not-it"}, fwd))))

    def test_rotating_the_forwarded_header_still_reaches_the_cooldown(self):
        said = [self._wrong_admin_password(f"9.9.9.{i}") for i in range(1, 6)]
        self.assertIn("too many failed attempts", said[-1],
                      f"five wrong passwords went uncounted: {said}")

    def test_the_guest_code_is_throttled_at_its_own_door_too(self):
        import admin_auth

        admin_auth.set_guest_password("door-code")
        said = [self._wrong_guest_code(f"9.9.9.{i}") for i in range(1, 6)]
        self.assertIn("too many failed attempts", said[-1],
                      f"five wrong codes went uncounted: {said}")


class TestCallerIdentitySurvivesTwoProxies(unittest.TestCase):
    """Taking the rightmost X-Forwarded-For entry is right for one proxy and
    wrong for two. With a CDN in front of the reverse proxy, the entry the
    proxy appended is the CDN's address — so every caller on earth shares one
    cooldown bucket and one lockout counter, and the per-caller limits stop
    being per-caller. Walk back through the hops we already trust instead."""

    def _key(self, peer, xff, trusted=""):
        import types

        from api import wire as api_wire

        old = api_wire._TRUSTED_PROXIES_RAW
        api_wire._TRUSTED_PROXIES_RAW = trusted
        try:
            return api_wire._caller_key(types.SimpleNamespace(
                headers={"X-Forwarded-For": xff}, remote=peer))
        finally:
            api_wire._TRUSTED_PROXIES_RAW = old

    def test_two_trusted_hops_still_find_the_caller(self):
        # client -> CDN(10.0.0.9) -> proxy(10.0.0.8) -> here.
        # The proxy appended the CDN; the CDN appended the caller.
        self.assertEqual(
            self._key("10.0.0.8", "8.8.4.4, 10.0.0.9", trusted="10.0.0.0/8"),
            "8.8.4.4")

    def test_one_hop_is_unchanged(self):
        # The case that already worked must keep working.
        self.assertEqual(
            self._key("172.19.0.1", "1.2.3.4, 8.8.4.4"), "8.8.4.4")

    def test_a_spoofed_private_address_cannot_hide_the_caller(self):
        # A client writing a private address of its own does not get to make
        # itself unattributable — the walk stops at the first untrusted entry.
        self.assertEqual(
            self._key("172.19.0.1", "10.0.0.5, 8.8.4.4"), "8.8.4.4")

    def test_every_hop_trusted_falls_back_to_the_socket(self):
        # "Fails safe either way — if every hop is trusted there is nobody
        # left to blame but the socket" is what the walk's own comment
        # promises, and the code did the opposite: it returned hops[0], the
        # LEFTMOST entry, which is the one the client wrote. So filling the
        # header with trusted-looking addresses bought exactly the free
        # rotation through cooldown buckets that taking the rightmost entry
        # exists to deny.
        self.assertEqual(
            self._key("10.0.0.8", "10.0.0.5, 10.0.0.9", trusted="10.0.0.0/8"),
            "10.0.0.8")


class TestTheSettingsApiRegistersThroughTheLock(unittest.TestCase):
    """Saving a secret retries webhook registration, and it used to do that
    with a bare `asyncio.create_task(register_station_webhook())` — around
    _register_once, which holds the lock api/hooks.py documents. That lock
    exists because two concurrent registrations raced load->mint->store on the
    shared secret and left the station holding one and disk another. Startup
    fires two of them already; a save landing in the same second makes three.
    The task reference is kept for the same reason api/tokens does: a
    collected task turns registration off with nothing logged."""

    def test_it_goes_through_register_once_and_keeps_the_task(self):
        from tests.support import AGENT_WORKER

        src = (AGENT_WORKER / "api" / "settings.py").read_text(encoding="utf-8")
        self.assertNotIn("register_station_webhook", src,
                         "settings.py must go through hooks._register_once")
        self.assertIn("_register_once()", src)
        self.assertIn("add_done_callback(_register_tasks.discard)", src)


class TestACallerCannotFreeTheirOwnSlot(unittest.TestCase):
    """/call-ended is public — a hanging-up browser holds no credential — and
    it used to pop whatever room string it was handed. The room id IS given to
    the caller, so a caller sitting on the one live phone-in could free their
    own slot and ring straight back, past the one-live-phone-in check, past
    max_concurrent_calls, and past the operator's dump button, as often as
    they liked. What the route wants now is the per-room `release` minted with
    the token; the admin gate is the other way in, for the panel.

    The answer stays {"ok": true} either way: a caller probing this learns
    nothing from it, and a stale tab replaying an old room is not an error
    worth putting on anybody's screen.
    """

    ROOM = "callin-g-0123456789ab"

    def setUp(self):
        import tempfile
        import time
        from pathlib import Path

        import admin_auth
        from api import tokens as api_tokens

        self.ts = api_tokens
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._old_auth_path = admin_auth.AUTH_PATH
        admin_auth.AUTH_PATH = Path(self._tmp.name) / "admin-auth.json"
        admin_auth.set_password("a-real-password")
        api_tokens._live_calls.clear()
        api_tokens._call_release.clear()
        api_tokens._live_calls[self.ROOM] = time.time()
        api_tokens._call_release[self.ROOM] = "the-minted-one"

    def tearDown(self):
        import admin_auth

        admin_auth.AUTH_PATH = self._old_auth_path
        self.ts._live_calls.clear()
        self.ts._call_release.clear()

    def _still_live(self, body, headers=None):
        class _Req(types.SimpleNamespace):
            def __setitem__(self, k, v):
                setattr(self, k, v)

        async def _json():
            return body

        resp = asyncio.run(self.ts.handle_call_ended(_Req(
            headers=headers or {}, remote="203.0.113.7", json=_json)))
        self.assertEqual(json.loads(resp.body.decode()), {"ok": True})
        return self.ROOM in self.ts._live_calls

    def test_the_room_id_alone_no_longer_frees_the_slot(self):
        self.assertTrue(self._still_live({"room": self.ROOM}))

    def test_a_guessed_release_does_not_free_it_either(self):
        self.assertTrue(
            self._still_live({"room": self.ROOM, "release": "the-minted-two"}))

    def test_the_minted_release_frees_it(self):
        self.assertFalse(
            self._still_live({"room": self.ROOM, "release": "the-minted-one"}))

    def test_the_operators_admin_key_frees_it_without_the_secret(self):
        # The panel's dump button holds the password, not the caller's secret.
        self.assertFalse(self._still_live(
            {"room": self.ROOM}, headers={"X-Admin-Key": "a-real-password"}))

    def test_a_freed_room_takes_its_secret_with_it(self):
        self._still_live({"room": self.ROOM, "release": "the-minted-one"})
        self.assertNotIn(self.ROOM, self.ts._call_release)

    def test_the_mint_hands_the_browser_its_release(self):
        # Without this in the answer the widget has nothing to send back, and
        # every slot would sit held until the 30-minute age-out.
        from tests.support import AGENT_WORKER

        src = (AGENT_WORKER / "api" / "tokens.py").read_text(encoding="utf-8")
        self.assertIn('"release": release', src)


class TestTheWorkersOwnBeaconStillFreesTheSlot(unittest.TestCase):
    """The crashed-tab case, which is the whole reason the beacon exists.

    Closing /call-ended to the room id alone shut the WORKER out with it: it
    runs in the other container, it never saw the mint, and with a panel
    password set it holds no admin credential either — so the one beacon that
    always fires would have been ignored and every dead session would have sat
    on a slot for the full 30-minute age-out (caught reviewing the fix itself,
    2026-09-17). It signs the room with the LiveKit secret both containers
    already run on; room_release owns that rule for both halves.
    """

    ROOM = "callin-g-ba9876543210"

    def setUp(self):
        import tempfile
        import time
        from pathlib import Path

        import admin_auth
        from api import tokens as api_tokens

        self.ts = api_tokens
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._old_auth_path = admin_auth.AUTH_PATH
        admin_auth.AUTH_PATH = Path(self._tmp.name) / "admin-auth.json"
        admin_auth.set_password("a-real-password")
        self._old_secret = os.environ.get("LIVEKIT_API_SECRET")
        os.environ["LIVEKIT_API_SECRET"] = "the-shared-livekit-secret"
        api_tokens._live_calls.clear()
        api_tokens._call_release.clear()
        api_tokens._live_calls[self.ROOM] = time.time()
        api_tokens._call_release[self.ROOM] = "the-browsers-one"

    def tearDown(self):
        import admin_auth

        admin_auth.AUTH_PATH = self._old_auth_path
        if self._old_secret is None:
            os.environ.pop("LIVEKIT_API_SECRET", None)
        else:
            os.environ["LIVEKIT_API_SECRET"] = self._old_secret
        self.ts._live_calls.clear()
        self.ts._call_release.clear()

    def _still_live(self, body):
        class _Req(types.SimpleNamespace):
            def __setitem__(self, k, v):
                setattr(self, k, v)

        async def _json():
            return body

        resp = asyncio.run(self.ts.handle_call_ended(_Req(
            headers={}, remote="127.0.0.1", json=_json)))
        self.assertEqual(json.loads(resp.body.decode()), {"ok": True})
        return self.ROOM in self.ts._live_calls

    def test_the_workers_signature_frees_the_slot(self):
        import room_release

        self.assertFalse(self._still_live(
            {"room": self.ROOM,
             "release": room_release.worker_release(self.ROOM)}))

    def test_a_signature_for_another_room_does_not(self):
        import room_release

        self.assertTrue(self._still_live(
            {"room": self.ROOM,
             "release": room_release.worker_release("callin-g-someone-else")}))

    def test_a_caller_cannot_forge_it_without_the_secret(self):
        # The caller is handed a room id and a token, never the secret that
        # signs them — so the id they hold computes nothing.
        import hashlib

        self.assertTrue(self._still_live(
            {"room": self.ROOM,
             "release": hashlib.sha256(self.ROOM.encode()).hexdigest()}))

    def test_no_secret_in_the_environment_proves_nothing(self):
        import room_release

        signed = room_release.worker_release(self.ROOM)
        os.environ.pop("LIVEKIT_API_SECRET", None)
        self.assertEqual(room_release.worker_release(self.ROOM), "")
        self.assertFalse(room_release.matches(self.ROOM, ""))
        self.assertTrue(self._still_live({"room": self.ROOM,
                                          "release": signed}))

    def test_the_beacon_the_worker_sends_carries_it(self):
        # The two halves have to agree on the field, and only the source can
        # say so: lifecycle's beacon runs in the other container.
        from tests.support import AGENT_WORKER

        src = (AGENT_WORKER / "call" / "lifecycle.py").read_text(
            encoding="utf-8")
        self.assertIn("room_release.worker_release(room)", src)


class TestCallFeedbackRejectsGarbageRoomsCheaply(unittest.TestCase):
    """/call-feedback is unauthenticated by design (a stranger rating their own
    call, keyed by a random room). A malformed room was never a real call, so
    it is refused before the 10s / 20-scan retry loop, and a semaphore caps how
    many waiters can be parked at once — otherwise a flood of well-formed but
    nonexistent rooms holds a pile of requests open (0.10.57 review)."""

    def _feedback(self, room, rating="up", rate=None):
        import asyncio
        import json as _json
        import types

        from api import tokens as api_tokens
        from call import record as call_record

        async def _json_body():
            return {"room": room, "rating": rating}

        req = types.SimpleNamespace(headers={}, json=_json_body)
        old = call_record.rate
        if rate is not None:
            call_record.rate = rate
        try:
            resp = asyncio.run(api_tokens.handle_call_feedback(req))
        finally:
            call_record.rate = old
        return resp.status, _json.loads(resp.body.decode())

    def test_a_malformed_room_is_a_400_before_any_scan(self):
        # rate() would raise if reached — proving the shape gate short-circuits.
        def _boom(*a):
            raise AssertionError("rate() must not be called for a bad room")

        for bad in ("", "../etc", "callin-XYZ", "callin-a-zzz", "not-a-room"):
            status, _ = self._feedback(bad, rate=_boom)
            self.assertEqual(status, 400, bad)

    def test_a_well_shaped_room_reaches_the_store(self):
        status, body = self._feedback(
            "callin-o-0123456789ab", rate=lambda *a: True)
        self.assertEqual(status, 200)
        self.assertTrue(body.get("ok"))

    def test_a_text_chat_can_be_rated_at_all(self):
        """A chat has no minted room, and the gate only knew minted shapes.

        The widget holds a bare `uuid4().hex` and posts THAT; the record files
        itself under `chat-<its last 12>`. Neither spelling matched, so every
        thumbs pressed on a text chat was refused 400 — while the widget said
        "Thanks." and `rate()`, which matches on the same 12-character tail it
        uses for calls, would have found the file. Observed 2026-08-20: the
        operator downvoted two chats and both went in the bin.
        """
        seen = []
        for room in ("3cd9c30dc09546e9a1813b27446d0f3b",   # what the widget posts
                     "chat-3b27446d0f3b"):                 # what the record calls it
            status, body = self._feedback(
                room, rating="down",
                rate=lambda r, v: seen.append((r, v)) or True)
            self.assertEqual(status, 200, room)
            self.assertTrue(body.get("ok"), room)
        self.assertEqual([v for _r, v in seen], ["down", "down"])

    def test_a_chat_id_of_the_wrong_length_is_still_refused(self):
        def _boom(*a):
            raise AssertionError("rate() must not be called for a bad room")

        for bad in ("3cd9c30dc09546e9a1813b27446d0f",     # 30, not 32
                    "3cd9c30dc09546e9a1813b27446d0f3b0",  # 33
                    "chat-3b27446d0f3z",                  # not hex
                    "chat-3b27446d0f"):                   # 10, not 12
            status, _ = self._feedback(bad, rate=_boom)
            self.assertEqual(status, 400, bad)


class TestJoinTokensExpire(unittest.TestCase):
    def test_a_minted_token_is_short_lived(self):
        """A join token is the only thing between a stranger and an agent job.
        The door code and the usage limits are checked when it is MINTED, so a
        long-lived token is a line that can be reopened without passing either
        again. The SDK default is six hours."""
        from api import tokens as api_tokens

        self.assertLessEqual(api_tokens.TOKEN_TTL.total_seconds(), 300)


class TestAnUnsignedWebhookCannotFillMemory(unittest.TestCase):
    """/hooks/station cannot be authenticated — the station does not sign its
    hooks — so its body is arbitrary, and it was stored whole, fifty deep, in a
    worker already running near the SDK's own memory warning line (observed at
    1076MB against a 1000MB threshold on a real call). Summarised now: the
    endpoint is a diagnostic list, and a trimmed rendering is all it was for."""

    def test_a_huge_body_is_not_retained_whole(self):
        from api import hooks as api_hooks

        before = len(api_hooks._hook_events)
        api_hooks._hook_events.append({
            "at": 0.0, "event": "track.changed",
            "data": {str(k)[:40]: str(v)[:120]
                     for k, v in list({"pad": "x" * 500_000}.items())[:12]},
        })
        stored = api_hooks._hook_events[-1]
        self.assertLessEqual(len(str(stored)), 4000,
                             "the whole body was kept")
        self.assertEqual(len(api_hooks._hook_events), before + 1)


# --- station webhook registration ------------------------------------------
# The station's admin API replaces the whole webhook array on every write, so
# registration is a read-modify-write against a list we share with the
# operator and with anything else they have wired up. Everything below defends
# one half of that: our row lands, and nobody else's is disturbed.


class TestAMissingModelNamesTheOnesTheServerHas(unittest.TestCase):
    """From a beta tester's llama-swap (2026-08-08): pointing the LLM at a
    multi-model router answered 404 "no router for requested model", because
    that server routes by exact model name — while clients that pick from the
    server's own /v1/models list connect fine. The test endpoint recognises
    the miss and asks the server what it does offer, so the panel answers the
    question instead of starting a support thread."""

    def test_the_observed_llama_swap_error_is_recognised(self):
        from api.diagnostics import _looks_like_no_such_model

        self.assertTrue(_looks_like_no_such_model(
            "Error code: 404 - {'error': 'no router for requested model', "
            "'src': 'llama-swap'}"))
        # OpenAI's own wording for the same miss.
        self.assertTrue(_looks_like_no_such_model(
            "The model `gpt-5x` does not exist or you do not have access"))

    def test_an_ordinary_failure_is_not_mistaken_for_it(self):
        from api.diagnostics import _looks_like_no_such_model

        for err in ("Connection refused", "401 unauthorized",
                    "timed out waiting for the first token"):
            self.assertFalse(_looks_like_no_such_model(err), err)

    def test_every_shape_a_models_endpoint_answers_with(self):
        from api.diagnostics import _model_names

        openai = {"data": [{"id": "llama-3.1-8b"}, {"id": "qwen3"}]}
        ollama = {"models": [{"name": "mistral:7b"}]}
        self.assertEqual(_model_names(openai), ["llama-3.1-8b", "qwen3"])
        self.assertEqual(_model_names(ollama), ["mistral:7b"])
        self.assertEqual(_model_names(["a", "b"]), ["a", "b"])
        # Garbage never becomes a hint.
        self.assertEqual(_model_names({"weird": True}), [])
        self.assertEqual(_model_names(None), [])


class TestTheModelListFollowsTheEndpoint(unittest.TestCase):
    """A beta tester pointed the openai provider at llama-swap and every
    dropdown pick 404'd — the model list came from api.openai.com while the
    calls went to their server. The list must be read from wherever the calls
    will actually go (mirroring the station's /settings/llm/discover), and
    only for providers whose calls honour llm_base_url at all."""

    def _endpoint(self, provider, base):
        from api.settings import _custom_llm_endpoint

        return _custom_llm_endpoint(
            {"llm_provider": provider, "llm_base_url": base})

    def test_a_custom_url_wins_for_openai_protocol_providers(self):
        for provider in ("openai", "openai-compatible", "deepseek",
                         "requesty", "gateway", "cheaperinference"):
            self.assertEqual(
                self._endpoint(provider, "http://192.168.1.20:18081/v1"),
                "http://192.168.1.20:18081/v1", provider)

    def test_no_url_means_the_official_catalogue(self):
        for provider in ("openai", "deepseek", "openai-compatible"):
            self.assertEqual(self._endpoint(provider, ""), "", provider)

    def test_the_official_host_typed_back_in_is_not_custom(self):
        # DeepSeek's own address in the box is the default spelled out, not a
        # server of the operator's — the catalogue (with its key) still wins.
        self.assertEqual(
            self._endpoint("deepseek", "https://api.deepseek.com/v1"), "")

    def test_providers_that_ignore_the_field_are_never_probed(self):
        # build_llm passes no base_url to these, so a list read from it would
        # describe a server the calls never reach. Ollama has its own
        # /api/tags path and is handled there.
        for provider in ("google", "anthropic", "openrouter", "ollama"):
            self.assertEqual(
                self._endpoint(provider, "http://192.168.1.20:18081/v1"),
                "", provider)


class TestAnEmptyRoomIsNotAFaultWhenCallersTuneIn(unittest.TestCase):
    """The pipeline check's Listeners stage warned "the station will refuse
    song requests" whenever the count was zero — but Tune the caller in
    exists for exactly that rule: the widget pulls the stream for the length
    of the call, so the caller IS the listener. The operator read the warning
    on a deployment that had already solved it (2026-08-12)."""

    def _verdict(self, count, tuned):
        from api.diagnostics import listeners_verdict

        return listeners_verdict(count, tuned)

    def test_listeners_present_is_a_pass_either_way(self):
        for tuned in (True, False):
            v = self._verdict(3, tuned)
            self.assertTrue(v["requestsOpen"])
            self.assertIn("3 tuned in", v["detail"])

    def test_empty_room_with_tune_in_on_stays_open_and_says_why(self):
        v = self._verdict(0, True)
        self.assertTrue(v["requestsOpen"])
        self.assertIn("Tune the caller in", v["detail"])
        self.assertNotIn("refuse", v["detail"])

    def test_empty_room_with_tune_in_off_warns_and_names_the_fix(self):
        v = self._verdict(0, False)
        self.assertFalse(v["requestsOpen"])
        self.assertIn("refuses song requests", v["detail"])
        # The warning must point at the toggle that solves it, not just moan.
        self.assertIn("Tune the caller in", v["detail"])


class TestTheSettingsGearIsForTheOperator(_TempStores):
    """A guest was being offered a door with their name not on it.

    Nothing leaked — every endpoint behind /settings checks admin auth for
    itself, and the panel shows a locked gate to anyone else. But the card was
    showing a signed-in guest a sign-out lock, a sign-in chip AND a settings
    gear at once: three controls telling one person three different stories
    about who they are (operator-reported, 0.10.145).

    The answer rides the per-request half of /live, not the cached payload —
    it depends on the key this caller sent, and the rest of /live is shared
    across every caller for thirty seconds.
    """

    def _payload(self, tier, configured=True):
        from unittest import mock

        from api import live as api_live

        base = {"canAsk": {}, "askTiers": {}}
        with mock.patch.object(api_live, "caller_tier", return_value=tier), \
             mock.patch("api.auth._auth_configured", return_value=configured):
            return api_live._for_this_caller(_FakeRequest(), base)

    def test_only_an_admin_is_offered_the_gear(self):
        self.assertTrue(self._payload("admin")["canOpenSettings"])
        for tier in ("guest", "open"):
            with self.subTest(tier=tier):
                self.assertFalse(self._payload(tier)["canOpenSettings"],
                                 "a non-admin was offered the settings gear")

    def test_a_box_with_no_password_yet_still_shows_it(self):
        # Until an admin password exists nobody can BE admin, and hiding the
        # gear then would leave a first-run operator with no way to the panel
        # from the card. Same trust model as the card's setup nudge.
        self.assertTrue(
            self._payload("open", configured=False)["canOpenSettings"],
            "a first-run box hides the only route to its own settings")

    def test_the_tier_itself_is_still_reported_honestly(self):
        # The gate is not the fact. isAdmin stays true only for an admin, so
        # anything else reading it is not told a first-run guest is one.
        self.assertFalse(self._payload("open", configured=False)["isAdmin"])


class TestTheOnAirDoorIsGatedAtTheMint(unittest.TestCase):
    """Asking for onAir is a request, not a right: the mint checks the same
    tier ladder the machine's gate uses, and only a cleared ask puts the
    letter in the signed room name. The widget hides the toggle when the door
    is shut, so a refusal here is a hand-built client — told plainly."""

    def _mint(self, allow, tier="open", on_air=True):
        import asyncio
        import json as _json
        import types

        import settings as settings_store
        from api import tokens as api_tokens

        async def _body():
            return {"onAir": on_air}

        req = types.SimpleNamespace(
            headers={"User-Agent": "test"}, remote="1.2.3.4",
            json=_body, can_read_body=True)
        patches = {
            "LIVEKIT_API_KEY": "test-key", "LIVEKIT_API_SECRET": "test-secret",
            "_guest_ok": lambda r: True, "caller_tier": lambda r: tier,
            # The head-start kickoff would otherwise reach for a real station
            # inside asyncio.run's about-to-close loop.
            "_prefetch_station": lambda cfg, t: None,
        }
        old = {k: getattr(api_tokens, k) for k in patches}
        old_load = settings_store.load
        settings_store.load = lambda: {"allow_on_air": allow}
        api_tokens._recent_mints[:] = []
        api_tokens._caller_last.clear()
        try:
            for k, v in patches.items():
                setattr(api_tokens, k, v)
            resp = asyncio.run(api_tokens.handle_token(req))
        finally:
            for k, v in old.items():
                setattr(api_tokens, k, v)
            settings_store.load = old_load
            api_tokens._live_calls.clear()
        return resp.status, _json.loads(resp.body.decode())

    def test_a_tier_short_of_the_row_is_refused_plainly(self):
        status, body = self._mint(allow="admin", tier="open")
        self.assertEqual(status, 403)
        self.assertNotIn("tier", body["error"].lower())   # in-world wording

    def test_a_cleared_ask_mints_the_lettered_room(self):
        status, body = self._mint(allow="guest", tier="guest")
        self.assertEqual(status, 200)
        self.assertTrue(body["room"].startswith("callin-gl-"), body["room"])

    def test_off_means_nobody_including_admin(self):
        status, _ = self._mint(allow="off", tier="admin")
        self.assertEqual(status, 403)

    def test_a_plain_call_is_untouched_by_the_gate(self):
        status, body = self._mint(allow="off", on_air=False)
        self.assertEqual(status, 200)
        self.assertTrue(body["room"].startswith("callin-o-"), body["room"])

    def test_feedback_accepts_the_lettered_room(self):
        # The rating rides the room name after the call; a shape gate that
        # never learned the letter would 400 every on-air caller's thumbs.
        import asyncio
        import types

        from api import tokens as api_tokens
        from call import record as call_record

        async def _body():
            return {"room": "callin-gl-0123456789ab", "rating": "up"}

        req = types.SimpleNamespace(headers={}, json=_body)
        old = call_record.rate
        call_record.rate = lambda *a: True
        try:
            resp = asyncio.run(api_tokens.handle_call_feedback(req))
        finally:
            call_record.rate = old
        self.assertEqual(resp.status, 200)

    def test_one_phone_in_at_a_time(self):
        # The station has ONE voice queue, and the first deployed test
        # proved what two live calls do to it: their clips and brackets
        # interleaved into a single broadcast. Busy-shaped and in-world,
        # so the widget's engaged-tone path just works.
        import time as _t

        from api import tokens as api_tokens

        api_tokens._live_calls["callin-gl-aaaabbbbcccc"] = _t.time()
        status, body = self._mint(allow="guest", tier="guest")
        self.assertEqual(status, 429)
        self.assertTrue(body.get("busy"))
        self.assertNotIn("queue", body["error"].lower())
        # A PLAIN call still connects while someone is on the air.
        api_tokens._live_calls["callin-gl-aaaabbbbcccc"] = _t.time()
        status2, body2 = self._mint(allow="guest", tier="guest", on_air=False)
        self.assertEqual(status2, 200)
        self.assertTrue(body2["room"].startswith("callin-g-"))

    def test_the_dashboard_quick_kill_stops_live_calls_only(self):
        # The Live-on-air cluster's calls kill: narrower than the tier row —
        # the operator stops the phone-in going out without closing the
        # feature or touching the voicemail door. Busy-shaped, in-world.
        import settings as settings_store

        def mint_with(cfg):
            import asyncio as _a
            import json as _json
            import types as _t

            from api import tokens as at

            async def _body():
                return {"onAir": True}

            req = _t.SimpleNamespace(headers={"User-Agent": "t"},
                                     remote="1.2.3.4", json=_body,
                                     can_read_body=True)
            patches = {"LIVEKIT_API_KEY": "k", "LIVEKIT_API_SECRET": "s",
                       "_guest_ok": lambda r: True,
                       "caller_tier": lambda r: "guest",
                       "_prefetch_station": lambda cfg, t: None}
            old = {k: getattr(at, k) for k in patches}
            oldl = settings_store.load
            settings_store.load = lambda: cfg
            at._recent_mints[:] = []
            at._caller_last.clear()
            try:
                for k, v in patches.items():
                    setattr(at, k, v)
                resp = _a.run(at.handle_token(req))
            finally:
                for k, v in old.items():
                    setattr(at, k, v)
                settings_store.load = oldl
                at._live_calls.clear()
            return resp.status, _json.loads(resp.body.decode())

        status, body = mint_with({"allow_on_air": "guest",
                                  "on_air_calls_enabled": False})
        self.assertEqual(status, 429)
        self.assertTrue(body.get("busy"))
        # The kill off (or simply absent — deployed stores predate it) lets
        # the same ask through.
        status2, body2 = mint_with({"allow_on_air": "guest"})
        self.assertEqual(status2, 200)
        self.assertTrue(body2["room"].startswith("callin-gl-"))


class TestTheMintGivesTheWorkerAHeadStart(unittest.TestCase):
    """Minting a live call starts the station prefetch — the worker's ringing
    finds the answers on disk instead of re-asking the station (2.5s of every
    pickup, measured 2026-08-18). A probe answers no station questions and
    the machine reads nothing at pickup, so neither mints one."""

    def _mint(self, body=None, cfg=None):
        import asyncio
        import types

        import settings as settings_store
        from api import tokens as api_tokens

        sent = body or {}

        async def _body():
            return sent

        req = types.SimpleNamespace(
            headers={"User-Agent": "test"}, remote="1.2.3.4",
            json=_body, can_read_body=True)
        kicked = []
        patches = {
            "LIVEKIT_API_KEY": "k", "LIVEKIT_API_SECRET": "s",
            "_guest_ok": lambda r: True, "caller_tier": lambda r: "open",
            "_write_allowed": lambda r: True,
            "_prefetch_station": lambda c, t: kicked.append((c, t)),
        }
        old = {k: getattr(api_tokens, k) for k in patches}
        old_load = settings_store.load
        settings_store.load = lambda: dict(cfg or {})
        api_tokens._recent_mints[:] = []
        api_tokens._caller_last.clear()
        try:
            for k, v in patches.items():
                setattr(api_tokens, k, v)
            resp = asyncio.run(api_tokens.handle_token(req))
        finally:
            for k, v in old.items():
                setattr(api_tokens, k, v)
            settings_store.load = old_load
            api_tokens._live_calls.clear()
        return resp.status, kicked

    def test_a_live_call_mints_with_the_head_start(self):
        status, kicked = self._mint()
        self.assertEqual(200, status)
        self.assertEqual(1, len(kicked))
        self.assertEqual("open", kicked[0][1])

    def test_a_probe_does_not(self):
        status, kicked = self._mint(body={"probe": True})
        self.assertEqual(200, status)
        self.assertEqual([], kicked)

    def test_a_voicemail_does_not(self):
        status, kicked = self._mint(
            body={"voicemail": True},
            cfg={"voicemail_enabled": True, "voicemail_when": "always",
                 "allow_voicemail": "open"})
        self.assertEqual(200, status)
        self.assertEqual([], kicked)


class TestASlowStationStillTookTheRequest(unittest.TestCase):
    """2026-11-27, on the operator's stack: the station stalled for tens of
    seconds while its music server rescanned a library import, and two
    player requests timed out at the relay. They had been taken; the
    listener was told "could not be reached" and would have sent them again.
    A request whose answer timed out is SENT (station.py's
    _sent_but_unconfirmed, the rule the DJ's own tools follow)."""

    class _Req(dict):
        headers: dict = {}
        remote = "10.0.0.9"

    def _relay(self, method, path, exc):
        import asyncio
        import json
        from unittest import mock

        import httpx

        from api import player

        class _Client:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def request(self, *a, **k):
                raise exc

        with mock.patch.object(httpx, "AsyncClient", _Client):
            resp = asyncio.run(player._relay(self._Req(), method, path, {"text": "x"}))
        return resp.status, json.loads(resp.body.decode("utf-8"))

    def test_a_request_that_timed_out_reading_is_reported_sent(self):
        import httpx

        status, body = self._relay("POST", "/request", httpx.ReadTimeout("slow"))
        self.assertEqual(status, 202)
        self.assertTrue(body["success"])
        self.assertTrue(body["unconfirmed"])

    def test_one_that_never_connected_is_still_a_failure(self):
        import httpx

        status, _ = self._relay("POST", "/request", httpx.ConnectError("down"))
        self.assertEqual(status, 502)

    def test_only_the_request_is_assumed_taken(self):
        import httpx

        status, _ = self._relay("POST", "/like", httpx.ReadTimeout("slow"))
        self.assertEqual(status, 502)
