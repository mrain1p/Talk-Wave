"""Putting a reviewed soundbite on the air: intro, the caller, the close.

Two backends behind one call, because the operator's stations differ in one
capability and nothing else:

- ``dj-reads``  — the on-air DJ reads the caller's words. Plain admin API
  (/dj/say), works on any deployment, and was clearly audible on every test.
- ``caller-voice`` — the caller's own recording, uploaded to the station as a
  voice drop (POST /dj/drop, SUB/WAVE 1.36) and aired on its VOICE channel:
  heavy duck, levelled by the station (-18 LUFS), at full voice level. Needs
  a station that takes drops and has ffmpeg; GET /dj/drop says which, and
  how long a drop may run. Anything short of that is the DJ reading it, and
  the receipt says so.

Before 1.36 caller-voice went the long way round (2026-08-17, RID 409, heard
by the operator): a tokened URL on our port pushed onto the mixer's
voice_queue over telnet, which needed Talk Wave on the station's docker
network, a public fetch route here, and a sleep to out-wait the mixer's
say.txt poll. The drop retired all three for the studio. The live-call relay
still rides that transport (onair/), unchanged.

What the drop changes for the caller's privacy, said plainly: the clip is
UPLOADED, so it lands on the station's disk and stays there until the
station's hourly voice sweep. Our own copy still dies at send.

Why not the sfx door: the first caller clip aired through it was decoded end
to end and heard by nobody (amplify(0.7) against a 3 dB duck), and the
station's segment director reaches anything in the sfx catalogue — it aired an
uploaded caller clip under an invented caller the same night. The voice
channel has neither problem.

Ordering, because it is the whole trick: /dj/say and /dj/drop share the
station's voice serialiser, and each answers only once its handoff is
written — so awaited intro → drop → action → close stays in that order with
no sleeps and no duration arithmetic. The price is time, not order: the
drop's 200 waits out the intro, and the close's waits out the drop, which is
why both carry timeouts longer than an ordinary action's.

The receipts discipline is deliver.py's: the station's answer is what
happened, and the close the DJ speaks is chosen AFTER the action's real
result — never a promise made before the station answered.
"""

from __future__ import annotations

import asyncio
import logging

from voicemail import review

log = logging.getLogger("callin.voicemail")

# What a pre-1.36 /dj/drop answer would have said, used when a capability
# leaves maxSec out. The local cap sits a second under the station's, because
# the station measures AFTER its own transcode and its 0.8s lead-in: half a
# second let a take 0.3s short of the edge pass here and be refused there,
# after the hand-over intro had already aired (review, 2026-12-13).
DROP_MAX_SECS = 88.5
_DROP_MARGIN = 1.0


def _quote(text: str, limit: int = 420) -> str:
    text = " ".join(str(text or "").split())
    return text[:limit] + ("…" if len(text) > limit else "")


async def _run_staged_tool(station, cfg: dict, action: dict) -> tuple[str, bool]:
    """Replay a staged tool call through the LIVE wrapper — the exact code a
    call runs — re-gated for the caller's tier at send (cfg is already
    permissions_for-resolved by deliver). A permission the operator switched
    off since the preview is refused here, like the takeover re-check above.
    The wrapper notes a clean (kind, detail) to the ledger on success; a
    refusal leaves it empty and its returned sentence carries the reason."""
    from voicemail.preview import build_action_tools

    name = str(action.get("name") or "")
    args = action.get("args") if isinstance(action.get("args"), dict) else {}
    tools, actions = await build_action_tools(cfg, station)
    tool = next((t for t in tools if t.info.name == name), None)
    if tool is None:
        return f"'{name}' is not an action this line allows any more", False
    try:
        out = await tool(**args)
    except Exception as e:                                     # noqa: BLE001
        return f"that action didn't run ({type(e).__name__})", False
    if actions.taken:
        act_kind, detail = actions.taken[-1]
        return (f"{act_kind}: {detail}" if detail else act_kind), True
    # No ledger note = the wrapper refused (the action cap, or the station said
    # no); its sentence carries the reason.
    return str(out).strip().split(".")[0][:160], False


