"""Serve the real widget against a fake backend, for driving it in a browser.

Dev only. It lives in tools/ because the Dockerfile copies `agent-worker/` and
`web-widget/` into the image and nothing else — so this cannot ship by
accident.

WHY THIS EXISTS. `app.js` is ~3,000 lines with no tests and no runner, and the
bug that opens most sessions is a widget bug. 0.9.63 was one word: a "have I
loaded yet?" guard testing a dict that had been changed from null to {}, so the
settings panel fetched nothing, showed nothing, and did not even prompt for a
password. It shipped. Nothing in the Python suite could see it.

The panel needs the station, the TTS server and Ollama to paint, and on a real
deployment `/settings/options` takes ten to fifteen seconds when any of them is
unreachable — long enough that people give up and "verify" by reading the diff.
This answers all of it instantly from fixtures, so exercising the panel is a
few seconds rather than a few minutes.

    python tools/panel_dev_server.py          # then open the printed URL

Under Claude Code, add it to .claude/launch.json with "autoPort": true and use
preview_start — see the talkwave-verify skill, which has the traps.

TWO THINGS THAT COST AN HOUR EACH BEFORE THEY WERE WRITTEN DOWN:

  * ThreadingHTTPServer, never HTTPServer. Single-threaded, the preview
    harness's held-open probe connection blocks serve_forever and only `GET /`
    is ever answered — app.js and style.css are silently never requested, and
    the page looks like it loaded.
  * The LiveKit CDN <script> is stripped. The sandbox blackholes jsdelivr and a
    blocking script that never resolves stalls the parser before app.js is
    reached. LiveKit is only needed to place a call, not to render anything.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WIDGET = ROOT / "web-widget"

# Point every writable path at a temp dir before importing settings, exactly
# as the test suite does. Driving the panel must never touch real settings.
_TMP = Path(tempfile.mkdtemp(prefix="talkwave-panel-"))
os.environ.setdefault("SETTINGS_PATH", str(_TMP / "settings.json"))
os.environ.setdefault("SECRETS_PATH", str(_TMP / "secrets.json"))
os.environ.setdefault("ADMIN_AUTH_PATH", str(_TMP / "auth.json"))
os.environ.setdefault("CALLS_PATH", str(_TMP / "calls"))
os.environ.setdefault("VOICE_FX_PATH", str(_TMP / "voice-effects.json"))
os.environ.setdefault("LOG_TO_FILE", "0")
(_TMP / "settings.json").write_text(json.dumps({
    "llm_provider": "google", "llm_model": "gemini-3.1-flash-lite",
    "tts_mode": "local", "front_access": "guest",
    "show_push_to_talk": True,
    "show_voicemail_button": True,
    "live_calls_enabled": True,
    "voicemail_enabled": True,
    "voicemail_when": "closed",
    # On, so the dashboard's Open Lines box and the section's live header
    # can both be seen without first ticking the switch.
    "open_lines_enabled": True,
    # The pull-down player, so the eyebrow ribbon and the sheet are drivable.
    "swipe_player": True,
    # The third card too, so the faces row offers all three and the guide
    # can be driven (widget_check drives every face on every surface).
    "show_guide": True,
    # Go-live on, so the dashboard's Live-on-air cluster stands and its
    # door cards can be looked at without first granting the permission.
    "allow_on_air": "guest",
    # The operator's side of the player and the guide, switched on and
    # opened to every tier, so /player/abilities (answered through the REAL
    # truth-table below) lights the skip, the un-heart and operator mode,
    # and the guide's rows grow their Put-on-air button. Every one of these
    # is a control the 2026-09-17 press-everything pass could not reach.
    "player_skip_button": True, "allow_skip_track": "guest",
    "player_operator_mode": True, "allow_player_commands": "guest",
    "allow_unfavorite": "guest",
    "allow_takeover": "guest",
}), encoding="utf-8")

sys.path.insert(0, str(ROOT / "agent-worker"))
import secrets_store  # noqa: E402
import settings as settings_store  # noqa: E402

PORT = int(os.environ.get("PORT", "8123"))

# What the guide's takeover button has pinned, this session. The real thing
# lives on the station; here it is one dict so the button, the /guide payload
# and the hand-back agree with each other.
_PINNED: dict = {"showId": None}
# The listener's heart on the record playing, this session — see /player/like.
_LIKED: dict = {"liked": False, "count": 3}

# The slow half of the panel, answered instantly. Shapes match what
# handle_settings_options really returns; the values are fixtures.
OPTIONS = {
    "llmProviders": ["openai", "google", "anthropic", "openrouter", "ollama"],
    "llmProviderLabels": settings_store.LLM_PROVIDER_LABELS,
    "llmModels": {"google": ["gemini-3.1-flash-lite", "gemini-3.6-flash"],
                  "openai": ["gpt-4.1-mini"]},
    "modelsDiscovered": {"google": True},
    "sttProviders": ["local", "deepgram", "openai", "google"],
    # The LOCAL list from the real table, so the panel's Whisper ladder and
    # its option labels are driven with the true set and order — a trimmed
    # fixture here made the reordered ladder look broken in the stub.
    "sttModels": {"local": list(settings_store.STT_MODEL_CHOICES["local"]),
                  "deepgram": ["nova-3"]},
    "ttsModes": ["cloud", "local"],
    "ttsAdapters": ["local-vibevoice.json", "openai-cloud.json",
                    "elevenlabs-cloud.json"],
    "ttsAdapterBaseUrls": {"elevenlabs-cloud.json": "https://api.elevenlabs.io"},
    # Deliberately does NOT include the station's voice for p_default1 below:
    # that mismatch is the 0.9.81 bug, and it should be reproducible here.
    "voices": ["-Cliff1", "-Delia1", "Lily"],
    "personas": [{"id": "p_default1", "name": "Rosie"},
                 {"id": "p_e28f6a", "name": "Dawn"}],
    "voiceSource": {"adminConfigured": True, "mirroringStation": True, "count": 18},
    "stationLlm": {"model": "gemini-3.1-flash-lite"},
    "modelsFromEndpoint": "",
    "providerBaseUrls": settings_store.provider_base_urls(),
    "ttsBaseUrls": settings_store.tts_base_urls(),
}

# Fixtures for the pipeline check. Everything passes except the legs that
# genuinely cannot exist here, so a red line is the panel's own doing.
PIPELINE_ENV = {
    "ok": True,
    "livekit": {"ok": True, "url": "ws://stub"},
    "livekitAuth": {"ok": True},
    "admin": {"ok": True, "detail": "station admin credentials accepted"},
    "webhook": {"registered": True, "id": "talk_wave", "received": 4,
                "url": "http://192.168.1.40:8100/hooks/station",
                "detail": "registered"},
    "listeners": {"requestsOpen": True, "detail": "2 listening"},
    "keys": {"ok": True, "missing": []},
    "stt": {"ok": True, "detail": "local · base.en"},
    "llm": {"ok": True, "detail": "google · gemini-3.1-flash-lite"},
    "tts": {"ok": True, "detail": "local · -Cliff1"},
}

# The model check, with the numbers its verdict is graded against. 6185ms is a
# real reading from a tester's ollama/qwen2.5:7b (2026-08-13), the one the panel
# used to call "the call will lag" while every turn on that box was in fact
# timing out — so the fixture ships in the state that was reported wrong.
LLM_TEST = {
    "ok": True, "provider": "ollama", "model": "qwen2.5:7b",
    "firstTokenMs": 6185, "totalMs": 8102, "toolCalling": True,
    "parallelTools": True, "followUp": "ok", "followUpError": "",
    "reply": "Dreams by Fleetwood Mac, coming up.",
    "measuredWith": "measured with the DJ's real prompt and 17 station tool(s)",
    "promptChars": 7400, "toolCount": 19, "desiredMs": 1500, "budgetMs": 30000,
}

TTS_TEST = {
    "ok": True, "voice": "-Cliff1", "firstAudioMs": 420, "realtimeFactor": 0.31,
}

# The hearing test (0.98.23). `heard` deliberately drops "Brighton" and
# mangles the name: 83% is the AMBER band, which is the one worth seeing by
# default because it is the band a real cloud ear lands in on phone audio.
# Set heard == said for the green branch, or ok=False with stage="voice" to
# see the failure that is not the ear's fault.
STT_TEST = {
    "ok": True, "provider": "deepgram", "model": "nova-2-phonecall",
    "note": "",
    "said": ("Evening, this is Sarah calling from Brighton, "
             "could you play track nine for me"),
    "heard": ("Evening, this is Sara calling from Brighten, "
              "could you play track nine for me"),
    "accuracy": 83, "ms": 610, "audioSeconds": 4.2, "rtf": 0.15,
}

# Flip `ok` to see the other branch: a station that took the registration but
# cannot route back to the receiver, which from the panel looks identical to
# working until something asks.
HOOK_TEST = {
    "ok": True, "fired": True,
    "url": "http://192.168.1.40:8100/hooks/station",
    "detail": "the station's push reached http://192.168.1.40:8100/hooks/station",
}

# --- the same fixtures, failing ------------------------------------------
#
# Every fixture above carries a note saying "flip this to see the other
# branch", which meant the panel's failure rendering was reachable only by
# editing this file by hand — so nothing ever drove it, and the operator's
# worst afternoon was the one surface nobody had looked at. FAILING makes
# those branches reachable at runtime instead:
#
#     GET /stub/failing?stages=env,station,llm,tts,stt,hooks,live
#
# with an empty `stages` clearing it again. tools/widget_check.py drives it;
# nothing a human does on the page can reach it.
#
# The shapes are the real handlers' failure shapes, not invented ones —
# api/diagnostics.py answers {"ok": false, "error": ...} with a `note` when a
# key was withheld from a draft address, and the hearing test says which of
# the two engines failed in `stage`.
FAILING: set[str] = set()

ENV_DOWN = {
    "ok": False,
    "livekit": {"ok": False, "url": "ws://stub", "detail": "connection refused"},
    "livekitAuth": {"ok": False, "detail": "no worker has registered"},
    "admin": {"ok": False, "detail": "401 from the station"},
    "webhook": {"registered": False, "received": 0,
                "url": "http://192.168.1.40:8100/hooks/station",
                "detail": "not registered"},
    "listeners": {"requestsOpen": False, "detail": "station unreachable"},
    "keys": {"ok": False, "missing": ["google", "deepgram"]},
    "stt": {"ok": False, "detail": "deepgram · 401 unauthorized"},
    "llm": {"ok": False, "detail": "google · no API key stored"},
    "tts": {"ok": False, "detail": "local · connection refused"},
}

STATION_DOWN = {"ok": False, "stationUrl": "http://192.168.1.40:4533",
                "error": "connection refused"}

# With the note, which is the branch that matters: a key only ever travels to
# the host it was saved for, so testing a typed address gets a 401 that is not
# the key being wrong. panel.js suppresses its offer-to-paste-a-key prompt
# when a note is present, and that suppression has never been driven.
LLM_DOWN = {"ok": False, "error": "401 from the provider",
            "note": "tested against the address in the box, which is not the "
                    "one the stored key was saved for — so the key was "
                    "withheld and this 401 may only mean that."}

TTS_DOWN = {"ok": False, "voice": "-Cliff1",
            "error": "connection refused reaching the voice server"}

# stage="ear", so the panel has to name WHICH engine failed. stage="voice" is
# the other half and reads as a voice fault with the ear untouched.
STT_DOWN = {"ok": False, "stage": "ear", "provider": "deepgram",
            "model": "nova-2-phonecall", "error": "401 unauthorized"}

HOOK_DOWN = {"ok": False, "fired": False,
             "url": "http://192.168.1.40:8100/hooks/station",
             "detail": "the station took the registration and nothing came "
                       "back — from the panel this looks identical to working "
                       "until something asks"}


def _down(stage: str) -> bool:
    return stage in FAILING


# Enough spread — kinds, tiers, tools, ratings, verdicts, DAYS — that every
# calls-toolbar filter has at least two answers, stacked filters leave a
# checkable remainder, and the ACTIVITY charts get a week of buckets with a
# DJ first-word on the live calls (time-to-first-word needs a dj turn).
# Timestamps are minted relative to now so the strip never renders empty
# just because the fixture aged.
def _make_calls():
    import datetime as _dt

    now = _dt.datetime.now(_dt.timezone.utc).astimezone()
    iso = lambda d, secs=0: (d + _dt.timedelta(seconds=secs)).isoformat(timespec="seconds")
    ago = lambda days, hours=0: now - _dt.timedelta(days=days, hours=hours)
    rows = [
        ("c1", "call", 0, 2, dict(rating="down", tier="open", ttfw=2,
         tools=[("subwave_search_library", "3 result(s)")],
         problems=["station read timed out"])),
        ("c2", "call", 0, 3, dict(tier="open", silent=True,
         problems=["no caller audio"])),
        ("c3", "chat", 1, 2, dict(tier="admin",
         tools=[("subwave_takeover_show", "pinned")])),
        ("c4", "voicemail", 2, 4, dict(tier="guest")),
        ("c5", "call", 3, 1, dict(rating="up", tier="guest", ttfw=6,
         tools=[("subwave_request_song", "queued")])),
        ("c6", "chat", 4, 5, dict(rating="down", tier="open")),
        ("c7", "call", 5, 2, dict(tier="open", ttfw=3)),
        ("c8", "call", 6, 6, dict(tier="guest", ttfw=2)),
    ]
    out = []
    for cid, kind, days, hours, d in rows:
        start = ago(days, hours)
        silent = d.get("silent")
        turns = [] if silent else [
            {"t": iso(start, 1), "who": "caller", "text": "hi there"}]
        if not silent and kind == "call":
            turns.append({"t": iso(start, d.get("ttfw", 3)),
                          "who": "dj", "text": "you're on the air"})
        rec_first_word = (None if silent or kind != "call"
                          else iso(start, d.get("ttfw", 3)))
        rec = {"id": cid, "room": "r-" + cid, "kind": kind,
               "startedAt": iso(start), "durationSecs": 60,
               "callerTurns": 0 if silent else 2,
               "persona": {"name": "Francesca"},
               "config": {"llm": "x", "callerTier": d.get("tier", "open")},
               "tools": [{"t": iso(start, 9), "name": n, "result": r}
                         for n, r in d.get("tools", [])],
               "turns": turns,
               "problems": [{"what": p} for p in d.get("problems", [])]}
        if rec_first_word:
            rec["firstWordAt"] = rec_first_word
        if d.get("rating"):
            rec["rating"] = d["rating"]
        out.append(rec)
    return out


CALLS = _make_calls()

# The Open Lines shelf, in memory so add/edit/remove can be driven end to
# end. One starter entry mirrors the shipped built-ins (starter: True paints
# the "built in" chip); the used/last_used spread exercises the ledger's
# used and never columns both.
OPEN_LINES_PREMISES = [
    {"id": "a1b2c3d4e5f6", "text": "a record you skipped for years that "
     "finally landed", "personas": ["p_default1"], "used": 1,
     "last_used": "2026-08-18 21:40:11", "added": "2026-08-10 12:00:00"},
    {"id": "b2c3d4e5f6a1", "text": "whether an album still means anything "
     "as one thing", "personas": [], "used": 1,
     "last_used": "2026-08-16 23:05:40", "added": "2026-08-10 12:00:00",
     "starter": True},
    {"id": "c3d4e5f6a1b2", "text": "the song you would put on to make a "
     "room go quiet", "personas": [], "used": 0, "last_used": "",
     "added": "2026-08-10 12:00:00", "starter": True},
]

# The line's state, mutable so Open/Close can be driven. Flip `live` here to
# boot the stub mid-segment.
OPEN_LINES_STATE = {"live": False, "premise": "", "spoken": "",
                    "persona": "", "openedAt": None, "expiresAt": None,
                    "secondsLeft": 0, "remindersSent": 0, "reminderMax": 2,
                    "source": "", "openedBy": "", "closedReason": "",
                    "signOff": "", "cutByShow": False}


def _in_minutes(n: int) -> str:
    """An ISO instant n minutes out, for fixtures that carry a deadline."""
    import datetime as _dt

    return (_dt.datetime.now(_dt.timezone.utc)
            + _dt.timedelta(minutes=n)).replace(
                microsecond=0).isoformat().replace("+00:00", "Z")


def _open_lines_status() -> dict:
    return {"enabled": bool(settings_store.load().get("open_lines_enabled")),
            **OPEN_LINES_STATE,
            "shelfCount": len(OPEN_LINES_PREMISES)}


# Three days of listener samples at 10-minute steps, with a deliberate
# gap yesterday afternoon — the chart must show a broken line there, and
# a stub that never exercises the gap path would hide a regression in it.
def _make_listeners():
    import math
    import time as _time

    now = int(_time.time())
    out = []
    for i in range(3 * 144):                 # 3 days × 144 ten-minute steps
        t = now - (3 * 144 - i) * 600
        hours_ago = (now - t) / 3600
        if 20 <= hours_ago <= 26:            # the gap: sampler saw no answer
            continue
        day_phase = ((t % 86400) / 86400) * 2 * math.pi
        out.append({"t": t, "n": max(0, round(7 + 6 * math.sin(day_phase)))})
    return out


LISTENERS = _make_listeners()

LOG_RECORDS = [
    {"t": "11:20:01", "level": "INFO", "logger": "callin.token",
     "msg": "call-in widget + token server on http://localhost:8100"},
    {"t": "11:20:04", "level": "DEBUG", "logger": "callin.settings",
     "msg": "settings re-read for this call"},
    {"t": "11:20:09", "level": "WARNING", "logger": "callin.station",
     "msg": "station read /dj failed (timeout) - retrying"},
    {"t": "11:20:11", "level": "ERROR", "logger": "callin.agent",
     "msg": "TTSError: 400 Bad Request for /v1/audio/speech"},
    {"t": "11:20:12", "level": "INFO", "logger": "aiohttp.access",
     "msg": "GET /live HTTP/1.1 200"},
]

# When the fixture's record started: see /live and /player/lyrics.
_STUB_TRACK_START = int(__import__("time").time()) - 95

# Byte for byte the tag both pages carry (TestTheLiveKitScriptIsPinnedToItsBytes holds the
# three copies together): a tag this does not match is not stripped, and the page then
# waits on a CDN the sandbox blackholes.
LIVEKIT_TAG = ('<script src="https://cdn.jsdelivr.net/npm/livekit-client@2.26.3'
               '/dist/livekit-client.umd.js"'
               ' integrity="sha384-g+JnYDMRw2v8aUuqGfwPsYxX6Zm+G0OyBebeLZJV60vNdvpbiNvrywpMOVpM5j0b"'
               ' crossorigin="anonymous"></script>')

# What stands in for the SDK. Not `{}`: with a token fixture the widget goes
# on to build a Room and wire its events, and an empty object threw at
# `new LivekitClient.Room` — a page error, which the harness reads as the
# 0.9.63 class of fault. This one lets every `on()` land and REFUSES to
# connect, in words that match none of the widget's three diagnoses
# (mic denied / no media path / plain), so the card reaches its honest
# "Could not connect" through the real teardown. Property reads on RoomEvent
# and Track.Source answer their own name, which is all the widget compares.
LIVEKIT_STUB = (
    "<script>window.LivekitClient = (() => {"
    " const names = new Proxy({}, { get: (_, k) => String(k) });"
    " class Room {"
    "  constructor() { this.localParticipant = { setMicrophoneEnabled: async () => {} };"
    "   this.remoteParticipants = new Map(); this.state = 'disconnected'; }"
    "  on() { return this; } off() { return this; }"
    "  registerTextStreamHandler() {}"
    "  async connect() { throw new Error('stub: there is no LiveKit behind this page'); }"
    "  async disconnect() {}"
    " }"
    " return { Room, RoomEvent: names, Track: { Source: names, Kind: names } };"
    "})();</script>"
)

_STREAM_WAV: bytes | None = None


def _stream_wav() -> bytes:
    """Six seconds of a quiet 220Hz tone, built once, stdlib only."""
    global _STREAM_WAV
    if _STREAM_WAV is None:
        import io
        import math
        import struct
        import wave

        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(22050)
            w.writeframes(b"".join(
                struct.pack("<h", int(6000 * math.sin(2 * math.pi * 220 * t / 22050)))
                for t in range(22050 * 6)))
        _STREAM_WAV = buf.getvalue()
    return _STREAM_WAV



def _mic_stub(setup: bool) -> dict:
    """The live mic as /station/mic reads it: before the press, and after it — paired, the
    limit raised, and the one step left that is the operator's (the mic switched on)."""
    return {"ok": True, "paired": setup, "supported": True, "enabled": False,
            "limitSec": 300 if setup else 180, "state": "idle", "canEncode": True,
            "ready": False,
            "did": (["paired with the station",
                     "raised the station's mic limit to 5 minutes"] if setup else []),
            "left": ("Switch the live mic on in SUB/WAVE (Settings → DJ Behaviour → Live mic) "
                     "and restart the station's mixer." if setup else
                     "Press Set up the live mic to pair this line with the station.")}

