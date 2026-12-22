#!/usr/bin/env python
"""Run the whole suite in PARALLEL, one process per test module.

`python -m unittest test_sidecar` runs 700+ tests in one process, serially —
paid on every commit (the pre-commit hook) and every CI run. The tests are
already split into tests/test_*.py by subject, and nothing crosses between
them at runtime, so they parallelise cleanly: this runs each module in its own
process at once and the wall time collapses towards the slowest single module.

Coverage is identical to test_sidecar: TestEveryTestClassIsAggregated pins
that the aggregator names every class under tests/, so running the modules
directly can neither miss nor add a test. This is a FASTER WAY to run the same
suite, not a different suite.

    python run_tests.py            # all modules, in parallel
    python run_tests.py -v         # per-module PASS/FAIL as they finish

RUN_TESTS_DEADLINE=<seconds> gives the run its own deadline: past it, every
worker still running is killed WITH its children and the run exits 124 (the
code GNU timeout uses, which the pre-commit hook reads as "too slow", not
"red"). The hook sets it below its own `timeout`, because on Windows the
venv's python.exe is a launcher: `timeout` killed the launcher and left the
real interpreters behind it running, eating the CPU the next attempt needed.
Unset means no deadline.

Stdlib only (subprocess, concurrent.futures, tempfile) — the venv still needs
nothing new. Each worker gets its OWN temp dir for the writable-path env vars,
so parallel modules can never scribble on each other's settings/secrets/auth.
"""

from __future__ import annotations

import concurrent.futures
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent

# Seconds each of the known-slow modules took on the operator's machine
# (2026-12-13: the whole suite was 221-352s wall, ~1886s of work over 8
# workers). Only the ORDER matters: started last, the slowest module sets the
# wall time on its own while the other workers sit idle. Anything not listed
# is ranked by file size, which tracks the rest well enough.
_KNOWN_SLOW = {
    "tests.test_station": 186,
    "tests.test_call_flow": 159,
}

# Exit code for a run that hit RUN_TESTS_DEADLINE — GNU timeout's.
DEADLINE_EXIT = 124
# Set when the deadline fired: the exit must not join the pool's threads.
_HARD_EXIT = False

_live: dict[str, subprocess.Popen] = {}
_live_lock = threading.Lock()
_stopping = threading.Event()


def _modules() -> list[str]:
    """Every test module, as a dotted name. Discovered, not listed — a new
    tests/test_x.py is picked up the moment it lands, the same property the
    aggregator's own guard relies on."""
    return sorted(
        f"tests.{p.stem}"
        for p in (HERE / "tests").glob("test_*.py")
    )


def _slowest_first(modules: list[str]) -> list[str]:
    """The same modules, the longest-running submitted first."""
    def cost(module: str) -> tuple[int, int]:
        path = HERE / (module.replace(".", "/") + ".py")
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        return (_KNOWN_SLOW.get(module, 0), size)
    return sorted(modules, key=cost, reverse=True)


