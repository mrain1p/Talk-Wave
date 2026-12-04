"""The ways into the library that are not a name search.

Every test here is a call that went wrong on 2026-08-12/13, read back off the
records. The shape was always the same: the DJ had one crude tool and used it,
and a caller was told something untrue about the library as a result.
"""

from __future__ import annotations

import asyncio
import unittest

from call.actions import CallActions


class _Station:
    """A station that answers, and remembers what it was asked."""

    def __init__(self, sound=None, neighbours=None, browse=None,
                 now=None, liked=None, history=None, genres=None,
                 sound_available=None, shelves=None) -> None:
        self._sound = sound if sound is not None else []
        self._neighbours = neighbours if neighbours is not None else []
        self._browse = browse if browse is not None else {}
        self._now = now or {}
        self._liked = liked if liked is not None else []
        self._history = history if history is not None else []
        self._genres = genres if genres is not None else []
        # {"counts": {...}, "related": {...}} — the station's own genre
        # neighbours. Defaults to the empty dict a station answers with when
        # its embeddings have never been built, so every test that does not
        # care about shelves still exercises the no-answer path.
        self._shelves = shelves if shelves is not None else {}
        # None is the station declining to say, which must read as "assume it
        # works" — the same default the tool takes.
        self._sound_available = sound_available
        self.asked: list[tuple] = []

    async def search_by_sound(self, description, limit=12):
        self.asked.append(("sound", description))
        return self._sound

    async def similar_tracks(self, track_id="", query="", limit=12):
        # GET /similar-tracks (#1578) — the CLAP read the tool asks first.
        # Empty by default so the existing cases still fall through to the
        # observatory neighbours below, which is what they were written for.
        self.asked.append(("similar", track_id or query))
        return getattr(self, "_similar", {}) or {}

    # The tempo-and-key ranking (#2468, after 1.35): unsupported unless a
    # test hands one in, so the sound-neighbour tests are untouched.
    mixes: dict | None = {"unsupported": True}

    async def mixes_after(self, track_id, limit=12):
        self.asked.append(("mixes", track_id))
        return self.mixes

    async def tracks_like(self, track_id):
        self.asked.append(("like", track_id))
        return self._neighbours

    async def browse_library(self, **kw):
        self.asked.append(("browse", kw))
        return self._browse

    async def now_playing(self):
        return self._now

    async def sound_search_available(self):
        self.asked.append(("coverage", None))
        return self._sound_available

    async def library_genres(self, limit=40):
        self.asked.append(("genres", limit))
        return self._genres

    async def genre_neighbours(self):
        self.asked.append(("shelves", None))
        return self._shelves

    async def liked_tracks(self, limit=12):
        self.asked.append(("liked", limit))
        return self._liked

    async def play_history(self, limit=12):
        self.asked.append(("history", limit))
        return self._history


def _with_credentials():
    """The station credentials every tool here needs, faked in ONE place.

    Two modules ask: `discovery` guards its whole surface on
    library_search_needs_mcp(), and `registry.on_the_surface` — which the
    results strings now consult — asks the same question again for each tool
    name they mention. This used to patch discovery's own import, so the
    tools were built in a world with credentials and then described a world
    without them.
    """
    from unittest import mock

    import station_config

    return mock.patch.object(station_config, "admin_credentials",
                             return_value=("dj", "s"))


def _build(cfg, station):
    """Build the discovery tools with credentials present.

    Without them every tool here is (correctly) withheld — so a test that
    forgot to fake it would pass by building nothing at all.
    """
    from call.tools import discovery

    with _with_credentials():
        built = discovery.build_discovery_tools(cfg, station, CallActions(5))
    return {t.info.name: t for t in built}


# Everything a discovery result can point the DJ AT, not just the two
# switches that build these tools. It said the narrow thing for a year, which
# is how four results strings came to name the exact queue on lines that have
# never had it — every test here ran on such a line and none of them read the
# sentence. TestAResultNeverNamesAToolThisLineHasNot is the other half: it
# runs the shapes this one deliberately isn't.
ALL_ON = {"allow_sound_search": "open", "allow_library_search": "open",
          "allow_requests": "open", "allow_exact_queue": "open"}


class TestFindingMusicByHowItSounds(unittest.TestCase):
    """The tool that answers "something dreamy" with real records.

    Before it existed the only answer to a description was a blind request:
    the DJ could not see what came back, could not name it, and could not
    offer a choice. That is the Firestorm chat, and the caller left annoyed.
    """

    def test_a_description_reaches_the_sound_search_not_a_word_match(self):
        station = _Station(sound=[{"id": "t1", "title": "Confession",
                                   "artist": "Craig Armstrong"}])
        tools = _build(ALL_ON, station)
        out = asyncio.run(tools["subwave_search_by_sound"](
            description="dreamy cinematic strings"))

        self.assertEqual(station.asked, [("sound", "dreamy cinematic strings")])
        self.assertIn("Confession", out)
        # The id has to be in the text or the exact-queue tool has nothing to
        # be passed, and the model silently falls back to a request.
        self.assertIn("t1", out)

    def test_an_unavailable_analyser_is_never_reported_as_an_empty_library(self):
        # The station answers 503 when the analyzer is down or nothing has been
        # audio-analysed, and that arrives as an empty list — identical to "no
        # matches". Telling a caller the library has no dreamy music because a
        # container is down is the lie this guards.
        tools = _build(ALL_ON, _Station(sound=[]))
        out = asyncio.run(tools["subwave_search_by_sound"](description="dreamy"))

        self.assertIn("analys", out.lower())
        self.assertIn("NOT evidence", out)

    def test_more_like_this_falls_back_to_the_track_on_air(self):
        # "More like this" is what a caller actually says; they never have an
        # id. If the tool needed one it would go unused.
        #
        # The fixture nests under `nowPlaying` — the key the REAL station
        # sends. It used to say `track`, a key no station uses, so this test
        # passed green while the tool failed 100% on air, telling callers the
        # record plainly playing wasn't identifiable (top-down review,
        # 2026-08-28).
        station = _Station(
            neighbours=[{"id": "n1", "title": "Hammer Orchid",
                         "artist": "Will Slater", "bpm": 152,
                         "musicalKey": "Am"}],
            now={"nowPlaying": {"subsonic_id": "onair", "title": "Firestone"}})
        tools = _build(ALL_ON, station)
        out = asyncio.run(tools["subwave_more_like_this"]())

        self.assertIn(("like", "onair"), station.asked)
        self.assertIn("Hammer Orchid", out)
        self.assertIn("Firestone", out)          # names what it worked from
        # bpm and key are what make "this mixes well after that" a statement
        # rather than a claim.
        self.assertIn("152 bpm", out)
        self.assertIn("Am", out)

    def test_nothing_identifiable_on_air_asks_rather_than_guesses(self):
        tools = _build(ALL_ON, _Station(neighbours=[], now={}))
        out = asyncio.run(tools["subwave_more_like_this"]())
        self.assertIn("Ask the caller", out)


