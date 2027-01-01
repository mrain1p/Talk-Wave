# Live on air

[← back to the README](../README.md)

A caller's conversation with the DJ, going out on the station's broadcast while it happens.

**The short version**

- A phone-in is a **relay**: each finished turn, the caller's and the DJ's, goes to the station in conversation order.
- Air runs **about one exchange behind** the room — and that lag is the dump button.
- **Three switches** have to agree before anyone airs. Any one of them alone says no.
- There are **two doors to the air**. The station's own **live mic** stops the music for the call and needs one press to set up. The **mixer path** plays the call over the song and needs one compose change. See [Two doors to the air](#two-doors-to-the-air).

The switches live on the panel's **On air** page, mirrored on [the dashboard](dashboard.md). The delivery cousin for recorded messages — the soundbite studio — is on [the voicemail page](VOICEMAIL.md).

---

## Two doors to the air

**How the call reaches the air**, on the On air page, picks the door. Automatic is the default: the live mic when it is ready, the mixer path when it is not, so a line that never set the mic up airs the way it always has.

| | The station's live mic | The mixer path |
|---|---|---|
| **What listeners hear** | The call between two songs, music stopped | The call over the song, music turned down |
| **The station's own DJ** | Silent while the mic is armed or open, and no link into the next song | Carries on unless you [quiet it](#quieting-the-stations-own-dj) |
| **When it starts** | At the next song change, or within seconds if you choose to fade the song out | Right away |
| **How long** | The On-air window, and never past the station's own mic limit | The On-air window |
| **What it needs** | SUB/WAVE 1.37 or later, the mic switched on there, and this line paired with it | Both containers on the station's network ([The wiring](#the-wiring)) |

### Setting up the live mic

1. **In SUB/WAVE**, switch the live mic on (Settings → DJ Behaviour → Live mic) and restart the station's mixer. The station builds the mic into its mixer only then, so this step is yours.
2. **In Talk Wave**, press **Set up the live mic** on the On air page. It pairs this line with the station as a device allowed to use the mic, and raises the station's mic limit to 5 minutes, which is also the default On-air window here. A limit already at 5 minutes or more is left alone.

**Check the mic** on the same row says where things stand and names the one step left. The pairing is stored like an API key: it shows as set, never as its value, and it goes nowhere but your station. To undo it, revoke the "Talk Wave" device in SUB/WAVE's admin.

### When the mic opens

The station's mic opens between two songs. **When the mic opens** chooses how soon:

- **At the next song change**: the song on air finishes first, which can be a few minutes. Nothing said meanwhile is lost; the turns wait in order and air once the mic opens, so the call airs whole, later.
- **Now — fade the song out**: the station's own fade ends the song, and the call is on within seconds. Everyone listening hears that song end early.
- **Now — over the song, music turned down**: the song keeps playing under the voices and the call starts at once, the sound the mixer path has. **How far the song is turned down** picks light, normal or deep. It needs a station whose mic can talk over the music (SUB/WAVE 1.39, mixer restarted); on a station that cannot, Automatic sends the call by the mixer path. If the station's own DJ is mid-sentence the call waits a few seconds for them to finish.

A taped call (**After the call**) asks for the mic at hangup and plays through it the same way, as one continuous piece.

### What stays the same as the mixer path

- **The station's DJ still introduces the caller and thanks them.** When the song is faded out, the DJ says a caller is coming on and the song fades once the line has aired. When the break waits for the song, the DJ says a caller is coming up after this one. The thank-you airs as the next song starts.
- **Something still plays under the voices.** **Play the station's bed under a call on the mic** (on by default) lays the first bed in SUB/WAVE's bed library quietly under the call, pauses included. A station with no beds airs the call over silence.
- **The pull, the delay and the window** work as they do on the mixer path.

### What is different

- **It cannot play the call over a song.** The station's mic holds the music while it is open. For that sound, use the mixer path.
- **A call that waits for the song airs later than it is spoken.** The card tells the caller "on air after this song", and the DJ is told the same, with the minutes left when the station gives them.

---

## What listeners hear

Each finished utterance — the caller's and the DJ's — becomes a short clip on the station's voice queue, in conversation order. The queue is first-in-first-out and the music duck holds across back-to-back items, so listeners hear the conversation *tightened*: the model's thinking gaps don't air.

Two delays sit between the room and a listener's ears:

| Gap | How long | Why |
|---|---|---|
| Room → air | one turn, capped by the **On-air delay** (default 6s) | the relay holds one finished clip back so it stays killable |
| Air → listener | a couple of seconds | ordinary stream buffering |

