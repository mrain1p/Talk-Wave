"""The drill's harness: scripted_call.py runs the real DJ brain against the live station, so it
must not be able to change the station, and its stand-ins must keep up with what they replace.

Moved out of test_brain.py, whose subject is prompt assembly: these are about the instrument
the drill measures with, not about what the DJ is told.
"""

from __future__ import annotations

import unittest

from tests.support import AGENT_WORKER


class TestTheConductHarnessCannotReachTheRealStation(unittest.TestCase):
    """`scripted_call.py` is run against the LIVE station, deliberately — it is
    the only way to check conduct, and its docstring promises that nothing is
    queued, nothing is announced and no segment runs.

    That promise is kept by one function, `muzzle_the_station()`, which swaps
    each writing StationClient method for a recorder. It is a hand-maintained
    list, and it had already fallen behind: `skip_track` and `dj_segment`
    arrived in 0.9.54, went into the tool registry, and were never added here —
    so with either switched on, a scripted run could cut the record the
    station's listeners were hearing. Deriving the list from station.py means
    the next write method cannot slip through the same gap.
    """

    @classmethod
    def setUpClass(cls):
        import ast
        import re

        here = AGENT_WORKER
        tree = ast.parse((here / "station.py").read_text(encoding="utf-8"))
        client = next(n for n in ast.walk(tree)
                      if isinstance(n, ast.ClassDef) and n.name == "StationClient")

        cls.writes = set()
        for fn in client.body:
            if not isinstance(fn, (ast.AsyncFunctionDef, ast.FunctionDef)):
                continue
            for node in ast.walk(fn):
                if (isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute)
                        and node.func.attr in {"post", "put", "delete"}):
                    cls.writes.add(fn.name)

        harness = (here / "scripted_call.py").read_text(encoding="utf-8")
        cls.muzzled = set(re.findall(r"StationClient\.(\w+)\s*=", harness))
        cls.client, cls.harness_tree = client, ast.parse(harness)
        cls.swaps = dict(re.findall(r"StationClient\.(\w+)\s*=\s*(\w+)", harness))

    def test_the_scan_found_the_writing_methods(self):
        # A regex that quietly matched nothing would make the real assertion
        # below pass forever.
        self.assertGreaterEqual(len(self.writes), 4)
        self.assertIn("dj_say", self.writes)

    def test_every_writing_station_method_is_muzzled(self):
        escaped = sorted(self.writes - self.muzzled)
        self.assertEqual(
            escaped, [],
            "scripted_call.py is documented as safe to run against a live "
            "station, but these StationClient methods write and are not "
            f"swapped for a recorder: {escaped}",
        )

    def test_every_recorder_takes_what_the_real_method_takes(self):
        # A recorder that falls behind its method does not fail loudly: the tool calling it
        # raises TypeError mid-sweep and the drill grades the DJ for a fault in the harness.
        # pin_show gained `until` and fake_pin did not, so every takeover in the 2026-12-16
        # baseline sweep "raised" with the DJ doing nothing wrong.
        import ast

        def params(fn):
            a = fn.args
            names = [x.arg for x in a.posonlyargs + a.args + a.kwonlyargs][1:]   # drop self
            return set(names), a.kwarg is not None or a.vararg is not None

        real = {fn.name: fn for fn in self.client.body
                if isinstance(fn, (ast.AsyncFunctionDef, ast.FunctionDef))}
        fakes = {fn.name: fn for fn in self.harness_tree.body
                 if isinstance(fn, (ast.AsyncFunctionDef, ast.FunctionDef))}
        behind = []
        for method, fake in sorted(self.swaps.items()):
            if method not in real or fake not in fakes:
                continue
            wanted, _ = params(real[method])
            took, takes_anything = params(fakes[fake])
            missing = sorted(wanted - took)
            if missing and not takes_anything:
                behind.append(f"{fake} (for {method}) lacks {missing}")
        self.assertGreaterEqual(len(self.swaps), 10, "the swap scan matched nothing")
        self.assertEqual(behind, [])

    def test_the_two_station_wide_actions_are_covered_by_name(self):
        # Named explicitly as well as derived: these two reach every listener
        # rather than the caller, so they are the ones that must never regress.
        self.assertIn("skip_track", self.muzzled)
        self.assertIn("dj_segment", self.muzzled)


class TestTheDrillsMcpReadsKeepUpWithTheRegistry(unittest.TestCase):
    """The drill sweep (`scripted_call.py` with MCP=1) attaches the station's
    REAL MCP server to a muzzled run, on the strength of one fact: every
    MCP-served tool is a read. MCP_READS pins the names by hand so a write
    that ever became MCP-served would fail closed — left off the sweep —
    rather than firing on air mid-drill. But a pinned list can also fall
    silently behind a NEW read, which shrinks the drill's coverage with no
    sign anywhere. This keeps the two in step. If it fails because a tool
    became MCP-served: add it to MCP_READS only if it is a read; if it
    writes, it belongs behind a LOCAL wrapper (registry.py's own rule), not
    on this list."""

    def test_mcp_reads_equals_the_registrys_mcp_surface(self):
        import ast

        from call.tools.registry import MCP, TOOLS

        tree = ast.parse(
            (AGENT_WORKER / "scripted_call.py").read_text(encoding="utf-8"))
        pinned = None
        for node in ast.walk(tree):
            if (isinstance(node, ast.Assign)
                    and any(getattr(t, "id", "") == "MCP_READS"
                            for t in node.targets)):
                pinned = set(ast.literal_eval(node.value))
        self.assertIsNotNone(pinned, "scripted_call.py no longer pins MCP_READS")
        self.assertEqual(pinned, {t.name for t in TOOLS if t.served == MCP})