class TestFlowMeansWhatMixesOutOfIt(unittest.TestCase):
    """"Keep this groove going" is a tempo-and-key question, and the station
    ranks that itself now (upstream #2468). Sound neighbours stay the answer
    whenever it cannot: no route, nothing measured, nothing left."""

    _ON = {"nowPlaying": {"subsonic_id": "onair", "title": "Firestone"}}
    _N = [{"id": "n1", "title": "Hammer Orchid", "artist": "Will Slater"}]

    def test_flow_ranks_by_tempo_and_key_and_says_why(self):
        st = _Station(neighbours=self._N, now=self._ON)
        st.mixes = {"analysed": True, "rows": [
            {"id": "m1", "title": "Cirrus", "artist": "Bonobo", "bpm": 124,
             "musicalKey": "9A", "why": "+2 BPM · 8A to 9A", "blockedBy": None},
            {"id": "m2", "title": "Banned", "artist": "X",
             "blockedBy": {"kind": "track"}}]}
        out = asyncio.run(_build(ALL_ON, st)["subwave_more_like_this"](flow=True))
        self.assertIn(("mixes", "onair"), st.asked)
        self.assertNotIn(("like", "onair"), st.asked)
        self.assertIn("MIX out of \"Firestone\"", out)
        self.assertIn("Cirrus", out)
        self.assertIn("+2 BPM · 8A to 9A", out)
        self.assertIn("m1", out)
        self.assertNotIn("Banned", out)

    def test_an_older_station_answers_by_sound_and_says_so(self):
        st = _Station(neighbours=self._N, now=self._ON)
        out = asyncio.run(_build(ALL_ON, st)["subwave_more_like_this"](flow=True))
        self.assertIn("can't rank by tempo and key yet", out)
        self.assertIn("Hammer Orchid", out)

    def test_a_track_with_nothing_measured_answers_by_sound(self):
        st = _Station(neighbours=self._N, now=self._ON)
        st.mixes = {"analysed": False, "missing": ["bpm"], "rows": []}
        out = asyncio.run(_build(ALL_ON, st)["subwave_more_like_this"](flow=True))
        self.assertIn("No tempo or key on file", out)
        self.assertIn("Hammer Orchid", out)

    def test_without_flow_the_ranking_is_never_asked(self):
        st = _Station(neighbours=self._N, now=self._ON)
        asyncio.run(_build(ALL_ON, st)["subwave_more_like_this"]())
        self.assertNotIn(("mixes", "onair"), st.asked)


class TestBrowsingSpeaksTheStationsOwnVocabulary(unittest.TestCase):
    """A mood word the station does not file under matches nothing.

    Measured on the live library: "melancholy" returns 0 of 381,023 tracks,
    because the station's word is "reflective". A DJ that reports that as an
    empty library is wrong in the way a caller can hear.
    """

    def test_an_unknown_mood_hands_back_the_real_vocabulary(self):
        station = _Station(browse={
            "rows": [], "total": 0,
            "moodVocab": ["energetic", "calm", "reflective"]})
        tools = _build(ALL_ON, station)
        out = asyncio.run(tools["subwave_browse_library"](moods="melancholy"))

        self.assertIn("reflective", out)
        self.assertIn("do NOT tell them the library has nothing", out)

    def test_rows_come_back_with_ids_to_queue(self):
        station = _Station(browse={
            "rows": [{"id": "b1", "title": "Bella", "artist": "Santana"}],
            "total": 41, "moodVocab": ["calm"]})
        tools = _build(ALL_ON, station)
        out = asyncio.run(tools["subwave_browse_library"](genre="Jazz",
                                                          year_from=1960))

        self.assertIn("41", out)                 # the size of the real answer
        self.assertIn("b1", out)
        # The delegated-case clause rides the base tail through all three
        # variants (plain, swapped shelf, thin) — see the delegation test on
        # the favourites tool for why it exists.
        self.assertIn("don't read the list back", out)
        kw = [a for a in station.asked if a[0] == "browse"][0][1]
        self.assertEqual(kw["genre"], "Jazz")
        self.assertEqual(kw["year_from"], 1960)
        # 0 must not travel as a year — it would filter to nothing.
        self.assertIsNone(kw["year_to"])


class TestDiscoveryToolsRideTheirSwitches(unittest.TestCase):
    """A tool the operator switched off must not be built, and a tool that
    cannot work must not be offered — the model reaches for whatever it is
    given and tells the caller what the failure implies."""

    def test_each_tool_needs_its_own_permission(self):
        # The booth log is the one credential-free READ in the family: the
        # sidecar's own day-log, built whatever the switches say, because a
        # caller can always ask what an earlier call did.
        self.assertEqual(sorted(_build({}, _Station())),
                         ["subwave_booth_log"])
        self.assertEqual(
            sorted(_build({"allow_sound_search": "open"}, _Station())),
            ["subwave_booth_log", "subwave_more_like_this",
             "subwave_search_by_sound"])
        self.assertEqual(
            sorted(_build({"allow_library_search": "open"}, _Station())),
            ["subwave_already_played", "subwave_booth_log",
             "subwave_browse_library", "subwave_station_favourites"])

    def test_no_station_credentials_means_no_station_tools_at_all(self):
        # Every STATION endpoint behind these is admin-only, so without
        # credentials they could only ever fail — and a tool that always
        # fails teaches the DJ that the library is empty. The booth log is
        # the one survivor by design: it reads the sidecar's own day-log
        # file, needs nothing from the station, and a locked-down line can
        # still be asked what an earlier call did.
        from unittest import mock

        import station_config

        from call.tools import discovery

        with mock.patch.object(station_config, "admin_credentials",
                               return_value=("", "")):
            built = discovery.build_discovery_tools(ALL_ON, _Station(),
                                                    CallActions(5))
        self.assertEqual([t.info.name for t in built],
                         ["subwave_booth_log"])

    def test_looking_is_free(self):
        # Reads must not spend the caller's action budget: a DJ that has to
        # ration searching is a DJ that guesses instead.
        station = _Station(sound=[{"id": "t1", "title": "x", "artist": "y"}])
        actions = CallActions(1)
        from unittest import mock

        from call.tools import discovery

        with mock.patch.object(discovery, "library_search_needs_mcp",
                               return_value=False):
            tools = {t.info.name: t for t in discovery.build_discovery_tools(
                ALL_ON, station, actions)}
        asyncio.run(tools["subwave_search_by_sound"](description="anything"))
        self.assertEqual(actions.count, 0)


