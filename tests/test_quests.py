"""Quest runs, against a stand-in for ``fnvtool`` that plays a chain from the plugin files it is given."""
import json
import os
import re
import unittest
from unittest import mock

from common import SuiteTest, plugin
from nvts import quests

# A plugin whose file holds BREAK does not set stage 20; CRASH ends the tool; LOUD adds a script error.
TOOL = '''
import json, sys
if sys.argv[1:] == ["--version"]:
    print("fnvtool 9.8.7"); raise SystemExit
args = sys.argv[sys.argv.index("--actions") + 1:]
chain, files = json.load(open(args[0])), args[2:]
data = [open(f, "rb").read() for f in files]
if any(b"CRASH" in d for d in data):
    print("error: it broke", file=sys.stderr); raise SystemExit(1)
broken = any(b"BREAK" in d for d in data)
events = [{"frame": 1, "kind": "stage_set", "quest": "0x01000001", "stage": 10}]
if not broken:
    events.append({"frame": 2, "kind": "stage_set", "quest": "0x01000001", "stage": 20})
if any(b"LOUD" in d for d in data):
    events.append({"frame": 3, "kind": "call_failed", "name": "Foo", "unit": "INFO 0x02000005", "error": "bad"})
seen = [{"step": i, "label": a["label"], "found": not (broken and a["label"] == "Q 20")}
        for i, a in enumerate(chain["actions"], 1) if "label" in a]
print(json.dumps({"format": "fnv.script.trace/1", "steps": [{"step": i} for i, _ in enumerate(chain["actions"], 1)],
    "observations": seen, "given_errors": [], "events": events,
    "final": {"quests": {"0x01000001": {"edid": "Q", "stage": 20}}}}))
'''
CHAIN = {"format": "fnv.script.actions/1", "title": "A quest", "plugins": ["FalloutNV.esm", "ModA.esm"],
         "actions": [{"op": "activate", "target": "0x01000009"}, {"op": "wait", "label": "Q 10"}, {"op": "wait", "label": "Q 20"}]}


