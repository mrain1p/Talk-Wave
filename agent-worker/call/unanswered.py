"""A call that died in prepare() or start() left nothing in /calls.

The record is written by the session's shutdown callback, and that is only
registered once the session has started. So the failure an operator most
needs to read was the one with no transcript: no provider picked, a missing
key, a model that would not build. The caller heard ringing until the
widget gave up at 40 seconds, on every call, and the panel showed a quiet
line (review, 2026-12-16). The exception still propagates: the SDK logs it
and shuts the job down exactly as before.
"""
from __future__ import annotations

import contextlib
import logging

log = logging.getLogger("callin.agent")


@contextlib.contextmanager
def noted(call):
    """Around the worker's prepare() and start(): note a failure, then let it go on up."""
    try:
        yield
    except Exception as e:
        note(call, e)
        raise


def note(call, e: Exception) -> None:
    """Write down a call that failed before the session started. Never raises."""
    log.error("the call never reached the DJ: %s: %s", type(e).__name__, e)
    record = getattr(call, "record", None)
    if record is None:
        return      # it died before there was anyone to write about
    try:
        record.problem(f"the call never reached the DJ: {type(e).__name__}: {e}")
        cfg = getattr(call, "cfg", None) or {}
        # Once started, the shutdown callback owns the write (and this problem
        # line rides in it); before that, nobody does.
        if not getattr(call, "_started", False) and cfg.get("record_calls", True):
            record.write(reason="failed before the DJ answered",
                         keep=int(cfg.get("record_keep") or 0))
    except Exception as err:                                    # noqa: BLE001
        log.warning("could not record the failed call: %s", err)