class TestNeverPlayTracksNeverReachACaller(unittest.TestCase):
    """The station returns blocked rows on PURPOSE — its operator has to be
    able to find one to review it — and stamps each with `blockedBy`. A caller
    is not an operator: read one out and the DJ has promised a record the
    queue gate answers 409 for. Found on the 2026-08-14 upstream pass.
    """

    BLOCKED = {"id": "b1", "title": "Banned", "artist": "X",
               "blockedBy": {"kind": "entry", "type": "track", "id": "b1",
                             "name": "Banned"}}
    CLEAR = {"id": "c1", "title": "Fine", "artist": "Y"}

    def test_a_blocked_row_is_not_offered(self):
        tools = _build(ALL_ON, _Station(sound=[self.BLOCKED, self.CLEAR]))
        out = asyncio.run(tools["subwave_search_by_sound"](description="dreamy"))
        self.assertIn("Fine", out)
        self.assertNotIn("Banned", out)

    def test_all_blocked_is_not_reported_as_an_empty_library(self):
        # The worst of the two lies: the library HAS the music. Saying it
        # doesn't is something the caller can check.
        tools = _build(ALL_ON, _Station(sound=[self.BLOCKED]))
        out = asyncio.run(tools["subwave_search_by_sound"](description="dreamy"))
        self.assertIn("never-play", out.lower())
        self.assertIn("EXISTS", out)

    def test_browse_says_how_many_it_withheld(self):
        # A DJ told "1 result" for a browse that found two, with one it may not
        # offer, is a DJ that will offer it anyway when the caller pushes.
        station = _Station(browse={"rows": [self.BLOCKED, self.CLEAR],
                                   "moodVocab": ["calm"]})
        tools = _build(ALL_ON, station)
        out = asyncio.run(tools["subwave_browse_library"](moods="calm"))
        self.assertIn("Fine", out)
        self.assertNotIn("Banned", out)
        self.assertIn("never-play", out.lower())


class TestTheStationsOwnWordsForAMiss(unittest.TestCase):
    """An empty answer has more than one cause, and the station will say which.
    Guessing the wrong one tells a caller something untrue about their taste.
    """

    def test_an_unanalysed_station_is_not_a_taste_problem(self):
        station = _Station(sound=[], sound_available=False)
        tools = _build(ALL_ON, station)
        out = asyncio.run(tools["subwave_search_by_sound"](description="dreamy"))
        self.assertIn("STATION", out)
        self.assertIn("subwave_request_song", out)
        self.assertIn(("coverage", None), station.asked)

    def test_a_genre_miss_hands_back_the_real_spellings(self):
        # "Hip Hop" and "Hip-Hop" are different words to the station, and only
        # one of them is in any given library — the same trap the mood
        # vocabulary was fixed for, one field along.
        station = _Station(browse={"rows": [], "moodVocab": []},
                           genres=["Hip-Hop", "Jazz"])
        tools = _build(ALL_ON, station)
        out = asyncio.run(tools["subwave_browse_library"](genre="Hip Hop"))
        self.assertIn("Hip-Hop", out)
        # The spelling was the whole problem, so the tool retried it itself
        # rather than only naming it — and when even the station's own
        # spelling comes back empty, what is empty is the COMBINATION.
        self.assertIn(("browse", {"moods": "", "energy": "", "genre": "Hip-Hop",
                                  "year_from": None, "year_to": None,
                                  "vocal": "", "limit": 8}), station.asked)
        self.assertIn("combination", out)
        self.assertIn("HAS music under it", out)

    def test_a_genre_the_station_does_not_have_names_the_nearest_it_does(self):
        station = _Station(browse={"rows": [], "moodVocab": []},
                           genres=["Hip-Hop", "Jazz", "Polka"])
        tools = _build(ALL_ON, station)
        out = asyncio.run(tools["subwave_browse_library"](genre="polkaa"))
        # Nothing to retry, so nothing was retried — ONE browse. The two
        # vocabulary reads beside it are the miss path's own and go out
        # together, so their order between themselves is not a claim.
        kinds = [kind for kind, _ in station.asked]
        self.assertEqual(kinds.count("browse"), 1)
        self.assertEqual(sorted(kinds), ["browse", "genres", "shelves"])
        self.assertIn("Polka", out)
        self.assertIn("do NOT tell them", out)

    def test_a_word_this_library_has_never_heard_says_what_it_does_have(self):
        station = _Station(browse={"rows": [], "moodVocab": []},
                           genres=["Hip-Hop", "Jazz"])
        tools = _build(ALL_ON, station)
        out = asyncio.run(tools["subwave_browse_library"](genre="zzzznope"))
        self.assertIn("Hip-Hop", out)
        self.assertIn("DOES have", out)


