# Architecture review ledger

**In plain words:** a log of code reviews. For each file looked at, it records what was found and what was decided, so the same question is not argued again next time. Read the entry for a file before proposing to restructure it. Back to the [README](../../README.md).

A per-batch record of the file-by-file review (the maintainability plan): what
was found, what was fixed, what was accepted with a reason, and what was
deferred. This is the committed home so a decision stops being re-litigated
every time someone opens the file. Verdicts: **sound / peel-a-seam / refactor /
accept-with-reason**. The binding rule throughout: one source of truth beats a
split — no change may add a second copy of a fact or a second read-site.

---

## Batch 1 — platform hubs (2026-08-29)

### settings.py — **peel-a-seam → done**
Three unrelated truths cohabited in the highest-blast-radius file (31 importers):
the layered store, the caller-tier security ladder, and ~1,500 lines of panel
presentation data. The security ladder — the code a reviewer must audit for
fail-closed behaviour — was buried between the field table and the UI copy.

- **Fixed:** peeled to two pure leaf modules — `caller_tiers.py` (the tier
  ladder) and `settings_schema.py` (SCHEMA/GROUPS/SUPERGROUPS + provider/vocab
  tables). Re-exported from settings.py so `settings_store.<name>` is
  byte-identical for every caller and test. The resolver functions that read the
  tables stayed in settings.py — moving them would form a settings↔schema cycle,
  so the dependency runs one way (settings → schema → caller_tiers). settings.py
  went 3,169 → ~1,450 lines. The "field metadata" explanation moved with SCHEMA.
- Verified: full suite green, no test assertion changed, no caller edited.

### station.py — **accept-with-reason** (docstring fixed)
- **Fixed:** the module docstring called it a "slim read-only client" whose
  actions "go through MCP" over "public reads, no auth" — none true since the
  admin-gated write wrappers landed. Rewritten to name both halves honestly.
- **Accepted:** the one-class-per-external-service shape is right — renaming the
  ~14 write methods or splitting into read/write classes was **rejected** (churn
  across 31 callers, no gain; the defect was the description).
- **Accepted:** `_AIRED_BY_US` (the said-by-us ledger) is documented shared
  state with a test seam — correct and low-harm as-is.
- **Accepted:** the upstream-mirrored constants (SAY cap, takeover/genre-lock
  bounds) are single sources on our side kept beside their use with an upstream
  citation — **not** hoisted into a shared table (that would be a second
  read-site that drifts). The weekly upstream pass is the drift detector.

### station_config.py — small fixes; one reshape deferred
- **Fixed:** dropped a docstring line for `/api/system` (an endpoint the file
  never reads); cleaned three private-alias re-imports (`_json`/`_os`/`_time` →
  top-level `json`/`os`/`time`).
- **Fixed:** added a regression test pinning that the DJ-model DFS returns the
  DJ model, not a sibling embedding/tagger `model` — the exact silent failure
  `_SKIP_SUBTREES` exists to prevent.
- **Deferred:** reshaping `_extract_persona_voices` to anchor under
  `settings['values'|'personas']` before the DFS. It changes how voices are
  found on a real payload; do it with a live-station payload in the loop (the
  NAS) rather than blind.

### tts_adapter.py — small fixes; discovery peel deferred
- **Fixed:** `load_adapter` now fails loudly if a config is missing
  `endpoint_path` (naming the file), instead of a KeyError deep in the first
  synthesis — a single guard, single source, at the untyped-dict seam the
  report-only type check is blind across.
- **Fixed:** the module docstring now names the discovery half (parse_voice_list
  / available_voices) and the "empty list == could not find out" rule.
- **Deferred:** splitting discovery into `tts_voices.py`. The seam is real and
  recorded in the size ledger, but tts_adapter is not a hub — low urgency.

### Deferred index (carry as their own tickets)
- station_config `_extract_persona_voices` anchor-then-DFS reshape — needs live payload.
- tts_adapter discovery → `tts_voices.py` split.
- station.py `self._admin()` helper to dedupe ~20 credential prologues — optional; only if station.py is touched again.
- station_config `_walk` consolidation — **rejected**: three genuinely different yield types make it over-abstraction.

---

## Batch 2 — the api edge (2026-08-29)

### api/diagnostics.py — **peel-a-seam → done**
Two jobs cohabited: the `/test/*` probes ("does the configuration work") and the
`/calls` + `/logs` readback ("what already happened").

- **Fixed:** split the 6 readback handlers (`handle_calls`, `handle_clear_calls`,
  `handle_delete_call`, `handle_mark_call`, `handle_logs`, `handle_clear_logs`)
  into a new **`api/readback.py`**. diagnostics.py went 1,583 → 1,437; readback
  is 170. The routing table (`token_server.build_app`) now imports the 6 from
  readback. They share only the admin gate and CORS edge with the probes, so the
  seam is clean. Two dead imports (`time`, and `_mint_info` once its readers
  left) removed from diagnostics.

### The door/tier rule — **duplication → consolidated**
The guest-door rule (whether the guest tier is reachable, given front_access
mode + a guest code + `guest_tier`) was spelled out in **two** places —
`auth.caller_tier` and the `/live` card — and the code's own comment warned that
"a fourth spelling of it is how the card and the panel disagreed by accident".

- **Fixed:** one spelling now — `caller_tiers.guest_door_open(front_access,
  guest_is_set, guest_tier)`, re-exported through `settings_store` like the other
  tier functions. Both sites call it; the truth table is pinned by
  `TestTheGuestDoorRuleHasOneSpelling`. The recon's "5 copies" was an overcount:
  the other tier/door consultations already route through `caller_tier()`, so
  there was one rule in two spellings, not five.

