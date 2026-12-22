"""Tests about this repo rather than about the product: its structure, its
skills and its commit gate. If one of these fails, something about how the
project is kept has slipped rather than something a caller would hear.

Documentation drift lives next door in test_docs.py.

Split out of test_sidecar.py; see tests/__init__.py.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
import settings as settings_store
from tests.support import AGENT_WORKER, REPO


class TestTheSuiteIsNotQuietlyNotRunning(unittest.TestCase):
    """A test that passes because it never ran is worse than no test.

    Three file-mode tests were written `skipUnless(POSIX)`, so on the author's
    Windows box they reported success while containing a broken constructor —
    only CI, on Linux, ever executed them. That is the failure mode this
    guards: the suite looking green while part of it is inert.

    Deliberately narrow. It does not try to judge whether a test is any good;
    it checks the two things that make one silently worthless — never
    executing, and having no assertions at all.
    """

    def _classes(self):
        import inspect
        import test_sidecar

        # Leading underscore is this suite's marker for a shared fixture
        # (_TempStores), which is a base class and correctly has no tests.
        return [
            (name, obj) for name, obj in vars(test_sidecar).items()
            if inspect.isclass(obj) and issubclass(obj, unittest.TestCase)
            and not name.startswith("_")
        ]

    def test_every_test_class_actually_has_tests(self):
        empty = sorted(
            name for name, cls in self._classes()
            if not [m for m in dir(cls) if m.startswith("test")]
        )
        self.assertFalse(empty, f"test classes with no tests in them: {empty}")

    def test_every_test_asserts_something(self):
        import inspect
        import re

        silent = []
        for name, cls in self._classes():
            for attr in dir(cls):
                if not attr.startswith("test"):
                    continue
                try:
                    src = inspect.getsource(getattr(cls, attr))
                except (OSError, TypeError):
                    continue
                if not re.search(r"\bself\.(assert|fail)\w*\(", src):
                    silent.append(f"{name}.{attr}")
        self.assertFalse(
            sorted(silent),
            f"tests that assert nothing, so they cannot fail: {sorted(silent)}")

    @unittest.skipUnless(hasattr(os, "getuid"), "POSIX-only tests are the point")
    def test_the_posix_only_tests_are_reachable_somewhere(self):
        # On POSIX — which is CI, and the container — nothing may be skipped
        # for the POSIX reason. If this ever fails, a test is inert everywhere.
        import test_sidecar

        for name in ("TestWrittenFilesGetExplicitModes",):
            cls = getattr(test_sidecar, name)
            reason = getattr(cls, "__unittest_skip_why__", "")
            self.assertFalse(
                getattr(cls, "__unittest_skip__", False),
                f"{name} is skipped on POSIX too, so it never runs: {reason}")


class TestTheRoutingTableIsInOnePlace(unittest.TestCase):
    """`token_server.py` is a map and nothing else: every handler lives in
    `api/`, and every route is registered in that one block.

    Two things depend on it holding. TestWidgetServerContract reads
    `token_server.py` alone to check that every path the widget fetches is served —
    a route registered inside `api/` would be invisible to it, and the widget
    would 404 with nothing to say so. And a handler nobody routes is the
    failure mode this codebase keeps producing in other forms: the control
    exists, the code is right, and there is no way to reach it.
    """

    @classmethod
    def setUpClass(cls):
        import ast

        here = AGENT_WORKER
        cls.server = (here / "token_server.py").read_text(encoding="utf-8")
        cls.modules = sorted((here / "api").glob("*.py"))
        cls.handlers = {}
        for path in cls.modules:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in tree.body:
                if (isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef))
                        and node.name.startswith("handle_")):
                    cls.handlers[node.name] = path.name

    def test_the_scan_found_the_package(self):
        # A scan that quietly matched nothing would make the rest pass forever.
        self.assertGreater(len(self.modules), 8)
        self.assertGreater(len(self.handlers), 20)

    def test_every_handler_in_the_package_is_routed(self):
        # WHOLE WORD. A bare substring test passes for `handle_live` as long
        # as `handle_live_preview` is routed, which is exactly the shape this
        # codebase keeps producing: delete the /live route and nothing says
        # so. `_` is a word character, so the boundary does the work.
        orphans = sorted(
            f"{mod}:{name}" for name, mod in self.handlers.items()
            if not re.search(r"\b" + re.escape(name) + r"\b", self.server))
        self.assertEqual(
            orphans, [],
            "these handlers exist and nothing serves them — either register "
            f"them in build_app() or delete them: {orphans}")

    def test_no_module_registers_routes_of_its_own(self):
        stray = sorted(p.name for p in self.modules
                       if "router.add" in p.read_text(encoding="utf-8"))
        self.assertEqual(
            stray, [],
            "routes registered outside token_server.py are invisible to the "
            f"widget's contract test: {stray}")

    def test_nothing_in_the_package_imports_the_server(self):
        # An import back the other way is how a split quietly becomes one
        # module in twelve files.
        back = sorted(p.name for p in self.modules
                      if "import token_server" in p.read_text(encoding="utf-8"))
        self.assertEqual(back, [], f"api/ must not depend on its caller: {back}")


class TestTheRefusalCardIsWrittenOnce(unittest.TestCase):
    """One door, one card. The admin refusal was written out at thirty-six
    call sites plus four byte-identical private helpers, and the copies had
    already come apart: five dropped `authRequired`, including one branch of
    the change-password handler whose other branch sets it.

    Nobody could see that difference, which is the rest of the finding —
    `authRequired` is emitted by every one of these and read by nothing: not
    the widget, not the panel, not a test. It is kept (removing a response
    field is the operator's call) but it now has one definition, so it is one
    line to delete rather than thirty-six to find.

    Other doors answer 401 too and they are NOT this card. Each is named
    below with what makes it different, because "some other 401s exist" is
    how this list would rot back into thirty-six.
    """

    # file -> how many 401s it may write for itself, and why they are not the
    # admin card.
    OTHER_DOORS = {
        "wire.py": (1, "the card itself"),
        "auth.py": (3, "the password door answering for ITSELF — a lockout "
                       "reason from _auth_gate/_auth_fail, not the admin "
                       "gate's `auth_error`, and authRequired is flatly true "
                       "because you are being asked for a password right now"),
        "player.py": (1, "the caller's door, not the operator's: a guest code "
                         "is what is missing and the panel's admin flag would "
                         "mean nothing on it"),
        "tokens.py": (1, "the mint's guest door — it answers guestRequired, "
                         "which is the flag the WIDGET actually reads"),
        "hook_receiver.py": (1, "the station proving itself to us over HMAC. "
                                "No CORS and no auth_error: nothing about it "
                                "is a browser being turned away"),
    }

    def test_no_module_writes_the_admin_refusal_for_itself(self):
        import re as _re

        extra = []
        for path in sorted((AGENT_WORKER / "api").glob("*.py")):
            src = path.read_text(encoding="utf-8")
            n = len(_re.findall(r"status=401", src))
            allowed = self.OTHER_DOORS.get(path.name, (0, ""))[0]
            if n > allowed:
                extra.append(f"{path.name}: {n} 401s, {allowed} accounted for")
        self.assertEqual(
            extra, [],
            "these write their own refusal instead of calling wire.refused. "
            "Use it; or, if this really is a different door, say so in "
            f"OTHER_DOORS with what makes it different: {extra}")

    def test_the_card_still_carries_both_fields(self):
        # The one definition, asserted rather than assumed — every caller
        # above now depends on it and nothing else does.
        from unittest import mock

        from api import wire

        req = mock.Mock()
        req.get = lambda k, d=None: {"auth_error": "", "auth_required": True}.get(k, d)
        with mock.patch.object(wire, "_cors", lambda _r, res: res):
            body = wire.refused(req).body.decode("utf-8")
        self.assertIn('"error": "not allowed"', body)
        self.assertIn('"authRequired": true', body)

    def test_the_gates_are_what_put_the_reason_on_the_request(self):
        # refused() reads `auth_error`/`auth_required` off the request and
        # writes neither. If the gates stopped setting them the card would
        # quietly say "not allowed" to everything, which is the failure it
        # was built to prevent.
        gates = (AGENT_WORKER / "api" / "auth.py").read_text(encoding="utf-8")
        for key in ("auth_error", "auth_required"):
            self.assertIn(f'request["{key}"]', gates,
                          f"nothing in api/auth.py sets {key} any more")


class TestEveryStoreDefaultsToTheOneDataDir(unittest.TestCase):
    """With no `*_PATH` env set, every on-disk store must resolve its default
    to the ONE shared `data/` dir. The suite overrides each path into a temp
    dir, so the default branch of each store constant — the
    `Path(__file__).parent.parent[.parent] / "data" / ...` in settings,
    secrets, admin-auth, call records and the listener log — is otherwise
    never exercised. A file moved to a new depth without fixing its `.parent`
    chain would ship a store writing somewhere else, silently, and nothing in
    the suite would see it (every test sets the path). This runs a clean
    subinterpreter with the path env cleared and pins where each default lands.
    It is also the guard a future `settings.data_dir()` consolidation would
    need before it could safely route these constants through one helper.
    """

    # module attribute -> the basename it must own under the shared data/ dir.
    STORES = {
        "settings.SETTINGS_PATH": "settings.json",
        "secrets_store.SECRETS_PATH": "secrets.json",
        "admin_auth.AUTH_PATH": "admin-auth.json",
        "call.record.CALLS_DIR": "calls",
        "api.stats.LISTENERS_PATH": "listeners.json",
    }

    def test_all_store_defaults_share_one_data_dir(self):
        probe = (
            "import json\n"
            "import settings, secrets_store, admin_auth\n"
            "from call import record\n"
            "from api import stats\n"
            "print(json.dumps({\n"
            "  'settings.SETTINGS_PATH': str(settings.SETTINGS_PATH),\n"
            "  'secrets_store.SECRETS_PATH': str(secrets_store.SECRETS_PATH),\n"
            "  'admin_auth.AUTH_PATH': str(admin_auth.AUTH_PATH),\n"
            "  'call.record.CALLS_DIR': str(record.CALLS_DIR),\n"
            "  'api.stats.LISTENERS_PATH': str(stats.LISTENERS_PATH),\n"
            "}))\n"
        )
        # Clear the five overrides the suite sets; keep the rest of the env (a
        # subprocess still needs PATH etc.). LOG_TO_FILE off so an import can't
        # touch data/logs.
        env = {k: v for k, v in os.environ.items()
               if k not in ("SETTINGS_PATH", "SECRETS_PATH", "ADMIN_AUTH_PATH",
                            "CALLS_PATH", "LISTENERS_PATH")}
        env["LOG_TO_FILE"] = "0"
        out = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(AGENT_WORKER), env=env,
            capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        # Logs go to stderr; the last stdout line is the JSON regardless.
        resolved = json.loads(out.stdout.strip().splitlines()[-1])

        parents = set()
        for attr, basename in self.STORES.items():
            p = Path(resolved[attr])
            self.assertEqual(p.name, basename,
                             f"{attr} default basename changed: {p}")
            self.assertEqual(p.parent.name, "data",
                             f"{attr} default is not under a data/ dir: {p}")
            parents.add(str(p.parent))
        self.assertEqual(
            len(parents), 1,
            f"store defaults scattered, not one data/ dir: {sorted(parents)}")


class TestTheParallelRunnerRunsTheSameSuite(unittest.TestCase):
    """run_tests.py runs the suite in parallel, one process per test module —
    the fast path for the pre-commit hook and CI. Its correctness rests on one
    claim: it runs EXACTLY the modules the aggregator names, so it can neither
    miss nor invent a test. This pins that its discovery matches the modules
    test_sidecar imports (and names run_tests.py for the untested-module
    guard next door)."""

    def test_it_discovers_every_test_module(self):
        import run_tests

        discovered = set(run_tests._modules())
        on_disk = {
            f"tests.{p.stem}"
            for p in (AGENT_WORKER / "tests").glob("test_*.py")
        }
        self.assertEqual(discovered, on_disk)
        self.assertIn("tests.test_house_rules", discovered)

    def test_the_slowest_go_first_and_none_go_missing(self):
        # Started last, test_station (186s on 2026-12-13) set the wall time
        # alone while seven workers sat idle.
        import run_tests

        modules = run_tests._modules()
        order = run_tests._slowest_first(modules)
        self.assertEqual(sorted(order), modules)
        self.assertEqual(order[0], "tests.test_station")

    def test_a_deadline_kills_the_workers_and_their_children(self):
        # The hook's `timeout` killed only the venv's python.exe LAUNCHER on
        # Windows; the interpreter under it ran on, eating the CPU the next
        # attempt needed (2026-12-13). The runner's own deadline kills the
        # whole tree and exits 124 — the code the hook reads as "too slow".
        import run_tests

        pids = []

        def _sleeper(module):
            with run_tests._live_lock:
                proc = subprocess.Popen(
                    [sys.executable, "-c", "import os, time; "
                     "print(os.getpid(), flush=True); time.sleep(120)"],
                    stdout=subprocess.PIPE, text=True)
                run_tests._live[module] = proc
            pids.append(int(proc.stdout.readline()))
            proc.communicate()
            with run_tests._live_lock:
                run_tests._live.pop(module, None)
            return module, proc.returncode, ""

        saved = (run_tests._run_one, run_tests._modules)
        old_env = os.environ.get("RUN_TESTS_DEADLINE")
        run_tests._run_one = _sleeper
        run_tests._modules = lambda: ["tests.test_house_rules"]
        os.environ["RUN_TESTS_DEADLINE"] = "3"
        try:
            import contextlib
            import io

            with contextlib.redirect_stdout(io.StringIO()) as said:
                code = run_tests.main()
        finally:
            run_tests._run_one, run_tests._modules = saved
            run_tests._stopping.clear()
            if old_env is None:
                os.environ.pop("RUN_TESTS_DEADLINE", None)
            else:
                os.environ["RUN_TESTS_DEADLINE"] = old_env
        self.assertEqual(run_tests.DEADLINE_EXIT, code)
        self.assertIn("tests.test_house_rules", said.getvalue())
        self.assertEqual(1, len(pids), "the sleeper never started")
        # The pid the INTERPRETER printed — under the launcher on Windows.
        self.assertFalse(self._alive(pids[0]),
                         "the interpreter under the launcher survived")

    @staticmethod
    def _alive(pid: int) -> bool:
        if os.name == "nt":
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                capture_output=True, text=True).stdout
            return str(pid) in out
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True

    def test_no_deadline_unless_asked(self):
        import run_tests

        old = os.environ.pop("RUN_TESTS_DEADLINE", None)
        try:
            self.assertIsNone(run_tests._deadline())
            os.environ["RUN_TESTS_DEADLINE"] = "690"
            self.assertEqual(690.0, run_tests._deadline())
        finally:
            os.environ.pop("RUN_TESTS_DEADLINE", None)
            if old is not None:
                os.environ["RUN_TESTS_DEADLINE"] = old


class TestNewCodeDoesNotArriveUntested(unittest.TestCase):
    """A new module with no tests is the way coverage rots — quietly, one file
    at a time, while the suite stays green and says nothing.

    The bar here is deliberately low: every module must be *reached* by the
    suite at all. It does not judge how well. It exists so that adding a file
    is a decision to test it rather than an oversight, and it adapts on its own
    — a module added tomorrow is covered by this rule the moment it lands.

    Low is not the same as free, and it was free until 2026-09-17: the check
    was a substring search over the suite's whole text, so a module whose stem
    is an ordinary word — `notes.py`, `topics.py`, `record.py` — passed on the
    prose in somebody else's docstring. It reads NAMES now: identifiers the
    suite's code actually uses, plus string constants that are whole dotted
    paths (importlib and mock.patch reach modules that way). A comment can no
    longer cover a file.
    """

    @staticmethod
    def _names_the_suite_uses(tests_dir) -> set:
        """Every module name the suite's CODE mentions, prose excluded."""
        import ast

        seen: set = set()
        for path in sorted(tests_dir.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        seen.add(a.name)
                        seen.add(a.name.split(".")[-1])
                elif isinstance(node, ast.ImportFrom):
                    if node.module:
                        seen.add(node.module)
                        seen.add(node.module.split(".")[-1])
                    for a in node.names:
                        seen.add(a.name)
                elif isinstance(node, ast.Attribute):
                    seen.add(node.attr)
                elif isinstance(node, ast.Name):
                    seen.add(node.id)
                elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                    # A module can be reached by string too — importlib,
                    # mock.patch, a path joined onto AGENT_WORKER, a ledger
                    # key. What they all have in common is NO SPACES; prose
                    # always has them, which is the whole distinction being
                    # drawn here. Split into parts so "call/air_verdict.py"
                    # and "a/b.py::f.g" both name what they name.
                    if re.fullmatch(r"[\w./\:-]+", node.value):
                        seen.add(node.value)
                        seen.update(re.split(r"[./\:-]+", node.value))
        return seen

    def test_every_module_is_reached_by_the_suite(self):
        here = AGENT_WORKER
        # The whole package, not this file. When the suite was one file, "the
        # suite's source" and "this file" were the same string; after the split
        # they are not, and reading only this module would have quietly dropped
        # the check to whatever test_house_rules.py happens to mention.
        named = self._names_the_suite_uses(here / "tests")
        # A scan that quietly matched nothing would pass this forever.
        self.assertGreater(len(named), 500)

        untested = []
        for path in sorted(here.rglob("*.py")):
            if path.name in ("test_sidecar.py", "__init__.py"):
                continue
            if "__pycache__" in path.parts or ".venv" in path.parts:
                continue
            # The tests are what does the covering; they are not code awaiting
            # coverage of their own.
            if "tests" in path.parts:
                continue
            rel = path.relative_to(here)
            dotted = str(rel.with_suffix("")).replace("\\", "/").replace("/", ".")
            if dotted not in named and path.stem not in named:
                untested.append(str(rel).replace("\\", "/"))

        self.assertEqual(
            untested, [],
            "these modules are never imported or named anywhere in the suite, so "
            "nothing here would notice if they broke. Write a test, or say in the "
            f"test file why they cannot have one: {untested}",
        )


class TestTheCallHarnessOnlyDialsLocal(unittest.TestCase):
    """tools/call_harness.py places REAL calls — a minted token dispatches an
    agent job that spends LLM and TTS money and, on the live box, occupies the
    concurrency slot. The master plan's toolbox rule is 'never mint a token
    against the live deployment', so the harness hard-refuses any non-localhost
    server with no override flag: a convenience flag is how 'never' becomes
    'once, by accident'. Source-read from here (the harness itself needs a
    running stack, which the suite must never touch) in the same way
    TestWidgetServerContract reads the widget."""

    def test_the_refusal_exists_and_has_no_escape_hatch(self):
        src = (REPO / "tools" / "call_harness.py").read_text(encoding="utf-8")
        self.assertIn("refuse_remote(args.server)", src,
                      "the harness no longer checks its target before minting")
        self.assertIn('("localhost", "127.0.0.1", "::1")', src,
                      "the localhost allowlist changed shape — make sure it "
                      "still refuses everything else")
        for flag in ("--remote-ok", "--force", "--i-know", "--unsafe"):
            self.assertNotIn(flag, src,
                             "the guard has grown an override flag; remove it "
                             "— pointing this at a deployment is never right")


class TestTheWidgetHarnessOnlyDrivesLocal(unittest.TestCase):
    """tools/widget_check.py (A4, adopted 2026-08-28) drives a real browser
    at a widget stub. Pointed at the operator's deployment it would hammer a
    live box to answer a dev-box question, so it hard-refuses any
    non-localhost base with no override flag — the same 'never becomes once,
    by accident' rule as the call harness above. Source-read, because the
    harness needs playwright and a browser, which the suite must never."""

    def test_the_refusal_exists_and_has_no_escape_hatch(self):
        src = (REPO / "tools" / "widget_check.py").read_text(encoding="utf-8")
        self.assertIn("refuse_remote(args.base)", src,
                      "the harness no longer checks its target")
        self.assertIn('("localhost", "127.0.0.1", "::1")', src,
                      "the localhost allowlist changed shape")
        for flag in ("--remote-ok", "--force", "--i-know", "--unsafe"):
            self.assertNotIn(flag, src,
                             "the guard has grown an override flag; remove "
                             "it — a browser harness never drives a "
                             "deployment")
        # And the suite's own no-new-dependency rule holds: playwright is
        # imported lazily with a helpful refusal, never at module top.
        self.assertIn("from playwright.sync_api import", src)
        self.assertLess(src.index("def main"),
                        src.index("from playwright.sync_api import"),
                        "playwright import moved to module scope — the "
                        "tool must degrade to a message, not a crash, on "
                        "a box without it")


class TestTheRetiredEvalStaysRetired(unittest.TestCase):
    """tools/tool_eval.py was deleted at 0.10.146. This is the note saying why,
    so it does not get rebuilt.

    It asked the same question `SCENARIO_SET=triage` asks — does the DJ fire the
    right tool — with three scenarios, FAKE tools that only recorded, and no
    grading beyond printing what happened. The triage set asks it with eleven
    scenarios, the REAL wrappers (so a tool's own guidance is under test too), a
    PASS/FAIL per scenario and a rate over repeats. Two harnesses answering one
    question is how they drift apart, and the weaker one is the one nobody
    notices has rotted — which is exactly what happened to the drill between
    0.10.138 and 0.10.145.

    Its one intent with no home moved with it: "a show change is a takeover, not
    a song request" is a triage scenario now. The other two were config-
    dependent (confirm-before-sending, which rides a setting) and chat-only (the
    Close button), and both are held at the prompt level in test_conduct and
    test_chat.
    """

    def test_it_has_not_come_back(self):
        self.assertFalse(
            (REPO / "tools" / "tool_eval.py").exists(),
            "tool_eval.py is back. If a second tool-routing harness is really "
            "wanted, say why here — otherwise the triage set is the one that is "
            "maintained, graded and run.")

    def test_its_surviving_scenario_lives_in_the_triage_set(self):
        src = (AGENT_WORKER / "scripted_call.py").read_text(encoding="utf-8")
        self.assertIn("a show change is a takeover, not a song request", src)
        self.assertIn("subwave_takeover_show", src)


class TestTheDrillHarnessTracksTheModulesItDrives(unittest.TestCase):
    """scripted_call.py is the instrument every conduct verdict rests on, and
    it broke silently for seven versions because nothing held it to the code it
    drives.

    0.10.138 moved the promise patterns into `promises.py` and made `_NUDGE` a
    dict keyed by kind. The harness went on naming `promise_guard.PROMISES_ACTION`
    and passing `promise_guard._NUDGE` as a string — an AttributeError on the
    first turn where the DJ speaks without calling a tool, which is the exact
    case the sweep exists to measure. So from 0.10.138 to 0.10.145 the drill
    could not run, the suite was green throughout, and the last numbers anyone
    quoted were taken before the break.

    The product modules already hold each other honest this way (test_chat pins
    the chat line and the phone to one `unbacked`). This does the same for the
    harness: every first-party name it imports, and every attribute it reads off
    a first-party module, has to still be there. Static — the harness itself
    needs a provider key and a live station, which the suite must never touch.
    """

    HARNESS = "scripted_call.py"

    @classmethod
    def setUpClass(cls):
        import ast

        cls.tree = ast.parse((AGENT_WORKER / cls.HARNESS).read_text(encoding="utf-8"))
        cls.ast = ast

    def _first_party(self, dotted: str) -> bool:
        """A module that lives in this repo, as opposed to the SDK or stdlib.

        Only ours are checked: a third-party rename is not this test's business,
        and importing whatever happens to be installed is how a house-rules test
        starts failing for reasons that have nothing to do with the house.
        """
        top = dotted.split(".")[0]
        return ((AGENT_WORKER / f"{top}.py").is_file()
                or (AGENT_WORKER / top / "__init__.py").is_file())

    def test_the_scan_found_the_harness(self):
        # Guard the guard: an empty parse would make everything below vacuous.
        self.assertTrue(
            any(isinstance(n, (self.ast.FunctionDef, self.ast.AsyncFunctionDef))
                and n.name == "run_scenario"
                for n in self.ast.walk(self.tree)),
            "scripted_call.py no longer has run_scenario — this test is "
            "reading the wrong file or the harness has been rewritten",
        )

    def test_every_name_it_imports_from_our_code_still_exists(self):
        import importlib

        missing = []
        for node in self.ast.walk(self.tree):
            if not isinstance(node, self.ast.ImportFrom) or node.level:
                continue
            if not node.module or not self._first_party(node.module):
                continue
            module = importlib.import_module(node.module)
            for alias in node.names:
                if hasattr(module, alias.name):
                    continue
                # `from brain import conduct_chat` is a SUBMODULE import and is
                # perfectly valid even though `brain/__init__.py` does not pull
                # it in — the attribute only appears once something imports it.
                # Without this the guard fails on a legal import, which it did
                # the first time the harness reached for the typed conduct.
                try:
                    importlib.import_module(f"{node.module}.{alias.name}")
                except ImportError:
                    missing.append(f"{node.module}.{alias.name}")
        self.assertEqual(
            missing, [],
            "the harness imports names our code no longer defines: "
            f"{missing}. It will raise on the run, not here — fix the harness "
            "against the module that moved.",
        )

    def test_every_attribute_it_reads_off_our_modules_still_exists(self):
        import importlib

        # alias -> dotted module, for `import x`, `import x as y` and
        # `from a import b` (where b is itself a module, e.g. `from call
        # import promise_guard`).
        bound: dict[str, str] = {}
        for node in self.ast.walk(self.tree):
            if isinstance(node, self.ast.Import):
                for alias in node.names:
                    if self._first_party(alias.name):
                        bound[alias.asname or alias.name.split(".")[0]] = alias.name
            elif isinstance(node, self.ast.ImportFrom) and node.module and not node.level:
                for alias in node.names:
                    dotted = f"{node.module}.{alias.name}"
                    if self._first_party(dotted) and (
                            AGENT_WORKER / node.module / f"{alias.name}.py").is_file():
                        bound[alias.asname or alias.name] = dotted

        self.assertIn("promise_guard", bound,
                      "the harness no longer imports the promise guard — if "
                      "that is deliberate, the sweep has stopped measuring the "
                      "DJ the product ships")

        missing = []
        for node in self.ast.walk(self.tree):
            if not isinstance(node, self.ast.Attribute):
                continue
            if not isinstance(node.value, self.ast.Name):
                continue
            dotted = bound.get(node.value.id)
            if not dotted:
                continue
            module = importlib.import_module(dotted)
            if not hasattr(module, node.attr):
                missing.append(f"{node.value.id}.{node.attr}")
        self.assertEqual(
            sorted(set(missing)), [],
            "the harness reads attributes our code no longer has: "
            f"{sorted(set(missing))}. This is the 0.10.138 break, again.",
        )


class TestTheDrillBuildsEveryToolTheCallDoes(unittest.TestCase):
    """The sweep must hand the model the same tool surface a caller gets.

    It did not, for ninety-odd versions. `build_curation_tools` was added to
    call/session.py at 0.10.132 and never to scripted_call.py, so the hearts and
    the never-play list could not be exercised — and, worse, could not be seen
    to be missing: COVERAGE lists what the surface HAS against what fired, so a
    tool absent from the surface appears in neither column. The drill reported
    full coverage of a surface four tools short.

    What it looked like instead was a conduct fault. Asked to put a heart on the
    record, the DJ had no like tool and mimed it with an on-air announcement —
    the exact shape 0.10.93 exists to prevent, from the instrument rather than
    the product. And 0.97.24, a fix to the un-like path, shipped through a gate
    that structurally could not test it.

    Static, and by builder rather than by tool name: the harness needs a
    provider key and a live station, which the suite must never touch.
    """

    @staticmethod
    def _builders(path):
        import ast

        tree = ast.parse(path.read_text(encoding="utf-8"))
        return {n.func.id for n in ast.walk(tree)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                and n.func.id.startswith("build_") and n.func.id.endswith("_tools")}

    def test_the_scan_found_both_files(self):
        # Guard the guard: two empty sets compare equal and prove nothing.
        self.assertIn("build_library_tools",
                      self._builders(AGENT_WORKER / "call" / "session.py"))
        self.assertIn("build_library_tools",
                      self._builders(AGENT_WORKER / "scripted_call.py"))

    def test_the_harness_builds_what_the_call_builds(self):
        call = self._builders(AGENT_WORKER / "call" / "session.py")
        drill = self._builders(AGENT_WORKER / "scripted_call.py")
        self.assertEqual(
            call - drill, set(),
            "the drill is missing a tool family the call gives every caller: "
            f"{sorted(call - drill)}. It will not be reported as unreached — "
            "COVERAGE can only compare against the surface it was handed — so "
            "the sweep will read as clean while never testing those tools. Add "
            "the builder to the tools list in scripted_call.py's main().",
        )


class TestTheWrittenInstructionsStillDescribeTheCode(unittest.TestCase):
    """CLAUDE.md is loaded into every agent's context, so a stale path there is
    worse than no path — it sends the next person (or model) confidently to a
    file that moved. Prose cannot self-heal, but it can be made to fail loudly
    when the tree moves underneath it.

    Only source paths under agent-worker/ and web-widget/ are checked: those are
    tracked, so this holds in CI and inside the image. The long-form design docs
    are gitignored and deliberately not referenced this way.
    """

    def _claude_mds(self):
        root = REPO
        # The skills too, and for the same reason: a skill is instructions a
        # model follows without checking. Splitting app.js and moving the panel
        # to its own page left three of them naming files that no longer
        # existed, and one still sent you to put a new settings control in
        # index.html — where the panel would never have found it. All three
        # were caught by reading, which is exactly what this class exists to
        # stop being the mechanism.
        return [p for p in (root / "CLAUDE.md",
                            root / "agent-worker" / "CLAUDE.md",
                            root / "web-widget" / "CLAUDE.md") if p.is_file()] + \
            sorted((root / ".claude" / "skills").glob("*/SKILL.md"))

    def test_every_source_path_they_name_exists(self):
        import re

        docs = self._claude_mds()
        if not docs:
            self.skipTest("no CLAUDE.md in this checkout (not copied into the image)")

        root = REPO
        # Every source filename in the tree, so a doc may name a module the way
        # a person would ("session.py") without spelling out its directory.
        present = {
            p.name
            for d in ("agent-worker", "web-widget")
            for p in (root / d).rglob("*")
            if p.is_file() and "__pycache__" not in p.parts
        }

        missing = []
        checked = 0
        for doc in docs:
            base = doc.parent
            for ref in re.findall(r"`([A-Za-z0-9_./-]+\.(?:py|js|html|css))`",
                                  doc.read_text(encoding="utf-8")):
                if ref.startswith("/"):
                    continue        # a served route (/call.js), not a path on disk
                # Resolve as a path relative to the doc or the repo root, else
                # as a bare filename anywhere in the source tree.
                if (base / ref).exists() or (root / ref).exists() \
                        or Path(ref).name in present:
                    checked += 1
                    continue
                # Named by the doc that contains it, since a bare SKILL.md
                # tells you nothing about which skill is wrong.
                label = (doc.parent.name if doc.name == "SKILL.md"
                         else f"{doc.parent.name}/{doc.name}")
                missing.append(f"{label} -> {ref}")

        self.assertGreater(checked, 10, "found almost no paths to check — the "
                                        "scan regex has probably stopped matching")
        self.assertEqual(
            missing, [],
            "instructions naming source files that do not exist. These are read "
            "and followed without being checked, so a stale path is worse than "
            f"no path: {missing}")


class TestEverySkillWouldActuallyLoad(unittest.TestCase):
    """A skill with broken frontmatter does not error — it is simply never
    offered, which looks identical to the model choosing not to use it. That is
    the worst failure mode available: silent, and indistinguishable from
    working. Adapts on its own; a skill added tomorrow is checked by this.
    """

    def _skills(self):
        d = REPO / ".claude" / "skills"
        return sorted(d.glob("*/SKILL.md")) if d.is_dir() else []

    def test_frontmatter_is_present_and_names_match_their_directories(self):
        import re

        skills = self._skills()
        if not skills:
            self.skipTest(".claude/skills not in this checkout (not copied into the image)")

        problems = []
        for skill in skills:
            text = skill.read_text(encoding="utf-8")
            if not text.startswith("---"):
                problems.append(f"{skill.parent.name}: no frontmatter block")
                continue
            name = re.search(r"^name:\s*(.+)$", text, re.M)
            desc = re.search(r"^description:\s*(.+)$", text, re.M)
            if not name or name.group(1).strip() != skill.parent.name:
                problems.append(
                    f"{skill.parent.name}: name field is "
                    f"{name.group(1).strip() if name else 'missing'}, which does not "
                    "match the directory, so the skill cannot be invoked by name")
            if not desc or len(desc.group(1).strip()) < 40:
                problems.append(
                    f"{skill.parent.name}: description missing or too short to "
                    "trigger on — it is the only part always in context")

        self.assertEqual(problems, [], f"skills that would not load correctly: {problems}")


class TestTheCommitGateIsStillWiredUp(unittest.TestCase):
    """A malformed .claude/settings.json does not raise — it silently disables
    every setting in that file, the pre-commit gate included. The failure looks
    exactly like a gate that decided everything was fine, which is the worst
    kind available."""

    def _settings(self):
        return REPO / ".claude" / "settings.json"

    def test_it_is_valid_json_and_still_guards_commits(self):
        path = self._settings()
        if not path.is_file():
            self.skipTest(".claude/ not in this checkout (not copied into the image)")

        data = json.loads(path.read_text(encoding="utf-8"))   # raises if malformed
        commands = [
            hook.get("command", "")
            for entry in data.get("hooks", {}).get("PreToolUse", [])
            for hook in entry.get("hooks", [])
        ]
        # Either name: run_tests.py runs the SAME suite as test_sidecar, in
        # parallel, and is what the hook actually invokes. This used to match
        # on "test_sidecar" alone, which meant it was really checking a phrase
        # in the DENIAL MESSAGE rather than that anything ran — and it went
        # red when that message was reworded (0.10.117).
        gate = [c for c in commands
                if "run_tests.py" in c or "test_sidecar" in c]
        self.assertTrue(
            gate, "no PreToolUse hook runs the suite any more — commits are "
                  "no longer gated on it")

        # It must filter on its own stdin: the `if` field alone does not
        # restrict, so without this the gate runs on every single Bash call.
        self.assertIn("git commit", gate[0],
                      "the hook does not check that the command is a commit")

    def test_the_gates_clocks_are_nested(self):
        # Inner to outer: the runner's own deadline (which kills the worker
        # trees), then GNU timeout, then Claude Code's hook timeout. Out of
        # that order, the outer clock fires first and the commit is blocked
        # with no verdict, or the workers outlive it (2026-12-13: the suite
        # took 221-352s against a 420s timeout).
        path = self._settings()
        if not path.is_file():
            self.skipTest(".claude/ not in this checkout (not copied into the image)")
        data = json.loads(path.read_text(encoding="utf-8"))
        hooks = [hook for entry in data.get("hooks", {}).get("PreToolUse", [])
                 for hook in entry.get("hooks", [])
                 if "run_tests.py" in hook.get("command", "")]
        self.assertEqual(1, len(hooks))
        cmd = hooks[0]["command"]
        deadline = int(re.search(r"RUN_TESTS_DEADLINE=(\d+)", cmd).group(1))
        inner = int(re.search(r"\$TO (\d+)\}", cmd).group(1))
        self.assertLess(deadline, inner)
        self.assertLess(inner, int(hooks[0]["timeout"]))
        self.assertIn(f"FINISH in {inner}s", cmd,
                      "the deny message names a different timeout")


class TestNoFileGrowsWithoutSomebodyDeciding(unittest.TestCase):
    """Nothing in this repo has ever objected to a file getting longer, and it
    shows: app.js reached 3,354 lines and this suite 5,791, one reasonable
    commit at a time. No single one of those commits was wrong. That is the
    whole problem — a file only becomes unreadable in increments small enough
    that nobody stops.

    So the rule is not "files must be short". It is "a file above the ceiling
    must be a decision somebody wrote down". Everything below the ceiling is
    unaffected and always will be.

    Two kinds of decision, deliberately kept apart, because treating them the
    same produced friction with nothing on the other end of it:

    EXEMPT is "this file is meant to be long, and that is the right answer".
    A declaration table is the clear case: settings.py grows by a few lines
    every time the station gains a setting.

    That used to mean exempt files were not measured at all, only justified —
    the argument being that making an ordinary act come and edit a number here
    would be ceremony no reader benefits from. Thirty days of it were measured
    on 2026-09-17 and the argument did not survive: call.js went 5,576 -> 8,598
    lines in a month, five whole ceilings of growth with nothing said, while
    test_album_tools.py more than doubled and four more files gained over 40%.
    The clear case it was written for did the opposite — settings.py SHRANK by
    half, because somebody split it.

    So exempt files carry a number too, and it is deliberately loose: the
    recorded size plus ALLOWANCE, or plus MIN_HEADROOM, whichever is larger. A
    file gaining a few lines a week never notices; the run that actually
    happened would have been stopped a third of the way through. Running out is
    not "you were wrong to be long" — it is the same decision coming round
    again, which is the only thing this file has ever asked for.

    SPLITTING is debt: too long, known, and going to be dealt with. Those are
    ratcheted harder — the recorded number is the size when the entry was
    written, and the file may shrink freely but never grow past it at all. An
    entry whose file has come back under the ceiling must be deleted, so the
    list cannot drift into describing a problem that no longer exists.

    The distinction matters in the other direction too. A ceiling that only
    ever means "apologise" pushes toward splitting files to satisfy the number
    rather than to help a reader, which is how you end up with a file per
    function. Being long has to stay a legitimate permanent answer.
    """

    CEILING = 600

    # How far an EXEMPT file may grow past the size recorded beside it before
    # the exemption has to be argued again. Calibrated against the drift that
    # produced the rule rather than picked: +40% catches call.js's +54% month,
    # and the 400-line floor keeps a small exempt file from tripping on what
    # is, for it, ordinary work.
    ALLOWANCE = 0.40
    MIN_HEADROOM = 400

    # Long on purpose. Not measured — only required to still exist and still
    # say why.
    EXEMPT = {
        "agent-worker/test_sidecar.py": (632,
            "the aggregator: one import line per test class, so the single "
            "command that CI, the hook, the skill and CLAUDE.md all name keeps "
            "working — and TestNoTestClassIsSilentlySkipped forces every class "
            "under tests/ to be named here. It grows by exactly one line per "
            "test class and holds no logic a split could separate. Crossed "
            "the ceiling on the 2026-09-14 upstream pass."),
        "agent-worker/brain/briefing.py": (636,
            "the prompt's own vocabulary: one _fmt_* function per fact the "
            "station publishes, each turning a payload field into the "
            "sentence a DJ would say about it. They are siblings, not a "
            "chain — nothing here calls anything else here except "
            "station_context, which is the list of them — so a split would "
            "be alphabetical rather than structural, and the seam it created "
            "would run through the one place a reader goes to ask 'what does "
            "the DJ actually get told?'. Crossed the ceiling at 0.99.43 when "
            "the upstream pass of 2026-09-07 added the length floor, the "
            "talk window and the era-window renderer."),
        "agent-worker/station_config.py": (681,
            "the station's config mirror, and every method on it is the same "
            "shape: read the one cached /settings payload, find one setting "
            "wherever the station happens to nest it, fall back to the "
            "station's own default when it is absent or unauthed. They share "
            "that cache and its TTL, so splitting them means two modules "
            "reading the same endpoint on their own clocks — which is the "
            "drift the mirror exists to prevent. Crossed the ceiling at "
            "0.99.43 when the upstream pass of 2026-09-07 added the length "
            "floor (#1582), the talk-window switch (#1562) and the inherited "
            "voice slot (#1566); each is ~25 lines of finding one key."),
        "agent-worker/call/tools/music.py": (745,
            "the request and queue tools, and the length is the STATION'S "
            "surface rather than this file's ambition: one wrapper per action "
            "the DJ can take, each carrying the station's own refusal words "
            "and the conduct note that stops the DJ narrating a queue entry "
            "as an on-air spin. Crossed the ceiling at 0.99.43 when the "
            "receipt reader (read_receipt) was pulled out of three "
            "hand-rolled copies into one shared function — the upstream pass "
            "of 2026-09-07 found all three reading a duplicate and an "
            "agent-answered match back to the caller as 'added to the queue'. "
            "The seam to split on is real (reads vs writes) but it is the "
            "SAME `actions` budget, `refusals` gate and `_fmt_track` on both "
            "sides, which is the coupling the 600-line rule exists to make "
            "visible rather than to forbid."),
        "web-widget/skins.css": (740,
            "nineteen skins, one self-contained token block each, and a test "
            "(TestASkinCannotReachPastItsTokens) that already forbids any "
            "block from reaching another's scope — the failure mode a size "
            "ceiling exists to catch cannot happen here. Splitting means "
            "nineteen stylesheet fetches on the public call page for zero "
            "isolation gained. Crossed the ceiling at 0.99.13+ when the "
            "operator's slapped-together verdict rebuilt the weak skins with "
            "real multi-layer drawings (2026-08-31)."),
        "agent-worker/scripted_call.py": (3034,
            "the conduct harness, and it cannot be split: it is DELIVERED by "
            "stdin — `docker exec -i <worker> python - < scripted_call.py` — "
            "so a second module would simply not be there when it ran, which "
            "is the whole reason it is one file. Most of its length is the "
            "scenario tables, and those are supposed to grow: every real call "
            "worth not repeating becomes a few lines of caller turns here."),
        "agent-worker/settings.py": (1487,
            "the layered store (FIELDS, load/save/_migrate) plus the resolver "
            "machinery that reads the tables (schema_payload, _choices_for, "
            "provider_base_urls, mcp_tools_payload). The approved tables-out "
            "seam (RULED 2026-08-28) was CUT 2026-08-29 (Batch 1): the panel/"
            "vocab presentation DATA (SCHEMA/GROUPS/SUPERGROUPS + the provider "
            "and vocab tables) moved to settings_schema.py, and the caller-tier "
            "security ladder — unrelated logic buried between FIELDS and the "
            "panel copy — to caller_tiers.py. Both are pure leaves, re-exported "
            "so settings_store.* is byte-identical; the crossing is one-way "
            "(machinery reads the tables, the tables call nothing). What is "
            "left is still over the ceiling because the store's field handling "
            "and its resolvers are genuinely one subject; stays exempt."),
        "agent-worker/settings_schema.py": (1728,
            "the operator panel's declarative presentation data (SUPERGROUPS/"
            "GROUPS/SCHEMA) plus the mirrored provider/vocab tables — a "
            "declaration table, not logic, peeled from settings.py at Batch 1 "
            "(the tables-out seam the operator ruled on 2026-08-28). Long "
            "because the station has a lot of settings, and reading it top to "
            "bottom is how you find one — the same reasoning settings.py itself "
            "carried. Pure data: the functions that read it stayed in "
            "settings.py, so nothing here is logic that could be split."),
        "agent-worker/tests/test_open_lines.py": (1565,
            "one feature, and the seam was measured before exempting it. Open "
            "Lines is six modules (state, premise, premises, schedule, air, "
            "followup) plus a director loop, and every class here shares the "
            "_OnDisk fixture that redirects the record off the developer's own "
            "deployment — split it and both halves need that fixture, the "
            "record builder and the fake LLM, which is a seam of three names "
            "in both directions. The panel-CSS class that did NOT belong was "
            "moved to test_widget.py, where its subject is. What is left is "
            "the feature's own behaviour, and the first test in the file is "
            "the one the feature was allowed to exist on."),
        "web-widget/panel.html": (2415,
            "a settings form with eighty-odd controls is this long. There is no "
            "build step here by choice, so there is no include mechanism to "
            "break it up with, and splitting the markup across pages would "
            "scatter one form the operator reads top to bottom."),
        "agent-worker/api/diagnostics.py": (1453,
            "one module per job, and /test/* is genuinely one job: eight probes "
            "that all answer 'can this box reach that thing', plus the prompt "
            "preview. The call-record and log readback handlers — a DIFFERENT "
            "job (reading back what happened, not probing whether it works) — "
            "were split to api/readback.py at Batch 2 (2026-08-29). Splitting "
            "the probes from each other would scatter one answer across eight "
            "files."),
        # Re-measured 2026-12-21 at 2971: the 2009 allowance (+40%) ran out on the 1.36-1.38 pass,
        # which added the queue-edit press and its checked remove, the fade-first skip, the
        # waveform read and the station-brain read — one method per endpoint, the same shape.
        "agent-worker/station.py": (2971,
            "the SUB/WAVE REST client — reads that assemble the prompt plus the "
            "admin-gated write wrappers behind the DJ's tools (one class per "
            "external service; the 'read-only' claim was corrected at Batch 1). "
            "One method per station endpoint plus the persona/show resolution "
            "that stitches several reads into one answer. It grows a method "
            "when the station gains an endpoint, the same declarative-surface "
            "reason settings.py is exempt; splitting it scatters one client "
            "across files that all hold the same httpx session and the same "
            "last-known-good caches."),
        "web-widget/panel.js": (6714,
            "measured again after the 0.10.85 split took the sound board out "
            "(4481 → 3715): the regions left are the settings form, the "
            "dashboard, the permission matrix and the test probes, and every "
            "one of them reads the same draft, resolved, secrets and options "
            "state — the fifteen-names verdict from 0.9.106 holds for what "
            "remains. The one real seam this file grew has been cut."),
        "web-widget/panel-sounds.js": (798,
            "one subject: the sound board — slot cards, the shelf, previews "
            "and uploads. Split from panel.js at 0.10.85 along the ratchet's "
            "recorded seam; it grows a row when the board gains a moment, "
            "and splitting a board across files would scatter one table."),
        "web-widget/call.js": (8598,
            "measured, and every candidate region is coupled BOTH ways. The "
            "corner controls need two names out and owe fifteen back; the call "
            "itself needs twenty-five. The best candidate, captions, is five "
            "crossings for 140 lines and would still leave this file over the "
            "ceiling. Every part of a call touches room, live, callBtn, capBox "
            "and muted, because that is what a call is."),
        "web-widget/index.html": (653,
            "the call page's whole document: the card's three faces and, since the "
            "wide screen, the full-screen frame those faces' live nodes move into. "
            "It cannot be split into a second file without a build step or a "
            "fetch before first paint, and TestWidgetServerContract reads call.js's "
            "ids against this one document, which is what holds the two in step."),
        "web-widget/style.css": (6059,
            "the call card and everything both pages share, since 0.99.2 "
            "cut the panel-only half out: the old '193 panel-only lines' "
            "claim had drifted seventeen-fold while every embed downloaded "
            "all of it. What remains is one surface's styling plus the "
            "shared base, and the regions left genuinely serve the card."),
        "web-widget/panel.css": (3221,
            "the operator-page half of the 0.99.2 cut — the settings run, "
            "the preview stage, the Players page and the panelpage "
            "newspaper redesign, loaded by panel.html alone. One page, one "
            "file; the leak check both ways is written in its header, and "
            "TestThePanelStylesStayOffTheCallPage holds it."),
        # The three test modules that crossed the ceiling in 0.9.111, and they
        # are here for one reason that applies to all of tests/: this ceiling
        # and agent-worker/CLAUDE.md's placement rule point in opposite
        # directions for a test file. That rule says a test goes in the module
        # whose SUBJECT it defends, and that a subject with no home is a new
        # subject rather than an excuse to use whichever file is shortest.
        # Obeying the ceiling instead means moving a test away from its
        # subject to satisfy a number, which is the failure mode the ceiling's
        # own docstring warns about — a file per function, arrived at from the
        # other end. Subject placement wins; these grow with coverage.
        #
        # What still holds them: they are one subject each, and the day one of
        # them stops being one subject is the day it gets split — which is
        # what happened to test_sidecar.py at 5,791 lines, and that split was
        # by subject, not by size.
        "agent-worker/tests/test_call_flow.py": (5356,
            "one subject: a call while it runs. Answering, holding for the "
            "broadcast, coming back from it, the silence ladder, ending."),
        "agent-worker/tests/test_http.py": (1431,
            "one subject: the HTTP edge — caller identity (who the server "
            "believes you are, for cooldown and the unspoofable auth lockout), "
            "mint ceilings, the listener sampler and feedback endpoints. Grows "
            "a case per identity/rate rule, the same subject-placement rule as "
            "the other module tests here."),
        "agent-worker/tests/test_call_record.py": (1675,
            "one subject: what is written down about a call, and what is "
            "deliberately not — now including the caller's own verdict."),
        "agent-worker/tests/test_brain.py": (1088,
            "one subject: prompt assembly and what the DJ is told — the "
            "briefing/conduct seam, the caller's context, the budget caps that "
            "stop one bad track swallowing the prompt, and now whether every "
            "mouth speaks as the same DJ. Crossed the ceiling at 0.10.146 when "
            "the back-to-air line and the voicemail greeting were brought back "
            "to the persona's own card; same subject-placement rule as the "
            "test modules around it."),
        "agent-worker/tests/test_widget.py": (6955,
            "one subject: the browser half, guarded from here. It is the "
            "substitute for the JS unit tests this repo has no toolchain to "
            "run, so it carries text checks the widget cannot make itself. "
            "Re-measured from 4965 on 2026-12-21: it grew with call.js, which "
            "gained the guide, the share links, the installed app's Back and "
            "the full-screen player, each with its class here. What can be "
            "driven in a browser goes to tools/widget_check.py instead."),
        "agent-worker/tests/test_settings.py": (1548,
            "one subject: the layered config — file over env over defaults, "
            "clearing meaning fall-through, and every provider/setting reaching "
            "the thing it configures. Grows a case per setting, the same "
            "subject-placement rule as the modules below."),
        "agent-worker/tests/test_voicemail.py": (1751,
            "one subject: the answering machine — greeting resolution, the "
            "beep as a cue, the bounded recording, delivery, and now the "
            "caller seeing their own words land. Same subject-placement rule "
            "as the test modules below."),
        "agent-worker/tests/test_tools_surface.py": (1032,
            "a census, not prose: the ROUTES and TOOLS manifests gain a "
            "pinned line (and its justifying comment) every time the surface "
            "gains a route or a tool, and pinning a new route should not "
            "have to come and edit this list — the same declaration-table "
            "reasoning as settings.py. The assertions are a page; the "
            "manifests are the length. Crossed the ceiling on 2026-08-17 "
            "when the soundbite routes and the cover proxy were pinned in "
            "one evening."),
        "agent-worker/tests/test_chat.py": (1568,
            "one subject: the text line — the door, the flood brakes, the "
            "typed register of the one brain, and now where a tool run's "
            "receipt card lands. Crossed the ceiling when 0.10.65 added the "
            "card-routing cases; same subject-placement rule as the modules "
            "around it."),
        "agent-worker/tests/test_secrets_and_auth.py": (1138,
            "one subject, and the file says it in a line: something not "
            "leaving, or somebody not getting in. It grows a case per place a "
            "stored secret could travel, and those places are found one at a "
            "time — crossed the ceiling on the 2026-09-17 review pass, which "
            "found the panel's voice lookup handing a previewed host the "
            "stored TTS key. Same subject-placement rule as the modules "
            "around it. RAISED to 1138 (2026-11-15) by the HTTP review: four "
            "classes on the 'somebody not getting in' half, each a claim the "
            "gates made and nothing checked — the break-glass key under a ban "
            "(promised in three places, false in all of them), the "
            "verified-key cache and the ways it must not outlive a password, "
            "the lockout table ageing out without making a guess cheaper, and "
            "the data writers that set no mode. They share one fixture "
            "(_AuthGates: a temp store, an empty lockout table, an empty "
            "cache), which is the seam a split would have to cut through."),
        "agent-worker/tests/test_voice.py": (790,
            "one subject: whether a speech backend can say the thing — "
            "discovery, sample rates, pace, and now the shipped adapter "
            "contracts. Crossed the ceiling when 0.9.122 added vendor "
            "adapters and their guards; same subject-placement rule as the "
            "three above."),
        "agent-worker/tests/test_station.py": (2443,
            "one subject: what the station says, and what the card and the "
            "DJ say about it. Crossed the ceiling when 0.10.91 pinned "
            "refusals naming their blocklist rule; same subject-placement "
            "rule as the modules around it. 2443 at 1.0.0: the lyrics pending "
            "re-ask, the targeted skip, the steer client and the leanings "
            "mirror each pinned what the station says — the same subject."),
        "agent-worker/tests/test_webhooks.py": (1295,
            "one subject: the station's pushes — registering for them, "
            "proving one arrived, and what a verified push may steer. "
            "Crossed the ceiling when 0.10.89 pinned the voice lifecycle's "
            "phased entries; same subject-placement rule as the modules "
            "around it."),
        "agent-worker/tests/test_conduct.py": (941,
            "one subject: what the prompt is allowed to promise. It gains a "
            "test whenever a tool or a conduct rule is added, because that is "
            "precisely when the prompt can start naming something the line "
            "does not carry — the failure that taught the DJ to MIME an "
            "action. Crossed the ceiling at 0.98.22 with the reads row and "
            "the finder mode; same subject-placement rule as the two modules "
            "below, and trimming the comments to sit under a number is the "
            "thing this class's own docstring warns against."),
        "agent-worker/tests/test_tools_logic.py": (2175,
            "one subject: what a tool does once reached — provider "
            "construction, adapters, and what the DJ may claim afterwards. "
            "Crossed the ceiling when 0.10.86 pinned the Google-STT "
            "service-account trap; same subject-placement rule as the "
            "modules around it."),
        "agent-worker/tests/test_house_rules.py": (2266,
            "one subject: how this repo is kept. It grows a rule per "
            "incident — the aggregator sweep alone (0.10.5) came from two "
            "test classes that had silently never run — and splitting the "
            "rules about structure across files would defeat the point of "
            "having one place that states them."),
        "agent-worker/tests/test_discovery.py": (1009,
            "one subject: the ways into the library that are not a name "
            "search. Crossed the ceiling at 0.98.17, when browsing learned to "
            "speak the station's own vocabulary — and the vocabulary tests "
            "belong beside the browse tests, because every one of these bugs "
            "was the tool and the station disagreeing about a word."),
        "agent-worker/tests/test_album_tools.py": (1545,
            "one subject: putting a RUN of tracks in and taking one back "
            "out — the album, the mix, and the clear-out that mirrors "
            "them. Crossed the ceiling at 0.98.16, when a mix became "
            "undoable by the label it was queued under; the tests for the "
            "undo belong beside the tests for the queueing, because the "
            "bug was that the two had nothing in common."),
        "agent-worker/tests/test_takeover.py": (635,
            "one subject: putting a show on air, the one caller action "
            "that outlives the call — and, since 0.98.16, what the tool "
            "says when it cannot tell which show was meant. The miss is "
            "the same subject as the match: both decide what a whole "
            "station hears for an hour."),
    }

    # path -> (lines when the entry was written, what it is waiting to become).
    # Shrinking is always fine and the number should be lowered when it happens.
    # Growing past the recorded size means: split it, or raise the number in the
    # same commit and say in the message what made that the right call.
    # Add an entry here when something is too long AND has a seam worth
    # cutting — the two splits that came out of 0.9.102 and 0.9.106 both
    # started as one.
    SPLITTING = {
        # 0.97.73 pushed it over with the mid-call track note (the frozen-
        # briefing fix — docs/the-call.md's last open disagreement). The seam
        # is real and has been in the file all along: the GUARD half (the air
        # state machine — verdicts, holds, the watch loop, and now the track
        # note) against the AGENT half (CallAgent, the reply path: the door
        # hint, the note injection, the wait-for-clear). They meet only at
        # the guard object CallAgent is handed. Deliberately NOT cut in the
        # change that grew it — a regression in either half would get two
        # candidate causes, the same deferral panel-viewers.js records.
        # RAISED to 684 (2026-08-18): nine lines of comment recording the
        # #1390 review — station 1.8 stamps the booth log at air time, the
        # HANDOFF_LAG pad is deliberately kept, and why. The seam has not
        # moved; the growth is the write-down of a decision, which is what
        # this file's comments are for. 707: the greeting-race fix (0.98.2)
        # primes the gate from the push file in the guard's constructor —
        # the primed state must exist before anyone else looks, so it cannot
        # live anywhere but the guard half. The split is still owed.
        # 718: the stuck hint (0.98.22) joined the door hint on the reply
        # path — eleven lines, all of them in CallAgent.on_user_turn_completed,
        # which is the AGENT half this seam already names. The growth lands
        # entirely on one side of the cut, so it makes the split easier rather
        # than harder. Still owed.
        # 634 at 0.98.51, when the off-list became DATA (OFF_LIST and
        # OFF_LIST_EXEMPT) so a guard could read the same list the prompt does
        # — the fix for a gate that had a tool and no sentence, which let a DJ
        # invent a station fault about a mix. The seam is visible now and it is
        # the one the file grew into: the DECLARATIONS at the top (OFF_LIST,
        # OFF_LIST_EXEMPT, SECTIONS) against the RULE BUILDERS below them, which
        # meet only by name. Not cut in the change that grew it: the off-list
        # bug is the thing under test this week and a regression in it should
        # have one candidate cause, not two. Same deferral call/air.py records.
        # 659: the soundtrack-is-knowledge block joined finding_rule (the
        # Casino calls, 2026-08-26 — three thumbs-down in one evening from a
        # DJ disowning its own knowledge). It lands entirely in the RULE
        # BUILDERS half of the recorded seam, so the split gets no harder.
        # 666: the earlier-call bullet joined the same table (the same
        # night's opening line — "did you cancel my queue?" answered from
        # per-call memory instead of the readable queue). Same half of the
        # seam again.
        # 668: the earlier-call bullet learns the booth log by name (the
        # day-log's reader, decision 3) — same rule-builders half.
        # 683 at 0.99.6 (top-down review, 2026-08-28): the "briefing is LIVE"
        # line now forks on avoid_on_air_overlap — a station that doesn't hold
        # for callers is told the briefing shows what played when the call
        # CONNECTED, not what is live now. Fifteen lines, all in the rule
        # builders half this seam already names; the split is no harder.
        # 712: the namesake rule (2026-08-31, the Ophelia exchange) — a title
        # hit by the wrong artist taught as a different song, in both finding
        # branches, with the real incident as the NO/YES. Rule-builders half.
        # 741: the brain review's Tier-1 rules (yes-is-the-submit, a
        # repetition complaint is not a cancel, receipt position, relative
        # asks read their anchor, the skip tiebreak) minus the soundtrack
        # dedupe; the speak-first paragraph also became its own SECTION so
        # the chat build can drop it instead of negating it.
        # 747: the person-name-is-a-roster-ask clause on the takeover
        # bullet (the Rosie exchange) and the re-measured budget note.
        # 756: "a few by one artist" became its own bullet (2026-09-17) —
        # the station's one-press artist run, the picks rule under it now
        # saying which asks still go through rows — and the station's own
        # playlists joined the bulk section, only ever on the caller's ask.
        # 782: the three triage bullets that name an ACTION moved here from
        # conduct.running_the_call (2026-09-17), where they rode no switch
        # and put a rule beside its own negation in one prompt. They belong
        # on this side of the repo's own line — prose written FROM a tool,
        # appearing and disappearing with it, exactly like takeover_bullet
        # they now sit beside — and conduct.py came back under the ceiling
        # by the same move. The seam recorded below is untouched: they are
        # rule builders, and they landed with the rule builders.
        # 798 at 1.0.0: the steer bullet (SUB/WAVE 1.31) and its off-list line
        # — a rule builder and a declaration, each on its own side of the seam.
        # 810 at the 2026-11-15 review: the EARLIER CALL row became
        # earlier_call_row() — twelve lines, a rule builder landing with the
        # rule builders. Inline in the finding table it rode the name-search
        # switch, while the tool it names (subwave_booth_log) is a READ built
        # on every line; a row that rides what builds its tool, minus the
        # single-lookup mode that folds the tool away, needs a function to
        # ask in, and _tools has no branch left to spend on it.
        "agent-worker/brain/tool_rules.py": (810, "the declarations at the top "
                                                  "split from the rule builders "
                                                  "below them"),
        # 729: the withheld watcher joins on_user_turn_completed (0.98.55) —
        # the same insertion point door and stuck already use, which is the
        # CallAgent half this split will carry away together. 755:
        # prime_buffer, same release — the advertised-buffer cold-start fill,
        # beside stream_buffer where its state lives.
        # 765: the arc hint (0.98.69+, the director's first slice — a call
        # that has ended must not restart) joins on_user_turn_completed, the
        # same insertion point door/stuck/withheld already use — all of it on
        # the CallAgent half this split will carry away together.
        # 798 (2026-09-17, review findings 2/3/4): OnAirGuard.disable() for
        # the on-air relay call, the primed gate re-published at the top of
        # watch() now the room is actually connected, and MAX_HOLD giving up
        # the hand-over promise along with the hold. All three are the GUARD
        # half — the state machine and what it publishes — so the recorded
        # seam has not moved and the CallAgent half is untouched.
        "agent-worker/call/air.py": (798, "the CallAgent half (the reply "
                                          "path) split from the guard half "
                                          "(the air state machine)"),
        # 618: the per-caller door verdicts (0.98.4) joined _for_this_caller —
        # they belong beside canAsk, which is the per-request half of a file
        # whose other half builds the shared payload. That seam (shared build
        # vs per-caller resolve) is the split when it comes. 628: the door
        # gained its live/tape mode and the quick kill's own state (0.98.5),
        # ten lines on the build side so the panel's wiring warning can tell
        # a closed door from a missing network.
        # 635: the stationQuiet verdict joined the payload beside the door it
        # mirrors (quiet-the-station, 0.98.13) — seven lines of key + comment.
        # 646: openLinesTrigger, on the PER-CALLER side of the seam with the
        # other three door verdicts it sits beside. It has to be computed
        # here rather than in the shared payload for the same reason they
        # are: the answer depends on the tier, and the shared payload is
        # cached across every caller. Eleven lines, eight of them the note
        # saying why the shelf itself is never published with it.
        # 658 at 0.99.6 (top-down review, 2026-08-28): on_air now requires a
        # REAL persona, not merely a reachable station — an unconfigured box
        # with a default persona reads as off-air, so the widget stops claiming
        # a DJ is on when none is. The decision is a named _reachability helper
        # so a unit test can pin it (test_station) rather than the whole
        # handler; on the shared-build side of the seam where the card is
        # assembled.
        # 683: the player's JUST PLAYED panel — a _just_played helper over
        # the /state history the UP NEXT read already fetches, and its two
        # call-site lines. A named helper so the on-air dedupe rule is
        # unit-testable (test_widget), same shape as _reachability above.
        # 686: the castButton card option (2026-09-01) — one payload row in
        # the same cardLike block, plus its two comment lines. The payload
        # grows a row when the card grows a switch; the seam is unchanged.
        # 688: the open line the phone face's stage reads (2026-09-03) — an
        # import and one payload row. The BUILDER went to api/openlines.py
        # (public_open_line), beside the record it reads and the handlers
        # that already read it, rather than becoming a fourth private helper
        # in here; this file only learned that the payload has the row.
        # 697: takeoverMine, on the PER-CALLER side of the seam with the four
        # door verdicts it sits beside, and for the same reason they are
        # there — the answer depends on the tier and the shared payload is
        # cached across every caller. Nine lines, six of them the note saying
        # why it is not with `canAsk`: that block only exists when the help
        # button is on, and the guide's takeover must not be offered or
        # withheld by an unrelated setting.
        # 730 on 2026-12-21: the on-air door asks the station's live mic first (a paired line
        # needs no mixer), and says which door a call would take and whether it waits for the
        # song — twelve lines in _on_air_door, the readiness check itself is in api/mic_air.py.
        # 732 the same day: the import and the one call that tells the guide's cache which show
        # is on air. It has to be here, where /now-playing is read; the rule is api/guide.py's.
        "agent-worker/api/live.py": (732, "the shared payload build split "
                                          "from the per-caller resolve. "
                                          "RAISED to 718 (2026-09-17) by the "
                                          "single-flight on the cache miss: "
                                          "twenty-one lines, and they CUT the "
                                          "named seam rather than blur it — "
                                          "the build is now _build_live, a "
                                          "function of its own with the lock "
                                          "held around it, so what is left in "
                                          "handle_live is the per-caller "
                                          "resolve this entry has always said "
                                          "it should be. The complexity moved "
                                          "with the body; see the ledger "
                                          "below."),
        # 0.97.77 pushed it over making the ringing concurrent (the mint-time
        # snapshot head start, the MCP warm-up, the join riding prepare). The
        # seam is the phase boundary the docstring has named all along:
        # everything BEFORE a session exists (prepare/_resolve, the station
        # server and its warm-up — the ringing) against everything after
        # (start, the behaviours, greet, shutdown — the live call). They meet
        # only at the attributes prepare leaves behind. Deliberately NOT cut
        # in the change that grew it: the pickup path was reworked in that
        # same change, and a slow or broken pickup must have one candidate
        # cause, not two.
        # 710: tape mode's prompt variant (0.98.5) — the on-air framing forks
        # on relay.tape, and the fork has to live where the live framing
        # lives. The seam above is untouched by it. 730: the station client
        # now closes in _on_shutdown's finally instead of racing it as its
        # own callback (0.98.8, the first tape soak's dead brackets) — the
        # ordering IS the shutdown work, so it cannot live elsewhere.
        # 794: quiet-the-station's four hooks (engage on each scope's moment,
        # the heartbeat, the sweep/tail marker pair) plus 0.98.14's shutdown
        # beat — each is pinned to a phase by the concurrent-shutdown
        # ordering, so none can move out.
        # 802: the Stuck object is built beside the Door (0.98.22) and
        # handed to CallAgent with it — eight lines, both of them on the
        # per-call-state side of this seam rather than across it. 807: the
        # finder mode swap, one call at the END of the tool build because it
        # reads the assembled list — the LIVE CALL side of the seam, and the
        # last line of the function it belongs to. 812: the show name, held
        # for the greeting's open-line check. Five lines, and all five are on
        # the RINGING side — resolved in prepare beside the persona and the
        # voice, handed to greet with it. It could not live in greeting.py:
        # the pickup has no station and no snapshot, and an open line belongs
        # to one DJ AND one show, so it has to make the same check the prompt
        # block does.
        # 813: the promise guard is handed the call's Asks (0.98.52), so an
        # obligation comes from the CALLER's request rather than the DJ's
        # vocabulary. One argument, on the same side of the seam.
        # 819: the withheld watcher is built beside door and stuck (0.98.55)
        # — per-call state, constructed where its siblings are, prepare side.
        # 825: prime_buffer wired off the snapshot read, same release — six
        # lines beside the read that pays for them.
        # 831: the call arc (goodbyes-are-done state, call/arc.py) built
        # beside the door in prepare and watched in start — per-call state,
        # constructed where its siblings are, exactly the door's own lines.
        # 836 (beta spike): the guards folded into one ConversationState
        # (call/state.py, NORTH STAR move 1) — five lines of holder build in
        # prepare, and air.py SHRANK by 26 in the same change.
        # 837: the door tier rides into CallActions for the day-log's
        # attribution — one argument, prepare side.
        # 841: the open-ask comeback rides the guard like the arc does -
        # four lines of attach beside their siblings, prepare side.
        # 896 at 0.99.1: the blind-call fallback (a decisively failed MCP
        # warm builds the chat's local read twins instead of a dead
        # toolset) and the optional thinking-sound player — both belong in
        # start() beside the session they configure; the recorded split is
        # still the right one and neither piece moves it.
        # 918 at 0.99.6 (top-down review, 2026-08-28): a _started flag guards
        # the hush sweep from firing before the session exists (a fast hang-up
        # during ringing used to raise on a half-built call), and the arc's
        # come-back task now has a shutdown callback that cancels it. Both are
        # on the LIVE half — start and shutdown ordering — where the seam
        # already puts them; twenty-two lines, none of it across the cut.
        # 919: one line — attach_caller_note wired beside the other
        # lifecycle attachments (the setup-note data channel).
        # 928: the landed guard's gated construction (closing_nudge) beside
        # the other guards — nine lines, in the wiring half.
        # 939 (2026-09-14): the live show is read once for its name AND its
        # id, so the pause-and-talk mirror (SUB/WAVE 1.15, #1645) can ask the
        # cached /settings read whether THIS show holds long segments.
        # 948 (2026-09-17, review findings 3/5): the relay call stands the
        # air guard down through disable() rather than the bare flag, and the
        # shutdown's hush beat is actually awaited. Both are comment, both in
        # the LIVE half, and neither moves the seam.
        # 951 at 0.99.56: the voice pick hands pick_speakable_voice the
        # adapter's library-id pattern (Gemini's Extended Voice Library, SUB/WAVE
        # #1761) — three lines in the ringing half, the seam untouched.
        # 953 at 1.0.0: the DJ's musical leanings ride the same cached /settings
        # read into build_system_prompt — two lines in the ringing half.
        # 954 post-1.0: the fallback brain's record hook is attached with the
        # other behaviours — one line in the live half, the hook itself in
        # lifecycle.py where the rest of them live.
        # 959 at 1.0.3 (upstream pass 2026-11-27): the DJ's other languages
        # (#1740) ride the cached /settings read into build_system_prompt, and
        # the station's rescue voice for the DJ (#2089) into the voice pick —
        # five lines in the ringing half, the seam untouched.
        # 961 at the 2026-11-28 review: the hush marker is dropped only after
        # engage() settles (the body lives in onair/hush.settle); two call
        # lines, one per owner of the marker. 886 on 2026-12-16: the turn-taking config moved
        # out to call/turns.py when the agents 1.9.4 bump added a turn-model pin to it.
        # 887 on 2026-12-21: one line appends the relay's own note about WHEN a call on the
        # station's mic airs (after the song); the words live in onair/micpath.py.
        "agent-worker/call/session.py": (887, "the ringing half (prepare, "
                                              "resolve, the station server) "
                                              "split from the live half "
                                              "(start, behaviours, shutdown)"),
        # 602 at 0.98.16: two lines over, from the fix that gave the text
        # line a `problems` list it actually writes to and a paragraph break
        # between a nudged retry and the line before it. The seam is the one
        # the file has carried since ChatShelf arrived — ONE CONVERSATION
        # (the tool loop, the nudge, the record it writes) against THE
        # COLLECTION (opening, resuming, idling out, sweeping) — and they
        # meet at get_or_open and nowhere else. Deliberately not cut in the
        # change that grew it: the tool loop is exactly what just changed,
        # and a regression there should not have two candidate causes. The
        # same deferral call/air.py records.
        # 622: the stuck hint (0.98.22). The typed line has no SDK hook to
        # hang a per-turn note on, so it goes in beside the caller's message
        # in ask() — the one-conversation half, which is the side of this
        # seam that was already going to carry it. 625: the finder mode swap,
        # three lines beside the tool build it belongs to, same half.
        # 635: the text line grows an Asks of its own (0.98.52) — the phone has
        # had one since 0.10.149 and chat's guard had only wording to go on.
        # 652: the withheld watcher (0.98.55), wired beside the stuck hint for
        # the same reason and on the same side of the seam. 660: the
        # claims-again grading after the nudge, same release, beside the
        # nudge it grades.
        # 661: the door tier rides into chat's CallActions for the day-log's
        # attribution — the same one-argument change the phone got.
        # 705: vet-before-show (2026-08-28) - the held round, the one
        # rewrite, and the honest release, all in the ChatSession half
        # the recorded seam already names.
        # 762 at 0.99.6 (top-down review, 2026-08-28): chat now writes the
        # shared postmortem notes on a SimpleNamespace view (repeat/correct,
        # door, ask, lookup — the same record a call leaves), the vet-before-
        # show path suppresses a held round WITHOUT dropping its tool calls,
        # the sweep skips a locked conversation before the idle check, and the
        # opener/nudge tell the shared state what the DJ said. All in the
        # ChatSession half; thirty-three lines, none across the seam.
        # 773: the owes_action flag (set at the promise-grading point,
        # cleared when a tool runs) so the idle nudge never types
        # scenery over an unmet promise.
        # 785 (2026-09-17, review finding 12): ChatShelf.close — the shelf's
        # one way out, so the caller's `bye` and the message ceiling stop
        # popping a chat and leaking the LLM client it owns. Twelve lines,
        # all of them in the COLLECTION half the seam already names.
        # 809 at the 2026-11-15 review: the text line's run_skill is built
        # from the segment list its own prompt printed — a `gates` dict the
        # prompt build fills, and the three lines that say why. The work is
        # in brain/assemble.py (_report_gates); this is the one-conversation
        # half handing it across, none of it over the seam.
        # 824 at the 2026-11-28 review: unreadable tool arguments run nothing
        # (_run_tool), and ChatShelf.resumable keeps a chat at the tier it
        # was opened at — both on the side of the seam they belong to.
        # 835 at the 2026-12-16 review: a tool the reply timeout cuts off
        # writes its own line (_run_tool's CancelledError arm) — the only
        # place that knows which tool was in flight — and a closing chat's
        # task is held (background.spawn) instead of left to the collector.
        # 836 on 2026-12-21: one line per message tells the "ahead of mine" note whether the move
        # tool (SUB/WAVE 1.36's Play next, call/tools/reorder.py) is on, as cfg is re-read.
        "agent-worker/chat/session.py": (836, "the one-conversation half "
                                              "(ChatSession: the tool loop, "
                                              "the nudge, the record) split "
                                              "from the collection half "
                                              "(ChatShelf: open, resume, "
                                              "idle out, sweep). 726 at "
                                              "0.99.4: NORTH STAR move 3 gave "
                                              "chat the shared ConversationState "
                                              "— the wiring shrank the "
                                              "consultation but the holder + "
                                              "its comment grew the file; the "
                                              "806 (2026-09-17): Chat.dj, "
                                              "the persona PIN, moved here "
                                              "from inside ask() because the "
                                              "greeting and the nudge were "
                                              "resolving their own and the rule "
                                              "held on the reply path alone. "
                                              "It is one-conversation state, so "
                                              "it lands squarely on this side of "
                                              "the seam; the split is still owed. "
                                              "recorded split is unaffected"),
        # Over the ceiling at 631 at 0.99.6 (top-down review, 2026-08-28),
        # from 597. The three fixes all land on the REGISTRATION side: the
        # station is re-registered when the receiver URL drifts (a container
        # that moved LAN address kept pushing to the old one), a single
        # asyncio.Lock serialises the two register call sites so a warm-ping
        # race can't double-register, and the mis-keyed re-key is cooldown-
        # gated so a station that never accepts the key isn't hammered. The
        # seam the file has carried all along is the REGISTRATION state machine
        # (_registration_due, _mis_keyed, _stand_down, register_station_webhook)
        # against the WARM-PING / TEST loop (keep_station_warm, fire_test_hook,
        # handle_hooks_test); they meet only at the shared _hook_state and the
        # admin-client helpers. Deliberately NOT cut in the change that grew
        # it — the registration path is exactly what these fixes touched, and a
        # regression in it should have one candidate cause, not two. The same
        # deferral call/air.py records.
        "agent-worker/api/hooks.py": (631, "the registration state machine "
                                           "split from the warm-ping / test "
                                           "loop"),
        # Back over the ceiling at 630 with the tape-mode class (0.98.5); its
        # earlier entry (676) was rightly deleted when a split took it under.
        # The seam is the same one it has always had: the chunk-store half
        # against the relay-behaviour half. 647: the door's which-kind-of-shut
        # pin (0.98.6) — it belongs in the door class it extends. 741: the
        # heard-mode class and the caller-less tape pin (0.98.9) — same relay,
        # same fakes, and the split above is still the one worth making.
        # 1025: the hush classes (quiet-the-station, 0.98.13) + 0.98.14's
        # shutdown-beat and ceiling-ratio pins — they live on the same
        # _ChunkStore base as everything else here, and the split worth
        # making is now three-way: chunks / relay / hush.
        # 612 at 0.98.68: the never-aired hedge pin joined
        # TestWhatsNewInTheLibrary (the #1456 mirror — a "fresh find" claim
        # must not outrun the data behind it). The seam has been in the file
        # all along: TestALateMatchStillReachesTheCaller defends late_match.py,
        # its own module with its own fixtures, while everything else here is
        # searches and requests — the two share nothing but the imports line.
        # Not cut in the change that grew it, per the standing rule: the hedge
        # is the thing under test this week and a regression in it should have
        # one candidate cause.
        # 857 (2026-09-17): four classes for the request receipt's own
        # verdicts — the 'answered' resolution nothing consumed, the
        # duplicate that was counted as an action, and the per-call ledger
        # read as if it were the live queue. They land on the
        # search-and-request side of the seam above, so the split is no
        # harder than it was; the late-match class has not moved.
        # 838 at 0.99.56: the late-match class went to tests/test_late_match.py
        # (the seam this row named), and the request receipt's `outcome` gained
        # its two classes. The next seam is the one the module docstring draws:
        # searches on one side, requests and what the caller is told on the other.
        "agent-worker/tests/test_music_tools.py": (838, "the search classes "
                                                        "split from the request "
                                                        "classes"),
        # 1122 (2026-09-17, review findings 7/8): two hush classes — a flip
        # the station never confirmed is finished rather than believed, and a
        # call that rings in mid-restore is not left with the station talking
        # over it. Both on the hush side of the three-way split this entry
        # already describes, which the next pass through here should make.
        # 1159 (SUB/WAVE 1.36's voice drop): the air_base_url test moved in
        # from test_voicemail.py when the studio stopped reading it — the
        # relay is that function's only consumer now, so the test follows
        # its subject. Relay side of the seam; the split is no harder.
        "agent-worker/tests/test_onair.py": (1159, "the chunk-store half "
                                                   "split from the relay "
                                                   "half"),
        # 0.10.121 pushed it over with the ducking timeline. The seam was
        # already named in web-widget/CLAUDE.md and is genuinely two viewers:
        # the LOG viewer (renderLog, the level filter, the tail) against the
        # CALL viewer (renderCall, callTime, the action vocabulary, the row
        # list). They share only afetch and showResult, both from Panel.
        # Deliberately NOT cut here: the ducking is being diagnosed on a live
        # deployment, and moving this file in the same change would give any
        # regression two candidate causes.
        #
        # RAISED to 781 for the operator's marks and the copy buttons (callText,
        # copyText, flashCopy, the row's action cell). Same reasoning as the
        # first deferral, which is the honest one rather than a convenient one:
        # this landed in a change that also moved the call card, the dashboard
        # strip and the notifications box, and cutting the file in the same
        # commit would hand any regression in it two candidate causes. The seam
        # has not moved — everything added here is on the CALL side of it — but
        # the debt is now 181 lines over the ceiling and the next thing this
        # file gains should be the split.
        # 801: the free-text find over both sides of a conversation (0.98.51) —
        # the operator's own ask, and it lands in the call viewer's filter
        # pipeline, which is the half of this file the seam already names.
        # 807: the DJ cell's name span (2026-08-24 settings review) — the
        # tier chip was being ellipsis-clipped to a border sliver on chat
        # and voicemail rows, and the fix is a wrapper the summary builder
        # has to create. Six lines, same call-viewer half of the seam.
        # 617 the day the settings page grew a station transport. The engine
        # that plays the broadcast — playFirstWorking, its CORS retry and its
        # mixed-content warning — had to leave call.js the moment a SECOND
        # surface played the stream: the alternative was a copy, and a copy of
        # that function would only ever have carried the older bugs of the
        # three incidents it took to get right. The handoff that carries the
        # music between the two pages came with it, for the same reason: both
        # surfaces write it and both read it.
        #
        # The seam is real, measured, and has been in the file since long
        # before this: the caller-facing COPY TABLES (ASK_GROUPS, ASKS, NEVER
        # — ~128 lines of string literals describing what a caller may ask
        # for) against the RUNTIME FOUNDATION around them (params, theme and
        # skin resolution, the sound engine, the call key, and now the stream).
        # The crossing is zero in both directions: the tables call nothing and
        # nothing in the file reads them — they exist only to be exported, and
        # each page renders them itself.
        #
        # Deliberately NOT cut in the change that grew it. Splitting means a
        # third shared script on BOTH pages, which moves the load-order
        # contract in TestWidgetServerContract and the file table in
        # web-widget/CLAUDE.md; doing that in the same commit as a new player
        # would give any regression in either two candidate causes. Same
        # deferral the two entries below record.
        # 650: the AudioContext grew its route-change lifecycle (a statechange
        # auto-resume and resetCtx) for the Bluetooth hands-free flip that
        # silenced a car call — context management belongs beside ctx(), not
        # in a fourth file. 713: two novelty sound packs (Arcade, Starship)
        # and tone()'s type/glide options — the synthesized packs live in the
        # engine both pages share, which is the whole design.
        # 756 (2026-09-17): safeStorage — one probe apiece of localStorage
        # and sessionStorage, published as `store`/`tabStore`. It belongs
        # here and nowhere else: reading `window.localStorage` THROWS in a
        # cross-site embed with third-party storage blocked, and the throw
        # was killing the Callin global before either page's script could
        # run. It is runtime foundation, not copy, so the seam named below
        # has not moved.
        # 758 at 0.99.54: one ASKS example for allow_listener_countries —
        # TestTheAskMenuOffersEveryPermission requires one for every tiered
        # permission, and it lands in the copy table the split moves out.
        # 762 at 1.0.0: two steer rows in ASKS (set one, lift one), copy table only.
        # 780 at the 2026-12-16 review, runtime foundation only: the player
        # tunes back in when a live stream ENDS (a station restart fired no
        # `error`, so the card showed "playing" over silence), and a storage
        # write that fails after the probe passed is dropped, not thrown.
        # 782 on 2026-12-21: one ASKS row, "Can mine go on next?", for the move the cancel
        # switch now also grants (SUB/WAVE 1.36's Play next) — copy table only.
        "web-widget/shared.js": (782, "the caller-facing copy tables "
                                      "(ASK_GROUPS, ASKS, NEVER) split from "
                                      "the runtime foundation; the crossing "
                                      "is zero in both directions"),
        # RAISED to 831 (2026-11-15): the log viewer paints the ring's epoch
        # in the READER's zone, with the day as a heading once the buffer spans
        # two — twenty-four lines, nine of them the note saying why the
        # server's own `t` is no longer what is shown. It reaches the call
        # viewer's callTime to do it, on purpose: two viewers telling the time
        # in two zones was the defect, so one formatter is the fix, and the
        # crossing is named below so the split takes it out with the seam.
        "web-widget/panel-viewers.js": (831, "the log viewer split from the "
                                             "call viewer; they share only "
                                             "Panel.afetch, showResult and "
                                             "the one clock, callTime"),
        # 0.10.113 pushed it over while rebuilding the duck: the pads were
        # collapsed into one constant and a measured voice.end was made to
        # beat our own estimate, both of which needed the reasoning written
        # down beside them (this file is where a timing decision gets
        # re-litigated at 2am, and an uncommented constant is how the last
        # round of them accumulated).
        #
        # The seam is real and one-way: the VERDICT logic — speaking_secs,
        # DUCK_PAD_SECS, _push_verdict, _log_says_busy, _assess, _settle — is
        # a pure question ("given this evidence, is the air busy") that reads
        # no live state except the clock and a handful of deadlines, and it is
        # what every test in test_call_flow and test_webhooks actually
        # exercises. What is left is the live guard: the watch loop, the
        # publish, wait_until_clear, the come-back line, CallAgent.
        #
        # Deliberately NOT cut in the same change as the timing fix. The
        # operator is on a broken deployment; moving this logic and altering
        # it at once means a regression has two candidate causes.

        # api/hooks.py was here from 0.10.69 until 0.10.89, when the voice
        # lifecycle grew the receiver past the ratchet and the recorded seam
        # was cut for real: the receiver (push verification, the air file,
        # the shared identity/secret/state) moved to api/hook_receiver.py
        # (240 lines) and registration kept hooks.py (460), importing the
        # shared names one-way. Both sides came back under the ceiling.
        # panel.js was here from 0.10.79 (the sound-board seam) until
        # 0.10.85, when the recorded cut happened for real: the previewers,
        # slot cards, board and uploads moved to panel-sounds.js (787
        # lines, three names owed back as Panel.sounds, five taken from the
        # Panel global) and panel.js dropped 4481 → 3715. Both files are in
        # EXEMPT above with the post-split measurements.
        # lifecycle.py was here from 0.9.125 until 0.10.9, when the recorded
        # seam was cut for real: the back-to-air mention and the transcript
        # reader moved to call/handoff.py and lifecycle came back under the
        # ceiling.
    }

    # Where shipped code lives. tools/ is developer scaffolding and docs are
    # prose, so neither is held to a source-file ceiling.
    ROOTS = ("agent-worker", "web-widget")
    SUFFIXES = (".py", ".js", ".css", ".html")

    @classmethod
    def setUpClass(cls):
        root = REPO
        cls.root = root
        cls.sizes = {}
        for name in cls.ROOTS:
            for path in sorted((root / name).rglob("*")):
                if not path.is_file() or path.suffix not in cls.SUFFIXES:
                    continue
                if "__pycache__" in path.parts or ".venv" in path.parts:
                    continue
                rel = str(path.relative_to(root)).replace("\\", "/")
                cls.sizes[rel] = len(
                    path.read_text(encoding="utf-8", errors="replace").splitlines())

    def test_the_scan_found_the_source_tree(self):
        # A scan that quietly matched nothing would make every check below pass
        # forever, which is the failure mode this suite keeps guarding against.
        self.assertGreater(len(self.sizes), 40,
                           "the file scan has stopped finding the source tree")

    def test_nothing_is_over_the_ceiling_without_a_decision(self):
        decided = set(self.EXEMPT) | set(self.SPLITTING)
        over = sorted(
            f"{path} ({n} lines)"
            for path, n in self.sizes.items()
            if n > self.CEILING and path not in decided
        )
        self.assertEqual(
            over, [],
            f"these are over the {self.CEILING}-line ceiling and nobody decided "
            "that was right. Split them; or add them to SPLITTING if that is "
            "coming, or to EXEMPT if being this long is the correct answer: "
            f"{over}")

    def test_nothing_is_being_split_and_exempt_at_once(self):
        # The two lists mean opposite things — "this is debt" and "this is
        # right". A file in both says nobody decided which.
        both = sorted(set(self.EXEMPT) & set(self.SPLITTING))
        self.assertEqual(both, [], f"listed as both debt and deliberate: {both}")

    def test_no_exempt_file_has_outgrown_its_allowance(self):
        # Being long is still a legitimate permanent answer. Being MUCH longer
        # than when somebody last thought about it is a different answer, and
        # nobody has given it. See the class docstring for the month that was
        # measured before this existed.
        over = []
        for path, (was, _why) in self.EXEMPT.items():
            if path not in self.sizes:
                continue
            budget = max(int(was * (1 + self.ALLOWANCE)), was + self.MIN_HEADROOM)
            if self.sizes[path] > budget:
                over.append(f"{path}: {self.sizes[path]} lines, recorded at "
                            f"{was}, allowed {budget}")
        self.assertEqual(
            sorted(over), [],
            "these are exempt from the ceiling, not from being thought about. "
            "Split them; or raise the recorded number in the same commit and "
            "extend the reason with what the new lines are for — that write-up "
            f"is the whole point of the entry: {sorted(over)}")

    def test_every_exempt_number_is_a_real_measurement(self):
        # A number below the ceiling would mean the entry was never needed,
        # and one a whole allowance above today's size means somebody parked
        # headroom rather than recording a size. Either makes the ratchet
        # above a no-op.
        #
        # A file that has merely SHRUNK is fine and deliberately costs
        # nothing: making a good change come and edit a number here is the
        # ceremony this class exists to avoid. Its budget stays generous until
        # somebody next has a reason to touch the entry.
        wrong = sorted(
            f"{path}: recorded {was}, file is {self.sizes[path]}"
            for path, (was, _why) in self.EXEMPT.items()
            if path in self.sizes
            and (was <= self.CEILING
                 or was > self.sizes[path] * (1 + self.ALLOWANCE))
        )
        self.assertEqual(
            wrong, [],
            "an exempt entry's number is the file's size when somebody last "
            f"decided it was right to be this long: {wrong}")

    def test_no_file_being_split_has_grown(self):
        grown = sorted(
            f"{path} was {was}, is now {self.sizes[path]}"
            for path, (was, _) in self.SPLITTING.items()
            if path in self.sizes and self.sizes[path] > was
        )
        self.assertEqual(
            grown, [],
            "these are on the list because they are too long and being dealt "
            "with, so the recorded size is a ceiling of its own. Shrink them, "
            "or raise the number in the same commit and say why that was the "
            f"right call: {grown}")

    def test_no_entry_outlives_the_thing_it_describes(self):
        # Three ways an entry goes stale: the file is gone, or it has come back
        # under the ceiling, or (for EXEMPT) it was never over it. Any of them
        # and the list has started describing a repo that isn't this one.
        stale = sorted(
            path for path in (set(self.EXEMPT) | set(self.SPLITTING))
            if path not in self.sizes or self.sizes[path] <= self.CEILING
        )
        self.assertEqual(
            stale, [],
            "these entries no longer describe anything — the file is gone or is "
            f"back under the ceiling. Delete them: {stale}")

    def test_every_entry_says_why(self):
        # An entry with no reason is indistinguishable from one added to make
        # the suite go green, which is precisely what this must not become.
        reasons = {p: why for p, (_, why) in self.EXEMPT.items()}
        reasons.update({p: why for p, (_, why) in self.SPLITTING.items()})
        thin = sorted(path for path, why in reasons.items()
                      if len(why.strip()) < 40)
        self.assertEqual(
            thin, [],
            f"entries must say why the size is what it is, not merely that it "
            f"is: {thin}")


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestTheLogKeepsTheLinesThatMatter(unittest.TestCase):
    """Third-party chatter drowns the real events. The widget polls /live every
    20 seconds forever, and the panel's log viewer reads the same ring buffer,
    so unfiltered noise makes it useless."""

    def setUp(self):
        import log_setup

        log_setup.setup("tests", console=False)     # idempotent
        log_setup.RECENT.clear()

    def test_the_widgets_polling_is_dropped(self):
        import logging as _logging

        import log_setup

        access = _logging.getLogger("aiohttp.access")
        access.info('GET /live HTTP/1.1 200')
        access.info('GET /health HTTP/1.1 200')
        self.assertEqual(log_setup.recent_lines(), [])

    def test_real_requests_are_kept(self):
        import logging as _logging

        import log_setup

        _logging.getLogger("aiohttp.access").info('POST /token HTTP/1.1 200')
        self.assertTrue(any("/token" in line for line in log_setup.recent_lines()))

    def test_the_access_line_carries_no_user_agent_or_referer(self):
        # aiohttp's default spends 120 characters on the referer and the
        # browser's full user-agent, and repeats a timestamp the formatter has
        # already written — in the panel's viewer every request wrapped onto
        # three lines and buried the events worth reading (2026-08-12).
        import token_server

        fmt = token_server.ACCESS_LOG_FORMAT
        for noise in ("User-Agent", "Referer", "%t"):
            self.assertNotIn(noise, fmt)
        for kept in ("%a", "%r", "%s", "%b"):
            self.assertIn(kept, fmt)

    def test_an_unchanged_voice_mirror_stops_saying_so(self):
        # "mirroring 18 persona voices from station settings" is an event the
        # first time and noise every time after — it appeared twice in the
        # same second in the operator's log viewer.
        import logging as _logging

        import log_setup
        import station_config

        station_config._LAST_MIRRORED = {}
        voices = {"p1": "v1", "p2": "v2"}
        station_config._note_mirrored(voices)
        station_config._note_mirrored(dict(voices))
        station_config._note_mirrored(dict(voices))
        said = [l for l in log_setup.recent_lines() if "mirroring" in l]
        self.assertEqual(len(said), 1, f"repeated an unchanged mirror: {said}")
        # A real change still speaks up.
        station_config._note_mirrored({"p1": "v1", "p2": "v9", "p3": "v3"})
        said = [l for l in log_setup.recent_lines() if "mirroring" in l]
        self.assertEqual(len(said), 2)
        self.assertIn("changed from 2", said[-1])
        _logging.getLogger("callin.test").debug("")

    def test_the_panel_can_read_recent_lines_without_docker(self):
        import logging as _logging

        import log_setup

        for i in range(5):
            _logging.getLogger("callin.test").info("event %d", i)
        lines = log_setup.recent_lines(3)
        self.assertEqual(len(lines), 3)
        self.assertIn("event 4", lines[-1])

    def test_setting_up_twice_does_not_double_every_line(self):
        # The token server's test endpoints import main.py, whose module-level
        # setup("worker") would otherwise add a second handler.
        import logging as _logging

        import log_setup

        before = len(_logging.getLogger().handlers)
        log_setup.setup("tests-again", console=True)
        self.assertEqual(len(_logging.getLogger().handlers), before)


class TestEveryTestClassIsAggregated(unittest.TestCase):
    """test_sidecar.py is the one entry CI and the commit hook run — a class
    that exists in tests/ but is not imported there NEVER RUNS, silently.
    TestTheKillSwitchOutranksEveryDoor shipped that way in 0.9.153 and sat
    green-by-absence for four releases; its first real run then failed on
    its own assertions. The aggregator is a hand-written list, so this is
    the test that reads both sides."""

    def test_no_test_class_is_silently_skipped(self):
        import ast
        from pathlib import Path

        tests_dir = Path(__file__).parent
        defined = set()
        for path in sorted(tests_dir.glob("test_*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in tree.body:
                if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                    defined.add(node.name)
        aggregator = (tests_dir.parent / "test_sidecar.py").read_text(
            encoding="utf-8")
        missing = sorted(name for name in defined if name not in aggregator)
        self.assertEqual(
            [], missing,
            "defined under tests/ but never imported by test_sidecar.py — "
            "these classes DO NOT RUN in CI or the commit hook: "
            f"{missing}")


class TestTheInstallerTellsTheTruth(unittest.TestCase):
    """install.sh is the one-command fresh install (curl | bash). A script
    that fetches files by name drifts the moment a file is renamed — the
    compose rename this same week would have broken it silently — so every
    name it fetches must exist in the repo, and its refuse-to-overwrite
    guard must stay: it is an installer, not an updater."""

    def setUp(self):
        from tests.support import REPO
        self.repo = REPO
        self.script = (REPO / "install.sh").read_text(encoding="utf-8")

    def test_every_fetched_file_exists(self):
        import re

        fetched = re.findall(r'"\$RAW/([^"]+)"', self.script)
        self.assertGreaterEqual(len(fetched), 4, "the fetch list shrank")
        for name in fetched:
            with self.subTest(name=name):
                self.assertTrue((self.repo / name).is_file(),
                                f"install.sh fetches {name}, which is not in "
                                "the repo")

    def test_it_refuses_to_overwrite_a_deployment(self):
        self.assertIn("refusing to overwrite", self.script)
        self.assertIn('[ -e "$DIR/.env" ]', self.script)

    def test_the_secret_lands_in_both_files(self):
        # One generated secret, two files that must agree — the exact dance
        # the installer exists to do for people.
        self.assertIn("REPLACE_WITH_A_FRESH_SECRET", self.script)
        self.assertIn("LIVEKIT_API_SECRET=", self.script)


class TestTheHarnessCanBeInjectedIntoAnOlderImage(unittest.TestCase):
    """`scripted_call.py` is piped into whatever image is deployed, and the
    modules it overrides go in by hand — so the injection list IS the contract.

    Both rules below were bought on 2026-08-15 and each cost a full run against
    the operator's box, which is roughly eight minutes and a slice of their LLM
    bill. Neither is checkable by running the harness (it needs a live station
    and a provider key, which the suite must never touch), so both are read off
    the source.
    """

    HARNESS = AGENT_WORKER / "scripted_call.py"

    def _injection_pairs(self):
        """The (NEW_VAR, module.path) pairs, in the order they are installed."""
        import re

        src = self.HARNESS.read_text(encoding="utf-8")
        start = src.index("for _var, _path in (")
        body = src[start:src.index("):", start)]
        return re.findall(r'\("(NEW_[A-Z_]+)",\s*"([\w.]+)"\)', body)

    def test_the_scan_found_the_injection_list(self):
        # Guard the guard: an empty list would make the order test vacuous.
        pairs = self._injection_pairs()
        self.assertGreaterEqual(len(pairs), 2, "no injection pairs parsed — "
                                "the loop has been rewritten and these tests "
                                "are reading the wrong thing")

    def test_a_module_is_installed_before_anything_that_imports_it(self):
        """Leaves first, or a dependent binds to the image's old copy.

        `call.promise_guard` imports `promises` and `spoken_rules`. Installed
        in the wrong order it took the DEPLOYED `promises`, whose `unbacked`
        had never heard of the "refused" kind, and the run died three scenarios
        in with `KeyError: 'refused'` — after spending the model calls.
        """
        order = [path for _var, path in self._injection_pairs()]
        index = {p: i for i, p in enumerate(order)}
        # (a module, the modules it imports). Only first-party pairs that are
        # actually in the list are checked, so adding an injection does not
        # oblige anyone to edit this.
        for dependent, needs in (
            ("call.promise_guard", ("promises", "spoken_rules")),
            ("brain.conduct", ("brain.tool_rules",)),
            ("brain.conduct_chat", ("brain.tool_rules",)),
            ("promises", ("spoken_rules",)),
        ):
            if dependent not in index:
                continue
            for leaf in needs:
                if leaf in index:
                    self.assertLess(
                        index[leaf], index[dependent],
                        f"{leaf} is injected after {dependent}, which imports "
                        f"it — {dependent} will bind to the image's copy and "
                        "the run fails partway through, having already spent "
                        "the model calls",
                    )

    def test_every_injectable_module_actually_exists(self):
        for _var, path in self._injection_pairs():
            candidate = AGENT_WORKER / (path.replace(".", "/") + ".py")
            self.assertTrue(candidate.is_file(),
                            f"{path} is in the injection list but there is no "
                            f"{candidate.name} to inject")

    def test_every_scenario_set_the_docstring_offers_can_be_selected(self):
        """A set defined and never wired up falls back to the default silently.

        `SCENARIO_SET=banter` would have run the ordinary scenarios and
        reported reply lengths for the wrong thing — the shape of failure that
        looks like a result.
        """
        import re

        src = self.HARNESS.read_text(encoding="utf-8")
        offered = set(re.findall(r"SCENARIO_SET=(\w+)", src))
        # `[,}]` and not just a comma: the last entry of the table carries the
        # closing brace instead, and matching only commas silently exempted it.
        selectable = set(re.findall(r'"(\w+)":\s*[A-Z_]+\s*[,}]', src))
        # `extra` is the fallback the dict resolves to, not a key in it.
        missing = offered - selectable - {"extra"}
        self.assertEqual(
            set(), missing,
            f"named in the docstring but not in the sets table: {sorted(missing)} "
            "— SCENARIO_SET would fall back to the default set and the run "
            "would report numbers for scenarios nobody asked for")

    def test_a_scenario_whose_fault_never_fires_is_not_scored(self):
        """The 0.10.150 lesson, pinned so it cannot quietly regress.

        A scenario that arms a refusal the DJ never walks into graded the happy
        path, and a happy path scores the same in both arms of an ablation.
        """
        src = self.HARNESS.read_text(encoding="utf-8")
        self.assertIn("FAULTS_FIRED", src)
        self.assertIn("the fault this scenario", src)


class TestEveryScenarioIsWellFormedBeforeItCostsAnything(unittest.TestCase):
    """A malformed scenario is only discovered by spending an arm.

    `scripted_call.py` is piped into the deployed worker and billed per round,
    so a typo in an expectation key does not fail loudly — it silently grades
    nothing and reports a PASS, which is the most expensive kind of wrong this
    repo has. `must_not_say` typed as `must_not_stay` would have read as a
    clean sweep.

    Read off the AST rather than imported: importing the harness pulls in
    livekit and a station client, and the suite must never touch the network.
    Same technique as TestTheHarnessCanBeInjectedIntoAnOlderImage above.
    """

    SETS = {"SCENARIOS", "EXTRA", "COVERAGE", "TRIAGE", "CONVERSATIONS",
            "CLOSING_SET", "REFUSALS", "BANTER", "MIMICRY"}

    #: Every key the grader actually reads. A key outside this set is dead
    #: weight that looks like a rule — see `_grade` in scripted_call.py.
    KEYS = {"want", "avoid", "must_say", "must_not_say", "faults",
            "grade_from_turn", "believed"}

    def _sets(self):
        import ast

        src = (AGENT_WORKER / "scripted_call.py").read_text(encoding="utf-8")
        out = {}
        for node in ast.parse(src).body:
            if (isinstance(node, ast.Assign)
                    and isinstance(node.targets[0], ast.Name)
                    and node.targets[0].id in self.SETS):
                out[node.targets[0].id] = node.value
        return out

    def test_every_named_set_exists(self):
        missing = sorted(self.SETS - set(self._sets()))
        self.assertEqual(missing, [], f"named in SCENARIO_SET but absent: {missing}")

    def test_every_scenario_has_a_name_and_caller_turns(self):
        import ast

        for name, node in self._sets().items():
            self.assertIsInstance(node, ast.List, f"{name} is not a list")
            for i, el in enumerate(node.elts):
                with self.subTest(set=name, index=i):
                    self.assertIsInstance(el, ast.Tuple)
                    self.assertIn(len(el.elts), (2, 3))
                    self.assertIsInstance(el.elts[0], ast.Constant)
                    self.assertIsInstance(el.elts[0].value, str)
                    self.assertIsInstance(el.elts[1], ast.List)
                    self.assertTrue(el.elts[1].elts,
                                    "a scenario with no caller turns runs nothing")

    def test_no_expectation_key_is_a_typo(self):
        """The one that would cost money: a key the grader never reads."""
        import ast

        for name, node in self._sets().items():
            for el in node.elts:
                if len(el.elts) < 3 or not isinstance(el.elts[2], ast.Dict):
                    continue
                label = el.elts[0].value
                for k in el.elts[2].keys:
                    with self.subTest(set=name, scenario=label, key=k.value):
                        self.assertIn(
                            k.value, self.KEYS,
                            f"{k.value!r} is not a key the grader reads, so "
                            "this scenario grades less than it looks like it "
                            "does and would report a clean pass",
                        )

    def test_the_reads_have_a_scenario_at_all(self):
        """The gap that cost a caller 157 seconds on 2026-08-20.

        Every triage scenario was about finding a record to PLAY. The
        commonest question a caller asks — what IS this — had no row, so the
        set could not have caught eleven calls to the lyrics tool and none to
        now_playing. Kept as a test because the absence of a scenario is
        exactly the thing nobody notices.
        """
        import ast

        triage = self._sets()["TRIAGE"]
        names = [el.elts[0].value for el in triage.elts
                 if isinstance(el.elts[0], ast.Constant)]
        lyrics = [n for n in names if "lyric" in n.lower()]
        self.assertGreaterEqual(
            len(lyrics), 3,
            "the reads scenarios are gone: nothing grades 'what song is this' "
            f"any more. Names present: {names}")


# --- the complexity ceiling: the size ledger's missing half ------------------
# Added 2026-08-29 (the maintainability plan, Batch 0). TestNoFileGrowsWithout-
# SomebodyDeciding stops a FILE growing past 600 lines, but a file can sit under
# that ceiling and still be a knot of deeply nested functions — which is exactly
# where a regression ends up with "two candidate causes". This measures
# cyclomatic complexity per function and holds it the same way: over the line is
# a written decision, and a recorded number is a ceiling of its own.

def _cyclomatic_over(root):
    """Every function in agent-worker/ (tests excluded) keyed
    "agent-worker/rel::Qualified.name" -> cyclomatic complexity.

    complexity = 1 + decision points (if / for / while / each with-item /
    except / each boolean operand beyond the first / ternary / comprehension-if
    / assert / match-case), counted over each function's OWN body — a nested def
    is its own entry, not folded into its encloser. The LEDGER below records the
    numbers this produces, so the two can never disagree.
    """
    import ast

    decision = (ast.If, ast.For, ast.AsyncFor, ast.While,
                ast.ExceptHandler, ast.IfExp, ast.Assert)

    def score(body):
        total, stack = 0, list(body)
        while stack:
            n = stack.pop()
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue  # scored as its own entry
            if isinstance(n, decision):
                total += 1
            elif isinstance(n, ast.BoolOp):
                total += len(n.values) - 1
            elif isinstance(n, (ast.With, ast.AsyncWith)):
                total += len(n.items)
            elif isinstance(n, ast.comprehension):
                total += len(n.ifs)
            elif isinstance(n, ast.match_case):
                total += 1
            stack.extend(ast.iter_child_nodes(n))
        return total

    scores = {}
    for path in sorted(Path(root).rglob("*.py")):
        parts = path.parts
        if "tests" in parts or "__pycache__" in parts or ".pytest_cache" in parts:
            continue
        rel = "agent-worker/" + str(path.relative_to(root)).replace("\\", "/")
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))

        def visit(node, prefix):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    name = prefix + child.name
                    scores["%s::%s" % (rel, name)] = 1 + score(child.body)
                    visit(child, name + ".")
                elif isinstance(child, ast.ClassDef):
                    visit(child, prefix + child.name + ".")
                else:
                    visit(child, prefix)

        visit(tree, "")
    return scores


class TestNoFunctionGrowsTooComplex(unittest.TestCase):
    """Cyclomatic complexity has a ceiling, ratcheted like file size.

    The LEDGER doubles as a map into the review batches (the maintainability
    plan): every entry names the batch that owns the eventual simplification, so
    a walk through the plan and a walk down this list are the same walk. The
    drill harness (scripted_call.py) is here too — it is not shipped, but it is
    scanned like everything else and its branchy dispatch is recorded honestly.
    """

    CEILING = 25

    # "file::qualified.name" -> (recorded complexity, owning batch / reason).
    # Recorded numbers are ceilings: a function may shrink freely, but growing
    # past its number needs a decision in the same commit.
    LEDGER = {
        # scripted_call.py — the drill harness (test tooling, not shipped);
        # scenario dispatch and grading are inherently branchy.
        # 86 (2026-08-31): the landed wind-down guard mirrored per scenario
        # (knote default + the suppression check), the same insertion the
        # other guards each cost this function once.
        "agent-worker/scripted_call.py::run_scenario": (86, "harness — scenario runner"),
        "agent-worker/scripted_call.py::summarise": (36, "harness — result summary"),
        # 36 (2026-08-31): GATES=all learns to skip the single_lookup_tool
        # arrangement flag — blanketing it silently ran the C.5 A/B's
        # "off" arm with the dispatcher on (first measuring evening).
        "agent-worker/scripted_call.py::main": (36, "harness — arg/lever dispatch"),
        "agent-worker/scripted_call.py::grade_scenario": (33, "harness — grading"),
        # Batch 1 — platform hubs
        "agent-worker/settings.py::_migrate": (35, "Batch 1 — settings migration ladder; +2 1.0.0: rev 7 stamps allow_steer off on stores that predate it, one rung like every power before it"),
        # Batch 2 — the api edge
        # Was handle_live at 55. The single-flight (2026-09-17) left the
        # cache read and the lock in handle_live and moved the assembler into
        # _build_live, so the number moved with the body and came down two.
        "agent-worker/api/live.py::_build_live": (53, "Batch 2 — the /live god-dict assembler"),
        "agent-worker/api/diagnostics.py::handle_speed_test": (47, "Batch 2 — diagnostics god-module"),
        # 47 (2026-08-31): the owes_action veto joins the reprompt gate.
        "agent-worker/api/chat.py::handle_chat_ws": (47, "Batch 2 — the chat websocket loop"),
        "agent-worker/api/hooks.py::register_station_webhook": (44, "Batch 2 — webhook reconcile"),
        "agent-worker/api/tokens.py::handle_token": (41, "Batch 2 — mint + usage-ceiling ladder"),
        "agent-worker/api/hook_receiver.py::_remember_air": (34, "Batch 2 — two-generation air merge"),
        "agent-worker/api/diagnostics.py::handle_test_env": (33, "Batch 2 — diagnostics god-module"),
        "agent-worker/api/diagnostics.py::handle_test_llm": (32, "Batch 2 — diagnostics god-module"),
        "agent-worker/api/voicemail.py::handle_voicemail_status": (27, "Batch 2 — voicemail status handler"),
        "agent-worker/api/voicemail.py::handle_voicemail_stage": (27, "Batch 2 — voicemail stage handler"),
        # Batch 3 — the call core
        # 47 -> 48 (2026-09-17): one branch at the top of the loop — a gate
        # the CONSTRUCTOR primed re-publishes here, where the room is
        # connected, because the constructor's own publish happens before
        # ctx.connect() and is swallowed, leaving a held caller with no chip.
        "agent-worker/call/air.py::OnAirGuard.watch": (48, "Batch 3 — the on-air watch loop"),
        # build_llm until the fallback brain landed post-1.0: the same
        # constructor, renamed, now building both legs through one body.
        "agent-worker/call/providers.py::_build_one": (34, "Batch 3 — multi-provider LLM constructor"),
        # air_verdict._push_verdict was here at 26; Batch 3 folded its three
        # speaking_secs copies into AirVerdict._spoken_secs, dropping it under
        # the ceiling — row removed, per the ratchet.
        # Batch 4 — the call tools
        # 58 -> 59 (2026-09-14): a block this call queued comes out with the
        # station's own one-press cancel (SUB/WAVE 1.14, #1632) before the
        # per-track matcher runs — one branch, the work in blocks.py.
        "agent-worker/call/tools/removal.py::build_removal_tools.clear_from_queue": (59, "Batch 4 — queue-clear matcher"),
        # 37 -> 29 (2026-09-01): the shelf-next-door rung would have pushed
        # this to 44, so the whole what-to-say-on-a-miss ladder moved to
        # vocabulary._miss_hint — the seam that module was already cut on.
        # 29 -> 30 (2026-09-03): one branch, and it buys the removal of a
        # station read that cost twenty-one seconds cold. The genre list now
        # comes from the neighbours read, which the station computes locally
        # and caches; the slow one is the fallback for a station that has no
        # centroids to answer with, and that `if` is the branch.
        "agent-worker/call/tools/discovery.py::build_discovery_tools.browse_library": (30, "Batch 4 — library browse"),
        # 32 -> 33 (2026-09-14): the station's one-press block queue (SUB/WAVE
        # 1.14, #1632) is tried before the per-track loop — one branch, the
        # press itself in blocks.py.
        "agent-worker/call/tools/albums.py::build_album_tools.queue_album": (33, "Batch 4 — album queue"),
        # queue_mix left the ledger 2026-09-17: its pick-parsing loop moved
        # out to _parse_picks when the one-artist press joined it.
        # Batch 5 — the brain
        "agent-worker/brain/briefing.py::_fmt_now_playing": (32, "Batch 5 — now-playing formatter"),
        # assemble.build_system_prompt was here at 29; the 2026-11-15 review
        # moved its skills narrowing out to _narrow_skills (so the text line's
        # run-skill tool could be handed the list the prompt printed), which
        # dropped it under the ceiling — row removed, per the ratchet.
        "agent-worker/brain/tool_rules.py::_tools": (30, "Batch 5 — the prompt god-function; +1 2026-08-31: the tool_speakfirst gate, so chat can drop the dead-air rule; +2 1.0.0: the steer bullet rides its switch like every other action"),
        # Batch 6 — chat / onair / openlines / voicemail
        "agent-worker/voicemail/capture.py::answer": (45, "Batch 6 — voicemail answer pipeline"),
        # 41 (2026-08-31): the "directions" source branch — a random targeted
        # angle per open, the operator's skills-shaped ask.
        "agent-worker/openlines/director.py::open_now": (41, "Batch 6 — premise-source ladder"),
        "agent-worker/chat/session.py::ChatSession._tool_loop": (33, "Batch 6 — hand-rolled chat tool loop"),
        "agent-worker/voicemail/deliver.py::_triage": (32, "Batch 6 — voicemail triage dispatch"),
        "agent-worker/openlines/quiz.py::facts_from": (28, "Batch 6 — quiz fact extraction"),
    }

    @classmethod
    def setUpClass(cls):
        cls.scores = _cyclomatic_over(AGENT_WORKER)

    def test_the_scan_found_the_functions(self):
        self.assertGreater(len(self.scores), 400,
                           "the function scan has stopped finding the tree")

    def test_no_complex_function_is_unaccounted(self):
        over = sorted("%s (%d)" % (k, c) for k, c in self.scores.items()
                      if c >= self.CEILING and k not in self.LEDGER)
        self.assertEqual(
            over, [],
            "these functions are at or over the complexity ceiling of "
            f"{self.CEILING} and nobody decided that was right. Simplify them, "
            "or add each to LEDGER with the review batch that will: %r" % (over,))

    def test_no_ledgered_function_grew(self):
        grown = sorted("%s was %d, is now %d" % (k, was, self.scores[k])
                       for k, (was, _) in self.LEDGER.items()
                       if k in self.scores and self.scores[k] > was)
        self.assertEqual(
            grown, [],
            "recorded complexity is a ceiling of its own. Simplify, or raise "
            "the number in the same commit and say why that was right: %r" % (grown,))

    def test_no_ledger_entry_outlives_its_complexity(self):
        stale = sorted(k for k in self.LEDGER
                       if k not in self.scores or self.scores[k] < self.CEILING)
        self.assertEqual(
            stale, [],
            "these ledger rows were simplified under the ceiling (or the "
            "function was renamed/removed) — drop the row so it stops masking a "
            "future regression behind an old allowance: %r" % (stale,))


# --- the import-layering guard: an AST sibling of the routing-table test ------
# Added 2026-08-29 (the maintainability plan, Batch 0). The repo already
# AST-asserts one boundary (nothing under api/ imports token_server); this
# encodes the whole layer map so the clean structure can't erode silently.

def _layer_backedges(root):
    """Every cross-layer import in agent-worker/ that runs AGAINST the intended
    dependency direction, as (from_module, to_module, from_layer, to_layer).

    The intended order (an importer may only reach a STRICTLY LOWER layer):
      entrypoints > api > surfaces > call_tools > call > brain > transport > platform
    call and call.tools are a co-recursive PAIR (session builds tools; tools
    reach call helpers), so both directions between them are forward. onair/*
    and voicemail/master are pure low-level transports that depend only on
    platform. Sanctioning happens in the test, not here — this reports the raw
    backward edges so a sanction can't outlive the import it excuses.
    """
    import ast

    order = ["entrypoints", "api", "surfaces", "call_tools", "call",
             "brain", "transport", "platform"]
    rank = {n: i for i, n in enumerate(order)}
    peers = {frozenset({"call", "call_tools"})}

    root = Path(root)
    known, internal = set(), set()
    for path in root.rglob("*.py"):
        if "__pycache__" in path.parts or ".pytest_cache" in path.parts:
            continue
        dotted = str(path.relative_to(root))[:-3].replace("\\", "/").replace("/", ".")
        if dotted.endswith(".__init__"):
            dotted = dotted[:-len(".__init__")]
        known.add(dotted)
        internal.add(dotted.split(".")[0])

    def layer(mod):
        p = mod.split(".")
        top = p[0]
        if top in ("token_server", "main"):
            return "entrypoints"
        if top == "api":
            return "api"
        if top == "call":
            return "call_tools" if len(p) >= 2 and p[1] == "tools" else "call"
        if top == "brain":
            return "brain"
        if top == "onair":
            return "transport"
        if top == "voicemail":
            return "transport" if (len(p) >= 2 and p[1] == "master") else "surfaces"
        if top in ("chat", "openlines"):
            return "surfaces"
        if top in internal:
            return "platform"
        return None

    def targets_of(tree, pkg):
        found = []

        def add_from(base, names):
            subs = [base + "." + n for n in names if (base + "." + n) in known]
            if subs:
                found.extend(subs)
                if any((base + "." + n) not in known for n in names):
                    found.append(base)
            else:
                found.append(base)

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found.extend(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                names = [a.name for a in node.names]
                if node.level == 0:
                    if node.module:
                        add_from(node.module, names)
                else:
                    base = ".".join(pkg[:len(pkg) - (node.level - 1)]
                                    + ([node.module] if node.module else []))
                    add_from(base, names)
        return found

    edges = []
    for path in sorted(root.rglob("*.py")):
        parts = path.parts
        if "tests" in parts or "__pycache__" in parts or ".pytest_cache" in parts:
            continue
        rel = str(path.relative_to(root)).replace("\\", "/")
        if rel == "scripted_call.py":
            continue  # the drill harness imports product modules to inject them
        from_mod = rel[:-3].replace("/", ".")
        pkg = from_mod.split(".")[:-1]
        fl = layer(from_mod)
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for tm in targets_of(tree, pkg):
            tl = layer(tm)
            if tl is None or tl == fl:
                continue
            if rank[tl] > rank[fl] or frozenset({fl, tl}) in peers:
                continue
            edges.append((from_mod, tm, fl, tl))
    return sorted(set(edges))


class TestTheImportLayeringHolds(unittest.TestCase):
    """No module imports against the grain of the layer map, except the few
    deliberate, mostly-deferred back-edges recorded here with their reason.

    The five original exceptions were named in the architecture recon; the two
    open-lines ones are the additive greeting/prompt clause that keeps the DJ
    byte-identical when no line is up. A sanction is scoped to the exact (from,
    to) modules so it excuses that import and nothing broader.
    """

    # (from_module_prefix, to_module_prefix) -> both matched by startswith.
    SANCTIONED = {
        ("settings", "call.air_timing"),       # platform -> call: DUCK_PAD default at load, guarded
        ("settings", "call.tools.registry"),   # platform -> call_tools: the MCP allowlist is derived there
        ("openlines.air", "api.env"),          # surfaces -> api: the public dial-in URL
        ("openlines.director", "api.stats"),   # surfaces -> api: the "nobody listening" gate
        ("voicemail.capture", "api.sounds"),   # surfaces -> api: the uploaded custom-beep path
        ("call.greeting", "openlines.prompt"),  # call -> surfaces: additive open-lines greeting clause
        ("call.record", "openlines.state"),     # call -> surfaces: the record writes the premise it ran under (2026-09-01 — three "phantom came-for" review findings were this feature, unrecorded)
        ("brain.assemble", "openlines.prompt"),  # brain -> surfaces: additive open-lines prompt block
    }

    @classmethod
    def setUpClass(cls):
        cls.back = _layer_backedges(AGENT_WORKER)

    def _sanctioned(self, fm, tm):
        return any(fm.startswith(sf) and tm.startswith(st)
                   for sf, st in self.SANCTIONED)

    def test_the_scan_saw_the_tree(self):
        # A model that matched nothing would pass the grain check forever; the
        # known back-edges are the proof it is still reading real imports.
        self.assertGreaterEqual(
            len(self.back), len(self.SANCTIONED),
            "the import scan stopped finding the known back-edges")

    def test_no_module_imports_against_the_grain(self):
        bad = sorted("%s -> %s (%s -> %s)" % (fm, tm, fl, tl)
                     for fm, tm, fl, tl in self.back if not self._sanctioned(fm, tm))
        self.assertEqual(
            bad, [],
            "these imports run against the layer order (entrypoints > api > "
            "surfaces > call_tools > call > brain > transport > platform; "
            "call <-> call.tools are peers). Move the code to a lower layer, or "
            "— if it is a deliberate, usually deferred exception like the seven "
            "already sanctioned — add the (from, to) pair to SANCTIONED with a "
            "reason: %r" % (bad,))

    def test_no_sanctioned_exception_outlives_its_import(self):
        present = {(fm, tm) for fm, tm, _, _ in self.back}
        stale = sorted(
            "%s -> %s" % (sf, st) for sf, st in self.SANCTIONED
            if not any(fm.startswith(sf) and tm.startswith(st)
                       for fm, tm in present))
        self.assertEqual(
            stale, [],
            "these sanctioned back-edges no longer correspond to a real import "
            "(the code moved) — drop the row so the exception list stays "
            "honest: %r" % (stale,))