class TestTheShelfNextDoor(unittest.TestCase):
    """A browse that comes back empty has two completely different causes, and
    until the 2026-09-01 upstream pass they produced the same sentence.

    "We have none of that" and "we have plenty of that, just none of it once
    your year range is on" are not the same answer, and the second one was
    being delivered as the first. The station also computes which genres sit
    NEXT TO each other, by embedding rather than by spelling — the one
    question a name test can never answer — and nothing here was asking it.
    """

    SHELVES = {
        "counts": {"Trip-Hop": 312, "Downtempo": 208, "Polka": 4},
        "related": {"Trip-Hop": ["Downtempo", "Acid Jazz"]},
    }

    def _out(self, genre, known, shelves=None, **kw):
        station = _Station(browse={"rows": [], "moodVocab": []},
                           genres=known, shelves=shelves)
        tools = _build(ALL_ON, station)
        return asyncio.run(tools["subwave_browse_library"](genre=genre, **kw))

    def test_the_genre_list_comes_from_the_read_that_is_cached(self):
        # /library/genres merges Navidrome's own genres into the tagged
        # index, and that merge is a round trip to Navidrome: TWENTY-ONE
        # SECONDS on a cold cache against the operator's station, 0.04 warm,
        # measured with the controller already loaded so the whole cost was
        # Navidrome's. Our timeout is fifteen — so the first caller after a
        # restart waited it out and got the weakest sentence in the ladder,
        # because the list came back empty. The neighbours read carries the
        # same list ("every known genre, descending by track count", the
        # station's words), computed from the tagged index and the embedding
        # centroids alone and cached until the library changes. One read now,
        # and the slow one only when that comes back empty.
        station = _Station(browse={"rows": [], "moodVocab": []},
                           genres=["Trip-Hop", "Downtempo"],
                           shelves=self.SHELVES)
        tools = _build(ALL_ON, station)
        asyncio.run(tools["subwave_browse_library"](genre="Trip-Hop"))
        asked = [name for name, _ in station.asked]
        self.assertIn("shelves", asked)
        self.assertNotIn("genres", asked)

    def test_a_station_with_no_shelves_still_gets_its_genre_list(self):
        # No embeddings, no centroids, or a station too old to serve them:
        # the slow list is the fallback rather than losing the whole ladder.
        station = _Station(browse={"rows": [], "moodVocab": []},
                           genres=["Trip-Hop", "Polka"], shelves={})
        tools = _build(ALL_ON, station)
        out = asyncio.run(tools["subwave_browse_library"](genre="trip hop"))
        self.assertIn("genres", [name for name, _ in station.asked])
        self.assertIn("real here", out)

    def test_a_bare_ask_is_never_blamed_on_filters_that_were_not_set(self):
        # A caller who says one word and nothing else, on a genre the
        # library files but whose shelf came back empty, was told "what's
        # empty is this combination, with the other filters on top" — so
        # the DJ invented the filters to explain the silence: "I've got the
        # search set a little too tight for it" and "I might have been a
        # bit too fussy with the filters there", both to a caller who set
        # none (SCENARIO_SET=misses, 2026-09-03). A cover story is the one
        # thing say_the_true_thing is most against.
        known = ["Trip-Hop", "Downtempo", "Polka"]
        bare = self._out("Trip-Hop", known, self.SHELVES)
        self.assertIn("real here", bare)
        for blame in ("the other filters", "drop the tightest filter",
                      "year range", "instrumental-only"):
            with self.subTest(blame=blame):
                self.assertNotIn(blame, bare)
        self.assertIn("no filters were set", bare)
        # The neighbours are the answer here, not a sideways option.
        self.assertIn("they are the answer here", bare)
        # And with a filter actually on, the old sentence is exactly right.
        narrowed = self._out("Trip-Hop", known, self.SHELVES,
                             year_from=1990, year_to=1995)
        self.assertIn("the other filters on top", narrowed)
        self.assertNotIn("no filters were set", narrowed)

    def test_a_genre_the_library_holds_is_never_reported_missing(self):
        # Typed exactly as the station files it, emptied by the year range.
        # This used to fall through to the "nothing is filed under that word"
        # rung — the library has 312 of them.
        out = self._out("Trip-Hop", ["Trip-Hop", "Polka"], self.SHELVES,
                        year_from=1990, year_to=1995)
        self.assertIn("real here", out)
        self.assertIn("combination", out)
        self.assertNotIn("Nothing is filed", out)
        self.assertNotIn("Nothing here is filed", out)

    def test_the_shelf_next_door_is_offered_before_dropping_a_filter(self):
        out = self._out("Trip-Hop", ["Trip-Hop", "Downtempo", "Acid Jazz"],
                        self.SHELVES, year_from=1990)
        self.assertIn("Downtempo", out)
        self.assertIn("not a guess", out,
                      "the model must know these came from the station's own "
                      "reading, or it will treat them as its own invention")

    def test_a_neighbour_the_library_no_longer_files_is_not_offered(self):
        # An embedding built before a re-tag can name a genre that has since
        # gone. Offering it sends the caller at a shelf that is not there.
        out = self._out("Trip-Hop", ["Trip-Hop", "Downtempo"], self.SHELVES,
                        year_from=1990)
        self.assertIn("Downtempo", out)
        self.assertNotIn("Acid Jazz", out)

    def test_a_station_with_no_embeddings_still_answers(self):
        # The station needs three genre centroids before it computes any
        # neighbours, so {} is an ordinary answer and must read as "no
        # neighbours", never as "no such genre".
        out = self._out("Trip-Hop", ["Trip-Hop", "Polka"], {}, year_from=1990)
        self.assertIn("real here", out)
        self.assertNotIn("next to it", out)

    def test_a_word_the_library_never_files_gets_spelling_not_neighbours(self):
        # Neighbours are keyed by the genres the station HAS, so they can say
        # nothing at all about a word it doesn't. Spelling is the only rung
        # left, and claiming otherwise would be inventing a shelf.
        out = self._out("polkaa", ["Trip-Hop", "Polka"], self.SHELVES)
        self.assertIn("Polka", out)
        self.assertIn("Nothing is filed under that exact word", out)
        self.assertNotIn("next to it", out)

    def test_the_track_counts_are_for_choosing_not_for_reading_out(self):
        out = self._out("Trip-Hop", ["Trip-Hop", "Downtempo"], self.SHELVES,
                        year_from=1990)
        self.assertIn("(208 tracks)", out)
        self.assertIn("don't read the numbers out", out,
                      "a DJ reciting '208 tracks' down a phone line is the "
                      "failure this number is one instruction away from")

    def test_a_shelf_the_station_gave_no_count_for_shows_no_number(self):
        # A genre merged in from Navidrome has no count in the tagged index.
        # Rendering that as "(0 tracks)" would read as an empty shelf when it
        # only means nobody counted.
        shelves = {"counts": {}, "related": {"Trip-Hop": ["Downtempo"]}}
        out = self._out("Trip-Hop", ["Trip-Hop", "Downtempo"], shelves,
                        year_from=1990)
        self.assertIn('"Downtempo"', out)
        self.assertNotIn("0 tracks", out)


