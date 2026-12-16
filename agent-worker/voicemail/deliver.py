"""Where a voicemail message goes, and the proof it went.

One message is one action. The same receipts discipline as a live call: the
station's answer is what happened, never the intention — a delivery that
claims success it cannot show is exactly the failure the tool registry
exists to prevent.
"""

from __future__ import annotations

from jsonstore import StoreUnreadable, write_atomic

import json
import logging
import os
import time
from pathlib import Path

log = logging.getLogger("callin.voicemail")

MESSAGES_PATH = Path(
    os.environ.get("VOICEMAIL_MESSAGES_PATH",
                   Path(__file__).parent.parent.parent / "data" / "voicemail"
                   / "messages.json")
)
# Enough to read back a busy night, small enough that a robot dialling the
# machine all day cannot fill the volume the settings live on.
MAX_MESSAGES = 200


def _read() -> list:
    try:
        with open(MESSAGES_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return []


def held_messages() -> list:
    return _read()


def clear_messages() -> None:
    MESSAGES_PATH.unlink(missing_ok=True)


def hold(text: str, persona_name: str, delivered: str = "hold",
         note: str = "") -> None:
    """Every message lands here, whatever else happened to it — the panel's
    list is the one place the operator can always read the night back, and a
    request that the station then lost would otherwise be gone entirely."""
    entry = {
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "text": str(text)[:2000],
        "dj": str(persona_name or ""),
        "delivered": delivered,
    }
    if note:
        entry["note"] = str(note)[:300]
    messages = _read()
    messages.append(entry)
    messages = messages[-MAX_MESSAGES:]
    # Owner-only, mirroring call/record.py's transcript store: a voicemail is
    # a stranger's private spoken message, and on the Synology target a new
    # file arrives mode 000, so 0700/0600 SETS the mode rather than merely
    # tightening it. 0755/0644 once left the more-exposed copy world-readable
    # on the shared volume (security sitting, 2026-08-28).
    # guard: _read() answers [] for a list it could not read, and appending to
    # that writes one message over two hundred. Losing this one is the smaller
    # loss, and it is said out loud rather than raised into a caller's send.
    try:
        write_atomic(MESSAGES_PATH, messages, file_mode=0o600, dir_mode=0o700,
                     indent=1, guard=True)
    except StoreUnreadable as e:
        log.error("message not held (%s): %.120s", e, entry["text"])


async def _triage(station, cfg: dict, text: str) -> tuple[str, str]:
    """One bounded model read of the message, picking ONE action.

    The operator's design: the machine should be able to tell a song request
    from a shoutout from "do the weather", instead of pushing everything down
    the request pipe. One completion, JSON out, one action in — and anything
    the model gets wrong falls through to hold, which loses nothing.

    Bounded by the caller permissions the way a live call is: an action the
    tiers would not grant an open caller is not available to an anonymous
    message either.
    """
    import json as _json

    from call.providers import build_llm, stream_reply
    from call.tools.registry import mcp_allowlist  # noqa: F401  (documented gate)

    # Requests ride allow_requests, the same master switch the live line and
    # the soundbite studio gate on — a line that takes no requests holds the
    # message rather than pushing it down the request pipe regardless. These
    # are the tier-resolved bools deliver() collapsed for this caller, so a
    # plain truth test is the whole rule: an action the tiers would not grant
    # this caller is not on the list the model gets to pick from.
    allowed = []
    if cfg.get("allow_requests"):
        allowed.append("request")
    if cfg.get("allow_announcements"):
        allowed.append("air")
    if cfg.get("allow_skills"):
        # The station's own gates first (station_config.runnable_skills):
        # `POST /dj/skill` is an operator override, so a segment the operator
        # switched off, or one missing its key, must never be on the list the
        # model picks from — the same rule the live line applies.
        try:
            from station_config import runnable_skills

            skills = [str(s.get("kind") or s.get("name") or "")
                      for s in runnable_skills(await station.list_skills(), None)]
            skills = [s for s in skills if s]
        except Exception:                                     # noqa: BLE001
            skills = []
        if skills:
            allowed.append("skill")
    else:
        skills = []

    llm = build_llm(cfg)
    prompt = (
        "A radio station's answering machine took this message:\n"
        f"  {text[:800]}\n\n"
        "Pick ONE action. Answer with bare JSON only:\n"
        + ('  {"action": "request", "text": "<what to ask the station to '
           'play>"}\n' if "request" in allowed else "")
        + ('  {"action": "air", "text": "<one line for the DJ to read>"}\n'
           if "air" in allowed else "")
        + (('  {"action": "skill", "name": "<one of: '
            + ", ".join(skills[:12]) + '>"}\n') if "skill" in allowed else "")
        + '  {"action": "hold"}  when none of those fit.'
    )
    try:
        from livekit.agents.llm import ChatContext

        chat_ctx = ChatContext()
        chat_ctx.add_message(role="user", content=prompt)
        content, _ = await stream_reply(llm, chat_ctx)
        raw = content.strip()
        raw = raw[raw.index("{"):raw.rindex("}") + 1]
        verdict = _json.loads(raw)
    except Exception as e:                                    # noqa: BLE001
        log.warning("voicemail triage failed (%s) — holding the message", e)
        return "hold", ""
    finally:
        try:
            await llm.aclose()
        except Exception:                                     # noqa: BLE001
            pass

    action = str(verdict.get("action") or "hold").lower()
    if action == "request" and "request" in allowed:
        return "request", str(verdict.get("text") or text)
    if action == "air" and "air" in allowed:
        return "air", str(verdict.get("text") or text)
    if action == "skill" and "skill" in allowed:
        name = str(verdict.get("name") or "")
        if name in skills:
            return "skill", name
    return "hold", ""


async def deliver(station, cfg: dict, text: str, persona_name: str,
                  tier: str = "open") -> str:
    """Send one message where the operator chose. Returns a one-line receipt
    for the log and the panel entry.

    The tier is resolved HERE, not trusted from the caller. Both sibling paths
    resolve at their own call site (air.py, preview.py) and this one did not,
    so on the shipped defaults — allow_announcements and allow_skills are both
    "guest" — an anonymous message reached actions the same stranger is
    refused on the phone: "off" is the only string that fails a `!= "off"`
    test, and "guest" is not it. permissions_for collapses each field to a
    plain bool for THIS caller, which is also why the reads in _triage are
    plain truth tests now: against a resolved cfg, `str(False or "open")` is
    "open" and the old spelling would have failed OPEN. Resolving inside
    means a future caller cannot forget to, and the default is the least
    trusted tier rather than the raw store.
    """
    import settings as settings_store

    cfg = settings_store.permissions_for(cfg, tier)
    mode = str(cfg.get("voicemail_destination") or "hold").lower()
    text = str(text or "").strip()
    if not text:
        return "empty message — nothing delivered"

    if mode == "triage":
        action, payload = await _triage(station, cfg, text)
        if action == "request":
            mode = "request"
            text = payload or text
        elif action == "air":
            mode = "air"
        elif action == "skill":
            try:
                await station.run_skill(payload)
                hold(text, persona_name, delivered="skill",
                     note=f"ran the {payload} segment")
                return f"triaged — ran the {payload} segment"
            except Exception as e:                            # noqa: BLE001
                hold(text, persona_name, note=f"skill {payload} failed: {e}")
                return "triage picked a segment the station refused — held"
        else:
            hold(text, persona_name, note="triage: held")
            return "triaged — held for the operator"

    if mode == "request":
        try:
            result = await station.submit_request(text) or {}
            # The station REFUSES BY RETURNING, not by raising — submit_request
            # hands back {'error': ...} and nothing else happens (the contract
            # test_tools_surface pins). Only the exception was handled here, so
            # a refusal was filed as delivered='request': the day-log said
            # queued, the caller's card said sent, and the operator was never
            # told there was anything left to do. Raised into the except below,
            # which already knows how to hold it.
            why = result.get("error") or (
                "" if result.get("ok", True) else "refused")
            if why:
                raise RuntimeError(str(why))
            note = str(result.get("message") or result.get("status") or "sent")
            hold(text, persona_name, delivered="request", note=note)
            # The cross-call ledger the live line writes for the same action.
            # Without it a caller who left a message queuing a track is told,
            # on ringing back, that nothing was queued — the per-call evasion
            # call/daylog.py was built to kill (Casino night, 2026-08-26).
            #
            # A NEUTRAL label, never `text` (review, 2026-11-15): `text` is
            # the caller's own transcribed message, and the day-log is read
            # back to LATER callers under a no-caller-content contract
            # (call/daylog.py). The live request wrapper has noted a neutral
            # label since the 2026-08-28 security sitting; this path still
            # stored the words — a dedication naming a person among them.
            from call import daylog

            daylog.note("request", "a voicemail song request", tier=tier)
            return f"sent as a request — {note}"
        except Exception as e:                                # noqa: BLE001
            # The station refusing is a real outcome, not a crash: the
            # message is still held so the operator can act on it by hand.
            hold(text, persona_name, delivered="hold",
                 note=f"request failed: {e}")
            log.warning("voicemail request delivery failed: %s", e)
            return "the station refused the request — held for the operator"

    if mode == "air":
        try:
            line = (f"A caller left a message for the booth: {text}"
                    if len(text) < 400 else
                    f"A caller left a message for the booth: {text[:400]}…")
            await station.dj_say(line, mode="styled", kind="voicemail")
            # The booth's voice drops native script before speaking (see
            # station.booth_spoken_text) — a mostly-Korean message airs as
            # its English framing. The receipt and the operator's held copy
            # must not claim words went out that were never heard.
            from station import booth_spoken_text
            scrubbed = booth_spoken_text(text) != text
            hold(text, persona_name, delivered="air",
                 note=("native-script characters do not survive the booth's "
                       "voice — what aired was the Latin remainder"
                       if scrubbed else ""))
            return ("handed to the on-air DJ — though the booth's voice "
                    "drops native-script characters, so what aired was the "
                    "Latin remainder" if scrubbed
                    else "handed to the on-air DJ")
        except Exception as e:                                # noqa: BLE001
            hold(text, persona_name, delivered="hold",
                 note=f"air delivery failed: {e}")
            log.warning("voicemail air delivery failed: %s", e)
            return "the station would not take it — held for the operator"

    hold(text, persona_name)
    return "held for the operator"