The lag is deliberate — real phone-in radio runs on a delay for the same reason: **a turn that has not aired yet can still be killed.** A turn airs when the one after it completes, or when the On-air delay expires, whichever comes first. Longer buys a wider pull window, shorter buys tighter radio; **On-air delay** (2–30s) sits on the On air page.

## The three modes

Set by **`When the call airs`** on the On air page:

| Mode | What airs | PULL OFF AIR reaches | Trade-off |
|---|---|---|---|
| **Live** *(default)* | from the first clip, turn by turn | the turn still inside the delay window | can air an intro around a caller who is never heard |
| **Live once heard** | from the caller's **first words** | the turn still inside the delay window | the start airs about one exchange late |
| **Tape** | nothing until hangup, then the whole reel | the **entire tape**, at any moment of the call | listeners hear nothing until the call ends |

**Live once heard** holds the DJ's opening unaired until someone is provably there, then airs it in order ahead of them — a call where the caller is never heard (dead media, blocked microphone, silence) airs nothing at all.

**Tape** plays the whole conversation the moment the call ends — intro, exchange, outro. The wait buys the dump promise inverted: PULL OFF AIR at any moment kills the entire tape before a word of it airs. The stage frame tells the caller *"airs after you hang up"*, the DJ is briefed it is taping, the On-air window caps the reel's aired length, and a tape the caller never made it onto stays in the drawer.

In every mode the brackets are lazy: the DJ's on-air intro airs at the first clip, and the thank-you outro airs only if something actually aired.

**One at a time, and not forever.** One phone-in holds the air at a time — the ON AIR route refuses the next caller until it ends. The **On-air window** (default 300s) bounds how long one caller may hold the broadcast; when it closes, the relay signs them off air and the call carries on privately. The station's own segments queue behind a live call, so shorter is kinder to the programme.

---

## Quieting the station's own DJ

Ducking manages the collision; this removes it. **Quiet the station during calls** (panel → Call vs broadcast) flips the station's own **Voice** switch off while a phone-in is live and back on seconds after it ends, so idents, time checks, links and segments never talk over a call. Three positions: **off** (default), **during on-air calls**, or **during every call** — a private caller hears the station through tune-in too, so quieting off-air calls is a real choice.

It needs the **station admin credentials** and a **SUB/WAVE from July 2026 or newer**. Switched on without either, the panel shows a wiring banner naming what is missing — it never fails silently.

**What keeps working while the station is quiet** — the station's own rules for its Voice switch:

