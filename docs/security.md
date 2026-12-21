# Security and privacy

What is exposed, what is enforced rather than advised, and what to check before putting this anywhere the internet can reach.

[← back to the README](../README.md)

---

## Exposing this safely — the checklist

Work down it. Each line says what goes wrong if you skip it.

**Before anyone outside your house can reach the page**

- [ ] **Admin password set.** Until one exists the panel is open to whoever can load the page — and every line is locked: no calls, texts or voicemail in any access mode until the password is set. → *Access*
- [ ] **Call-in access chosen deliberately.** A fresh install starts *Admin only* — opening the line to a guest code or to anyone is a decision you make, not a state you inherit. → *Access*
- [ ] **TLS on the front door.** Passwords travel with every request, and browsers refuse the microphone on plain http anyway.
- [ ] **Open the panel over the TLS door (`:8443`), not `:8100`.** The plain-http port is published alongside Caddy and is a *live admin surface* — reach the panel over `http://…:8100` and the admin password and every API key you type cross the LAN in cleartext, sniffable by anything on the wire. Type them at the `:8443` door. If your own reverse proxy terminates TLS, don't publish `:8100` to the LAN at all — the station's webhook is the only thing that needs it. That webhook is a plain-http POST to `:8100` (`CALLIN_HOOK_URL`), so either keep `:8100` reachable from the station's address alone, or send it through a proxy **whose certificate the station trusts**. The bundled Caddy is not one: its certificate is self-signed (`tls internal`), the station refuses it, and the pushes stop without a word — leave the station on plain `:8100` with that proxy.
- [ ] **The embed allowlist** (*Players → Embed frame → Allowed origins*) set to your real origin(s), or empty. `*` lets any page on the internet mint call tokens against you; the server warns at startup if you choose it. Empty is same-origin only — the widget's own page needs no entry.
- [ ] **Fresh LiveKit secret.** Never the example one: both services refuse to start on it and say so in their log.
- [ ] **`CALLIN_ADMIN_KEY`** set as break-glass, so a lockout is recoverable without deleting files on the host. Make it long and random: it is the one credential the lockout does not slow down.
- [ ] **`CALLIN_TRUSTED_PROXIES`** set to your reverse proxy's address — the bundled Caddy counts. Without it every caller behind the proxy shares one lockout counter. → *Lockout*
- [ ] **Reach the panel by hostname only after a password exists.** Before one is set, the panel accepts same-origin requests only from a literal address (a *name* can be pointed at your box by someone else); `CALLIN_PANEL_ORIGINS` is the escape hatch during setup.

**Money and airtime — every call spends your API keys**

- [ ] **`calls_per_hour`, `calls_per_day`, `caller_cooldown_secs` non-zero.** 0 means unlimited; the hourly cap alone still permits 24× that in a day.
- [ ] **`max_actions_per_call`** set — caps requests, segments and on-air messages from one call.

**Who gets what — permissions are a tier, not a switch**

Each caller permission is granted to the *least trusted caller who gets it*: **off**, **anyone**, **guest code**, or **admin**. The tier is decided at the door, travels inside the signed room name, and is resolved before the DJ's tool list is built — **a caller cannot raise their own.**

Put the far-reaching ones on **admin** and they are yours alone, while the line stays open to everybody else.

| Permission | Default | What it reaches | Outlives the call |
|---|---|---|---|
| `allow_announcements` | guest | every listener | no |
| `allow_skip_track` / `allow_dj_segment` | admin | every listener | no |
| `allow_cancel_queue` | guest | another caller's request (out, or back a place) | no |
| `allow_sound_search` | **anyone** | your library's contents (reads only) | no |
| `allow_listener_countries` | off | where your listeners are, by country (a read) | no |
| `allow_takeover` | admin | every listener | **yes** |
| `allow_steer` | admin | every listener | **yes — up to 12 hours** |
| `allow_never_play` | admin | every listener | **yes — permanently** |

Those are the shipped defaults, read from `agent-worker/settings.py` — not what an
upgraded store happens to hold. A fresh install ships `allow_sound_search` reachable by
**anyone** and `allow_cancel_queue` at guest, so those are the two rows to look at
before opening a line to strangers.

The three that need **station admin credentials** either way: `allow_takeover`, `allow_steer`, `allow_never_play`.