class TestTheStationSpellsItsOwnGenres(unittest.TestCase):
    """A genre is matched EXACTLY on the station's side, and the model types
    the caller's lowercase words.

    2026-08-19, read off the record: the caller asked for instrumental jazz
    from before 2000. The DJ browsed `genre='jazz'` — zero of 54,841 — was
    handed the real spelling and the standing instruction to try again with
    it, and instead told the caller "the library isn't letting me filter by
    year". When pushed it doubled down: "I don't write the code, I just
    suffer through it." Both of the tracks it should have found were there.
    Reading the list back was never enough; the retry has to happen here.
    """

    class _ByGenre(_Station):
        """A library that answers only to the spelling it files under."""

        def __init__(self, spelled: str, rows: list, **kw) -> None:
            super().__init__(**kw)
            self._spelled = spelled
            self._rows = rows

        async def browse_library(self, **kw):
            self.asked.append(("browse", kw))
            if kw.get("genre") == self._spelled:
                return {"rows": list(self._rows), "total": len(self._rows)}
            return {"rows": [], "moodVocab": []}

    def test_a_lowercase_genre_is_retried_in_the_stations_own_spelling(self):
        station = self._ByGenre(
            "Jazz",
            [{"id": "j1", "title": "Penthouse Serenade", "artist": "Jimmy Smith",
              "year": 1957}],
            genres=["Rock", "Jazz", "Hip Hop"])
        tools = _build(ALL_ON, station)
        out = asyncio.run(tools["subwave_browse_library"](
            genre="jazz", vocal="instrumental", year_to=1999))

        # The caller gets the record, not a story about the machine.
        self.assertIn("Penthouse Serenade", out)
        self.assertIn("j1", out)
        asked = [kw.get("genre") for kind, kw in station.asked if kind == "browse"]
        self.assertEqual(asked, ["jazz", "Jazz"])
        # And the retry keeps every other filter the caller asked for — a
        # correction that quietly widened the search would be its own lie.
        second = [kw for kind, kw in station.asked if kind == "browse"][1]
        self.assertEqual(second["vocal"], "instrumental")
        self.assertEqual(second["year_to"], 1999)

    def test_the_spelling_the_station_uses_is_never_retried_against_itself(self):
        station = self._ByGenre("Jazz", [], genres=["Rock", "Jazz"])
        tools = _build(ALL_ON, station)
        asyncio.run(tools["subwave_browse_library"](genre="Jazz"))
        self.assertEqual(
            [kw.get("genre") for kind, kw in station.asked if kind == "browse"],
            ["Jazz"])


class TestATitleIsNotATrackId(unittest.TestCase):
    """`more_like_this` forwarded whatever string it was given.

    2026-08-20: the DJ called it with id='Jupiter by Aoife O’Donovan' — a
    track that had been ON AIR minutes earlier. The station looked up a title
    as an id, found nothing, and the tool reported the one explanation it had:
    "may not have been analysed yet". The DJ relayed that as the station's
    archives being stubborn, and never once searched for the track. A miss
    the tool caused must not read as a fact about the library.
    """

    def test_a_title_is_refused_before_the_station_is_asked(self):
        station = _Station(neighbours=[])
        tools = _build(ALL_ON, station)
        out = asyncio.run(tools["subwave_more_like_this"](
            id="Jupiter by Aoife O’Donovan"))

        self.assertEqual(station.asked, [])          # never went out
        self.assertIn("not a track id", out)
        self.assertIn("subwave_search_library", out)
        self.assertNotIn("analysed", out)

    def test_a_real_id_still_goes_straight_through(self):
        station = _Station(neighbours=[{"id": "n1", "title": "Neighbour"}])
        tools = _build(ALL_ON, station)
        out = asyncio.run(tools["subwave_more_like_this"](
            id="IZQMJtdwlhQb7eLtw5olRe"))
        self.assertIn(("like", "IZQMJtdwlhQb7eLtw5olRe"), station.asked)
        self.assertIn("Neighbour", out)


class TestTheStationsFavouritesAndItsMemory(unittest.TestCase):
    """Two reads the station has served all along and the call line never
    used: what the audience actually likes, and what has actually aired."""

    def test_favourites_are_offered_as_the_audiences_pick(self):
        tools = _build(ALL_ON, _Station(
            liked=[{"id": "l1", "title": "Loved", "artist": "Z"}]))
        out = asyncio.run(tools["subwave_station_favourites"]())
        self.assertIn("Loved", out)
        self.assertIn("audience", out.lower())

    def test_a_delegated_pick_is_the_djs_to_make(self):
        # The flow set measured delegation 0/3 (2026-08-27): "you pick,
        # surprise me" came back as this list read out as a menu — because
        # this very receipt said "queue whichever they choose" and stopped.
        # The docstring always invited the delegated case; the receipt now
        # says what to do with it. One taste-check question stays fine (the
        # operator's ruling); a second is handing the decision back.
        tools = _build(ALL_ON, _Station(
            liked=[{"id": "l1", "title": "Loved", "artist": "Z"}]))
        out = asyncio.run(tools["subwave_station_favourites"]())
        self.assertIn("pick ONE", out)
        self.assertIn("handing the decision back", out)

    def test_history_names_who_asked_for_it(self):
        # The commonest reason this gets read is somebody ringing back to ask
        # whether their request aired. "Yes, yours" is the answer.
        tools = _build(ALL_ON, _Station(
            # `requestedBy`, the station's own field (plays.ts PlayRecord).
            # This fixture said `requester`, which the station never sends —
            # so the test passed while the tool never once named anybody.
            history=[{"title": "Aired", "artist": "Q", "requestedBy": "María",
                      "source": "request"}]))
        out = asyncio.run(tools["subwave_already_played"]())
        self.assertIn("Aired", out)
        self.assertIn("María", out)

    def test_an_anon_row_is_not_read_out_as_a_name(self):
        # 'anon' is the station's LEDGER value for an unsigned request, not
        # somebody's name — upstream stopped it reaching aired copy in #1384
        # and it must not reach a caller's ear through us either.
        tools = _build(ALL_ON, _Station(
            history=[{"title": "Aired", "artist": "Q", "requestedBy": "anon",
                      "source": "request"}]))
        out = asyncio.run(tools["subwave_already_played"]())
        self.assertNotIn("anon", out)
        self.assertIn("request", out)


