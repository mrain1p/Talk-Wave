"""The text line's door: a WebSocket per chat, gated like the phone.

Browsers cannot set headers on a WebSocket, so the credentials the phone
sends as X-Call-Key arrive here in the FIRST message ({"type": "hello"})
rather than on the request — the gate is the same one, checked one frame
later. Everything else mirrors /token deliberately: The Line outranks the
mode, the guest ladder decides who may use it, and ceilings exist because a
text endpoint that spends LLM money is scriptable with curl in a way a
WebRTC call never was. The station's own text surface took a real raid
(2026-07-28, request-guard.ts) — these gates are that lesson, worn locally.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time

from aiohttp import WSMsgType, web

import settings as settings_store
from api.auth import _guest_check
from api.wire import _auth_key, _caller_key, origin_allowed
from chat.session import SHELF

log = logging.getLogger("callin.chat")

# Fresh chats opened, as timestamps — the global ceiling's ledger, exactly
# _recent_mints' shape in tokens.py: a full day is kept so the daily wallet
# cap has something to count, and the hourly figure is a slice of it.
_recent_opens: list[float] = []
# caller key -> when they last opened a chat. The PER-IP brake the phone has
# (caller_cooldown_secs) and chat lacked: the global ceilings stop a runaway,
# but without this one abuser is never singled out from everyone else. Same
# shape as tokens._caller_last.
_chat_caller_last: dict[str, float] = {}


def _open_refusal(cfg: dict, request: web.Request) -> str | None:
    """Ceilings that apply only to OPENING a fresh chat, not to resuming or
    to sending within one. Kept apart from _refusal (which answers "may this
    caller use the line at all") because a resume must skip these — the cost
    is a new conversation, and resuming spends nothing new here.

    Mirrors _check_usage in tokens.py: per-IP cooldown, global daily wallet,
    global hourly. In-world wording, because a stranger opening a chat should
    read the booth as busy, not be shown a rate-limit code."""
    import time as _time

    now = _time.time()
    _recent_opens[:] = [t for t in _recent_opens if t > now - 86400]
    for k, at in list(_chat_caller_last.items()):
        if now - at > 86400:
            _chat_caller_last.pop(k, None)

    cooldown = int(cfg.get("chat_caller_cooldown_secs") or 0)
    if cooldown > 0:
        last = _chat_caller_last.get(_caller_key(request))
        if last and (now - last) < cooldown:
            wait = int(cooldown - (now - last))
            return f"You've only just been in — give it {wait}s before opening another."

    per_day = int(cfg.get("chats_per_day") or 0)
    if per_day > 0 and len(_recent_opens) >= per_day:
        return ("The text line has had a lot of attention today. "
                "Try again tomorrow.")

    per_hour = int(cfg.get("chats_per_hour") or 0)
    this_hour = sum(1 for t in _recent_opens if t > now - 3600)
    if per_hour > 0 and this_hour >= per_hour:
        return "The text line has been busy this hour — try again a little later."
    return None


def _refusal(cfg: dict, request: web.Request, key: str) -> str | None:
    """A caller-facing reason the text line is closed, or None to allow.
    Same in-world register as _check_usage: nobody is told about rate
    limits, they are told the booth is busy."""
    if not cfg.get("chat_enabled"):
        return "The booth doesn't have a text line."
    if cfg.get("calls_paused"):
        # The kill switch is the LINE; the modes hang off it. A paused line
        # that still chatted would make the dashboard's one big switch a lie
        # — the same hierarchy voicemail learned.
        return "The booth isn't taking anything at the moment — the line's closed for now."
    # The guest-code lockout keys on the unspoofable socket peer, like the
    # phone's — see wire._auth_key.
    reason = _guest_check(key, _auth_key(request))
    if reason:
        return reason
    if not settings_store.tier_reaches(cfg.get("allow_chat"), _tier_for(key)):
        return "The booth doesn't take texts on this line."
    return None


def _tier_for(key: str) -> str:
    """caller_tier reads headers; the WS key arrives in-band, so the same
    question is asked of the key directly — through the SAME resolver. This
    used to be a private copy that skipped the guest_door rule, which made one
    code-holder 'open' on the phone and 'guest' on the text line."""
    from api.auth import tier_for_key

    return tier_for_key(key)


async def _relay(ws: web.WebSocketResponse, chat, make_coro) -> None:
    """Run one DJ turn under the chat's lock, relaying its streamed events to
    the socket. `make_coro(put)` is the coroutine that produces the turn
    (a reply or the opening greeting); it pushes {"type": ...} dicts through
    `put`, and finishing with the queue drained is the end of the turn.

    The turn's task is cancelled on any exit — including a wait_for timeout one
    level up — so a stalled model does not keep typing into a transcript after
    the caller has been told the line gave up.
    """
    events: asyncio.Queue = asyncio.Queue()
    async with chat.lock:
        task = asyncio.create_task(make_coro(events.put_nowait))
        try:
            while True:
                getter = asyncio.create_task(events.get())
                await asyncio.wait({task, getter},
                                   return_when=asyncio.FIRST_COMPLETED)
                if getter.done():
                    await ws.send_json(getter.result())
                else:
                    getter.cancel()
                if task.done() and events.empty():
                    err = task.exception()
                    if err:
                        # The same promise the phone makes: a model outage is
                        # never silence.
                        log.warning("chat %s turn failed: %s", chat.id, err)
                        # And write the REAL reason down where the operator
                        # can read it. A provider that rejects our requests
                        # used to be completely invisible from the panel: the
                        # caller saw "line dropped a beat", the operator saw a
                        # normal-looking chat, and the 400 explaining it lived
                        # only in a container log with LOG_TO_FILE off. That
                        # is how the Gemini thought_signature failure survived
                        # long enough to be reported as "the DJ is being
                        # weird" instead of as an outage. A call already does
                        # this via attach_error_recovery; chat now matches.
                        chat.problems.append(
                            f"the DJ's brain returned an error: "
                            f"{type(err).__name__}: {err}")
                        await ws.send_json(
                            {"type": "done",
                             "text": "Line dropped a beat there — say that "
                                     "again for me?"})
                    break
        finally:
            if not task.done():
                task.cancel()
                # Wait for the cancel to LAND, briefly. A turn cut off inside
                # a tool writes that tool's line into the record on its way
                # out (ChatSession._run_tool), and _run_turn reads what was
                # interrupted to choose what to tell the caller. Unawaited,
                # both happened after the caller had already been answered.
                await asyncio.wait([task], timeout=1.0)


SLOW_STATION = ("The station is being slow to answer, so that may still have gone "
                "through. Give it a moment before asking again.")


async def _run_turn(ws: web.WebSocketResponse, chat, make_coro, cfg: dict) -> None:
    """One DJ turn with the caller-facing dressing: a typing cue first so the
    booth is visibly composing, and a hard reply timeout so a model that never
    answers cannot leave the caller watching a dot spin forever."""
    await ws.send_json({"type": "typing"})
    timeout = float(cfg.get("chat_reply_timeout_secs") or 0)
    try:
        if timeout > 0:
            await asyncio.wait_for(_relay(ws, chat, make_coro), timeout)
        else:
            await _relay(ws, chat, make_coro)
    except asyncio.TimeoutError:
        # WHICH kind of slow. The reply timeout and a station write's own
        # timeout are both 45s by default, so on a stalled station this fires
        # first, mid-POST: the station may well have queued, skipped or pinned.
        # "Give me another go" then sent the same thing twice, and the first
        # one left no line anywhere (review, 2026-12-16). A model that is
        # merely slow keeps the old sentence.
        cut, chat.cut_off = getattr(chat, "cut_off", ""), ""
        log.warning("chat %s turn timed out after %ss%s", chat.id, timeout,
                    f" inside {cut}" if cut else "")
        await ws.send_json(
            {"type": "done",
             "text": (SLOW_STATION if cut else
                      "Still digging for that one — give me another go in a "
                      "moment?")})


async def _run_noted_turn(ws: web.WebSocketResponse, chat, text: str,
                          cfg: dict) -> None:
    """One caller message's turn, and word to the card when the DJ ACTED in
    it (a queue, a skip): Up next is about to move and nothing from the
    station will say so, so /live's quick window opens (2026-11-27)."""
    acted = int(getattr(chat.actions, "count", 0) or 0)
    await _run_turn(ws, chat, lambda put: chat.ask(text, put), cfg)
    if int(getattr(chat.actions, "count", 0) or 0) > acted:
        from api.live_cache import expect_queue_change

        expect_queue_change(time.time())


# How long an un-authenticated socket may sit before its first `hello`.
# A WS handshake is accepted before any auth, and the reprompt timer only
# arms once a chat exists — so a peer that connects and never says hello held
# a socket and task indefinitely, and nothing capped how many (0.10.57
# review). This bounds the pre-auth window; a real client sends hello at once.
_PREAUTH_SECS = 20.0
_UNANSWERED_MAX = 40        # sockets open that have not passed the gate yet


class _Unanswered:
    """One socket that has not said hello yet.

    It costs nothing to open and was easy to keep: the leash restarted with every frame,
    so junk every 19 seconds held one for good, and nothing counted them (2026-12-16
    security review). The leash is a deadline from the moment the socket opened, and the
    sockets still on it are counted."""

    open_now = 0

    def __init__(self):
        self.waiting = True
        self.hello_by = asyncio.get_running_loop().time() + _PREAUTH_SECS
        _Unanswered.open_now += 1

    def leash(self, chat) -> float:
        """Seconds this socket may still wait for its hello; 0 once it has a chat."""
        if chat is not None:
            self.leave()
            return 0
        return max(0.01, self.hello_by - asyncio.get_running_loop().time())

    def leave(self) -> None:
        if self.waiting:
            self.waiting = False
            _Unanswered.open_now -= 1


def _refuse_socket(request: web.Request) -> web.Response | None:
    if not origin_allowed(request):
        return web.Response(status=403, text="origin not allowed")
    if _Unanswered.open_now >= _UNANSWERED_MAX:
        return web.Response(status=503, text="the text line is busy")
    return None

#: The ceiling on idle nudges in ONE chat. The old shape was once per
#: silence, re-armed by every caller message — a long exchange filled with
#: scenery that read as the DJ double-texting (brain review, 2026-08-31).
_NUDGE_MAX_PER_CHAT = 2


async def handle_chat_ws(request: web.Request) -> web.WebSocketResponse:
    # A WebSocket handshake is not subject to CORS, so without this the chat
    # line — which spends model budget per turn — was drivable from any
    # origin that /token would refuse. Reject before upgrading.
    refusal = _refuse_socket(request)
    if refusal:
        return refusal

    ws = web.WebSocketResponse(heartbeat=30)
    await ws.prepare(request)
    slot = _Unanswered()

    cfg = settings_store.load()
    SHELF.sweep(cfg)

    chat = None
    nudges_sent = 0
    caller_spoke = False
    try:
        while True:
            # Until a chat exists (the caller has said hello and passed the
            # gate), the socket lives on a short leash — no authenticated
            # conversation to keep it open.
            preauth = slot.leash(chat)
            # When the ball is in the CALLER's court, wait only so long before
            # the DJ nudges — a text line that sits silent after its own last
            # message feels dead and turn-based (operator's ask). On by
            # default; the switch and interval are settings. Capped PER CHAT,
            # not per silence: the old once-per-silence reset re-armed on
            # every caller message, and a long exchange filled with scenery
            # that read as the DJ double-texting (brain review, 2026-08-31).
            # Never while a turn is mid-flight, never while the DJ itself
            # OWES an action (a promise no tool backed — the ball is not in
            # the caller's court, and cheery scenery typed over an unmet
            # promise is the worst look this line has), and not until the
            # caller has actually said something.
            reprompt = (
                float(cfg.get("chat_reprompt_secs") or 0)
                if cfg.get("chat_reprompt", True) and chat is not None
                and caller_spoke and nudges_sent < _NUDGE_MAX_PER_CHAT
                and not chat.lock.locked()
                and not getattr(chat, "owes_action", False)
                else 0
            )
            # The pre-auth leash wins when there's no chat yet; otherwise the
            # reprompt timer (or an untimed wait) governs.
            wait = preauth if chat is None else reprompt
            try:
                msg = (await ws.receive(timeout=wait) if wait > 0
                       else await ws.receive())
            except asyncio.TimeoutError:
                if chat is None:
                    break               # never authenticated — drop the socket
                nudges_sent += 1
                if not chat.lock.locked():
                    await _run_turn(ws, chat, lambda put: chat.nudge(cfg, put), cfg)  # noqa: B023 - awaited before the loop rebinds
                continue
            if msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING,
                            WSMsgType.CLOSED, WSMsgType.ERROR):
                break
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                # dict(): an array or a string raises here instead of at
                # body.get below, which took the whole socket down.
                body = dict(json.loads(msg.data))
            except Exception:                                  # noqa: BLE001
                continue
            kind = str(body.get("type") or "")

            if kind == "hello":
                cfg = settings_store.load()
                key = str(body.get("key") or "")
                refusal = _refusal(cfg, request, key)
                if refusal:
                    await ws.send_json({"type": "refused", "error": refusal})
                    break
                tier = _tier_for(key)
                # Only at the tier it was opened at (see ChatShelf.resumable).
                wanted = SHELF.resumable(str(body.get("chat") or ""), tier)
                is_fresh = wanted not in SHELF.chats
                # Only a FRESH open faces the ceilings — resuming an existing
                # conversation costs nothing new and must not be rate-limited
                # out of the caller's own chat.
                if is_fresh:
                    over = _open_refusal(cfg, request)
                    if over:
                        await ws.send_json({"type": "refused", "error": over})
                        break
                chat = SHELF.get_or_open(wanted, tier, cfg)
                if chat is None:
                    await ws.send_json({"type": "refused", "error":
                                        "The booth's text lines are all "
                                        "tied up — give it a minute."})
                    break
                if is_fresh:
                    now = time.time()
                    _recent_opens.append(now)
                    _chat_caller_last[_caller_key(request)] = now
                    log.info("chat %s opened (%s, %d open)", chat.id,
                             chat.tier, len(SHELF.chats))
                # The transcript rides back so a resumed chat repaints what
                # was already said instead of starting visually blank.
                await ws.send_json({"type": "ready", "chat": chat.id,
                                    "dj": chat.persona_name,
                                    "turns": [{"who": w, "text": t}
                                              for w, t in chat.turns[-40:]]})
                # A FRESH chat gets the booth's opening line — the text line
                # answering with silence until the caller types reads as
                # broken. A resumed chat does not: its opener is already in the
                # replayed transcript above.
                if is_fresh and str(cfg.get("chat_greeting_mode") or "off") != "off":
                    await _run_turn(ws, chat,
                                    lambda put: chat.greet(cfg, put), cfg)  # noqa: B023 - awaited before the loop rebinds
                continue

            if kind == "bye" and chat is not None:
                # The caller ended it deliberately — write the record now and
                # drop the chat, rather than leaving it for the idle sweep.
                # The id stops resuming, which is what the widget's End does:
                # a fresh open after this is a new conversation.
                chat.write_record("the caller ended the chat")
                # SHELF.close, not a pop: the chat owns an LLM client and its
                # httpx pool, and popping it left the only path that closes
                # one (the sweep) holding nothing.
                SHELF.close(chat.id)
                log.info("chat %s ended by the caller (%d msgs)", chat.id,
                         chat.messages)
                await ws.send_json({"type": "ended"})
                break

            if kind == "msg" and chat is not None:
                text = str(body.get("text") or "").strip()[:2000]
                if not text:
                    continue
                # They typed — from here on a nudge is allowed at all (it
                # never fires before the caller's first message). The count
                # deliberately does NOT reset: the cap is per chat.
                caller_spoke = True
                # The flood brake, per chat (on chat.msg_times, so it survives
                # a reconnect): a human types a handful of messages a minute;
                # a script does not.
                now = time.time()
                chat.msg_times[:] = [t for t in chat.msg_times if t > now - 60]
                if len(chat.msg_times) >= int(cfg.get("chat_msgs_per_minute") or 10):
                    await ws.send_json({"type": "refused", "error":
                                        "Easy on the keys — give it a "
                                        "breath and try again."})
                    continue
                chat.msg_times.append(now)
                if chat.lock.locked():
                    await ws.send_json({"type": "refused", "error":
                                        "One at a time — the DJ is still "
                                        "answering the last one."})
                    continue
                # Stream the reply as it happens, wrapped in the typing cue and
                # the reply timeout — see _run_turn.
                await _run_noted_turn(ws, chat, text, cfg)

                # The hard ceilings live in ChatShelf.sweep, which holds no
                # reference to this socket — so one long-held connection blew
                # past chat_max_messages / chat_max_minutes and kept spending
                # forever, the exact scriptable-curl abuse the ceilings exist
                # to stop (top-down review, 2026-08-28). Enforce them here,
                # after the turn, and tear the socket down like a `bye`.
                msg_cap = int(cfg.get("chat_max_messages") or 0)
                age_cap = 60 * int(cfg.get("chat_max_minutes") or 0)
                if ((msg_cap and chat.messages >= msg_cap)
                        or (age_cap and time.time() - chat.started > age_cap)):
                    chat.write_record("the chat reached its limit")
                    SHELF.close(chat.id)                  # same leak as `bye`
                    log.info("chat %s hit its ceiling (%d msgs) — closing",
                             chat.id, chat.messages)
                    await ws.send_json(
                        {"type": "ended",
                         "text": "That's a good long chat — I'll let the line "
                                 "go here. Open a fresh one any time."})
                    break
    finally:
        slot.leave()
        SHELF.sweep(settings_store.load())
    return ws
