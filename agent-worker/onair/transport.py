"""How a live call's turns physically reach the station's voice channel.

Extracted from voicemail/air.py when the live-call relay became its second
consumer; the relay is now its only one. The mechanism is the one proven on
the live station 2026-08-17 (RID 409, heard by the operator): serve the clip
at an unguessable URL on :8100, then `voice_queue.push <url>` over the
mixer's telnet — Liquidsoap fetches the audio itself, the same way it
fetches every music track from Navidrome, so nothing is ever written to the
station's disk. The voice channel is the only one that carries speech at
level (the sfx bed buries it ~7 dB under the music — measured, twice), and
the queue is FIFO with the duck held across back-to-back items, which is
what makes a live call's turn-after-turn chain work with no timing
arithmetic.

The soundbite studio left this transport at SUB/WAVE 1.36, whose POST
/dj/drop (the upload-and-air door asked for as subwave#1424) airs one
reviewed clip over the admin API — see voicemail/air.py. The relay stays
here on purpose: a phone-in is a stream of three-second turns, and a drop is
an operator press per clip (a booth line each, the station's auto-return
clock reset each time) and a file on the station's disk until its hourly
voice sweep — none of which a live conversation should cost.

The settings keys keep their historical `vm_` prefix: they predate the live
relay, they are deployed, and a rename would silently disconnect every
station that already configured them — where the mixer's telnet lives, and
what base URL the mixer can fetch us at.
"""

from __future__ import annotations

import logging
import os
import socket

log = logging.getLogger("callin.voicemail")

# Where the mixer's telnet lives. The station's own controller default
# (liquidsoap-control.ts): host `broadcast`, port 1234 — resolvable only from
# the station's docker network, which is the one deployment step this
# transport asks for (the container doing the push joins that network).
DEFAULT_MIXER = "broadcast:1234"

_TELNET_TIMEOUT = 4.0


def mixer_address(cfg: dict) -> tuple[str, int]:
    raw = str(cfg.get("vm_mixer_telnet") or "").strip() or DEFAULT_MIXER
    host, _, port = raw.partition(":")
    try:
        return host or "broadcast", int(port or 1234)
    except ValueError:
        return host or "broadcast", 1234


def mixer_reachable(cfg: dict) -> bool:
    """A plain TCP connect — cheap enough to run per send, honest enough to
    pick the backend with. Unreachable is normal (no shared network) and
    means the fallback, not an error. Note the answer is per-PROCESS: the
    web container and the worker sit on their own networks, so one being
    able to reach the mixer says nothing about the other."""
    host, port = mixer_address(cfg)
    try:
        with socket.create_connection((host, port), timeout=2.0):
            return True
    except OSError:
        return False


def probe_and_record(cfg: dict) -> tuple[bool, str]:
    """One preflight, and the verdict written where the web process can read
    it (onair/chunks.py owns the marker). Called from the WORKER — at prewarm
    and at every relay arm — because this is the process whose reachability
    decides whether a phone-in can air, and the dashboard's own probe runs in
    the web container on a different set of networks."""
    from onair import chunks

    base = air_base_url(cfg)
    ok = bool(base) and mixer_reachable(cfg)
    why = "" if ok else ("no air base URL" if not base else "no reachable mixer")
    chunks.record_mixer_verdict(ok, why)
    return ok, why


def telnet_push(cfg: dict, uri: str) -> str | None:
    """``voice_queue.push <uri>`` — returns the RID the mixer minted, or None.

    The response format is the one measured on the live mixer: the RID on its
    own line, then END. (409 in the first probe was the request id, not an
    HTTP status — worth saying because everyone reads it as one.)
    """
    host, port = mixer_address(cfg)
    try:
        with socket.create_connection((host, port),
                                      timeout=_TELNET_TIMEOUT) as sock:
            sock.settimeout(_TELNET_TIMEOUT)
            sock.sendall(f"voice_queue.push {uri}\nquit\n".encode())
            raw = b""
            while b"END" not in raw and len(raw) < 4096:
                chunk = sock.recv(1024)
                if not chunk:
                    break
                raw += chunk
    except OSError as e:
        log.warning("mixer telnet push failed: %s", e)
        return None
    for line in raw.decode(errors="replace").splitlines():
        line = line.strip()
        if line.isdigit():
            return line
    log.warning("mixer answered the push without a RID: %r", raw[:120])
    return None


def air_base_url(cfg: dict) -> str:
    """Where the mixer fetches clips from: the operator's setting, else the
    published token-server port on the host IP the deployment already knows
    (HOST_IP is load-bearing for LiveKit, so it is reliably set). The mixer
    reaches host-published ports today — that is how it gets its music."""
    explicit = str(cfg.get("vm_air_base_url") or "").strip().rstrip("/")
    if explicit:
        return explicit
    host = os.environ.get("HOST_IP", "").strip()
    # TOKEN_PORT is the PUBLISHED port, for a deployment that maps the web
    # container somewhere other than where it listens. It was the only name
    # read here, and it is in no template: an operator who moved the port with
    # the documented TOKEN_SERVER_PORT left the mixer fetching on-air turns
    # from :8100, and the relay went silent.
    port = (os.environ.get("TOKEN_PORT", "").strip()
            or os.environ.get("TOKEN_SERVER_PORT", "").strip() or "8100")
    return f"http://{host}:{port}" if host else ""
