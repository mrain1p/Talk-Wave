#!/usr/bin/env python
"""Whether what is about to reach `main` is a release, said by CI rather than by habit.

The rule is the repo's own (CLAUDE.md, Conventions): `main` is what `:latest` ships from, a
change to shipped code there carries a version bump, and the version has a CHANGELOG heading.
Until this file the only thing holding it was a PreToolUse hook on `git commit` on `main` —
which a pull request merged on GitHub never meets. PRs #159, #160 and #161 (2026-12-15) each
moved `:latest` while still calling themselves 1.0.13: no tag, no notes, and both the panel's
"update available" flag and the container-skew check compare version strings, so both were
blind to three different images.

Three modes, all read-only:

    release_check.py --base <ref> [--head <ref>]   a merge or push to main
    release_check.py --tag v1.2.3                  a tag push: the tag names version.py
    release_check.py                               this checkout against origin/main

Exit 0 when the rule holds or does not apply (no shipped code changed), 1 with the reason
when it does not. Stdlib and git only: the CI step runs before anything is installed.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

# What counts as shipped code. The commit hook in .claude/settings.json spells the same rule
# for a local commit on main; TestAMergeToMainMustCarryAVersion holds the two spellings equal.
SHIPPED = r"^(agent-worker|web-widget)/"
VERSION_FILE = "agent-worker/version.py"


def parts(version: str) -> tuple[int, ...]:
    return tuple(int(n) if n.isdigit() else 0 for n in str(version).split("."))


def newer(a: str, b: str) -> bool:
    """Numeric, part by part — the same comparison panel.js's `newer` makes, because the
    flag in the panel and this gate must agree about what "went up" means. A string compare
    calls 1.0.9 newer than 1.0.10."""
    pa, pb = parts(a), parts(b)
    width = max(len(pa), len(pb))
    return pa + (0,) * (width - len(pa)) > pb + (0,) * (width - len(pb))


def version_in(source: str) -> str:
    m = re.search(r"""^APP_VERSION\s*=\s*["']([^"']+)["']""", source, re.M)
    return m.group(1) if m else ""


def verdict(changed: list[str], base_version: str, head_version: str,
            changelog: str) -> list[str]:
    """Every reason this is not a release yet; empty means it may ship."""
    if not any(re.search(SHIPPED, path) for path in changed):
        return []
    why = []
    if not head_version:
        why.append(f"{VERSION_FILE} has no APP_VERSION")
    elif not newer(head_version, base_version):
        why.append(
            f"shipped code changed but the version did not go up ({base_version or '?'} -> "
            f"{head_version}). Bump APP_VERSION in {VERSION_FILE} in the release commit on "
            "dev, before the pull request.")
    if head_version and not re.search(
            r"^## v?" + re.escape(head_version) + r"\s*$", changelog, re.M):
        why.append(f"CHANGELOG.md has no '## {head_version}' heading")
    if re.search(r"^## Unreleased\s*$", changelog, re.M):
        why.append("CHANGELOG.md still has a '## Unreleased' heading: the release commit "
                   "turns it into the version's heading")
    return why


def tag_verdict(tag: str, head_version: str) -> list[str]:
    if tag.removeprefix("v") != head_version:
        return [f"tag {tag} does not name the version this commit calls itself "
                f"({head_version or '?'}): the tag is on the wrong commit, or the bump is "
                "missing"]
    return []


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", check=True).stdout


def show(ref: str, path: str) -> str:
    try:
        return git("show", f"{ref}:{path}")
    except subprocess.CalledProcessError:
        return ""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--base", default=None, help="what main was before (a ref or sha)")
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--tag", default="", help="check a tag names version.py instead")
    args = ap.parse_args()

    head_version = version_in(show(args.head, VERSION_FILE))
    if args.tag:
        why = tag_verdict(args.tag, head_version)
        label = f"tag {args.tag}"
    else:
        base = "origin/main" if args.base is None else args.base
        # A push event with no `before` (a manual run, a brand-new branch) has nothing to
        # compare against. Saying so beats guessing a base and failing on the guess.
        if not base.strip("0"):
            print("release check: no base to compare against, skipped")
            return 0
        changed = git("diff", "--name-only", base, args.head).split()
        why = verdict(changed, version_in(show(base, VERSION_FILE)), head_version,
                      show(args.head, "CHANGELOG.md"))
        label = f"{base}..{args.head}"
    if why:
        print(f"release check FAILED ({label}):")
        for line in why:
            print(f"  - {line}")
        return 1
    print(f"release check: ok ({label}, version {head_version or '?'})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
