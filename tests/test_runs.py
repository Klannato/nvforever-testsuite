"""Running cases, finding the guilty mod and the commands, against the fake engine."""
import json
import os
import unittest
from unittest import mock

from common import SuiteTest
from nvts import bisect, config, engine, storage, view
from nvts.lock import EngineBusy, run_lock

PASSING = ["exit_ok", "no_errors", "no_panic", "exited_normally"]


class RunTests(SuiteTest):
    def run_case(self, case=None, **changes):
        return engine.run_case(self.cfg, {"id": "t", "args": ["--play"], "seconds": 5, **(case or {}), **changes}, quiet=True)

    def seen(self, result):
        """What the fake engine was given."""
        with open(os.path.join(result.home, "seen.json"), encoding="utf-8") as fh:
            return json.load(fh)

    def test_a_passing_case(self):
        result = self.run_case(shots=["2:a.png"], checks=[*PASSING, "shot:a.png", "not_blank:a.png", "fps_min:10"])
        self.assertEqual(result.status, "pass", result.describe())
        self.assertEqual((result.meta["fps"], result.meta["unhandled_calls"], result.meta["stubbed_calls"]), (60.0, 2, 1))
        seen = self.seen(result)
        self.assertEqual(seen["argv"][-2:], ["--run-seconds", "5"])
        self.assertEqual(seen["argv"][seen["argv"].index("--mo2") + 1], self.cfg.view_dir)
        self.assertEqual(seen["env"]["NVF_PLAY_AIDS_FROM_SCRIPTS"], "1")
        with open(os.path.join(result.run_dir, "result.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["status"], "pass")

    def test_failures(self):
        for env, failing in (
            ({"FAKE_EXIT": "3"}, ["exit_ok", "exited_normally"]),
            ({"FAKE_LOG": "2026-01-01T00:00:03Z ERROR x: broken"}, ["no_errors"]),
            ({"FAKE_NO_LOG": "1"}, ["no_errors", "exited_normally"]),
        ):
            result = self.run_case(env=env, checks=PASSING)
            self.assertEqual((result.status, [c.name for c in result.failed()]), ("fail", failing), env)
        result = self.run_case(env={"FAKE_BLANK": "1"}, shots=["1:a.png"], checks=["not_blank:a.png"])
        self.assertEqual(result.status, "fail")

    def test_a_hung_engine_is_stopped(self):
        result = self.run_case(env={"FAKE_SLEEP": "60"}, run_timeout=1, checks=["exit_ok"])
        self.assertTrue(result.timed_out)
        self.assertEqual(result.failed()[0].detail, "timed out")
        self.assertLess(result.duration, 30)

    def test_an_engine_that_cannot_start(self):
        self.cfg.launcher = [self.path("nothing-here")]
        result = self.run_case(checks=["exit_ok"])
        self.assertEqual(result.status, "error")
        self.assertIn("launch failed", result.error)
        self.cases({"id": "t"})
        self.assertEqual(self.nvts("run")[0], 0)
        self.make_config(launcher=[self.path("nothing-here")])
        self.assertEqual(self.nvts("run")[0], 1)

    def test_every_run_has_its_own_folder(self):
        """An old log in a reused folder would decide the next run."""
        runs = [engine.run_case(self.cfg, {"id": "t"}, tag="same", quiet=True).run_dir for _ in range(2)]
        self.assertNotEqual(*runs)

    def test_the_bare_engine_runs_without_mods(self):
        result = self.run_case(world="engine", checks=PASSING)
        self.assertEqual(result.status, "pass", result.describe())
        argv = self.seen(result)["argv"]
        self.assertNotIn("--mo2", argv)
        self.assertIn("--no-codemods", argv)
        self.assertEqual(result.meta["home"]["codemods_enabled"], [])
        self.assertFalse(os.path.exists(self.cfg.view_dir))

    def test_code_mods_of_a_case_are_switched_on_and_approved(self):
        result = self.run_case(world="engine", codemods=[self.codemod()], console=[{"t": 3, "line": "Go"}])
        seen = self.seen(result)
        self.assertNotIn("--no-codemods", seen["argv"])
        self.assertEqual(seen["env"]["NVF_PLAY_TEST_CONSOLE"], "3:Go;3:close")
        # The engine takes the approval only in alphabetical order.
        self.assertEqual(result.meta["home"], {"codemods_enabled": ["extra"], "codemods_permissions": {"extra": "events, ui"}})
        self.assertTrue(os.path.isfile(os.path.join(result.home, "codemods/extra/codemod.toml")))
        result = self.run_case(codemods=[self.path("src/none")])
        self.assertEqual(result.status, "error")
        self.assertIn("no code mod at", result.error)

    def test_a_case_for_another_mod_list_is_skipped(self):
        self.assertEqual(self.run_case(requires_plugins=["Fallout3.esm"]).status, "skip")
        self.assertEqual(self.run_case(requires_plugins=["moda.esm"]).status, "pass")

    def test_a_case_for_something_that_is_not_here_is_skipped(self):
        result = self.run_case(requires_paths=["{cases_dir}/none"], codemods=["{cases_dir}/none"])
        self.assertEqual(result.status, "skip")
        self.assertIn("none, which is not there", result.meta["skip_reason"])
        self.assertEqual(self.run_case(requires_paths=[self.path("engine")]).status, "pass")

    def test_settings_of_a_case(self):
        result = self.run_case(ini={"Controls": {"Input Device": "Controller", "Automatic Input Switching": 0}})
        with open(os.path.join(result.home, "NVForever.ini"), encoding="utf-8") as fh:
            self.assertEqual(engine.ini_section(fh.read(), "Controls"),
                             {"Input Device": "Controller", "Automatic Input Switching": "0"})
        self.assertNotIn("Controller", self.read("profile/NVForever/NVForever.ini"))

    def test_an_aid_the_engine_cannot_read(self):
        """It would press nothing at all, and the case would still pass."""
        refused = '2026-01-01T00:00:02Z  WARN nvf_play::test_aid: NVF_PLAY_TEST_KEYS: "f77": unknown key "f77"'
        result = self.run_case(aids={"NVF_PLAY_TEST_KEYS": "1:w,2:f77"}, env={"FAKE_LOG": refused}, checks=["exit_ok"])
        self.assertEqual(result.status, "error")
        self.assertIn('unknown key "f77"', result.error)
        self.assertEqual(self.run_case(env={"FAKE_LOG": refused}).status, "pass")  # not this case's

    def test_a_run_that_was_too_slow_proves_nothing(self):
        def line(text, late=""):
            return f"2026-01-01T00:00:02Z  INFO nvf_play::console: test aid NVF_PLAY_TEST_CONSOLE: {text}{late}"

        case = {"console": [{"t": 1, "line": "coc Inside"}, {"t": 3, "line": "Go"}], "checks": ["exit_ok", "log_re:gone"]}
        for log, status in (
            (line("coc Inside"), "inconclusive"),
            (line("coc Inside") + "\n" + line("Go", " (20.22 s late: the last line was still being answered)"), "inconclusive"),
            (line("coc Inside") + "\n" + line("Go"), "fail"),
            (line("coc Inside") + "\n" + line("Go") + "\nit is gone", "pass"),
        ):
            self.assertEqual(self.run_case(case, env={"FAKE_LOG": log}).status, status, log)
        # What did go wrong is still wrong.
        self.assertEqual(self.run_case(case, env={"FAKE_LOG": line("coc Inside"), "FAKE_EXIT": "1"}).status, "fail")

    def test_shaders_are_compiled_once(self):
        kept = self.path("artifacts/shader-cache")
        os.makedirs(kept)
        self.write("artifacts/shader-cache/shaders.bin", "compiled")
        seen = self.seen(self.run_case())
        self.assertEqual(seen["shaders"], ["shaders.bin"])
        self.assertEqual(os.listdir(kept), ["shaders.bin"])
        # They may be why a run ended badly.
        result = self.run_case(env={"FAKE_EXIT": "1"})
        self.assertFalse(os.path.exists(kept))
        self.assertEqual(self.seen(self.run_case())["shaders"], [])

    def test_loading_a_save(self):
        argv = self.seen(self.run_case(load="Save 1"))["argv"]
        self.assertEqual(argv[argv.index("--load") + 1], os.path.join(self.cfg.live_saves_dir, "Save 1.nvfsave"))
        with self.assertRaisesRegex(FileNotFoundError, "Save 9"):
            self.run_case(load="Save 9")

    def test_test_aids_left_in_the_shell_do_not_leak_in(self):
        os.environ["NVF_PLAY_TEST_KEYS"] = "1:w"
        os.environ["NVFOREVER_HOME"] = self.path("profile/NVForever")
        self.assertNotIn("NVF_PLAY_TEST_KEYS", self.seen(self.run_case())["env"])
        self.assertFalse(os.path.exists(self.path("profile/NVForever/logs")))

    def test_too_much_for_one_variable(self):
        result = self.run_case(aids={"NVF_PLAY_TEST_LOOK": "x" * 200_000})
        self.assertIn("NVF_PLAY_TEST_LOOK is longer", result.error)


class HomeTests(SuiteTest):
    def test_settings_of_every_mod_survive(self):
        home = self.path("home")
        meta = engine.prepare_home(self.cfg, home, recorder=True, codemods=[self.codemod()])
        self.assertEqual(meta["codemods_enabled"], ["mine", "extra", "nvf-recorder"])
        ini = self.read("home/codemods.ini")
        self.assertEqual(engine.ini_section(ini, "mine"), {"speed": "9"})
        self.assertEqual(engine.ini_section(ini, "nvf-recorder"), {"mark_key": "F12", "stop_key": "F11"})
        self.assertEqual(meta["codemods_permissions"]["nvf-recorder"], "config, events, game.read, game.write, input.bind")
        self.assertTrue(os.path.isfile(self.path("home/codemods/mine/codemod.toml")))
        self.assertEqual(os.listdir(self.path("home/saves")), [])
        self.assertNotIn("extra", self.read("profile/NVForever/codemods.ini"))

    def test_an_older_copy_of_a_code_mod_is_replaced(self):
        self.write("profile/NVForever/codemods/extra/old.luau")
        engine.prepare_home(self.cfg, self.path("home"), codemods=[self.codemod()])
        self.assertEqual(os.listdir(self.path("home/codemods/extra")), ["codemod.toml"])

    def test_ini_editing(self):
        text = "[A]\nx=1\n\n[B]\nx=2 ; note\n"
        self.assertEqual(engine.ini_set(text, "A", "y", "3"), "[A]\nx=1\ny=3\n\n[B]\nx=2 ; note\n")
        self.assertEqual(engine.ini_set(text, "A", "x", "3"), "[A]\nx=3\n\n[B]\nx=2 ; note\n")
        self.assertEqual(engine.ini_set("", "C", "x", "1"), "[C]\nx=1\n")


class BisectTests(SuiteTest):
    def setUp(self):
        super().setUp()
        names = [f"Mod{c}" for c in "ABCDEFGH"]
        self.write("profile/modlist.txt", "".join(f"+{n}\n" for n in names))
        for n in names:
            self.write(f"profile/mods/{n}/{n}.txt")

    def bisect(self, env, **options):
        return bisect.bisect(self.cfg, {"id": "t", "seconds": 1, "env": env, "checks": PASSING}, **options)

    def test_one_guilty_mod(self):
        out = self.bisect({"FAKE_NEEDS": "ModF.txt"}, max_runs=30)
        self.assertEqual((out["status"], out["minimal_mods"], out["finished"]), ("found", ["ModF"], True))

    def test_two_mods_that_fail_together(self):
        out = self.bisect({"FAKE_NEEDS": "ModB.txt+ModG.txt"}, max_runs=60)
        self.assertEqual((out["minimal_mods"], out["finished"]), (["ModB", "ModG"], True))

    def test_another_failure_is_not_the_same_one(self):
        """Without ModA the game breaks in its own way; that must not lead the search astray."""
        out = self.bisect({"FAKE_NEEDS": "ModF.txt", "FAKE_CLASH": "ModA.txt"}, max_runs=60)
        self.assertEqual(out["minimal_mods"], ["ModF"])

    def test_the_limit_counts_every_run(self):
        out = self.bisect({"FAKE_NEEDS": "ModB.txt+ModG.txt"}, max_runs=4)
        self.assertEqual((out["runs"], out["finished"]), (4, False))
        self.assertLessEqual({"ModB", "ModG"}, set(out["minimal_mods"]))

    def test_pinned_mods_stay(self):
        out = self.bisect({"FAKE_NEEDS": "ModF.txt"}, max_runs=30, keep=["ModC"])
        self.assertEqual(out["minimal_mods"], ["ModC", "ModF"])
        with self.assertRaisesRegex(view.ViewError, "Typo"):
            self.bisect({}, keep=["Typo"])

    def test_a_case_that_passes(self):
        out = self.bisect({})
        self.assertEqual((out["status"], out["runs"]), ("not-failing", 1))

    def test_from_the_command_line(self):
        self.cases({"id": "t", "seconds": 1, "env": {"FAKE_NEEDS": "ModF.txt"}, "checks": PASSING}, {"id": "u", "seconds": 1})
        self.assertEqual(self.nvts("run", "--case", "t")[0], 1)
        folder = self.path("artifacts/runs", os.listdir(self.path("artifacts/runs"))[0])
        code, text = self.nvts("bisect", "--case", "t", "--from-run", folder, "--max-runs", "30")
        self.assertEqual(code, 0, text)
        self.assertIn("found: 1/8 mods", text)
        self.assertEqual(self.nvts("bisect", "--case", "u", "--from-run", folder)[0], 2)
        self.assertEqual(self.nvts("bisect", "--case", "u")[0], 1)


class CommandTests(SuiteTest):
    def setUp(self):
        super().setUp()
        self.cases({"id": "good", "layer": "L1", "seconds": 1}, {"id": "bad", "layer": "L2", "env": {"FAKE_EXIT": "1"}})

    def summary(self):
        batches = self.path("artifacts/batches")
        return self.read("artifacts/batches", sorted(os.listdir(batches))[-1], "summary.md")

    def test_exit_codes(self):
        self.assertEqual(self.nvts("run", "--case", "good")[0], 0)
        self.assertEqual(self.nvts("run")[0], 1)
        self.assertIn("1/2 passed, 1 failed", self.summary())
        for argv in (["run", "--layer", "L7"], ["run", "--codemod", self.path("none")], ["replay", self.path("none")],
                     ["record", "--name", "x", "--save", "none"], ["view", "--profile-dir", self.path("none")]):
            self.assertEqual(self.nvts(*argv)[0], 2, argv)
        with run_lock(self.cfg):
            self.make_config(lock_timeout=0)
            code, text = self.nvts("run", "--case", "good")
        self.assertEqual(code, 3)
        self.assertIn(f"pid {os.getpid()}", text)

    def test_a_named_config_file_must_exist(self):
        with self.assertRaisesRegex(config.ConfigError, "cannot read"):
            config.load_config(self.path("nowhere.json"))
        for wrong in ({"engin_dir": "x"}, {"retries": "2"}, {"launcher": "nice"}, {"extra_env": {"A": 1}}):
            self.write("wrong.json", json.dumps(wrong))
            with self.assertRaises(config.ConfigError, msg=str(wrong)):
                config.load_config(self.path("wrong.json"))

    def test_where_settings_come_from(self):
        os.environ["NVTS_ENGINE_DIR"] = self.path("from-env")
        os.environ["NVTS_TMP_DIR"] = self.path("from-env")
        self.write("repo/nvts.json", '{"tmp_dir": "mine", "retries": 5}')
        cfg = config.load_config(self.write("sub/more.json", '{"retries": 7}'), {"data_dir": self.path("cli")})
        self.assertEqual(cfg.engine_dir, self.path("from-env"))
        self.assertEqual(cfg.tmp_dir, self.path("repo/mine"))  # beside its own file
        self.assertEqual((cfg.retries, cfg.data_dir), (7, self.path("cli")))

    def test_a_second_try_is_called_flaky(self):
        self.make_config(retries=1)
        self.cases({"id": "t", "seconds": 1, "env": {"FAKE_ONCE": self.path("tried")}, "checks": PASSING})
        code, text = self.nvts("run")
        self.assertEqual(code, 0)
        self.assertIn("pass (flaky)", text)
        self.assertIn("1 flaky", self.summary())
        self.assertIn("failed first in", self.summary())

    def test_without_mods(self):
        code, text = self.nvts("run", "--no-mods", "--case", "good")
        self.assertEqual(code, 0, text)
        self.assertFalse(os.path.exists(self.cfg.view_dir))

    def test_an_added_code_mod(self):
        self.assertEqual(self.nvts("run", "--case", "good", "--codemod", self.codemod())[0], 0)
        run = os.listdir(self.path("artifacts/runs"))[0]
        self.assertIn("extra=1", self.read("artifacts/runs", run, "home/codemods.ini"))

    def test_check(self):
        with mock.patch("nvts.cli._tool_check", return_value=(True, "")):
            code, text = self.nvts("check")
            self.assertEqual(code, 1)
            self.assertIn("FAIL  fnvtool", text)
            self.write("engine/fnvtool")
            code, text = self.nvts("check")
        self.assertEqual(code, 0, text)
        self.assertIn("nvforever 0.0.0-fake", text)
        self.assertIn("2 in " + self.cfg.cases_dir, text)

    def test_list_and_view(self):
        self.assertIn("1 case(s)", self.nvts("list", "--layer", "l1")[1])
        self.assertIn("built", self.nvts("view")[1])
        self.assertIn("reused", self.nvts("view")[1])

    def test_prune_keeps_the_newest(self):
        for i in range(4):
            os.utime(os.path.dirname(self.write(f"artifacts/runs/r{i}/x")), (i, i))
        self.write("artifacts/notes.txt", "mine")
        view.build_view(self.cfg, dest=self.cfg.view_dir + "-bisect")
        self.write("view/keep.txt")
        self.assertEqual(self.nvts("prune", "--keep-runs", "2")[0], 0)
        self.assertEqual(sorted(os.listdir(self.path("artifacts/runs"))), ["r2", "r3"])
        self.assertEqual([os.path.exists(self.path(p)) for p in ("artifacts/notes.txt", "view/keep.txt", "view-bisect")],
                         [True, True, False])


class StorageTests(SuiteTest):
    def test_one_run_at_a_time(self):
        with run_lock(self.cfg):
            with self.assertRaises(EngineBusy):
                with run_lock(self.cfg, timeout=0):
                    self.fail("two runs at once")
        with run_lock(self.cfg, timeout=0):
            pass

    def test_required_mount(self):
        self.assertTrue(storage.is_under(self.path("disk/a"), self.path("disk")))
        self.assertFalse(storage.is_under(self.path("disk2/a"), self.path("disk")))
        self.cfg.required_mount = self.path("tmp")  # a plain folder: the disk is not there
        with self.assertRaisesRegex(storage.StorageError, "not mounted"):
            storage.ensure_storage(self.cfg)
        with mock.patch.object(storage.os.path, "ismount", return_value=True):
            with self.assertRaisesRegex(storage.StorageError, "artifacts dir"):
                storage.ensure_storage(self.cfg)


if __name__ == "__main__":
    unittest.main()
