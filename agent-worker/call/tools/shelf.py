"""One artist's shelf: which of their albums the library holds.

`subwave_queue_album` called with only an artist is a READ, and it used to
answer it by grouping one search's rows by album. That sees what one search
returns — four pages of /dj/search at most — so a big catalogue came back
as whichever albums those pages happened to hold, and the count beside each
album was the rows found, not the record's length.

The station's own catalogue answers it whole now (upstream #2464, after
SUB/WAVE 1.35): `GET /library/artists?q=` finds the artist, and their page
lists every album filed under them with its year and track count. That is
asked first. A station without those routes, or one whose catalogue has no
artist by that name, gets the search-and-group answer it always got, so
nothing here is new failure surface — and a failed catalogue READ falls back
too, because the search might still answer where the catalogue timed out.

Lives apart from albums.py for the reason blocks.py does: it is its own
read, and albums.py was at the size ceiling.
"""

from __future__ import annotations

from station import StationClient

from .rows import _squash


def _catalogue_line(album: dict, artist: str) -> str:
    name = str(album.get("name") or "an untitled album")
    by = str(album.get("artist") or artist)
    year = album.get("year")
    count = int(album.get("trackCount") or 0)
    line = f"\"{name}\" by {by}"
    if isinstance(year, int) and year > 0:
        line += f" ({year})"
    return line + (f" — {count} track(s) on the shelf" if count else "")


def _catalogue_answer(page: dict, asked: str, shelf_max: int) -> str:
    albums = [a for a in page.get("albums") or [] if isinstance(a, dict)]
    who = str((page.get("artist") or {}).get("name") or asked)
    if not albums:
        return ""
    # Biggest first, as the search path does: on a phone line the albums
    # with most of the record on the shelf are the ones worth naming.
    albums.sort(key=lambda a: int(a.get("trackCount") or 0), reverse=True)
    lines = [_catalogue_line(a, who) for a in albums[:shelf_max]]
    more = ("" if len(albums) <= shelf_max
            else f"\n…and {len(albums) - shelf_max} more")
    return (f"Albums on the shelf for {who} (a look only — NOTHING has been "
            "queued):\n" + "\n".join(lines) + more +
            "\nTo play one through, call this again with the album name.")


async def artist_shelf(station: StationClient, artist: str) -> str:
    """The shelf answer `queue_album(artist=…)` gives, catalogue first."""
    from .albums import (
        _READ_FAILED,
        _SHELF_MAX,
        _group_by_album,
        _main_artist,
        _rows_for_query,
        _shelf_line,
    )

    page = await station.artist_page(artist)
    if isinstance(page, dict) and page.get("albums"):
        answer = _catalogue_answer(page, artist, _SHELF_MAX)
        if answer:
            return answer

    # The search-and-group answer: an older station, nobody by that name in
    # the catalogue, or a catalogue read that failed.
    rows = await _rows_for_query(station, artist)
    if rows is None:
        return _READ_FAILED
    aw = _squash(artist)
    groups = [g for g in _group_by_album(rows)
              if aw in _squash(_main_artist(g["rows"]))
              or any(aw in _squash(r.get("artist")) for r in g["rows"])]
    if not groups:
        return (f"Nothing on the shelf under \"{artist}\" — no albums "
                "to list. Tell the caller plainly; a single-track "
                "search may still find loose recordings.")
    groups.sort(key=lambda g: len(g["rows"]), reverse=True)
    lines = [_shelf_line(g) for g in groups[:_SHELF_MAX]]
    more = ("" if len(groups) <= _SHELF_MAX
            else f"\n…and {len(groups) - _SHELF_MAX} more")
    return (f"Albums on the shelf for {artist} (a look only — NOTHING "
            "has been queued):\n" + "\n".join(lines) + more +
            "\nTo play one through, call this again with the album name.")
