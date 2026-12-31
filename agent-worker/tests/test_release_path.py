"""How a build reaches an operator, pinned as it works today.

The workflow, the tag scheme and the version rule were all held by habit and one local hook
until 2026-12-16. Nothing here judges whether the release path is the right one: it fails
when somebody changes it without meaning to, which is how `:latest` came to carry three
different images all called 1.0.13.

Stdlib only, and no YAML parser: the workflow is read as text, the same way the suite reads
the widget's JavaScript.
"""

from __future__ import annotations

import importlib.util
import json
import re
import unittest

from tests.support import REPO

WORKFLOW = REPO / ".github" / "workflows" / "docker.yml"
CHECK = REPO / "tools" / "release_check.py"


def _release_check():
    spec = importlib.util.spec_from_file_location("release_check_under_test", CHECK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _job(workflow: str, name: str) -> str:
    """One job's text: from its two-space key to the next one."""
    m = re.search(rf"^  {re.escape(name)}:\n(.*?)(?=^  [a-z][a-z-]*:\n|\Z)", workflow,
                  re.M | re.S)
    return m.group(1) if m else ""


@unittest.skipUnless(CHECK.is_file(), "tools/ is not in this checkout (not copied into the image)")
class TestAMergeToMainMustCarryAVersion(unittest.TestCase):
    """PRs #159, #160 and #161 (2026-12-15) each changed shipped files and moved `:latest`
    while still calling themselves 1.0.13. The commit hook that would have refused them fires
    on a local `git commit` on main; a pull request merged on GitHub never meets it. The
    panel's update flag and the container-skew check both compare version strings, so three
    different images were indistinguishable to both."""

    LOG = "# Changelog\n\n## 1.0.14\n\nnotes\n\n## 1.0.13\n\nolder\n"

    def setUp(self):
        self.tool = _release_check()

    def test_shipped_code_with_no_bump_is_refused(self):
        why = self.tool.verdict(["web-widget/style.css"], "1.0.13", "1.0.13", self.LOG)
        self.assertTrue(why)
        self.assertIn("did not go up", why[0])

    def test_a_bump_with_its_heading_passes(self):
        self.assertEqual(
            [], self.tool.verdict(["agent-worker/version.py", "web-widget/call.js"],
                                  "1.0.13", "1.0.14", self.LOG))

    def test_a_change_that_ships_nothing_needs_no_version(self):
        # Docs, the workflow, the tools: none of it is in the image's behaviour, and making
        # a README fix wait for a release would teach people to route around the gate.
        self.assertEqual(
            [], self.tool.verdict(["README.md", "docs/settings.md", "tools/x.py",
                                   ".github/workflows/docker.yml"],
                                  "1.0.13", "1.0.13", self.LOG))

    def test_the_version_only_ever_goes_up(self):
        why = self.tool.verdict(["agent-worker/main.py"], "1.0.13", "1.0.12", self.LOG)
        self.assertTrue(why)

    def test_ten_is_newer_than_nine(self):
        # The one comparison a string compare gets wrong, and the reason panel.js's `newer`
        # is numeric too. The gate and the flag must agree on what "went up" means.
        self.assertTrue(self.tool.newer("1.0.10", "1.0.9"))
        self.assertFalse(self.tool.newer("1.0.9", "1.0.10"))
        self.assertFalse(self.tool.newer("1.0.9", "1.0.9"))
        self.assertTrue(self.tool.newer("1.1", "1.0.99"))
        self.assertFalse(self.tool.newer("1.0", "1.0.0"))

    def test_a_bump_with_no_changelog_heading_is_refused(self):
        why = self.tool.verdict(["agent-worker/main.py"], "1.0.14", "1.0.15", self.LOG)
        self.assertEqual(1, len(why))
        self.assertIn("## 1.0.15", why[0])

    def test_an_unreleased_heading_is_not_a_release(self):
        log = self.LOG.replace("## 1.0.14", "## Unreleased\n\nwork\n\n## 1.0.14")
        why = self.tool.verdict(["agent-worker/main.py"], "1.0.13", "1.0.14", log)
        self.assertEqual(1, len(why))
        self.assertIn("Unreleased", why[0])

    def test_a_tag_names_the_version_its_commit_carries(self):
        # A tag has landed on the wrong commit twice (CLAUDE.md, the `git commit -F` rule).
        self.assertEqual([], self.tool.tag_verdict("v1.0.15", "1.0.15"))
        self.assertTrue(self.tool.tag_verdict("v1.0.14", "1.0.15"))

    def test_this_checkout_would_pass_its_own_rule(self):
        # The version in version.py has a heading in the changelog right now. Unreleased is
        # allowed here: this runs on dev, where work in flight sits under it.
        version = self.tool.version_in(
            (REPO / "agent-worker" / "version.py").read_text(encoding="utf-8"))
        self.assertTrue(version, "version.py has no APP_VERSION the check can read")
        log = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertRegex(log, r"(?m)^## v?" + re.escape(version) + r"\s*$")

    def test_the_hook_and_the_gate_agree_on_what_shipped_code_is(self):
        # Two spellings of one rule, in two languages: the hook is a shell one-liner in a
        # JSON file and cannot import this. Held equal here so they cannot drift.
        settings = REPO / ".claude" / "settings.json"
        if not settings.is_file():
            self.skipTest(".claude/ not in this checkout")
        commands = [
            hook.get("command", "")
            for entry in json.loads(settings.read_text(encoding="utf-8"))
            .get("hooks", {}).get("PreToolUse", [])
            for hook in entry.get("hooks", [])
        ]
        self.assertTrue(
            any(self.tool.SHIPPED in c and "version" in c for c in commands),
            f"no commit hook checks {self.tool.SHIPPED!r} against version.py any more")


@unittest.skipUnless(WORKFLOW.is_file(), ".github/ is not in this checkout (not copied into the image)")
class TestTheWorkflowStillGatesTheImage(unittest.TestCase):
    """The workflow is the only thing between a push and every operator's next
    `docker compose pull`, and nothing read it. Each test here is one promise CLAUDE.md or
    the workflow's own comments already make, held to."""

    def setUp(self):
        self.text = WORKFLOW.read_text(encoding="utf-8")
        self.build = _job(self.text, "build-and-push")
        self.test = _job(self.text, "test")
        self.widget = _job(self.text, "widget")

    def test_the_three_jobs_are_still_there(self):
        for name, body in (("test", self.test), ("widget", self.widget),
                           ("build-and-push", self.build)):
            self.assertTrue(body.strip(), f"the {name} job is gone or renamed")

    def test_no_image_builds_before_the_suite_and_the_widget_check(self):
        self.assertRegex(self.build, r"needs:\s*\[\s*test\s*,\s*widget\s*\]")

    def test_a_pull_request_publishes_nothing(self):
        self.assertIn("if: github.event_name != 'pull_request'", self.build)

    def test_the_branches_that_build_are_main_and_dev(self):
        m = re.search(r"^  push:\n    branches:\s*\[([^\]]*)\]\n    tags:\s*\[([^\]]*)\]",
                      self.text, re.M)
        self.assertTrue(m, "the push trigger changed shape")
        # `beta` was folded into main and deleted at 0.98.60 and `:beta` is frozen. Left in
        # this list, a push to any branch of that name would have moved it again.
        self.assertEqual(["main", "dev"], [b.strip() for b in m.group(1).split(",")])
        self.assertEqual(['"v*"'], [t.strip() for t in m.group(2).split(",")])

    def test_a_pull_request_to_main_runs_the_gates(self):
        self.assertRegex(self.text, r"(?m)^  pull_request:\n    branches:\s*\[main\]")

    def test_it_can_still_be_run_by_hand(self):
        # The way back after the Actions outage that left ghcr eleven versions behind.
        self.assertRegex(self.text, r"(?m)^  workflow_dispatch:")

    def test_latest_moves_only_from_the_default_branch(self):
        self.assertIn("type=raw,value=latest,enable={{is_default_branch}}", self.build)
        # :dev and :main come from the branch name, the version tag from a v* tag.
        self.assertIn("type=ref,event=branch", self.build)
        self.assertIn("type=semver,pattern={{version}}", self.build)

    def test_ci_installs_what_the_image_installs(self):
        for name, body in (("test", self.test), ("widget", self.widget)):
            self.assertIn(
                "-r agent-worker/requirements.txt -c agent-worker/constraints.txt", body,
                f"the {name} job no longer installs under the image's constraints")

    def test_the_gates_are_the_ones_the_commit_hook_runs(self):
        self.assertRegex(self.test, r"pip install ruff==\d+\.\d+\.\d+")
        # The browser check's tool is pinned too: it brings its own Chromium, so a release of
        # it is a change to what the check measures.
        self.assertRegex(self.widget, r"constraints\.txt playwright==\d+\.\d+\.\d+\n")
        self.assertIn("ruff check agent-worker tools", self.test)
        self.assertIn("python run_tests.py", self.test)
        self.assertIn("python tools/widget_check.py", self.widget)
        # Both engines: a job that installs one makes the other half of the check red, and
        # one narrowed with --browser would stop running Safari's without saying so.
        self.assertIn("playwright install --with-deps chromium webkit", self.widget)
        self.assertNotIn("--browser", self.widget)

    def test_the_contributor_guide_installs_the_versions_ci_runs(self):
        import re

        guide = (REPO / "CONTRIBUTING.md").read_text(encoding="utf-8")
        for tool, body in (("ruff", self.test), ("playwright", self.widget)):
            with self.subTest(tool=tool):
                pin = re.search(rf"{tool}==(\d+\.\d+\.\d+)", body).group(1)
                self.assertIn(f"{tool}=={pin}", guide)

    def test_a_merge_to_main_meets_the_release_check(self):
        self.assertIn("tools/release_check.py --base", self.test)
        self.assertIn(
            "if: github.event_name == 'pull_request' || github.ref == 'refs/heads/main'",
            self.test)
        # It reads main as it was, which a one-commit checkout does not have.
        self.assertIn("fetch-depth: 0", self.test)
        # And before the install, so a missing bump costs a second, not the suite.
        self.assertLess(self.test.index("tools/release_check.py"),
                        self.test.index("pip install"))

    def test_a_tag_push_meets_the_tag_check(self):
        self.assertIn('tools/release_check.py --tag "${{ github.ref_name }}"', self.test)

    def test_two_pushes_cannot_finish_out_of_order(self):
        m = re.search(r"^concurrency:\n  group:\s*(\S+.*)\n  cancel-in-progress:\s*(\w+)",
                      self.text, re.M)
        self.assertTrue(m, "no top-level concurrency group: two merges to main minutes "
                           "apart can leave :latest on the older commit")
        self.assertIn("github.ref", m.group(1))
        # Queued, not cancelled: a cancelled run is an image that silently never built.
        self.assertEqual("false", m.group(2))

    def test_the_image_name_follows_the_repository_owner(self):
        # GHCR does not redirect an old package path after an account rename; that bit once.
        self.assertIn("ghcr.io/${{ github.repository_owner }}/talk-wave", self.build)


class TestTheShippedComposeRunsOneImageTwice(unittest.TestCase):
    """Both containers name the same image and tag. Two different tags in the template is
    the version skew the panel warns about, shipped as the default."""

    def test_both_services_name_the_same_image(self):
        compose = (REPO / "docker-compose.yaml")
        if not compose.is_file():
            self.skipTest("docker-compose.yaml is not in this checkout")
        images = re.findall(r"^\s+image:\s*(ghcr\.io/\S+talk-wave\S*)", compose.read_text(
            encoding="utf-8"), re.M)
        self.assertEqual(2, len(images), images)
        self.assertEqual(1, len(set(images)), images)
        self.assertTrue(images[0].endswith(":latest"),
                        "the template an operator copies no longer runs :latest")


class TestTheLiveKitServerFloorIsTheComposeLine(unittest.TestCase):
    """LiveKit is its own container, so pulling Talk Wave never moves it: the compose file an
    operator copied is what they run for good. The shipped compose follows one minor line, the
    panel warns below the floor, and the two are one number - move one without the other and
    the panel either nags an operator on the line we ship or stays quiet below it."""

    def setUp(self):
        compose = REPO / "docker-compose.yaml"
        if not compose.is_file():
            self.skipTest("docker-compose.yaml is not in this checkout")
        self.compose = compose.read_text(encoding="utf-8")

    def test_the_compose_follows_the_floors_minor_line(self):
        from version import LIVEKIT_SERVER_FLOOR

        tags = re.findall(r"^\s+image:\s*livekit/livekit-server:(\S+)", self.compose, re.M)
        self.assertEqual(len(tags), 1, tags)
        line = ".".join(LIVEKIT_SERVER_FLOOR.split(".")[:2])
        self.assertEqual(tags[0], "v" + line,
                         "the compose pin and LIVEKIT_SERVER_FLOOR name different lines")

    def test_health_announces_the_floor_and_the_panel_reads_it(self):
        live = (REPO / "agent-worker" / "api" / "live.py").read_text(encoding="utf-8")
        panel = (REPO / "web-widget" / "panel.js").read_text(encoding="utf-8")
        self.assertIn('"livekitFloor": LIVEKIT_SERVER_FLOOR', live)
        self.assertIn("lkFloor = String(h.livekitFloor || '')", panel)
        self.assertIn("newer(lkFloor, lkV)", panel,
                      "the panel no longer compares the joined server against the floor")

    def test_the_card_reports_the_server_it_joined(self):
        call = (REPO / "web-widget" / "call.js").read_text(encoding="utf-8")
        start = call.index("function sendSetupNote(")
        body = call[start:call.index("\n  }\n", start)]
        self.assertIn("room.serverInfo", body)
        self.assertIn("lk: lk", body)


_LIVEKIT_TAG = re.compile(r'<script src="https://cdn\.jsdelivr\.net/npm/livekit-client@[^>]*></script>')


class TestTheLiveKitScriptIsPinnedToItsBytes(unittest.TestCase):
    """The one script on either page this repo does not serve. Without an integrity hash a
    changed file at the CDN runs in every caller's browser, beside their microphone.

    The tag used to name `livekit-client.umd.min.js`, which the package does not contain:
    the CDN generates it on request and says in the file's own header never to hash it.
    `umd.js` is the package's real, already-minified file, byte-identical to npm's copy
    (compared 2026-12-16), so that is the one named and hashed."""

    def _tags(self):
        return {name: _LIVEKIT_TAG.findall((REPO / "web-widget" / name).read_text(encoding="utf-8"))
                for name in ("index.html", "panel.html")}

    def test_both_pages_carry_one_identical_tag(self):
        tags = self._tags()
        self.assertEqual([len(v) for v in tags.values()], [1, 1], tags)
        self.assertEqual(tags["index.html"], tags["panel.html"])

    def test_the_tag_names_an_exact_version_of_a_real_file_and_its_hash(self):
        tag = self._tags()["index.html"][0]
        self.assertRegex(tag, r"livekit-client@\d+\.\d+\.\d+/dist/livekit-client\.umd\.js\"")
        self.assertNotIn(".min.js", tag, "the CDN generates that file; it cannot be hashed")
        self.assertRegex(tag, r' integrity="sha384-[A-Za-z0-9+/]{64}"')
        # Without it the browser will not check a cross-origin script against the hash.
        self.assertIn(' crossorigin="anonymous"', tag)

    def test_the_browser_harness_strips_exactly_this_tag(self):
        stub = REPO / "tools" / "panel_dev_server.py"
        if not stub.is_file():
            self.skipTest("tools/ is not in this checkout")
        src = stub.read_text(encoding="utf-8")
        literal = "".join(re.findall(r"'([^']*)'", src[src.index("LIVEKIT_TAG = ("):][:420]))
        self.assertEqual(literal, self._tags()["index.html"][0],
                         "a tag the stub does not match is not stripped, and the widget "
                         "check then waits on the real CDN")


@unittest.skipUnless(WORKFLOW.is_file(), ".github/ is not in this checkout (not copied into the image)")
class TestEveryActionIsPinnedToACommit(unittest.TestCase):
    """`@v7` is a name its owner can point at different code, and these steps hold the
    token that pushes the image. A commit cannot be moved."""

    def test_no_action_is_named_by_a_tag_or_branch(self):
        uses = re.findall(r"^\s*-?\s*uses:\s*(\S+)(.*)$", WORKFLOW.read_text(encoding="utf-8"), re.M)
        self.assertGreaterEqual(len(uses), 9, "the scan stopped finding the workflow's actions")
        for action, rest in uses:
            with self.subTest(action=action):
                self.assertRegex(action, r"^[\w.-]+/[\w.-]+@[0-9a-f]{40}$")
                # The release it was read from, so the next person can tell how old it is.
                self.assertRegex(rest, r"#\s*v\d+\.\d+\.\d+")


class TestTheInstallerFetchesARelease(unittest.TestCase):
    """The compose file runs `:latest`, built from a release. Fetched from main between
    releases it could describe an image nobody has been given yet."""

    def setUp(self):
        self.sh = (REPO / "install.sh").read_text(encoding="utf-8")

    def test_the_stack_files_come_from_the_resolved_ref_not_main(self):
        self.assertIn('RAW="https://raw.githubusercontent.com/$REPO/$REF"', self.sh)
        self.assertNotRegex(self.sh, r'RAW="[^"]*/main"')
        self.assertIn("/releases/latest", self.sh)

    def test_an_operator_can_name_the_ref_and_a_failed_lookup_stops(self):
        self.assertIn('REF="${TALKWAVE_REF:-}"', self.sh)
        lookup = self.sh[self.sh.index('if [ -z "$REF" ]; then\n  echo'):]
        self.assertLess(lookup.index("exit 1"), lookup.index('RAW='),
                        "with no release found it must stop, not fetch from an empty ref")


class TestTheBuildDoesNotLeanOnTheRunnersDockerHubLogin(unittest.TestCase):
    """2026-12-16: the hosted runner's own Docker Hub login was rejected for hours, and every
    image build died pulling public BuildKit before reading a line of ours."""

    def test_the_build_job_logs_out_before_setting_up_buildx(self):
        wf = (REPO / ".github" / "workflows" / "docker.yml").read_text(encoding="utf-8")
        job = wf.split("  build-and-push:", 1)[1]
        self.assertLess(job.index("run: docker logout"), job.index("docker/setup-buildx-action@"))


class TestTheStationContractNamesOnlyWhatWeRead(unittest.TestCase):
    """tools/station_contract.py checks a running station against the fields Talk Wave reads.
    It runs against the network, so the suite cannot run it; it can keep its list honest: only
    real read methods, only fields some code actually reads, nothing that writes."""

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            "station_contract", REPO / "tools" / "station_contract.py")
        cls.tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.tool)
        cls.code = "\n".join(
            p.read_text(encoding="utf-8") for p in (REPO / "agent-worker").rglob("*.py")
            if "tests" not in p.parts and ".venv" not in p.parts)

    def test_every_method_is_a_read_on_the_real_client(self):
        import inspect

        import station

        for name in list(self.tool.CONTRACT) + list(self.tool.MUST_ANSWER):
            with self.subTest(method=name):
                fn = getattr(station.StationClient, name, None)
                self.assertIsNotNone(fn, "the contract names a read the client does not have")
                src = inspect.getsource(fn)
                self.assertNotRegex(src, r"\.(post|put|patch|delete)\(|_post\(|_write\(",
                                    "the contract must never call a write")

    def test_every_field_is_one_talk_wave_reads(self):
        for method, paths in self.tool.CONTRACT.items():
            for path in paths:
                leaf = [p for p in path.split(".") if p != "[]"][-1]
                with self.subTest(field=f"{method}: {path}"):
                    self.assertRegex(self.code, rf"[\"']{re.escape(leaf)}[\"']",
                                     "a contract field nothing in agent-worker reads")

    def test_a_missing_field_is_told_from_an_empty_list(self):
        look = self.tool.lookup
        self.assertIs(look({"a": {}}, "a.b"), self.tool.MISSING)
        self.assertIsNone(look({"a": []}, "a.[].b"))
        self.assertEqual(look({"a": [{"b": 1}]}, "a.[].b"), 1)
