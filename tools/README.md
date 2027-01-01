# The instruments

**In plain words:** these are the scripts for testing and measuring Talk Wave: placing pretend calls, checking the pages in a browser, timing a model. This page says which one answers which question, so you pick the right one first time. Back to the [README](../README.md).

Four of these place or simulate a call and it has never been written down which one to reach for, so the answer has lived in whoever last used one. That cost real time: `tools/tool_eval.py` was maintained for months alongside a harness that already subsumed it, and was only retired at 0.10.146 once somebody compared them.

Pick by what you are trying to find out.

## Is the DJ making the right decisions?

**[`agent-worker/scripted_call.py`](../agent-worker/scripted_call.py)** — not in this directory, and still the one you want most of the time. Typed caller turns against the REAL brain: the live prompt, the production tool objects, the operator's own model and settings, with every station write swapped for a recorder. It grades itself, repeats for a rate, and can drop a named prompt section to measure what that section is worth. No audio, no LiveKit, no room. Read its docstring for the scenario sets and the levers; run it inside the deployed worker so you are measuring the DJ the operator actually has.

**[`prompt_report.py`](prompt_report.py)** — what that prompt costs, section by section, priced from the same list `rules()` assembles from. Run it before and after any conduct edit; it is the only thing that can say a rewrite made the prompt bigger.

## Does a real call work?

These three all place genuine calls, and they differ in what they bring with them.

**[`call_harness.py`](call_harness.py)** — ONE call against whatever stack is already running, with a stopwatch on every leg. The quickest way to answer "did that change break answering the phone", and the smallest thing that would have caught the endpointing gap that reached a tester's fork.

**[`call_scenarios.py`](call_scenarios.py)** — boots its OWN stack on scratch settings and walks the line through every mode it has: live calls, voicemail, the fallback between them, push to talk, the timeouts, a read-only tool call. Reach for it when the question spans modes, or before a release, rather than when you are iterating on one.

**[`livecall/`](livecall/)** — everything real except the mouth, which is a WAV file Chrome is pretending is a microphone. Real STT, real TTS, real station, real air. It exists because timing questions cannot be answered any other way and a human on the line changes what is being measured — every ducking fix from 0.10.121 to 0.10.124 was sized from a run of it. Slowest to set up; the only one that can see the on-air hold.

## Does the widget actually render?

**[`widget_check.py`](widget_check.py)** — both pages plus the embed's compact mode in a real headless browser, checking what the Python suite's text reads cannot see: a page that throws on load, CSS that parsed but died (computed-style spot checks — the class of bug that once re-inflated every embed to 896px and once ate `.skinart` with 23 modules green), and the two-pages contract as the browser actually resolved it. Playwright for Python, dev-box only (`pip install playwright && playwright install chromium webkit`) — the image needs nothing. Every check runs in Chromium and again in WebKit, Safari's engine (`--browser` picks one); a row an engine cannot run prints `skip` with the reason. Boots its own stub; refuses any non-localhost base with no override flag, same rule as the call harness. Run it after any change to `web-widget/`, before a release. Proven on adoption day by recreating the comment-eats-rule incident: the suite stayed green, this failed on the exact dead rule. Since 2026-09-17 it also drives the three faces (phone, player, guide) on four surfaces — a portrait phone, a landscape phone, a folded phone's cover, the 620x544 page card — pinning what the card's design system says in words (only a face's own middle scrolls, the rail in landscape, the card's fixed size), then presses every control a caller can reach and reads back the state each should leave (the route lit, the heart filled on both faces, the theme home again, the call at its honest "Could not connect" and the card back to idle, the request posted, the week grid up, the portrait open with the name still readable, a takeover taken), and ends by killing the stub and reloading: the installed app must open with the server gone, which is the service worker's one job. With `--base` (one engine at a time) the offline check is skipped, since there is no stub of its own to take away. The stub answers `/token`, `/player/abilities` and `/player/skip` for this, and stands a refusing LiveKit client in for the SDK so the call walks its real path to the failure.

## Does the station still answer the way we read it?

**[`station_contract.py`](station_contract.py)** — reads the running station through Talk Wave's own client and names every field the code relies on that is not there. Every read is best-effort, so a field the station moved reads as an empty answer and nothing fails; this is how you find out. Read-only. Run it inside the deployed web container, or from `agent-worker/` with a `.env` pointing at the station; worth running after any SUB/WAVE update. `upstream_drift.py` reads the station's source, this reads the station itself.

## What actually happened on the line?

**[`fetch_records.py`](fetch_records.py)** — the finished-call records, fetched over the panel's own HTTP auth and printed as conversations: problems up top, turns and tool runs merged in time order. Built after the 2026-08-27 text-exchange review cost an evening of hand-SSH and raw JSON for a question the records already answered. `save` archives them into `livecall/records-archive/` (gitignored — caller words never reach the public repo) before the server's 20-record window rotates them away. The `talkwave-records` skill carries the reading guide.

## Everything else

**[`panel_dev_server.py`](panel_dev_server.py)** — the widget and panel against a fake backend, for driving them in a browser without a stack. Dev only, and it lives here so the Dockerfile cannot ship it.

**[`release_check.py`](release_check.py)** — whether what is about to reach `main` is a release: shipped code carries a higher `APP_VERSION` and a `CHANGELOG.md` heading, and a tag names the version its commit calls itself. CI runs it on every pull request and push to `main` and on every `v*` tag, before anything installs; run it bare before opening the PR and it compares this checkout against `origin/main`. Read-only, stdlib and git.

**[`make_library_sounds.py`](make_library_sounds.py)** — run once, commit the WAVs. Synthesizes the bundled sound packs from pure maths, which is a licensing decision before it is an aesthetic one.

## `upstream_drift.py`

Diffs the vocabularies Talk Wave hand-mirrors against SUB/WAVE's own source at
HEAD. Three alignment passes have found the same disease — a constant copied
out of the station and then the station moved — and the 2026-09-07 pass spent
seven agents and ~27 minutes re-deriving by hand what this prints in one call.

```bash
python tools/upstream_drift.py            # what differs right now
python tools/upstream_drift.py --record   # …and stamp the SHA compared against
```

Checks: webhook events, `/dj/say` kinds, takeover bounds, LLM providers,
inheritable TTS engines, the MCP tool surface, per-provider default models.
Exit code 1 when anything drifted. Needs `gh` authenticated.

It also reads the station's own Connect catalogue (`connect/catalog.ts`, the
source behind its admin-gated `GET /connect/catalog`) — not as a mirror, since
most of the ~50 endpoints it advertises are nothing the DJ would call, but for
movement: an endpoint newly advertised since the last `--record` is printed as
a take-advantage candidate, and one the station stopped advertising that
`station.py` still calls counts as drift. The first read prints the whole
not-called-here inventory once.

**Not in the test suite, on purpose.** The suite is network-free by house rule,
and a test that fails because GitHub is slow teaches people to ignore failures.
`tools/upstream-drift.json` records the station SHA of the last pass, so the
next one can say what moved since rather than re-reading everything.
