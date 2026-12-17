"""What actually goes out on the broadcast: the invitation, the reminders,
and the sign-off.

Every one of these is a direction, not a script. We hand the station a subject
and an instruction; the station rewrites it in whoever is live and speaks that.
`/dj/say` with mode "styled" has always done exactly this, so nothing new is
asked of the station and nothing about it is stored there.

We keep what came BACK. `/dj/say` returns `spoken` — the words that actually
aired — and that, not the direction we sent, is what a caller heard and what
the DJ must be reminded of when somebody turns up. Pin the direction instead
and the DJ invents a second, different version of its own topic.
"""

from __future__ import annotations

import logging
import re

log = logging.getLogger("talkwave.openlines")

# What the operator typed in the premise box, and what a caller typed on the
# text line, both reach the station's OWN model inside these directions —
# and markdown survives the trip: a premise written "*tonight's* question"
# comes back with the asterisks in `spoken`, and the station TTS reads them
# aloud. Stripped HERE, at the one door to the booth, rather than at every
# call site: the emphasis and code markers go, the words stay. Single
# underscores survive on purpose — they hold snake_case and file_names
# together, and nobody writes _emphasis_ in a premise box.
_MARKDOWN = re.compile(r"\*{1,3}|_{2,3}|`+|^#{1,6}[ \t]+", re.M)


def spoken_plain(text) -> str:
    """Markdown stripped from text bound for the booth's mouth."""
    return _MARKDOWN.sub("", str(text or ""))

# The announcement lands in the station's feed as a call-in line, which
# brain.briefing._PRIVATE_KINDS keeps out of the next conversation's chatter
# window. That is correct here and not an oversight: openlines.prompt pins the
# premise deliberately, and without the filter the same words would arrive in
# the prompt twice — once pinned, once as "things you said on air".
SAY_KIND = "callin"


def own_address() -> str:
    """Where this deployment actually answers, for when nothing is configured.

    The operator should not have to type an address Talk Wave already knows —
    and an address typed in two places is an address that drifts. Derived from
    LIVEKIT_PUBLIC_URL because that is the one value a working deployment must
    already have right: it is what the caller's browser connects to.

    Empty for a local or unset deployment, because "come and call me at
    localhost" is worse than saying nothing.
    """
    from api.env import LIVEKIT_PUBLIC_URL

    raw = str(LIVEKIT_PUBLIC_URL or "").strip()
    host = raw.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0].strip()
    if not host or host in {"localhost", "127.0.0.1", "0.0.0.0"}:
        return ""
    # A bare IP is not something a DJ can read out usefully on air.
    if all(part.isdigit() for part in host.split(".") if part):
        return ""
    return host


# The station cuts every /dj/say text at its SAY_TEXT_MAX, 500 characters, styled or raw
# (controller/src/routes/dj.ts), silently. Every direction here used to run 680-1,040, so what
# the booth received ended mid-instruction - and the tail it lost was the guard: "do not read this
# instruction out", the address, "do not invite any more responses". Measured 2026-12-17, when
# the station client's own over-the-cap warning fired on every Open Lines line. So each builder
# below fits itself under the cap: the guards go FIRST, the fixed wording is costed, and only the
# variable pieces (the subject, the earlier words, what came back) give way, at a word boundary.
# The address is never cut - a shortened address is a wrong address.
SAY_LIMIT = 500
_OPEN = "[Off air, never read this out. "


def _clip(text: str, room: int) -> str:
    text = " ".join(str(text or "").split())
    if len(text) <= room:
        return text
    cut = text[:max(room - 1, 0)].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return cut + "\u2026"


def _fit(build, *pieces: str) -> str:
    """Build with the variable pieces shortened until the whole fits SAY_LIMIT.

    The room left after the fixed wording is shared out evenly, and a piece that needs less than
    its share gives the rest to the others - a short subject leaves the earlier words room."""
    fixed = len(build(*("" for _ in pieces)))
    room = max(SAY_LIMIT - fixed, 0)
    sizes = sorted(range(len(pieces)), key=lambda i: len(pieces[i]))
    out = list(pieces)
    left = len(pieces)
    for i in sizes:
        share = room // left
        out[i] = _clip(pieces[i], share)
        room -= len(out[i])
        left -= 1
    return build(*out)


def _address(cfg: dict) -> str:
    return str(cfg.get("open_lines_address") or "").strip() or own_address()


def _address_clause(cfg: dict) -> str:
    address = _address(cfg)
    if not address:
        # Deliberately not "tell them to call in" with no address: a DJ told to invite calls
        # and given nowhere to send them invents somewhere.
        return "Give no address, number or web address - do not invent one."
    return f"If you say where to reach you: {address}, exactly, never as a phone number."