def _kill_tree(proc: subprocess.Popen) -> None:
    """A worker and everything under it. On Windows the venv's python.exe
    is a launcher with the real interpreter as its CHILD, so killing the
    pid alone leaves the work running."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           capture_output=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _stop_everything() -> list[str]:
    """Refuse new workers and kill the running ones; their module names."""
    with _live_lock:
        _stopping.set()
        running = dict(_live)
    for proc in running.values():
        _kill_tree(proc)
    return sorted(running)


def _run_one(module: str) -> tuple[str, int, str]:
    """One module in its own process, with private writable paths so parallel
    workers never collide on /tmp/settings.json and friends."""
    with tempfile.TemporaryDirectory(prefix="wt-test-",
                                     ignore_cleanup_errors=True) as tmp:
        env = dict(os.environ)
        env.update(
            LOG_TO_FILE="0",
            SETTINGS_PATH=str(Path(tmp) / "settings.json"),
            SECRETS_PATH=str(Path(tmp) / "secrets.json"),
            ADMIN_AUTH_PATH=str(Path(tmp) / "auth.json"),
            CALLS_PATH=str(Path(tmp) / "calls"),
            LISTENERS_PATH=str(Path(tmp) / "listeners.json"),
            # 0 disables the sampler: a test that builds the real app must
            # not poll the station over the network.
            LISTENER_SAMPLE_INTERVAL="0",
            # The on-air store (clips, and the mic sessions under it) and the loop that
            # watches it for a call asking for the station's mic (api/mic_air.py): a temp
            # dir, and no watcher, for the same reason.
            ONAIR_PATH=str(Path(tmp) / "onair"),
            MIC_AIR_INTERVAL="0",
        )
        env.pop("RUN_TESTS_DEADLINE", None)
        # Checked and registered under one lock, so a worker can never start
        # after the deadline has already swept the live ones.
        with _live_lock:
            if _stopping.is_set():
                return module, DEADLINE_EXIT, "not started: the deadline passed"
            proc = subprocess.Popen(
                [sys.executable, "-m", "unittest", module],
                cwd=str(HERE), env=env, text=True,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            _live[module] = proc
        try:
            out, err = proc.communicate()
        finally:
            with _live_lock:
                _live.pop(module, None)
        # unittest writes its summary to stderr.
        return module, proc.returncode, (err or "") + (out or "")


def _deadline() -> float | None:
    """RUN_TESTS_DEADLINE as seconds, or None for no deadline."""
    raw = os.environ.get("RUN_TESTS_DEADLINE", "").strip()
    try:
        secs = float(raw) if raw else 0.0
    except ValueError:
        return None
    return secs if secs > 0 else None


def main() -> int:
    verbose = "-v" in sys.argv[1:]
    modules = _modules()
    started = time.monotonic()
    failures: list[tuple[str, str]] = []
    deadline = _deadline()

    # One worker per CPU is the right size: each module is CPU-bound Python in
    # its own interpreter, and the network is never touched.
    workers = min(len(modules), (os.cpu_count() or 4))
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
    futures = [pool.submit(_run_one, m) for m in _slowest_first(modules)]
    try:
        for fut in concurrent.futures.as_completed(futures, timeout=deadline):
            module, code, output = fut.result()
            ok = code == 0
            if verbose:
                print(f"  {'ok  ' if ok else 'FAIL'}  {module}", flush=True)
            if not ok:
                failures.append((module, output))
    except concurrent.futures.TimeoutError:
        killed = _stop_everything()
        pool.shutdown(wait=False, cancel_futures=True)
        # A short grace for the killed workers' threads to clean their temp
        # dirs; never long enough to become the hang the deadline prevents.
        concurrent.futures.wait(futures, timeout=10)
        global _HARD_EXIT
        _HARD_EXIT = True
        # A failure seen before the deadline is still a failure: printed in
        # full and reported red, not folded into "slow" (review, 2026-12-13).
        for module, output in sorted(failures):
            print(f"\n===== {module} FAILED =====\n{output.strip()}")
        print(f"\nRUN_TESTS_DEADLINE ({deadline:.0f}s) passed with "
              f"{len(killed)} module(s) still running - killed, with their "
              f"children: {', '.join(killed) or 'none'}.", flush=True)
        return 1 if failures else DEADLINE_EXIT
    pool.shutdown(wait=True)

    elapsed = time.monotonic() - started
    if failures:
        for module, output in sorted(failures):
            print(f"\n===== {module} FAILED =====\n{output.strip()}")
        print(f"\n{len(failures)} of {len(modules)} modules failed "
              f"in {elapsed:.0f}s.")
        return 1
    print(f"\nAll {len(modules)} test modules passed in {elapsed:.0f}s "
          f"({workers} workers).")
    return 0


if __name__ == "__main__":
    code = main()
    if _HARD_EXIT:
        # Not sys.exit: interpreter exit joins the pool's threads, and one
        # still reading a pipe a stray grandchild holds open would hang the
        # run the deadline exists to end.
        sys.stdout.flush()
        os._exit(code)
    sys.exit(code)
