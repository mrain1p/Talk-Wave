"""
LiveKit Agents worker — the SUB/WAVE call-in DJ.

Flow: caller opens the widget -> widget asks the token server for a join token
-> LiveKit dispatches a job here -> this worker resolves whoever is live on
air, builds that persona's prompt from the station, and runs an STT -> LLM ->
TTS voice session with the station's own MCP tools attached.

Two deliberate "don't duplicate the station" choices:

  * Station actions go through the station's MCP server, not a re-wrapped REST
    client. Filtered by an allowlist, because a caller is an untrusted stranger
    driving the agent by voice and the station's MCP surface includes
    destructive tools (skip_track, play_sfx, queue_track, dj_segment,
    refresh_playlist). Those are never exposed on a call line.

  * Persona voice comes from the station's own config where readable
    (station_config.py), falling back to persona-voices.json only when the
    station won't say.

Settings are re-read at the start of every call, so changes made in the call
page take effect on the next caller without restarting this worker.
"""

from __future__ import annotations

import logging
from pathlib import Path

from dotenv import load_dotenv
from livekit.agents import JobContext, JobProcess, WorkerOptions, cli
# Imported at module scope on purpose: LiveKit registers plugins at import
# time and requires that to happen on the main thread. `call.providers` pulls
# in the rest for the same reason.
from livekit.plugins import silero

import secrets_store
import settings as settings_store
from call import unanswered
from call.providers import effective_stt
from call.session import CallSession

load_dotenv(Path(__file__).parent.parent / ".env")

# The LiveKit keypair may live only in livekit.yaml (one file, one secret —
# see api/env.py). The SDK reads os.environ, so the fallback must land before
# anything LiveKit-shaped runs; importing api.env applies it.
from api.env import apply_livekit_keys, refuse_published_secret  # noqa: E402

apply_livekit_keys()

import log_setup
from log_setup import describe

# console=False: livekit's cli.run_app adds its own stdout handler to the root
# logger, so ours would be a second sink and every line appeared twice.
log_setup.setup("worker", console=False)
log = logging.getLogger("callin.agent")

from version import APP_VERSION

# The worker and the token server are the same image but separate containers,
# so a redeploy that recreates one and not the other leaves them skewed. That
# has happened, and it was invisible because only the token server ever said
# what it was.
# PRINTED, not only logged, and that is the whole fix. Logging it put the line
# exactly where nothing could read it: setup("worker", console=False) leaves
# this logger a file sink and an in-memory ring, LOG_TO_FILE is off on a normal
# container deployment, and livekit does not attach its own stdout handler
# until cli.run_app runs — long after this line. So the banner reached nothing.
# Measured on the live box 2026-08-16: `docker logs talkwave-worker | grep -c
# 'talk-wave worker'` returned 0, and the panel's log viewer reads the WEB
# process's ring, not this one. The skew check was left resting entirely on a
# call record newer than the container, which is precisely what you do not have
# when a fresh deploy is misbehaving.
print(f"talk-wave worker {APP_VERSION} starting", flush=True)
log.info("talk-wave worker %s starting", APP_VERSION)

# Both processes share the bind-mounted data/, and this is the one that reads
# the settings on every call — so it has to say so too rather than quietly
# running a caller on defaults.
settings_store.check_data_dir()


