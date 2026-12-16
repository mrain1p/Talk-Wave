---
name: talkwave-release
description: Cut a Talk Wave release — bump APP_VERSION, commit, push, and confirm CI built and published the image before telling the operator to pull. Use when asked to release, ship, publish, cut a version, or move :latest.
---

# Release Talk Wave

Images publish from GitHub Actions to `ghcr.io/mrain1p/talk-wave`:

| Ref | Tag |
|---|---|
| `main` | `:latest` |
| `dev` | `:dev` |
| `vX.Y.Z` tag | `:X.Y.Z` |

**Two branches only — `main` and `dev` — and work happens on `dev`, never directly on
`main`** (operator's instruction, 2026-08-24: the `beta` and `open-lines` branches were
folded into dev at 0.98.60 and deleted). The operator does not want iterative tweaks on
main until a change is ready to publish. Note for deployments: `:beta` stopped moving at
0.98.60 — a compose still naming it pulls a frozen image; the live lanes are `:dev` and
`:latest`. If a third branch ever appears, fold it into dev and delete it when done.

## When to cut one, and what to call it

**A new heading in `CHANGELOG.md` IS a release.** Write the heading, cut the tag at that
version, publish the notes — one act, not three. The rule exists because the alternative was
measured: on 2026-08-15 the newest release was fourteen builds and twenty commits behind
`:latest`, and everything an operator would want to read about was in the image and nowhere
else. Tagging when a batch "feels finished" is what produced that gap; a heading is a decision
somebody already made, so it cannot drift.

**How the number got here.** The series restarted at **0.97.0** on 2026-08-15, from 0.10.159 —
the operator's ask, "close to a 1.0 but not quite there" — and 1.0.0 shipped on 2026-11-15 as a
deliberate call, not an accident of counting. Patch within the series (1.0.1, 1.0.2…) for
ordinary work; the next minor or major is the operator's call too.

**It only ever goes UP.** Everything that compares two versions — the panel's update flag,
the container-skew check — parses them part by part, so 0.9.7 would sort *below* 0.10.159 and
every deployment would report an update that was really a downgrade. That is why the restart
went to 97 and not to 9.

## The motion

1. **Bump `agent-worker/version.py`.** `APP_VERSION` is the only place the number lives; both
   the worker and the token server read it. Keep it in step with the git tag.
2. **Run the suite first** — see the `talkwave-test` skill. CI runs tests *then* builds, so a
   red suite means no image, and finding that out from Actions wastes ten minutes.
3. **Commit.** Two hard rules:
   - **Use `git commit -F <file>`.** PowerShell here-strings break on embedded double quotes and
     git parses the fragments as pathspecs. This has twice put tags on the wrong commit.
   - **Never add a `Co-Authored-By: Claude` trailer.** The operator rewrote this repo's entire
     history with git-filter-repo to strip it and does not want Claude in the Contributors list.
     This overrides the default commit convention.
   - Subject style: `0.9.69 - the call transcript stops disagreeing with the call`. Lowercase
     prose, version prefix, describes the *effect*.
4. **Push to `dev`.** CI builds `:dev`; check what tag the NAS compose names before
   telling the operator to pull.
5. **When it is good, PR `dev` → `main`.** The suite also runs on those PRs; PRs build no
   image. So does `tools/release_check.py`: a PR that changes `agent-worker/` or
   `web-widget/` without a higher `APP_VERSION` and its `CHANGELOG.md` heading (or with
   `## Unreleased` still standing) goes red before anything installs. Run it yourself
   first with no arguments: it compares this checkout against `origin/main`. Merge, and
   `:latest` moves. Fast-forward `dev` after the merge so
   "are these in sync?" stays answerable at a glance.
6. **Tag and publish the GitHub Release** — merging alone leaves the Releases page stale,
   which sat on v0.9.45 for 85 versions before anyone noticed. The notes are the version's
   CHANGELOG.md entry (write that entry BEFORE the merge — high level, grouped, no laundry
   list, no AI commentary), extracted verbatim.

   **The entry is SHORT and user-facing (operator's rule, 2026-09-01: "aint nobody have
   time for that").** A bold headline per item and at most a sentence or two behind it —
   what's new and what's fixed in the operator's terms, never mechanism tours, never
   measurement essays (verdicts and numbers live in module docstrings, memory and the
   ledger, not on the release page). Vary the voice; do NOT stamp literal "What's new /
   What's fixed" headings on every release. The 0.99.15 page was rewritten to this form —
   read it for the register. Full-width lines still apply (one unwrapped line per bullet).

   **Same-day releases share one story** (operator, 2026-09-01: "combine our last release
   notes... so we dont have 10 versions of release notes in one day"): when a release lands
   within hours of the previous one, the NEW changelog entry absorbs the earlier bullets,
   the earlier heading shrinks to a one-line pointer forward, and the earlier RELEASE PAGE
   body becomes the same pointer. Tags stay 1:1 with headings — only the stories merge.
   v0.99.17→v0.99.18 is the exemplar:

   ```bash
   git tag vX.Y.Z <main merge commit> && git push origin vX.Y.Z
   gh release create vX.Y.Z --title "vX.Y.Z" --latest --notes-file <changelog entry>
   ```

   The tag push also builds the pinned `:X.Y.Z` image — wait for that run too before
   telling the operator the version exists to pin against.

## Before telling the operator to pull

Check **both** CI jobs passed and the GHCR digest actually changed:

```bash
gh run list --branch dev --limit 3
```

```bash
gh run watch
```

A green `test` job with a skipped or failed `build-and-push` means nothing shipped. Do not say
"pull it" until you have seen the new digest — the operator runs `:latest` and a stale pull is
indistinguishable from a broken fix.

## After a pull, check for version skew

The worker and the token server are the **same image in two containers**. A redeploy that
recreates one and not the other leaves them skewed, and it has happened. Check both — but they
answer in different places, since `/health` is served by the web half alone and the worker
publishes no port:

```bash
curl -s http://<host>:8100/health
docker logs talkwave-worker 2>&1 | grep 'talk-wave worker' | tail -1
```

The panel raises "The two containers disagree" on its own, but only once a call has been
answered since the panel's process booted — an older record is evidence about the past, not
about what is running now (2026-08-16).
