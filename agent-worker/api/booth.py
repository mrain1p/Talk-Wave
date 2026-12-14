"""Which record the DJ's booth note is about."""
from __future__ import annotations

import re as _re

_QUOTES = str.maketrans({"\u201c": '"', "\u201d": '"', "\u2018": "'", "\u2019": "'"})


def _booth_about(booth: dict | None, track: dict, up_next: list,
                 just_played: list) -> dict | None:
    """WHICH RECORD the booth note is about, so the player can put the note
    under that record instead of in a box of its own. The note is the DJ's
    comment on a pick, and a pick is usually not the record on air: it is the
    one coming up, or the one that just finished. In its own box it read as a
    comment on the wrong song ("Lovely" playing over a note about "Head Over
    Heels", operator's phone, 2026-12-14). The station's feed does not say
    which record a note belongs to, but a pick opens with the title in
    quotes, so the title is looked for in the words: on air first, then the
    queue, then the history. `body` is the note without that opening, which
    would only repeat the row it now sits under. No match adds nothing, and
    the player shows the note at the head of the list."""
    if not booth or not booth.get("text"):
        return booth
    text = booth["text"]
    flat = text.translate(_QUOTES).casefold()
    rows = ([("now", track)] + [("next", r) for r in up_next]
            + [("played", r) for r in just_played])
    for where, row in rows:
        title = str((row or {}).get("title") or "").strip()
        if not title:
            continue
        needle = title.translate(_QUOTES).casefold()
        quoted = '"' + needle + '"'
        # A short title has to be the quoted one: "Home" or "Blue" turns up
        # in ordinary sentences about other records.
        if quoted not in flat and not (len(needle) >= 12 and needle in flat):
            continue
        out = dict(booth)
        out["about"] = {"where": where, "title": title,
                        "artist": (row.get("artist") or None)}
        if flat.startswith(quoted):
            rest = text[len(title) + 2:]
            cut = _re.match(r"\s*(?:by\s+[^\u2014\u2013]{1,80}?)?\s*[\u2014\u2013-]\s*", rest)
            body = rest[cut.end():].strip() if cut else ""
            if body:
                out["body"] = body[0].upper() + body[1:]
        return out
    return booth
