# Voicemail

The answering machine and the soundbite studio: what each does, where messages go, and the terms on which anything is ever recorded.

[← back to the README](../README.md)

---

The *Leave a message* door opens onto one of two flows, chosen by **Voicemail → The line is**:

| | **Answering machine** *(default)* | **Soundbite studio** |
|---|---|---|
| The caller | says one thing after the beep | records a take, reviews it, then sends it |
| Audio kept | **none** — the transcript only | the take, until it is sent or discarded — plus the station's copy of a voice drop, until its hourly sweep |
| Where it goes | hold, request, air, or triage | on air, with the DJ around it |
| Conversation | none — one utterance, 30s ceiling | none — one take, same ceiling |

Both answer to the same door: the *Voicemail* permission decides which callers may leave a message at all.

## The answering machine

A second, much smaller kind of call. The line rings, the DJ picks up with an answering-machine greeting in their own voice, there is a beep, the caller says one thing, and it goes in. No conversation, no tools — the whole interaction is one caller utterance long, with a hard 30-second ceiling.

```
ring  →  "You've reached Yosemite FM. Francesca's on the air right now —
          leave a request after the beep."   ← the live DJ's voice
      →  BEEP
      →  caller speaks (30s ceiling)
      →  "Got it — I'll pass that on."  →  hang up
```

> **Nothing is recorded.** The caller's audio goes through the same speech-to-text a live call uses, and what is kept is the transcript — the only part anything downstream can act on. No audio file, no player, no retention policy for a stranger's voice. The card tells the caller at the beep that only the transcript is kept.

Unlike a live call there is no LLM turn on the critical path, so a deployment nervous about API spend can run voicemail wide open and live calls behind a guest code.

## Greetings

**The greeting must be in the voice of whoever is on air, and must play instantly** — so it is rendered ahead of time, once per persona, by the **Stage greetings** button, which walks the roster and reports per-persona success. Staged clips re-render only when their text, voice or TTS backend changes.

A station-level clip in your default voice answers when nobody is on air, and the fallback order means a missing clip never makes a silent pickup:

```
this persona's clip  →  the station clip  →  any clip  →  the beep alone
```

Two modes:

| Mode | What the caller hears |
|---|---|
| **fresh** *(default)* | one line written in persona at pickup, with the staged clip as backup if the model can't make it in time |
| **staged** | the pre-rendered clip alone, instant every time |

Greeting text takes `{station}`, `{dj}` and `{show}`.

The beep is synthesized in the browser. Upload a WAV in *Call sounds* to replace it — server-played, so WAV only, and anything unplayable falls back to the tone, never to silence.

## Taking the message

One STT session, ending on whichever comes first:

- the caller stops talking,
- the 30-second ceiling,
- or a hang-up — whatever was transcribed still counts, and an empty transcript is a hang-up, not a message.

Push to talk applies like any call: the talk bar appears the moment *Leave a message* is pressed, a tap latches the mic open, and the caller can talk over the greeting — their words are kept from the first syllable.

The quiet clock starts at the beep, and **the ceiling ends the whole call, not just the recording.**

## Where the message goes

| Mode | What happens |
|---|---|
| `hold` | Nothing is sent — it lands in the panel's list for you to read (the safe default) |
| `request` | The text goes to the station as a song request, through the same rate-limited path a live caller's takes |
| `air` | The text is handed to the on-air DJ as something to mention — a dedication, a shout |
| triage | The model reads each message and picks one of the above, bounded by the caller permissions |

> `air` puts a stranger's words in front of every listener, and `request` writes station state. Both need the station admin credentials, and carry the same *Station admin* badge as the permission switches.

Every message also writes a call record (`kind: voicemail`), so *Recent conversations* shows the whole night in one place, and one message counts against *Actions per call* like any other action.

## When the machine answers

Its own switch on the dashboard, beside Live calls — and **the kill switch outranks both**: a paused line closes the machine too.

| Pickup policy | The machine answers |
|---|---|
| **never** | — |
| **when a live call is impossible** | nobody on air, live calls off, or all slots busy |
| **always** | every time — voicemail-only being the cheapest way to run a line at all |

When the machine is the answer, the card's button reads **Leave a message** instead of Call. The policy governs the door itself, so it applies to both flows.

---

## The soundbite studio

