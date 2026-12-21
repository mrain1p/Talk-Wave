"""Actions that make the on-air DJ produce sound.

Always local wrappers, never raw MCP. Two reasons: the wrappers hold the
overlap guard, and MCP's session timeout is shorter than a segment takes to
run — which turned a segment that was audibly playing into "that didn't work"
for the caller.
"""

from __future__ import annotations

import logging

from station import StationClient, booth_spoken_text

from ..actions import CallActions, one_copy
from ..air import OnAirGuard, speaking_secs
from .placed import (already_placed, caller_record_row, missed_text,
                     placed_reply, refused_why)
from .shows import match_show, _show_miss

log = logging.getLogger("callin.agent")



# How long a segment or beat, keyed by its NAME alone, counts as already sent.
# Long enough to swallow a parallel group and the nudge-driven repeat a turn
# later (seconds apart on the 2026-12-04 drill); short enough that a second
# dedication for someone else, or the weather asked for again, still runs —
# the name is the same, the ask is not (review, 2026-12-05).
ONE_COPY_NAMED_SECS = 90.0


def build_on_air_tools(
    cfg: dict,
    station: StationClient,
    actions: CallActions,
    guard: OnAirGuard,
    guarded: bool = True,
    skills: list[str] | None = None,
    switched_off: dict[str, str] | None = None,
) -> list:
    """On-air actions that keep the call and the broadcast from colliding.

    The call DJ and the on-air DJ are the same persona, so the two can end up
    talking at once. Rather than blocking the action (which just makes the DJ
    seem broken to the caller), these wait for the air to clear if it's busy,
    fire the action, then tell the agent to step back from the call while it
    plays — with a word to the caller either side, the way a real presenter
    would say "hold on, I'm on air".

    With the guard off the wrappers still stand in for the raw MCP tools —
    they're what keeps a slow-but-successful station action from being
    reported to the caller as a failure.
    """
    from livekit.agents import llm as lk_llm

    # How long the station will be talking is sized from the words it told us:
    # both /dj/say and /dj/skill return the text they are about to speak. The
    # formula (`speaking_secs`) lives in ..air so the guard's own poll sizes
    # its hold the same way — two definitions of "how long does speech take"
    # is how the tools and the reply gate end up disagreeing about whether
    # the air is busy.

    async def wait_for_clear_air() -> float:
        """Block until the on-air DJ stops. One source of truth (the guard),
        so a tool can't decide the air is clear while the reply gate thinks
        it's busy. Capped shorter than the guard's own limit — a caller
        waiting on an action they asked for needs an answer sooner."""
        if not guarded:
            return 0.0
        return await guard.wait_until_clear(timeout=20.0)

    def waited_note(waited: float, unconfirmed: bool = False) -> str:
        note = f"Waited {waited:.0f}s for the air to clear. " if waited >= 2 else ""
        # A slow confirmation is not a failure: the station took the action,
        # it just hadn't finished answering. Say it went through.
        if unconfirmed:
            note += "The station was slow to confirm, but it has gone through. "
        return note

    def after_action(
        what: str, waited: float, unconfirmed: bool = False, secs: int = 25
    ) -> str:
        note = waited_note(waited, unconfirmed)
        if not guarded:
            return (
                f"{note}{what} has been HANDED TO THE BOOTH and airs in a moment, "
                "in your own voice. It has NOT been heard yet — 'that went out "
                "already, everyone heard it' is false at this instant and the "
                "caller can check. Say it's on its way, in your own words."
            )
        if unconfirmed:
            # No honest number exists: the station accepted it but had not
            # aired it when it answered. The Ash call read the sized guess out
            # loud ("about twelve seconds") and the delivery landed after the
            # guess expired — over the DJ's next line.
            return (
                f"{note}{what} is about to go out on air, in your own voice — the "
                "station is lining it up now, so it may be a short moment. Tell "
                "the caller briefly that you're on air for a moment, then stay "
                "quiet until it's done — do not talk over yourself, and do not "
                "promise how long it takes. When it finishes, come back to them "
                "and pick the conversation up where you left it."
            )
        return (
            f"{note}{what} is going out on air now, in your own voice, and it runs "
            f"about {secs} seconds. You cannot be in two places at once: tell the "
            "caller briefly that you're on air for a moment, then stay quiet until "
            "it's done — do not talk over yourself. When it finishes, come back to "
            "them and pick the conversation up where you left it."
        )

    def hold_the_floor(result: dict, secs: int, spoken: str) -> None:
        """Close the reply gate for what the station is about to say. An
        UNCONFIRMED delivery was accepted but had not aired when the station
        answered, so a countdown from here measures the wrong thing (the Ash
        call's hold expired before the delivery began): it holds until the
        station's log shows it. One helper since the review of 2026-11-15 —
        dj_segment kept its own copy, without the pending branch."""
        if result.get("unconfirmed"):
            guard.mark_pending_air(spoken)
        else:
            guard.mark_on_air(secs, spoken=spoken)

    tools = []

    if cfg.get("allow_announcements"):
        @lk_llm.function_tool(name="subwave_dj_announce")
        @one_copy(actions, "announce", "message")
        async def announce(message: str, mode: str = "styled",
                           before_their_record: bool = False) -> str:
            """Put a short line on air, read by the on-air DJ in its own voice.
            Use for shoutouts, dedications, or anything from the call worth
            sharing with listeners. Pass `before_their_record=True` for a
            dedication that goes WITH the record this call just queued: it
            is held and airs as that song starts, not now, read out EXACTLY
            as you write it — the finished words, short, never an
            instruction like "give Jen a shoutout". Write names and
            titles in their established Latin form (Ulfuls, Jay Chou) — the
            booth's voice does not read Han, kana or Hangul: those characters
            are dropped from the aired audio, not spoken."""
            missed = ""
            if before_their_record:
                qid, title, why = await caller_record_row(station, actions)
                if qid and qid in actions.placed_before:
                    # One held line per record. The drill (2026-12-13): asked
                    # "so she'll hear it?", the DJ reassured, the promise guard
                    # read the reassurance as a claim with no tool, and the DJ
                    # placed a SECOND birthday line before the same song.
                    return already_placed(title)
                if qid:
                    # RAW, whatever the model asked: a held line is the call
                    # DJ's own words in the same persona, and styled let the
                    # station's writer turn "Happy birthday to Jen! This
                    # one's for you." into 28 seconds about the dog and a
                    # glovebox, the birthday buried in the middle (live
                    # drill, 2026-12-13).
                    result = await station.dj_say(message, mode="raw",
                                                  kind="callin", before=qid)
                    if result.get("ok") and result.get("placed"):
                        actions.placed_before.add(qid)
                        actions.note("announcement",
                                     f"{message[:100]} (before {title[:40]})")
                        return placed_reply(title, result)
                    if result.get("ok"):
                        # Accepted but not held: it is airing now.
                        return after_announce(
                            result, message, 0.0,
                            "the station took it but did not hold it")
                    if not result.get("placement_refused"):
                        return actions.station_refused(result, "That didn't go out") + " The caller has been shown the refusal on a card."
                    why = refused_why(result)
                missed = why or "the station could not place it"
            waited = await wait_for_clear_air()
            result = await station.dj_say(message, mode=mode, kind="callin")
            return after_announce(result, message, waited, missed)

        def missed_reply(missed: str, waited: float, unconfirmed: bool,
                         secs: int) -> str:
            """A dedication that could not wait for the caller's song and
            airs now — the wording is placed.missed_text's."""
            return (missed_text(missed, guarded, unconfirmed, secs) + " "
                    + waited_note(waited, unconfirmed)).rstrip()

        def after_announce(result: dict, message: str, waited: float,
                           missed: str = "") -> str:
            if not result.get("ok"):
                return actions.station_refused(result, "That didn't go out") + " The caller has been shown the refusal on a card."
            actions.note("announcement", message[:120])
            # The gate closes now, not when the station log catches up — and
            # stays closed for as long as the station will actually be talking.
            # The spoken words ride along so the come-back line can nod at them.
            spoken = result.get("spoken") or message
            # What the booth will actually say: its TTS boundary drops native
            # script (#1455) before speaking, so the hold is sized from the
            # SURVIVING text — a mostly-native line airs short, and a hold
            # sized from the unspoken characters would gag the DJ over dead
            # air. Keyed on the styled `spoken`, not our input: the station
            # rewrites the words in styled mode, and what matters is what
            # reached its renderer. An entirely-scrubbed line falls back to
            # the original for a conservative hold.
            aired = booth_spoken_text(spoken)
            secs = speaking_secs(aired or spoken, 25)
            hold_the_floor(result, secs, spoken)
            if missed:
                out = missed_reply(missed, waited,
                                   bool(result.get("unconfirmed")), secs)
            else:
                out = after_action("Your announcement", waited,
                                   result.get("unconfirmed"), secs)
                # The drill (2026-12-13), 2 runs of 3: told the line had gone
                # to the booth, the DJ promised it "as this track starts to
                # fade". It goes out over the record playing. No exception
                # for a station that talks between tracks: a line from this
                # call is a manual trigger, exempt from that window (the
                # briefing's own talk-window line says so), and naming the
                # exception sent the model straight back to "as it fades".
                out += (" It airs over the record playing now, not when the "
                        "song ends.")
            if aired != spoken:
                # The station took the line, but part of it will not be heard
                # — the caller must not be told their name went out in its
                # own script when what aired was the Latin text around it.
                out += (
                    " One caution: the booth dropped the native-script "
                    "characters from that line — they were not aired, not "
                    "spoken. If a name matters, put it through again in its "
                    "Latin form."
                )
            return out

        tools.append(announce)

    if cfg.get("allow_skills"):
        # The segments this DJ may run, as prepare() narrowed them: enabled,
        # ready, and assigned to the persona on air. The station's own manual
        # trigger honours NONE of that — it is documented as an operator
        # override and runs a skill even when it is switched off — so this is
        # the only place the operator's intent survives a caller asking.
        # `switched_off` is what those gates dropped, name → why, so a model
        # that names one anyway hears the real reason and stops.
        runnable = [str(s) for s in (skills or []) if str(s or "").strip()]
        gated = {str(k): str(v) for k, v in (switched_off or {}).items()}

        @lk_llm.function_tool(name="subwave_run_skill")
        @one_copy(actions, "skill", "name", window=ONE_COPY_NAMED_SECS)
        async def run_skill(name: str) -> str:
            """Run one of the station's own segments on air by name — for
            example weather, news, dedication, shoutout, storytime."""
            wanted = str(name or "").strip()
            if wanted in gated and wanted not in runnable:
                # The station's own gate, honoured HERE — `POST /dj/skill` is an
                # operator override and would run a switched-off segment anyway.
                return (
                    f"The station has the {wanted} segment switched off tonight "
                    f"({gated[wanted]}). Do NOT run it or try another name for "
                    "the same thing — tell the caller plainly it isn't on tonight"
                    + (f"; yours are: {', '.join(runnable)}." if runnable else ".")
                )
            if runnable and wanted not in runnable:
                # Refused HERE rather than at the station, which would have run
                # it: the station's manual trigger ignores the enabled flag on
                # purpose. Naming the real list matters — a bare "no" sends the
                # model round again with a synonym.
                return (
                    f"'{wanted}' is not a segment you can run tonight. Yours "
                    f"are: {', '.join(runnable)}. Either run one of those or "
                    "tell the caller it isn't part of this show — do NOT try "
                    "another name for the same thing."
                )
            if not runnable:
                return (
                    "You have no segments to run on this show — the station's "
                    "list came back empty or none are assigned to you tonight. "
                    "Say so plainly rather than guessing at a name."
                )
            waited = await wait_for_clear_air()
            result = await station.run_skill(name)
            if not result.get("ok"):
                return actions.station_refused(result, "That segment didn't run")
            if result.get("deferred") is True:
                # HELD, not stood down — SUB/WAVE 1.15's pause-and-talk
                # (#1645): on a show that opted in, a segment longer than
                # the station's threshold waits for the record to END and
                # airs in the clear. It comes back `aired: false, queued:
                # true, deferred: true`, which the stand-down branch below
                # read as "nothing is coming" — the one answer that is
                # wrong. No hold here: the air is busy LATER, and the guard
                # hears the station's own voice events when it is.
                actions.note("skill", name)
                return (
                    f"The {name} segment is accepted and HELD: this show "
                    "runs long segments as pause-and-talk breaks, so it goes "
                    "out when the record playing now ENDS — in the clear, "
                    "not over the music — and not this second. Tell the "
                    "caller it's coming up after this song, in your own "
                    "words; don't promise a time, and don't go quiet now — "
                    "the air is yours until it starts."
                )
            if result.get("aired") is False:
                # Station 1.8's stand-down (their #1416): the skill ran, looked
                # at what it fetched, and had nothing worth saying — a 200 with
                # `aired: false` and the reason, NOT an error. Before this
                # branch, that answer counted as success: the DJ told the
                # caller a segment was coming and the guard held the floor for
                # a minute of nothing. Strict `is False` on purpose — stations
                # older than 1.8 send no `aired` field at all, and absent must
                # keep meaning "it ran" or every segment on them goes silent.
                why = str(result.get("reason") or "").strip()
                return (
                    f"The {name} segment looked at what it had and chose not "
                    f"to air anything{' — ' + why if why else ''}. "
                    "Nothing is coming. Tell the caller that plainly, in your "
                    "own voice — do not promise it will play later."
                )
            actions.note("skill", name)
            # Segments run far longer than an announcement — a fixed 25s hold
            # reopened the gate mid-delivery and the DJ talked over its own
            # voice on the broadcast. 60s is the fallback when the station
            # doesn't tell us what it said.
            secs = speaking_secs(result.get("spoken"), 60)
            hold_the_floor(result, secs, result.get("spoken") or "")
            return after_action(
                f"The {name} segment", waited, result.get("unconfirmed"), secs)

        tools.append(run_skill)

    # --- station-wide, opt-in ---------------------------------------------
    # Both of these reach every listener rather than just the caller, which is
    # why they are off by default. They are wrappers rather than allowlisted
    # MCP tools on purpose: only a wrapper consults the per-call action cap,
    # so served over MCP they would be unlimited.

    if cfg.get("allow_dj_segment"):
        @lk_llm.function_tool(name="subwave_dj_segment")
        @one_copy(actions, "segment", "type", window=ONE_COPY_NAMED_SECS)
        async def dj_segment(type: str) -> str:
            """Fire one of the station's scripted beats on air: station-id,
            hourly, link, banter, or a programme-intro/feature/outro. A caller
            asking for a station ID or the top of the hour by name means THIS
            tool, not an announcement — an announcement is you improvising a
            line; this is the station's own produced beat, and they asked for
            the real one. Otherwise these are the programme's furniture, not a
            listener request — reach for one only when the moment genuinely
            calls for it."""
            waited = await wait_for_clear_air()
            result = await station.dj_segment(type)
            if not result.get("ok"):
                return actions.station_refused(result, "That segment didn't fire")
            actions.note("segment", type)
            secs = speaking_secs(result.get("spoken"), 30)
            hold_the_floor(result, secs, result.get("spoken") or "")
            return after_action(
                f"The {type} beat", waited, result.get("unconfirmed"), secs)

        tools.append(dj_segment)

    if cfg.get("allow_skip_track"):
        @lk_llm.function_tool(name="subwave_skip_track")
        async def skip_track() -> str:
            """Cut the track that is playing right now and move to the next
            one. This affects EVERYONE listening, not just the caller, so use
            it when they have actually asked — never to make room for
            something you are queueing."""
            if actions.at_limit():
                return actions.refusal()
            # Targeted (SUB/WAVE #2023): name the track the caller is hearing,
            # so a song that ended between their ask and this call is not
            # answered by cutting the NEXT one — or the ident — short. A
            # station without the id, or an older station, gets the bare skip.
            try:
                on_air = ((await station.now_playing()) or {}).get("nowPlaying") or {}
                expect = str(on_air.get("subsonic_id") or "").strip() or None
            except Exception:                                   # noqa: BLE001
                expect = None
            result = await station.skip_track(expect_id=expect)
            if not result.get("ok"):
                reason = str(result.get("reason") or "")
                if reason == "track-changed":
                    actions.denied("refused", str(result.get("error") or reason))
                    return ("Nothing was skipped: that track had ALREADY ended "
                            "on its own and the next one is playing. Tell the "
                            "caller it moved on by itself — do not say you "
                            "skipped it, and do not skip again unless they ask "
                            "about what is on NOW.")
                if reason in ("jingle-on-air", "bed-on-air", "break-on-air"):
                    actions.denied("refused", str(result.get("error") or reason))
                    return ("Nothing was skipped: the song is over and the "
                            "station is in its own break after it (a jingle, a "
                            "bed or a pause-and-talk), which a skip does not "
                            "cut. Tell the caller the track is done and the "
                            "next one is on its way — do not claim a skip.")
                return actions.station_refused(result, "That didn't skip")
            if result.get("ending"):
                # The station's fade said the song ends on its own sooner than a fade would,
                # or a fade was already running: nothing was cut, and nothing needed to be.
                # Not an action — a slot is not spent on a song that was leaving anyway.
                return ("Nothing needed cutting: that track is in its last few seconds and "
                        "is ending on its own right now. Tell the caller it's on its way "
                        "out — do not say you skipped it.")
            actions.note("skip", "current track")
            # No hold: skipping makes no speech of its own, so the DJ can keep
            # talking. The next track simply starts.
            if result.get("faded"):
                return (
                    "Done — the station is fading that track out now, and the next one "
                    "comes in as the fade ends. Say so in your own words, and remember "
                    "everyone listening just had it cut short."
                )
            return (
                "Done — that track is ended and the next one is coming in. "
                "Say so in your own words, and remember everyone listening "
                "just had it cut short."
            )

        tools.append(skip_track)

    if cfg.get("allow_takeover"):
        # The furthest-reaching thing on this line. Not because it is loud —
        # it makes no sound of its own — but because it is the only one whose
        # effect outlives the call: everything else here is over in a minute,
        # and this changes what the station IS for the next hour.
        @lk_llm.function_tool(name="subwave_takeover_show")
        @one_copy(actions, "takeover", "show", "minutes", "until_schedule")
        async def takeover_show(show: str, minutes: int = 60,
                                until_schedule: bool = False) -> str:
            """Put a different show on air, ahead of the schedule, for a while.
            THIS is the tool for "change the DJ", "put Wade on", "switch to
            the jazz show" — a show change is never a song request. `show` is
            the show's name as the caller said it (a DJ's name finds their
            show). `minutes` defaults to an hour — pass more ONLY if they
            asked for longer. Pass `until_schedule=True` INSTEAD when they ask
            for it to run until the next show would have started anyway ("keep
            him on till his slot ends") — the station works the window out and
            `minutes` is ignored. This changes what EVERYONE hears, not just
            this caller, and it outlasts the call, so use it when they have
            actually asked for it."""

            shows = (await station.schedule()).get("shows") or []
            if not shows:
                return (
                    "I can't read the station's show list, so there's nothing to "
                    "put on. Tell the caller plainly — do not guess at a name."
                )
            # The people as well as the programmes: a caller naming a DJ is
            # the commonest way this is asked, and it used to miss entirely.
            personas = await station.personas()
            picked = match_show(shows, show, personas)
            if not picked:
                # Both rosters still reach the model on a real miss — a DJ
                # told only the show names invents a roster from them, which
                # is how a real persona got denied three times. But a miss
                # that is a near miss, or a DJ with several shows, says so
                # instead: see _show_miss.
                return _show_miss(shows, show, personas)
            # Whose show it is. The station knows; the DJ was guessing, and
            # guessed wrong on air — see the note on the receipt below.
            who = ""
            pid = str(picked.get("personaId") or "")
            for person in personas:
                if str(person.get("id") or "") == pid:
                    who = str(person.get("name") or "").strip()
                    break

            asked = int(minutes or 0) or 60
            window = max(StationClient.TAKEOVER_MIN_MINUTES,
                         min(StationClient.TAKEOVER_MAX_MINUTES, asked))
            # UNTIL THE GRID WOULD HAVE MOVED ON (#1610). The station resolves
            # the window itself and REFUSES `minutes` in that mode, so nothing
            # is clamped and nothing is guessed. A station without the option
            # answers 400 and we say so plainly rather than silently pinning a
            # fixed hour the caller did not ask for.
            if until_schedule:
                ends = await station.next_schedule_change()
                result = await station.pin_show(picked.get("id"), 0,
                                                until="schedule-change")
                if not result.get("ok"):
                    return actions.station_refused(
                        result, "That takeover didn't go through. If the "
                        "station wouldn't take 'until the schedule changes', "
                        "ask them how long they want instead and use minutes")
                name = str(picked.get("name") or "that show").strip()
                actions.note("takeover", f"{name} until the schedule changes")
                mins = ends.get("minutes") if isinstance(ends, dict) else None
                how_long = (f" That is about {int(mins)} minutes from now."
                            if isinstance(mins, (int, float)) and mins else
                            " Don't put a time on it — the station has not "
                            "said how long that is.")
                whose_ = f" That is {who}'s show." if who else ""
                return (
                    f"Done — {name} is on until the schedule would have "
                    f"changed anyway.{how_long}{whose_} It takes over at the "
                    "end of the record playing now, not this second. Everyone "
                    "listening is about to get a different show, so say so in "
                    "your own words."
                )
            result = await station.pin_show(picked.get("id"), window)
            if not result.get("ok"):
                return actions.station_refused(result, "That takeover didn't go through")
            name = str(picked.get("name") or "that show").strip()
            actions.note("takeover", f"{name} for {window} min")
            # Said out loud because the caller will otherwise be told the show
            # has "just started" while the current record is still playing —
            # the station airs the handover at the next track boundary.
            corrected = ""
            if window != asked:
                corrected = (
                    f" They asked for {asked}; the desk only allows "
                    f"{StationClient.TAKEOVER_MIN_MINUTES}–"
                    f"{StationClient.TAKEOVER_MAX_MINUTES} minutes, so it's "
                    f"{window}. Say the real number."
                )
            # WHOSE show, in the receipt. Observed twice, 2026-08-14: the
            # caller said "change the dj to duke", the model passed a show
            # name it had picked itself (THE OVERLOOK — Cliff's), the pin
            # worked exactly as asked, and the DJ then told the caller "Duke
            # is taking over with The Overlook". Nothing in the loop could
            # catch it: the argument was a real show, so `match_show` was
            # right to resolve it, and the receipt only ever said which SHOW
            # was pinned. The station knows who presents it, so say so here
            # and the model can check its own work against the thing it was
            # actually asked for.
            whose = f" That is {who}'s show." if who else ""
            check = (
                f" The caller asked for a DJ — if {who} is not who they named, "
                "you have pinned the wrong show: tell them plainly and put the "
                "right one on." if who else "")
            return (
                f"Done — {name} is pinned for the next {window} minutes, and the "
                f"schedule picks up again after that.{whose}{corrected} It takes "
                "over at the end of the record that's playing now, not this "
                "second, so don't say it has already started. Everyone listening "
                "is about to get a different show, so say so in your own words — "
                f"and name whose show it is, not whose you assumed.{check}"
            )

        tools.append(takeover_show)

        @lk_llm.function_tool(name="subwave_cancel_takeover")
        async def cancel_takeover() -> str:
            """Cancel a show takeover early and hand the schedule back. Use
            when the caller asks to undo one, or asks for normal programming
            back. Harmless if nothing is pinned."""
            if actions.at_limit():
                return actions.refusal()
            # READ FIRST, as clear_steer does. Clearing an empty override
            # succeeds at the station, so this used to say "the takeover is
            # off", spend an action and write "takeover lifted" into the day
            # log later callers hear, with nothing pinned at all (review,
            # 2026-11-28). Only a schedule that SAYS nothing is pinned stops
            # it here; one that cannot be read, or carries no override field,
            # goes ahead as before.
            try:
                sched = await station.schedule() or {}
            except Exception:                                  # noqa: BLE001
                sched = {}
            if isinstance(sched, dict) and "override" in sched:
                pinned = sched.get("override") or {}
                if not (pinned.get("showId") or pinned.get("until")
                        or pinned.get("expiresAt")):
                    return (
                        "Nothing is pinned — no takeover is running, so there "
                        "was nothing to cancel and the schedule is already in "
                        "charge. If the caller means a steer (the station "
                        "leaning a mood or a playlist), that is a different "
                        "thing. Say so plainly; do not claim you changed "
                        "anything."
                    )
            result = await station.clear_pinned_show()
            if not result.get("ok"):
                return actions.station_refused(result, "That didn't cancel")
            actions.note("takeover lifted", "back to the weekly schedule")
            # Undone, so the same pin is a new ask again, not ALREADY pinned.
            actions.forget_sent("takeover")
            return (
                "Done — the takeover is off and the weekly schedule is back. Like "
                "the pin itself, it lands at the end of the current record rather "
                "than this second. Say so in your own words."
            )

        tools.append(cancel_takeover)

    # SUB/WAVE 1.31's steer — its own module, one file under the ceiling here.
    from .steer import build_steer_tools
    tools.extend(build_steer_tools(cfg, station, actions))

    return tools


