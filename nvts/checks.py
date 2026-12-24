"""Pass/fail checks over an engine run's log and screenshots.

A check is a string: ``name`` or ``name:argument``. ``parse`` rejects a bad one
when the case file is loaded, so a typo costs a second and not a whole batch.
Checks that read the engine log fail when there is no log: a run that left no
evidence has not shown anything.
"""
from __future__ import annotations

import glob
import os
import re
from dataclasses import dataclass, field
from typing import Callable

from . import image
from .config import Config

# "2026-12-23T00:29:42.803920Z  INFO target: message". Only the level column
# counts, so a message that merely contains the word ERROR is not an error.
LEVEL_RE = re.compile(r"^(?:\x1b\[[0-9;]*m)*\S+Z?(?:\x1b\[[0-9;]*m)*\s+(?:\x1b\[[0-9;]*m)*(ERROR|WARN)\b")
PANIC_RE = re.compile(r"panicked at |^thread '.*' panicked", re.MULTILINE)
EXIT_OK_RE = re.compile(r"the game exited normally|exit: tail done, code 0\b")
RUN_RE = re.compile(r"run finished after ([0-9.]+)s\b.*?\(([0-9.]+) per second\)")
SCRIPTS_RE = re.compile(r"scripts: (\d+) frames.*?unhandled calls (\d+), stubbed (\d+)")
# A mistake in a code mod's own script is only a warning: that call is lost, the mod goes on.
SCRIPT_ERROR_RE = re.compile(
    r"\bscript error in |\berror in script\b|\bcodemod\[[^\]]+\]: (?:runtime error|init failed)\b", re.IGNORECASE
)
# A code mod that fails is switched off and the game plays on, so the run still exits 0.
CODEMOD_RE = re.compile(r"\bcodemod\[[^\]]+\]")
PEAK_RE = re.compile(r"(.+?)\s*(>=|<=)\s*(-?[0-9.]+)")
FLATNESS_RE = re.compile(r"test aid: (.+?): ([0-9.]+) % of the view is one colour")

CONSOLE_RE = re.compile(r"test aid NVF_PLAY_TEST_CONSOLE: (.+?)(?: \((\d+\.\d+) s late: [^)]*\))?$", re.MULTILINE)
# Checks for something to have happened, which a run that was too slow says nothing about.
WAITING = {"log_re", "log_peak", "shot", "not_blank", "golden", "file"}
LATE_S = 2.0

DEFAULT_CHECKS = ["exit_ok", "no_errors", "no_panic", "exited_normally"]
DEFAULT_GOLDEN_RMSE = 0.05
DEFAULT_BLANK_PERCENT = 98.0


class CheckError(ValueError):
    pass


@dataclass
class Evidence:
    """What a check may look at."""

    cfg: Config
    result: object
    log: str
    stdout: str
    has_log: bool
    crash_reports: list[str] = field(default_factory=list)

    @classmethod
    def of(cls, cfg: Config, result) -> "Evidence":
        log, stdout = _read(result.engine_log), _read(result.stdout)
        home = getattr(result, "home", None)
        crashes = sorted(glob.glob(os.path.join(glob.escape(home), "logs", "crash-*.txt"))) if home else []
        return cls(cfg, result, log, stdout, bool(log), crashes)

    def lines(self, level: str) -> list[str]:
        return [l for l in self.log.splitlines() if (m := LEVEL_RE.match(l)) and m.group(1) == level]

    def script_errors(self) -> list[str]:
        broken = {l for l in self.lines("ERROR") if CODEMOD_RE.search(l)}
        return [l for l in self.log.splitlines() if l in broken or SCRIPT_ERROR_RE.search(l)]


@dataclass(frozen=True)
class Check:
    spec: str
    run: Callable[[Evidence], tuple[bool | None, str]]
    needs_log: bool = True

    def evaluate(self, ev: Evidence) -> tuple[bool | None, str]:
        if self.needs_log and not ev.has_log:
            return False, "the run left no engine log"
        return self.run(ev)


def _read(path: str | None) -> str:
    if path and os.path.isfile(path):
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    return ""


def _none_of(lines: list[str], what: str) -> tuple[bool, str]:
    return (not lines), (f"{len(lines)} {what} line(s): {lines[0][:160]}" if lines else "")


def _exit_ok(ev: Evidence):
    if ev.result.timed_out:
        return False, "timed out"
    code = ev.result.exit_code
    return code == 0, "" if code == 0 else f"exit code {code}"


def _no_panic(ev: Evidence):
    # The panic is in the run log, on stderr and in a crash report; a crash
    # early enough reaches only one of them.
    if ev.crash_reports:
        return False, f"crash report {ev.crash_reports[0]}"
    hit = PANIC_RE.search(ev.log) or PANIC_RE.search(ev.stdout)
    if hit:
        text = hit.string[hit.start() :].splitlines()[0]
        return False, text[:160]
    return (True, "") if ev.has_log or ev.stdout else (False, "the run left no engine log")


def _found(pattern: re.Pattern, what: str):
    def run(ev: Evidence):
        ok = bool(pattern.search(ev.log))
        return ok, "" if ok else what

    return run


