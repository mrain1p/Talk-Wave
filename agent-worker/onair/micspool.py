"""A call's turns, handed from the worker to the process that holds the station's mic.

The live mic (onair/oggopus.py, api/mic_air.py) is one long socket: armed, opened by the
station at a track change, fed audio without a gap, closed. A call's worker cannot hold it.
The mic may open minutes after the caller rang (it waits for the song to end), a taped call
airs entirely after the hangup, and a worker job is gone seconds after the room closes. So
the WEB process streams, and the worker only hands it finished clips.

The two processes meet through `data/` and nowhere else (docs/architecture.md), so the
handover is a directory per call under the on-air store, written the way the relay's telnet
clips already cross (onair/chunks.py):

    <room>/session.json     the worker's ask: how the break starts, how long it may run
    <room>/00001.wav+.json  one finished turn; the .json lands last, so a clip that has one
                            is whole
    <room>/END              no more turns: play out what is here, then close the mic
    <room>/KILL             stop now (the operator's dump, or the switch going off)
    <room>/status.json      the streamer's word back: armed, open, closed, and why

Everything here is a stranger's voice. A session directory is removed when its mic closes,
and `sweep` removes any that outlived a crash.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import time
from pathlib import Path

import jsonstore
from onair import chunks

log = logging.getLogger("callin.onair")

# A session nobody finished: an hour covers the station's longest wait for a track change
# (thirty minutes armed) plus the longest break (ten), with room.
STALE_SECS = 3600

_SAFE = re.compile(r"[^A-Za-z0-9_-]")


def root() -> Path:
    return chunks.SERVE_DIR / "mic"


def _dir(room: str) -> Path:
    return root() / (_SAFE.sub("_", str(room or ""))[:80] or "call")


def _write(path: Path, data: dict) -> bool:
    try:
        jsonstore.write_atomic(path, data, file_mode=0o600)
        return True
    except Exception as e:                                         # noqa: BLE001
        log.warning("mic spool write failed (%s): %s", path.name, e)
        return False


def _read(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


# -- the worker's side ------------------------------------------------------
def begin(room: str, *, start: str, budget_secs: float, **ask) -> bool:
    """Ask for the mic. `start` is 'change' (wait for the song to end) or 'fade' (fade it out
    now); `budget_secs` is how much audio this break may carry. `ask` rides along for the
    streamer: the station DJ's `intro` and `outro` instructions, and whether a `bed` goes
    under the call."""
    d = _dir(room)
    try:
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    except OSError as e:
        log.warning("could not open a mic session for %s: %s", room, e)
        return False
    return _write(d / "session.json", {**ask, "room": room, "start": start,
                                       "budget": float(budget_secs), "at": time.time()})


def add(room: str, wav: Path, kind: str, seconds: float, seq: int) -> bool:
    """One finished turn. The clip moves first and its ticket is written last."""
    d = _dir(room)
    name = f"{int(seq):05d}"
    try:
        shutil.move(str(wav), str(d / f"{name}.wav"))
        os.chmod(d / f"{name}.wav", 0o600)
    except OSError as e:
        log.warning("could not hand a turn to the mic: %s", e)
        return False
    return _write(d / f"{name}.json", {"seq": int(seq), "kind": kind,
                                       "seconds": float(seconds)})


def _mark(room: str, name: str, why: str) -> None:
    try:
        (_dir(room) / name).write_text(str(why or ""), encoding="utf-8")
    except OSError as e:
        log.warning("could not mark the mic session %s: %s", name, e)


def end(room: str, why: str = "") -> None:
    _mark(room, "END", why)


def kill(room: str, why: str = "") -> None:
    _mark(room, "KILL", why)


def status(room: str) -> dict:
    return _read(_dir(room) / "status.json")


# -- the streamer's side ----------------------------------------------------
def sessions() -> list[str]:
    """Directory names of the sessions that have an ask and no closed status."""
    try:
        dirs = [p for p in root().iterdir() if p.is_dir()]
    except OSError:
        return []
    out = []
    for d in sorted(dirs, key=lambda p: p.name):
        if (d / "session.json").is_file() and _read(d / "status.json").get("state") != "closed":
            out.append(d.name)
    return out


def session(name: str) -> dict:
    return _read(root() / name / "session.json")


def next_clip(name: str, after_seq: int) -> dict | None:
    """The lowest-numbered whole clip above `after_seq`: {seq, kind, seconds, wav}."""
    try:
        tickets = sorted(p for p in (root() / name).glob("[0-9]*.json"))
    except OSError:
        return None
    for ticket in tickets:
        d = _read(ticket)
        if int(d.get("seq") or 0) > after_seq:
            return {**d, "wav": ticket.with_suffix(".wav")}
    return None


def waiting_secs(name: str, after_seq: int) -> float:
    """Seconds of finished turns still to play after `after_seq`, by their tickets."""
    try:
        tickets = list((root() / name).glob("[0-9]*.json"))
    except OSError:
        return 0.0
    return sum(float(d.get("seconds") or 0) for d in map(_read, tickets)
               if int(d.get("seq") or 0) > after_seq)


def ended(name: str) -> bool:
    return (root() / name / "END").exists()


def killed(name: str) -> bool:
    return (root() / name / "KILL").exists()


def write_status(name: str, **fields) -> None:
    _write(root() / name / "status.json", {**fields, "at": time.time()})


def finish(name: str, reason: str, **fields) -> None:
    """The mic closed: every clip goes, the verdict stays for the worker to read."""
    d = root() / name
    try:
        for p in d.glob("[0-9]*.*"):
            p.unlink(missing_ok=True)
    except OSError:
        pass
    write_status(name, state="closed", reason=reason, **fields)


def sweep(stale_secs: float = STALE_SECS) -> int:
    """Remove sessions older than `stale_secs`: closed ones whose verdict has been read by
    now, and any a crash left behind with a caller's voice in it."""
    gone = 0
    cutoff = time.time() - stale_secs
    try:
        dirs = [p for p in root().iterdir() if p.is_dir()]
    except OSError:
        return 0
    for d in dirs:
        try:
            if d.stat().st_mtime < cutoff:
                shutil.rmtree(d, ignore_errors=True)
                gone += 1
        except OSError:
            continue
    return gone
