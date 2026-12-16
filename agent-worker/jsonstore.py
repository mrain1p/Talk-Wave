"""One on-disk JSON store idiom, written once.

Nine write blocks across eight modules under data/ had independently grown the
same shape: make the parent, write JSON through a neighbouring temp file, chmod
it (a Synology share hands new files mode 000 — root walks through it, a
non-root container cannot read past it), then os.replace onto the real name so a
concurrent reader never sees a half-written file. This is that shape, with the
two axes that genuinely differ between sites — the file mode and whether the
directory is chmod'd too — as parameters. Everything else is identical here.

Consolidated at Batch 6 (2026-08-29). Platform layer: imported downward by the
surfaces and the stores; imports nothing internal.
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

log = logging.getLogger("callin.jsonstore")


def store_path(env_var: str, default) -> Path:
    """The store's path: the env override, else the built-in default. Accepts a
    str or Path default (os.environ.get returns it untouched when unset) and
    always returns a Path — the three lines every store opened with."""
    return Path(os.environ.get(env_var, default))


class StoreUnreadable(OSError):
    """The store is THERE and could not be read, so nothing was written over it.

    An OSError on purpose: every caller that already survives a failed write
    survives this one the same way, and none of them needs a new except clause
    to stop a wipe."""


def _guard(path: Path, kind: type) -> None:
    """Refuse to replace a store this process could not have read.

    Every store here is read-modify-write, and every reader answers "empty"
    for a file it cannot read. Put together, that is a wipe: settings.json
    arrives mode 000 on a Synology share (or a share hiccups for a second), the
    panel paints defaults, the operator flips one switch, and save() replaces
    every stored setting with that one key. The rename needs the DIRECTORY's
    permission, not the file's, so it succeeded. Same shape for the API keys,
    the premise shelf and two hundred held voicemails (review, 2026-12-16).

    Two different faults, two different answers:

      * it cannot be OPENED — the bytes are fine and we are not allowed at
        them. Refuse: writing now destroys what a chmod would have given back.
      * it opens and is not this store (not JSON, or the wrong shape) — a
        refusal here would lock the operator out of ever saving again, over a
        file nobody can use. So it is moved aside under a dated name, bytes
        intact, and the write goes ahead. A zero-length file after a power cut
        is this branch, and costs nothing.
    """
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return
    except ValueError as e:                     # JSONDecodeError, bad UTF-8
        why = f"is not JSON ({e})"
    except OSError as e:
        raise StoreUnreadable(
            f"{path.name} exists but cannot be read ({e.__class__.__name__}), so "
            "nothing was saved over it. Fix its owner and permissions under "
            "data/ and save again.") from e
    else:
        if isinstance(data, kind):
            return
        why = f"holds a {type(data).__name__}, not a {kind.__name__}"
    aside = path.with_name(f"{path.name}.damaged-{time.strftime('%Y%m%d-%H%M%S')}")
    try:
        path.replace(aside)
        log.warning("%s %s — kept as %s, and a fresh one is being written",
                    path, why, aside.name)
    except OSError as e:
        log.warning("%s %s and could not be moved aside (%s) — replacing it",
                    path, why, e)


def write_atomic(path, data: Any, *, file_mode: int = 0o644,
                 dir_mode: int | None = None, indent: int | None = 1,
                 sort_keys: bool = False, ensure_ascii: bool = True,
                 guard: bool = False) -> None:
    """Serialise `data` to `path` as JSON, atomically and mode-set.

    tmp is `<name>.<pid>.tmp` alongside the target; json.dump into it;
    best-effort chmod the parent (when dir_mode given — the mode-000 fix) then
    the tmp; then replace. chmod is best-effort on purpose: Windows ACLs don't
    map and the mode tightens, never gates.

    The pid is in the temp name because data/ has more than one writer: the
    web process and every call's own job process. On one shared `<name>.tmp`,
    one writer's replace could move the OTHER's half-written temp into place.
    The voicemail sweep reads `.json` files only, so any `.tmp` is invisible
    to it either way.

    `guard=True` is for a store that is read, changed and written back: see
    `_guard`. It raises StoreUnreadable instead of writing.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if guard:
        _guard(path, type(data))
    tmp = path.parent / f"{path.name}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=indent, sort_keys=sort_keys,
                      ensure_ascii=ensure_ascii)
        targets = ([(path.parent, dir_mode)] if dir_mode is not None else [])
        targets.append((tmp, file_mode))
        for target, mode in targets:
            try:
                os.chmod(target, mode)
            except OSError:
                pass
        tmp.replace(path)
    finally:
        # Only ever there when something above failed: a per-pid name is not
        # overwritten by the next writer, so it is not left to pile up.
        tmp.unlink(missing_ok=True)


def read_or(path, seed: Any = None, *, warn: bool = False):
    """Parsed JSON, or `seed` when the file is absent or corrupt. When `seed` is
    a dict or list a parsed value of the WRONG type collapses to it too (the
    `data if isinstance(...) else {}` guard every store wrote by hand). A caller
    that must tell absent from corrupt — admin_auth's fail-closed gate — reads
    the file itself and does NOT use this.
    """
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return seed
    except (OSError, ValueError) as e:          # ValueError covers JSONDecodeError
        if warn:
            log.warning("unreadable JSON store %s (%s) — using the seed", path, e)
        return seed
    if isinstance(seed, (dict, list)) and not isinstance(data, type(seed)):
        return seed
    return data