async def _run_action(station, cfg: dict, action: dict) -> tuple[str, bool]:
    """Execute the ONE action the caller approved, exactly as resolved at
    review time. Returns (receipt line, ok)."""
    kind = str((action or {}).get("kind") or "none")
    if kind == "none" or not action:
        return "no action asked for", True
    if kind == "tool":
        return await _run_staged_tool(station, cfg, action)
    if kind == "queue":
        track = dict(action.get("track") or {})
        result = await station.queue_track(track)
        title = str(track.get("title") or "the track")
        artist = str(track.get("artist") or "")
        name = f"{title} — {artist}" if artist else title
        if result.get("ok"):
            return f"queued {name}", True
        return (f"the station refused {name}: "
                f"{result.get('error') or 'no reason given'}"), False
    if kind == "request":
        result = await station.submit_request(str(action.get("text") or ""))
        if result.get("ok", True) and not result.get("error"):
            return "sent as a request", True
        return f"request failed: {result.get('error')}", False
    if kind == "takeover":
        # The switch is read AGAIN at send: settings are re-read per action
        # everywhere else, and a preview minted while takeover was allowed
        # must not execute after the operator turned it off.
        if not cfg.get("allow_takeover"):
            return "takeovers are switched off on this line", False
        result = await station.pin_show(str(action.get("showId") or ""), 60)
        who = str(action.get("who") or action.get("show") or "that show")
        if result.get("ok"):
            return (f"put {who}'s show on air ({action.get('show')}) for the "
                    "next hour — it starts at the end of the current record"),\
                   True
        return (f"the station refused the takeover: "
                f"{result.get('error') or 'no reason given'}"), False
    return f"unknown action '{kind}' — did nothing", False


def _draft_seconds(draft: dict) -> float:
    try:
        return float((draft.get("stats") or {}).get("seconds") or 0)
    except (TypeError, ValueError):
        return 0.0


def _drop_refusal(cap: dict | None, seconds: float) -> str:
    """Why this station cannot air the caller's own voice, in words the
    receipt can carry — '' when it can. voicemail_max_seconds has no ceiling
    of its own, so a long take is a real case, not a theoretical one."""
    if cap is None:
        # None covers an older station AND a refused or unreachable check —
        # a stale password must not read as "upgrade the station".
        return ("the station did not answer the voice-drop check (older than "
                "SUB/WAVE 1.36, admin credentials refused, or unreachable)")
    if not cap.get("available"):
        return ("the station has drops switched off: "
                f"{cap.get('reason') or 'no reason given'}")
    try:
        limit = float(cap.get("maxSec") or DROP_MAX_SECS)
    except (TypeError, ValueError):
        limit = DROP_MAX_SECS
    if seconds > limit - _DROP_MARGIN:
        return (f"the message runs {seconds:.1f}s, over the "
                f"{limit - _DROP_MARGIN:.1f}s a voice drop may run here")
    return ""


def _closing_line(transcript: str, action: dict, act_receipt: str,
                  act_ok: bool) -> str:
    return (
        f"A caller's message just played on air, saying: \"{transcript}\". "
        + (f"You have {act_receipt}. React to the caller warmly and say what "
           "you did, in your own words."
           if action and act_ok else
           f"IMPORTANT: {act_receipt} — do NOT claim it worked. React to the "
           "caller and be honest about that."
           if action else
           "React to the caller warmly, in your own words.")
        + " Two short sentences.")


async def _air_caller_voice(station, cfg: dict, draft: dict, action: dict,
                            transcript: str, say) -> tuple[dict | None, str]:
    """Intro, the caller's own clip as a voice drop, the action, the close.

    Returns (result, note) — result without `lines`, which deliver's `say`
    collects. result None means the drop did not air and the
    caller must fall back to the DJ reading it; note then says why, for the
    receipt. No sleep anywhere: the station's voice serialiser keeps the
    order, and each call answers only once its predecessor's hold is past
    (see the module docstring)."""
    from station import ACTION_TIMEOUT

    draft_id = str(draft.get("id") or "")
    # The clip is read BEFORE the hand-over intro: a draft swept or deleted
    # meanwhile then falls back cleanly, instead of after the DJ has told
    # listeners a recording is about to play (review, 2026-12-13). Our copy
    # goes as soon as it is in memory — the send's "our copy dies at send"
    # holds even while the drop waits its turn on the station's voice queue.
    try:
        audio = await asyncio.to_thread(review.audio_path(draft_id).read_bytes)
    except OSError as e:
        return None, (f"the clip could not be read ({type(e).__name__}) — "
                      "the DJ read it instead")
    review.audio_path(draft_id).unlink(missing_ok=True)
    ok_intro = await say(
        "A listener called in and their recorded message is about to "
        "play on air. In one short sentence, hand over to the caller — "
        "do not summarise what they say.")
    res = await station.dj_drop(audio, filename=f"soundbite-{draft_id}.wav")
    if not res.get("ok"):
        # The intro may already be airing; the honest recovery is the DJ
        # reading the message, not dead air after a hand-over. Never taken on
        # an unconfirmed drop (ok True): that one most likely aired, and a
        # read after it is the caller's message on air twice.
        return None, (f"the station refused the voice drop "
                      f"({res.get('error') or 'no reason given'}) — "
                      "the DJ read it instead")
    unconfirmed = bool(res.get("unconfirmed"))
    try:
        seconds = float(res.get("durationSec"))
    except (TypeError, ValueError):
        seconds = _draft_seconds(draft)
    note = "" if ok_intro else "the intro line failed; the clip aired without one"
    act_receipt, act_ok = await _run_action(station, cfg, action)
    # The close answers once the drop's hold is past — a long message alone
    # outlasts ACTION_TIMEOUT, and a close read as failed is a false receipt.
    ok_close = await say(_closing_line(transcript, action, act_receipt, act_ok),
                         timeout=max(ACTION_TIMEOUT, seconds + 30))
    receipt = (f"aired the caller's own voice (voice drop, {seconds:.1f}s)"
               + (" — the station was slow to confirm" if unconfirmed else "")
               + f"; {act_receipt}")
    if not ok_close:
        receipt += "; the close failed to air"
    return {"ok": act_ok, "backend": "caller-voice",
            "receipt": receipt + (f" [{note}]" if note else "")}, note


