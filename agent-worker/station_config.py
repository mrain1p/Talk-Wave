"""
Mirror SUB/WAVE's own DJ + TTS configuration instead of keeping a second copy.

The station is the source of truth for how a persona sounds and how the DJ
behaves. Duplicating that here means two things to keep in sync and a call-in
DJ that drifts from the on-air one. So wherever the station will tell us, we
ask it, and local settings act only as explicit overrides on top.

What we can already read without auth:
  - the live persona and its DJ Card        GET /dj
  - the persona roster and ids              GET /personas
  - the active show and its Show Card       GET /schedule
  - the TTS engine + registered voice ids   via tts_adapter.available_voices,
                                            whose path the adapter names

What needs admin basic auth (SUBWAVE_ADMIN_USER / SUBWAVE_ADMIN_PASS):
  - GET /api/settings   station config: expected to carry the persona->voice
                        mapping and the station's own TTS/LLM choices

Both return 401 without credentials. Until creds are configured this module
degrades to the local `persona-voices.json` fallback and says so in the logs,
rather than guessing at a schema it hasn't seen.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import httpx

from log_setup import describe

log = logging.getLogger("callin.station_config")

FALLBACK_VOICES_PATH = Path(__file__).parent / "persona-voices.json"

# The last persona->voice map that mirrored from the station, on disk so it
# survives across the per-call job processes and covers a station that times
# out mid-mirror. Sibling of station.py's last-persona cache, same reason.

_VOICE_CACHE = Path(
    os.environ.get("LAST_VOICES_PATH",
                    Path(__file__).parent.parent / "data" / "last-voices.json")
)
_VOICE_TTL = 1800.0     # half an hour — voices change far less often than shows


# What the last mirror actually said, so an unchanged one can stay quiet.
# "mirroring 18 persona voices from station settings" is worth saying when the
# answer CHANGES; every settings read repeating it identically (twice in the
# same second, in the operator's log viewer) is noise standing where an event
# should be.
_LAST_MIRRORED: dict = {}


def _note_mirrored(mapped: dict) -> None:
    global _LAST_MIRRORED
    if mapped == _LAST_MIRRORED:
        log.debug("persona voices unchanged (%d mirrored)", len(mapped))
        return
    if _LAST_MIRRORED:
        log.info("mirroring %d persona voices from station settings "
                 "(changed from %d)", len(mapped), len(_LAST_MIRRORED))
    else:
        log.info("mirroring %d persona voices from station settings", len(mapped))
    _LAST_MIRRORED = dict(mapped)


def _remember_voices(mapped: dict) -> None:
    try:
        _VOICE_CACHE.parent.mkdir(parents=True, exist_ok=True)
        _VOICE_CACHE.write_text(json.dumps({"voices": mapped, "at": time.time()}))
    except Exception as e:                                    # noqa: BLE001
        log.debug("could not remember mirrored voices (harmless): %s", e)


def _recall_voices() -> dict | None:
    try:
        d = json.loads(_VOICE_CACHE.read_text())
        if time.time() - float(d.get("at") or 0) < _VOICE_TTL:
            return d.get("voices") or None
    except Exception:                                         # noqa: BLE001
        pass
    return None

# Key names the station might use for a persona's voice. Checked in order.
_VOICE_KEYS = ("voice", "voiceId", "voice_id", "voiceSample", "ttsVoice", "tts_voice")

# Likewise for the station's own LLM configuration.
_MODEL_KEYS = ("llmModel", "llm_model", "model", "ollamaModel", "chatModel", "djModel")
_LLM_URL_KEYS = ("llmBaseUrl", "llm_base_url", "ollamaUrl", "ollama_url", "llmUrl")


# Subtrees that carry model NAMES which are not the DJ's chat model — the
# embedding/search/tagger configs all have "model" keys, and a blind DFS was
# observed reporting the station's embedding model as its DJ model.
_SKIP_SUBTREES = ("embed", "search", "tagger", "tts")


def _find_first(node: Any, keys: tuple[str, ...]) -> str | None:
    """Depth-first search for the first non-empty string under any of `keys`.
    The station's settings shape isn't documented, so this looks for the value
    rather than assuming a path."""
    if isinstance(node, dict):
        for key in keys:
            value = node.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        for name, value in node.items():
            if any(s in str(name).lower() for s in _SKIP_SUBTREES):
                continue
            found = _find_first(value, keys)
            if found:
                return found
    elif isinstance(node, list):
        for item in node:
            found = _find_first(item, keys)
            if found:
                return found
    return None


def admin_credentials() -> tuple[str, str]:
    """Read at call time, not import time — these can now be set from the
    settings page while the process is running."""
    import secrets_store

    return secrets_store.get("subwave_admin_user"), secrets_store.get("subwave_admin_pass")


def has_admin() -> bool:
    user, password = admin_credentials()
    return bool(user and password)


def mcp_headers() -> dict[str, str]:
    """Auth for the MCP connection.

    Several station tools are admin-gated — `subwave_search_library` among
    them — and the controller rejects them outright without credentials. The
    MCP transport is plain HTTP, so the credentials go on as a Basic
    Authorization header rather than through httpx's auth handling.
    """
    user, password = admin_credentials()
    if not (user and password):
        return {}
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def _fallback_voices() -> dict:
    """persona-voices.json is operator-local (it names their personas and
    voice samples, so it isn't committed). A fresh checkout falls back to the
    example file, and failing that to a stock cloud voice — a missing file
    must never stop a call from connecting."""
    for path in (FALLBACK_VOICES_PATH,
                 FALLBACK_VOICES_PATH.with_name("persona-voices.example.json")):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError) as e:
            log.debug("voice fallback %s unusable: %s", path.name, e)
    return {"default": {"name": "Station DJ", "local_voice": "", "cloud_voice": "alloy"}}


# Only these two share the seed roster's id-space, so only these two keep a
# persona's own voice id when the slot inherits the station engine
# (schemas/persona.ts TTS_INHERITABLE_VOICE_ENGINES).
_INHERIT_CARRIES_VOICE = ("piper", "kokoro")


def _station_tts(settings: dict) -> dict:
    """The station's own tts block — `values.tts` — or an empty dict."""
    values = settings.get("values") if isinstance(settings, dict) else None
    tts = (values or {}).get("tts") if isinstance(values, dict) else None
    return tts if isinstance(tts, dict) else {}


def _gemini_floor(station_tts: dict | None) -> str | None:
    """The station's own Gemini voice — `values.tts.gemini.voice` (#1718) —
    which a Gemini slot left blank speaks, as does an inherit slot on a station
    whose default engine is Gemini. It is a Google voice name, so a call on the
    Google adapter can say it."""
    gemini = (station_tts or {}).get("gemini") if isinstance(station_tts, dict) else None
    voice = gemini.get("voice") if isinstance(gemini, dict) else None
    return voice.strip() if isinstance(voice, str) and voice.strip() else None


def _find_voice(node: Any, station_tts: dict | None = None) -> str | None:
    if not isinstance(node, dict):
        return None
    for key in _VOICE_KEYS:
        value = node.get(key)
        if isinstance(value, str) and value:
            return value
    # SUB/WAVE nests it one level down: personas[].tts.voice — checking only
    # the top level made mirroring silently find nothing.
    sub = node.get("tts")
    if isinstance(sub, dict):
        # AN INHERIT SLOT HAS NO VOICE OF ITS OWN (#1566). The persona's
        # stored id belongs to whatever engine it was last set under, and the
        # station resolves the slot at speak time: piper/kokoro keep the id,
        # 'cloud' takes the STATION's voice, and anything else falls to the
        # engine's own default. Mirroring the stored id regardless is the
        # wrong-id-space failure resolvePersonaVoiceSlot exists to prevent —
        # "bm_george" under chatterbox is a reference WAV that is not there.
        if str(sub.get("engine") or "").strip().lower() == "inherit":
            st = station_tts if isinstance(station_tts, dict) else {}
            engine = str(st.get("defaultEngine") or "piper").strip().lower()
            if engine == "cloud":
                cloud = st.get("cloud")
                voice = (cloud or {}).get("voice") if isinstance(cloud, dict) else None
                return voice if isinstance(voice, str) and voice else None
            if engine == "gemini":
                return _gemini_floor(st)
            if engine not in _INHERIT_CARRIES_VOICE:
                return None
        for key in _VOICE_KEYS:
            value = sub.get(key)
            if isinstance(value, str) and value:
                return value
        if str(sub.get("engine") or "").strip().lower() == "gemini":
            return _gemini_floor(station_tts)
    return None


def _extract_persona_voices(settings: dict) -> dict[str, str]:
    """Pull a persona_id -> voice map out of the station settings payload
    without assuming exactly where it lives. Handles the two shapes this can
    plausibly take: a list of persona objects, or a dict keyed by persona id.
    """
    found: dict[str, str] = {}
    station_tts = _station_tts(settings)

    def walk(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                if isinstance(item, dict):
                    pid = item.get("id") or item.get("personaId")
                    voice = _find_voice(item, station_tts)
                    if (isinstance(pid, str) and pid.startswith("p_")
                            and voice and pid not in found):
                        found[pid] = voice
                walk(item)
        elif isinstance(node, dict):
            for key, value in node.items():
                # The settings payload carries a `defaults` subtree with the
                # FACTORY voices (kokoro ids like bm_daniel). Walking into it
                # let them clobber the operator's real choices — observed as
                # Brock mirroring bm_daniel instead of his configured
                # -Brock1, which the local TTS then 400s on.
                if str(key).lower() == "defaults":
                    continue
                if key.startswith("p_") and isinstance(value, (dict, str)):
                    voice = (value if isinstance(value, str)
                             else _find_voice(value, station_tts))
                    if voice and key not in found:
                        found[key] = voice
                walk(value)

    walk(settings)
    return found


def _persona_rosters(settings: dict):
    """The persona roster, wherever the payload keeps it. A real SUB/WAVE
    station nests it under `values.personas[]`, not at the top level — the same
    nesting `_find_voice` had to learn (see its note above); the voice mirror
    was fixed for it and the skills reader was not, so a nested station read as
    "every DJ runs everything". Top level is yielded first so it keeps
    precedence, and the `defaults` subtree is never yielded: those are factory
    seeds, and letting them answer would narrow a DJ the operator never narrowed.
    """
    top = settings.get("personas")
    if isinstance(top, list):
        yield top
    values = settings.get("values")
    if isinstance(values, dict):
        nested = values.get("personas")
        if isinstance(nested, list):
            yield nested


def _persona_skills_from(settings: dict, persona_id: str) -> list[str] | None:
    """Which segment slugs a persona is assigned, or None for "all of them".

    The station stores this as `personas[].skills`. **Absent and null both mean
    "runs everything"** — its seeded roster carries no `skills` key at all until
    the operator saves personas once, and every reader on its side treats falsy
    as unrestricted. A strict `is None` check here would read a fresh station's
    roster as "this DJ runs nothing".
    """
    if not persona_id:
        return None
    for roster in _persona_rosters(settings):
        for persona in roster:
            if not isinstance(persona, dict) or persona.get("id") != persona_id:
                continue
            assigned = persona.get("skills")
            if not isinstance(assigned, list):
                return None
            return [str(s) for s in assigned if isinstance(s, str)]
    return None


def _persona_record(settings: dict, persona_id: str) -> dict:
    """One persona's full admin record off `/settings`, or {}. The public
    `/dj` and `/personas` reads carry name, tagline and soul only; the fields
    below are admin-only, so without station credentials they are unknown."""
    if not persona_id:
        return {}
    for roster in _persona_rosters(settings):
        for persona in roster:
            if isinstance(persona, dict) and persona.get("id") == persona_id:
                return persona
    return {}


def _music_lean_from(settings: dict, persona_id: str) -> str:
    """A persona's musical leanings — `personas[].musicLean` (SUB/WAVE #1678,
    the Musical Leanings field the station's own picker reads) — or "".
    Free text, capped on the station at PERSONA_MUSIC_LEAN_MAX; clipped again
    where it is interpolated."""
    lean = _persona_record(settings, persona_id).get("musicLean")
    return " ".join(lean.split()) if isinstance(lean, str) else ""


def _also_speaks_from(settings: dict, persona_id: str) -> list[str]:
    """The languages a multilingual DJ mixes into its main one —
    `personas[].alsoSpeaks` (SUB/WAVE 1.34, #1740), comma-separated, "" for
    one language. Read the way the station's own personaLanguages() reads it:
    split on commas, trimmed, the primary and any repeat dropped
    case-insensitively, first spelling kept."""
    record = _persona_record(settings, persona_id)
    raw = record.get("alsoSpeaks")
    if not isinstance(raw, str):
        return []
    primary = str(record.get("language") or "").strip() or "English"
    seen = {primary.lower()}
    mix: list[str] = []
    for part in raw.split(","):
        name = " ".join(part.split())
        if name and name.lower() not in seen:
            seen.add(name.lower())
            mix.append(name)
    return mix


def _rescue_voice_from(settings: dict, persona_id: str) -> str:
    """The voice the station gives this persona when its own engine fails —
    `personas[].fallbackVoice.voice` (SUB/WAVE 1.33, #2089), or "".

    Voice identity only; the station keeps the keys. The call line uses it as
    the second choice when the persona's own voice is one this TTS backend
    cannot say, ahead of the backend's first voice: the operator picked it as
    "this DJ, on another engine", which the first voice is not."""
    slot = _persona_record(settings, persona_id).get("fallbackVoice")
    voice = slot.get("voice") if isinstance(slot, dict) else None
    return voice.strip() if isinstance(voice, str) else ""


def _skill_name(skill: dict) -> str:
    """A catalogue row's name as `POST /dj/skill` wants it. The live station
    (SUB/WAVE 1.32's `GET /dj/skills`) keys its rows by `kind`; older stations
    and this repo's own fixtures say `name`. Whichever is present wins."""
    return str(skill.get("name") or skill.get("kind") or "")


def skill_gate(skill: dict) -> str:
    """Why the STATION's own gates withhold this segment tonight — "" if they
    don't. Only the operator's gates live here; whose show a segment belongs
    to, and whether it needs a second voice, are the caller's circumstances
    and are judged in `runnable_skills` alongside.

      * `enabled: false` — the operator turned it off.
      * `ready: false` — it cannot run as configured. On 1.32 that is a skill
        that `requiresKey` and has a `keyProblem` (missing, rejected); the
        problem is relayed so the DJ can say what is wrong, not just that it is.
      * `requiresKey: true` with a `keyProblem` and no `ready` field at all —
        read in case a station ever publishes the key state without the
        summary flag.

    Absent means runnable, on purpose: a station older than these fields
    sends none of them, and its every segment must keep working.
    """
    if not isinstance(skill, dict):
        return ""
    if skill.get("enabled") is False:
        return "switched off by the operator"
    problem = " ".join(str(skill.get("keyProblem") or "").split())[:80]
    if skill.get("ready") is False:
        if skill.get("requiresKey") is True or problem:
            return "missing its API key" + (f" ({problem})" if problem else "")
        return "not ready to run"
    if skill.get("requiresKey") is True and problem:
        return f"missing its API key ({problem})"
    return ""


def withheld_skills(catalogue: list[dict]) -> dict[str, str]:
    """name → reason, for every catalogue row the station's own gates drop.

    Handed to the run-skill tool beside the runnable list. A model that names
    a segment it was never told about is then answered with the real reason —
    the station has it switched off tonight — rather than a bare "not yours",
    which reads as a persona matter and sends it round again with a synonym.
    """
    out: dict[str, str] = {}
    for skill in (catalogue or []):
        why = skill_gate(skill)
        if why:
            name = _skill_name(skill)
            if name:
                out[name] = why
    return out


def runnable_skills(catalogue: list[dict],
                    assigned: list[str] | None,
                    has_guests: bool = True) -> list[dict]:
    """The segments this DJ may actually run, out of the station's catalogue.

    The catalogue is every skill the station HAS. Three things in it are not
    things this caller should be offered, and until 0.10.132 the call line
    honoured none of them — it put the whole catalogue in the prompt and let
    `POST /dj/skill` run whatever came back, which is an operator override that
    fires a skill *even when it is switched off*:

      * `enabled: false` — the operator turned it off. A caller could still run
        it, which is the operator's own switch being ignored on their own
        station.
      * `ready: false` — it needs an API key that isn't set (SUB/WAVE 1.32
        says which in `requiresKey` + `keyProblem`, and those two are read on
        their own as well — see `skill_gate`). Offering it buys one confident
        "let me get the news" and then a failure.
      * assigned to other personas — SUB/WAVE lets a skill belong to some DJs
        and not others, so a caller could make tonight's host run a segment
        that belongs to someone else's show.

    A fourth, since upstream #1534: `cohosts: true` marks a segment written as
    a two-voice exchange. `runCapability` stands one down on a solo hour with a
    200 and a reason, so offering it costs a caller a confident "let me get the
    two of them on that" followed by nothing. `has_guests` defaults True so a
    caller that cannot tell keeps the old behaviour.

    `cronOnly` is checked too, and deliberately in advance: upstream #1379 added
    it to withhold a clock-pinned skill from the station's own random picks, but
    `skillCatalog()` does not publish the field, so nothing here can see it yet.
    Reading it now means the day the station starts sending it, a segment
    written for 7:10am stops being firable by a caller at one in the afternoon —
    with no change on this side.
    """
    allowed = None if assigned is None else {str(s) for s in assigned}
    out: list[dict] = []
    for skill in (catalogue or []):
        if not isinstance(skill, dict):
            continue
        if skill_gate(skill):
            continue
        if skill.get("cronOnly") is True:
            continue
        if skill.get("cohosts") is True and not has_guests:
            continue
        name = _skill_name(skill)
        if allowed is not None and name and name not in allowed:
            continue
        out.append(skill)
    return out


class StationConfig:
    """Reads the station's own config. Every method is best-effort — a call
    must still connect if the station is mid-restart or creds are absent."""

    def __init__(
        self, base_url: str | None = None, timeout: float = 4.5,
        with_auth: bool = True, recent_settings: bool = False,
    ) -> None:
        """`with_auth=False` reads the station without logging in.

        `recent_settings=True` answers /settings from the last mint's copy
        (station_prefetch.recall_settings, up to a few hours old) before the
        network — the call's ringing never waits on the station's slowest
        read for configuration that changes when the operator edits it. Only
        the worker's call setup asks for it; the panel and the previews read
        live, so an operator's change shows the moment they look.

        The station password belongs to the station in the saved settings and
        nowhere else. A caller pointing this at some other base_url — which the
        panel does when previewing an unsaved URL — must not have the password
        sent along with it.

        4.5s, down from 8s (2026-08-10), to match StationClient. This read
        (the persona-voices mirror) sits on the call-setup path, and at 8s a
        slow station added most of a second timeout's worth of ringing AFTER
        the snapshot. persona_voices has its own last-known-good disk cache, so
        a miss falls to the right voices fast rather than making the caller
        wait.
        """
        import settings as settings_store

        user, password = admin_credentials() if with_auth else ("", "")
        auth = httpx.BasicAuth(user, password) if user and password else None
        self._client = httpx.AsyncClient(
            base_url=base_url or settings_store.station_base_url(),
            timeout=timeout,
            auth=auth,
        )
        self._cache: dict[str, Any] = {}
        # path -> monotonic time a read of it timed out or failed to connect.
        # A failed read is NOT cached as data ({} has to stay a miss so
        # persona_voices can fall back to its last-known-good copy), and so
        # it used to be retried by every reader that rode it: on 2026-11-28
        # 02:43Z the station froze mid auto-playlist rebuild and call setup
        # asked /settings five times, 4.5s apiece, one after another — 22s
        # of the caller's 26s ring. Remembered briefly, so the setup burst
        # pays one timeout, and a station that recovers is read again.
        self._failed: dict[str, float] = {}
        self._authed = bool(auth)
        self._recent = bool(recent_settings)

    # Long enough to cover one call's setup burst, short enough that a
    # station back on its feet is read again within the same call.
    FAILED_READ_MEMORY_SECS = 60.0

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str) -> dict:
        if path in self._cache:
            return self._cache[path]
        failed_at = self._failed.get(path)
        if (failed_at is not None
                and time.monotonic() - failed_at < self.FAILED_READ_MEMORY_SECS):
            return {}
        # The same guard as prime(): only an authed client may adopt another
        # process's /settings, and only a real one. See station_prefetch.
        if path == "/settings" and self._recent and self._authed:
            import station_prefetch

            kept = station_prefetch.recall_settings()
            if kept:
                log.info("station /settings from the last mint's copy — the "
                         "slow read stays off the ringing")
                self._cache[path] = kept
                return kept
        try:
            r = await self._client.get(path)
            if r.status_code == 401:
                log.info(
                    "%s needs admin credentials — set SUBWAVE_ADMIN_USER/PASS to "
                    "mirror the station's own config instead of the local fallback",
                    path,
                )
                return {}
            r.raise_for_status()
            data = r.json()
            if not isinstance(data, dict):      # cached and .get()-ed by every caller
                raise ValueError(f"expected an object, got {type(data).__name__}")
        except Exception as e:
            log.warning("station config read %s failed: %s", path, describe(e))
            self._failed[path] = time.monotonic()
            # The station isn't answering, so an older copy of what the
            # operator CONFIGURED beats none at all: the persona's voice and
            # segments rarely change overnight, and on 2026-11-28 the only
            # copy was ten hours old — past the fresh window — so the call
            # rang through every timeout and still came up on a fallback
            # voice. Only for the worker's own setup, like the fresh copy.
            if path == "/settings" and self._recent and self._authed:
                import station_prefetch

                older = station_prefetch.recall_settings(stale_ok=True)
                if older:
                    log.info("station /settings unreachable — using the last "
                             "copy on record rather than none")
                    self._cache[path] = older
                    return older
            return {}
        self._failed.pop(path, None)
        self._cache[path] = data
        return data

    def prime(self, path: str, payload: dict) -> None:
        """Adopt a response fetched by ANOTHER process as this client's cache.

        The mint-time snapshot prefetch (station_prefetch.py) reads /settings
        in the token server a second or two before the worker would read it
        again; priming it here means persona_voices, persona_skills, voice_for
        and speak_clock — which all deliberately ride the one cached /settings
        read — cost the call no network at all.

        Only a non-empty payload, and only when this client is authed: {} is
        what a failed or unauthenticated read looks like, and caching one
        would stop persona_voices falling back to the last-known-good voices
        exactly when that fallback is the point.
        """
        if self._authed and isinstance(payload, dict) and payload:
            self._cache[path] = payload

    async def settings(self) -> dict:
        """Admin-only, so it needs THIS client to be carrying credentials —
        not merely for some to exist in the store."""
        return await self._get("/settings") if self._authed else {}

    async def persona_skills(self, persona_id: str) -> list[str] | None:
        """The segment slugs assigned to one persona, or None for "all".

        Rides the same cached `/settings` read the voice mirror already warms,
        so on a call this costs no network at all. None is also what an
        unreadable station gives back — the safe answer, because it means "do
        not narrow the catalogue" rather than "this DJ runs nothing".
        """
        station = await self.settings()
        if not station:
            return None
        return _persona_skills_from(station, persona_id)

    async def music_lean(self, persona_id: str) -> str:
        """The on-air DJ's musical leanings, mirrored from the station's own
        persona record so the call DJ leans the same way the booth does.
        Rides the cached `/settings` read; "" when unknown or unset."""
        station = await self.settings()
        if not station:
            return ""
        return _music_lean_from(station, persona_id)

    async def also_speaks(self, persona_id: str) -> list[str]:
        """The other languages this DJ mixes in on air (#1740); [] for one.
        Rides the cached `/settings` read; [] when unknown or unset."""
        station = await self.settings()
        return _also_speaks_from(station, persona_id) if station else []

    async def rescue_voice(self, persona_id: str) -> str:
        """The station's rescue voice for this DJ (#2089); "" when unset.
        Rides the cached `/settings` read."""
        station = await self.settings()
        return _rescue_voice_from(station, persona_id) if station else ""

    async def persona_voices(self) -> dict[str, str]:
        """persona_id -> voice id, mirrored from the station when possible."""
        station = await self.settings()
        if station:
            mapped = _extract_persona_voices(station)
            if mapped:
                _note_mirrored(mapped)
                _remember_voices(mapped)
                return mapped
            log.info(
                "station settings readable but no persona->voice mapping recognised; "
                "using local persona-voices.json"
            )
        else:
            # The station read timed out (observed 2026-08-10: /settings
            # ReadTimeout under load). Reuse the voices last mirrored to disk
            # before falling to the generic first voice — a caller heard the
            # wrong DJ's voice (-Brock1 for Cliff) on exactly this path, and a
            # slightly stale voice map beats the wrong voice entirely.
            recalled = _recall_voices()
            if recalled:
                log.warning("station settings unavailable — reusing the last "
                            "mirrored voices (%d)", len(recalled))
                return recalled

        fallback = _fallback_voices()
        import settings as settings_store

        mode = settings_store.tts_mode()
        key = "local_voice" if mode == "local" else "cloud_voice"
        return {
            pid: entry[key]
            for pid, entry in fallback.items()
            if isinstance(entry, dict) and entry.get(key)
        }

    async def speak_clock(self) -> bool:
        """Whether the station's DJ may name the time of day (djSpeakClock,
        SUB/WAVE 1.8). Mirrored so a station that has gone clockless doesn't
        find the call-in DJ is the one voice still announcing the hour.
        Defaults ON like the station's own coercion: absent, non-boolean,
        unreadable or unauthed all mean the switch effectively doesn't exist.
        """
        settings = await self.settings()

        def find(node):
            if isinstance(node, dict):
                if isinstance(node.get("djSpeakClock"), bool):
                    return node["djSpeakClock"]
                for v in node.values():
                    got = find(v)
                    if got is not None:
                        return got
            elif isinstance(node, list):
                for v in node:
                    got = find(v)
                    if got is not None:
                        return got
            return None

        found = find(settings)
        return True if found is None else found

    async def track_floor(self) -> int:
        """The station's minimum track length in seconds, or 0 for no floor.

        #1582 gave the picker, the discovery tools and the auto.m3u coast a
        length floor; `music/track-floor.ts` names the paths it guards and the
        MANUAL queue is not one of them. So the station refuses a 41-second
        interlude for itself and accepts the same one pushed from here — the
        DJ can only avoid offering it if it knows the number.
        """
        settings = await self.settings()
        values = settings.get("values") if isinstance(settings, dict) else None
        picker = (values or {}).get("picker") if isinstance(values, dict) else None
        floor = (picker or {}).get("minTrackLengthSeconds") \
            if isinstance(picker, dict) else None
        try:
            n = int(floor)
        except (TypeError, ValueError):
            return 0
        return n if 0 < n <= 3600 else 0

    async def crossfade_seconds(self) -> float:
        """How long the station's crossfade runs, or 0 if it cannot be read.

        A record shorter than the fade is mixed through without ever being
        heard — the station booth-logs that for a listener request (#1606) but
        it does not refuse it, and nothing on this side could see it coming.
        The DJ promising a track the transition then eats is the failure this
        exists to prevent.
        """
        settings = await self.settings()
        values = settings.get("values") if isinstance(settings, dict) else None
        raw = (values or {}).get("crossfadeDuration") \
            if isinstance(values, dict) else None
        try:
            n = float(raw)
        except (TypeError, ValueError):
            return 0.0
        return n if 0 < n <= 60 else 0.0

    async def talk_between_tracks_only(self) -> bool:
        """Whether the station holds spoken segments to track boundaries.

        #1562. `broadcast/talk-air.ts` keeps MANUAL triggers exempt by design
        and POST /dj/say is one of them — so with this on, every scheduled
        voice waits for the gap and the call line's own hand-backs and
        announcements become the one voice still ducking over a vocal. Read so
        the DJ at least knows what the room sounds like; holding the line for
        the gap is the other half and is not done here.
        """
        settings = await self.settings()

        def find(node):
            if isinstance(node, dict):
                if isinstance(node.get("djTalkOnlyBetweenTracks"), bool):
                    return node["djTalkOnlyBetweenTracks"]
                for v in node.values():
                    got = find(v)
                    if got is not None:
                        return got
            elif isinstance(node, list):
                for v in node:
                    got = find(v)
                    if got is not None:
                        return got
            return None

        found = find(settings)
        return False if found is None else found

    async def pause_talk_seconds(self, show_id: str) -> int:
        """Past how many seconds THIS show's segments become pause-and-talk
        breaks (#1645, SUB/WAVE 1.15), or 0 when it has not opted in.

        Per-show opt-in (`shows[].pauseTalk`), station-wide threshold
        (`pauseTalkMinSeconds`: default 20, bounds 5-90). It reaches every
        segment this line fires: `skills/_agent.ts` marks a manual run
        eligible and `queue.announce` resolves the placement whether or not
        the trigger was scheduled — so a caller's segment on such a show
        airs after the record ends, not now, and the DJ can only say so if
        it knows the number.
        """
        settings = await self.settings()
        values = settings.get("values") if isinstance(settings, dict) else None
        if not isinstance(values, dict):
            return 0
        want = str(show_id or "")
        shows = values.get("shows") if isinstance(values.get("shows"), list) else []
        show = next((s for s in shows
                     if isinstance(s, dict) and str(s.get("id") or "") == want),
                    None)
        if not want or not show or show.get("pauseTalk") is not True:
            return 0
        try:
            n = int(values.get("pauseTalkMinSeconds"))
        except (TypeError, ValueError):
            return 20
        return n if 5 <= n <= 90 else 20

    async def llm_config(self) -> dict:
        """What model the station itself runs its DJ on, so the call-in agent
        can default to the same thing rather than diverging.

        Needs admin credentials. Without them we report what we can infer and
        say plainly that it's a guess — the sidecar should not silently pretend
        to match the station when it can't actually read the setting.
        """
        result: dict = {"model": None, "baseUrl": None, "source": "unknown"}

        settings = await self.settings()
        if settings:
            model = _find_first(settings, _MODEL_KEYS)
            base = _find_first(settings, _LLM_URL_KEYS)
            if model:
                result.update({"model": model, "baseUrl": base, "source": "station"})
                log.info("station DJ model: %s", model)
                return result
            result["source"] = "station-unreadable"

        return result

    async def voice_source(self) -> dict:
        """Where persona voices are actually coming from, for the settings UI."""
        mirrored: dict[str, str] = {}
        if has_admin():
            station = await self.settings()
            if station:
                mirrored = _extract_persona_voices(station)

        return {
            "adminConfigured": has_admin(),
            "mirroringStation": bool(mirrored),
            "count": len(mirrored),
        }

    async def voice_for(self, persona_id: str) -> str:
        voices = await self.persona_voices()
        if voices.get(persona_id):
            return voices[persona_id]

        import settings as settings_store

        mode = settings_store.tts_mode()
        fallback = _fallback_voices().get("default", {})
        voice = str(fallback.get("local_voice" if mode == "local" else "cloud_voice") or "")
        if voice:
            return voice

        # Fresh deployment, local TTS, no voice configured anywhere: sending
        # an empty voice just 400s on every call. Ask the TTS server what it
        # actually has and use its first voice — a clean install must speak.
        if mode == "local":
            cfg = settings_store.load()
            base = str(cfg.get("tts_base_url") or "").rstrip("/")
            if base:
                # tts_adapter owns the lookup — this was a second copy of it,
                # hardcoded to /v1/audio/voices and OpenAI's response shape,
                # so a backend that lists its voices anywhere else answered
                # "no voices" here while the panel next door listed them fine.
                # It also uses its own client, which is what keeps the
                # station's Basic auth away from the TTS host.
                from tts_adapter import available_voices, resolve_adapter

                ids = await available_voices(
                    base,
                    adapter_path=resolve_adapter(cfg.get("tts_adapter")),
                    mode=mode,
                )
                if ids:
                    log.warning(
                        "no persona voice configured — falling back to the "
                        "TTS server's first voice '%s'; set one in the panel "
                        "or add station admin credentials to mirror voices",
                        ids[0],
                    )
                    return ids[0]
            return ""

        return "alloy"
