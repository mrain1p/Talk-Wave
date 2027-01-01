# Contributing to Talk Wave

**In plain words:** Talk Wave is a Python server and a plain-JavaScript web page. To change it you need Python, a virtual environment and one browser for the checks. Work on the `dev` branch, run three checks before each commit, and keep each commit to one concern. Nothing here needs a station, a LiveKit server or an API key: the tests fake all three.

[← back to the README](README.md)

---

## Where things are

| You want to change | Look in | Read first |
|---|---|---|
| What the DJ does on a call, the HTTP routes, settings | `agent-worker/` | [agent-worker/CLAUDE.md](agent-worker/CLAUDE.md) |
| The call card, the player, the settings panel | `web-widget/` | [web-widget/CLAUDE.md](web-widget/CLAUDE.md) |
| How the parts fit, and the rules no change may break | | [docs/architecture.md](docs/architecture.md) |
| A measuring tool or the browser check | `tools/` | [tools/README.md](tools/README.md) |
| What an operator reads | `README.md`, `docs/` | the page itself |

`.claude/skills/` holds step-by-step guides for the recurring jobs (adding a setting, writing a test, verifying in a browser). They are written for an AI agent and read fine as a checklist for a person.

## Set up

```bash
python -m venv .venv
.venv/Scripts/pip install -r agent-worker/requirements.txt -c agent-worker/constraints.txt playwright==1.66.0 ruff==0.16.5   # bin/ instead of Scripts/ off Windows
.venv/Scripts/python -m playwright install chromium webkit
```

Use the virtual environment's Python for everything below. The system one has none of the dependencies and fails at the first import, which looks nothing like a test failure.

## The three checks

Run all three before every commit. CI runs the same three and builds no image unless they pass.

```bash
.venv/Scripts/ruff check agent-worker tools                 # lint: bug classes only, not taste
cd agent-worker && ../.venv/Scripts/python run_tests.py     # the suite, a few minutes
.venv/Scripts/python tools/widget_check.py                  # both pages in Chromium and WebKit (from the repo root)
```

A fourth, `python tools/release_check.py`, runs in CI on anything headed for `main`: a change that ships code must carry a higher version and its changelog heading. That is the maintainer's step at release, not yours.

**CI has no `.env`.** If you keep one in your checkout for running the stack, the suite reads it. A test that depends on a station URL or an allowed origin must set that value itself, or it passes for you and fails on GitHub.

## Rules a change must keep

The full list, with the code and the test that holds each one, is in [docs/architecture.md](docs/architecture.md). The ones a first change runs into:

1. **A caller is a stranger.** Anything that changes the station sits behind an operator switch and the caller-tier permissions, and is declared in `agent-worker/call/tools/registry.py`. Nowhere else.
2. **Secrets never come back out.** The server says whether a key is set, never the key. A stored key only travels to the host it was saved for.
3. **Settings are read fresh for every call.** Do not cache them. A new setting lives in five places; the `talkwave-setting` skill lists them.
4. **One routing table.** A new HTTP route goes in `agent-worker/token_server.py`, its handler in the `api/` module named for its job. A path the page fetches must also be answered by `tools/panel_dev_server.py`, the browser check's stand-in server.
5. **One copy of a fact.** If the station already knows something (voices, personas, providers), read it from the station. Do not add a second place to configure it.
6. **Files stay under 600 lines** in `agent-worker/` and `web-widget/` unless a test ledger says otherwise, and so does function complexity. The failing test tells you which ledger and what to write in it.

## Tests

- Standard library only (`unittest`). No test touches the network: fake the client.
- A new test class is imported in `agent-worker/test_sidecar.py` or it never runs. A test guards this, so you will be told.
- Name the class for the claim it defends: `TestStoredKeysStayHome`, not `TestSecrets2`.
- A fix for something that broke gets a test that fails without the fix, with a comment saying what broke.
- A change to either page gets a row in `tools/widget_check.py` when the behaviour can be driven in a browser.

## Commits and pull requests

- Branch from `dev` and open the pull request against `dev`. `main` is what released images are built from and moves only at a release.
- One concern per commit. The subject is a lowercase sentence about the effect: `the guide's portrait opens under the show's name instead of squeezing it`.
- The body is the long form: why, what was measured, what was not run. The next person finds out why from `git log`.
- Do not change `agent-worker/version.py` or add a version heading to `CHANGELOG.md`. Add a line under `## Unreleased` if an operator would notice the change.
- Comments say why, not what, and name the incident when there was one.
- Examples in tracked files are invented: `192.168.1.10` for a host, `example.org` for a site. No real addresses, hostnames or keys, in files or commit messages.

## Reporting a security problem

Please do not open a public issue for something that lets a caller do what they should not. Use GitHub's private "Report a vulnerability" button on the repository's Security tab. [docs/security.md](docs/security.md) describes what is enforced today.
