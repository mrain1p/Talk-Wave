"""The panel's "Set up the live mic": what the station's mic needs from us, in one press.

A call airs through SUB/WAVE's live mic (api/mic_air.py) only when three things are true, and
two of them are ours to arrange:

    paired       the mic socket takes a device token, never the admin password. The station
                 admin makes a pairing code and a device trades it for a token; with the
                 station login this line already holds, both halves are one press.
    the limit    the station ends a mic break at its own limit (three minutes as shipped).
                 The press raises it to five, which is this line's default on-air window, so
                 the two agree. A limit already at five or more is left alone.
    switched on  the mic is built into the station's mixer only when its setting is on AND the
                 mixer has been restarted. That is the operator's, in SUB/WAVE: restarting a
                 station's mixer is not this line's to do, so the status says it is the step
                 left and nothing here touches `enabled`.

This is the one place the app writes a station SETTING, and it happens only on the operator's
press, to the one value named on the button.
"""

from __future__ import annotations

from aiohttp import web

import secrets_store
from api import mic_air
from api.auth import _write_allowed
from api.wire import _cors, refused
from onair import oggopus
from station import StationClient

# What the press raises the station's limit to, and this line's default on-air window
# (settings.FIELDS on_air_max_seconds). The operator's number, 2026-12-21.
MIC_LIMIT_SECS = 300


async def _status(station: StationClient) -> dict:
    """What the panel shows: each requirement, and the one sentence that names what is left."""
    from station_config import has_admin

    paired = bool(secrets_store.get("subwave_mic_token"))
    got = await station.mic_status() if has_admin() else {}
    supported = bool(got) and not got.get("unsupported")
    enabled = bool(got.get("enabled"))
    limit = int(got.get("limitSec") or 0)
    if not has_admin():
        left = "Enter the station admin login first (Configuration → Station)."
    elif got.get("unsupported"):
        left = "This station's software has no live mic (it arrived in SUB/WAVE 1.37)."
    elif not got:
        left = "The station did not answer. Check it is up, then try again."
    elif not oggopus.available():
        left = "This build cannot encode audio for the mic."
    elif not paired:
        left = "Press Set up the live mic to pair this line with the station."
    elif not enabled:
        left = ("Switch the live mic on in SUB/WAVE (Settings → DJ Behaviour → Live mic) and "
                "restart the station's mixer. That step is yours: it rebuilds the mixer.")
    else:
        left = ""
    return {"paired": paired, "supported": supported, "enabled": enabled,
            "limitSec": limit, "state": str(got.get("state") or ""),
            "canEncode": oggopus.available(), "ready": not left, "left": left}


async def handle_station_mic(request: web.Request) -> web.Response:
    """GET /station/mic — where the live mic stands."""
    if not _write_allowed(request):
        return refused(request)
    station = StationClient()
    try:
        return _cors(request, web.json_response({"ok": True, **await _status(station)}))
    finally:
        await station.aclose()


async def handle_station_mic_setup(request: web.Request) -> web.Response:
    """POST /station/mic/setup — pair, and raise the station's mic limit to five minutes."""
    if not _write_allowed(request):
        return refused(request)
    from station_config import has_admin

    if not has_admin():
        return _cors(request, web.json_response(
            {"ok": False, "error": "needs the station admin login (Configuration → Station)"}))
    station = StationClient()
    did: list[str] = []
    try:
        before = await station.mic_status()
        if before.get("unsupported") or not before:
            return _cors(request, web.json_response(
                {"ok": False, "error": (await _status(station))["left"]}))
        if not secrets_store.get("subwave_mic_token"):
            paired = await station.pair_for_mic("Talk Wave")
            if not paired.get("ok"):
                return _cors(request, web.json_response(
                    {"ok": False, "error": "pairing failed: " + str(paired.get("error"))}))
            secrets_store.save({"subwave_mic_token": paired["token"]})
            did.append("paired with the station")
        if int(before.get("limitSec") or 0) < MIC_LIMIT_SECS:
            raised = await station.set_mic_limit(MIC_LIMIT_SECS)
            if not raised.get("ok"):
                return _cors(request, web.json_response(
                    {"ok": False, "did": did,
                     "error": "could not raise the mic limit: " + str(raised.get("error"))}))
            did.append(f"raised the station's mic limit to {MIC_LIMIT_SECS // 60} minutes")
        mic_air._ready["at"] = 0.0          # the door asks again rather than trusting an old no
        return _cors(request, web.json_response(
            {"ok": True, "did": did, **await _status(station)}))
    finally:
        await station.aclose()
