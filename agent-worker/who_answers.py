"""Who answers: the one place the operator's "Who answers" setting is applied.

The setting pinned phone calls and nothing else. The text line, the answering machine and
the card each asked the station who was live for themselves, so an operator who pinned one
DJ got that DJ on the phone and whoever was on air everywhere else: the card promised one
voice and the call delivered another (2026-12-16 review; the operator's ruling was "yes,
everywhere"). Every door resolves through here now, so the setting cannot reach one and
miss the next.

A PIN holds everywhere. A ROLL is per conversation: a call and a text chat each roll once
and keep who they got. The card and the answering machine pass roll=False and stay with
the live DJ, because neither has a conversation to roll for: the card is one cached answer
shown to every caller, and voicemail's greeting is rendered by the web process and its
recording taken by the worker, which would each roll a different DJ for the same message.

Open Lines is not a door: it is the station's own DJ speaking on air, and stays live.
"""

from __future__ import annotations

import logging
import random

from settings_schema import RANDOM_PERSONA

log = logging.getLogger("callin.station")


def pick(cfg: dict, personas: list, *, roll: bool = True) -> dict | None:
    """The roster's DJ the setting names, or None for "whoever is live".

    None is also the answer for a pin the roster no longer has: a DJ removed on the
    station must not leave the line answering as nobody.
    """
    override = str((cfg or {}).get("persona_override") or "").strip()
    if not override:
        return None
    roster = {p.get("id"): p for p in personas or [] if isinstance(p, dict) and p.get("id")}
    if override == RANDOM_PERSONA:
        if not (roll and roster):
            return None
        chosen = roster[random.choice(list(roster))]
        log.info("persona rolled: %s (%s)", chosen.get("name"), chosen.get("id"))
    elif override in roster:
        chosen = roster[override]
        log.info("persona pinned by settings: %s", override)
    else:
        return None
    # A roster entry is the station's own record and may lack what the live read always
    # carries; the card indexes these three by name.
    return {"name": "the DJ", "soul": "", "tagline": "", **chosen}


async def resolve(station, cfg: dict, *, roll: bool = True) -> dict:
    """The persona this door answers as. Never raises past the live read's own behaviour:
    a roster that cannot be fetched falls back to who is on air."""
    override = str((cfg or {}).get("persona_override") or "").strip()
    if override and (roll or override != RANDOM_PERSONA):
        try:
            chosen = pick(cfg, await station.personas(), roll=roll)
        except Exception as e:                                    # noqa: BLE001
            log.warning("could not read the roster for the pinned DJ (%s); "
                        "answering as whoever is live", e)
            chosen = None
        if chosen:
            return chosen
    return await station.resolve_live_persona()