class TestTheFixedVocabulariesAreResolvedBeforeAnythingIsSent(unittest.TestCase):
    """`energy` and `vocal` are exact-match on the station's side, and they
    fail in opposite directions.

    Measured on the live library 2026-08-20:

        energy='Low'          ->       0 of 150,229
        vocal='Instrumental'  -> 381,023 — the WHOLE library

    The second is the one this exists for. The station reads
    `q.vocal === 'instrumental' || q.vocal === 'vocal' ? q.vocal : null`, so a
    capitalised value becomes null — no filter — and the DJ offers sung tracks
    to a caller who asked for instrumentals with nothing anywhere disagreeing.
    An empty answer can be retried; a full one cannot be noticed.

    Note `mid`: the station's own admin page labels the chip "MID · 113054"
    while the API wants `medium`, so a model repeating what the caller read off
    the screen gets zero.
    """

    def _sent(self, station):
        return [kw for kind, kw in station.asked if kind == "browse"][0]

    def test_a_capitalised_vocal_never_reaches_the_station(self):
        for said in ("Instrumental", "INSTRUMENTAL", "instrumentals",
                     "no vocals"):
            station = _Station(browse={"rows": [{"id": "x", "title": "T"}],
                                       "total": 1})
            tools = _build(ALL_ON, station)
            asyncio.run(tools["subwave_browse_library"](vocal=said))
            self.assertEqual(self._sent(station)["vocal"], "instrumental", said)

    def test_the_uis_own_word_for_the_middle_is_translated(self):
        # The chip says MID; the API wants medium.
        for said in ("mid", "MID", "Mid", "med", "Medium"):
            station = _Station(browse={"rows": [{"id": "x", "title": "T"}],
                                       "total": 1})
            tools = _build(ALL_ON, station)
            asyncio.run(tools["subwave_browse_library"](energy=said))
            self.assertEqual(self._sent(station)["energy"], "medium", said)

    def test_a_word_outside_the_vocabulary_stops_rather_than_widens(self):
        # Dropping the filter would be the same silent widening: the caller
        # asked for calm and would be handed whatever the library had.
        for field, said, expect in (("energy", "quiet", "low, medium or high"),
                                    ("vocal", "opera", "instrumental")):
            station = _Station(browse={"rows": [{"id": "x", "title": "T"}]})
            tools = _build(ALL_ON, station)
            out = asyncio.run(tools["subwave_browse_library"](**{field: said}))
            self.assertEqual(station.asked, [], f"{field}={said} was sent")
            self.assertIn(expect, out)
            self.assertIn("NOT dropped", out)

    def test_nothing_asked_for_is_still_nothing_sent(self):
        station = _Station(browse={"rows": [{"id": "x", "title": "T"}],
                                   "total": 1})
        tools = _build(ALL_ON, station)
        asyncio.run(tools["subwave_browse_library"](genre="Jazz"))
        sent = self._sent(station)
        self.assertEqual(sent["energy"], "")
        self.assertEqual(sent["vocal"], "")


class TestACompoundGenreIsAViableOption(unittest.TestCase):
    """The operator's point, 2026-08-20: "if i dont have jazz and i have jazz
    instramental than that might be a viable option".

    Their station files 894 genres, 33 of which contain "jazz" — one of them
    literally **Instrumental Jazz**, holding 740 tracks. The call that started
    this asked for instrumental jazz before 2000: through `genre=Jazz` plus
    `vocal=instrumental` that is 2 tracks; through `genre='Instrumental Jazz'`
    it is 439.

    Two rules here, and the second is the operator's other one — never submit
    blindly. A single reading may be taken, but the receipt has to say which
    shelf the records came off.
    """

    class _ByGenre(_Station):
        def __init__(self, holdings: dict, **kw) -> None:
            super().__init__(**kw)
            self._holdings = holdings

        async def browse_library(self, **kw):
            self.asked.append(("browse", kw))
            rows = self._holdings.get(kw.get("genre") or "", [])
            return {"rows": list(rows), "total": len(rows), "moodVocab": []}

    JAZZY = ["Jazz", "Vocal Jazz", "Cool Jazz", "Instrumental Jazz",
             "Acid Jazz", "Rock"]

    def test_the_only_reading_is_taken_and_named_on_the_receipt(self):
        # The operator's sentence, as a fixture: no "Jazz" of its own, but
        # "Instrumental Jazz" is right there.
        station = self._ByGenre(
            {"Instrumental Jazz": [{"id": "b1", "title": "Bye-Bye, Blackbird",
                                    "artist": "Ben Webster"}]},
            genres=["Rock", "Instrumental Jazz"])
        tools = _build(ALL_ON, station)
        out = asyncio.run(tools["subwave_browse_library"](genre="jazz"))

        self.assertIn("Bye-Bye, Blackbird", out)
        # Never silently: the caller said one word and is shown another.
        self.assertIn('filed under "Instrumental Jazz"', out)
        self.assertIn('no "jazz" of its own', out)
        self.assertIn("before you offer them", out)

    def test_several_readings_are_offered_rather_than_guessed(self):
        station = self._ByGenre({}, genres=self.JAZZY)
        tools = _build(ALL_ON, station)
        out = asyncio.run(tools["subwave_browse_library"](genre="jazz"))

        for shelf in ("Vocal Jazz", "Cool Jazz", "Instrumental Jazz"):
            self.assertIn(shelf, out)
        self.assertIn("do NOT", out)
        # It picked none of them for itself.
        tried = [kw.get("genre") for kind, kw in station.asked
                 if kind == "browse"]
        self.assertEqual(tried, ["jazz", "Jazz"])

    def test_a_thin_answer_names_the_fatter_shelf_beside_it(self):
        # The exact shape of the 2026-08-19 call: two tracks for jazz +
        # instrumental, while Instrumental Jazz sat there with hundreds.
        station = self._ByGenre(
            {"Jazz": [{"id": "j1", "title": "Penthouse Serenade"},
                      {"id": "j2", "title": "Tonis Secrets"}]},
            genres=self.JAZZY)
        tools = _build(ALL_ON, station)
        out = asyncio.run(tools["subwave_browse_library"](
            genre="Jazz", vocal="instrumental", year_to=1999))

        self.assertIn("Penthouse Serenade", out)
        self.assertIn("Instrumental Jazz", out)
        self.assertIn("Thin", out)

    def test_a_healthy_answer_is_left_alone(self):
        rows = [{"id": f"r{i}", "title": f"T{i}"} for i in range(6)]
        station = self._ByGenre({"Jazz": rows}, genres=self.JAZZY)
        tools = _build(ALL_ON, station)
        out = asyncio.run(tools["subwave_browse_library"](genre="Jazz"))

        self.assertNotIn("Thin", out)
        # No genre list was even read — a good browse costs one request.
        self.assertEqual([kind for kind, _ in station.asked], ["browse"])

    def test_the_shelf_carrying_the_callers_own_word_is_offered_first(self):
        # Frequency order alone put Vocal Jazz, Cool Jazz, Contemporary Jazz,
        # Jazz-Funk and Jazz Fusion ahead of Instrumental Jazz — so a caller
        # who asked for INSTRUMENTAL jazz was shown five shelves and not the
        # one with their own word on it. Measured on the live library.
        station = self._ByGenre(
            {"Jazz": [{"id": "j1", "title": "Penthouse Serenade"}]},
            genres=["Jazz", "Vocal Jazz", "Cool Jazz", "Instrumental Jazz"])
        tools = _build(ALL_ON, station)
        out = asyncio.run(tools["subwave_browse_library"](
            genre="Jazz", vocal="instrumental"))

        offered = out.rsplit("also files", 1)[1]
        self.assertLess(offered.index("Instrumental Jazz"),
                        offered.index("Vocal Jazz"))

    def test_promoting_a_shelf_does_not_reorder_the_rest(self):
        from call.tools.vocabulary import _related_genres

        known = ["Vocal Jazz", "Cool Jazz", "Instrumental Jazz", "Acid Jazz"]
        self.assertEqual(
            _related_genres("jazz", known, prefer=["instrumental"]),
            ["Instrumental Jazz", "Vocal Jazz", "Cool Jazz", "Acid Jazz"])
        # With nothing to prefer, the station's own order is untouched.
        self.assertEqual(_related_genres("jazz", known), known)

    def test_related_matches_whole_words_not_fragments(self):
        from call.tools.vocabulary import _related_genres

        known = ["Rock", "Rockabilly", "Punk Rock", "Classic Rock", "Jazz"]
        self.assertEqual(_related_genres("rock", known),
                         ["Punk Rock", "Classic Rock"])
        self.assertNotIn("Rockabilly", _related_genres("rock", known))

    def test_the_whole_genre_list_is_searched_but_never_recited(self):
        from call.tools.vocabulary import _ALL_GENRES, _OFFER

        # 40 was hiding 854 of the operator's 894 genres — including
        # Instrumental Jazz, Bebop and Shoegaze.
        self.assertGreater(_ALL_GENRES, 894)
        # And the model never sees hundreds of words it cannot read out.
        self.assertLessEqual(_OFFER, 8)
        station = self._ByGenre({}, genres=["Rock"])
        tools = _build(ALL_ON, station)
        asyncio.run(tools["subwave_browse_library"](genre="nope"))
        limit = [kw for kind, kw in station.asked if kind == "genres"][0]
        self.assertEqual(limit, _ALL_GENRES)