- [ ] **`allow_announcements`** hands the on-air DJ a line to read *to everyone listening*. At guest tier that is only callers you handed the code to.
- [ ] **`allow_cancel_queue`** — the queue is shared, so it can cancel a record a *different* caller asked for. That is exactly why the station exposes no listener-facing cancel of its own. The same switch lets a caller move a waiting track to the front (the station's Play next), which puts every other caller's record back a place. It ships at **guest**, so on a code-gated line code-holders have it; worth turning off on an open line.
- [ ] **`allow_sound_search`** is a pair of READS: a "sounds like" search, and the neighbours of the track on air. They queue nothing, change nothing, and are not counted against Actions per call. The risk is disclosure of your library's contents — the same as library search, not action. It ships reachable by **anyone**, matching `allow_library_search`: if your library's contents are private, this is the row to change on an open line.
- [ ] **`allow_listener_countries`** reads the station's audience rollup into the DJ's briefing, countries only. A country is named only when at least three of the last day's listeners share it, because on a small station one listener's country points at a person. It ships **off**; at **anyone** it tells every caller roughly where your audience is.
- [ ] **`allow_steer`** is the station's own steer (SUB/WAVE 1.31): a caller's sentence leans every pick and every talk break for up to twelve hours, and starting one ends a running takeover. Like a playlist change it is quiet — nothing on air announces it — and unlike the lock it also shapes what the DJ says between records. Admin by default; grant it to the guest code only for people you would hand the desk to.
- [ ] **`allow_never_play`** — **the furthest-reaching switch here, and the only one with no expiry.** It puts the record on air, or one the caller names (only when exactly one record answers to the name), onto the station's never-play list: out of the queue, out of the fallback playlist, never selected again. Nothing goes out on air to say it happened, so an unwanted ban is found by noticing a record has stopped coming round.

> The same `allow_never_play` switch lets a caller *lift* a ban, including one you set yourself. That is deliberate: a mistake made from the phone has a way back that doesn't depend on you spotting it.

**Privacy — what you keep about people who call**

- [ ] **`record_calls`** is on by default (it is how a bad call gets diagnosed) and writes both sides of a stranger's conversation to `data/calls/`. `record_keep` controls retention; turn it off if you don't want it.
- [ ] **Transcripts and `data/secrets.json` are plain files on disk**, owner-readable only. Protect the volume; never commit `.env` or `data/`.
- [ ] **Tell callers.** Nothing in the widget says a call is recorded — if you keep transcripts on a public line, that disclosure is yours to make.
- [ ] If you forwarded a port, **delete the rule** when you stop running this.

## What is enforced rather than advised

- Passwords are PBKDF2 hashes; the store refuses a guest code equal to the admin one; an **unreadable password file counts as configured**, locking rather than opening.
- A stored API key is only ever sent to the host it is saved for — testing a draft URL withholds it and says so.
- A caller's address comes from the socket, not a header they control, unless the connection came from a proxy named in `CALLIN_TRUSTED_PROXIES`.
- Destructive station tools are not on the call line at all, whatever the settings say.
- Join tokens last two minutes — the guest code and the usage limits are re-checked at every mint.

## Two passwords, two jobs

Both under *Access*, and the store refuses to let them match.

**Admin** protects the panel, API keys and test buttons — and opens the phone, so an operator carries one password. **Guest** is optional and protects only the phone; the code is the whole thing, no username.

**Who can call** is its own setting beside them:

| | |
|---|---|
| **Admin only** (default on a fresh install) | the phone answers only the admin password — a new line starts closed and is opened as a decision |
| **Open** | anyone who loads the page can call — the guest door is off and the code does not elevate; the admin password still opens everything |
| **Guest code** | the code you hand out, or the admin password |
| **Automatic** | open until you set a guest code, then required |

*Open* and *Guest code* are one choice apiece, not a cascade:

- Choosing a code-gated mode **without having set that password refuses every call**, and the panel says so rather than falling open.
- Every mode — *Open* included — waits for the admin password to exist first. An unconfigured deployment refuses all calls until it has an owner.

### Lockout

| Trigger | Result |
|---|---|
| 5 wrong tries from one address | 5-minute cooldown |
| a second round | banned until restart |

The call card asks which tier a caller's code earns on a public read, and that read is not banned: a ban there would cut off every phone behind the same address. It is paced instead. Six wrong keys from one address in a minute and that address reads as an ordinary caller, whatever it sends, for two minutes, then four, doubling to an hour.

Signing in to the panel trades the password for a session, and the session is what the browser keeps: thirty days, then it asks again. Changing the admin password ends every session on every device at once, which is how to sign a lost laptop out. A session opens the panel; it is never accepted as the current password when setting a new one.

Guest failures are counted separately from admin ones. A record nobody has failed against for a day is forgotten, so an old cooldown does not count toward a ban weeks later; a ban itself stands until restart.

Locked out? `CALLIN_ADMIN_KEY` is always accepted — from a cooling-down or banned address too, at the panel, at the password change and at the phone. It is compared before the lockout is consulted; the passwords you set in the panel are not, so a ban still holds against those until restart, and using the break-glass key does not lift it.

The lockout keys on the **immediate socket peer**, which a client cannot choose. It believes a forwarded address only when `CALLIN_TRUSTED_PROXIES` names the proxy — so set that whenever a reverse proxy is in front, **the bundled Caddy included**. Left blank behind a proxy, every caller looks like the proxy: a few wrong codes from one person lock out everyone, and the same on the panel password locks you out. The web service says so once in its log, naming the address to set:

```
CALLIN_TRUSTED_PROXIES=172.18.0.5
```

That is an example — use the address the warning named. Put it in `.env` (or uncomment the line in `docker-compose.yaml`) and recreate the web service. Name the proxy's own address where you can. A whole range such as `172.16.0.0/12` survives the proxy changing address, but it trusts everything in that range — acceptable only when `:8100` is not reachable by anything else on it. Once set, the access log shows each caller's own address instead of the proxy's. If the proxy later comes back on a different address the same warning is logged again, naming the new one.