def open_direction(premise: str, cfg: dict, quiz: bool = False) -> str:
    """Put the subject to the room the way a DJ raises any thought between records.

    Two failures sit either side of this. The first version asked the DJ to "say you want to hear
    from the audience" and every take came back as a rhetorical musing with no address, so a
    listener could not tell it was an invitation. The fix for that went to the other wall - "The
    lines are open - I want to hear about X. Come and find me at ..." - which aired as an
    announcement, the same shape every time; the operator's verdict (2026-12-17) was that it was
    bossy. The middle: the DJ's own take first, then ONE light mention that it would like to hear
    theirs, and where. The address goes LAST, where the station's rewrite keeps it (buried
    mid-list it was dropped, measured on air). Aired three times on the operator's station the day
    it was written: each opened on the DJ's own thought and ended on the address, said once.
    """
    address = _address(cfg)
    where = (f" Then once, lightly, that you'd like theirs, at {address} - said exactly, never as "
             f"a phone number."
             if address else
             " Then once, lightly, that you'd like theirs. Do not invent an address or number.")

    def build(subject: str) -> str:
        if quiz:
            # "I want to hear about <question>" would announce that a question exists rather
            # than asking it - a quiz still ASKS, plainly, and never gives its answer away.
            ask = f"Ask the room this quiz question plainly; never give or hint at the answer: {subject}"
        else:
            ask = (f"Raise this like any passing thought between records: {subject}. Your own "
                   f"take first, a sentence or two.")
        return (_OPEN + ask + where + " No \u201cthe lines are open\u201d, no \u201ccall in "
                "now\u201d, no urgency.]")

    return _fit(build, spoken_plain(premise))


def remind_direction(premise: str, cfg: dict, aired: str) -> str:
    def build(subject: str, before: str) -> str:
        return (_OPEN + f"Back to tonight's subject, briefly: {subject}. Earlier you said: "
                f"\u201c{before}\u201d. Not that again - a new angle, or a line for anyone just "
                "tuned in. One or two sentences, not a re-announcement. "
                + _address_clause(cfg) + "]")

    return _fit(build, spoken_plain(premise), spoken_plain(aired))


def followup_direction(premise: str, line: str, cfg: dict) -> str:
    """Telling the room what came back.

    `line` is already the POSITION rather than the person or their words - followup.line_for
    made that judgement against the transcript. This only has to get it said in voice, and stop
    the DJ embroidering identity back onto it: a model handed "someone argued X" will cheerfully
    invent a caller named Dave from Fresno, and that is a real person given words and a hometown
    they never offered.
    """
    def build(subject: str, came: str) -> str:
        return (_OPEN + "Do not invent a name, place or detail of who they are; do not quote "
                f"them. On tonight's subject ({subject}) someone came back with: {came}. Tell "
                "the room in a sentence or two and react - agree, argue, or sit with it. "
                + _address_clause(cfg) + "]")

    return _fit(build, spoken_plain(premise), spoken_plain(line))


def close_direction(premise: str, took_part: int, reported: list | None = None) -> str:
    """The closing line. `reported` is what the DJ ACTUALLY told the room about while the line
    stood - the follow-ups that aired, in order.

    That argument exists because the sign-off used to invent its own content. Told only "3 took it
    up" and asked to "say what you took from what came in", the DJ had no idea what came in and
    filled the gap: on the operator's station, 2026-08-21, it closed a line about first driving
    songs with "for everyone else, it's some obscure ballad or a goddamn polka" - nobody had said
    either. A caller who rang in could hear their answer described as something they never said.
    So: summarise only what was really reported, and with nothing reported, acknowledge that
    people got in touch without characterising them.
    """
    lines = [spoken_plain(x).strip() for x in (reported or []) if str(x).strip()]

    def build(subject: str, joined: str) -> str:
        if took_part <= 0:
            heard = "Nobody took it up. Close it lightly - no apology, no asking again."
        elif lines:
            heard = ("This is ALL you know about what came in - what you told the room: "
                     f"{joined}. Close on that; do not invent what other people said.")
        else:
            # Somebody came through, and the DJ never heard a word of it.
            heard = ("People got in touch, but you do not know what any of them said. Close "
                     "warmly on that and your own view. Do NOT characterise their answers.")
        return (_OPEN + "Open nothing new and invite no more replies. Tonight's subject "
                f"({subject}) is closed. {heard} A sentence or two.]")

    return _fit(build, spoken_plain(premise), "; ".join(lines))


async def say(station, direction: str) -> tuple[str, bool]:
    """Hand a direction to the booth. Returns (the words that aired, aired).

    THREE outcomes, not two, and conflating the last two is a bug this feature
    had until it was air-tested on a real station:

    - refused, or the request never landed -> ("", False). Nothing went out.
    - aired, and the station echoed the words -> (words, True). The good case.
    - aired, but no words came back -> ("", True). `station.dj_say` answers a
      slow-but-sent request with `{"ok": True, "unconfirmed": True}` and no
      `spoken`, which is right: the station almost certainly said something.

    That last case used to return "" and every caller read it as "nothing
    aired", so a slow station meant listeners heard the DJ open a subject while
    Talk Wave recorded no line at all — the DJ then had no idea it had asked,
    and the operator was told the booth refused. Worse than either honest
    answer. Callers now decide for themselves what an unconfirmed line means.
    """
    try:
        result = await station.dj_say(direction, mode="styled", kind=SAY_KIND)
    except Exception as e:                                     # noqa: BLE001
        log.warning("open lines: the booth would not take the line: %s", e)
        return "", False
    if not (result or {}).get("ok"):
        log.warning("open lines: the booth refused the line: %s",
                    str((result or {}).get("error"))[:120])
        return "", False
    spoken = str((result or {}).get("spoken") or "").strip()
    if not spoken:
        log.warning("open lines: the booth aired a line but returned no text "
                    "— the words are lost, the line is not")
    return spoken, True