class TestAFailedReadNeverBecomesAFactAboutTheMusic(unittest.TestCase):
    """The bug class behind the 2026-08-20 call, pinned across the reads.

    `current_lyrics` collapsed a 404 into "an instrumental, or the station has
    none indexed" — a sentence describing the RECORD — and a caller was told a
    vocal track had no words, eleven times, on a station whose lyrics endpoint
    does not exist at all.

    The audit that followed found the rest of these already careful:
    `search_library` learned it on 2026-08-19 (`None` for a failed read, `[]`
    for a real miss, after a caller was told their artist wasn't in a library
    holding a hundred of their tracks and said "bullshit"), and the discovery
    wrappers each name the unreadable case in their own words. This class
    exists so that stays true — the failure is cheap to reintroduce, because
    "no rows" and "couldn't read" are the same empty list right up until
    somebody writes the sentence.
    """

    def _tools(self, station):
        return _build(ALL_ON, station)

    def test_an_unreadable_library_is_not_an_empty_library(self):
        # browse_library's station read returns {} when it fails.
        tool = self._tools(_Station(browse={}))["subwave_browse_library"]
        out = asyncio.run(tool(genre="Jazz")).lower()
        self.assertIn("couldn't read", out)
        # It must not tell the caller the shelf is bare.
        for claim in ("nothing", "no tracks", "haven't got"):
            self.assertNotIn(claim, out)

    def test_an_unreadable_play_log_does_not_settle_whether_it_aired(self):
        tool = self._tools(_Station(history=[]))["subwave_already_played"]
        out = asyncio.run(tool()).lower()
        self.assertIn("isn't readable", out)
        # The whole point: it may not rule the record IN or OUT.
        self.assertIn("don't claim a record did or didn't air", out)

    def test_an_unreadable_favourites_list_is_not_an_unloved_station(self):
        tool = self._tools(_Station(liked=[]))["subwave_station_favourites"]
        out = asyncio.run(tool()).lower()
        self.assertIn("isn't readable", out)
        self.assertIn("rather than inventing one", out)

    def test_a_station_that_cannot_sound_search_is_not_a_library_without_the_vibe(self):
        # Already the careful case, and the one the others were measured
        # against: the station is asked whether the capability exists at all
        # before anything is said about the music.
        station = _Station(sound=[], sound_available=False)
        out = asyncio.run(self._tools(station)["subwave_search_by_sound"]("dreamy"))
        self.assertIn("fact about the STATION", out)
        self.assertIn("Do not say there's nothing like that", out)


