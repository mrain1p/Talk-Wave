"""Client for the SUB/WAVE controller REST API — the station's read AND write
surface, one class per external service.

Two halves cohabit here:

- READS (best-effort) assemble the pre-call system prompt: now-playing, the
  schedule, the DJ persona, listener counts, the library. A failed read degrades
  the prompt rather than the call — see `degraded()` and `_read_stats`.
- WRITES / ACTIONS (admin-gated) are the wrappers behind the DJ's station-
  changing tools — queue a track, take a request, like/unlike, block, run a
  segment, take over the schedule. Each is the local receipt-writing tool for
  its action (architecture invariant 12: every station-changing action leaves a
  receipt the DJ cannot forge). They carry the operator's admin credential; they
  are NOT public and NOT unauthenticated.

An earlier docstring called this a "slim read-only client" whose actions "go
through MCP" over "public reads, no auth" — none of which survived the write
wrappers landing here, and the stale description misled for a while. The shape
is right (one client per external service), so the fix was the words, not a
split into read/write classes.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re as _re
import time
from pathlib import Path

import httpx

import settings as settings_store
from log_setup import describe

log = logging.getLogger("callin.station")

# Consecutive failed reads across every client in this process, so the token
# server can tell the card "the station is struggling" instead of silently
# serving thin prompts. Any successful read resets it.
_read_stats = {"consecutive_failures": 0}
_DEGRADED_AFTER = 3


def degraded() -> bool:
    return _read_stats["consecutive_failures"] >= _DEGRADED_AFTER


# Lines WE handed the station to speak, so the next conversation can recognise
# them in the station's own feeds. The kind we send with them cannot do it:
# /dj/say accepts only SAY_KINDS = ['dj-speak', 'link'] and silently coerces
# anything else, so every "callin" / "voicemail" marker this codebase sends is
# stored by the station as plain 'dj-speak'. Checked against the live session
# feed 2026-08-23: no 'callin' kind exists anywhere in it, which means the
# briefing's kind-based privacy filter (brain/briefing._PRIVATE_KINDS) has
# never once fired on a real deployment — a past caller's hand-back line was
# reaching the next caller's prompt as ordinary booth chatter.
#
# ON DISK, not only in this process (review, 2026-11-15). The comment that
# stood here said "one worker process serves many calls" — and LiveKit runs
# every call in its own job process (main.py; the persona cache below says so
# itself). So the hand-back line aired from call N's process, during its
# shutdown, was in a ledger that died with that process, and call N+1's
# briefing — a fresh process, an empty deque — never recognised it: the
# filter was dead by construction, and the previous caller's business could
# reach the next caller's "Things YOU said on the broadcast". The deque stays
# as this process's own fast path (the text line and the previews live in
# one long-running process); the file beside the other per-process caches is
# what the NEXT process reads.
#
# The file holds no words: each row is (when, sha256 of the normalised first
# 160 characters) — enough to recognise a line, nothing to read back. A
# caller's name in a dedication is not something to leave lying in data/.
import hashlib as _hashlib
from collections import deque as _deque
from urllib.parse import quote as _quote

import jsonstore


def _seg(value) -> str:
    """One id, safe to drop into a URL PATH segment.

    Every id here arrives from the station via a tool result the MODEL has
    relayed, or from a caller's own words — never ours to trust with the
    shape of a path. Unquoted, a crafted id like "../../schedule/override"
    re-targets the request at a different station endpoint under the admin
    credentials we attach, which reaches DELETE routes whose own tools the
    operator disabled — defeating the per-tool grant boundary the tier
    ladder is built on (httpx collapses the dot-segments at build time).
    request_status and unblock_track always quoted; three siblings did not
    (security sitting, 2026-08-28). One quoter now, so a new path-building
    call cannot forget again. `safe=''` leaves a slash as %2F, not a
    separator.

    Dots are ALSO encoded — the subtle half, caught by the cloud review the
    same day. `.` is unreserved per RFC 3986, so `quote('..')` returns `'..'`
    unchanged, and httpx's build-time dot-segment collapse still fires on a
    bare `..` id: `/dj/queue/..` becomes `/dj`. Only the slash-carrying input
    the first test used was actually neutralised; a plain `..` still
    traversed. Encoding dots to %2E defeats the collapse (httpx removes the
    literal `..` before decoding, never the encoded form), and a station
    decodes %2E back to `.` so a legitimate dotted id still resolves.
    """
    return _quote(str(value), safe="").replace(".", "%2E")

_AIRED_MAX = 80
_AIRED_BY_US: _deque = _deque(maxlen=_AIRED_MAX)
_AIRED_TTL_SECS = 2 * 3600.0


def _aired_path() -> Path:
    """Read per call, like the push file: a test (or a re-homed data dir)
    redirects it with the environment, with no import-order trap."""
    return jsonstore.store_path(
        "AIRED_BY_US_PATH",
        Path(__file__).parent.parent / "data" / "aired-by-us.json")


def _norm_spoken(text: str) -> str:
    return " ".join(str(text or "").lower().split())


def _aired_key(norm: str) -> str:
    return _hashlib.sha256(norm[:160].encode("utf-8")).hexdigest()


def _aired_on_disk(now: float) -> list[list]:
    """The shared ledger's live rows — [] for a missing, corrupt or
    wrong-shaped file, which only ever costs filtering, never a call."""
    rows = jsonstore.read_or(_aired_path(), [])
    out = []
    for row in rows:
        try:
            at, key = float(row[0]), str(row[1])
        except (TypeError, ValueError, IndexError, KeyError):
            continue
        if now - at <= _AIRED_TTL_SECS:
            out.append([at, key])
    return out


def note_aired_by_us(text: str) -> None:
    t = _norm_spoken(text)
    if not t:
        return
    now = time.time()
    _AIRED_BY_US.append((now, t))
    try:
        # Pruned on every write to the same window and bound as the deque.
        # Atomic (tmp + replace), so a briefing reading mid-write sees the
        # old file or the new one; 0o644 stated because both containers read
        # it off the shared mount and a Synology share hands out mode 000.
        rows = _aired_on_disk(now) + [[now, _aired_key(t)]]
        jsonstore.write_atomic(_aired_path(), rows[-_AIRED_MAX:],
                               file_mode=0o644, indent=None)
    except Exception as e:                                    # noqa: BLE001
        # The line is already on air; this is bookkeeping about it.
        log.debug("could not persist the aired-line ledger (harmless): %s", e)


def said_by_us(text: str) -> bool:
    """Did WE put this line on air recently?

    Matched on the first 160 normalised characters so a clip on either side
    (the session feed's, or the briefing's own 220-char clip) cannot hide the
    match. Two hours is the window: the caller this protects is the NEXT one,
    minutes away, not tomorrow's.
    """
    t = _norm_spoken(text)[:160]
    if not t:
        return False
    now = time.time()
    if any(now - at <= _AIRED_TTL_SECS and t == line[:160]
           for at, line in _AIRED_BY_US):
        return True
    # Not ours in THIS process — but the line this exists to catch was aired
    # by the previous call's process. See the note above _AIRED_BY_US.
    key = _aired_key(t)
    return any(key == stored for _at, stored in _aired_on_disk(now))


# Reads are quick or they're broken. ACTIONS are not: /dj/skill runs a whole
# segment (script, then speech) before it answers, and /dj/say re-voices a line
# through the station's own TTS. Both routinely take longer than the read
# timeout — and a timeout was being reported to the caller as "that didn't
# work" while the segment was audibly going out on air.
ACTION_TIMEOUT = 45.0

# A voice drop (POST /dj/drop, SUB/WAVE 1.36) is slower than any of those, and
# not because the station is slow: it rides the SAME voice serialiser as
# /dj/say, and its 200 arrives only once its handoff is written — after the
# hold of whatever speech was queued ahead of it (an intro's length plus
# ~1.5s). The line said after a drop answers after the drop's own hold, up to
# ~90s. ACTION_TIMEOUT would read a perfectly good drop as a failure, and a
# failure here is a fallback that airs the caller's message a second time.
# The write leg is bounded separately: 20 MiB on a LAN is seconds, and a
# body that cannot go out in 30 never reached the station at all.
DROP_TIMEOUT = httpx.Timeout(150.0, write=30.0)
DROP_PROBE_TIMEOUT = 6.0
# The route's own limits (routes/dj.ts): multer's 20 MiB cap, and a format
# chosen by the filename's extension and nothing else — a .wav body named
# .bin is a 400. Checked here so a refusal we can predict costs no upload.
DROP_MAX_BYTES = 20 * 1024 * 1024
DROP_FORMATS = ("mp3", "wav", "ogg", "oga", "flac", "m4a", "aac", "opus")

# /request is not one of those: it files the slip and answers with an id, and
# the matching happens afterwards (request_status). 45s of a frozen station
# was 45s of a caller in silence before "it's in" (review, 2026-11-28, E4).
REQUEST_TIMEOUT = 10.0

# The library reads are the third case: not an action, but not quick either.
# Measured against the operator's live station (381,023 tracks) a filtered
# /library/browse takes ~4.1s — the default read timeout is 4.5s, so it sat a
# few hundred milliseconds from tripping and duly tripped on a real call, where
# the DJ told the caller it "couldn't read the library just now". The station is
# doing real work over a big index; give it room, but far less than an ACTION,
# because a caller is waiting on the answer.
LIBRARY_TIMEOUT = 15.0

# How long /lyrics/current is given to finish a lookup it says is `pending`
# (SUB/WAVE 1.28): one re-ask after each wait, in order. Short on purpose — a
# caller is holding — and the last answer is returned as-is, flag included.
LYRICS_PENDING_WAITS = (0.8, 1.2)

# POST /library/blocklist/check takes at most this many rows a call
# (routes/library.ts BLOCK_CHECK_MAX).
BLOCK_CHECK_MAX = 500

# The station's TTS boundary (its spoken-script-policy module, upstream
# #1455): under an English or UNSET persona language -- unset is the product
# default, and every persona on this deployment is unset -- any Han,
# Hiragana, Katakana or Hangul in a line handed to /dj/say is DELETED before
# the booth speaks it, while the `spoken` text echoed back to us still
# carries it. So every sender of caller-derived text needs to know what will
# actually air. Mirrored as explicit ranges because stdlib `re` has no
# \p{Script=}: the four scripts' main blocks plus the extensions upstream's
# property classes include -- halfwidth katakana, compatibility ideographs,
# the Han extensions, hangul jamo. An explicitly non-English persona keeps
# its script upstream; if the operator ever sets one, this mirror needs that
# language plumbed in.
NATIVE_SCRIPT_RE = _re.compile(
    "[\u1100-\u11ff\u3005\u3007\u3041-\u30ff\u3130-\u318f\u31f0-\u31ff"
    "\u3400-\u4dbf\u4e00-\u9fff\ua960-\ua97f\uac00-\ud7a3\ud7b0-\ud7ff"
    "\uf900-\ufaff\uff66-\uff9f\uffa0-\uffdc\U00020000-\U0002fa1f]")


def booth_spoken_text(text) -> str:
    """The line as the booth will actually speak it -- native-script
    characters removed, the way the station's own boundary removes them.
    Compare with the original: a difference means part of the line will not
    be heard on air, and any receipt built on it must say so."""
    return NATIVE_SCRIPT_RE.sub("", str(text or ""))


def _squash_name(value) -> str:
    """A name as a caller says it — call/tools/rows.py's `_squash`, which
    this module may not import (the client sits below the tools)."""
    text = _re.sub(r"['’]", "", str(value or "").casefold())
    return " ".join(_re.sub(r"[\W_]+", " ", text).split())


def _body(r: httpx.Response) -> dict:
    """A 2xx is the success signal, not the body's shape. Some station
    endpoints answer with an empty body, plain text, or a bare list — calling
    .json() blind turned those into exceptions and, one layer up, into the DJ
    telling the caller an action had failed."""
    try:
        data = r.json() if r.content else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {"result": data}


def _sent_but_unconfirmed(e: Exception) -> bool:
    """True when the request reached the station but the answer didn't come
    back in time. The action has almost certainly run, so this must NOT be
    reported as a failure — the honest line is "it's gone through".

    Only a ReadTimeout says that. It used to be every TimeoutException bar
    ConnectTimeout, which swept in PoolTimeout — raised BEFORE a connection is
    even acquired, so nothing left this process — and WriteTimeout, where the
    request body never finished going out. Both were reported to the caller as
    done, which is the one thing a receipt must never get wrong.
    """
    return isinstance(e, httpx.ReadTimeout)

# Whether the booth-log read has already said it is blind (no credentials,
# or the station refusing them). One line, not one per 4s poll; reset by the
# next read that works so a recurrence is logged again.
_dj_log_state: dict = {"warned": False}

# Last-known-good persona, shared across calls in this process.
#
# Why: GET /dj is lazily cached on the station side. Warm it answers in ~15ms,
# but the first read after a quiet spell has been measured at 19.5s — which
# would otherwise sit in front of every call as dead air while the caller
# listens to ringing. A slightly stale persona is far better than a caller
# waiting, so a slow read falls back to the last one that worked.
_persona_cache: dict = {"value": None, "at": 0.0}
_PERSONA_TTL = 300.0

# The same fallback, but on DISK — because every call is its own job process,
# so the in-process cache above is empty at the start of each one and can only
# help within a single call. When the whole station is timing out (observed
# 2026-08-10: every read ReadTimeout, so /dj, /now-playing AND /personas all
# failed), a fresh process had nothing to fall back to and answered as the
# generic "the DJ" on "SUB/WAVE" — the wrong DJ, the wrong station name, on a
# real caller. This file lets the next process reuse the last persona and
# station name that actually resolved.
_PERSONA_FILE = Path(
    os.environ.get("LAST_PERSONA_PATH",
                   Path(__file__).parent.parent / "data" / "last-persona.json")
)


def _remember_persona(persona: dict, station: str) -> None:
    try:
        _PERSONA_FILE.parent.mkdir(parents=True, exist_ok=True)
        _PERSONA_FILE.write_text(json.dumps(
            {"persona": persona, "station": station, "at": time.time()}))
    except Exception as e:                                    # noqa: BLE001
        log.debug("could not remember the last persona (harmless): %s", e)


def _recall_persona() -> dict | None:
    """The last persona+station that resolved, if recent enough to trust."""
    try:
        d = json.loads(_PERSONA_FILE.read_text())
        if time.time() - float(d.get("at") or 0) < _PERSONA_TTL:
            return d
    except Exception:                                         # noqa: BLE001
        pass
    return None


# What a library read handed back, by track id, so a later queue-by-id can
# send the WHOLE row. /dj/queue-track pushes its body as the track itself —
# title, artist, album, duration, genres — and never re-reads the library, so
# a row the model trimmed to an id and a title aired with no artist: the
# 2026-12-13 live drill played "September — undefined", and the caller's card
# read "by ?". Bounded, per client.
_ROWS_KEPT = 400


def _rows_in(found) -> list:
    """The track rows in a read's answer: a list of rows, or a dict holding
    one under rows / tracks / results."""
    if isinstance(found, dict):
        for key in ("rows", "tracks", "results"):
            if isinstance(found.get(key), list):
                return found[key]
        return []
    return found if isinstance(found, list) else []


def _remembers_rows(fn):
    """Keep every row a library read returned, for StationClient.full_row."""
    import functools

    @functools.wraps(fn)
    async def wrapper(self, *args, **kwargs):
        found = await fn(self, *args, **kwargs)
        kept = self.__dict__.setdefault("_rows", {})
        for row in _rows_in(found):
            if isinstance(row, dict) and row.get("id") and row.get("title"):
                kept.pop(str(row["id"]), None)
                kept[str(row["id"])] = row
        while len(kept) > _ROWS_KEPT:
            kept.pop(next(iter(kept)))
        return found
    return wrapper


class StationClient:
    def __init__(self, base_url: str | None = None, timeout: float = 4.5,
                 remember: bool = True) -> None:
        # remember=False is for a client built on a URL the operator is only
        # PREVIEWING (handle_test_station). The persona caches — this process's
        # and data/last-persona.json on the shared /data mount — are the
        # worker's wrong-DJ fallback, and a preview of somebody else's station
        # used to write the foreign DJ into both, so the next real caller whose
        # /dj read was slow got greeted by a DJ from another station.
        self._remember = remember
        # 4.5s, down from 8s (2026-08-10). A warm station answers a read in
        # ~15ms; the only slow read is a cold or overloaded one, and waiting
        # 8s for it put ~12s of ringing in front of a caller (it used to be
        # 4-5s). The persona and voice both have last-known-good DISK caches
        # now, so a read that misses this window falls to the RIGHT DJ and the
        # RIGHT voice — stale by minutes at worst — instead of making the
        # caller wait. Action writes keep their own long ACTION_TIMEOUT.
        # Which station this points at is a setting, so it can be re-homed
        # from the settings page without a restart.
        self._client = httpx.AsyncClient(
            base_url=base_url or settings_store.station_base_url(), timeout=timeout
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, retries: int = 0) -> dict:
        """Reads are best-effort — a call should still connect if the station
        is mid-restart, just with a thinner prompt."""
        for attempt in range(retries + 1):
            try:
                r = await self._client.get(path)
                r.raise_for_status()
                _read_stats["consecutive_failures"] = 0
                # Every read here is asked for an object. A 200 carrying `null`
                # or a list (a proxy, a route that changed) is an empty answer,
                # not an AttributeError in snapshot() that ends the call.
                data = r.json()
                return data if isinstance(data, dict) else {}
            except Exception as e:
                if attempt < retries:
                    log.info("station read %s failed (%s) — retrying",
                             path, describe(e))
                    continue
                _read_stats["consecutive_failures"] += 1
                log.warning("station read %s failed: %s", path, describe(e))
                return {}
        return {}

    async def health(self) -> dict:
        return await self._get("/health")

    async def now_playing(self) -> dict:
        return await self._get("/now-playing")

    async def live_dj(self) -> dict:
        """Who is on air right now — name, tagline, and `soul` (the DJ Card).

        The one known-slow endpoint (lazy cache on the station side). It USED
        to get one retry, on the theory that a cold first read warms the
        station cache for a fast second. But a retry doubles the worst case —
        two full timeouts, ~9s of ringing in front of the caller — and since
        both the persona and the voice now have last-known-good DISK caches, a
        read that misses the window falls to the RIGHT DJ (stale by minutes)
        far faster than a second attempt could ever return. Speed beats a
        marginally fresher persona on a line where the caller is listening to
        the phone ring. No retry: one timeout, then the cache.
        """
        return await self._get("/dj")

    async def personas(self) -> list[dict]:
        return (await self._get("/personas")).get("personas", [])

    async def schedule(self) -> dict:
        return await self._get("/schedule")

    async def state(self) -> dict:
        return await self._get("/state")

    async def dj_log(self) -> list[dict] | None:
        """The station's booth log, newest first — admin GET /debug/dj-log.

        The guard's speech read since SUB/WAVE 1.21 (#1858), when the log left
        the public /state projection; the admin route serves the same 50-line
        slice. Three answers, kept apart on purpose:

        - a list: the station answered. Empty is a quiet booth, not a fault.
        - None: nothing could be learned, and NOT because the station is
          struggling — no admin credentials, or a 401/403/404 (a wrong
          password, a station with no such route). Logged once rather than
          on every 4s poll, and the guard reads it as it read a blank log:
          quiet. Blind, but no worse than the day this was found.
        - an exception: a timeout, a refused connection, a 5xx. RAISED, not
          swallowed like `_get` does, so the guard's own rule applies — a
          read that cannot prove the air is clear holds the gate briefly
          (call/air.py FAIL_HOLD), because a congested station is exactly
          when the on-air DJ is most likely mid-link.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            if not _dj_log_state["warned"]:
                _dj_log_state["warned"] = True
                log.warning("no station admin credentials — the on-air speech "
                            "read (GET /debug/dj-log) is blind until they are set")
            return None
        r = await self._client.get(
            "/debug/dj-log", auth=httpx.BasicAuth(user, password))
        if r.status_code in (401, 403, 404):
            if not _dj_log_state["warned"]:
                _dj_log_state["warned"] = True
                log.warning("GET /debug/dj-log answered %d — the on-air speech "
                            "read is blind until that is fixed", r.status_code)
            return None
        r.raise_for_status()
        _dj_log_state["warned"] = False
        entries = _body(r).get("djLog")
        return entries if isinstance(entries, list) else []

    async def session_feed(self) -> dict:
        """The live DJ session's chat history — the station serves it FOR a
        player booth feed (its own words), sfx already filtered out. Empty
        when nobody is on."""
        return await self._get("/session")

    async def themes(self) -> dict:
        """The station's theme registry and which one is on air.

        `effective` is what a listener's player is actually painted in: an
        on-air show's own themeId outranks the station-wide default, so this
        follows the programme rather than the settings page. Every entry
        carries a `tokens` map and a light/dark `mode`.
        """
        return await self._get("/themes")

    async def session(self) -> dict:
        return await self._get("/session")

    async def snapshot(self, with_skills: bool = False) -> dict:
        """Everything the prompt needs, fetched concurrently.

        Serially these cost ~1s on a good day and far more when the station's
        persona cache is cold; the caller hears all of it as ringing. The
        skill catalogue joins the same gather when segments are enabled, so
        knowing the show costs no extra ringing time.
        """
        async def _skills() -> list[dict]:
            return await self.list_skills() if with_skills else []

        async def _audience() -> dict:
            # The station-wide switch, not the caller's tier: the snapshot is
            # shared (station_prefetch) and the briefing gates who hears it.
            import settings as settings_store

            wanted = str(settings_store.load().get("allow_listener_countries")
                         or "off").lower() != "off"
            return await self.audience() if wanted else {}

        (dj, personas, now, state, session, schedule, skills,
         audience) = await asyncio.gather(
            self.live_dj(), self.personas(), self.now_playing(),
            self.state(), self.session(), self.schedule(), _skills(),
            _audience(),
        )
        return {
            "dj": dj, "personas": personas, "now_playing": now,
            "state": state, "session": session, "schedule": schedule,
            "skills": skills, "audience": audience,
        }

    async def audience(self, since_minutes: int = 1440) -> dict:
        """The station's own audience rollup — GET /audience: distinct
        listeners a day, and the countries, sites and pages they came from.
        Admin-gated; {} when unavailable. Only the countries ever reach a
        caller (briefing._fmt_audience). Short timeout: it rides the
        snapshot's gather, and must never be the read the ringing waits on.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {}
        try:
            r = await self._client.get(
                "/audience", params={"sinceMinutes": int(since_minutes)},
                auth=httpx.BasicAuth(user, password), timeout=4.0)
            r.raise_for_status()
            return _body(r)
        except Exception as e:
            log.info("audience unavailable: %s", describe(e))
            return {}

    def persona_from(self, dj: dict, personas: list[dict]) -> dict:
        """Resolve the on-air persona from an already-fetched snapshot."""
        name = dj.get("name")
        persona_id = dj.get("id") or dj.get("personaId")

        if not persona_id and name:
            for p in personas:
                if p.get("name") == name:
                    persona_id = p.get("id")
                    break

        # The station sets an on-air language per persona (free text — "Turkish",
        # "Türkçe"; empty means English). This dict is CONSTRUCTED rather than
        # passed through, so every field not named here is dropped — and
        # `language` was, which meant the prompt never carried it and the DJ had
        # nothing to tell it what language it works in.
        #
        # It inferred one instead, from whatever was in the briefing. Heard on
        # 2026-08-18: Brock, an English persona with no CJK anywhere in his own
        # description, opened a call in Mandarin and stayed there — the station
        # was rotating Mandarin-titled tracks, one show on the schedule is named
        # in Chinese, and the previous presenter (who does work in Mandarin) had
        # her on-air line quoted verbatim into his context. The caller spoke
        # English throughout.
        #
        # Preferring /dj and falling back to the roster, because /dj is the live
        # answer but times out often enough to matter (see the note above).
        language = str(dj.get("language") or "").strip()
        if not language and persona_id:
            for p in personas:
                if p.get("id") == persona_id:
                    language = str(p.get("language") or "").strip()
                    break

        resolved = {
            "id": persona_id or "default",
            "name": name or "the DJ",
            "soul": dj.get("soul", ""),
            "tagline": dj.get("tagline", ""),
            # Carried on the persona so the prompt's station-name line has a
            # fallback when /dj timed out — see brain/assemble.py.
            "station": dj.get("station", ""),
            # How this persona sets a record up. 'announce' is the station's
            # word for a DJ who says exactly "This is <artist>." and nothing
            # else (#1497, schemas/persona.ts:84-88) — a manner the operator
            # chose, which the call line was overriding with its own.
            "linkStyle": ("announce"
                          if str(dj.get("linkStyle") or "") == "announce"
                          else "natural"),
            # Where the station broadcasts from, as the station publishes it
            # (public.ts resolveOnAirLocation — the broad location, never the
            # precise one). The DJ had no answer to "where are you?" but its
            # own invention.
            "location": str(dj.get("location") or "").strip()[:80],
            "language": language,
        }

        if name:
            if self._remember:
                _persona_cache["value"] = resolved
                _persona_cache["at"] = time.time()
                _remember_persona(resolved, resolved["station"])
            return resolved

        if not self._remember:
            # A preview reports what THIS station answered, nothing else. The
            # fallbacks below are the home station's last-known-good DJ, and
            # handing one back here would make a dead preview look alive.
            return resolved

        # No live answer. Prefer the in-process cache (fastest, same call),
        # then the disk cache from a previous call's process — either beats
        # collapsing a real DJ into the generic default.
        if _persona_cache["value"] and (time.time() - _persona_cache["at"]) < _PERSONA_TTL:
            log.warning("station /dj was slow or empty — using this process's last persona")
            return _persona_cache["value"]
        recalled = _recall_persona()
        if recalled and recalled.get("persona"):
            log.warning("station /dj was slow or empty — using the last persona "
                        "on record (%s)", recalled["persona"].get("name"))
            p = dict(recalled["persona"])
            p.setdefault("station", recalled.get("station", ""))
            return p

        return resolved

    async def resolve_live_persona(self) -> dict:
        """Resolve the on-air persona to {id, name, soul, tagline}.

        `GET /dj` returns the live persona but not always its id, so match it
        back against `GET /personas` by name to recover the id that
        persona-voices.json is keyed on.
        """
        dj = await self.live_dj()
        personas = await self.personas() if not (dj.get("id") or dj.get("personaId")) else []
        return self.persona_from(dj, personas)

    # djLog kinds that mean the on-air DJ is actually making sound. Everything
    # else in that log (picker, queued, scheduler, mix…) is bookkeeping.
    # Checked against the station's own queue/kinds.ts VOICE_KINDS on the
    # 2026-08-31 upstream pass: the station logs "hourly-check" (never
    # "hourly", which no release has emitted), and "banter" and "handoff"
    # are speech this guard could not see — a banter exchange or a mic-pass
    # sign-off just before pickup slipped past the same-persona overlap
    # check. "hourly" stays for any older station that did say it.
    ON_AIR_SPEECH_KINDS = {
        "link", "dj-speak", "station-id", "sfx", "hourly", "hourly-check",
        "banter", "handoff", "segment", "skill",
    }

    async def on_air_speech(self, state: dict | None = None) -> tuple[float, str] | None:
        """The newest thing the on-air DJ said: (seconds since it started, the
        words themselves). Returns None if the log shows no speech.

        Used to avoid the same persona talking on air and on the call at the
        same time. The words matter as much as the clock: the log records when
        an utterance started, never when it ended, so the guard sizes the end
        from the words (call/air.speaking_secs). When `t` is stamped depends
        on the station's generation: pre-1.8 stamps at handoff to the playout
        (a couple of seconds before it is audible), 1.8+ stamps at air time
        (its #1390). The guard's HANDOFF_LAG_SECS pad covers the older shape
        and is deliberately kept for both — see call/air.py.
        """
        from datetime import datetime, timezone

        st = state if state is not None else await self.state()
        if "djLog" in st:
            entries = st.get("djLog") or []
        else:
            # SUB/WAVE 1.21 (#1858) took the log off the public /state read:
            # it is operator diagnostics, and the public projection became an
            # allowlist. Found on the 2026-11-09 upstream pass with the
            # operator's station already on 1.29 — for weeks every poll had
            # read the absent key as a quiet booth, and the same-persona
            # overlap guard had been running on the voice.* webhooks alone.
            # The key's PRESENCE is the version test: an older station still
            # publishes it here and is not asked twice.
            entries = await self.dj_log() or []
        newest = None
        message = ""
        for entry in entries:
            kind = str(entry.get("kind") or "")
            # Skill segments are logged under their own name, so treat anything
            # that isn't recognisably bookkeeping as speech.
            speechy = kind in self.ON_AIR_SPEECH_KINDS or kind.startswith(("dj", "seg"))
            if not speechy:
                continue
            raw = entry.get("t")
            if not raw:
                continue
            try:
                when = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            except ValueError:
                continue
            if newest is None or when > newest:
                newest = when
                message = str(entry.get("message") or "")

        if newest is None:
            return None
        since = max(0.0, (datetime.now(timezone.utc) - newest).total_seconds())
        return since, message

    @staticmethod
    def _epoch_secs(value) -> float:
        """A station timestamp as epoch seconds, or 0.0. Epoch seconds, epoch
        millis and an ISO string all arrive on this field depending on which
        read produced it, so the shape is inferred rather than assumed —
        the same generosity api/hook_receiver._epoch applies for the same
        reason."""
        if value in (None, ""):
            return 0.0
        try:
            n = float(value)
            return n / 1000.0 if n > 1e11 else n
        except (TypeError, ValueError):
            pass
        try:
            from datetime import datetime

            return datetime.fromisoformat(
                str(value).replace("Z", "+00:00")).timestamp()
        except (TypeError, ValueError):
            return 0.0

    # The longest this will sit on a line waiting for a record to end. A
    # track is three to five minutes; a hand-back that waited a whole one
    # would land after the moment it was written about, so past this it goes
    # out over the music rather than going out stale.
    GAP_WAIT_CEILING_SECS = 150.0

    async def seconds_until_gap(self) -> float:
        """How long until the record now playing ends, or 0.0 if unknowable.

        The station's own talk-slot scheduler holds spoken segments to the
        boundary (#1562), and `broadcast/talk-air.ts` keeps MANUAL triggers —
        which is every line this sidecar sends — exempt by design. So with the
        switch on, this line is the only voice that still lands over a vocal.

        `track.play` cannot answer this: it carries title, artist and source
        and no duration (routes/webhooks.ts documents the payload). /now-playing
        does — the same read the snapshot already makes — and the arithmetic is
        the widget's: started + length - now.
        """
        try:
            now = await self.now_playing()
        except Exception as e:                                 # noqa: BLE001
            log.info("no now-playing read for the gap: %s", describe(e))
            return 0.0
        track = (now.get("nowPlaying") or now.get("track")
                 or now.get("current") or {}) if isinstance(now, dict) else {}
        if not isinstance(track, dict):
            return 0.0
        started = self._epoch_secs(track.get("timestamp") or track.get("startedAt"))
        try:
            length = float(track.get("duration") or 0)
        except (TypeError, ValueError):
            length = 0.0
        if not (started and length > 0):
            return 0.0
        left = (started + length) - time.time()
        # A negative or absurd answer means the station's clock and ours
        # disagree, or the record ended while we were asking. Either way there
        # is no gap to wait for that we can prove.
        return left if 0 < left <= 3600 else 0.0

    async def dj_say(self, text: str, mode: str = "styled", kind: str = "callin",
                     hold_for_gap: bool = False, before: str = "",
                     timeout: float | None = None) -> dict:
        """Hand a line to the on-air DJ. `styled` lets the station rewrite it in
        the persona's own voice before speaking it, so the call-in agent's
        phrasing doesn't have to match the broadcast voice exactly.

        `kind` is OUR intent marker, not the station's vocabulary: /dj/say
        accepts only 'dj-speak' and 'link' and silently coerces everything
        else to 'dj-speak' (heavy duck, solo moment — which is what every
        caller of this wants). It never comes back in any station feed, so
        nothing downstream may branch on it; recognising our own lines is
        `said_by_us`'s job, fed below.

        Admin-only (the endpoint 401s without credentials).

        `before` (SUB/WAVE 1.36, #2520) is a queued row's `qid` from /state:
        the line WAITS in the queue and airs at the change into that track,
        in place of its link — a dedication said as the caller's record
        starts, not minutes before it. The answer then carries `placed`
        ({id, before, durationSec}). A station older than 1.36 ignores the
        field and airs the line at once, which is why callers only send a qid
        that /state gave them (1.35 rows have none). A row that can no longer
        take it answers 409 with a `reason` (not-queued, airing, break-armed)
        and the mixer 503 mixer-busy: `placement_refused`, nothing aired.

        `timeout` overrides ACTION_TIMEOUT for this one POST. The only caller
        that needs it is the line said after a voice drop: the station answers
        it once the drop's hold has passed, which a long message puts past
        45s (see DROP_TIMEOUT).
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            log.info("skipping on-air handoff — no station admin credentials")
            return {"ok": False, "error": "no station admin credentials"}

        # The station truncates silently at its SAY_TEXT_MAX (500). Cutting
        # here instead, at a sentence-ish boundary of our choosing, beats a
        # raw-mode line going to air chopped mid-word with nothing logged.
        text = str(text or "")
        if len(text) > 500:
            log.warning("on-air line over the station's 500-char cap — "
                        "cutting at %d chars", 500)
            text = text[:500]

        # HELD TO THE GAP, when the operator has asked for that and nobody
        # is waiting on this call. Only the post-call hand-back passes
        # hold_for_gap: a caller mid-conversation cannot be left listening to
        # a record while their own request sits in a queue here.
        if hold_for_gap:
            await self._wait_for_gap()

        body = {"text": text, "mode": mode, "kind": kind}
        if before:
            body["before"] = str(before)
        try:
            r = await self._client.post(
                "/dj/say",
                json=body,
                auth=httpx.BasicAuth(user, password),
                timeout=timeout or ACTION_TIMEOUT,
            )
            if before and r.status_code in (400, 409, 503):
                said = _body(r)
                if said.get("reason") or r.status_code == 409:
                    return {"ok": False, "placement_refused": True,
                            "reason": str(said.get("reason") or ""),
                            "error": said.get("error")
                            or "the station could not place that line"}
            r.raise_for_status()
            body = _body(r)
            # What actually aired (styled mode rewrites `text`), so the next
            # conversation's briefing can recognise this line as its own —
            # the kind marker cannot carry it, see the docstring.
            note_aired_by_us(body.get("spoken") or text)
            return {"ok": True, **body}
        except Exception as e:
            if _sent_but_unconfirmed(e):
                log.warning("on-air line slow to confirm (%s) — treating as sent", e)
                # Best known text: styled mode's rewrite is lost with the
                # response, so the instruction is what there is to match on.
                note_aired_by_us(text)
                return {"ok": True, "unconfirmed": True}
            log.warning("on-air handoff failed: %s", describe(e))
            return {"ok": False, "error": str(e)[:140]}

    async def drop_capability(self) -> dict | None:
        """GET /dj/drop (SUB/WAVE 1.36): {available, maxSec, formats,
        reason?, places} — whether this station will air an uploaded voice
        clip right now, and how long one may run.

        None means "no drops here, for a reason this side cannot fix": no
        credentials, a station older than 1.36 (the controller's catch-all
        404), credentials it refuses, or a read that failed. The caller of
        this treats every None the same way — the DJ reads the message — so
        telling them apart would only feed a log line. `available: false`
        is different and passed through: the station has the route and says
        why it is off (no ffmpeg), which the receipt can repeat."""
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return None
        try:
            r = await self._client.get(
                "/dj/drop", auth=httpx.BasicAuth(user, password),
                timeout=DROP_PROBE_TIMEOUT)
            if self._route_missing(r) or r.status_code in (401, 403):
                return None
            r.raise_for_status()
            return _body(r)
        except Exception as e:                                # noqa: BLE001
            log.info("voice-drop capability read failed: %s", describe(e))
            return None

    async def dj_drop(self, audio: bytes, filename: str = "soundbite.wav",
                      before: str = "") -> dict:
        """Air an audio clip on the station's voice channel — POST /dj/drop
        (SUB/WAVE 1.36), the official door for what the studio did over the
        mixer's telnet from 2026-08-17: a tokened URL pushed onto
        voice_queue, which needed Talk Wave on the station's docker network,
        a public fetch route of our own, and a 0.8s sleep to out-wait the
        mixer's say.txt poll so the clip could not air ahead of its intro.

        None of that survives here. The station transcodes the upload (44.1k
        mono, -18 LUFS, its own 800ms lead-in) and airs it through the SAME
        serialiser as /dj/say, so awaited say → drop → say keeps FIFO order
        with no sleeps. The cost is the wait: this answers only once the
        drop's handoff is written, i.e. after earlier speech's hold — hence
        DROP_TIMEOUT. A drop is an operator press on the station's side
        (booth line 'Voice drop (m:ss)', resets its auto-return clock), the
        same as /dj/say already is.

        Multipart, the field named exactly `file` (anything else is a 400
        'Unexpected field'); the format is the filename's extension and
        nothing else. `before` (a queued row's qid) places the clip at that
        track's change — passed only when given; a 409 or a reasoned 503
        then means the placement was refused and nothing aired.

        Returns {ok, status, error, reason, durationSec, deferred, placed,
        refused, unconfirmed} — only the keys that apply. A ReadTimeout is
        {ok: True, unconfirmed: True}: the body went out and the station
        almost certainly took it, and the one wrong answer here is "failed",
        because the fallback for a failed drop is the DJ reading the same
        message — twice on air.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {"ok": False, "error": "no station admin credentials"}
        refusal = self._drop_preflight(audio, filename)
        if refusal:
            return {"ok": False, "refused": True, "error": refusal}
        ext = filename.rsplit(".", 1)[-1].lower()
        mime = "audio/wav" if ext == "wav" else "application/octet-stream"
        try:
            r = await self._client.post(
                "/dj/drop",
                files={"file": (filename, bytes(audio), mime)},
                data={"before": str(before)} if before else None,
                auth=httpx.BasicAuth(user, password),
                timeout=DROP_TIMEOUT,
            )
        except Exception as e:                                # noqa: BLE001
            if _sent_but_unconfirmed(e):
                log.warning("voice drop slow to confirm (%s) — treating as "
                            "sent", e)
                return {"ok": True, "unconfirmed": True}
            log.warning("voice drop failed: %s", describe(e))
            return {"ok": False, "error": str(e)[:140]}
        return self._drop_answer(r, bool(before))

    @staticmethod
    def _drop_preflight(audio: bytes, filename: str) -> str:
        """The refusals the station would make that we can see coming — an
        empty clip, a format it does not take, a body over multer's cap.
        '' when the upload is worth sending."""
        if not audio:
            return "there is no audio to drop"
        name = str(filename or "")
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if ext not in DROP_FORMATS:
            return f"the station does not take '.{ext}' drops"
        if len(audio) > DROP_MAX_BYTES:
            return "the clip is over the station's 20 MB drop limit"
        return ""

    @staticmethod
    def _drop_answer(r: httpx.Response, placing: bool) -> dict:
        """The station's answer to a drop, as the studio needs to read it.
        Every 400 is a refused upload (no file, too big, wrong format,
        undecodable, too short or long); a 503 WITHOUT a reason is a station
        with no ffmpeg, which no retry fixes; a reason on a 409/503 belongs
        to placement only. 502 means nothing aired."""
        said = _body(r)
        status = r.status_code
        if 200 <= status < 300:
            out = {"ok": True, "status": status,
                   "durationSec": said.get("durationSec"),
                   "deferred": bool(said.get("deferred"))}
            if said.get("placed") is not None:
                out["placed"] = said.get("placed")
            return out
        reason = str(said.get("reason") or "")
        defaults = {
            400: "the station refused the clip",
            401: "the station refused the admin credentials",
            429: "the station's admin login is locked",
            502: "nothing aired, see the booth log",
            503: ("the station is busy" if reason
                  else "the station has no ffmpeg to take drops"),
        }
        out = {"ok": False, "status": status,
               "error": str(said.get("error") or said.get("code") or "")
               or defaults.get(status, f"the station answered {status}")}
        if reason:
            out["reason"] = reason
        if status == 400:
            out["refused"] = True
        if placing and reason and status in (409, 503):
            out["placement_refused"] = True
        return out

    @_remembers_rows
    async def search_library(self, q: str, offset: int = 0,
                             limit: int = 30) -> list[dict] | None:
        """Term search over the library. Admin-gated.

        Returns None when the READ ITSELF failed — a timeout, a 5xx, missing
        credentials — and a list (possibly empty) only when the station
        actually answered. The two used to collapse into one empty list, and
        the difference is a whole conversation: [] means "no such record",
        None means "I couldn't look". On 2026-08-19 two of these timed out
        mid-call and the DJ told the caller their artist wasn't in a library
        that holds over a hundred of their tracks — twice, to the same
        person, who said "bullshit" and was right.

        LIBRARY_TIMEOUT rather than the 4.5s default, same reasoning as the
        browse: the route reloads the station's library index when it has
        gone stale, which against 381k tracks is exactly the slow read that
        timeout exists for. Warm it answers in ~0.1s; the DJ talks over the
        cold case.

        offset/limit ride /dj/search's own paging (what the station's admin
        Search tab pages with). Mirrored after the station unfenced its wide
        sources (its #1339): without an offset, anything past the first page
        of a result set was unreachable from the call line at all.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return None
        try:
            r = await self._client.get(
                "/dj/search",
                params={"q": q, "offset": max(0, int(offset)),
                        "limit": max(1, int(limit))},
                auth=httpx.BasicAuth(user, password),
                timeout=LIBRARY_TIMEOUT,
            )
            r.raise_for_status()
            d = r.json()
            items = d if isinstance(d, list) else (d.get("results") or d.get("tracks") or [])
            return items if isinstance(items, list) else []
        except Exception as e:
            log.warning("library search failed: %s", describe(e))
            return None

    @_remembers_rows
    async def search_by_sound(self, description: str, limit: int = 12) -> list[dict]:
        """"Sounds like" search: a description, matched against how tracks
        actually sound. Admin-gated; empty list on failure.

        The station embeds the phrase through the analyzer's CLAP text tower
        and KNNs it against the stored per-track audio vectors — the same path
        its own picker's searchBySound takes. This is the one search here that
        is not a word match, and it is why the call line was previously unable
        to answer "something dreamy and cinematic" with anything but a blind
        request: /dj/search would have returned songs with "dreamy" in the
        title.

        503 is a real and expected answer, not a fault: the capability needs
        the heavy analyzer running AND tracks that have been audio-analysed
        (the station reports both under /library/coverage as
        soundSearchAvailable). It lands here as an empty list, which the tool
        turns into "this station can't do that" rather than "nothing matched"
        — telling a caller their vibe has no music in it, when really the
        feature is off, is the worse of the two lies.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return []
        try:
            r = await self._client.get(
                "/library/search-sound",
                params={"q": description, "limit": max(1, int(limit))},
                auth=httpx.BasicAuth(user, password),
                # The station warns this shares a single-threaded analyzer
                # with bulk passes, so it holds its own deadline rather than
                # the default read timeout.
                timeout=ACTION_TIMEOUT,
            )
            r.raise_for_status()
            d = r.json()
            items = d.get("results") if isinstance(d, dict) else d
            return items if isinstance(items, list) else []
        except Exception as e:
            log.warning("sound search failed: %s", describe(e))
            return []

    @_remembers_rows
    async def tracks_like(self, track_id: str) -> list[dict]:
        """The station's own "what mixes well after this" neighbours.

        /library/observatory/track/:id returns the track plus `mixNext` —
        library.tracksLikeThis(), scored. Admin-gated; empty list on failure,
        including the 404 for a track id the library does not hold.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password) or not track_id:
            return []
        try:
            r = await self._client.get(
                f"/library/observatory/track/{_seg(track_id)}",
                auth=httpx.BasicAuth(user, password),
                timeout=LIBRARY_TIMEOUT,
            )
            r.raise_for_status()
            d = r.json()
            items = d.get("mixNext") if isinstance(d, dict) else None
            return items if isinstance(items, list) else []
        except Exception as e:
            log.warning("neighbours for %s failed: %s", track_id, describe(e))
            return []

    @staticmethod
    def _route_missing(r: httpx.Response) -> bool:
        """A 404 from a route this station's software does not have, told
        apart from the route's own 404 ("this artist is not in the library").
        The controller's catch-all answers exactly {"error": "Not found"}
        (server.ts, the last app.use) — checked against the live 1.35 station
        on 2026-12-04, where an "any JSON error means the route exists" rule
        read every missing route as present. A page that is not JSON at all
        (a proxy in front) is a missing route too."""
        if r.status_code != 404:
            return False
        try:
            d = r.json()
        except Exception:                                     # noqa: BLE001
            return True
        if not isinstance(d, dict):
            return True
        said = str(d.get("error") or "").strip().lower()
        return said in ("", "not found")

    @_remembers_rows
    async def mixes_after(self, track_id: str, limit: int = 12) -> dict | None:
        """What MIXES out of a track — `GET /library/mixes?after=` (upstream
        #2468, after 1.35): measured tracks within 12% of its tempo (half and
        double time count) ranked by the station's own mixCompat, best first,
        each a Browse row plus `fit` (5..1), `deltaBpm`, `keySteps` and a
        `why` like "+2 BPM · 8A to 9A". Never-play and held rows are already
        left out by the station.

        The whole body ({target, analysed, missing, against, rows}); with
        `analysed: false` the track has no tempo or no key on file and `rows`
        is empty. {"unsupported": True} on a station without the route, None
        when the read failed. Admin-only.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password) or not track_id:
            return None
        try:
            r = await self._client.get(
                "/library/mixes",
                params={"after": track_id, "limit": max(1, min(200, int(limit)))},
                auth=httpx.BasicAuth(user, password),
                timeout=LIBRARY_TIMEOUT,
            )
            if self._route_missing(r):
                return {"unsupported": True}
            if r.status_code == 404:
                return {"analysed": False, "missing": ["library"], "rows": []}
            r.raise_for_status()
            d = _body(r)
            return d if isinstance(d, dict) else None
        except Exception as e:
            log.warning("mixes after %s failed: %s", track_id, describe(e))
            return None

    async def artist_page(self, name: str) -> dict | None:
        """An artist's whole shelf from the station's catalogue — `GET
        /library/artists?q=` to find them, then `/library/artists/:id` for
        their albums (upstream #2464, after 1.35). The search-and-group path
        it replaces sees one page of /dj/search, so a big catalogue came back
        as whichever albums that page happened to hold.

        {"artist": {id, name, albumCount, trackCount}, "albums": [{id, name,
        artist, year, trackCount}, …]} for a match; {} when the catalogue
        holds nobody by that name; {"unsupported": True} on a station without
        the routes; None when a read failed. Admin-only.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        name = " ".join(str(name or "").split())
        if not (user and password) or not name:
            return None
        auth = httpx.BasicAuth(user, password)
        try:
            r = await self._client.get(
                "/library/artists", params={"q": name, "limit": 10},
                auth=auth, timeout=LIBRARY_TIMEOUT)
            if self._route_missing(r):
                return {"unsupported": True}
            r.raise_for_status()
            rows = _body(r).get("rows")
            rows = [a for a in rows if isinstance(a, dict) and a.get("id")] \
                if isinstance(rows, list) else []
            if not rows:
                return {}
            want = _squash_name(name)
            pick = next((a for a in rows if _squash_name(a.get("name")) == want),
                        None)
            if pick is None:
                # No exact name: the biggest shelf among close names, which is
                # the one a caller saying "Bowie" means.
                close = [a for a in rows if want in _squash_name(a.get("name"))]
                if not close:
                    return {}
                pick = max(close, key=lambda a: int(a.get("trackCount") or 0))
            r = await self._client.get(
                f"/library/artists/{_seg(str(pick['id']))}",
                params={"limit": 1}, auth=auth, timeout=LIBRARY_TIMEOUT)
            if r.status_code == 404:
                return {}
            r.raise_for_status()
            d = _body(r)
            albums = d.get("albums")
            return {"artist": d.get("artist") or pick,
                    "albums": [a for a in albums if isinstance(a, dict)]
                    if isinstance(albums, list) else []}
        except Exception as e:
            log.warning("artist page for %r failed: %s", name, describe(e))
            return None

    async def find_albums(self, name: str) -> dict | None:
        """Albums by NAME from the station's catalogue — `GET
        /library/albums?q=` (upstream #2464): {total, rows: [{id, name,
        artist, artistId, year, trackCount}]}. {"unsupported": True} on a
        station without the route, None when the read failed. Admin-only."""
        from station_config import admin_credentials

        user, password = admin_credentials()
        name = " ".join(str(name or "").split())
        if not (user and password) or not name:
            return None
        try:
            r = await self._client.get(
                "/library/albums", params={"q": name, "limit": 20},
                auth=httpx.BasicAuth(user, password), timeout=LIBRARY_TIMEOUT)
            if self._route_missing(r):
                return {"unsupported": True}
            r.raise_for_status()
            d = _body(r)
            return d if isinstance(d, dict) else None
        except Exception as e:
            log.warning("album lookup for %r failed: %s", name, describe(e))
            return None

    @_remembers_rows
    async def album_tracks(self, album_id: str) -> list | None:
        """One album's tracks in the order its block airs in — `GET
        /library/albums/:id` (#2464). Browse rows with `blockedBy`, plus disc
        and track numbers. None when unreadable (an old station included:
        the caller only asks for an id the albums read handed it)."""
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password) or not album_id:
            return None
        try:
            r = await self._client.get(
                f"/library/albums/{_seg(album_id)}",
                auth=httpx.BasicAuth(user, password), timeout=LIBRARY_TIMEOUT)
            r.raise_for_status()
            tracks = _body(r).get("tracks")
            return [t for t in tracks if isinstance(t, dict) and t.get("id")] \
                if isinstance(tracks, list) else None
        except Exception as e:
            log.warning("album %s read failed: %s", album_id, describe(e))
            return None

    @_remembers_rows
    async def similar_tracks(self, track_id: str = "", query: str = "",
                             limit: int = 12) -> dict:
        """The station's CLAP audio neighbours — GET /similar-tracks (#1578).

        Seeded by track id, or by free text when the caller only has a title.
        Needs no admin credentials — it is gated by the STATION password, so
        it works on a public station where the observatory read does not — and
        it answers 200 with a `reason` rather than a 404 when it has nothing,
        which is the difference between "not analysed yet" and "nothing like
        it". Returns the whole body: {seed, results, reason}.
        """
        if not (track_id or query):
            return {}
        params: dict = {"limit": max(1, min(50, int(limit)))}
        if track_id:
            params["id"] = track_id
        else:
            params["q"] = query
        try:
            r = await self._client.get("/similar-tracks", params=params,
                                       timeout=LIBRARY_TIMEOUT)
            r.raise_for_status()
            d = r.json()
            if not isinstance(d, dict):
                return {}
            if isinstance(d.get("results"), list):
                d["results"] = await self.mark_blocked(d["results"])
            return d
        except Exception as e:
            log.warning("similar-tracks (%s) failed: %s",
                        track_id or query, describe(e))
            return {}

    @_remembers_rows
    async def browse_library(self, moods: str = "", energy: str = "",
                             genre: str = "", year_from=None, year_to=None,
                             vocal: str = "", limit: int = 12) -> dict:
        """Filtered browse over the tagged library — the station's own
        Library tab, as a tool. Admin-gated; empty dict on failure.

        Returns the rows AND the station's `moodVocab`, deliberately: the mood
        list is a fixed seventeen-word vocabulary, and a caller-supplied word
        outside it silently matches nothing (asking for "melancholy" returns
        0 of 381,023 tracks — the station's word is "reflective"). The tool
        hands the vocabulary back so the DJ can re-ask in the station's own
        words instead of reporting an empty library.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {}
        params: dict = {"limit": max(1, int(limit))}
        for key, value in (("moods", moods), ("energy", energy),
                           ("genre", genre), ("vocal", vocal)):
            if value:
                params[key] = value
        for key, value in (("yearFrom", year_from), ("yearTo", year_to)):
            if value:
                params[key] = value
        try:
            r = await self._client.get(
                "/library/browse", params=params,
                auth=httpx.BasicAuth(user, password),
                timeout=LIBRARY_TIMEOUT,
            )
            r.raise_for_status()
            d = r.json()
            return d if isinstance(d, dict) else {}
        except Exception as e:
            log.warning("library browse failed: %s", describe(e))
            return {}

    # The station's queue-edit refusals (schemas/queue-edit.ts QueueEditRefusal, the words in
    # routes/dj.ts QUEUE_EDIT_MESSAGES), turned toward the caller. `committed` is the edit-route
    # name for what the bare cancel calls `already-playing`, and is folded into it below so the
    # tools keep one answer for "too late".
    QUEUE_EDIT_REFUSALS = {
        "queue-changed": "the queue moved while I was changing it",
        "not-queued": "that track isn't in the queue any more",
        "committed": "that one's already on the way to air",
        "break-armed": "a talk break is lined up in front of it, so it can't move",
        "ai-pick": "the station keeps its own picks in their places in Auto",
        "out-of-range": "there's no place there to move it to",
        "mixer-busy": "the mixer was busy with the queue just then",
    }

    def _queue_edit_refusal(self, r: httpx.Response) -> dict:
        """A queue edit's 4xx/503 as {ok: False, reason, error, queueRev, upcoming}: the
        station answers every refusal with the order as it is now, which is what a retry
        after `queue-changed` needs."""
        body = _body(r)
        reason = str(body.get("reason") or "")
        if reason == "committed":
            reason = "already-playing"
        out = {"ok": False, "reason": reason or "refused",
               "error": (self.QUEUE_EDIT_REFUSALS.get(str(body.get("reason") or ""))
                         or str(body.get("error") or "the station refused that"))}
        for key in ("queueRev", "upcoming"):
            if key in body:
                out[key] = body[key]
        return out

    async def move_queued(self, qid: str, to, expect_rev: str) -> dict:
        """Move one waiting row: `to` is 'next', 'up', 'down' or an index. Admin-only.

        POST /dj/queue/move (SUB/WAVE 1.36, subwave-pro#26 S2, the play-next press). Every edit
        names the revision it was read at, so a queue that moved between our /state read and
        this press is refused with `queue-changed` and the order now, never applied to the
        wrong row. 200 carries `moved` (False when the row was already there) and
        `landedAfterCommitted` (Play next put it second, behind the one track already on its
        way to air). A station before 1.36 has no route: `reason: unsupported`.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {"ok": False, "error": "no station admin credentials"}
        if not (qid and expect_rev):
            return {"ok": False, "reason": "unsupported",
                    "error": "this station's software can't reorder its queue"}
        try:
            r = await self._client.post(
                "/dj/queue/move",
                json={"qid": qid, "to": to, "expectRev": expect_rev},
                auth=httpx.BasicAuth(user, password),
                timeout=ACTION_TIMEOUT,
            )
            if self._route_missing(r):
                return {"ok": False, "reason": "unsupported",
                        "error": "this station's software can't reorder its queue"}
            if r.status_code in (400, 403, 409, 503):
                return self._queue_edit_refusal(r)
            r.raise_for_status()
            return {"ok": True, **_body(r)}
        except Exception as e:
            # Not confirmed is not moved: the cancel's rule, for the same reason (a caller told
            # their song is next and then hearing three others).
            log.warning("queue move of %s failed: %s", qid, describe(e))
            return {"ok": False, "error": str(e)[:120]}

    async def cancel_queued_track(self, track_id: str, qid: str = "") -> dict:
        """Pull a not-yet-aired track back out of the queue. Admin-only.

        The station removes it from Liquidsoap's dj_queue over telnet FIRST
        and only splices its own entry once that confirms, so a failure here
        never half-cancels.

        Both refusals come back as **409**, told apart only by `reason` in the
        body — `already-playing` (the track has left dj_queue: on air, or being
        prepared as the next source, and skip is the only tool for it) and
        `not-queued`. Verified against the live station rather than assumed:
        this was first written to read a 404 for the second case, which the
        station never sends, so a cancel of something that was not there would
        have been reported to the caller as "too late" — plausible, and wrong.
        Both are normal answers, not errors, so both come back named.

        `qid` (a /state row's own id, SUB/WAVE 1.36) names the ROW: a track id is not unique
        once a block or two callers put the same record in, and the bare remove takes the
        first copy, which may be someone else's. With it the station answers in the
        queue-edit vocabulary (`committed` is read as `already-playing`). An older station
        ignores the query and does the bare remove.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {"ok": False, "error": "no station admin credentials"}
        if not track_id:
            return {"ok": False, "error": "no track id to cancel"}
        try:
            r = await self._client.delete(
                f"/dj/queue/{_seg(track_id)}",
                params={"qid": qid} if qid else None,
                auth=httpx.BasicAuth(user, password),
                timeout=ACTION_TIMEOUT,
            )
            if qid and r.status_code in (409, 503) and (_body(r) or {}).get("reason") != "already-playing":
                return self._queue_edit_refusal(r)
            if r.status_code == 409:
                reason = str((_body(r) or {}).get("reason") or "not-queued")
                return {"ok": False, "reason": reason,
                        "error": "that one's already on the way to air"
                                 if reason == "already-playing"
                                 else "that track isn't in the queue"}
            r.raise_for_status()
            return {"ok": True, **_body(r)}
        except Exception as e:
            # No _sent_but_unconfirmed optimism here, unlike the other writes:
            # reporting an unconfirmed cancel as done is how a caller gets told
            # a track is gone and then hears it play.
            log.warning("cancel of %s failed: %s", track_id, describe(e))
            return {"ok": False, "error": str(e)[:120]}

    async def current_lyrics(self) -> dict:
        """The station's public read for the airing track's lyrics.

        Feature-detected on purpose: /lyrics/current ships with the station's
        current-track lyrics work (its #1316), and a station without it
        answers 404. `lines` is [] for instrumentals and unindexed tracks;
        `songId` is null when the on-air item is not a library track. No auth:
        the same read every listener player gets.

        **A failed read and an empty answer are different facts, and this used
        to return the same `{}` for both.** The tool above turned that `{}`
        into "an instrumental, or the station has none indexed", so a station
        with no lyrics feature at all — this operator's, measured 2026-08-20,
        404 on /lyrics/current and on every other spelling of it — had every
        one of its tracks described to callers as an instrumental. One chat
        that afternoon did it eleven times, defended it when the caller said
        the song plainly had words, and the caller was right: it was "GALA" by
        XG. The DJ was not inventing. It was relaying a receipt that said
        something the station had never claimed.

        So the failure branch is now MARKED. `unavailable` means we do not
        know anything about this track's lyrics; an absent `unavailable` with
        empty `lines` means the station answered and holds none.

        **`pending: true` is a third fact** (SUB/WAVE 1.28, #2082): the station
        has no lyrics on file yet and a lookup (LRCLIB) is running, "ask again
        shortly". It arrives with empty `lines`, so until 0.99.56 it read as
        the no-lyrics answer above — the one case where "none indexed" was
        said about a track the station was about to have the words for. The
        read now waits and asks again a couple of times (LYRICS_PENDING_WAITS,
        ~2s all told — a caller is on the line); an answer still pending after
        that is returned WITH the flag, for the tool to name as a lookup in
        progress rather than an empty index.
        """
        try:
            d = await self._lyrics_read()
            for wait in LYRICS_PENDING_WAITS:
                if not d.get("pending"):
                    break
                await asyncio.sleep(wait)
                d = await self._lyrics_read()
            return d
        except Exception as e:
            log.info("lyrics unavailable (%s)", describe(e))
            return {"unavailable": describe(e)}

    async def now_playing_peaks(self, song_id: str, bars: int = 256) -> dict:
        """The waveform bars of a track a listener can be hearing — GET /now-playing/peaks
        (SUB/WAVE 1.37, #2585/#2587). Public, like the lyrics read: `peaks` (0..1, loudness,
        across the whole file), `durationMs`, and `cueInMs`/`cueOutMs`, the part of the file
        this play airs. `peaks: null` with a `reason` when the station has not measured the
        track yet; a 409 when the id is no longer on air. {"unsupported": True} for a station
        without the route; {} for anything else."""
        try:
            r = await self._client.get("/now-playing/peaks",
                                       params={"n": int(bars), "songId": song_id})
        except Exception as e:                                     # noqa: BLE001
            log.info("now-playing peaks unavailable: %s", describe(e))
            return {}
        if self._route_missing(r):
            return {"unsupported": True}
        if r.status_code != 200:
            return {}
        return _body(r)

    async def _lyrics_read(self) -> dict:
        r = await self._client.get("/lyrics/current")
        r.raise_for_status()
        d = r.json()
        return d if isinstance(d, dict) else {}

    @staticmethod
    def _guest_credit_words(body: dict, hit: dict) -> str:
        """The refusal reworded when the block landed on a GUEST credit.

        #1608 made an artist block reach the tracks that artist only appears
        on, so the station can refuse "Under Pressure" naming Queen when the
        caller asked for Bowie. Relayed flat that reads as the station not
        knowing its own record; named as what it is, it is simply true.

        Empty unless there is evidence: the block is on an artist, it names
        somebody, and the row's own lead credit is somebody else. No track on
        the body means no comparison and no rewording.
        """
        if str(hit.get("type") or "").lower() != "artist":
            return ""
        blocked = str(hit.get("name") or "").strip()
        track = body.get("track") if isinstance(body, dict) else None
        lead = str((track or {}).get("artist") or "") if isinstance(track, dict) else ""
        if not (blocked and lead) or blocked.casefold() in lead.casefold():
            return ""
        return (f"that one features {blocked}, who is on this station's "
                "never-play list")

    @staticmethod
    def _retry_after(resp) -> float:
        """How long the station asked us to wait, in seconds, or 0.

        Every 429 from POST /request carries `retryAfter` in the body AND a
        Retry-After header (routes/request.ts:809-846); the per-caller
        cooldown defaults to 60s, and the wrapper was holding a flat 20
        regardless — so a caller heard "give it a moment", tried again, and
        collected the same refusal twice (upstream pass, 2026-09-07).
        """
        try:
            body = resp.json()
        except Exception:                                      # noqa: BLE001
            body = {}
        for src in (body.get("retryAfter") if isinstance(body, dict) else None,
                    resp.headers.get("Retry-After")):
            try:
                n = float(src)
            except (TypeError, ValueError):
                continue
            if 0 < n <= 3600:
                return n
        return 0.0

    @staticmethod
    def _block_404_is_unsupported(response, words: str) -> bool:
        """Whether a 404 from /dj/queue-block is about the STATION or the ASK.

        It used to be read as always the station's: no route here, fall back
        to the per-track loop. SUB/WAVE 1.14 answers a JSON-bodied 404 for
        'artist not found' and 'nothing by "X" in the library' too, so a
        misspelt name came back as "this station cannot do one-press runs at
        all" — a claim about the whole station, from a typo.

        Unsupported is a 404 with no JSON error body (a station older than
        1.14, which has no route), the framework's own words, or a message
        about the SEED — that last so the album loop fallback still runs for a
        track the library no longer holds. Everything else is a refusal the
        caller should hear in the station's own words.
        """
        body = _body(response)
        if not (body.get("error") or body.get("message")):
            return True
        low = (words or "").lower()
        if low == "not found" or low.startswith("cannot post"):
            return True
        return "track not found" in low or "album not resolvable" in low

    @staticmethod
    def _refusal_words(response) -> str:
        """The station's own words for a refusal, rule and all.

        A 4xx used to come back as str(HTTPStatusError) — "Client error '409
        Conflict' for url …" — which threw the body away. Since SUB/WAVE
        1.8's blocklist rules (#1332) that body NAMES what refused ("never
        play · rule", the field and values), and the DJ can only stay in
        character about a refusal it was told the reason for: "house rules
        say no death metal" beats fumbling (parked 2026-08-10, done 0.10.91).
        """
        try:
            d = response.json()
        except Exception:                                     # noqa: BLE001
            return (getattr(response, "text", "") or "").strip()[:240]
        if not isinstance(d, dict):
            return ""
        msg = str(d.get("message") or d.get("error") or d.get("detail")
                  or d.get("reason") or "").strip()
        hit = d.get("blockedBy") or d.get("blocked_by") or {}
        if isinstance(hit, dict) and hit:
            bits = []
            if hit.get("field"):
                vals = hit.get("values")
                if isinstance(vals, list) and vals:
                    bits.append(f"{hit['field']}: "
                                + ", ".join(str(v) for v in vals[:4]))
                elif hit.get("value"):
                    bits.append(f"{hit['field']}: {hit['value']}")
                else:
                    bits.append(str(hit["field"]))
            elif hit.get("label"):
                bits.append(str(hit["label"]))
            kind = "rule" if str(hit.get("kind")) == "rule" else "never-play list"
            guest = StationClient._guest_credit_words(d, hit)
            if guest:
                return guest
            rule = "; ".join(bits)
            named = (f"blocked by the station's {kind}"
                     + (f" ({rule})" if rule else ""))
            msg = f"{msg} — {named}" if msg else named
        return msg[:240]

    # Row fields that are display or call-side bookkeeping, not the track:
    # never forwarded as if the library had said them.
    _NOT_TRACK_FIELDS = ("blockedBy", "liked", "likeCount", "score", "why",
                         "fit", "reason")

    def full_row(self, track: dict) -> dict:
        """The station's own row for this id, with the caller's fields on top
        only where the row has none. What the model passed is a trimmed copy
        of a row it was shown: "Dreams by Fleetwood Mac" in the title slot and
        no artist is the usual shape, and the station would air exactly that.
        The row's title wins too — the model's is a paraphrase."""
        row = (self.__dict__.get("_rows") or {}).get(str(track.get("id") or ""))
        if not isinstance(row, dict):
            return track
        out = {k: v for k, v in row.items()
               if k not in self._NOT_TRACK_FIELDS and v not in (None, "")}
        for k, v in track.items():
            if v not in (None, "") and out.get(k) in (None, ""):
                out[k] = v
        return out

    async def queue_track(self, track: dict) -> dict:
        """Push an exact track from a search result onto the queue.

        Different from submit_request in ways that matter on a call: it takes
        the id the search returned, so the station plays THAT track rather than
        resolving the words again and possibly landing on something else — and
        it isn't subject to the request endpoint's 1-per-20s gate. No DJ intro
        is generated; the caller's DJ is already talking about it.

        Admin-only.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {"ok": False, "error": "no station admin credentials"}
        if not (track.get("id") and track.get("title")):
            return {"ok": False, "error": "need the track id and title from a search"}
        track = self.full_row(track)
        try:
            r = await self._client.post(
                "/dj/queue-track",
                json={k: v for k, v in track.items() if v not in (None, "")},
                auth=httpx.BasicAuth(user, password),
                timeout=ACTION_TIMEOUT,
            )
            r.raise_for_status()
            return {"ok": True, **_body(r)}
        except httpx.HTTPStatusError as e:
            # 409 = the blocklist (or a duplicate); the body names the rule.
            said = self._refusal_words(e.response)
            log.warning("queue-track refused (%s): %s",
                        e.response.status_code, said or describe(e))
            return {"ok": False, "error": said or str(e)[:140]}
        except Exception as e:
            if _sent_but_unconfirmed(e):
                log.warning("queue-track slow to confirm (%s) — treating as queued", e)
                return {"ok": True, "unconfirmed": True}
            log.warning("queue-track failed: %s", describe(e))
            return {"ok": False, "error": str(e)[:140]}

    async def queue_block(self, kind: str, track_id: str = "",
                          block_id: str = "", artist: str = "",
                          limit: int | None = None, order: str = "") -> dict:
        """Queue a whole album, or a run by one artist, as ONE station action
        — POST /dj/queue-block (SUB/WAVE 1.14, its #1632).

        What it does that a loop of queue_track cannot: the record's own
        disc/track order, the never-play list applied by the station with
        every refusal NAMED in `skipped`, a 30-track cap that is reported
        (`truncated`) rather than silent, and `runsPastShowChange` when the
        block outlasts the show on air. An album is seeded from ANY of its
        track ids — the station resolves the record — so no album id is
        needed, which matters because /dj/search never returns one.

        404 is `unsupported` only when the station has no route to speak of,
        or when the SEED is what went missing — both fall back to the
        per-track loop, which is the pre-1.14 behaviour byte for byte. A 1.14
        404 that names what it could not find is a refusal instead; see
        _block_404_is_unsupported.
        409 is the block wholly refused — every track on the never-play
        list — in the station's own words. Admin-only.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {"ok": False, "error": "no station admin credentials"}
        if not (track_id or block_id or artist):
            return {"ok": False, "error": "nothing to seed the block from"}
        body: dict = {"kind": "artist" if kind == "artist" else "album"}
        if track_id:
            body["trackId"] = str(track_id)
        if block_id:
            body["id"] = str(block_id)
        if artist:
            body["artist"] = str(artist)
        # `limit` and `shuffle` are REFUSED on an album rather than ignored
        # (schemas/dj.ts), so neither is sent unless it can mean something.
        if body["kind"] == "artist":
            if limit:
                body["limit"] = max(1, min(30, int(limit)))
            if order in ("natural", "shuffle"):
                body["order"] = order
        try:
            r = await self._client.post(
                "/dj/queue-block", json=body,
                auth=httpx.BasicAuth(user, password),
                timeout=ACTION_TIMEOUT,
            )
            if r.status_code == 404:
                words = self._refusal_words(r)
                if self._block_404_is_unsupported(r, words):
                    return {"ok": False, "unsupported": True,
                            "error": words or "this station cannot queue a block"}
                # No flag: the caller must not fall back to the album loop and
                # must not tell anyone the station lacks the feature. This 404
                # answered the ASK — relay it like any other refusal.
                return {"ok": False, "error": words}
            if r.status_code == 409:
                return {"ok": False,
                        "error": self._refusal_words(r)
                        or "the station refused the block",
                        "skipped": _body(r).get("skipped") or []}
            r.raise_for_status()
            return {"ok": True, **_body(r)}
        except Exception as e:
            if _sent_but_unconfirmed(e):
                log.warning("queue-block slow to confirm (%s) — treating as queued", e)
                return {"ok": True, "unconfirmed": True}
            log.warning("queue-block failed: %s", describe(e))
            return {"ok": False, "error": str(e)[:140]}

    async def cancel_queued_block(self, block_id: str) -> dict:
        """Take the unaired remainder of a queued block back out as one
        action — DELETE /dj/queue/block/:id (SUB/WAVE 1.14, #1632).

        Partial success is the NORMAL answer, not an error: a track the
        mixer has already taken cannot be pulled and plays out, so the
        station answers 200 with `removed` and `kept`. 404 means nothing of
        the block is still waiting — aired, or cleared already — and comes
        back as `reason: "nothing-left"` so the caller can say that rather
        than "that didn't work". Admin-only.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {"ok": False, "error": "no station admin credentials"}
        if not block_id:
            return {"ok": False, "error": "no block to cancel"}
        try:
            r = await self._client.delete(
                f"/dj/queue/block/{_seg(block_id)}",
                auth=httpx.BasicAuth(user, password),
                timeout=ACTION_TIMEOUT,
            )
            if r.status_code == 404:
                return {"ok": False, "reason": "nothing-left",
                        "error": "none of that block is still waiting"}
            r.raise_for_status()
            d = _body(r)
            return {"ok": True, "removed": int(d.get("removed") or 0),
                    "kept": int(d.get("kept") or 0),
                    "label": str(d.get("label") or "")}
        except Exception as e:
            # Like the single cancel: no unconfirmed optimism, because a
            # block reported gone and then heard playing is the worse error.
            log.warning("block cancel of %s failed: %s", block_id, describe(e))
            return {"ok": False, "error": str(e)[:140]}

    async def submit_request(self, text: str, name: str = "") -> dict:
        """Public request endpoint — the same path the station's own request
        slip uses.

        Retries once on a 5xx. Observed on a real call: the caller asked for a
        song eight seconds after pickup and the station answered 503 — it
        pauses requests while nobody is listening, and the caller's own tune-in
        had not shown up in its listener count yet. Their request was lost to a
        few seconds of timing, and the DJ told them so. A single retry after a
        short wait costs nothing and covers the window.
        """
        payload: dict = {"text": text}
        if name:
            payload["name"] = name

        last: Exception | None = None
        for attempt in (0, 1):
            if attempt:
                await asyncio.sleep(4.0)
            try:
                r = await self._client.post(
                    "/request", json=payload, timeout=REQUEST_TIMEOUT
                )
                r.raise_for_status()
                return _body(r)
            except httpx.HTTPStatusError as e:
                last = e
                if e.response.status_code < 500:
                    # A real refusal — retrying would just repeat it. The
                    # body names WHY (a never-play rule, requests closed,
                    # the rate gate) and the DJ can only stay in character
                    # about a reason it was told.
                    said = self._refusal_words(e.response)
                    if said:
                        log.warning("request refused (%s): %s",
                                    e.response.status_code, said)
                        out = {"error": said}
                        wait = self._retry_after(e.response)
                        if wait:
                            out["retryAfter"] = wait
                        return out
                    break
                log.info("station 5xx on request (%s) — retrying once",
                         e.response.status_code)
            except Exception as e:
                last = e
                if _sent_but_unconfirmed(e):
                    log.warning("request slow to confirm (%s) — treating as submitted", e)
                    return {"unconfirmed": True}
                break

        # A 503 that is STILL a 503 after the retry is the station saying no
        # in words, not falling over: "Requests are temporarily closed.", the
        # autopilot pause, and (#2481) "Requests are closed during <show>".
        # The DJ used to be handed "Server error '503 Service Unavailable'
        # for url …" in place of that sentence (upstream pass 2026-12-03).
        # Only a 503: a 500's body is a stack's message, not a sentence for
        # a caller.
        if (isinstance(last, httpx.HTTPStatusError)
                and last.response.status_code == 503):
            said = self._refusal_words(last.response)
            if said and not said.lstrip().startswith("<"):
                log.warning("request refused (%s): %s",
                            last.response.status_code, said)
                out = {"error": said}
                wait = self._retry_after(last.response)
                if wait:
                    out["retryAfter"] = wait
                return out
        log.warning("request submit failed: %s", last)
        return {"error": str(last)[:140]}

    async def request_status(self, request_id: str) -> dict:
        # Quoted via _seg: the id comes back from the station through a tool
        # result the model relayed, never ours to trust as a path.
        try:
            r = await self._client.get(f"/request/{_seg(request_id)}")
            r.raise_for_status()
            return r.json()
        except Exception:
            return {}

    async def list_skills(self) -> list[dict]:
        """The station's segment catalogue — kind, label and cooldown.

        Read up front rather than left to a mid-call tool round-trip: a DJ
        knows its own show. Without this the agent either guesses at segment
        names or spends a turn asking the station what it can do, and a caller
        hears the pause.

        Admin-gated; empty list when unavailable, which simply means the
        prompt doesn't mention segments.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return []
        try:
            r = await self._client.get("/dj/skills", auth=httpx.BasicAuth(user, password))
            r.raise_for_status()
            d = _body(r)
            items = d.get("skills") or d.get("result") or []
            return items if isinstance(items, list) else []
        except Exception as e:
            log.info("skill catalogue unavailable: %s", describe(e))
            return []

    async def recent_tracks(self, limit: int = 12) -> list[dict]:
        """The library's newest arrivals — /dj/recent, flattened by the
        station into the same queue-ready shape /dj/search returns.

        Admin-gated like the search it feeds; empty list when unavailable,
        which the tool reports honestly rather than inventing arrivals.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return []
        try:
            r = await self._client.get(
                "/dj/recent",
                params={"limit": max(1, int(limit))},
                auth=httpx.BasicAuth(user, password),
            )
            r.raise_for_status()
            d = _body(r)
            items = d.get("results") or d.get("result") or []
            return items if isinstance(items, list) else []
        except Exception as e:
            log.info("recent tracks unavailable: %s", describe(e))
            return []

    async def playlists(self) -> list[dict] | None:
        """The station's own playlists — /dj/playlists, the read its Connect
        catalogue advertises — id, name and songCount each. Admin-gated.

        None when the read FAILED and [] when the station has none: a slow
        shelf is not an empty one, and the tool says which (the same
        distinction _rows_for_query keeps for the album tools).
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return None
        try:
            r = await self._client.get(
                "/dj/playlists", auth=httpx.BasicAuth(user, password))
            r.raise_for_status()
            items = _body(r).get("results") or []
            return [p for p in items if isinstance(p, dict) and p.get("id")]
        except Exception as e:
            log.info("playlists unavailable: %s", describe(e))
            return None

    async def playlist_tracks(self, playlist_id: str) -> list[dict] | None:
        """One playlist's entries in the order the operator keeps them —
        /playlists/:id — as the queue-ready rows /dj/search returns and the
        per-track push takes (id/title/artist/album/year/duration). Admin-
        gated; None when the read failed, [] for an empty playlist.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return None
        try:
            r = await self._client.get(
                f"/playlists/{_seg(playlist_id)}",
                auth=httpx.BasicAuth(user, password))
            r.raise_for_status()
            rows = []
            for e in _body(r).get("entries") or []:
                if not isinstance(e, dict) or not e.get("id"):
                    continue
                rows.append({"id": e.get("id"), "title": e.get("title"),
                             "artist": e.get("artist"), "album": e.get("album"),
                             "year": e.get("year"),
                             "duration": e.get("durationSec")})
        except Exception as e:
            log.info("playlist %s unavailable: %s", playlist_id, describe(e))
            return None
        return await self.mark_blocked(rows)

    async def run_skill(self, name: str) -> dict:
        """Fire one of the station's own segments. Admin-only."""
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {"ok": False, "error": "no station admin credentials"}
        try:
            r = await self._client.post(
                "/dj/skill",
                json={"name": name},
                auth=httpx.BasicAuth(user, password),
                timeout=ACTION_TIMEOUT,
            )
            r.raise_for_status()
            # `ok` first so a station payload carrying its own verdict wins.
            return {"ok": True, **_body(r)}
        except Exception as e:
            if _sent_but_unconfirmed(e):
                log.warning("skill %s slow to confirm (%s) — treating as running", name, e)
                return {"ok": True, "unconfirmed": True}
            log.warning("skill %s failed: %s", name, describe(e))
            return {"ok": False, "error": str(e)[:120]}

    # SUB/WAVE's own words for a targeted skip it would not do (#2023,
    # broadcast/skip-policy.ts SKIP_REFUSAL_MESSAGES), relayed as given.
    SKIP_REFUSALS = {
        "track-changed": "that track is no longer on air — nothing skipped",
        "jingle-on-air": "a jingle is on air, about to air or just ended — nothing skipped",
        "bed-on-air": "a bed is on air after that track — nothing skipped",
        "break-on-air": "a pause-and-talk break is on air after that track — nothing skipped",
    }

    async def skip_track(self, expect_id: str | None = None) -> dict:
        """Force-end whatever is playing. Admin-only, and station-wide.

        The station's own API calls this an operator override and notes there
        is deliberately no listener-facing skip. Exposing it to a caller is
        therefore a decision the operator makes about their own station, which
        is why the setting is off by default and capped per call.

        `expect_id` is the on-air track's `subsonic_id` (SUB/WAVE 1.2x, #2023):
        with it the skip lands only if THAT track is still the one on air, and
        the station answers 409 with a `reason` — track-changed, jingle-on-air,
        bed-on-air, break-on-air — and skips nothing. A caller's "skip this"
        names the song they are hearing; by the time the model acts, the song
        may have ended on its own, and a bare skip then cut the NEXT one, or
        the ident, with the DJ reporting a clean skip. The 409 comes back as
        `ok: False` with the station's own reason and words.

        FADE FIRST (SUB/WAVE 1.36, S7 `POST /dj/fade`): the station's own console ends a track
        with a fade over its fade length, and a caller's skip used the hard cut, which every
        listener hears as a dropout. The fade takes the same `expectId` and refuses with the
        same skip reasons; `ending` (the song ends on its own sooner) and `already-fading` are
        the station already doing what was asked, so they come back `ok` with `ending`. A
        station without the route, a mixer built before it (503 `mixer-too-old`), a stem blend
        that would bring the track back after the fade, or nothing the station knows on air,
        all fall back to the hard skip below.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {"ok": False, "error": "no station admin credentials"}
        faded = await self._fade_out(user, password, expect_id)
        if faded is not None:
            return faded
        try:
            r = await self._client.post(
                "/dj/skip",
                json={"expectId": expect_id} if expect_id else None,
                auth=httpx.BasicAuth(user, password),
                timeout=ACTION_TIMEOUT,
            )
            if r.status_code == 409 and expect_id:
                body = _body(r)
                reason = str(body.get("reason") or "track-changed")
                return {"ok": False, "reason": reason,
                        "error": str(body.get("error")
                                     or self.SKIP_REFUSALS.get(reason)
                                     or "the station would not skip that")}
            r.raise_for_status()
            return {"ok": True, **_body(r)}
        except Exception as e:
            if _sent_but_unconfirmed(e):
                log.warning("skip slow to confirm (%s) — treating as done", e)
                return {"ok": True, "unconfirmed": True}
            log.warning("skip failed: %s", describe(e))
            return {"ok": False, "error": str(e)[:120]}

    # Fade refusals that mean "do the hard skip instead" rather than "nothing should happen".
    _FADE_FALLS_BACK = frozenset(("mixer-too-old", "blend-queued", "nothing-on-air"))

    async def _fade_out(self, user: str, password: str, expect_id: str | None) -> dict | None:
        """skip_track's first try. A dict is the answer; None means take the hard skip."""
        try:
            r = await self._client.post(
                "/dj/fade",
                json={"expectId": expect_id} if expect_id else {},
                auth=httpx.BasicAuth(user, password),
                timeout=ACTION_TIMEOUT,
            )
        except Exception as e:                                     # noqa: BLE001
            # The fade may have been taken and only its answer lost: a hard skip on top of it
            # would cut the NEXT track. Same optimism as the skip's own slow confirm.
            if _sent_but_unconfirmed(e):
                return {"ok": True, "unconfirmed": True, "faded": True}
            return None
        if self._route_missing(r):
            return None
        body = _body(r)
        reason = str(body.get("reason") or "")
        if r.status_code == 200:
            return {"ok": True, "faded": True, **body}
        if reason in ("ending", "already-fading"):
            return {"ok": True, "faded": True, "ending": True}
        if r.status_code in (409, 503) and reason and reason not in self._FADE_FALLS_BACK:
            return {"ok": False, "reason": reason,
                    "error": str(body.get("error") or self.SKIP_REFUSALS.get(reason)
                                 or "the station would not skip that")}
        return None

    async def dj_segment(self, kind: str) -> dict:
        """Fire one of the station's scripted beats — station id, the hour, a
        link, banter. Admin-only.

        Distinct from `run_skill`: these are programme furniture rather than
        content segments, and the station documents that an explicit press
        bypasses its own frequency and budget gates. So the only thing pacing
        them on a call is our per-call action cap.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {"ok": False, "error": "no station admin credentials"}
        try:
            r = await self._client.post(
                "/dj/segment",
                json={"type": kind},
                auth=httpx.BasicAuth(user, password),
                timeout=ACTION_TIMEOUT,
            )
            r.raise_for_status()
            return {"ok": True, **_body(r)}
        except Exception as e:
            if _sent_but_unconfirmed(e):
                log.warning("segment %s slow to confirm (%s) — treating as running", kind, e)
                return {"ok": True, "unconfirmed": True}
            log.warning("segment %s failed: %s", kind, describe(e))
            return {"ok": False, "error": str(e)[:120]}

    # The station's own bounds on a takeover window (OVERRIDE_MIN/MAX_MINUTES
    # in its settings). Mirrored rather than discovered because the endpoint
    # rejects an out-of-range window with a 400 — which reaches the caller as
    # "that didn't work" for a number we could have corrected ourselves.
    TAKEOVER_MIN_MINUTES = 15
    TAKEOVER_MAX_MINUTES = 720

    async def next_schedule_change(self) -> dict:
        """When the grid would next have moved on — GET /schedule/next-change.

        #1610. Absent before that lands, and 404 is not a fault here: it means
        this station cannot preview the window yet, so the DJ promises no end
        time rather than an invented one.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {}
        try:
            r = await self._client.get(
                "/schedule/next-change", auth=httpx.BasicAuth(user, password),
                timeout=ACTION_TIMEOUT,
            )
            if r.status_code == 404:
                return {}
            r.raise_for_status()
            d = r.json()
            return d if isinstance(d, dict) else {}
        except Exception as e:
            log.info("next schedule change unavailable: %s", describe(e))
            return {}

    async def pin_show(self, show_id: str | None, minutes: int,
                       until: str = "fixed") -> dict:
        """Pin a show over the weekly grid for a bounded window. Admin-only.

        The station calls this a takeover: it outranks the schedule until it
        lapses, then normal programming picks up where it would have been.
        Posting again while one is live REPLACES it, which is how "give it
        another hour" works — there is no separate extend endpoint.

        `show_id` of None is DEFAULT PROGRAMMING pinned over the grid — the
        station's own mix, held against the schedule (#1543,
        schemas/schedule.ts:229). It is a real takeover with no show to name,
        and `override_payload` already reads it back as one; passing it
        through as `null` is what lets the two ends agree. Not a string:
        `""` is not a show id and the route's schema refuses it.

        The switch is not instant. The station returns as soon as the pin is
        stored and airs the handover in the background, landing at the next
        track boundary like any show change. Anything that tells a caller
        otherwise is promising something they will not hear.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {"ok": False, "error": "no station admin credentials"}
        try:
            r = await self._client.post(
                "/schedule/override",
                json=({"showId": show_id, "until": "schedule-change"}
                      if until == "schedule-change"
                      # `minutes` is REFUSED under schedule-change and REQUIRED
                      # under fixed (schemas/schedule.ts:370-371); posting the
                      # pair without `until` is byte-identical to what this
                      # sent before the option existed, so an older station is
                      # unaffected.
                      else {"showId": show_id, "minutes": int(minutes)}),
                auth=httpx.BasicAuth(user, password),
                timeout=ACTION_TIMEOUT,
            )
            r.raise_for_status()
            return {"ok": True, **_body(r)}
        except Exception as e:
            if _sent_but_unconfirmed(e):
                log.warning("takeover %s slow to confirm (%s) — treating as set", show_id, e)
                return {"ok": True, "unconfirmed": True}
            log.warning("takeover %s failed: %s", show_id, describe(e))
            # The station's own sentence, not httpx's. #1543/#1610 gave this
            # route a zod schema whose refusals are written for an operator
            # ("pick a show or Default programming", "must be an integer
            # between 15 and 720"), and they were being replaced by
            # "Client error '400 Bad Request' for url..." - queue_track has
            # relayed the body for months (upstream pass, 2026-09-07).
            if isinstance(e, httpx.HTTPStatusError):
                said = self._refusal_words(e.response)
                if said:
                    return {"ok": False, "error": said}
            return {"ok": False, "error": str(e)[:120]}

    async def _wait_for_gap(self) -> None:
        """Sit on a line until the record ends, if the station asked for that.

        Three ways this declines to wait, and each is the honest answer rather
        than a fallback: the operator has not turned the switch on; the station
        will not say where the record is (so there is no boundary to aim at);
        or the wait is longer than a hand-back stays true for.
        """
        from station_config import StationConfig

        sc = StationConfig()
        try:
            if not await sc.talk_between_tracks_only():
                return
        except Exception:                                      # noqa: BLE001
            return
        finally:
            await sc.aclose()

        left = await self.seconds_until_gap()
        if not left:
            log.info("talk-only-between-tracks is on but the record's end is "
                     "unreadable — sending now rather than guessing")
            return
        if left > self.GAP_WAIT_CEILING_SECS:
            log.info("%.0fs of record left, over the %.0fs hand-back ceiling "
                     "— sending now rather than stale", left,
                     self.GAP_WAIT_CEILING_SECS)
            return
        log.info("holding the on-air line %.1fs for the track gap", left)
        await asyncio.sleep(left)

    async def clear_pinned_show(self) -> dict:
        """Cancel a takeover and resume the weekly schedule. Admin-only.

        Idempotent at the station: clearing an already-clear override succeeds
        and airs nothing.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {"ok": False, "error": "no station admin credentials"}
        try:
            r = await self._client.delete(
                "/schedule/override",
                auth=httpx.BasicAuth(user, password),
                timeout=ACTION_TIMEOUT,
            )
            r.raise_for_status()
            return {"ok": True, **_body(r)}
        except Exception as e:
            if _sent_but_unconfirmed(e):
                log.warning("takeover cancel slow to confirm (%s) — treating as done", e)
                return {"ok": True, "unconfirmed": True}
            log.warning("takeover cancel failed: %s", describe(e))
            return {"ok": False, "error": str(e)[:120]}

    async def like_track(self, song_id: str) -> dict:
        """Add a like to the track playing right now. PUBLIC — no credentials.

        This is the SAME heart any listener taps in the app (POST /like), not
        the operator's admin curation, so it is safe on a call line: a caller
        liking the current record is exactly what a listener does. The station
        gates it on its own Likes toggle (403 if off) and rate-limits per IP.

        `song_id` is what WE think is on air, sent so a like that arrives just
        after the track changed doesn't land on the wrong song — the station
        answers 409 with the real songId, which we surface rather than lie.
        """
        try:
            r = await self._client.post(
                "/like",
                json={"songId": song_id} if song_id else {},
                timeout=ACTION_TIMEOUT,
            )
            if r.status_code == 403:
                return {"ok": False, "error": "likes are switched off on this station"}
            if r.status_code == 409:
                return {"ok": False, "error": "that track just ended"}
            if r.status_code == 429:
                return {"ok": False, "error": "too many likes just now — give it a moment"}
            r.raise_for_status()
            return {"ok": True, **_body(r)}
        except Exception as e:
            if _sent_but_unconfirmed(e):
                log.warning("like slow to confirm (%s) — treating as recorded", e)
                return {"ok": True, "unconfirmed": True}
            log.warning("like failed: %s", describe(e))
            return {"ok": False, "error": str(e)[:120]}

    async def unlike_track(self, song_id: str) -> dict:
        """Remove the OPERATOR's heart from a song. Admin-only.

        This is the other likes system: not the public per-airing like above
        (that has no un-like), but the operator's own curation heart on a
        specific song id — DELETE /likes/song/:id/operator. So it only means
        anything to a caller signed in AS the operator, which is why it is
        gated to the admin tier and needs station credentials. Idempotent:
        un-hearting a song that was never hearted still succeeds.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {"ok": False, "error": "no station admin credentials"}
        if not song_id:
            return {"ok": False, "error": "nothing is playing to un-like right now"}
        try:
            r = await self._client.delete(
                f"/likes/song/{_seg(song_id)}/operator",
                auth=httpx.BasicAuth(user, password),
                timeout=ACTION_TIMEOUT,
            )
            r.raise_for_status()
            return {"ok": True, **_body(r)}
        except Exception as e:
            if _sent_but_unconfirmed(e):
                log.warning("un-like slow to confirm (%s) — treating as done", e)
                return {"ok": True, "unconfirmed": True}
            log.warning("un-like failed: %s", describe(e))
            return {"ok": False, "error": str(e)[:120]}

    async def library_genres(self, limit: int = 40) -> list[str]:
        """The genre words this library actually files under, commonest first.

        Read only when a genre browse comes back empty. A genre is free text on
        the station's side — "Hip Hop" and "Hip-Hop" are different words, and
        only one of them is in any given library — so an empty result is far
        more often the wrong spelling than an absent genre. Same reasoning as
        the mood vocabulary browse already hands back, one field along.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return []
        try:
            r = await self._client.get(
                "/library/genres", auth=httpx.BasicAuth(user, password),
                timeout=LIBRARY_TIMEOUT,
            )
            r.raise_for_status()
            rows = _body(r).get("genres") or []
            names = [str(g.get("value") or "").strip() for g in rows
                     if isinstance(g, dict) and str(g.get("value") or "").strip()]
            # FOLDED THE OPERATOR'S WAY (#1580). Navidrome serves the raw tag,
            # so a spelling the operator retired still comes back here while
            # /library/browse's exact match no longer holds it — the DJ would
            # be steered to a shelf that cannot be served. Aliases are
            # admin-gated and empty without credentials, which leaves the old
            # list exactly as it was.
            aliases = await self.scene_aliases()
            if aliases:
                folded: list[str] = []
                for n in names:
                    to = aliases.get(n.casefold(), n)
                    if to not in folded:
                        folded.append(to)
                names = folded
            return names[:max(1, int(limit))]
        except Exception as e:
            log.info("library genres unavailable: %s", describe(e))
            return []

    async def scene_aliases(self) -> dict[str, str]:
        """The operator's own spelling rules — retired genre -> surviving one.

        #1580 consolidated the genre vocabulary behind alias rules, and a
        merged spelling still comes back from /library/genres (Navidrome
        serves the raw tags) while /library/browse's exact match no longer
        holds it. So the DJ could be steered to a shelf the browse cannot
        serve. Admin-gated; empty on any failure, which restores the old
        behaviour exactly.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {}
        try:
            r = await self._client.get(
                "/library/scenes", auth=httpx.BasicAuth(user, password),
                timeout=LIBRARY_TIMEOUT,
            )
            r.raise_for_status()
            rows = _body(r).get("aliases") or []
            out: dict[str, str] = {}
            for a in rows:
                if not isinstance(a, dict):
                    continue
                src = str(a.get("from") or "").strip()
                dst = str(a.get("to") or "").strip()
                if src and dst:
                    out[src.casefold()] = dst
            return out
        except Exception as e:
            log.info("scene aliases unavailable (%s) — genre names unfolded",
                     describe(e))
            return {}

    async def genre_neighbours(self) -> dict:
        """Which genres this library files NEAR each other, and how deep each
        shelf is. Admin-only.

        `library_genres` answers "what words exist" and `_related_genres`
        finds the ones that CONTAIN the caller's word — which is why "jazz"
        reaches Instrumental Jazz and "trip-hop" reaches nothing at all. Names
        are the wrong instrument for that second question: trip-hop's real
        neighbour is downtempo, and no amount of string comparison will ever
        say so. The station already knows, from cosine similarity over a mean
        text-embedding per genre, and caches the whole answer until the
        library changes — so this is the cheap way to ask a question we could
        not otherwise answer at all.

        Returns `{"counts": {name: songCount}, "related": {name: [names]}}`,
        both keyed by the station's OWN spelling. Either half may be empty and
        an empty half means "no answer", never "no such genre": the station
        needs at least three genre centroids before it computes neighbours at
        all, so a library whose embeddings have never been built answers with
        the genre list and nothing beside it.

        `counts` covers the genres in the tagged index; `library_genres` is
        the fuller list (it merges Navidrome's own genres in too), so a name
        from there may legitimately have no count here.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {}
        try:
            r = await self._client.get(
                "/library/genres/related", auth=httpx.BasicAuth(user, password),
                timeout=LIBRARY_TIMEOUT,
            )
            r.raise_for_status()
            d = _body(r)
        except Exception as e:
            log.info("genre neighbours unavailable: %s", describe(e))
            return {}

        def _name(row) -> str:
            return (str(row.get("value") or "").strip()
                    if isinstance(row, dict) else "")

        counts: dict[str, int] = {}
        for row in d.get("genres") or []:
            name = _name(row)
            if not name:
                continue
            size = row.get("songCount")
            # songCount is a NUMBER here, unlike `energy` one listing along,
            # which is a word — checked against the handler rather than a
            # fixture (0.10.132's lesson). A missing one is dropped rather
            # than shown as zero: "0 records" reads as an empty shelf, and
            # what it really means is that nobody counted.
            if isinstance(size, (int, float)) and not isinstance(size, bool):
                counts[name] = int(size)

        related: dict[str, list[str]] = {}
        raw = d.get("related")
        if isinstance(raw, dict):
            for genre, rows in raw.items():
                key = str(genre or "").strip()
                if not key or not isinstance(rows, list):
                    continue
                near = [_name(row) for row in rows]
                near = [n for n in near if n and n != key]
                if near:
                    related[key] = near

        return {"counts": counts, "related": related}

    async def liked_tracks(self, limit: int = 12) -> list[dict]:
        """What this station's listeners have actually hearted. Admin-only.

        The station's own Liked view, sourced from the likes store rather than
        the tagged index — deliberately, on its side: a liked track may never
        have been walked or tagged, because listeners heart whatever is on air,
        and a tagged-only read would hide exactly those.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return []
        try:
            r = await self._client.get(
                "/library/liked",
                params={"limit": max(1, int(limit)), "sort": "count"},
                auth=httpx.BasicAuth(user, password),
                timeout=LIBRARY_TIMEOUT,
            )
            r.raise_for_status()
            d = _body(r)
            items = d.get("rows") or d.get("results") or []
            return items if isinstance(items, list) else []
        except Exception as e:
            log.info("liked tracks unavailable: %s", describe(e))
            return []

    async def mark_blocked(self, rows: list, id_key: str = "id") -> list:
        """Stamp the station's never-play verdict on rows a listing returned
        without one — POST /library/blocklist/check, the same `blockedBy` ref
        /dj/search puts on its own rows, so _drop_blocked and _fmt_track read
        it unchanged. /similar-tracks, /playlists/:id and /library/history
        come back bare, and the DJ could offer a blocked track out of them and
        only meet the queue gate's 409 after promising it (upstream pass,
        2026-09-28). `id_key` names the TRACK id: a history row's own `id` is
        the play's.

        Admin-gated. Without credentials, or when the check fails, the rows
        come back exactly as they were: no worse than before it existed.
        """
        from station_config import admin_credentials

        todo = [r for r in rows or [] if isinstance(r, dict)
                and r.get(id_key) and "blockedBy" not in r]
        user, password = admin_credentials()
        if not (todo and user and password):
            return rows
        verdicts: dict = {}
        try:
            for i in range(0, len(todo), BLOCK_CHECK_MAX):
                tracks = [
                    {"id": str(t[id_key]),
                     **{k: t[k] for k in ("title", "artist", "album", "albumId",
                                          "artistId", "genre", "year")
                        if t.get(k) is not None}}
                    for t in todo[i:i + BLOCK_CHECK_MAX]]
                r = await self._client.post(
                    "/library/blocklist/check", json={"tracks": tracks},
                    auth=httpx.BasicAuth(user, password), timeout=LIBRARY_TIMEOUT)
                r.raise_for_status()
                got = _body(r).get("blocked")
                if isinstance(got, dict):
                    verdicts.update(got)
        except Exception as e:
            log.info("never-play check unavailable: %s", describe(e))
            return rows
        for t in todo:
            if str(t[id_key]) in verdicts:
                t["blockedBy"] = verdicts[str(t[id_key])]
        return rows

    async def listener_connections(self) -> dict:
        """Who is connected right now — GET /listeners/connections: a row per
        listener (IP, stream, user agent, seconds connected; Safari's second
        socket folded in) and the proxies the station trusted. Admin-gated, and
        for the operator's panel only — never a caller's business.

        {} when it could not be read. A 502 is the station failing to reach
        Icecast's admin interface, which is not "nobody listening", so its
        reason comes back as {"error": ...}.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {}
        try:
            r = await self._client.get(
                "/listeners/connections", auth=httpx.BasicAuth(user, password),
                timeout=LIBRARY_TIMEOUT)
            if r.status_code == 502:
                return {"error": str(_body(r).get("error")
                                     or "the station could not reach Icecast's admin")}
            r.raise_for_status()
            return _body(r)
        except Exception as e:
            log.info("listener connections unavailable: %s", describe(e))
            return {}

    async def first_bed(self) -> bytes:
        """The audio of the station's first bed (admin GET /beds, then /beds/:name/audio): the
        neutral loop the station itself lays under talk. b"" when it has none, or on any
        failure — a bed is a nicety, never a reason a call does not air."""
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return b""
        try:
            auth = httpx.BasicAuth(user, password)
            r = await self._client.get("/beds", auth=auth, timeout=LIBRARY_TIMEOUT)
            r.raise_for_status()
            beds = [b for b in (_body(r).get("beds") or []) if isinstance(b, dict) and b.get("name")]
            if not beds:
                return b""
            r = await self._client.get(f"/beds/{_seg(str(beds[0]['name']))}/audio", auth=auth,
                                       timeout=LIBRARY_TIMEOUT)
            r.raise_for_status()
            return r.content
        except Exception as e:
            log.info("station bed unavailable: %s", describe(e))
            return b""

    # -- the live mic (SUB/WAVE S20) ----------------------------------------
    async def mic_status(self) -> dict:
        """The station's live mic as any console reads it — admin GET /dj/mic: `enabled`,
        `limitSec`, `state` (idle/armed/open). {"unsupported": True} on a station without the
        mic (before 1.37); {} when it could not be read."""
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {}
        try:
            r = await self._client.get("/dj/mic", auth=httpx.BasicAuth(user, password),
                                       timeout=ACTION_TIMEOUT)
            if self._route_missing(r):
                return {"unsupported": True}
            r.raise_for_status()
            return _body(r)
        except Exception as e:
            log.info("mic status unavailable: %s", describe(e))
            return {}

    async def fade_out_now(self) -> bool:
        """End the track on air with the station's fade, so whatever is queued at the next
        change (an armed mic) starts within seconds. True when a fade started or the song was
        already ending; False leaves the change to arrive on its own."""
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return False
        got = await self._fade_out(user, password, None)
        return bool(got and got.get("ok"))

    async def pair_for_mic(self, name: str = "Talk Wave") -> dict:
        """Pair this sidecar as a device with the `mic` scope (S6, routes/access.ts): the
        admin password makes a short-lived code, and the code is traded for a token at once.
        The mic socket takes a token and never the password, so this is the one way in.
        {ok, token, id} or {ok: False, error}. The token has no expiry; the station's admin
        revokes it."""
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {"ok": False, "error": "no station admin credentials"}
        try:
            r = await self._client.post("/tokens/pair", json={"scopes": ["mic"]},
                                        auth=httpx.BasicAuth(user, password),
                                        timeout=ACTION_TIMEOUT)
            if self._route_missing(r):
                return {"ok": False, "error": "this station's software has no device pairing"}
            r.raise_for_status()
            code = str(_body(r).get("code") or "")
            r = await self._client.post("/pair", json={"code": code, "name": name},
                                        timeout=ACTION_TIMEOUT)
            body = _body(r)
            if r.status_code != 200 or not body.get("token"):
                return {"ok": False, "error": str(body.get("error") or "the station refused the pairing")}
            return {"ok": True, "token": str(body["token"]), "id": str(body.get("id") or "")}
        except Exception as e:
            log.warning("mic pairing failed: %s", describe(e))
            return {"ok": False, "error": str(e)[:120]}

    async def set_mic_limit(self, seconds: int) -> dict:
        """Set how long one mic break may run — POST /settings {mic: {maxSeconds}}, a patch of
        that one block (schemas/settings.ts micPatchSchema, 30..600). Never touches `enabled`:
        turning the mic on rebuilds the mixer's input and needs a mixer restart, which is the
        operator's to do."""
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {"ok": False, "error": "no station admin credentials"}
        try:
            r = await self._client.post("/settings", json={"mic": {"maxSeconds": int(seconds)}},
                                        auth=httpx.BasicAuth(user, password),
                                        timeout=ACTION_TIMEOUT)
            if r.status_code >= 400:
                return {"ok": False, "error": str(_body(r).get("error") or f"HTTP {r.status_code}")}
            return {"ok": True}
        except Exception as e:
            log.warning("mic limit write failed: %s", describe(e))
            return {"ok": False, "error": str(e)[:120]}

    async def llm_status(self) -> dict:
        """What the station's own AI is doing — the `llm` block of admin GET /debug: provider
        and model, whether calls are on the backup (`routedToBackup`), and the providers it has
        PAUSED (`llmHolds`, SUB/WAVE 1.38, #2616) after a refusal (a spent cap, a dead key) or
        repeated failures, each with when it is tried again.

        The 11-09..15 Gemini 402 week was a paused brain nobody on this side could see. The
        pause list arrived in 1.38, so its absence is reported as `holds: None` (this station
        does not say), never as an empty list (nothing paused). {} when unreadable.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {}
        try:
            r = await self._client.get("/debug", auth=httpx.BasicAuth(user, password),
                                       timeout=LIBRARY_TIMEOUT)
            r.raise_for_status()
            llm = (_body(r) or {}).get("llm")
        except Exception as e:
            log.info("station llm status unavailable: %s", describe(e))
            return {}
        if not isinstance(llm, dict):
            return {}
        holds = llm.get("llmHolds")
        return {
            "provider": str(llm.get("provider") or ""),
            "model": str(llm.get("activeModel") or ""),
            "backup": llm.get("routedToBackup") if isinstance(llm.get("routedToBackup"), dict) else None,
            "holds": ([h for h in holds if isinstance(h, dict)] if isinstance(holds, list) else None),
        }

    async def untagged_tracks(self, cursor: str = "", limit: int = 50) -> dict:
        """Library tracks the station has not tagged yet — GET
        /library/untagged, a cursor-paged walk of Navidrome that looks at up to
        5,000 songs a page, so one page can take a while. Operator-only.
        {"rows": [...], "nextCursor": str | None}; {} when it failed.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {}
        params: dict = {"limit": max(1, min(100, int(limit)))}
        if cursor:
            params["cursor"] = cursor
        try:
            r = await self._client.get(
                "/library/untagged", params=params,
                auth=httpx.BasicAuth(user, password), timeout=90.0)
            r.raise_for_status()
            return _body(r)
        except Exception as e:
            log.info("untagged walk unavailable: %s", describe(e))
            return {}

    async def play_history(self, limit: int = 12) -> list[dict]:
        """What has actually aired, newest first. Admin-only.

        Distinct from the recent history on /state, which is the live queue's
        short memory and resets with it: this is the station's durable play
        log, one row per aired track, stamped with the source (ai/request/auto),
        the requester and the show that was on. It is the only way to answer
        "did you play it earlier?" for anything longer ago than the last few
        records — a question callers ask constantly and the DJ used to guess at.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return []
        try:
            r = await self._client.get(
                "/library/history", params={"limit": max(1, int(limit))},
                auth=httpx.BasicAuth(user, password),
                timeout=LIBRARY_TIMEOUT,
            )
            r.raise_for_status()
            rows = _body(r).get("rows") or []
        except Exception as e:
            log.info("play history unavailable: %s", describe(e))
            return []
        return await self.mark_blocked(rows if isinstance(rows, list) else [],
                                       id_key="trackId")

    async def sound_search_available(self) -> bool | None:
        """Whether this station can answer a sound search at all.

        `None` means "couldn't tell" — the station is old, unreachable, or
        doesn't publish coverage — and the caller of this must treat that as
        "assume it can", not as a no. The distinction matters because an empty
        sound search has two completely different causes: an analyser that has
        never run (nothing this station can do about the caller's vibe) and a
        vibe with genuinely no music behind it. Telling a caller their taste
        isn't in the library, when really the feature is switched off, is the
        worse of the two lies.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return None
        try:
            r = await self._client.get(
                "/library/coverage", auth=httpx.BasicAuth(user, password),
                timeout=LIBRARY_TIMEOUT,
            )
            r.raise_for_status()
            d = _body(r)
            value = d.get("soundSearchAvailable")
            return bool(value) if isinstance(value, bool) else None
        except Exception as e:
            log.info("library coverage unavailable: %s", describe(e))
            return None

    async def block_track(self, track_id: str) -> dict:
        """Put a track on the station's never-play list. Admin-only.

        `{type: 'track', trackId}` is the station's own UI flow: it resolves
        the album/artist ids and the display snapshot itself, so nothing here
        has to know a track's shape. Blocking is not just a list entry — the
        station drops the track from the upcoming queue and rebuilds the
        fallback playlist, which is why an already-blocked track answering 409
        is a success from a caller's point of view and is reported as one.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {"ok": False, "error": "no station admin credentials"}
        if not track_id:
            return {"ok": False, "error": "nothing identifiable to block"}
        try:
            r = await self._client.post(
                "/library/blocklist",
                json={"type": "track", "trackId": track_id},
                auth=httpx.BasicAuth(user, password),
                timeout=ACTION_TIMEOUT,
            )
            if r.status_code == 409:
                return {"ok": True, "already": True}
            r.raise_for_status()
            return {"ok": True, **_body(r)}
        except Exception as e:
            if _sent_but_unconfirmed(e):
                log.warning("block slow to confirm (%s) — treating as done", e)
                return {"ok": True, "unconfirmed": True}
            log.warning("block %s failed: %s", track_id, describe(e))
            return {"ok": False, "error": str(e)[:120]}

    async def unblock_track(self, track_id: str) -> dict:
        """Take a track back off the never-play list. Admin-only.

        The station reverses its own side-effects (it re-admits the track to
        selection, and #1402 will also lift a Navidrome-level exclusion), so
        there is nothing to undo here beyond the DELETE.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {"ok": False, "error": "no station admin credentials"}
        if not track_id:
            return {"ok": False, "error": "nothing identifiable to unblock"}
        try:
            r = await self._client.delete(
                f"/library/blocklist/track/{_seg(track_id)}",
                auth=httpx.BasicAuth(user, password),
                timeout=ACTION_TIMEOUT,
            )
            if r.status_code == 404:
                return {"ok": True, "already": True}
            r.raise_for_status()
            return {"ok": True, **_body(r)}
        except Exception as e:
            if _sent_but_unconfirmed(e):
                log.warning("unblock slow to confirm (%s) — treating as done", e)
                return {"ok": True, "unconfirmed": True}
            log.warning("unblock %s failed: %s", track_id, describe(e))
            return {"ok": False, "error": str(e)[:120]}

    # The station's steer window (schemas/steer.ts: STEER_MIN_MINUTES /
    # STEER_MAX_MINUTES, restated from the takeover's) and its prompt cap.
    STEER_MIN_MINUTES = 15
    STEER_MAX_MINUTES = 720
    STEER_PROMPT_MAX = 500

    async def steer(self, prompt: str = "", playlist_id: str | None = None,
                    minutes: int = 60, until: str = "fixed") -> dict:
        """Lean what the station picks and says for a while — SUB/WAVE 1.31's
        steer (`POST /steer`, routes/steer.ts). Admin-only.

        A steer is a sentence (`prompt`, ≤500 chars) and/or one of the
        operator's playlists (`playlist_id`), for `until`: 'fixed' minutes
        (15–720) or 'schedule-change' (the next grid boundary; `minutes` is
        then refused by the station, so it is not sent). The station works
        out five opening tracks with one picker call and queues exactly those;
        the rest of the window leans every later pick and talk break. It lands
        at the end of the record playing, like a takeover — and **starting a
        steer ends a running takeover**, by the station's own rule.

        Refusals come back as the station's sentence with `ok: False`: 409
        when nothing in the library is eligible or there is no room before
        the window ends, 404 for a playlist that resolves to no tracks, 400
        for a body the schema refuses. A station older than 1.31 has no route
        and answers 404 too; that one is `unsupported`, the same posture as
        the lyrics read, so the DJ says it can't rather than retrying.
        """
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {"ok": False, "error": "no station admin credentials"}
        text = " ".join(str(prompt or "").split())[:self.STEER_PROMPT_MAX]
        if not text and not playlist_id:
            return {"ok": False, "error": "nothing to steer by"}
        body: dict = {"prompt": text, "playlistId": playlist_id or None,
                      "startNow": False, "introduce": False}
        if until == "schedule-change":
            body["until"] = "schedule-change"
        else:
            body["until"] = "fixed"
            body["minutes"] = int(minutes)
        try:
            r = await self._client.post(
                "/steer", json=body,
                auth=httpx.BasicAuth(user, password),
                timeout=ACTION_TIMEOUT,
            )
            if r.status_code == 404 and not playlist_id:
                return {"ok": False, "unsupported": True,
                        "error": "this station's software has no steer yet"}
            if r.status_code in (400, 404, 409, 502):
                return {"ok": False, "error": _body(r).get("error")
                        or "the station refused the steer"}
            r.raise_for_status()
            return {"ok": True, **_body(r)}
        except Exception as e:
            if _sent_but_unconfirmed(e):
                log.warning("steer slow to confirm (%s) — treating as set", e)
                return {"ok": True, "unconfirmed": True}
            log.warning("steer failed: %s", describe(e))
            return {"ok": False, "error": str(e)[:120]}

    async def steer_status(self) -> dict:
        """`GET /steer`: the running steer (or null), the budget mode and the
        opening tracks still to air. Admin-only; {} when unreadable."""
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {}
        try:
            r = await self._client.get(
                "/steer", auth=httpx.BasicAuth(user, password))
            r.raise_for_status()
            return _body(r)
        except Exception as e:
            log.info("steer status unavailable: %s", describe(e))
            return {}

    async def clear_steer(self) -> dict:
        """`DELETE /steer`: end a steer early and pull its un-aired opening
        tracks. Idempotent on the station's side — clearing nothing is fine."""
        from station_config import admin_credentials

        user, password = admin_credentials()
        if not (user and password):
            return {"ok": False, "error": "no station admin credentials"}
        try:
            r = await self._client.delete(
                "/steer", auth=httpx.BasicAuth(user, password),
                timeout=ACTION_TIMEOUT)
            if r.status_code == 404:
                return {"ok": False, "unsupported": True,
                        "error": "this station's software has no steer yet"}
            r.raise_for_status()
            return {"ok": True, **_body(r)}
        except Exception as e:
            log.warning("steer clear failed: %s", describe(e))
            return {"ok": False, "error": str(e)[:120]}

    async def active_show(self, now_playing: dict | None = None,
                          schedule: dict | None = None) -> dict:
        """The show currently on air, with its `topic` (the Show Card).

        Accepts already-fetched /now-playing and /schedule payloads so prompt
        assembly doesn't request either twice per call. The snapshot gathers
        both concurrently at the top of the call; on a congested station the
        serial re-reads this used to do timed out one after another in front of
        every caller (measured 2026-08-10) — pass the snapshot's copies in.

        The two records are merged rather than one replacing the other, and
        that is the whole point. /now-playing carries the show as it is
        actually RUNNING — resolved guest personas, this episode's angle, the
        genre/mood/energy filters picks are judged against. /schedule carries
        it as CONFIGURED — personaId, guestPersonaIds, mood. A measured swap
        against a live station traded fifteen fields for three, and it did the
        most damage on programme shows, which are the ones with an episode
        angle and guests to lose.
        """
        np = now_playing if now_playing is not None else await self.now_playing()
        active = (np.get("context") or {}).get("activeShow") or {}
        show_id = active.get("id")
        if not show_id:
            return active

        shows = schedule if schedule is not None else await self.schedule()
        for show in shows.get("shows", []):
            if show.get("id") == show_id:
                # The schedule still wins wherever it has something to say, so
                # nothing already reaching the prompt changes shape; it just
                # stops taking the live record's fields down with it.
                stated = {k: v for k, v in show.items() if v not in (None, "", [], {})}
                return {**active, **stated}
        return active
