"""Case files, checks and pictures: a mistake must be reported, never pass quietly."""
import json
import struct
import types
import unittest
import zlib
from unittest import mock

from common import SuiteTest
from nvts import cases, checks, image
from nvts.config import Config

T = "2026-12-23T00:29:42.803920Z "
CLEAN = f"{T} INFO nvforever: run finished after 20.1s (59.9 per second)\n{T} INFO x: the game exited normally\n"


def png(width, height, pixel, colour=2, filters=(0,)):
    """A PNG of pixel(x, y); the rows use the given filters in turn."""
    size = {0: 1, 2: 3, 4: 2, 6: 4}[colour]
    raw, up = bytearray(), bytes(width * size)
    for y in range(height):
        row = b"".join(bytes(pixel(x, y)) for x in range(width))
        kind = filters[y % len(filters)]
        raw.append(kind)
        for i, value in enumerate(row):
            a, b, c = (row[i - size], up[i], up[i - size]) if i >= size else (0, up[i], 0)
            p = a + b - c
            paeth = min((abs(p - a), 0, a), (abs(p - b), 1, b), (abs(p - c), 2, c))[2]
            raw.append((value - (0, a, b, (a + b) // 2, paeth)[kind]) % 256)
        up = row
    out = b"\x89PNG\r\n\x1a\n"
    head = struct.pack(">IIBBBBB", width, height, 8, colour, 0, 0, 0)
    for tag, body in ((b"IHDR", head), (b"IDAT", zlib.compress(bytes(raw))), (b"IEND", b"")):
        out += struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))
    return out


class CheckTests(SuiteTest):
    def check(self, spec, log=CLEAN, stdout="", shots=None, code=0):
        result = types.SimpleNamespace(
            engine_log=self.write("run/engine.log", log) if log is not None else None,
            stdout=self.write("run/stdout.log", stdout), exit_code=code, timed_out=False,
            run_dir=self.path("run"), home=self.path("run/home"), shots=shots or {},
        )
        return checks.parse(spec).evaluate(checks.Evidence.of(self.cfg, result))

    def passes(self, spec, *args, **kwargs):
        ok, detail = self.check(spec, *args, **kwargs)
        self.assertIs(ok, True, detail)

    def fails(self, spec, *args, **kwargs):
        ok, detail = self.check(spec, *args, **kwargs)
        self.assertIs(ok, False, detail)
        self.assertTrue(detail)
        return detail

    def test_no_log_is_no_evidence(self):
        for spec in ("no_errors", "no_warnings", "no_script_errors", "exited_normally", "ran", "log_not_re:x", "fps_min:1"):
            self.assertIn("no engine log", self.fails(spec, log=None))
        self.assertIn("no engine log", self.fails("no_panic", log=None))

    def test_only_the_level_column_makes_an_error(self):
        self.passes("no_errors", CLEAN + f"{T} WARN net: retry after ERROR reply\n")
        self.fails("no_errors", CLEAN + f"{T}ERROR nif: broken\n")
        self.fails("no_errors", CLEAN + f"\x1b[2m{T.strip()}\x1b[0m \x1b[31mERROR\x1b[0m nif: broken\n")
        self.fails("no_warnings", CLEAN + f"{T} WARN nif: odd\n")

    def test_a_code_mod_that_died_is_a_script_error(self):
        """The engine switches it off and plays on, so nothing else shows it."""
        for text in (
            "gameplay stopped after 10000000 fuel: all fuel consumed",
            "audio-decide fault (index out of range); disabling audio callbacks",
        ):
            line = f"{T}ERROR fnv_codemod::runtime: codemod[dustrunner]: {text}\n"
            self.assertIn("dustrunner", self.fails("no_script_errors", CLEAN + line))
            self.fails("script_errors_max:0", CLEAN + line)
            self.passes("script_errors_max:1", CLEAN + line)
        self.fails("no_script_errors", CLEAN + f"{T} WARN x: script error in MyQuest\n")
        self.fails("no_script_errors", CLEAN + f'{T} WARN x: codemod[a]: runtime error: [string "main.luau"]:573: attempt to index nil\n')
        self.passes("no_script_errors", CLEAN + f"{T} INFO x: codemod[a]: ready\n{T}ERROR nif: broken\n")

    def test_panics_are_found_wherever_they_land(self):
        text = "thread 'main' panicked at src/main.rs:1:\nboom\n"
        self.fails("no_panic", CLEAN + text)
        self.assertIn("src/main.rs", self.fails("no_panic", stdout=text))
        self.passes("no_panic")
        self.write("run/home/logs/crash-1.txt", "boom")
        self.fails("no_panic")

    def test_numbers_from_the_log(self):
        log = CLEAN + "status travelled=12m\nstatus travelled=80m\n"
        self.passes(r"log_peak:travelled=(\d+)m >= 50", log)
        self.passes(r"log_peak:travelled=(\d+)m <= 80", log)
        self.assertIn("largest of 2: 80", self.fails(r"log_peak:travelled=(\d+)m >= 100", log))
        self.fails(r"log_peak:travelled=(\d+)m <= 50", log)
        self.fails(r"log_peak:travelled=(\d+)m <= 50")  # nothing measured is not "small"
        self.passes("fps_min:59")
        self.fails("fps_min:60")

    def test_regular_expressions(self):
        self.passes("log_re:^2026.*exited normally$")
        self.fails("log_not_re:exited")
        self.passes("stdout_re:hello", stdout="hello")
        self.fails("stdout_not_re:hello", stdout="hello")

    def test_screenshots(self):
        plain = {"a.png": self.write("a.png", png(16, 16, lambda x, y: (0, 0, 0)))}
        busy = {"a.png": self.write("b.png", png(16, 16, lambda x, y: (x * 16, y * 16, 0)))}
        self.passes("not_blank:a.png", shots=busy)
        self.assertIn("100.0%", self.fails("not_blank:a.png", shots=plain))
        # The engine's own figure counts when there is one: it leaves the HUD out.
        line = f"{T} INFO x: test aid: C:\\shots\\a.png: 99.5 % of the view is one colour\n"
        self.fails("not_blank:a.png", CLEAN + line, shots=busy)
        self.passes("not_blank:a.png;max=99.9", CLEAN + line, shots=busy)
        self.passes("shot:a.png", shots=busy)
        self.fails("shot:a.png", shots={"a.png": self.path("absent.png")})
        self.fails("shot:a.png", shots={"a.png": self.write("empty.png")})

    def test_golden(self):
        shots = {"a.png": self.write("a.png", png(8, 8, lambda x, y: (100, 100, 100)))}
        self.assertIsNone(self.check("golden:a.png=ref.png", shots=shots)[0])  # not captured yet
        self.write("golden/ref.png", png(8, 8, lambda x, y: (110, 100, 100)))
        self.passes("golden:a.png=ref.png", shots=shots)
        self.fails("golden:a.png=ref.png;rmse=0.001", shots=shots)
        self.write("golden/ref.png", png(9, 8, lambda x, y: (100, 100, 100)))
        self.assertIn("sizes differ", self.fails("golden:a.png=ref.png", shots=shots))
        self.write("golden/ref.png", "not a picture")
        self.fails("golden:a.png=ref.png", shots=shots)

    def test_mistyped_checks_are_refused(self):
        for spec in (
            "", "no_error", "exit_okay", "shot", "shot:", "log_re:(", "fps_min:fast", "fps_min:-1", "script_errors_max:x",
            "golden:a.png", "golden:a.png=b.png;rmsd=1", "not_blank:a.png;min=3", "log_peak:x >= 3", "log_peak:(x) > 3", 7,
        ):
            with self.assertRaises(checks.CheckError, msg=repr(spec)):
                checks.parse(spec)


class PictureTests(SuiteTest):
    def test_png_reader(self):
        def pixel(size):
            return lambda x, y: tuple((x * 37 + y * 91 + c * 53) % 256 for c in range(size))

        for colour, size in ((0, 1), (2, 3), (4, 2), (6, 4)):
            path = self.write("x.png", png(7, 10, pixel(size), colour, filters=(0, 1, 2, 3, 4)))
            want = b"".join(bytes(pixel(size)(x, y)) for y in range(10) for x in range(7))
            self.assertEqual(image.read_png(path), (7, 10, size, want))
        for bad in (b"", b"not a png", png(4, 4, pixel(3))[:60]):
            with self.assertRaises(image.ImageError):
                image.read_png(self.write("bad.png", bad))

    def test_difference_without_imagemagick(self):
        black = self.write("black.png", png(4, 4, lambda x, y: (0, 0, 0)))
        red = self.write("red.png", png(4, 4, lambda x, y: (255, 0, 0, 9), colour=6))
        with mock.patch.object(image.shutil, "which", return_value=None):
            self.assertEqual(image.rmse(black, black), 0)
            self.assertAlmostEqual(image.rmse(black, red), (1 / 3) ** 0.5)  # alpha does not count


class CaseTests(SuiteTest):
    def load(self, **changes):
        self.cases({"id": "a", **changes})
        return cases.load_cases(self.cfg)[0]

    def test_the_cases_of_this_suite(self):
        found = cases.load_cases(Config())
        self.assertGreaterEqual({c["layer"] for c in found}, {"L0", "L1", "L2", "L3", "vehicle"})

    def test_mistakes_are_refused_when_loading(self):
        for changes in (
            {"check": ["exit_ok"]}, {"checks": ["exit_okay"]}, {"checks": ["log_re:("]}, {"checks": "exit_ok"},
            {"id": ""}, {"id": "../x"}, {"world": "veiw"}, {"seconds": "20"}, {"seconds": True}, {"args": "--play"},
            {"aids": {"PLAY_TEST": "1"}}, {"checks": ["shot:b.png"], "shots": ["1:a.png"]}, {"shots": ["a.png"]},
            {"shots": ["1:../a.png"]}, {"shots": ["1:a.png", "2:a.png"]}, {"shots": ["30:a.png"], "seconds": 20},
            {"console": [{"t": 5, "line": "a;b"}]}, {"console": [{"t": 5}]}, {"console": [{"t": 25, "line": "a"}], "seconds": 20},
            {"console": [{"t": 5, "line": "a"}], "aids": {"NVF_PLAY_TEST_CONSOLE": "5:b"}}, {"requires_plugins": [3]},
        ):
            with self.assertRaises(cases.CaseError, msg=str(changes)):
                self.load(**changes)
        self.write("cases/test.json", "{")
        with self.assertRaisesRegex(cases.CaseError, "not valid JSON"):
            cases.load_cases(self.cfg)
        self.cases({"id": "a"}, {"id": "a"})
        with self.assertRaisesRegex(cases.CaseError, "duplicate"):
            cases.load_cases(self.cfg)

    def test_choosing_cases(self):
        self.cases({"id": "a", "layer": "L1"}, {"id": "b", "layer": "L2"}, {"id": "c", "layer": "L2"})

        def ids(**choice):
            return [c["id"] for c in cases.load_cases(self.cfg, **choice)]

        self.assertEqual(ids(), ["a", "b", "c"])
        self.assertEqual(ids(layers=["l2"]), ["b", "c"])
        self.assertEqual(ids(only=["a,c"]), ["a", "c"])
        for choice in ({"only": ["a", "typo"]}, {"layers": ["L9"]}):
            with self.assertRaises(cases.CaseError):
                ids(**choice)
        code, text = self.nvts("run", "--case", "typo")
        self.assertEqual((code, "typo" in text), (2, True))

    def test_console_lines_close_the_console_again(self):
        lines = [{"t": 8, "line": "Late 1 2"}, {"t": 2.5, "line": "tgm"}]
        self.assertEqual(cases.console_aid(lines), "2.5:tgm;2.5:close;8:Late 1 2;8:close")

    def test_shots_may_be_objects(self):
        case = self.load(shots=[{"t": 3, "name": "a.png"}, "4"], checks=["shot:a.png", "shot:shot-4s.png"])
        self.assertEqual(json.dumps(case["shots"][0]), '{"t": 3, "name": "a.png"}')


if __name__ == "__main__":
    unittest.main()