def _exists(path: str) -> tuple[bool, str]:
    ok = os.path.isfile(path) and os.path.getsize(path) > 0
    return ok, "" if ok else f"missing {path}"


def _shot_path(ev: Evidence, shot: str) -> tuple[str | None, str]:
    path = ev.result.shots.get(shot)
    if not path:
        return None, f"{shot} was not requested by the case"
    ok, detail = _exists(path)
    return (path, "") if ok else (None, detail)


def _number(text: str, spec: str, lowest: float = 0.0) -> float:
    try:
        value = float(text)
    except ValueError:
        value = float("nan")
    if not value >= lowest:
        raise CheckError(f"{spec}: {text!r} is not a number of at least {lowest:g}")
    return value


def _options(parts: list[str], allowed: str, spec: str) -> str | None:
    value = None
    for part in filter(None, (p.strip() for p in parts)):
        key, sep, text = part.partition("=")
        if key.strip() != allowed or not sep:
            raise CheckError(f"{spec}: unknown option {part!r} (only {allowed}=<number>)")
        value = text.strip()
    return value


def _parse_shot(arg: str, spec: str) -> Check:
    def run(ev: Evidence):
        path, detail = _shot_path(ev, arg)
        return bool(path), detail

    return Check(spec, run, needs_log=False)


def _parse_not_blank(arg: str, spec: str) -> Check:
    shot, *opts = arg.split(";")
    shot = shot.strip()
    text = _options(opts, "max", spec)
    limit = _number(text, spec) if text else DEFAULT_BLANK_PERCENT

    def run(ev: Evidence):
        path, detail = _shot_path(ev, shot)
        if not path:
            return False, detail
        # The engine measures the view without the HUD when it can.
        share = None
        for m in FLATNESS_RE.finditer(ev.log):
            if re.split(r"[\\/]", m.group(1))[-1] == shot:
                share = float(m.group(2))
        try:
            share = image.one_colour_share(path) if share is None else share
        except (image.ImageError, OSError) as exc:
            return False, str(exc)
        return share <= limit, f"{share:.1f}% of the picture is one colour (limit {limit:g}%)"

    return Check(spec, run, needs_log=False)


def _parse_file(arg: str, spec: str) -> Check:
    def run(ev: Evidence):
        path = arg.replace("{run_dir}", ev.result.run_dir)
        return _exists(path if os.path.isabs(path) else os.path.join(ev.result.run_dir, path))

    return Check(spec, run, needs_log=False)


def _regex(source: str, wanted: bool):
    def parse_it(arg: str, spec: str) -> Check:
        try:
            pattern = re.compile(arg, re.MULTILINE)
        except re.error as exc:
            raise CheckError(f"{spec}: bad regular expression: {exc}") from exc

        def run(ev: Evidence):
            hit = pattern.search(getattr(ev, source))
            if wanted:
                return bool(hit), "" if hit else f"no match for {arg} in {source}"
            return not hit, f"matched {arg}: {hit.group(0)[:120]}" if hit else ""

        return Check(spec, run, needs_log=source == "log")

    return parse_it


def _parse_peak(arg: str, spec: str) -> Check:
    m = PEAK_RE.fullmatch(arg.strip())
    try:
        pattern = re.compile(m.group(1), re.MULTILINE) if m else None
    except re.error as exc:
        raise CheckError(f"{spec}: bad regular expression: {exc}") from exc
    if not pattern or pattern.groups != 1:
        raise CheckError(f"{spec}: expected log_peak:<regular expression with one group> >= <number>, or <=")
    least, limit = m.group(2) == ">=", _number(m.group(3), spec, lowest=float("-inf"))

    def run(ev: Evidence):
        found = pattern.findall(ev.log)
        try:
            peak = max(map(float, found))
        except ValueError:
            return False, f"no number for {pattern.pattern} in log"
        ok = peak >= limit if least else peak <= limit
        return ok, f"largest of {len(found)}: {peak:g}, want {m.group(2)} {limit:g}"

    return Check(spec, run)


def _parse_script_errors(arg: str, spec: str) -> Check:
    limit = int(_number(arg, spec))

    def run(ev: Evidence):
        hits = ev.script_errors()
        first = f": {hits[0][:160]}" if len(hits) > limit else ""
        return len(hits) <= limit, f"{len(hits)} script-error line(s), limit {limit}{first}"

    return Check(spec, run)


def _parse_fps(arg: str, spec: str) -> Check:
    limit = _number(arg, spec)

    def run(ev: Evidence):
        m = RUN_RE.search(ev.log)
        if not m:
            return False, "no fps figure in the run summary"
        fps = float(m.group(2))
        return fps >= limit, f"{fps:.1f} fps, want >= {limit:g}"

    return Check(spec, run)


