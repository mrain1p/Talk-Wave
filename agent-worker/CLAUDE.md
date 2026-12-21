# agent-worker

The Python half. Two entrypoints, one package. See [docs/architecture.md](../docs/architecture.md)
for how the pieces fit together, the layer map, and the invariants that hold across both processes.

## Where things live

```
main.py            worker entrypoint — LiveKit job handler
token_server.py    the routing table, and nothing else: URL -> handler in api/
api/               the HTTP surface, one module per job
  env.py           what the environment said (LiveKit creds, port)
  wire.py          the HTTP edge — CORS, and who we believe a request is from
  auth.py          the two gates: ADMIN (panel) and GUEST (the phone)
  sessions.py      signing in to the panel: a password in, a session out
  tier_pace.py     how fast a stranger may ask the public card which tier a key earns
  tokens.py        /token, /call-ended, and the ceilings on minting
  live.py          the call card's payload; live_cache.py is what stales it
  booth.py         which record the DJ's booth note is about
  art.py           /avatar and /cover, and remembering what the station lacks
  sounds.py        ring/pickup/hold/hangup, bundled and uploaded
  widget.py        serving web-widget/, and how long a browser may keep it
  settings.py      the settings API (the store itself is ../settings.py)
  credentials.py   where a stored secret is allowed to travel
  diagnostics.py   /test/*, /prompt
  readback.py      /calls and /logs: reading back what happened, and clearing it
  hooks.py         the station's webhooks, and the warm-ping loop
  hook_receiver.py the station's pushes, received and verified
  stats.py         the listener sampler, and /stats/listeners for the charts
  station_views.py the station's own operator reads, on the panel's Diagnostics page
  chat.py          the text line's door: a WebSocket per chat, gated like the phone
  voicemail.py     staging greetings, and reading messages back
  openlines.py     the operator's buttons and status read for Open Lines
  onair.py         the mixer's fetch leg for live-call clips
  mic_air.py       the station's live mic: the loop that holds it and plays a call into it
  mic_setup.py     the panel's one press: pair with the mic, raise the station's limit
  peaks.py         the on-air record's waveform, cut to the part that airs
  player.py        the station player's listener actions: heart, request, lyrics
  guide.py         the programme guide: the station's week, shaped for the schedule card
  look.py          how the card dresses, independent of who is asking
  override.py      the dashboard's station-override card
call/
  session.py       the call object: prepare() -> start() -> greet()
  turns.py         turn-taking: when the DJ decides the caller has finished
  lifecycle.py     behaviours attached to a live session (dead air, timeout, quiet caller)
  tools/           what the DJ may do mid-call — registry.py enforces the allowlist
  record.py        the call transcript written to CALLS_PATH
  providers.py     STT/LLM/TTS construction
brain/             system-prompt assembly (assemble / briefing / conduct)
chat/              the text line: typed conversations with whoever is on air
voicemail/         the second, much smaller kind of call
openlines/         the DJ puts a subject to the audience, and knows what it asked
onair/             putting Talk Wave audio on the station's air
settings.py        layered config, re-read every call; FIELDS holds each env name and default
settings_schema.py the panel's presentation data and mirrored vocabularies, declarative only
secrets_store.py   API keys — write-only from the browser's point of view
admin_auth.py      PBKDF2 password store, ADMIN + GUEST
caller_tiers.py    the permission ladder: who may do what on the phone
station.py         SUB/WAVE REST client: reads, and the admin-gated writes behind the DJ's station tools
station_config.py  mirrors the station's DJ/TTS config
who_answers.py     the "Who answers" setting, applied once for every door
station_prefetch.py the station snapshot, fetched while the caller's browser is still joining
jsonstore.py       the one atomic JSON write for data/ stores
tts_adapter.py     pluggable TTS, configured by tts-adapters/*.json
tts_voices.py      which adapter file describes a backend, and which voices it has
tts_pace.py        whether a backend generates fast enough to be on a phone call
llm_pace.py        whether the model answers fast enough to be on a phone call
local_stt.py       speech-to-text inside the worker: no container, no key, no network
voice_effects.py   per-DJ voice-effect overrides
speech_filter.py   last line of defence between the model and the speaker
spoken_rules.py    what was wrong with a line the DJ said, as named faults
promises.py        what the DJ just said about an action, and whether it owes a receipt
room_release.py    the proof a hangup has to show before a call's slot is freed
tune_in.py         where the caller's browser pulls the broadcast from
log_setup.py       console plus a rotating file per process under data/logs/
version.py         the one place the build number lives
scripted_call.py   drives the real DJ brain with typed caller turns (runs inside the deployed image)
```

## Tests

`tests/` is the suite, one module per subject. `test_sidecar.py` is the aggregator
that imports every class from it, so **the command has not changed** and neither has anything
that names it: CI, the pre-commit hook, the `talkwave-test` skill. It gates CI: no image reaches
`:latest` without it green.