The same door, repurposed into a produced radio segment: the caller's own voice on your airwaves, with the DJ around it — but **nothing reaches the air the caller has not seen and approved first.**

```
the DJ's staged greeting answers (talk over it, like any machine)
   →  hold to record (up to the ceiling)
   →  in the transcript box: what was heard, and what sending will DO
   →  Play · Rerecord · Send · Cancel
   →  on air: DJ intro  →  the caller's take  →  the DJ reacts, honestly
```

**The recording happens in the caller's browser** — playback is instant, re-records are free, and one upload happens only when they are happy.

- The **record bar** is the call's talk bar in another costume: press and hold to record, let go to stop, tap to latch it on, and Space mirrors the hold.
- The **state chip** a call wears narrates the stages: Greeting, Recording, Listening back, Ready to send.
- The **transcript box** is the stage: the caller's words land as a caption line, the resolved action as a card, and the send receipt joins them and stays on the ended card.
- The **server masters the take** for broadcast — trim, telephone band, level — transcribes it with the same STT a live call uses, and answers with the review card.

The transcript arrives after the take rather than streaming; there is no live STT session to ride. That is a deliberate trade for a flow with no LiveKit room at all.

### The action preview is the point

Before sending, the caller sees exactly what send will do — not "this looks like a request" but *"Queue: Landslide — Fleetwood Mac"*, resolved against your library to a real track id at review time. **Send executes that record, never a re-interpretation of the words.**

| A message that… | Previews as |
|---|---|
| names a track the library doesn't hold | a request |
| asks for a different DJ | a takeover — **only if** your *Show takeovers* permission is on, checked again at send |
| is anything else | "no station action — the message just plays" |

And the DJ's on-air reaction is chosen **after** the station answers: a refused queue is never claimed as a track that's coming.

### What is kept, and for how long

**This is the one place the sidecar keeps caller audio, and it holds it on terms.** The card says the message may be played on air. A draft lives only between recording and decision, and the exact moment the audio leaves the disk depends on how it went:

| What happened | The audio is deleted… |
|---|---|
| Sent, however it aired, or failed | at send — any upload has already happened, and nothing reads it again |
| Re-recorded, or *Never mind* | immediately |
| Walked away, browser closed, crash | by the fifteen-minute sweep |

**The caller's own voice leaves a copy on the station.** That backend uploads the clip to SUB/WAVE as a voice drop, and the station keeps its copy on its own disk until its hourly voice sweep. Talk Wave's copy still dies at send. The station is yours, but this is a stranger's voice written somewhere Talk Wave cannot delete it. If that matters for your line, use *The DJ reads it*, which uploads no audio at all.

Sent or failed, the transcript lands in the panel's messages list like any voicemail, labelled `soundbite/<backend>`, with the receipt naming what actually aired.

### How it airs: two backends

| Backend | What listeners hear | What it needs |
|---|---|---|
| **The DJ reads it** (`dj-reads`, default) | the on-air DJ reads the caller's message in its own voice, and reacts | station admin credentials — works on any deployment |
| **Their own voice** (`caller-voice`) | the actual recording as a voice drop on the station's voice channel, music ducked like any DJ segment, levelled by the station | SUB/WAVE 1.36 or later, with ffmpeg on the station |

If the station can't take the drop, the message **falls back to the DJ reading it, and the receipt says why**. That covers an older station, drops switched off, a message longer than the station's drop limit (about 88 seconds), and an upload the station refuses. The downgrade is never silent.

### How caller-voice airs

Send uploads the take to the station's admin API (`POST /api/dj/drop`, with the same admin credentials the DJ's lines use). The station converts it, levels it, and airs it in order: the DJ's intro, the caller's recording, then the DJ's reaction to whatever the station actually did with the request. No Docker network change is needed and nothing extra is published.

A drop counts as an operator press on the station. It shows in the booth log as *Voice drop (m:ss)* and resets the station's auto-return clock, like every line the DJ says from here.

If the station is slow to confirm the upload, the receipt says so, and the DJ does **not** read the message as a fallback. A slow answer almost always means it aired, and reading it as well would air the caller twice.

> Before SUB/WAVE 1.36, caller-voice used the same mixer transport as [the live phone-in](on-air.md). The live relay still uses it. The studio doesn't any more.

---

Every setting lives on the panel's **Voicemail** page — see the [settings reference](settings.md).