| Still happens | Stands down |
|---|---|
| Music — picks never stop | Station idents and hourly time checks |
| Jingles (pre-rendered, on the mixer's own rotation) | Between-track DJ links |
| Listener requests — queued, with their text acknowledgement | The request's *spoken* intro |
| Your own manual pushes (`/dj/say`, segment buttons) | Auto segments (weather, news, facts) and banter breaks |
| This call's own clips — they ride the mixer directly | Programme episode beats |

**The operator always outranks the machine.** A station whose Voice you already keep off is left alone. Flip Voice back on in the station's admin mid-call and Talk Wave stands down and does not touch it again — and expect to *see* the toggle sitting off while a call is up; that is the feature working.

**A crash cannot leave the station mute.** Every call heartbeats a marker, and the token server restores the switch when no marker is fresh — seconds after a normal hangup, minutes after a worker that died mid-call, and on the first tick after a stack restart. The restore is confirmed against the station and retried until it lands. This is the one place Talk Wave writes a station setting by itself: one boolean, restored to exactly what it was. (The only other station setting it ever writes is the mic limit, and only when you press **Set up the live mic**.)

---

## Three switches have to agree

Nobody airs by accident. Any one of these alone says no:

| Switch | Where it lives | Who sets it |
|---|---|---|
| **Go live on the station** | Caller permissions → the tier row | operator |
| **Doors to air** | panel → **On air**, mirrored on the dashboard | operator |
| **The ON AIR route** | the call card's top edge | the caller |

1. **Go live on the station** — off, anyone, guest code, or admin. Off means nobody, the admin included. The route is minted into the signed room name at pickup, so a caller cannot put themselves on air mid-call.
2. **The two doors** — quick kills, one per door, so you can close one without touching the other. **Calls to air** needs the mixer's telnet ([The wiring](#the-wiring)); **Voicemails to air** needs nothing extra. A closed door just means private: callers still talk to the DJ.
3. **The caller's own switch** — PRIVATE / ON AIR on the card's top edge. Defaults to PRIVATE, never remembered between visits, locks the moment anything is running. With it on, a call relays live and a recorded message goes to [the soundbite studio](VOICEMAIL.md) instead of the private machine.

> Settings are re-read before **every push**, so flipping a door shut mid-broadcast stops the next clip, not the next caller.

---

## The pull

**PULL OFF AIR**, on the dashboard's On-air transmission card: the turn in hand and the one arriving both die unaired, the DJ signs the segment off, and the call itself carries on — the caller may not even notice. The press asks the server whether a phone-in is actually live, so pressed on a quiet line it says so and kills nothing.

The dump kills what has **not been pushed yet**. Watching the panel, you are live with the worker and every finished turn is reachable for the whole delay; listening to the stream, you are a turn-plus-buffer behind, and what made you reach has already gone out — you kill what comes after it.

> Anything that must *never* air is a caller who should not have the ON AIR route in the first place. The three consents are the real control; the dump is for the thing nobody predicted.

---

## When the plumbing is missing

A caller who pressed the button in good faith is never punished for the mixer being down — every failure lands on the broadcast side, out loud, and the call survives it:

| When | What happens |
|---|---|
| **Mixer unreachable at pickup** | the call goes ahead **off air**, and the transcript says why |
| **The live mic not ready** (not paired, switched off in SUB/WAVE, in use) | Automatic falls back to the mixer path; a line set to the mic alone goes ahead **off air**, and the transcript names which |
| **The station closes the mic mid-call** (its limit, a dropped connection) | the segment ends there and the transcript carries the station's reason; the call continues privately |
| **Two pushes fail back to back** | the relay takes the segment off air out loud rather than airing a conversation with holes in it; the call continues privately |
| **A half-joined deployment** | the dashboard's Calls-to-air door shows **shut**, rather than open over calls that quietly fall back |

---

## The wiring

This is the mixer path's wiring. A line that airs only through the live mic needs none of it.

Talk Wave serves each clip at an unguessable URL on its published `:8100`, then pushes `voice_queue.push <url>` over the station mixer's telnet. Liquidsoap fetches the audio itself, the way it fetches every music track — nothing is written to the station's disk. The voice channel is the right one on purpose: it carries speech at broadcast level, music ducked beneath it.

**Why a compose change:** Compose gives every project its own private network, so the station's `broadcast:1234` only resolves on the station's network. Join both Talk Wave containers to it:

```yaml
  talkwave-worker:
    networks:
      - default                                       # keep — Talk Wave's own services find each other here
      - <station-project>_default                     # the station's network, so broadcast:1234 resolves

  talkwave-web:
    networks:
      - default
      - <station-project>_default

networks:
  <station-project>_default:
    external: true                                    # created by the station's own compose — joined, not owned
```

**Both containers.** The worker pushes a live call's turns, so it is the one the relay needs. Keep the web half joined too, even though the soundbite studio no longer uses this transport (since SUB/WAVE 1.36 it uploads a voice drop over the admin API instead). Two things still depend on the web half's join: the dashboard's Calls-to-air door falls back to the web half's own mixer probe when the worker hasn't reported recently, and a deployment's `CALLIN_TRUSTED_PROXIES` address was read with this network joined — leaving it can change the address the proxy arrives from, and the lockout then counts every caller as one ([security — Lockout](security.md#lockout)). It is also how the mixer reaches `http://talkwave-web:8100` if you set that as the fetch address below. Join only the worker and the door can read shut over a relay that works. And **keep `default` in each list**: naming any network on a service drops Compose's implicit one.

**Where the mixer fetches a turn from:** `http://HOST_IP:8100` by default. No `HOST_IP` in your compose? Set `VM_AIR_BASE_URL` on **both** services — once joined to the station's network, `VM_AIR_BASE_URL=http://talkwave-web:8100` works and never goes stale. `VM_MIXER_TELNET` and `VM_AIR_BASE_URL` are deployment facts with no panel row; set them in the environment or `data/settings.json`.

> The mixer's telnet takes unauthenticated commands, which is why the network join is the mechanism rather than publishing that port to the whole LAN.

---

## What touches a disk, and for how long

The worker writes each finished turn as a clip into the shared `data/onair/`; the web half serves it to the mixer once. The URL's token is the credential — unguessable, and the mixer's HEAD probe peeks without spending it. A clip in a caller's voice is deleted three ways: discarded on serve, swept by a three-minute TTL if the fetch never came, or cleared wholesale when the call's relay closes.

On the live mic path the turns wait in `data/onair/mic/`, one folder per call, until the web half has played them into the station's mic. Each clip is deleted as it starts to play, the folder is emptied when the mic closes, and anything a crash leaves behind is removed within the hour.

What remains is the transcript — under the Transcripts switch and retention like every other conversation — with a line per aired turn. The broadcast itself is the station's: **what aired, aired.** The held turn is the only take-back there is.