def prewarm(proc: JobProcess) -> None:
    """Load VAD once per worker process instead of once per call."""
    proc.userdata["vad"] = silero.VAD.load()

    # Tell the web process whether THIS process can reach the mixer's telnet.
    # The dashboard's Live Call door reads the verdict from the shared store,
    # because the web container's own probe runs on different networks and a
    # half-joined deployment made it claim a door the worker couldn't use.
    # Prewarm rather than module scope: it runs once per worker process, off
    # the call path, and re-runs on every process spawn — so a fixed network
    # (which recreates the container) refreshes the verdict within seconds.
    try:
        cfg = settings_store.load()
        if (settings_store.normalise_tier(cfg.get("allow_on_air"))
                != settings_store.TIER_OFF):
            from onair import transport

            transport.probe_and_record(cfg)
    except Exception as e:                                      # noqa: BLE001
        log.warning("mixer verdict at prewarm skipped: %s", e)

    # If local STT is selected, load the model now — otherwise the first
    # caller waits ~7s mid-call for it.
    #
    # Through effective_stt, not off the raw setting. The setting holds
    # whatever was last chosen for ANY provider, so switching provider without
    # also changing the model left "nova-3" — a Deepgram name — going to
    # faster-whisper, which rejected it: `Invalid model size 'nova-3'`, prewarm
    # skipped, and the first caller paid the load anyway. build_stt already
    # resolves this correctly, so the prewarm has to ask the same question or
    # it warms a different model from the one the call will use.
    try:
        cfg = settings_store.load()
        provider, model, note = effective_stt(cfg)
        if provider == "local":
            from local_stt import preload_sync

            if note:
                log.warning("STT: %s", note)
            preload_sync(model or "base.en")
    except Exception as e:
        log.warning("local STT prewarm skipped: %s", describe(e))


async def entrypoint(ctx: JobContext) -> None:
    """One job = one call. Everything about the call itself lives on
    CallSession; this only decides whether to answer at all."""
    # The DISPATCHED room name decides who answers, and the job info carries
    # it from the moment of dispatch — the rtc room only learns its own name
    # once connected, which now happens under the ringing rather than first.
    room_name = ctx.job.room.name

    # Media-path probes from the pipeline check are real rooms, but answering
    # one with a full agent session would spend an LLM+TTS round on nothing.
    # Shut the job down rather than just returning: a job left sitting in the
    # room takes the SDK's ~20s no-participant timeout to die and logs four
    # meaningless `data channel closed` ERRORs doing it — exactly the noise
    # that makes a real error easy to miss.
    if room_name.startswith("probe-"):
        await ctx.connect()
        log.info("media-path probe %s — not starting an agent session", room_name)
        ctx.shutdown(reason="media-path probe")
        return

    # Keys entered in the settings page live in their own store; push them into
    # the environment before building providers, since the SDKs read env.
    secrets_store.apply_to_env()

    # A vm- room is the answering machine, not a degraded call: no agent, no
    # tools, no LLM — a staged greeting, a beep, one utterance through STT.
    if room_name.startswith("vm-"):
        from voicemail.capture import answer

        await ctx.connect()
        await answer(ctx)
        return

    call = CallSession(ctx)
    # The join rides prepare()'s station wait: the caller hears both as ringing.
    with unanswered.noted(call):    # a call that dies here still leaves a record
        await call.prepare(connecting=ctx.connect())
        await call.start()      # the DJ is on the line
    await call.greet()


if __name__ == "__main__":
    refuse_published_secret()
    cli.run_app(
        WorkerOptions(
            entrypoint_fnc=entrypoint,
            prewarm_fnc=prewarm,
            # dev defaults to 0 idle processes, which means prewarm never runs
            # until a call arrives — so the first caller would sit through the
            # VAD and local-STT model load mid-conversation.
            num_idle_processes=1,
            # Loading the local STT model takes ~7s warm, and longer the first
            # time while it downloads. The 10s default kills the process
            # mid-load and the worker never becomes ready.
            initialize_process_timeout=180.0,
            # The back-to-air handoff (LLM compose + POST) runs during
            # shutdown, and the 10s default is tight for a cold model.
            # It does NOT bound the ordinary hang-up, though the raised
            # figure was written here as if it did: a caller dropping the
            # line runs the shutdown callbacks with no timeout over them at
            # all. What this covers is a worker-initiated close and a
            # JobTermination from the server — verified 2026-09-17.
            shutdown_process_timeout=60.0,
            # The SDK warns at 1000MB, which is a threshold for a job process
            # that calls a cloud STT over the network. This one runs
            # faster-whisper and the Silero VAD IN PROCESS: the baseline before
            # a caller has said a word is ~730MB, and an ordinary 85-second
            # call was measured at 1117MB. So the default fired on healthy
            # calls, which is worse than not warning at all — a warning that
            # cries wolf is one nobody reads when the number finally does mean
            # something. Advisory either way; nothing is killed at this figure.
            job_memory_warn_mb=1800.0,
        )
    )