def _parse_golden(arg: str, spec: str) -> Check:
    pair, *opts = arg.split(";")
    shot, sep, ref = (p.strip() for p in pair.partition("="))
    if not (shot and sep and ref):
        raise CheckError(f"{spec}: expected golden:<shot>=<reference>[;rmse=<limit>]")
    text = _options(opts, "rmse", spec)
    limit = _number(text, spec) if text else DEFAULT_GOLDEN_RMSE

    def run(ev: Evidence):
        path, detail = _shot_path(ev, shot)
        if not path:
            return False, detail
        ref_path = ref if os.path.isabs(ref) else os.path.join(ev.cfg.golden_dir, ref)
        if not os.path.isfile(ref_path):
            return None, f"golden {ref_path} not captured yet"
        try:
            value = image.rmse(path, ref_path)
        except (image.ImageError, OSError) as exc:
            return False, f"cannot compare with {ref_path}: {exc}"
        return value <= limit, f"RMSE {value:.4f} (limit {limit:g})"

    return Check(spec, run, needs_log=False)


PLAIN: dict[str, Check] = {
    c.spec: c
    for c in (
        Check("exit_ok", _exit_ok, needs_log=False),
        Check("no_errors", lambda ev: _none_of(ev.lines("ERROR"), "ERROR")),
        Check("no_warnings", lambda ev: _none_of(ev.lines("WARN"), "WARN")),
        Check("no_panic", _no_panic, needs_log=False),
        Check("no_script_errors", lambda ev: _none_of(ev.script_errors(), "script-error")),
        Check("exited_normally", _found(EXIT_OK_RE, "no clean-exit line")),
        Check("ran", _found(RUN_RE, "no run-summary line")),
    )
}
WITH_ARGUMENT: dict[str, Callable[[str, str], Check]] = {
    "shot": _parse_shot,
    "not_blank": _parse_not_blank,
    "file": _parse_file,
    "log_re": _regex("log", True),
    "log_not_re": _regex("log", False),
    "log_peak": _parse_peak,
    "stdout_re": _regex("stdout", True),
    "stdout_not_re": _regex("stdout", False),
    "script_errors_max": _parse_script_errors,
    "fps_min": _parse_fps,
    "golden": _parse_golden,
}


def parse(spec: str) -> Check:
    """The check a string names; CheckError says what is wrong with a bad one."""
    if not isinstance(spec, str) or not spec.strip():
        raise CheckError(f"{spec!r}: a check must be a non-empty string")
    spec = spec.strip()
    if spec in PLAIN:
        return PLAIN[spec]
    name, sep, arg = spec.partition(":")
    if name in WITH_ARGUMENT:
        if not sep or not arg.strip():
            raise CheckError(f"{spec}: {name} needs an argument ({name}:<...>)")
        return WITH_ARGUMENT[name](arg if name.endswith("_re") else arg.strip(), spec)
    known = ", ".join([*PLAIN, *(f"{n}:" for n in WITH_ARGUMENT)])
    raise CheckError(f"unknown check {spec!r} (known: {known})")


def waits(spec: str) -> bool:
    return spec.partition(":")[0] in WAITING


def _late(case: dict, log: str) -> str | None:
    """Console lines that came late or never: the case's own timetable did not hold."""
    want = [str(entry["line"]) for entry in case.get("console") or []]
    ran = {m.group(1).strip(): float(m.group(2) or 0) for m in CONSOLE_RE.finditer(log)}
    never = [line for line in want if line.strip() not in ran]
    if never and ran:
        return f"the run ended before {never[0]!r}"
    late = max(((ran[l.strip()], l) for l in want if l.strip() in ran), default=(0.0, ""))
    return f"{late[1]!r} came {late[0]:.0f} s late" if late[0] > LATE_S else None


def shots_named(spec: str) -> str | None:
    """The screenshot a check needs, so a case can be checked for asking for it."""
    name, _, arg = spec.strip().partition(":")
    if name in ("shot", "not_blank", "golden"):
        return re.split(r"[;=]", arg)[0].strip()
    return None


def profile_hash_of(cfg: Config) -> str | None:
    from .view import ViewError, profile_hash

    try:
        return profile_hash(cfg)
    except (ViewError, OSError):
        return None


def evaluate(cfg: Config, case: dict, result) -> None:
    ev = Evidence.of(cfg, result)
    meta = result.meta

    m = RUN_RE.search(ev.log)
    if m:
        meta["run_seconds"], meta["fps"] = float(m.group(1)), float(m.group(2))
    m = SCRIPTS_RE.search(ev.log)
    if m:
        meta["script_frames"], meta["unhandled_calls"], meta["stubbed_calls"] = map(int, m.groups())
    errors = ev.lines("ERROR")
    meta["warnings"] = len(ev.lines("WARN"))
    meta["errors"] = len(errors)
    meta["error_lines"] = errors[:20]
    meta["script_errors"] = len(ev.script_errors())
    meta["crash_reports"] = ev.crash_reports
    meta["log_bytes"] = len(ev.log)
    if late := _late(case, ev.log):
        meta["late"] = late

    from .engine import CheckResult

    for spec in case.get("checks") or DEFAULT_CHECKS:
        ok, detail = parse(spec).evaluate(ev)
        result.checks.append(CheckResult(spec, ok, detail))