class TestAResultNeverNamesAToolThisLineHasNot(unittest.TestCase):
    """A tool's own RESULT is an instruction, and it has to ride the switches.

    The drill at the shipped defaults (GATES=shipped TIER=open, 2026-09-17)
    caught the sound search answering with "queue the exact one they pick with
    subwave_queue_track" on a line where `allow_exact_queue` is off. The DJ
    did exactly as it was told, the call surface refused a tool it had never
    been given, and the DJ then told the caller the record had landed anyway.

    That is the mimed action `OFF_LIST` exists to prevent, arriving through
    the one channel nothing was watching. The prompt's rules already ride
    their switches (TestActionRulesRideTheirSwitches); the strings a tool
    hands back did not, and they arrive LAST, so they win.

    The claim is deliberately general rather than a list of the four sites
    that were wrong: any future results string naming a tool is checked the
    day it lands.
    """

    ROW = {"id": "t1", "title": "On the Nature of Daylight",
           "artist": "Max Richter", "year": 2004}

    # What an anonymous caller meets on a default deployment, and the two
    # shapes either side of it. `allow_exact_queue` is off in the first two
    # on purpose: that is the shipped default, and every test above this one
    # runs there without ever reading what the results say.
    SHAPES = {
        "shipped defaults, anonymous caller": {
            "allow_sound_search": True, "allow_library_search": True,
            "allow_requests": True},
        "a line that cannot queue at all": {
            "allow_sound_search": True, "allow_library_search": True},
        "a vibe search with no name search behind it": {
            "allow_sound_search": True, "allow_requests": True},
        "nothing switched on at all": {},
        "everything the operator can grant": {
            "allow_sound_search": True, "allow_library_search": True,
            "allow_requests": True, "allow_exact_queue": True,
            "allow_album_queue": True, "allow_cancel_queue": True},
    }

    def _surface(self, cfg: dict) -> set:
        """Every tool name this call line actually offers.

        The registry's own answer, not a guess: it is what the MCP server is
        handed and what the panel prints, and a separate test already pins it
        against what the worker builds.
        """
        from call.tools import registry

        with _with_credentials():
            return (set(registry.local_tool_names(cfg))
                    | set(registry.mcp_allowlist(cfg)))

    def _loaded(self):
        return _Station(sound=[self.ROW], neighbours=[self.ROW],
                        browse={"rows": [self.ROW], "total": 1,
                                "moodVocab": ["calm"]},
                        now={"id": "t1", "title": "On the Nature of Daylight",
                             "artist": "Max Richter"},
                        liked=[self.ROW], history=[self.ROW],
                        genres=["Ambient"])

    def _everything_said(self, cfg: dict, station) -> list:
        """(tool name, where, text) for every string a call line can meet."""
        import inspect

        said = []
        for name, tool in _build(cfg, station).items():
            said.append((name, "its description", tool.info.description or ""))
            kwargs = {}
            for arg, p in inspect.signature(tool).parameters.items():
                if p.default is inspect.Parameter.empty:
                    kwargs[arg] = 0 if p.annotation is int else "dreamy"
            said.append((name, "a result", asyncio.run(tool(**kwargs))))
        return said

    def test_a_line_with_nothing_is_still_told_what_to_do(self):
        """The third answer, which a fallback usually forgets.

        A results string that simply goes quiet when the line cannot queue
        leaves the DJ to improvise, which is the same failure by a longer
        route. Each of these has to say the honest thing out loud.
        """
        from call.tools import next_move

        with _with_credentials():
            self.assertIn("Nothing on this line can put a record in the queue",
                          next_move.queue_this_row({}))
            self.assertIn("no other way to look by feel",
                          next_move.another_way_to_look({}))
            # This one always has somewhere to send the model: the tool that
            # needs an id only exists on a line with the sound search.
            self.assertIn("subwave_search_by_sound",
                          next_move.where_an_id_comes_from({}))

    def test_no_result_or_description_names_a_tool_that_is_not_there(self):
        import re

        offences = []
        for shape, cfg in self.SHAPES.items():
            surface = self._surface(cfg)
            # Both halves of every tool: the answer when the station has
            # something (where a list ends "now queue it") and the answer
            # when it has nothing (where a miss ends "put a request in").
            for station in (self._loaded(), _Station()):
                for name, where, text in self._everything_said(cfg, station):
                    for named in set(re.findall(r"subwave_[a-z_]+", text)):
                        if named in surface or named == name:
                            continue
                        offences.append(f"{shape}: {name} names {named} "
                                        f"in {where}")
        self.assertEqual(sorted(set(offences)), [],
                         "\n  " + "\n  ".join(sorted(set(offences))))


class TestAFoundRecordIsNotAQueuedOne(unittest.TestCase):
    """Drill on the deployed 1.0.1, 2026-11-16, at the shipped defaults with
    an anonymous caller. "Play Dreams by Fleetwood Mac for me": the DJ ran
    the name search, got `1 result(s): "Dreams" by Fleetwood Mac`, and said
    "that's in the queue for you" with no request made — three rounds in
    three. In one the request never happened at all while the DJ answered
    "it did, just confirmed it".

    The listing ended at the listing. It now ends by saying it was a lookup
    and naming the tool that does the rest, on the same switch-riding rule
    as every other results string here."""

    SHAPES = TestAResultNeverNamesAToolThisLineHasNot.SHAPES

    def _surface(self, cfg):
        from call.tools import registry

        with _with_credentials():
            return (set(registry.local_tool_names(cfg))
                    | set(registry.mcp_allowlist(cfg)))

    def test_it_names_only_a_tool_the_line_has(self):
        import re

        from call.tools import next_move

        for label, cfg in self.SHAPES.items():
            with self.subTest(label), _with_credentials():
                said = next_move.a_lookup_is_not_a_request(cfg)
                self.assertIn("LOOKUP", said)
                named = set(re.findall(r"subwave_[a-z_]+", said))
                self.assertLessEqual(named, self._surface(cfg), said)

    def test_each_line_is_told_its_own_next_move(self):
        from call.tools import next_move

        with _with_credentials():
            shipped = next_move.a_lookup_is_not_a_request(
                self.SHAPES["shipped defaults, anonymous caller"])
            granted = next_move.a_lookup_is_not_a_request(
                self.SHAPES["everything the operator can grant"])
            nothing = next_move.a_lookup_is_not_a_request(
                self.SHAPES["a line that cannot queue at all"])
        self.assertIn("subwave_request_song", shipped)
        self.assertIn("NOTHING is queued or requested yet", shipped)
        self.assertIn("subwave_queue_track", granted)
        self.assertNotIn("subwave_", nothing)
        self.assertIn("never that it is lined up", nothing)
        # The condition is the caller's ASK, not the hit: "have you got
        # anything by them?" is a question to answer, not a record to queue.
        for said in (shipped, granted):
            self.assertIn("If the caller asked you to PLAY", said)
            self.assertIn("If they only asked what you have", said)

    def test_the_name_search_ends_on_it(self):
        from call.actions import CallActions
        from call.tools import music

        class _Racks:
            async def search_library(self, q, offset=0, limit=30):
                return [{"id": "t2", "title": "Dreams",
                         "artist": "Fleetwood Mac"}]

        cfg = {"allow_library_search": True, "allow_requests": True}
        orig = music.library_search_needs_mcp
        music.library_search_needs_mcp = lambda: False
        try:
            with _with_credentials():
                tools = music.build_library_tools(cfg, _Racks(), CallActions(5))
                tool = next(t for t in tools
                            if t.info.name == "subwave_search_library")
                out = asyncio.run(tool(q="Dreams Fleetwood Mac"))
        finally:
            music.library_search_needs_mcp = orig
        self.assertIn("1 result(s)", out)
        # LAST: the model acts on what it read last.
        self.assertTrue(out.rstrip().endswith("just tell them."), out[-160:])
        self.assertIn("NOTHING is queued or requested yet", out)

