"""Turn-taking: when the DJ decides the caller has finished, and what may cut the DJ off.

Everything the panel's Turn-taking section sets reaches the SDK through turn_handling(), as one
dict, because the SDK drops the separate arguments when that dict is passed. Split out of
call/session.py, which builds the session and is on the size ledger's SPLITTING list.
"""
from __future__ import annotations


def _number(cfg: dict, key: str) -> float:
    """A configured number, or 0 when it is unset or unreadable.

    0 means "leave the SDK's own default alone", not "no delay". Passing a
    literal zero would make the DJ answer the instant the caller stops making
    sound, which is not patience, it is interrupting — so an unset value has
    to pass nothing at all rather than pass zero.
    """
    try:
        return float(cfg.get(key) or 0)
    except (TypeError, ValueError):
        return 0.0


def turn_handling(cfg: dict) -> dict:
    """Everything about who is talking, in ONE dict.

    It has to be one dict. `AgentSession` accepts `allow_interruptions`,
    `min_endpointing_delay` and `max_endpointing_delay` as separate arguments,
    but it only reads them on the branch where `turn_handling` was NOT passed:

        turn_handling = (
            _migrate_turn_handling(..., allow_interruptions=..., ...)
            if not is_given(turn_handling) else turn_handling
        )

    We passed both — `turn_handling` for preemptive generation, the three
    kwargs for turn-taking — so the SDK took the dict and dropped the rest on
    the floor. Every one of those three settings was in the panel, documented,
    saved, and doing nothing: `allow_interruptions=False` still resolved to
    `enabled: True`, and endpointing stayed at the stock 0.3/2.5.

    That is the whole explanation for the DJ being chopped mid-sentence on real
    calls. `min_duration` defaults to 0.5s of SOUND — not words — and with the
    station stream playing into the caller's room, half a second of the record
    they are listening to reads as an interruption. The operator's own remedy,
    the one `allow_interruptions`' help text names, could not be applied.
    """
    interruption: dict = {"enabled": bool(cfg.get("allow_interruptions", True))}
    hold = _number(cfg, "min_interruption_secs")
    if hold > 0:
        interruption["min_duration"] = hold

    endpointing: dict = {}
    for key, target in (("min_endpointing_delay", "min_delay"),
                        ("max_endpointing_delay", "max_delay")):
        value = _number(cfg, key)
        if value > 0:
            endpointing[target] = value
    if cfg.get("adaptive_endpointing"):
        endpointing["mode"] = "dynamic"

    out = {
        # Preemptive generation stays OFF. It starts a reply from a PARTIAL
        # transcript, and when that speculative turn contains a tool call the
        # final user turn lands after it — leaving a function call followed by
        # a user turn, which Gemini rejects outright:
        #   "Please ensure that function call turn comes immediately after a
        #    user turn or after a function response turn." (400)
        # The call then dies mid-conversation. It only surfaced once the
        # station tools were reachable and the DJ started calling them.
        "preemptive_generation": {"enabled": False},
        "interruption": interruption,
        "turn_detection": local_turn_detector(),
    }
    if endpointing:
        out["endpointing"] = endpointing
    return out


def local_turn_detector():
    """The end-of-turn model, named so it is always the one inside the worker.

    Left to the SDK, the default picks LiveKit's hosted `v1` model whenever the worker runs in
    `dev` mode (run-local.ps1 does) and the LiveKit key is set, which it always is here: the
    caller's audio would be streamed to a cloud gateway this deployment never signed up for,
    and fall back to the local model only after that failed. `v1-mini` runs in-process from
    weights bundled in livekit-local-inference, with no network and no download.
    """
    from livekit.agents import inference

    return inference.TurnDetector(version="v1-mini")
