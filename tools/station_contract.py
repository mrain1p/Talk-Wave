"""Read the real station and say whether it still answers the way Talk Wave reads it.

Every read in station.py is best-effort on purpose: a station mid-restart must still let a
call connect, so a 404, a null or a field that moved all come back as an empty answer rather
than an error. That is right for a call and wrong for knowing: when SUB/WAVE 1.21 moved the
booth log to /debug/dj-log, the on-air guard read the missing key as a quiet booth for weeks,
and nothing failed. The suite cannot see this (it never touches the network, by rule), and
tools/upstream_drift.py reads the station's SOURCE, not a running station. This reads the
running one, through Talk Wave's own client, and names every field that is not there.

Read-only: it calls only GET-backed reads on StationClient, never a write. Run it where the
station is reachable with Talk Wave's settings, which is the deployed web container:

    ssh <nas> 'docker exec -i -w /app talkwave-web python -' < tools/station_contract.py

or from a checkout whose .env points at the station:

    cd agent-worker && ../.venv/Scripts/python.exe ../tools/station_contract.py

Exit 0 when every read answers with every field below, 1 when anything is missing, 2 when
the station could not be reached at all. CONTRACT names only fields Talk Wave reads:
TestTheStationContractNamesOnlyWhatWeRead (tests/test_release_path.py) holds that.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

# StationClient method -> the field paths Talk Wave reads from its answer. A path is dotted;
# "[]" means "the first item of this list", so a list that is empty on the day says nothing
# about its items (reported as unchecked, not as a breach).
CONTRACT: dict[str, list[str]] = {
    "health": ["status"],
    "now_playing": [
        "nowPlaying.title", "nowPlaying.artist", "nowPlaying.album",
        "nowPlaying.subsonic_id", "nowPlaying.duration",
        "context.weather", "context.activeShow",
        "dj.name", "dj.avatar",
        "listeners.current",
    ],
    "live_dj": ["name", "tagline", "avatar"],
    "state": [
        "current.title", "current.artist", "current.subsonic_id",
        "current.startedAt", "current.duration",
        "upcoming", "history", "mic.state", "requests.open", "lyrics.enabled",
    ],
    "schedule": ["shows", "schedule", "personas"],
    "session_feed": ["messages", "messages.[].role", "messages.[].text"],
    "themes": ["active", "themes"],
    "personas": ["[].id", "[].name", "[].avatar"],
}

# Reads whose ANSWER is the contract: None means the route is gone (dj_log returns None for a
# station without the booth log, which is the 1.21 failure this tool exists for).
MUST_ANSWER = ("dj_log",)

MISSING = object()


def lookup(value, path: str):
    for part in path.split("."):
        if part == "[]":
            if not isinstance(value, list):
                return MISSING
            if not value:
                return None          # nothing to inspect today
            value = value[0]
        elif isinstance(value, dict) and part in value:
            value = value[part]
        else:
            return MISSING
    return value


async def check() -> int:
    # Piped into a container's python over stdin there is no __file__.
    here = Path(globals().get("__file__") or ".").resolve().parent
    for where in (Path.cwd(), here.parent / "agent-worker", Path("/app")):
        if (where / "station.py").is_file():
            sys.path.insert(0, str(where))
            break
    import station

    client = station.StationClient()
    breaches: list[str] = []
    unchecked: list[str] = []
    try:
        if not await client.health():
            print("station unreachable: /health gave nothing")
            return 2
        for method, paths in CONTRACT.items():
            answer = await getattr(client, method)()
            if not answer:
                breaches.append(f"{method}: empty answer")
                continue
            for path in paths:
                got = lookup(answer, path)
                if got is MISSING:
                    breaches.append(f"{method}: no {path}")
                elif got is None and "[]" in path:
                    unchecked.append(f"{method}: {path} (list empty today)")
        for method in MUST_ANSWER:
            if await getattr(client, method)() is None:
                breaches.append(f"{method}: the route did not answer")
    finally:
        await client.aclose()

    checked = sum(len(p) for p in CONTRACT.values()) + len(MUST_ANSWER)
    for line in unchecked:
        print("unchecked:", line)
    if breaches:
        print(f"station contract: {len(breaches)} of {checked} reads or fields missing")
        for line in breaches:
            print("  MISSING", line)
        return 1
    print(f"station contract: all {checked} reads and fields answered")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(check()))