class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body, ctype: str) -> None:
        raw = body if isinstance(body, bytes) else str(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(raw)

    def _json(self, payload) -> None:
        self._send(200, json.dumps(payload), "application/json")

    def do_HEAD(self) -> None:
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self) -> None:
        # The mint, shaped like api/tokens.handle_token's answer. There is no
        # LiveKit here so the join cannot go anywhere — the url points at a
        # port nothing listens on, so a press ends in the card's own
        # connect-failure reset rather than hanging, and that reset is worth
        # being able to look at. What this mostly exists for is `release`,
        # the per-room secret the widget must keep and hand back to
        # /call-ended: a widget that forgets it leaves the slot held until it
        # ages out, and nothing on screen says so.
        if self.path.split("?")[0] == "/token":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(n)
            except Exception:
                pass
            return self._json({"token": "stub-token",
                               "url": "ws://127.0.0.1:1/stub",
                               "room": "callin-g-stub00000000",
                               "release": "stub-release"})
        # Freeing the slot needs that same secret. Answered ok either way,
        # like the real route, but a widget that forgot it says so on the
        # console here instead of silently holding a line in production.
        # Signing in: the panel trades a password for a session and sends that from
        # then on. No auth here, so any password buys one.
        if self.path.split("?")[0] == "/auth/session":
            return self._json({"token": "tws1.p.9999999999.stub.stub", "expires": 9999999999})
        if self.path.split("?")[0] == "/call-ended":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                body = {}
            if not isinstance(body, dict) or body.get("release") != "stub-release":
                print("  [stub] /call-ended without the minted release — "
                      "the real server would leave the slot held")
            return self._json({"ok": True})
        # The player's listener actions, from fixtures — enough to drive the
        # heart filling and the SENT beat without a station.
        if self.path.split("?")[0] == "/player/like":
            _LIKED["liked"] = True
            _LIKED["count"] += 1
            return self._json({"ok": True, "liked": True, "count": _LIKED["count"]})
        if self.path.split("?")[0] == "/player/unlike":
            _LIKED["liked"] = False
            _LIKED["count"] = max(0, _LIKED["count"] - 1)
            return self._json({"ok": True, "liked": False, "count": _LIKED["count"]})
        if self.path.split("?")[0] == "/player/skip":
            return self._json({"ok": True})
        # The call's own doors. The mint answers like the real one so the
        # widget goes on to build its room — and the LiveKit stand-in below
        # refuses to connect, which is what walks the card through
        # "connecting" to the honest "Could not connect" and back to idle.
        # Before this the mint 404'd and the state machine stopped one step
        # in (2026-09-17). The hang-up and the thumbs answer ok so neither
        # path ends in a console error the harness would read as a fault.
        if self.path.split("?")[0] == "/token":
            return self._json({"token": "stub-token", "url": "ws://127.0.0.1:1",
                               "room": "stub-room"})
        if self.path.split("?")[0] in ("/call-ended", "/call-feedback"):
            return self._json({"ok": True})
        if self.path.split("?")[0] == "/station/mic/setup":
            return self._json(_mic_stub(True))
        if self.path.split("?")[0] == "/station/override/clear":
            _PINNED["showId"] = None
            return self._json({"ok": True})
        # The guide's own takeover. The real route clamps the window and
        # answers {ok, showId, minutes}; this remembers the pin so /guide
        # reports it back and the row's button turns into the hand-back.
        if self.path.split("?")[0] == "/station/override":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                body = {}
            if not isinstance(body, dict) or "showId" not in body:
                return self._json({"error": "showId is needed - which show?"},
                                  status=400)
            _PINNED["showId"] = str(body.get("showId") or "")
            return self._json({"ok": True, "showId": _PINNED["showId"],
                               "minutes": 60, "until": "fixed"})
        if self.path.split("?")[0] == "/player/request":
            return self._json({"success": True, "message": "Sent to the booth"})
        # The dump card's press, from a fixture: the stub never has a live
        # phone-in, so the honest answer is the real route's quiet-line one.
        if self.path.split("?")[0] == "/on-air/dump":
            return self._json({"ok": False, "live": False,
                               "note": "no phone-in is on the air right now"})
        # A posted settings patch really lands in the stub's TEMP store —
        # /live reads the store back, so the closed-line states (pause the
        # line, switch a mode off) can be driven end to end in a browser.
        # Everything else answers like a GET, which is all the panel needs.
        if self.path.split("?")[0] == "/settings":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                patch = json.loads(self.rfile.read(n) or b"{}")
                if isinstance(patch, dict):
                    settings_store.save(patch)
            except Exception:
                pass
        # Category filing answers ok so the shelf's save path can be driven;
        # the real handler persists to the sounds meta store.
        if self.path.split("?")[0] == "/settings/sounds/meta":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(n)
            except Exception:
                pass
            return self._json({"ok": True})
        # Per-DJ effects persist too — through the REAL store, pointed at
        # the stub's temp dir, so the panel's list can be driven end to end.
        if self.path.split("?")[0] == "/settings/voice-effects":
            import voice_effects
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                voice_effects.set_effect(
                    str(body.get("personaId") or ""), str(body.get("effect") or ""))
            except Exception:
                pass
            return self._json({"ok": True, "effects": voice_effects.read()})
        # Open Lines: the section's controls, driven against the in-memory
        # shelf and state above so open/close/add/edit all round-trip.
        if self.path.split("?")[0] == "/open-lines/open":
            import datetime as _dt
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                body = {}
            premise = (str(body.get("premise") or "").strip()
                       or "a record you skipped for years that finally landed")
            now = _dt.datetime.now(_dt.timezone.utc)
            OPEN_LINES_STATE.update({
                "live": True, "premise": premise, "spoken":
                "Alright, phones are warm — tell me about " + premise + ".",
                "persona": "Francesca",
                "openedAt": now.isoformat(timespec="seconds"),
                "expiresAt": (now + _dt.timedelta(minutes=60))
                .isoformat(timespec="seconds"),
                "secondsLeft": 3600, "remindersSent": 0,
                "source": str(body.get("source") or "shelf"),
                "openedBy": "operator", "closedReason": "", "signOff": ""})
            return self._json({"ok": True, "status": _open_lines_status()})
        if self.path.split("?")[0] == "/open-lines/close":
            OPEN_LINES_STATE.update({"live": False, "secondsLeft": 0,
                                     "closedReason": "operator"})
            return self._json({"ok": True, "status": _open_lines_status()})
        if self.path.split("?")[0] == "/open-lines/premises":
            import secrets as _secrets
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                body = {}
            text = str(body.get("text") or "").strip()
            if not text:
                return self._json({"ok": False,
                                   "why": "A topic needs some words."})
            item = {"id": _secrets.token_hex(6), "text": text,
                    "personas": [str(p) for p in (body.get("personas") or [])],
                    "used": 0, "last_used": "", "added": ""}
            OPEN_LINES_PREMISES.append(item)
            return self._json({"ok": True, "item": item,
                               "items": list(OPEN_LINES_PREMISES)})
        if self.path.split("?")[0].startswith("/open-lines/premises/"):
            pid = self.path.split("?")[0].rsplit("/", 1)[1]
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                body = {}
            if self.command == "DELETE":
                OPEN_LINES_PREMISES[:] = [
                    i for i in OPEN_LINES_PREMISES if i["id"] != pid]
                return self._json({"ok": True,
                                   "items": list(OPEN_LINES_PREMISES)})
            for i in OPEN_LINES_PREMISES:
                if i["id"] == pid:
                    if "text" in body and str(body["text"]).strip():
                        i["text"] = str(body["text"]).strip()
                    if "personas" in body:
                        i["personas"] = [str(p) for p in body["personas"]]
                    return self._json({"ok": True, "item": i,
                                       "items": list(OPEN_LINES_PREMISES)})
            return self._json({"ok": False, "items": list(OPEN_LINES_PREMISES)})
        # The operator's own verdict on a call. Lands in the in-memory CALLS
        # fixture so the mark can be driven end to end here — pressed, cleared,
        # and read back by the thumbs filters — without a real transcript
        # directory to write into.
        if self.path.split("?")[0].endswith("/mark"):
            rid = self.path.split("?")[0].split("/")[2]
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                body = {}
            mark = str(body.get("mark") or "")
            for c in CALLS:
                if c.get("id") == rid:
                    if mark:
                        c["opRating"] = mark
                    else:
                        c.pop("opRating", None)
                    return self._json({"ok": True, "mark": mark})
            return self._send(404, json.dumps({"error": "no such call record"}),
                              "application/json")
        self.do_GET()

    # DELETE only exists for the premise rows; the POST branch answers it.
    def do_DELETE(self) -> None:
        self.do_POST()

    def do_GET(self) -> None:
        path = self.path.split("?")[0]

        # The stub's own control surface, and the only route here that is not
        # pretending to be the worker. See FAILING.
        if path == "/stub/failing":
            from urllib.parse import parse_qs, urlparse
            want = parse_qs(urlparse(self.path).query).get("stages", [""])[0]
            FAILING.clear()
            FAILING.update(w.strip() for w in want.split(",") if w.strip())
            return self._json({"failing": sorted(FAILING)})

        if path == "/open-lines":
            return self._json(_open_lines_status())
        # The station-override box, standing: a takeover with ~42 minutes to
        # run, so the box paints, names the show, and the clear is pressable.
        if path == "/station/override":
            import time as _t
            return self._json({
                "active": True, "kind": "takeover", "showId": "s1",
                "show": "The Graveyard Shift",
                "startedAt": int(_t.time() * 1000) - 18 * 60_000,
                "expiresAt": int(_t.time() * 1000) + 42 * 60_000,
            })
        if path == "/open-lines/premises":
            return self._json({"items": list(OPEN_LINES_PREMISES),
                               "personas": [
                                   {"id": "p_default1", "name": "Rosie"},
                                   {"id": "p_e28f6a", "name": "Dawn"},
                                   {"id": "p_77aa01", "name": "Danny Boy"},
                                   {"id": "p_31c2d9", "name": "Francesca"},
                                   {"id": "p_9be0f4", "name": "The Archivist"},
                               ]})

        # The panel's live preview. Answered through the REAL look_payload so
        # the stub cannot drift from the thing it is standing in for — which
        # is the same reason /settings below is built from the real schema.
        if path == "/live/preview":
            from api.live import look_payload
            try:
                n = int(self.headers.get("Content-Length") or 0)
                patch = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                patch = {}
            cfg = dict(settings_store.load())
            cfg.update({k: v for k, v in patch.items()
                        if k in settings_store.FIELDS})
            return self._json(look_payload(cfg, "Francesca"))

        if path == "/settings":
            # Same content negotiation as the real handler: a browser
            # navigation gets the page, the panel's fetch gets the JSON.
            if "text/html" in (self.headers.get("Accept") or ""):
                html = (WIDGET / "panel.html").read_text(encoding="utf-8").replace(
                    LIVEKIT_TAG, LIVEKIT_STUB)
                return self._send(200, html, "text/html")
            return self._json({
                "schema": settings_store.schema_payload(),
                "resolved": settings_store.load(),
                "overrides": settings_store.stored_only(),
                # What a cleared field falls back to. The panel labels its own
                # blank option from this, so a stub without it renders every
                # dropdown as "Not set" and cannot show the bug it exists for.
                "beneath": settings_store.beneath(),
                # Through the real status() shape, group and help included,
                # so the per-section key blocks render the way they deploy.
                "secrets": {
                    f: {"label": secrets_store.SECRET_LABELS.get(f, f),
                        "group": secrets_store.SECRET_GROUPS.get(f, "brains"),
                        "help": secrets_store.SECRET_HELP.get(f, ""),
                        "set": f == "google_api_key",
                        "source": "settings" if f == "google_api_key" else "unset",
                        "hint": "•" * 12 if f == "google_api_key" else "",
                        "visible": False}
                    for f in secrets_store.SECRET_FIELDS
                },
                "authConfigured": True,
                "guestConfigured": True,
            })
        if path == "/settings/options":
            # A previewed llm_base_url answers the way the real handler does:
            # the endpoint's own list replaces the provider's catalogue and
            # modelsFromEndpoint says so — so the panel's "read from your
            # endpoint" path can be driven here without a live server.
            from urllib.parse import parse_qs, urlparse

            q = parse_qs(urlparse(self.path).query)
            if q.get("llm_base_url", [""])[0].strip():
                cfg = settings_store.load()
                p = str(cfg.get("llm_provider") or "google").lower()
                echoed = dict(OPTIONS)
                echoed["llmModels"] = dict(OPTIONS["llmModels"])
                echoed["llmModels"][p] = ["llama-3.1-8b-q6", "qwen3-30b"]
                echoed["modelsDiscovered"] = dict(OPTIONS["modelsDiscovered"])
                echoed["modelsDiscovered"][p] = True
                echoed["modelsFromEndpoint"] = p
                return self._json(echoed)
            return self._json(OPTIONS)
        if path == "/settings/sounds":
            # Fixture uploads, REAL bundled library — the board and the
            # dropdowns render the same shelf the deployed panel would.
            import sounds as sound_assets
            return self._json({"sounds": ["my-ring.mp3", "old-bell.wav"],
                               "prefix": "upload:",
                               "library": sound_assets.library(),
                               "uploads": [
                                   {"name": "my-ring.mp3", "secs": None,
                                    "category": "custom", "url": "/sounds/my-ring.mp3"},
                                   {"name": "old-bell.wav", "secs": 2.1,
                                    "category": "custom", "url": "/sounds/old-bell.wav"},
                               ]})
        if path == "/voicemail/status":
            return self._json({"personas": [
                {"id": "p_default1", "name": "Rosie", "staged": True,
                 "current": True, "renderedAt": "2026-08-07 11:00:00",
                 "voice": "-Cliff1", "overridden": False,
                 "text": "You've reached Yosemite FM. Rosie is on the air "
                         "right now — leave a request after the beep."},
                {"id": "p_e28f6a", "name": "Dawn", "staged": True,
                 "current": False, "renderedAt": "2026-08-01 09:00:00",
                 "voice": "Lily", "overridden": True,
                 "text": "Dawn here — say your piece after the tone."},
                {"id": "_station", "name": "The station (no DJ live)",
                 "staged": False, "current": False, "renderedAt": "",
                 "voice": "-Cliff1", "overridden": False,
                 "text": "You've reached Yosemite FM. Leave a request "
                         "after the beep."},
            ], "messages": 2})
        if path.startswith("/voicemail/greeting/"):
            return self._json({"ok": True})
        if path == "/voicemail/stage":
            return self._json({"ok": False, "results": [
                {"id": "p_default1", "name": "Rosie", "ok": True},
                {"id": "p_e28f6a", "name": "Dawn", "ok": False,
                 "error": "voice 'zmcVlqmyk3' not on this backend"},
            ]})
        if path == "/voicemail/messages":
            return self._json({"messages": [
                {"at": "2026-08-07 02:14:11", "text": "Play some Bowie for "
                 "the night shift", "dj": "Danny Boy", "delivered": "hold"},
                {"at": "2026-08-07 02:31:47", "text": "Tell Murph the darts "
                 "are on Saturday", "dj": "Danny Boy", "delivered": "request",
                 "note": "queued third"},
            ]})
        if path == "/sound-packs":
            return self._json({"packs": [
                {"id": "classic", "label": "Exchange", "assets": {}},
                {"id": "phone", "label": "Handset", "assets": {}},
            ]})
        if path == "/calls":
            return self._json({"calls": CALLS})
        # The webhook health the dashboard reads on load. Fixed as the FAULT
        # (rejections, nothing accepted), because the healthy shape shows
        # nothing and a stub that only reproduces the invisible state cannot
        # be used to look at the row that reports it.
        if path == "/hooks/recent":
            return self._json({"registered": {
                "registered": True, "id": "talk_wave",
                "url": "http://192.0.2.7:8100/hooks/station",
                "station": "http://192.0.2.7:7700/api",
                "events": ["voice.queued", "voice.start", "voice.end"],
                "received": 0, "rejected": 14, "detail": "registered",
            }, "events": []})
        if path == "/stats/listeners":
            return self._json({"samples": LISTENERS, "intervalSecs": 600})
        # The station's own admin reads, as /station/* relays them.
        if path == "/station/listeners":
            return self._json({"ok": True, "count": 2, "trustedProxies": [], "connections": [
                {"ip": "203.0.113.7", "mount": "/stream.mp3", "connectedSeconds": 754,
                 "userAgent": "Mozilla/5.0 (Linux; Android 14) Chrome/129", "connections": 1},
                {"ip": "198.51.100.23", "mount": "/stream.opus", "connectedSeconds": 5400,
                 "userAgent": "VLC/3.0.20 LibVLC/3.0.20", "connections": 2}]})
        if path == "/station/mic":
            return self._json(_mic_stub(False))
        if path == "/station/brain":
            # A station whose primary refused (a spent cap) and is on its backup (SUB/WAVE 1.38).
            return self._json({"ok": True, "provider": "google", "model": "gemini-3.1-flash-lite",
                               "backup": {"provider": "ollama", "model": "qwen3:8b", "calls": 12,
                                          "since": 1797480000000, "lastAt": 1797480600000},
                               "holds": [
                {"target": "google · gemini-3.1-flash-lite", "kind": "refused",
                 "reason": "402 payment required", "since": 1797480000000,
                 "retryAt": int(time.time() * 1000) + 25 * 60_000, "failures": 3,
                 "heldCalls": 41}]})
        if path == "/station/untagged":
            return self._json({"ok": True, "nextCursor": None, "rows": [
                {"id": "u1", "title": "Harvest Moon", "artist": "Neil Young",
                 "album": "Harvest Moon", "year": 1992},
                {"id": "u2", "title": "Teardrop", "artist": "Massive Attack",
                 "album": "Mezzanine", "year": 1998}]})
        if path == "/logs":
            return self._json({
                "records": LOG_RECORDS,
                "lines": [f"{r['t']} {r['level']} {r['logger']}: {r['msg']}"
                          for r in LOG_RECORDS],
                "levels": sorted({r["level"] for r in LOG_RECORDS}),
                "sources": sorted({r["logger"] for r in LOG_RECORDS}),
            })
        # The pipeline check. Answered from fixtures because it is the panel's
        # slowest surface by far — a real run is a station read, a LiveKit
        # round trip, an LLM call and a TTS call, none of which exist here.
        if path == "/test/env":
            return self._json(dict(ENV_DOWN if _down("env") else PIPELINE_ENV))
        if path == "/test/station":
            if _down("station"):
                return self._json(dict(STATION_DOWN))
            return self._json({"ok": True, "liveDj": "Francesca", "toolCount": 9})
        # The two stages that were NOT stubbed, so the pipeline check could
        # never be read end to end here — and they are the two whose verdicts
        # have bands rather than a yes/no. Edit LLM_TEST's firstTokenMs to see
        # each: under desiredMs passes, over it warns, at or over budgetMs
        # fails outright.
        if path == "/test/llm":
            return self._json(dict(LLM_DOWN if _down("llm") else LLM_TEST))
        if path == "/test/tts":
            return self._json(dict(TTS_DOWN if _down("tts") else TTS_TEST))
        if path == "/test/stt":
            return self._json(dict(STT_DOWN if _down("stt") else STT_TEST))
        # Registration only ever proved the station accepted a row; this is the
        # station pushing back at us, which is the half that fails in the wild.
        if path == "/hooks/test":
            return self._json(dict(HOOK_DOWN if _down("hooks") else HOOK_TEST))
        # The speed test, shaped like handle_speed_test's answer: stages with
        # counts/estimate flags and the compound turn. The LLM stage is the
        # slow one on purpose — the chokepoint colouring is the thing to see.
        if path == "/test/speed":
            return self._json({
                "ok": True, "turnMs": 2860,
                "stages": [
                    {"name": "Station snapshot", "ms": 240,
                     "note": "per call, before the DJ picks up",
                     "counts": False, "estimate": False},
                    {"name": "Prompt assembly", "ms": 18,
                     "note": "7400 chars (~1850 tokens, paid every turn)",
                     "counts": False, "estimate": False},
                    {"name": "Hearing (STT)", "ms": 610,
                     "note": "local · base.en", "counts": True,
                     "estimate": True},
                    {"name": "Thinking (LLM first token)", "ms": 1830,
                     "note": "google · gemini-3.1-flash-lite",
                     "counts": True, "estimate": False},
                    {"name": "Speaking (TTS first audio)", "ms": 420,
                     "note": "-Cliff1 · 0.31x realtime", "counts": True,
                     "estimate": False},
                ]})
        if path == "/settings/voice-effects":
            import voice_effects
            return self._json({"effects": voice_effects.read()})
        if path == "/health":
            from version import LIVEKIT_SERVER_FLOOR
            return self._json({"ok": True, "version": "dev",
                               "livekit": "ws://stub", "onAirLive": False,
                               "livekitFloor": LIVEKIT_SERVER_FLOOR})
        # The programme guide's week, through the REAL shaper (api.guide)
        # so the fixture cannot drift from what the card is painted from:
        # a station-shaped payload in, the card's shape out. In the REAL
        # station's shape (read 2026-09-02): days numbered "0".."6" with 0
        # the Sunday, names carrying their tagline after a middle dot,
        # `moods` a list, `topic` the show's paragraph, souls published.
        # Three shows, a guest, one persona with no picture, and a grid
        # dense enough that whatever hour it is here, something is on.
        if path == "/guide":
            from api.guide import shape
            week = ["morning"] * 6 + ["piazza"] * 8 + ["overlook"] * 6 + ["morning"] * 4
            return self._json(shape({
                "timezone": "America/New_York", "locale": "en-US",
                "soulsPublished": True, "override": None,
                "personas": [
                    {"id": "fr", "name": "Francesca",
                     "tagline": "Velvet Harmonies & Mediterranean Dreams.",
                     "avatar": "/persona-avatar/fr",
                     "soul": "Sings along under her breath and never apologises. "
                             "Broadcasts from a sun-bleached balcony with the "
                             "shutters half closed."},
                    {"id": "wade", "name": "Wade", "tagline": "Swimming against the current.",
                     "avatar": "/persona-avatar/wade",
                     "soul": "Says less, means more, and never plays the obvious cut."},
                    {"id": "murph", "name": "Murph", "tagline": "Up before the birds."},
                ],
                "shows": [
                    {"id": "morning", "name": "THE TRAIL AHEAD · Morning Show",
                     "topic": "The long way into the day: warm records, a "
                              "weather line, and nothing that shouts.",
                     "mood": "morning", "moods": ["morning", "bright"], "personaId": "murph"},
                    {"id": "piazza", "name": "THE PIAZZA · Golden-Era Pop",
                     "topic": "Sixties and seventies pop from the Mediterranean "
                              "and the people who loved it: Mina, Battisti, "
                              "Ornella Vanoni, and the odd Bacharach.",
                     "mood": "romantic", "moods": ["romantic"], "personaId": "fr",
                     "guestPersonaIds": ["wade"]},
                    {"id": "overlook", "name": "THE OVERLOOK · After Dark",
                     "topic": "Slow, expansive modern classical and low beats "
                              "for when the world has gone quiet but you haven't.",
                     "mood": "night", "moods": ["night", "calm", "reflective"],
                     "personaId": "wade"},
                ],
                "schedule": {str(i): week for i in range(7)},
                **({"override": {"showId": _PINNED["showId"]}}
                   if _PINNED["showId"] else {}),
            }, {"context": {"activeShow": {
                "id": "overlook",
                "episodeAngle": "Tonight, the quiet hum of a valley "
                                "preparing for rest."}}}))
        if path == "/player/peaks":
            # The pinned record's shape, as api/peaks.py cuts it: a quiet intro, two
            # choruses, a breakdown, a fade. Named by the record the bars are for, the way
            # the card checks them against the title it shows.
            import math
            bars = [round(max(0.05, min(1.0, 0.55 + 0.35 * math.sin(i / 4.0)
                                      * (1 if 8 < i < 56 else 0.4) - (0.3 if 30 < i < 38 else 0))), 2)
                    for i in range(64)]
            return self._json({"title": "I Want You", "bars": bars, "final": True})
        if path == "/player/lyrics":
            # Timed lines against the pinned record, every four seconds, so
            # the Lyrics tab's lit line can be watched moving. The words are
            # the fixture's own, not a song's. The "lyrics" failing stage
            # answers the empty shape, where the tab must not offer itself.
            if _down("lyrics"):
                return self._json({"songId": None, "synced": False, "offsetMs": 0,
                                   "heardDelayMs": 0, "pending": False, "lines": []})
            lines = [{"t": i * 4000, "text": f"Fixture line {i + 1}: the words of the record go here"}
                     for i in range(54)]
            return self._json({"songId": "stub-1", "synced": True, "offsetMs": 0,
                               "heardDelayMs": 0, "pending": False, "lines": lines})
        if path == "/live":
            # The caller-facing outage. call.js holds one failed poll for 90
            # seconds against a card that answered recently, so this only
            # paints "Station unreachable" on a page LOADED while it is set —
            # which is the shape a caller who opens the app during an outage
            # actually meets, and the one nothing had driven.
            if _down("live"):
                return self._send(503, json.dumps({"error": "unreachable"}),
                                  "application/json")
            return self._json({
                "reachable": True, "onAir": True, "guestRequired": False,
                # From the stub's own settings, like the real /live — the
                # closed-line states can't be driven in a browser otherwise.
                "callsPaused": bool(settings_store.load().get("calls_paused")),
                "degraded": False,
                "secureOrigin": "", "theme": "auto",
                "name": "Francesca", "show": "The Piazza · Golden-era pop",
                "tagline": "Velvet Harmonies & Mediterranean Dreams.",
                "track": "I Am — Kamasi Washington · Heaven and Earth (Deluxe Edition)",
                # A record mid-flight, so the card's rail clock and progress
                # bar paint — absent, the rail's honesty rule hides both.
                # Pinned at load, like a real station's start instant — a
                # start that moved on every poll read as a new record each time.
                "trackStartedAt": _STUB_TRACK_START,
                "trackSeconds": 215,
                # The structured record the player sheet renders. The art
                # points at a file this origin actually serves, so the art
                # path is exercised for real.
                "nowPlaying": {
                    "title": "I Want You", "artist": "The Cadets",
                    "album": "Parisian Café", "year": 2009,
                    "genres": ["Contemporary Jazz", "Jazz"],
                    "bpm": 92.3, "key": "5A",
                    "moods": ["Reflective", "Calm"],
                    "art": "/icon-512.png",
                },
                # Everything switched on, so the ask list is at its tallest —
                # which is the case the overlay exists for.
                "canAsk": {"allow_requests": True, "allow_library_search": True,
                           "allow_exact_queue": True, "allow_announcements": True,
                           "allow_skills": True},
                # Like the real /live: _for_this_caller stamps who is asking,
                # and the card's "?" popup shows whose menu it is.
                "callerTier": "admin",
                # Resolved by the real code, like the preview above — a stub
                # whose card disagrees with the card is not a stub of it.
                **__import__("api.live", fromlist=["live"]).look_payload(
                    settings_store.load(), "Francesca"),
                "limits": {"maxCallSeconds": 480, "idlePromptSecs": 20},
                # A stream the sandbox can actually play: the stub's own
                # /stream WAV. Real deployments carry the station's mount
                # here; what the card needs from the fixture is only that a
                # URL resolved and audio comes out when asked.
                "stream": {"url": "/stream", "alternates": [],
                           "tuneIn": False, "volume": 10},
                # The sound engine's block, shaped like the real /live's. The
                # volume matters beyond the tones: the card seeds its fader
                # from it, and a fixture without one cannot show whether a
                # poll leaves a listener's own volume alone.
                "sounds": {"cutRing": True, "pack": "classic",
                           "volume": int(settings_store.load()
                                         .get("call_volume") or 100)},
                # Whether the guide offers this caller the takeover button —
                # `allow_takeover` against their tier on the real payload, from
                # the stub's own settings here so the panel can switch it.
                "takeoverMine": settings_store.tier_reaches(
                    settings_store.load().get("allow_takeover"), "admin"),
                # Like callsPaused above: from the stub's own settings, so
                # ticking the box in the panel offers the player on the card.
                "swipePlayer": bool(settings_store.load().get("swipe_player")),
                # The third card, same way: tick it in the panel and the
                # row at the card's foot names the guide.
                "guideCard": bool(settings_store.load().get("show_guide")),
                "guideShelved": bool(
                    settings_store.load().get("guide_shelved_shows", True)),
                # The real reader, not bool(): the field is a dropdown now and its
                # resting value "call" is truthy — bool() opened the sheet on every
                # load and hid the ribbon this stub exists to show.
                "playerStart": settings_store.opens_on_player(settings_store.load()),
                # One queued record and a weather line, so the player's
                # panels and header exercise their filled states.
                "upNext": [
                    {"title": "Esta noche", "artist": "Federico Aubele",
                     "requestedBy": "Marco"},
                    {"title": "Final Transmission", "artist": "All India Radio",
                     "requestedBy": None},
                    {"title": "Weightless Part 5", "artist": "Marconi Union",
                     "requestedBy": "Ana"},
                    {"title": "Otherworlds", "artist": "Abakus",
                     "requestedBy": None},
                ],
                # The queue's short memory, newest first — the sheet's JUST
                # PLAYED panel, same /state read as upNext on the real thing.
                "justPlayed": [
                    {"title": "Green Arrow", "artist": "Beegie Adair"},
                    {"title": "La Femme d'Argent", "artist": "Air"},
                ],
                # The studio's door, so the machine flow can be driven here:
                # the button appears, and it opens the browser studio. From
                # stored_only, NOT load(): load() fills DEFAULTS ("closed",
                # "machine"), so an `or` fallback on it never fires and the
                # fixture's studio door silently vanished — only a value the
                # driver actually saved may override the fixture.
                "voicemailWhen": str(settings_store.stored_only()
                                     .get("voicemail_when") or "always"),
                "voicemailFlow": str(settings_store.stored_only()
                                     .get("voicemail_flow") or "studio"),
                # The phone-in doors, from the store like callsPaused — but
                # with no mixer in the stub, the CALLS door mirrors its
                # settings alone. Save allow_on_air=open in the panel (or
                # POST it) and the card grows the route switch; the two
                # dashboard kills drive their doors from here too.
                "onAirCalls": (lambda s: (lambda tier: {
                    "offered": tier != settings_store.TIER_OFF
                    and (bool(s.get("on_air_calls_enabled", True))
                         or bool(s.get("on_air_voicemail_enabled", True))),
                    "calls": tier != settings_store.TIER_OFF
                    and bool(s.get("on_air_calls_enabled", True)),
                    "voicemail": tier != settings_store.TIER_OFF
                    and bool(s.get("on_air_voicemail_enabled", True)),
                    "tier": tier,
                    "mode": ("after"
                             if str(s.get("on_air_call_mode") or "live")
                             == "after" else "live"),
                })(settings_store.normalise_tier(s.get("allow_on_air"))))(
                    settings_store.load()),
                # The header's count and the player head's twin, same gate as
                # the real payload: absent when the row is switched off.
                "listeners": (3 if settings_store.load()
                              .get("show_listener_count", True) else None),
                "playerDuck": 10,
                "booth": {"text": "This one's for anyone still up with the "
                                  "windows open — Beegie Adair, gentle as "
                                  "ever, and the rain agrees.",
                          "kind": "track-intro"},
                "weather": "cloudy 70°F",
                # An open line that is up, so the phone face's stage has its
                # subject to show and the no-segment path can be driven by
                # emptying this.
                "openLines": {
                    "live": True,
                    "subject": "Tell me about the record that raised you.",
                    "dj": "Francesca",
                    "expiresAt": _in_minutes(38),
                },
                # A show palette, so the theme cycle's third stop exists here.
                "stationTheme": {"mode": "dark", "tokens": {
                    "--bg": "#1a2320", "--card": "#22302a", "--ink": "#e8efe9",
                    "--muted": "#9fb3a8", "--line": "#33443c",
                    "--accent": "#d9a441", "--accent-ink": "#141a17"}},
            })

        # A playable stand-in for the station stream: six seconds of a soft
        # tone, synthesized on first ask. Enough for the card's player to
        # reach `playing` for real — the sandbox has no station to pull.
        if path == "/stream":
            return self._send(200, _stream_wav(), "audio/wav")

        # The heart's current state. Remembered across the session rather
        # than a constant: the card's heart and the player's are deliberately
        # separate states (call.js, "the card must never claim a heart it did
        # not press"), and the player learns of a like made on the phone face
        # only from THIS read when it opens — a fixture stuck at False made
        # that look like a sync bug (2026-09-17).
        if path == "/player/like":
            return self._json({"enabled": True, "songId": "s1",
                               "liked": _LIKED["liked"], "count": _LIKED["count"]})
        # What this caller's key unlocks on the sheet — through the REAL
        # truth-table, at the tier /live already claims for the stub, so a
        # switch the operator flips in the panel reaches the buttons the
        # same way it does on the deployment.
        if path == "/player/abilities":
            from api.player import _abilities
            return self._json(_abilities(settings_store.load(), "admin"))

        # Same two extensionless routes token_server serves — /settings is
        # the panel's one address; the old /panel 404s here like it does on
        # the real server since 0.10.8.
        name = {"/": "index.html", "/settings": "panel.html"}.get(path, path.lstrip("/"))
        f = WIDGET / name
        if not f.is_file():
            return self._send(404, "not found", "text/plain")
        if f.suffix == ".html":
            html = f.read_text(encoding="utf-8").replace(
                LIVEKIT_TAG, LIVEKIT_STUB)
            return self._send(200, html, "text/html")
        ctype = {"html": "text/html", "js": "text/javascript",
                 "css": "text/css", "png": "image/png", "json": "application/json",
                 "webmanifest": "application/manifest+json",
                 }.get(f.suffix.lstrip("."), "application/octet-stream")
        return self._send(200, f.read_bytes(), ctype)

    def log_message(self, fmt, *args):
        sys.stderr.write("%s\n" % (fmt % args))


if __name__ == "__main__":
    print(f"panel dev server on http://127.0.0.1:{PORT}  (settings in {_TMP})",
          flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
