"""
Front-door passwords, stored as salted PBKDF2 hashes — never plaintext.

Two independent levels, because they protect different things:

  ADMIN  the settings panel, the keys, the test endpoints. Whoever holds this
         controls the application and can spend your API keys.
  GUEST  the call itself — the Call button, /token, the embed. Optional. Set
         one when the page is reachable from the internet and you want only
         the people you gave the code to able to ring the booth.

Admin implies guest: an operator never needs two passwords to make a call.
The reverse is emphatically not true, which is the whole point of the split —
a guest can use the phone without being handed the controls. They must be
different from each other; set_guest_password refuses a match.

Recovery, in order of preference:
  1. Set CALLIN_ADMIN_KEY in the environment — it is always accepted
     alongside the stored admin password (break-glass override), including
     from an address the lockout has shut out: api/auth.py compares it before
     the lockout is consulted. The stored passwords get no such pass.
  2. Delete data/admin-auth.json and restart — back to first-run open mode.
IP bans from failed attempts live in memory: restarting the app clears them.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
from pathlib import Path

log = logging.getLogger("callin.auth")

AUTH_PATH = Path(
    os.environ.get("ADMIN_AUTH_PATH", Path(__file__).parent.parent / "data" / "admin-auth.json")
)

_ITERATIONS = 240_000
_lock = threading.Lock()


def _read() -> dict:
    try:
        with open(AUTH_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, OSError):
        # Deliberately NOT the same answer as "no file". See unreadable().
        return {}


def unreadable() -> str | None:
    """Why the password store cannot be read, or None if it can.

    'No file' and 'a file we cannot read' both used to come back as an empty
    dict, and an empty dict means "no password has been set". That is a gate
    falling open on a configuration error: is_set() goes False,
    _auth_configured() goes False, and the panel drops into first-run mode —
    unauthenticated — while a perfectly good password sits on disk.

    The way to produce one is not exotic. Run the container as a non-root user
    against a data/ whose files root wrote, and every store in it becomes
    unreadable at once. The phone already fails closed here; the panel did not.

    So the two cases are told apart, and a store that exists but will not open
    is treated as "a password IS configured, and nothing can satisfy it" —
    CALLIN_ADMIN_KEY is the way back in, which is what it is for.
    """
    # One read, not two. is_set() and guest_is_set() both call this and then
    # _read(), and both run on every gated request — so the file was being
    # opened twice per check for an answer the first open already had.
    try:
        with open(AUTH_PATH, encoding="utf-8") as f:
            json.load(f)
    except FileNotFoundError:
        return None
    except PermissionError:
        return (f"{AUTH_PATH} exists but cannot be read — check the file's "
                f"owner and mode. Set CALLIN_ADMIN_KEY to get back in.")
    except json.JSONDecodeError:
        return (f"{AUTH_PATH} is not valid JSON, so no password can be "
                f"verified. Set CALLIN_ADMIN_KEY to get back in.")
    except OSError as e:
        return f"{AUTH_PATH} cannot be read ({e}). Set CALLIN_ADMIN_KEY to get back in."
    return None


def _slot(data: dict, scope: str) -> dict:
    """The admin record is the file's top level — that's where it has always
    lived, and existing installs must keep working. Guest lives in a subkey."""
    if scope == "guest":
        sub = data.get("guest")
        return sub if isinstance(sub, dict) else {}
    return data


# --- the verified-key cache ---------------------------------------------------
# One PBKDF2 at 240k iterations is ~100 ms on a NAS CPU, and it ran on the
# event loop for EVERY keyed request: the panel's own fetches, a signed-in
# caller's 20-second /live poll, and — because /live is public — any junk
# X-Call-Key a stranger cared to repeat. The whole single-threaded server
# stood still for each one (review, 2026-11-15).
#
# So a verdict is remembered, briefly, and these are the rules that keep that
# honest:
#
#   * The cache key is an HMAC over the STORED RECORD (salt, hash, iterations)
#     and the presented password, under a secret minted per process. The
#     password itself is never kept, and a verdict is bound to the record it
#     was reached against — a changed password is a new salt, so the old
#     verdict is simply unreachable. A hit cannot outlive a password change
#     even when the file is replaced behind our back, because the record is
#     still read from disk on every check.
#   * Every writer below calls forget_verified() anyway. Belt and braces: the
#     binding above is what makes it correct, this is what makes it obvious.
#   * Right and wrong answers live in separate, bounded tables, so a flood of
#     junk keys can fill the wrong-answer table and never push a signed-in
#     operator's verdict out of the other.
#   * CALLIN_ADMIN_KEY is compared in api/auth.py before this is ever asked,
#     so the break-glass key is never in here to be cached wrongly.
#
# The lockout is untouched: api/auth.py still counts every wrong attempt. This
# only stops the same question costing a hash each time it is asked.
_VERIFIED_TTL = 300.0
# Longer than the widget's 20-second poll, or a browser holding a stale code
# would be re-hashed on every other one.
_REFUTED_TTL = 120.0
_VERIFIED_MAX = 64
_REFUTED_MAX = 512
_CACHE_SECRET = secrets.token_bytes(32)
_verified: dict[bytes, float] = {}    # cache key -> monotonic forget-at
_refuted: dict[bytes, float] = {}


def _cache_key(record: dict, password: str) -> bytes:
    material = "\x00".join((
        str(record.get("salt")), str(record.get("hash")),
        str(record.get("iterations", _ITERATIONS)), password,
    ))
    return hmac.new(_CACHE_SECRET, material.encode("utf-8", "surrogatepass"),
                    hashlib.sha256).digest()


def _remember(table: dict[bytes, float], key: bytes, until: float,
              limit: int, now: float) -> None:
    if key not in table and len(table) >= limit:
        for stale in [k for k, t in table.items() if t <= now]:
            del table[stale]
        while len(table) >= limit:
            del table[next(iter(table))]        # oldest first: dicts keep order
    table[key] = until


def forget_verified() -> None:
    """Drop every remembered verdict. Called whenever a password or guest code
    is set, changed or cleared."""
    _verified.clear()
    _refuted.clear()


def _derive(password: str, salt: str, iterations: int) -> str:
    """The expensive part, on its own so a test can count how often it runs."""
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode(), bytes.fromhex(salt), iterations).hex()


def _check(record: dict, password: str) -> bool:
    if not (password and record.get("hash") and record.get("salt")):
        return False
    try:
        key = _cache_key(record, password)
        now = time.monotonic()
        if _verified.get(key, 0.0) > now:
            return True
        if _refuted.get(key, 0.0) > now:
            return False
        calc = _derive(password, record["salt"],
                       int(record.get("iterations", _ITERATIONS)))
        ok = hmac.compare_digest(calc, record["hash"])
    except (ValueError, TypeError):
        return False
    if ok:
        _remember(_verified, key, now + _VERIFIED_TTL, _VERIFIED_MAX, now)
    else:
        _remember(_refuted, key, now + _REFUTED_TTL, _REFUTED_MAX, now)
    return ok


def _hash(password: str) -> dict:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _ITERATIONS)
    return {"hash": digest.hex(), "salt": salt.hex(), "iterations": _ITERATIONS}


def _write(data: dict) -> None:
    AUTH_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = AUTH_PATH.with_suffix(".tmp")
    # Owner-only from the moment it exists: it was created world-readable and narrowed
    # a line later. Hashes, not passwords, and still nobody else's to read.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
    try:
        os.chmod(tmp, 0o600)        # a temp left by an older build keeps its old mode
    except OSError:
        pass
    tmp.replace(AUTH_PATH)


# --- panel sessions -----------------------------------------------------------
# What the operator's browser keeps after signing in. It used to keep the PASSWORD, in
# localStorage, for good: anyone at that computer, and any script that ever ran on the
# page, could read the real thing, and the only way to take it back was to change it
# (2026-12-16 security review). It keeps one of these instead.
#
# Stateless on purpose: two processes share data/ and neither needs a session table. The
# token is an expiry, a nonce and an HMAC under a key derived from the STORED RECORD, so
# changing the password is a new salt and a new hash and every session issued under the
# old one stops verifying, with nothing to sweep. A session opened with CALLIN_ADMIN_KEY
# is signed under that key instead, and dies when the key is changed.
#
# A session is not a password: it opens the panel, and it can never be offered as the
# CURRENT password to set a new one (api/auth.handle_set_password).
SESSION_TTL_SECS = 30 * 86400
_SESSION_MARK = "tws1"


def is_session(key: str) -> bool:
    return str(key or "").startswith(_SESSION_MARK + ".")


def _session_keys(break_glass: str) -> dict[str, bytes]:
    keys = {}
    record = _slot(_read(), "admin")
    if record.get("hash"):
        keys["p"] = hmac.new(bytes.fromhex(record["hash"]), b"talkwave panel session",
                             hashlib.sha256).digest()
    if break_glass:
        keys["k"] = hmac.new(break_glass.encode("utf-8", "surrogatepass"),
                             b"talkwave panel session", hashlib.sha256).digest()
    return keys


def session_issue(*, break_glass: str = "", by_break_glass: bool = False) -> str:
    """A fresh session token. `by_break_glass` says which credential opened it."""
    kind = "k" if by_break_glass else "p"
    key = _session_keys(break_glass).get(kind)
    if not key:
        raise ValueError("no credential to sign a session under")
    body = f"{_SESSION_MARK}.{kind}.{int(time.time()) + SESSION_TTL_SECS}.{secrets.token_hex(8)}"
    return body + "." + hmac.new(key, body.encode(), hashlib.sha256).hexdigest()


def session_valid(token: str, *, break_glass: str = "") -> bool:
    try:
        mark, kind, expires, nonce, mac = str(token or "").split(".")
        if mark != _SESSION_MARK or int(expires) < time.time():
            return False
        key = _session_keys(break_glass).get(kind)
    except (ValueError, OSError):
        return False
    if not key:
        return False
    body = f"{mark}.{kind}.{expires}.{nonce}"
    return hmac.compare_digest(mac, hmac.new(key, body.encode(), hashlib.sha256).hexdigest())


def is_set() -> bool:
    """True when a password is configured — including when the store exists
    but will not open. An unreadable store is not an absent one, and guessing
    'absent' is the guess that unlocks the panel."""
    if unreadable():
        return True
    return bool(_slot(_read(), "admin").get("hash"))


def guest_is_set() -> bool:
    """Same rule as is_set(), and for a sharper reason.

    `front_access: auto` — the default — is "open until a guest code exists",
    so this answering False is what holds the phone open. An unreadable store
    answering False would swing the line open to anyone the moment a file
    permission went wrong, which is the door-fell-open failure the explicit
    modes were written to avoid. Unreadable means "assume a code is set";
    verify_guest then cannot match it, so the line refuses instead.
    """
    if unreadable():
        return True
    return bool(_slot(_read(), "guest").get("hash"))


def costs_a_hash(password: str) -> bool:
    """Whether checking this password against the store would run PBKDF2 —
    i.e. some slot it would be tried against has no remembered verdict. Lets
    a public path throttle the expensive half and leave cached answers alone
    (review, 2026-11-28, H1)."""
    if not password:
        return False
    data = _read()
    now = time.monotonic()
    for slot in ("admin", "guest"):
        record = _slot(data, slot)
        if not (record.get("hash") and record.get("salt")):
            continue
        try:
            key = _cache_key(record, password)
        except (ValueError, TypeError):
            continue
        if _verified.get(key, 0.0) <= now and _refuted.get(key, 0.0) <= now:
            return True
    return False


def verify(password: str) -> bool:
    return _check(_slot(_read(), "admin"), password)


def verify_guest(password: str) -> bool:
    """Admin opens the guest door too — an operator shouldn't need to carry
    two passwords to place a call."""
    data = _read()
    return _check(_slot(data, "guest"), password) or _check(
        _slot(data, "admin"), password
    )


def set_password(password: str) -> None:
    with _lock:
        # A store we could not read reads as {}, so writing here replaces it —
        # including any guest code in it. That is the CALLIN_ADMIN_KEY recovery
        # path doing its job (nothing else can reach this while the store is
        # unreadable, since verify() cannot succeed), but it is a real loss and
        # it should not happen quietly.
        why = unreadable()
        if why:
            log.warning("replacing an unreadable password store — %s", why)
        data = _read()
        if _check(_slot(data, "guest"), password):
            raise ValueError("the admin password must differ from the guest password")
        data.update(_hash(password))
        _write(data)
        forget_verified()
    log.info("admin password updated")


def set_guest_password(password: str) -> None:
    """Refuses a guest password that matches the admin one. Sharing the code
    with callers would otherwise hand every one of them the controls — the
    single most likely way to get this wrong."""
    with _lock:
        data = _read()
        if _check(_slot(data, "admin"), password):
            raise ValueError("the guest password must differ from the admin password")
        data["guest"] = _hash(password)
        _write(data)
        forget_verified()
    log.info("guest password updated")


def clear_guest_password() -> None:
    with _lock:
        data = _read()
        data.pop("guest", None)
        _write(data)
        forget_verified()
    log.info("guest password cleared — the call line is open again")