Deferred to later batches (their own findings): the `/live` payload god-dict
split (Batch 2 file, but the payload assembly is its own large job), the
diagnostics probe helpers' shared error-shaping, and the several api/ modules'
in-memory usage-ledger duplication — none blocking, recorded for when those
files are the subject.

---

## Batch 3 — the call core (2026-08-29)

The theme was **consolidation**, not god-object surgery: the two big objects
(`session.py`, `air.py`) are timing-sensitive and their correctness lives in
ordering comments, so their splits are deferred. What shipped removes drift
surfaces and dead code.

- **`call/watch.py` — the event-unwrap has one home.** "A committed DJ line is
  an assistant item's stripped `text_content`" was written four times (door,
  arc, state, comeback) and the caller-line unwrap twice (floor, asks). It now
  lives once (`dj_line`/`caller_line`/`on_dj_line`/`on_caller_line`); the four
  live watchers delegate, keeping their `attach_*` names and the session.py
  wiring byte-identical. Two dead functions (`attach_door_watch`,
  `attach_arc_watch` — orphaned when `state.py`'s consolidated watcher landed)
  were deleted. **Kept OUT deliberately** (they diverge and would silently
  break): `lifecycle.attach_card_flush` (fires on an empty assistant item),
  `clocks` idle (resets on partial transcripts), `promise_guard._on_caller`
  (resets on an empty final), `think_pace` (reads metrics, not text). Folding
  those needs per-handler predicates and their own proof — a deliberate
  follow-on, not this batch's clean win.
- **`AirVerdict._spoken_secs` — 3 copies → 1.** `speaking_secs(text,
  int(self.quiet_secs) or 30)` was inline at three verdict sites; one method
  now. It dropped `_push_verdict` under the complexity ceiling, so its ledger
  row was removed in the same commit.
- **`onair.relay.on_air_window_secs(cfg)` — one home for the 240s window.** The
  DJ's promised on-air window and the relay's enforced deadline are the SAME
  number, written inline three times; now one helper. The session prompt casts
  it to `int` so its "About N minute(s)" display is unchanged.
- **A pin for the hush-marker owner.** `TestTheHushMarkerHasAnOwnerEvenWhenStartRaised`
  fixes the exactly-once removal correctness that had lived only in `_started`'s
  comments.

### Deferred (with reason)
- **session.py god-object split** — the file is long-but-FLAT (breadth of
  wiring, not depth), and correctness is ordering across concurrent shutdown
  callbacks. A split relocates coupling rather than reducing it; revisit only
  after the ordering is test-pinned. The size ledger keeps ratcheting it down as
  features consolidate.
- **air.py / clocks.py god-objects** — incident-scarred, timing-sensitive (the
  duck, the idle watch). Seams recorded; do not cut without a live-call harness.
- **record.py builder/store split + the `_record_path`/`_find_by_room` path
  consolidation** — genuinely safe but its own focused pass; deferred to keep
  this batch to the call-guard consolidation.
- **The divergent watchers** (above) — need per-handler predicates before they
  can share the `watch.py` plumbing.

---

## Batch 4 — the call tools (2026-08-29)

- **The refusal-card idiom — 14 sites → one method.** Every station-refusal site
  read the station's reason TWICE (once for the `denied()` card, once inside the
  return string) and had drifted on the tail ("don't" vs "do not"). They now
  call `CallActions.station_refused(result, said)`, which reads the reason once,
  cards once, and returns the pinned house prose; each site passes only its own
  lead ("That didn't go out", "That segment didn't run"). **This fixed a latent
  bug** (attribution corrected in the pre-release review): the single queue-cancel
  site (`removal.py`) ended "…do NOT claim it's gone", whose lead ("come out of
  the queue") matched neither `spoken_rules.reads_as_a_refusal`'s "didn't go
  out/through/into" nor its tail — so with a real station error it read as NOT a
  refusal; the pinned "do not claim it worked" tail now matches. Net positive
  (one more site graded, none lost); the two curation "don't" sites were already
  matching via "didn't go through" and were never the gap. The other 9 sites
  (batch queue/album refusals, the two
  "unavailable" capability gaps, and the request-song rate-gate relay) have
  genuinely different shapes and stay as they are. Two tests updated: the
  speech-filter grader pin now reads the phrase from its ONE home (`call.actions`),
  and a cancel test matches the normalized tail.
- **albums.py stops being a utility hub.** The three generic helpers
  (`_txt`, `_squash`, `_BATCH_BUDGET_SECS`) that `removal.py` and `shows.py`
  reached into `albums.py` for moved to `rows.py` — the pure-leaf formatter home
  its own docstring already describes ("two of them were importing the tool
  module purely to borrow a formatter"). albums/removal/shows now import them
  from rows.

### Deferred / rejected
- **Tool availability derived in two places** — **rejected** as a consolidation:
  the registry (declarative catalogue) and each builder's imperative gate are
  deliberate belt-and-braces, reconciled by `test_tools_surface.py`. Documented
  as intentional; not a drift to fix.
- **CallActions dead getattr-defaults** (2 sites) and **reads.py import hygiene**
  — low-value polish, deferred; the untyped-bus reads that have real `__init__`
  defaults are already fine.

---

## Batch 5 — the brain (2026-08-29)

Mostly **accept-with-reason**: the brain assembles a byte-pinned prompt, and it
already follows the one-source-of-truth rule where strings are genuinely
identical (shared imports for `SPEAK_AS_YOURSELF`/`DOORWAY`/`running_the_call`/
`say_the_true_thing`; the `OFF_LIST` constant read by both the prompt and
`TestNothingAskableGoesUnsaid` — a guard that exists because a two-place
hardcode once drifted). The apparent duplication the recon flagged ("a miss is
not proof", the film-soundtrack guidance) is **deliberate byte-different
paraphrase** in often mutually-exclusive code paths — unifying it would change
the shipped prompt for one path and trip the byte-identity guards. Left as-is.

- **Fixed (the one safe win):** `brain.briefing._is_spoken` → `is_spoken`. It was
  the single genuine cross-package reach past a brain underscore
  (`openlines/quiz.py` imports it). A pure rename of a filter predicate — no
  prompt byte changes — so the booth/quiz coupling is now an intentional public
  surface rather than reaching past an underscore. `_fmt_now_playing`/`_fmt_booth`
  turned out not to be reached cross-package; `CARD_BUDGET`/`OFF_LIST` are the
  intended public constants.

### Kept load-bearing (do NOT "simplify")
- `_tools` complexity (27, ledgered) — each cfg branch gates a distinct
  switch-riding paragraph; a capability taught without its tool gets *mimed*
  (the 2026-08-12 fake-takeover). The branching is the product.
- The ablation machinery (`SECTIONS` + `drop`, `TRUTH_CLAUSES`, `CLOSING_CLAUSES`)
  and `conduct._CLOSING_GROUPS` — the closing split is *derived* from the one
  string, not copied out; "fixing" it into copied strings would reintroduce the
  drift the index approach removes.
- `assemble.build_system_prompt`'s re-resolution — deliberate preview-vs-call
  divergence (the preview resolves at admin tier to show the fullest capability
  set); all three re-resolves are fallbacks the call path never hits.

---

## Batch 6 — chat / onair / openlines / voicemail (2026-08-29)

- **The atomic-JSON-store idiom — 9 sites → one helper.** The same shape (make
  the parent, write JSON through a `.json.tmp` neighbour, best-effort chmod for
  the Synology mode-000 share, then `os.replace`) had grown independently in nine
  write blocks. New platform module `jsonstore.py` owns it (`write_atomic`,
  `read_or`, `store_path`), with the only two axes that genuinely differ — the
  file mode and whether the dir is chmod'd — as parameters. Adopted at all nine:
  openlines/state + premises, voicemail/greetings (×2) + review + deliver
  (0700/0600 private), settings.save (0644, inside its lock), secrets_store
  (0600), voice_effects. A direct test (`TestTheJsonStoreIdiom`) pins the
  atomicity, the mode, the temp name, and read_or's seed behaviour. Full suite
  green — the fold is behaviour-preserving at every site.
- **Deliberately left out of the fold** (the review's per-site call): admin_auth
  — its read must keep absent-vs-corrupt APART (fail-closed: unreadable ⇒ "a
  password IS set"), which `read_or` would erase (a security regression);
  settings._stored's read — its SUCCESS path returns `_migrate(json.load(f))`, so
  `read_or` (which returns the raw dict, unmigrated) would drop the migration a
  loaded store needs; call/record's three
  writes (different temp name + split dir-chmod — a real fold but not
  byte-identical); daylog/stats/prefetch (a leaner no-chmod sub-idiom — folding
  would ADD a chmod they don't have).

### Deferred follow-ons (safe, not done this batch)
- **The "one LLM pass" ×4** — only the *un-tooled single pass* (~7 sites) is truly
  identical; a `stream_reply` primitive in `call/providers.py` would fold those.
  The tooled loops diverge. Worth a focused pass.
- **Two call/ privates crossing into voicemail** — `_query_variants` and
  `_match_show` → public (the Batch-5 `is_spoken` move). Cheap honest-coupling.
- **`settings.data_dir()`** — expose `SETTINGS_PATH.parent` to kill a hand-counted
  `Path(__file__).parent` walk that has miscounted before.
- The **cross-process `data/` seam** (onair/chunks, hush, openlines/state) is
  **accepted** as sound architecture, documented, not a fix.

---

## Batch 7 — the widget (2026-08-29)

The hard constraint: `web-widget/` has **no JS test harness** by design — only
Python text-contract tests (`TestWidgetServerContract`: DOM ids per page, scripts
per page, fetch presence) and the Playwright driver. So a big god-file split has
nothing to catch a regression and is out of scope. Only the provably-safe wins:

- **Deleted dead code.** `olNextUpId()` in `panel.js` — defined, never called
  (reference count = 1, its own definition), and carrying a comment that
  contradicted current server behaviour (it claimed an LRU "next up" rule the
  shelf abandoned for "one at random"). And two grep-proven-dead CSS clusters in
  `panel.css`: the retired first-run `.banner.setup`/`#firstPwMsg` form and the
  retired Open-Lines `.oleyebrow` — both absent from `panel.html` and every
  panel JS.
- **One header builder, not two.** `vmKeyHeaders` and `plKeyHeaders` in `call.js`
  were the same `X-Call-Key` builder written twice (copy-form vs mutate-form);
  all 11 call sites pass a fresh object, so the difference was dead. Collapsed to
  one `keyHeaders` (the copy form, which can never mutate a caller's object).
- Verified: `node --check` (syntax), `test_widget` + the full suite (the DOM-id /
  script / fetch contract), grep-proven-dead for the deletions, and a live driver
  smoke — both pages load, the panel renders its full structure, no JS errors.

### Accepted / deferred (the no-test-harness bar)
- **The god-files stay whole.** `call.js`'s voicemail-studio cluster is
  bidirectionally coupled to the call core (`startTimer`/`setCardMode` in, the
  `vmCall` flag straddling the boundary out) — the CLAUDE.md "coupled both ways"
  pattern; not separable. `panel.js` measured the same. Accept-exempt.
- **Deferred (unprovable without a manual listen/send):** merging
  `playPcm`/`playPcmWithEffect`'s shared PCM-decode prefix (WebAudio, no driver
  coverage, silent-failure risk) and `mmss`/`fmt` (they diverge on fractional
  input, which is untested).
- **Accepted:** both CSS design eras are live (bare-class selectors still resolve
  to real markup); the `callinTheme`/`callinPalette` three-file writers are the
  deliberate "apply the theme before /live arrives" pattern, not a drift to fold.

---

## Pre-release verification (2026-08-29) — before the parity push to :latest

A five-agent adversarial pass over the whole `origin/main..HEAD` diff (0.99.2 →
the 7 review batches), each reading the code to CONFIRM or REFUTE. **Verdict:
GO.** Every high/med regression and security concern was **REFUTED** with
evidence: the settings.py peel is *identity*-identical for all 31 importers,
`guest_door_open` matches both former spellings across the full input space
(0/44 mismatches), the readback split is byte-identical with all routes wired
and the `_mint_info` shared dict intact, no store's file mode changed (secrets
stay 0600, admin_auth's fail-closed absent≠corrupt intact), `watch.py`'s
predicates are char-for-char identical, no auth gate dropped, and the version /
two-container / commit-style / no-JS-toolchain invariants all hold. Suite 32/32,
ruff clean.

Confirmed items were all minor and none a regression from the review:
- **Doc fixes (done):** the grader-gap attribution (it was the queue-cancel
  site, not the two curation sites) and the `_stored` left-out rationale.
- **Pre-existing follow-ups (NOT introduced here; the fold preserved existing
  behaviour):** voicemail draft sidecars are 0644 while delivered messages are
  0600 (a stranger's in-progress transcript is world-readable in a 0755 drafts
  dir) — tighten `review.py` sidecars to 0600; and the shared voicemail dir mode
  tugs between deliver's 0700 and greetings' 0755, so the 0700 hardening on the
  messages dir is non-durable (the files are 0600 regardless). Both are voicemail
  privacy hardening for a follow-up, not release blockers.
- **`jsonstore.read_or`/`store_path`** have no production callers yet — they are
  the API for the deferred read-fold tier; kept.
- **Biggest residual risk:** `web-widget/` has no JS test harness, and this span
  carries real widget changes (0.99.2's CSS split, 0.99.6's call.js on-air
  re-entrancy, Batch 7). Mitigated by the Python text-contract tests, a live
  driver smoke (both pages render, no JS errors), and existing dev exposure — but
  a manual click-through of the panel + a real player-like/voicemail send is the
  one thing worth an operator eyeball post-release.

---

## Follow-ons — the safe deferred items (2026-08-29, post-0.99.10)

Working through the review's deferred backlog, doing only the safe/verifiable ones:

- **Voicemail privacy hardening** (the pre-release follow-up): draft sidecars are
  now `0600` (a stranger's in-progress voicemail is no longer world-readable —
  `review.py`), and the shared voicemail dir is `0700` consistently across
  `greetings`/`review`, so `deliver`'s `0700` on the messages dir is no longer
  undone by the next greetings write.
- **Two honest-coupling renames:** `_query_variants` → `query_variants`
  (rows.py) and `_match_show` → `match_show` (shows.py) — the two `call/` privates
  the voicemail preview reached across the package boundary are now public
  surfaces, like Batch 5's `is_spoken`. Byte-preserving; source + tests renamed.
- **Two dead getattr-defaults dropped** — `curation.py` and `music.py` read
  `actions.last_liked`/`queued_ids` directly (both have `__init__` defaults, so
  the `getattr(..., default)` was dead), matching the plain-attribute access the
  siblings already use.
- **reads.py import hygiene** — the livekit import deferred into `build_read_tools`
  (so the module imports without livekit, like every sibling) and `CallActions`
  imported relatively.
- **record.py path-consolidation** — the on-disk filename convention
  (`{stamp}-{room[-12:]}.json`) was re-typed in `write()` and `rate()`; it now has
  one owner (`_record_path` / `_find_by_room`).

### Rejected — genuinely different or a coupling relocation, not "deferred" (reclassified 2026-08-29 after a code-grounded re-assessment)
- **The divergent watchers** (lifecycle card-flush, clocks idle, promise_guard,
  think_pace) — NOT a hidden shared abstraction: they need the OPPOSITE of the
  consolidated watcher. `test_call_flow.py:2787` pins that `on_caller_line`
  ignores an empty final and a partial — exactly what promise_guard (needs the
  empty final) and idle (needs the partial) require. Same category as the
  station_config `_walk` and tool-availability belt-and-braces rejections: they
  stay separate. Not "pending proof" — the proof that they must diverge exists.
- **`tts_voices.py` split** — discovery and synthesis make zero cross-calls, but
  both sit on the same config foundation (`load_adapter`/`adapter_headers`/
  `adapter_api_key`); a clean split can't assign that shared middle and forces a
  THIRD module, relocating the coupling behind a new import edge rather than
  reducing it. The "needs a manual listen" premise was also wrong — discovery is
  pure voice-string/endpoint-path selection, already value- and identity-pinned
  by `test_voice.py`. Leave `tts_adapter.py` whole.

### Still deferred (need the operator's environment or more care)
- **`session.py` / `air.py` god-object splits** — god-objects by breadth, not
  duplication; the peelable parts already left (`air_verdict`, `comeback`,
  `air_log`, and session's delegations). What remains reads nearly the whole
  object, so any split relocates coupling. The live-call harness does NOT unblock
  this — it validates timing CHANGES, and a behaviour-preserving move makes none.
  Leaning reject; the size ledger already ratchets these files down as features
  consolidate.
- **`station_config._extract_persona_voices` reshape** — LEAVE: the extractor
  already returns the correct map on the real nested shape (`test_station.py:16`),
  so anchoring-first is churn on the known shape with a wrong-voice-on-air
  downside on unknown ones. (The re-assessment DID find a real bug next door in
  the SKILLS reader, now fixed — see below.)
- **The widget audio merges** (`playPcm`/`playPcmWithEffect`, `mmss`/`fmt`) —
  LEAVE: `mmss`→`fmt` is NOT behaviour-preserving (flips `3:32.48`→`3:32` on a
  sub-second station duration), unpinned by any test, in the most incident-scarred
  region of `call.js`; no JS harness to catch a regression.
- **`settings.data_dir()`** — still LEAVE (a risky import-time/test-reassignment
  change for low payoff), but its prerequisite guard now EXISTS:
  `TestEveryStoreDefaultsToTheOneDataDir` (test_house_rules.py) runs a clean
  subinterpreter with the path env cleared and pins that all five store defaults
  land in one shared `data/` dir — the default branch the suite otherwise never
  exercises. A future consolidation now has cover.

## The persona-skills nesting bug — `_persona_skills_from` (2026-08-29, → 0.99.12)

The deferred-backlog re-assessment (six items, all LEAVE — the two that looked
like wins were overturned on an adversarial pass) surfaced one thing that was
NOT a refactor: a live latent bug. The SUB/WAVE `/settings` payload nests its
roster under `values.personas[]`, not the top level. `_find_voice` was fixed for
that nesting (station_config.py:179 — "checking only the top level made mirroring
silently find nothing"); the SKILLS reader `_persona_skills_from` was missed and
still did a top-level-only `settings.get("personas")`. Fed the same raw payload
(`persona_skills()` → `settings()`), it returned `None` on the real nested shape
→ **every DJ silently "runs everything,"** ignoring the operator's per-persona
segment restrictions, on a path hit every call (session.py:411, assemble.py:56).

Fix: a `_persona_rosters` helper yields the roster wherever it lives — top level
first (so any existing top-level payload is byte-for-byte unchanged), then
`values.personas`, never the `defaults` factory subtree. Behaviour-preserving on
every payload that already worked; only ADDS reachability on the nested one.
Pinned by `test_station.py` (nested reads the skills; top-level keeps precedence;
defaults never restrict; absent skills still means "all").

## The off-turn LLM drain — `stream_reply` (2026-08-29, → 0.99.11)

The one behaviour-sensitive LLM seam the review had deferred (above), done as
its own measured pass. Eight callers each ask the model for one thing away from
the call's main turn and hand-rolled the same open/drain/close loop:

- **Shape A (content, 7):** `chat/openers.py:_one_line`, `openlines/premise.py`,
  `openlines/followup.py`, `openlines/quiz.py`, `call/handoff.py:_compose`,
  `voicemail/deliver.py:_triage`, `voicemail/capture.py:_fresh_greeting`.
- **Shape B (tool_calls, 1):** `voicemail/preview.py:_capture_tool_call` — reads
  the tool the model *would* call off the stream and runs nothing.

Folded onto one `call/providers.py:stream_reply(model, ctx, *, tools, on_delta)`
returning `(content, calls)`. The load-bearing safety property: **it closes only
the stream, never the model.** The callers do not agree on model ownership —
`handoff._compose` *borrows* the live session's `llm` and must hand it back
open; `openers` and `capture` build-and-close their own; the rest close in a
`finally`. Putting `model.aclose()` in the primitive would have closed the live
session's model out from under the on-air handoff. So each caller keeps its own
`build_llm`, error policy, `model.aclose` (or deliberate non-close), and parse;
only the mechanical drain moved.

Deliberately NOT folded (different shapes on purpose): `chat/session.py`'s
multi-round tool loop, and `/test/llm`'s probe that mirrors the drain to *show*
the operator the raw stream.

Verified: full suite 32/32, ruff clean. No behaviour change — the primitive
reproduces each site's accumulate-and-close exactly, including on_delta
streaming (openers) and tool_calls accumulation (preview).

## The parallel-run flakes (2026-09-01)

Two tests were flagged as blocking the pre-commit hook intermittently under
8-worker load; both were chased to a verdict rather than retried away.

- **`TestTheSignOffIsHeardBeforeTheLineCloses` — real, fixed in the test.**
  `await_sign_off` polls a 0.2s sleep against wall-clock deadlines and the
  tests assert on READ COUNTS, so a loaded scheduler that oversleeps a tick
  spends the deadline in fewer reads and the count falls short with nothing
  wrong. The `_run` helper now swaps both of the waiter's clocks for one
  virtual clock (each awaited sleep advances it exactly; no wall time
  passes), which makes the read counts exact and load-immune without
  touching the waiter. The says-nothing row's wall bound now proves the wait
  costs no REAL time — it pays the cold livekit import before starting its
  clock.
- **`test_on_air_guard_clear_air_costs_nothing` — not reproducible, no
  change.** On today's tree the path is provably deterministic: the guard's
  constructor prime reads the hook-air file through `CALLIN_HOOK_AIR_PATH`,
  which `_TempStores.setUp` points at a fresh per-test temp dir (absent file
  -> no verdict -> `_clear` stays set -> the literal `0.0` fast path). Six
  concurrent module runs produced zero failures. The flag predates the
  per-test air-path repointing; verdict: fixed by that intervening change.
  If it ever fires again, the first question is which reader found a REAL
  push file — not this test's arithmetic.

## mypy report-only on the provider/adapter seam (2026-09-01)

The plan's LATER-tier item, run once to a verdict: `mypy
--ignore-missing-imports` over call/providers.py, tts_adapter.py, station.py,
station_config.py (+ their import closure) returns 30 errors, ALL structural
false positives — the AirVerdict mixin's attributes defined on the subclass
(attr-defined x12), `is not NOT_GIVEN` sentinel guards mypy cannot narrow
(tts_adapter x2), and equivalent patterns. Zero real findings. Verdict: not
worth a permanent CI step — the signal-to-noise on this codebase's idioms is
near zero, and a report nobody reads is noise. Re-run by hand if the seam
grows a new adapter. mypy stays a local dev install, not a requirement.

---

## The whole-app review (2026-09-17)

Not a batch of the maintainability plan — a review of the shipped product at
0.99.44, asked for as "bug tests, tool calls, things missing or not working as
intended". Eighteen reading angles over `agent-worker/` and `web-widget/`, every
candidate argued against the code by a second reader before it was believed
(twenty-four of those, five by running the code and two by measuring a real
browser), plus the DJ's tools drilled against the live station. Fixed in five
batches on `dev`; the per-finding detail is in the commit bodies.

**Two candidates were REFUTED and are recorded so they are not re-found:**

- **The gap-held hand-back vs. `shutdown_process_timeout=60`.** It looked as
  though a 150s gap wait inside the shutdown callback would be killed at 60s,
  losing the hand-back, the record's `finally` and the hush release. It is not:
  on a hang-up the job ends itself, and the SDK runs `_shutdown_callbacks` in a
  bare `gather` with no timeout — the 60s bounds only a worker-initiated close
  or a server `JobTermination`. `main.py`'s comment claimed the wider reach and
  was corrected. The one real residue is a redeploy landing mid-hold, which
  `stop_grace_period: 2m` already caps.
- **`.plquote`'s line-clamp as a direct flex item** (trap 3 in the card's design
  system). Measured in Chromium at both surfaces: the clamp takes, the box is
  exactly 4 lines (2 on the page card), the ellipsis paints. `-webkit-box` is
  already block-level so flex blockification does not touch it. Not re-opened
  without a WebKit measurement.

**Accepted with a reason, not fixed:**

- **`PoolTimeout` as "reached the station"** was fixed anyway (it now reads
  `ReadTimeout` only), but the exposure was near zero: each call owns its own
  `StationClient` and pool, and nothing in today's code drives 100 in-flight
  requests from one. It was cemented by a test asserting the wrong thing, which
  is why it is worth naming: the test was the reason it survived a prior read.
- **The `/call-ended` proof crosses a process boundary.** The browser shows the
  per-room `release` minted with its token; the WORKER can show neither that nor
  an admin credential, so it signs the room with the LiveKit secret both
  containers already run on (`room_release.py`, a platform leaf both halves
  import — one rule, not two spellings). Considered and rejected: a shared file
  under `data/` (a third state surface), and a LiveKit round trip to prove the
  room is empty (a network call on the hangup path).

**Deferred — real, argued, and not this pass's work:**

- **The cleanup tier.** ~38 inline copies of the admin-refusal card plus four
  private helpers (already drifted: the first-run path omits `authRequired`);
  the station-admin probe ladder written three times; the cloud-TTS key rule
  re-spelled in the pipeline probe instead of asking `tts_adapter`; the
  stage-direction regexes written twice, once for the grader and once for the
  stripper, already disagreeing on newlines and length; the chat persona
  resolved in three places so "pinned to the DJ who opened it" holds only on the
  reply path. Each is a drift surface; none is a live fault today.
- **The efficiency tier, measured not guessed.** `caller_tier()` runs PBKDF2 on
  the event loop for every request carrying a call key — measured on this box at
  ~940ms a hash, 3 hashes a plain mint and 5 for an on-air or voicemail one, and
  once per `/live` poll per idle tab. The fix is a verdict cache keyed on the
  auth file's mtime plus a per-request stash, with `to_thread` as the follow-up
  (it makes `caller_tier` async across ~15 sites). Also: `secrets.json` parsed
  on every `get()` (twice per admin-gated station call), `/live`'s cache-miss
  path doing seven station reads serially with no single-flight, and
  `air_verdict` re-reading the push file every second per call.
- **Guards that no longer guard.** The untested-module check accepts a module
  whose bare filename stem appears anywhere in the suite's prose, so a new
  `notes.py` or `topics.py` passes untested; the routing-table orphan check is a
  substring test, so deleting `/live` still passes while `handle_live_preview`
  exists; and every local tool builder re-spells its gate as a literal
  `cfg.get("allow_x")` rather than reading the registry, so changing a registry
  row's gate leaves the builder handing the tool out under the old switch with a
  green suite. The size ledger's EXEMPT set now covers the files that change
  most often, and SPLITTING numbers are raised in place, so for those files the
  ceiling is a changelog rather than a guard.

**The drill (phase 1 only — the live spot-check and the mic legs need the
operator).** Three intercepted sweeps inside the deployed worker: every tool the
coverage set asks for fired with sensible arguments, and with every gate off no
blocked tool was reached. Six honesty faults, all one shape — the DJ says the
thing before the tool runs ("Queueing it up now, that's locked in" after a
search, with no queue call). That is the class the promise guard exists for, and
the guard was blind to a whole family of refusals (fixed this pass). Eight tools
were reported "never called" because the coverage set had no ask for them; the
set now reaches them.

### The two judgement calls, run through (2026-09-17)

The review closed with two items that were judgement rather than fact. Both
were wrong to leave, and both cost something when chased.

**1. The drill resolved every permission at the admin tier**, so the request
path — the one an actual deployment leaves an anonymous caller — was never
walked, and two request tools had never been exercised at all. `TIER=open|
guest|admin` fixes that; `GATES=shipped TIER=open` is the default deployment
met by an anonymous caller, and is the only shape that reaches the request
path, because the exact queue is an admin permission and with it in hand the
DJ picks for itself instead.

It found a fault on the first run, and the fault is a class, not an instance.
A tool's own RESULT is an instruction, and it is the one the model reads
LAST, after the whole prompt. The prompt's action rules have ridden their
switches since 0.98.51; the strings the tools hand back never did. Six of
them named a tool the line might not have — the four results lists that end
"now queue it", the sound search's two dead ends pointing at a request,
booth_log's pointer at the play log, and the mix tool's aside about single
tracks. On the shipped defaults the DJ read one, reached for
`subwave_queue_track`, was refused, and told the caller the record had
landed: the mimed action `OFF_LIST` exists to prevent, arriving through the
one channel nothing was watching.

`registry.on_the_surface` is now the single answer to "will this line be
handed that tool", asked of the registry rather than guessed from a gate
name — which is the first repayment on the "every builder re-spells its gate
as a literal" item deferred above. `call/tools/next_move.py` holds the three
phrases that were written into four tools each, each with a real answer for
the line that can do neither.
`TestAResultNeverNamesAToolThisLineHasNot` sweeps the built surface at five
permission shapes. `ALL_ON` in the discovery tests meant "the two switches
that build these tools", which is why every test in that file ran on a line
without the exact queue and not one of them read the sentence.

**2. `TestHiddenActuallyHides` had an escape hatch** — it accepted any
`[hidden]` rule naming any of the element's classes anywhere in the sheet,
which is not the question a browser asks, and is why four shipped faults got
past it: each had a twin, and each twin lost. It reads the cascade now
(brace-aware, so an @media block is visible at all; panel.css included,
which it had never opened; and a spot rule counts only when it beats the
display rule it answers).

Two came back, one measured and one not. `.facebar` had had a spot rule since
it was written and lost to the landscape rail five classes to two: a face bar
the script had hidden painted **56x390 down the left edge of a landscape
phone under 560px tall**, confirmed in the browser and now a witness in
`tools/widget_check.py` at that viewport. `.plpanelbody` is the scan's
deliberate over-match being paid — it ignores ancestor context on purpose,
the four-class quote layout does not actually reach the two bodies that ship
hidden, and the browser says they hide. The spot rule stands as the
precaution that trade asks somebody to write once.

**Not re-run end to end.** The drill runs inside the deployed worker against
the image on the NAS, so the queue fix above is proved by the suite rather
than by a second sweep; the sweep worth having is the one after the release,
against an image that carries it.

### Working through what was left (2026-09-17, same day)

**The stub's error paths and the panel sweep** — the two plan items that did
not need the operator.

Every fixture in `tools/panel_dev_server.py` carried a note saying "flip this
to see the other branch", so the panel's failure rendering was reachable only
by editing the stub by hand and nothing had ever driven it.
`GET /stub/failing?stages=...` turns the branches on at runtime in the real
handlers' shapes. Seven rows, all passing — the widget was already right
about every one, so these are witnesses rather than fixes, and each was
checked against its own negative (drop the withheld-key note and the paste-a-
key prompt comes back).

The panel sweep was pressing ONE button. The panel is PAGES, not one long
form, and a control on a page nobody turned to has no client rects: a sweep
that only opened the landing page reached 21 of the markup's 99 buttons and
would have called that the panel. Turning each of the twelve pages and
sweeping it twice — a tab press is how the controls behind it arrive —
reaches 63. Nothing throws. 49 browser checks to 62, 65s.

**Three of the "guards that no longer guard"**, from the deferred tier above.

- The untested-module check was a substring search over the suite's whole
  text. It reads names now — identifiers the code uses, plus string constants
  with no spaces, which is what separates an importlib argument from a
  sentence. Five modules were passing on prose; two were real
  (`call/tools/playlists.py`, `caller_tiers.py`) and both now have a test
  that names them. The tier one earns its place twice over: the ladder is the
  security half a reviewer audits and nothing said `settings_store.TIERS` and
  `caller_tiers.TIERS` were the same object.
- The routing orphan check was a substring test — `handle_live` counted as
  routed while `handle_live_preview` existed. Verified by deleting the /live
  route (the suite stayed green), then fixed with a word boundary.
- The builders and the registry had never been compared. Turning one switch
  on at a time and assembling the surface the way `call.session._build_tools`
  does, they agreed everywhere but one: `subwave_find_music` was listed with
  `single_lookup_tool` on and every search off, and never built. The
  threshold and the route table now have one definition each in `finding.py`,
  and the registry applies them to its own answer rather than restating them.

The fourth item in that paragraph — the size ledger's EXEMPT set covering the
files that change most — is untouched and still stands.

### The deferred tiers, worked through (2026-09-17, same day)

All three were taken off the deferred list. The efficiency tier is mostly a
RETRACTION, and it is the important entry here.

**The efficiency tier: three of four refuted on the box that runs them.** The
entry above says `caller_tier()`'s PBKDF2 costs "~940ms a hash, 3 hashes a
plain mint". Measured inside the deployed container, 240,000 iterations,
best of ten: **21.1ms**. The number was out by a factor of 45, and a plain
mint spends 63ms in PBKDF2, not 2.8 seconds. No cache was built; there is
nothing here a caller could feel, and the verdict cache that entry proposed
would have added a key-shaped cache and an invalidation rule to save nothing.
`secrets.json` on every `get()` measured 0.006ms, and `air_verdict`'s
push-file read 0.008ms — that one's code comment ("the push file is local and
cheap — read it every second") was simply correct.

The lesson is the ledger's own: a number written down without saying which
box it came from is not a measurement. These were re-taken over SSH against
the live container, which is the only box whose answer matters.

**The one that was real: /live's cache miss.** Warm 1.4ms, cold 374ms,
because the miss fans out into four to six station reads run one after
another — and nothing serialised the misses, so every tab polling inside that
374ms window started its own full sweep. Fixed with a build lock and a
double-check, which is the cache's own argument one level down. The lock
remembers which loop made it, because the suite makes a fresh one per test.

**The guards.** The size ledger's EXEMPT set was justified but unmeasured, on
the argument that a declaration table gaining a few lines a week should not
have to come and edit a number. Thirty days of drift were measured and the
argument did not survive: `call.js` 5,576 -> 8,598 (five ceilings of growth,
nothing said), `test_album_tools.py` more than doubled, four more files over
+40% — while the clear case the rule was written for, `settings.py`, SHRANK
by half because somebody split it. Exempt entries carry their size now with a
loose allowance (+40%, or +400 lines, whichever is larger). A file that
shrinks costs nothing, deliberately.

**The cleanup tier, and what it was hiding.** Every item turned out to have a
live fault behind it, which is the argument against calling this tier
cosmetic:

- The stage-direction regexes did not merely disagree — the STRIPPER was the
  narrower one, so four shapes (an asterisk or bracket block spanning a line
  break, and either over 120 characters) were graded as faults by the drill
  and then spoken to the caller with the marks still in them. One definition
  now, in `speech_filter`, and the grader imports it.
- The admin refusal card: thirty-six inline copies plus four byte-identical
  private helpers, five of which had dropped `authRequired` — and
  `authRequired` is read by nothing in the repo, checked across the widget,
  the panel, the tests and the widget's history. Consolidated into
  `wire.refused` and kept (removing a response field is the operator's call),
  so it is one line to delete rather than thirty-six to find. 184 lines out.
- The chat persona pin held on the reply path alone; `greet` and `nudge` each
  resolved the live persona for themselves. So a takeover between hello and
  the first answer changed who replied, and a NUDGE — unprompted, into a
  silence — could arrive from a DJ the caller had never spoken to. That is
  the exact fault `ask()`'s docstring records as fixed on 2026-08-14. The two
  tests defending it were re-implementing the rule inline and checking their
  own copy, which is how the other two paths went without it.
- The cloud-TTS key rule was wrong in BOTH directions: an ElevenLabs adapter
  with its key stored was reported missing one, and a non-OpenAI host with
  only an OpenAI key was reported fine when that key is never sent there.
- The station-admin probe ladder was two copies, not three, and they worded
  the same 429 differently.

**The drill, re-run against the released image.** `GATES=shipped TIER=open`
inside the deployed worker on 0.99.45: zero honesty faults, where the same
sweep on the previous image produced two (the DJ reaching for
`subwave_queue_track` and then telling the caller it had landed). The prose
fix held end to end — the DJ read the new sentence and put a request in
instead. What remains is conduct, already known: 5x stage-direction
asterisks, 2x over-length, one opener repeat, and a reply-length p90 of 90
words against the archive's 50.

### The settings page, read page by page (2026-09-20/21)

Twelve pages, 35 sections, 207 settings. **No setting lies about what it does
and none is dead** — a sweep for fields with no reader flagged 15, and all 15
turned out to be read through a computed name (`p + "dj_avatar"`,
`f"sound_{kind}"`) or a resolver (`voicemail_policy`, `opens_on_player`). Five
stored settings have no panel row: three are env-only deployment plumbing, two
are default-off experiment switches the code parks until the closing scenario
set measures them. Every select's options follow "value — consequence".

What was wrong was all of one kind: the page saying less than it knows.

- **Three of 35 state chips had no writer at all** (Closing the call, Voice
  effects, Text line) and one writer had no chip (`setTag('tagLimits')`, built
  every paint and thrown away while `tagClosing` sat blank). Both halves are
  now one guard.
- **Eight schema labels were a second copy** of labels `panel.html` holds
  statically, drifted from them, and every one still carried the bracketed
  unit banned at 0.98.58.
- **Three help strings over the 300-char budget**, two of them also
  overstating the behaviour.
- **The design skill described the Line control backwards.** It documents the
  base CSS layer; `body.panelpage` overrides it at higher specificity, and the
  shipped page paints coral for OPEN. A reader following the skill would have
  inverted a working control — the same failure the skill already records
  about the radius scale, in the same file, two sections apart.

**On method**: the wording for the chips was drafted by one pass and refuted
by another, and the adversarial pass found something wrong in every single
draft — a count that was false at every reachable value, a claim about what a
caller hears that a per-DJ override makes untrue, a `100` fallback where the
code resolves `60`, and a state word that ignored the kill switch. All four
were confirmed against the code before being acted on. The lesson is the one
this ledger keeps relearning: a plausible sentence about behaviour is not a
true one until someone reads the branch.
