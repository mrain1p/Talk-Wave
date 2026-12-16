"""How often an address may make the public card answer "which tier is this key?".

api/auth.caller_tier is the only caller. It lives apart because it is a clock and two
tables, not a gate: the gates in auth.py decide who is let in, this decides how fast a
stranger may ask.
"""

from __future__ import annotations

import logging
import time

log = logging.getLogger("callin.token")

# Fresh-hash pacing for caller_tier: per address and in all.
_TIER_HASHES_PER_IP = 6
_TIER_HASHES_IN_ALL = 30
_TIER_WINDOW_SECS = 60.0
_tier_hashes: dict[str, list[float]] = {}
# An address that spends its whole allowance on wrong keys is guessing. /live is public
# and answers open, guest or admin, so at a flat six a minute it was an oracle good for
# 8,600 tries a day per address against a door the docs describe as locked after five
# (2026-12-16 security review). Each spent allowance now doubles how long that address
# reads as `open` whatever it sends: two minutes, four, up to an hour. Still no ban, and
# only the tier question cools, so the phones behind one address keep ringing.
_TIER_COOL_FIRST_SECS = 120.0
_TIER_COOL_MAX_SECS = 3600.0
_TIER_STRIKE_MEMORY_SECS = 86400.0
_tier_cooling: dict[str, tuple[float, int, float]] = {}   # ip -> (until, strikes, last)


def _tier_hash_allowed(ip: str) -> bool:
    """Whether this address may still spend a hash on an unknown key."""
    now = time.monotonic()
    floor = now - _TIER_WINDOW_SECS
    for k in [k for k, ts in _tier_hashes.items() if not ts or ts[-1] <= floor]:
        del _tier_hashes[k]
    for k in [k for k, v in _tier_cooling.items() if now - v[2] > _TIER_STRIKE_MEMORY_SECS]:
        del _tier_cooling[k]
    if now < _tier_cooling.get(ip, (0.0, 0, 0.0))[0]:
        return False
    mine = [t for t in _tier_hashes.get(ip, ()) if t > floor]
    if len(mine) >= _TIER_HASHES_PER_IP:
        return False
    # The shared allowance protects the CPU from many addresses at once. An address with
    # no miss on record is not part of that crowd: without this, thirty junk keys a
    # minute from five addresses made a real code read as `open` for everybody else.
    total = sum(len(ts) for ts in _tier_hashes.values())
    return not mine or total < _TIER_HASHES_IN_ALL


def _tier_hash_missed(ip: str) -> None:
    now = time.monotonic()
    _tier_hashes.setdefault(ip, []).append(now)
    if len([t for t in _tier_hashes[ip] if t > now - _TIER_WINDOW_SECS]) >= _TIER_HASHES_PER_IP:
        strikes = _tier_cooling.get(ip, (0.0, 0, 0.0))[1] + 1
        wait = min(_TIER_COOL_FIRST_SECS * 2 ** (strikes - 1), _TIER_COOL_MAX_SECS)
        _tier_cooling[ip] = (now + wait, strikes, now)
        log.warning("%s spent its allowance of wrong keys on a public read; its tier "
                    "reads as open for the next %ds", ip, int(wait))