```
tests/__init__.py        sets LOG_TO_FILE before anything that logs is imported
tests/support.py         _TempStores, _FakeRequest, and where the repo root is
tests/test_settings.py           the layered config, and turn-taking reaching the call
tests/test_secrets_and_auth.py   keys not leaving, and the two passwords
tests/test_http.py               the HTTP edge, caller identity, minting ceilings
tests/test_widget.py             the browser half, guarded from here
tests/test_call_record.py        what is written down about a call, and what is not
tests/test_call_flow.py          a call while it runs: answering, holding, ending
tests/test_tools_surface.py      which tools reach a caller at all — the allowlist
tests/test_tools_logic.py        what a tool does, and what it may claim afterwards
tests/test_music_tools.py        searches, requests, and what the caller is told about either
tests/test_late_match.py         a request the station resolves after the tool has answered
tests/test_takeover.py           putting a show on air: the one action that outlives the call
tests/test_brain.py              prompt assembly and what the DJ is told
tests/test_drill_harness.py      the drill's harness: cannot touch the station, keeps up with it
tests/test_conduct.py            what the prompt may promise — action rules ride their switches
tests/test_speech_filter.py      what is allowed to reach the caller's ears
tests/test_station.py            what the station says, and what the card says about it
tests/test_webhooks.py           registering for pushes, and proving one arrived
tests/test_caller_tiers.py       which caller gets which permission
tests/test_album_tools.py        the bulk queue: a whole album, or a run of picks, as one action
tests/test_curation.py           what a caller can do to a record's standing, not to what plays next
tests/test_discovery.py          the ways into the library that are not a name search
tests/test_finding.py            one way in to the six ways of looking
tests/test_play_time.py          when the caller's record plays: the station's clock, not a guess
tests/test_placed_lines.py       a dedication placed at the change into the caller's own record
tests/test_queue_edits.py        editing what plays next: a move, the exact row out, a fade not a cut
tests/test_thinking.py           the call brain told not to think: the station's reasoning-off rule
tests/test_heard.py              what the caller waited for, and what they talked over
tests/test_stuck.py              the caller asked again, and the DJ was the last to know
tests/test_withheld.py           a request the line withholds, and nobody invented a fault
tests/test_prompt_budget.py      whether the prompt can be measured, not what it says
tests/test_slow_and_parallel.py  what happens during an await: a slow station, a fan-out, a flood
tests/test_chat.py               the text line: who gets in, what the clocks close, what it is told
tests/test_voicemail.py          voicemail: the answering machine's promises, held to
tests/test_open_lines.py         Open Lines: the subject the DJ puts to the audience
tests/test_onair.py              the live-call relay: chunks, the one-turn hold, both taps
tests/test_mic_air.py            a call on the station's live mic: the stream, the handover, the setup press
tests/test_mic_brackets.py       how a call on the mic sounds: the DJ's intro and outro, the bed, the wait
tests/test_tee.py                the two taps, and the running order they hand the relay
tests/test_voice.py              TTS and STT backends
tests/test_docs.py               whether README.md and docs/ still describe the code
tests/test_house_rules.py        tests about this repo: structure, skills, the commit gate
tests/test_release_path.py       how a build reaches an operator: the workflow, the version rule
tests/test_unreadable_stores.py  a store that is there and cannot be read is not an empty store
tests/test_cut_short.py          a call, a turn or a request cut short still tells the truth about it
tests/test_widget_recovery.py    the card and panel recovering: a stale page, an ended stream, a signed-out save
tests/test_who_answers.py        the "Who answers" setting reaching every door through one resolver
tests/test_security_review.py    the 2026-12-16 security review: each gap it found, kept shut
tests/test_generated_files.py    files a script makes, held to the script; the sound shelf's receipts
tests/test_backfill.py           fixes that shipped untested, pinned after the 2026-12-16 sweep
```

The directory listing is the map. It cannot go stale the way a written index would.

**Find where a test belongs by subject, not by scrolling.** A new test goes in the module whose
subject it defends; if none fits, that is a signal the subject is new, not that it belongs in
whichever file is shortest.

```bash
LOG_TO_FILE=0 SETTINGS_PATH=/tmp/t.json SECRETS_PATH=/tmp/s.json ADMIN_AUTH_PATH=/tmp/a.json CALLS_PATH=/tmp/calls LISTENERS_PATH=/tmp/l.json LISTENER_SAMPLE_INTERVAL=0 python -m unittest test_sidecar -v
```

`python` above is **the venv's interpreter**, not whatever PATH resolves first — the system
one has no dependencies and dies at `import httpx` before any test runs.

**Faster: `python run_tests.py`** runs the SAME suite in parallel, one process per test
module (~2-3x quicker; it sets each worker's own writable-path env, so no env prefix needed).
The pre-commit hook and CI both use it. `test_sidecar` still works and is what the module
coverage guard pins against — run_tests just runs those modules concurrently, so the two can
never cover different tests. Because each module runs isolated, a test that only passed on a
sibling module's leftover env var fails here loudly (it found two on the first run); write
tests self-sufficient.

House rules for tests here, and they are firm:

- **Stdlib only** (`unittest`, `tempfile`). The venv needs nothing new to run the suite.
- **Never touch the network.** Fake the client, don't reach for the station.
- `os.environ["LOG_TO_FILE"] = "0"` is set *before* any module that calls `log_setup.setup()`
  is imported, or the run pollutes `data/logs/worker.log`.
- Inherit from `_TempStores` when a test touches settings, secrets or auth — it redirects every
  writable path into a temp dir.
- Class names read as the claim they defend: `TestStoredKeysStayHome`,
  `TestFirstRunIsNotOpenToTheWeb`, `TestJoinTokensExpire`. Not `TestSecretsStore2`.
- When a test exists because something broke on air, say so in a comment. Several already do,
  and that context is why they survive refactors.

## Adding an HTTP route

The handler goes in the `api/` module named after its job; the route goes in `build_app()` in
`token_server.py`, which is the only routing table there is. Two tests hold that line:
`TestWidgetServerContract` reads `token_server.py` alone and fails the build if the widget
fetches a path the server does not serve, and `TestTheRoutingTableIsInOnePlace` fails if a
handler exists that nothing routes, if a module registers routes of its own, or if anything
under `api/` imports `token_server` back.