async def deliver(station, cfg: dict, draft: dict) -> dict:
    """One reviewed draft, on air, with the DJ around it.

    Returns {ok, backend, receipt, lines} — receipt for the operator's
    records, lines being what the DJ was told to do (not what it said; the
    station's styled mode owns the wording).
    """
    transcript = _quote(draft.get("transcript"))
    action = dict(draft.get("action") or {})
    # Re-gate for the caller's tier at send — the same defence-in-depth the
    # takeover branch already ran, now for every staged tool: a permission the
    # operator switched off since the preview is refused here, not aired. Only
    # the tiered permissions collapse; the backend setting below is
    # untouched.
    import settings as settings_store
    cfg = settings_store.permissions_for(cfg, str(draft.get("tier") or "open"))
    wanted = str(cfg.get("vm_air_backend") or "dj-reads")
    backend = wanted
    note = ""

    if backend == "caller-voice":
        why = _drop_refusal(await station.drop_capability(),
                            _draft_seconds(draft))
        if why:
            # Fail soft, and SAY so — silently downgrading is how an operator
            # spends a week not noticing the station never took a drop.
            backend = "dj-reads"
            note = f"caller-voice unavailable ({why}) — the DJ read it instead"
            log.warning("vm air: %s", note)

    lines: list[str] = []

    async def say(instruction: str, timeout: float | None = None) -> bool:
        lines.append(instruction)
        extra = {"timeout": timeout} if timeout else {}
        result = await station.dj_say(instruction, mode="styled",
                                      kind="callin", **extra)
        if not result.get("ok"):
            log.warning("vm air say failed: %s", result.get("error"))
        return bool(result.get("ok"))

    if backend == "caller-voice":
        aired, note = await _air_caller_voice(station, cfg, draft, action,
                                              transcript, say)
        if aired is not None:
            return {**aired, "lines": lines}
        backend = "dj-reads"
        log.warning("vm air: %s", note)

    # dj-reads — by choice, or as the fallback either failure above took.
    act_receipt, act_ok = await _run_action(station, cfg, action)
    read = (
        f"A listener called in with this message: \"{transcript}\". "
        "Tell the listeners a caller rang in and read the message to them "
        "in your own voice, keeping the caller's meaning exact. "
        + (f"You have {act_receipt} — say what you did."
           if action and act_ok else
           f"IMPORTANT: {act_receipt} — do NOT claim it worked; be honest."
           if action else "")
        + " Keep the whole thing to a few sentences.")
    ok_read = await say(read)
    receipt = ("the DJ read the caller's message; " + act_receipt
               + (f" [{note}]" if note else ""))
    # The booth's voice drops native script before speaking (see
    # station.booth_spoken_text): a message in Korean or Chinese airs as
    # whatever Latin text surrounds it, and a receipt that plainly says "the
    # DJ read the caller's message" would be false about the words that
    # mattered most.
    from station import booth_spoken_text
    if booth_spoken_text(transcript) != transcript:
        receipt += (" [native-script characters in the message do not "
                    "survive the booth's voice — the read aired as the "
                    "Latin remainder]")
    if not ok_read:
        receipt = "the read failed to air; " + receipt
    return {"ok": act_ok and ok_read, "backend": "dj-reads",
            "receipt": receipt, "lines": lines}