class QuestTests(SuiteTest):
    def setUp(self):
        super().setUp()
        tool = self.write("engine/fnvtool", f"#!{os.sys.executable}\n{TOOL}")
        os.chmod(tool, 0o755)
        self.write("data/FalloutNV.esm", plugin())
        self.write("chains/a.actions.json", json.dumps(CHAIN))
        self.suite()

    def suite(self, chains=({"id": "a"},), accepted=()):
        self.write("suite.json", json.dumps(
            {"source": {"repo": "o/r", "path": "p"}, "chains": list(chains), "accepted": list(accepted)}))

    def run_quests(self, *more):
        code, out = self.nvts("quests", "--suite", self.path("suite.json"), "--chains", self.path("chains"), *more)
        found = re.search(r"report: (.*)summary\.md", out)
        payload = None
        if found:
            with open(found[1] + "summary.json", encoding="utf-8") as fh:
                payload = json.load(fh)
        return code, out, payload

    def break_mod_b(self, word=b"BREAK"):
        self.write("profile/mods/ModB/ModB.esp", plugin("FalloutNV.esm", "ModA.esm") + word)

    def test_a_good_chain_passes(self):
        code, out, payload = self.run_quests()
        self.assertEqual((code, payload["headline"], payload["plugins"]), (0, "1/1 passed", 3), out)

    def test_a_mod_that_stops_the_quest(self):
        self.break_mod_b()
        code, out, payload = self.run_quests()
        self.assertEqual(code, 1, out)
        self.assertEqual({(f["what"], f["where"]) for f in payload["results"][0]["findings"]},
                         {("not reached: Q 20", "pack"), ("stage no longer set: Q 20", "pack")})

    def test_a_mod_that_fixes_the_quest(self):
        """FalloutNV.esm is broken by itself, and MEND in a mod repairs it."""
        self.write("engine/fnvtool", f"#!{os.sys.executable}\n" + TOOL.replace(
            "broken = any(b\"BREAK\" in d for d in data)",
            "broken = any(b\"BREAK\" in d for d in data) and not any(b\"MEND\" in d for d in data)"))
        self.write("data/FalloutNV.esm", plugin() + b"BREAK")
        self.suite(accepted=[{"chain": "a", "finding": "^not reached: Q 20$", "reason": "old bug", "bug": True}])
        self.assertEqual(self.run_quests()[2]["results"][0]["status"], "known bug")
        self.break_mod_b(b"MEND")
        code, out, payload = self.run_quests()
        self.assertEqual((code, payload["results"][0]["status"], payload["results"][0]["gone"]), (0, "pass", []), out)
        self.assertEqual([f["status"] for f in payload["results"][0]["findings"]], ["fixed"])

    def test_the_guilty_plugin_is_found(self):
        self.write("profile/mods/ModA/Other.esp", plugin("FalloutNV.esm"))
        self.write("profile/mods/ModB/Child.esp", plugin("ModB.esp"))
        self.write("profile/plugins.txt", "FalloutNV.esm\nModA.esm\nOther.esp\nModB.esp\nChild.esp\n")
        self.break_mod_b()
        _code, out, payload = self.run_quests("--bisect")
        self.assertEqual((payload["results"][0]["bisect"]["status"], payload["results"][0]["bisect"]["plugins"]),
                         ("found", ["ModB.esp"]), out)

    def test_a_tool_that_fails_is_no_pass(self):
        self.break_mod_b(b"CRASH")
        code, out, _payload = self.run_quests()
        self.assertEqual(code, 1)
        self.assertIn("it broke", out)

    def test_accepted_findings(self):
        self.break_mod_b(b"LOUD")
        what = "^script error: Foo in INFO ModB.esp:000005: bad$"
        self.assertEqual(self.run_quests()[0], 1)
        self.suite(accepted=[{"chain": "a", "finding": what, "reason": "fine"}])
        self.assertEqual(self.run_quests()[0], 0)
        self.suite(accepted=[{"chain": "a", "finding": what, "reason": "fine", "when_plugin": "Gone.esp"}])
        self.assertEqual(self.run_quests()[0], 1)
        self.suite(accepted=[{"chain": "a", "finding": what, "reason": "theirs", "bug": True},
                             {"chain": "a", "finding": "never seen", "reason": "old"}])
        code, out, payload = self.run_quests()
        self.assertEqual((code, payload["headline"]), (0, "0/1 passed, 1 with a known bug"))
        self.assertIn("no longer happens, so its entry can go: never seen", out)

    def test_plugins_come_from_where_the_view_takes_them(self):
        self.write("profile/mods/ModB/Data/ModB.esp", plugin("FalloutNV.esm"))
        self.write("profile/plugins.txt", "# x\n*FalloutNV.esm\nModA.esm\n-Off.esp\nModB.esp\nLost.esp\n")
        found, absent = quests.pack_plugins(self.cfg)
        self.assertEqual([n for n, _p in found], ["FalloutNV.esm", "ModA.esm", "ModB.esp"])
        self.assertEqual(found[2][1], self.path("profile/mods/ModB/Data/ModB.esp"))
        self.assertEqual(absent, ["Lost.esp"])
        self.assertIn("1 plugin(s) have no file: Lost.esp", self.run_quests()[1])

    def test_form_ids_follow_their_plugin(self):
        chain = {**CHAIN, "actions": [{"op": "x", "target": "0x01000009", "text": "0x01000009", "far": "0x05000001"}]}
        moved = quests.remap(chain, [("FalloutNV.esm", ""), ("New.esm", ""), ("moda.esm", "")])
        self.assertEqual(moved["actions"][0], {"op": "x", "target": "0x02000009", "text": "0x01000009", "far": "0x05000001"})

    def test_edits(self):
        spec = {"id": "a", "given": [{"kind": "k"}], "edits": [
            {"at": [{"label": "Q 10"}], "set": {"max_frames": 9}, "after": [{"op": "new"}]},
            {"at": [{"label": "Q 10"}, {"op": "new"}], "stop": True}]}
        out = quests.adapt(CHAIN, spec)
        self.assertEqual([a["op"] for a in out["actions"]], ["activate", "wait", "new"])
        self.assertEqual((out["actions"][1]["max_frames"], out["given"], len(CHAIN["actions"])), (9, [{"kind": "k"}], 3))
        with self.assertRaisesRegex(quests.QuestError, "no step matches"):
            quests.adapt(CHAIN, {"id": "a", "edits": [{"at": [{"label": "gone"}]}]})

    def test_chains_are_downloaded_once(self):
        suite = quests.load_suite(self.path("suite.json"))
        with mock.patch.object(quests, "_download", return_value=json.dumps(CHAIN).encode()) as get:
            for _ in range(2):
                self.assertEqual(quests.fetch_chain(self.cfg, suite, "a", quests.engine_tag(self.cfg), None), CHAIN)
        get.assert_called_once_with("https://raw.githubusercontent.com/o/r/v9.8.7/p/a.actions.json")
        with mock.patch.object(quests, "_download", return_value=b"<html>"), self.assertRaises(quests.QuestError):
            quests.fetch_chain(self.cfg, suite, "b", "v1", None)
        self.assertFalse(os.path.exists(self.path("artifacts/quest-chains/v1")))

    def test_nothing_ran_is_no_pass(self):
        self.suite(chains=[{"id": "absent"}])
        code, out, _payload = self.run_quests()
        self.assertEqual(code, 1, out)
        self.assertIn("SKIP", out)

    def test_bad_input(self):
        self.assertEqual(self.run_quests("--only", "zzz")[0], 2)
        self.suite(accepted=[{"chain": "a", "finding": "("  , "reason": "x"}])
        self.assertEqual(self.run_quests()[0], 2)
        self.suite(chains=[{"id": "a", "typo": 1}])
        self.assertEqual(self.run_quests()[0], 2)

    def test_the_shipped_suites_load(self):
        folder = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "quests")
        for name in os.listdir(folder):
            self.assertTrue(quests.load_suite(os.path.join(folder, name))["chains"])


if __name__ == "__main__":
    unittest.main()
