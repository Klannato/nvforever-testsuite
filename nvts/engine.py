"""Launching the engine: isolated homes, test aids, logs and results."""
from __future__ import annotations

import functools
import json
import os
import re
import shutil
import signal
import subprocess
import time
import tomllib
from dataclasses import asdict, dataclass, field

from . import cases as cases_mod
from . import cells, checks
from .config import Config
from .lock import EngineBusy, run_lock
from .storage import remove_tree
from .view import MO2_HEADER, ensure_view

__all__ = ["CheckResult", "EngineBusy", "RunResult", "run_case", "run_lock"]

SHOTS_DIR = "shots"
# One variable of the environment: Linux refuses more than 128 KiB, Windows
# more than 32,767 characters.
MAX_ENV_CHARS = 32_000 if os.name == "nt" else 120_000
REFUSED_RE = re.compile(r" WARN \S+: (NVF_PLAY_TEST_[A-Z_]+): (.+)$", re.MULTILINE)


class CodeModError(RuntimeError):
    pass


@dataclass
class CheckResult:
    name: str
    ok: bool | None  # None = skipped
    detail: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class RunResult:
    case_id: str
    layer: str
    run_dir: str
    home: str
    started: str
    duration: float
    exit_code: int | None
    timed_out: bool
    engine_log: str | None
    stdout: str
    shots: dict[str, str] = field(default_factory=dict)
    checks: list[CheckResult] = field(default_factory=list)
    meta: dict = field(default_factory=dict)
    # pass, fail, skip, error (the engine never ran) or inconclusive (too slow to show anything)
    status: str = "error"
    error: str | None = None
    # Earlier failed attempts of the same case, oldest first.
    failed_attempts: list[str] = field(default_factory=list)

    @property
    def flaky(self) -> bool:
        return self.status == "pass" and bool(self.failed_attempts)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["flaky"] = self.flaky
        return d

    def failed(self) -> list[CheckResult]:
        return [c for c in self.checks if c.ok is False]

    def skipped(self) -> list[CheckResult]:
        return [c for c in self.checks if c.ok is None]

    def finish(self) -> None:
        """Set the status from the checks and write result.json."""
        if self.status != "skip":
            self.status = "error" if self.error else ("fail" if self.failed() else "pass")
            if self.status == "fail" and self.meta.get("late") and all(checks.waits(c.name) for c in self.failed()):
                self.status = "inconclusive"
        self.save()

    def save(self) -> None:
        with open(os.path.join(self.run_dir, "result.json"), "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, indent=2)

    def describe(self) -> str:
        bits = [f"{self.case_id}: {'pass (flaky)' if self.flaky else self.status}"]
        if self.exit_code is not None:
            bits.append(f"exit={self.exit_code}")
        if self.timed_out:
            bits.append("TIMEOUT")
        bad = ", ".join(f"{c.name}: {c.detail}" for c in self.failed())
        if bad:
            bits.append(bad)
        if self.status == "inconclusive":
            bits.append(f"too slow to tell: {self.meta['late']}")
        if self.error:
            bits.append(self.error)
        return " | ".join(bits)


# --- the throwaway home ----------------------------------------------------


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def ini_section(text: str, section: str) -> dict[str, str]:
    """The keys of one ``[section]``; the last value wins, as the engine reads it."""
    out: dict[str, str] = {}
    inside = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("["):
            inside = line == f"[{section}]"
        elif inside and "=" in line and not line.startswith(("#", ";")):
            key, _, value = line.partition("=")
            out[key.strip()] = value.strip()
    return out


def ini_set(text: str, section: str, key: str, value: str) -> str:
    """``text`` with one key set; every other line stays as it is."""
    lines = text.splitlines()
    heads = [i for i, l in enumerate(lines) if l.strip() == f"[{section}]"]
    if not heads:
        return "\n".join([*lines, *([""] if lines else []), f"[{section}]", f"{key}={value}"]) + "\n"
    start = heads[-1] + 1
    end = next((i for i in range(start, len(lines)) if lines[i].strip().startswith("[")), len(lines))
    for i in range(end - 1, start - 1, -1):
        if "=" in lines[i] and lines[i].partition("=")[0].strip() == key:
            lines[i] = f"{key}={value}"
            break
    else:
        while end > start and not lines[end - 1].strip():
            end -= 1
        lines.insert(end, f"{key}={value}")
    return "\n".join(lines) + "\n"


def read_codemod(folder: str) -> tuple[str, str]:
    """(id, permission list to approve) of the code mod in ``folder``."""
    path = os.path.join(folder, "codemod.toml")
    try:
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
    except OSError as exc:
        raise CodeModError(f"no code mod at {folder}: {exc.strerror or exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise CodeModError(f"{path}: {exc}") from exc
    mod_id = data.get("id")
    if not isinstance(mod_id, str) or not mod_id:
        raise CodeModError(f"{path}: no id")
    # The engine approves a code mod only when the granted list is exactly
    # the declared set in alphabetical order; any other order is rejected.
    return mod_id, ", ".join(sorted({str(p) for p in data.get("permissions") or []}))


def prepare_home(
    cfg: Config,
    home: str,
    recorder: bool = False,
    codemods: list[str] | None = None,
    live_codemods: bool = True,
    settings: dict[str, dict] | None = None,
) -> dict:
    """A throwaway NVForever home seeded from the live one.

    The live profile, its codemods.ini and its saves are never written; the
    engine gets its own settings, codemods, saves and logs. ``codemods`` are
    folders to add, switched on and approved. ``live_codemods=False`` leaves the
    player's own code mods out (the ``engine`` world). ``settings`` are changes to
    the copy of NVForever.ini, as ``{section: {setting: value}}``.
    """
    for name in ("saves", "logs", "codemods"):
        os.makedirs(os.path.join(home, name), exist_ok=True)
    live = cfg.live_nvforever_home
    if os.path.isfile(os.path.join(live, "NVForever.ini")):
        shutil.copyfile(os.path.join(live, "NVForever.ini"), os.path.join(home, "NVForever.ini"))
    if settings:
        path = os.path.join(home, "NVForever.ini")
        text = _read_text(path)
        for section, values in settings.items():
            for key, value in values.items():
                text = ini_set(text, section, key, str(value))
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    dest_cm = os.path.join(home, "codemods")
    # Copied as text: besides the switches and approvals, codemods.ini holds
    # every mod's own settings under [<mod id>].
    ini = ""
    if live_codemods:
        ini = _read_text(os.path.join(live, "codemods.ini"))
        if os.path.isdir(os.path.join(live, "codemods")):
            shutil.copytree(os.path.join(live, "codemods"), dest_cm, dirs_exist_ok=True)

    add = [(folder, None) for folder in codemods or []]
    if recorder:
        add.append((cfg.recorder_dir, cfg.recorder_permissions or None))
    for folder, permissions in add:
        mod_id, declared = read_codemod(folder)
        target = os.path.join(dest_cm, mod_id)
        if os.path.isdir(target):
            remove_tree(target)
        shutil.copytree(folder, target)
        ini = ini_set(ini, "CodeMods", mod_id, "1")
        ini = ini_set(ini, "CodeModPermissions", mod_id, permissions or declared)
    if recorder:
        ini = ini_set(ini, cfg.recorder_id, "mark_key", cfg.mark_key)
        ini = ini_set(ini, cfg.recorder_id, "stop_key", cfg.stop_key)

    with open(os.path.join(home, "codemods.ini"), "w", encoding="utf-8") as fh:
        fh.write(ini)
    enabled = [k for k, v in ini_section(ini, "CodeMods").items() if v == "1"]
    return {"codemods_enabled": enabled, "codemods_permissions": ini_section(ini, "CodeModPermissions")}


def resolve_save(cfg: Config, value: str) -> str:
    if os.path.isabs(value) and os.path.isfile(value):
        return value
    for name in (value, value + ".nvfsave"):
        path = os.path.join(cfg.live_saves_dir, name)
        if os.path.isfile(path):
            return path
    raise FileNotFoundError(f"no save named {value!r} in {cfg.live_saves_dir}")


# --- the engine process ----------------------------------------------------


def base_env(cfg: Config, home: str) -> dict[str, str]:
    """This process's environment for the engine, without test aids left in the shell."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("NVF_", "NVFOREVER_"))}
    env.update(cfg.extra_env)
    env["NVFOREVER_HOME"] = home
    for name in ("TMPDIR", "TMP", "TEMP"):
        env[name] = cfg.tmp_dir
    return env


def base_command(cfg: Config, view: str | None, profile: str | None = None) -> list[str]:
    cmd = [
        *cfg.launcher, cfg.engine,
        "--esm-schema", os.path.join(cfg.schema_dir, "fnv"),
        "--nif-schema", os.path.join(cfg.schema_dir, "nif"),
        "--data", cfg.data_dir,
    ]
    if view:
        cmd += ["--mo2", view, "--profile", profile or cfg.view_profile_name]
    return cmd


def _stop(proc: subprocess.Popen) -> int | None:
    """End the engine and anything it started (a launcher such as gamescope has children)."""
    if proc.poll() is None:
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=30)
            else:
                os.killpg(proc.pid, signal.SIGKILL)
        except (OSError, subprocess.SubprocessError):
            pass
        if proc.poll() is None:
            proc.kill()
    try:
        return proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        return None


SHADER_CACHE = os.path.join("cache", "pipelines")


def _seed_shaders(cfg: Config, home: str) -> bool:
    """Give a new home the shaders that earlier runs compiled.

    Without them every run spends its first ten seconds or more on the same
    work. The engine checks the files itself and compiles what does not fit.
    """
    kept, wanted = os.path.join(cfg.artifacts_dir, "shader-cache"), os.path.join(home, SHADER_CACHE)
    if not os.path.isdir(kept) or os.path.isdir(wanted):
        return False
    try:
        shutil.copytree(kept, wanted)
        return True
    except (OSError, shutil.Error):
        shutil.rmtree(wanted, ignore_errors=True)
        return False


def _keep_shaders(cfg: Config, home: str, seeded: bool, clean: bool) -> None:
    """Keep what this run compiled; after a run that ended badly, start afresh instead."""
    kept, made = os.path.join(cfg.artifacts_dir, "shader-cache"), os.path.join(home, SHADER_CACHE)
    if not clean:
        if seeded:
            shutil.rmtree(kept, ignore_errors=True)
        return
    if not os.path.isdir(made):
        return
    fresh = f"{kept}.new"
    try:
        shutil.rmtree(fresh, ignore_errors=True)
        shutil.copytree(made, fresh)
        shutil.rmtree(kept, ignore_errors=True)
        os.replace(fresh, kept)
        # One copy is enough: thousands of runs would each hold their own.
        shutil.rmtree(made, ignore_errors=True)
    except (OSError, shutil.Error):
        shutil.rmtree(fresh, ignore_errors=True)


@dataclass
class Launched:
    exit_code: int | None = None
    timed_out: bool = False
    error: str | None = None
    duration: float = 0.0
    log: str | None = None


def launch(cfg: Config, cmd: list[str], env: dict[str, str], cwd: str, home: str, timeout: float) -> Launched:
    """Run the engine under the lock; its output goes to ``<cwd>/stdout.log``.

    EngineBusy is raised when another run keeps the lock. Whatever else ends
    this function (Ctrl-C included), the engine does not outlive it.
    """
    too_long = [k for k, v in env.items() if k.startswith("NVF_") and len(k) + len(v) > MAX_ENV_CHARS]
    if too_long:
        return Launched(error=f"{', '.join(too_long)} is longer than one environment variable may be")
    out = Launched()
    before = set(_logs(home))
    with run_lock(cfg), open(os.path.join(cwd, "stdout.log"), "wb") as stdout:
        seeded = _seed_shaders(cfg, home)
        start = time.monotonic()
        try:
            proc = subprocess.Popen(
                cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=stdout,
                stderr=subprocess.STDOUT, start_new_session=os.name != "nt",
            )
        except OSError as exc:
            out.error = f"launch failed: {exc}"
            return out
        try:
            out.exit_code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            out.timed_out = True
            out.exit_code = _stop(proc)
        finally:
            _stop(proc)
            out.duration = round(time.monotonic() - start, 1)
            _keep_shaders(cfg, home, seeded, clean=out.exit_code == 0 and not out.timed_out)
    fresh = [p for p in _logs(home) if p not in before]
    if fresh:
        out.log = os.path.join(cwd, "engine.log")
        shutil.copy2(fresh[-1], out.log)
    return out


def _logs(home: str) -> list[str]:
    """The engine's run logs, oldest first."""
    folder = os.path.join(home, "logs")
    if not os.path.isdir(folder):
        return []
    return sorted((e.path for e in os.scandir(folder) if e.name.endswith(".log")), key=os.path.getmtime)


def engine_version(cfg: Config) -> str | None:
    """The first line of ``nvforever --version``; None when it does not run."""
    try:
        stamp = os.path.getmtime(cfg.engine)
    except OSError:
        return None
    return _engine_version(tuple(cfg.launcher), cfg.engine, stamp)


@functools.lru_cache(maxsize=8)
def _engine_version(launcher: tuple[str, ...], engine: str, _stamp: float) -> str | None:
    try:
        out = subprocess.run([*launcher, engine, "--version"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    text = (out.stdout or out.stderr).strip()
    return text.splitlines()[0] if out.returncode == 0 and text else None


# --- one case --------------------------------------------------------------


def new_dir(parent: str, name: str) -> str:
    """A folder that did not exist before, so no run reads another run's logs."""
    path, n = os.path.join(parent, name), 1
    while True:
        try:
            os.makedirs(path)
            return path
        except FileExistsError:
            n += 1
            path = os.path.join(parent, f"{name}-{n}")


def view_plugins(cfg: Config, view: str, profile: str | None = None) -> set[str]:
    text = _read_text(os.path.join(view, "profiles", profile or cfg.view_profile_name, "plugins.txt"))
    return {l.lstrip("+*").lower() for l in text.splitlines() if l and l != MO2_HEADER and l[0] not in "#-"}


def missing(cfg: Config, case: dict) -> str | None:
    """Why this machine cannot run the case: something it needs is not there."""
    absent = [p for f in case.get("requires_paths") or [] if not os.path.exists(p := cases_mod.expand(cfg, f))]
    return f"needs {', '.join(absent)}, which is not there" if absent else None


def refused_aids(log: str, aids: dict[str, str]) -> list[str]:
    """The case's test aids that the engine could not read. It drops all of such an aid and goes on."""
    start = log.partition("loading screen down after")[0]
    return [f"{name}: {why.strip()}" for name, why in REFUSED_RE.findall(start) if name in aids]


def run_case(
    cfg: Config,
    case: dict,
    view_dir: str | None = None,
    tag: str | None = None,
    quiet: bool = False,
    codemods: list[str] | None = None,
) -> RunResult:
    """Run one case dict (see cases/*.json) and evaluate its checks.

    ``view_dir`` is the snapshot view to use; None builds or refreshes the
    configured one. ``codemods`` are code mod folders to add to the case's own.
    """
    if case.get("recording"):
        from .replay import replay

        return replay(cfg, case, view_dir, tag, quiet, codemods)
    case_id = str(case.get("id") or "case")
    run_dir = new_dir(
        os.path.join(cfg.artifacts_dir, "runs"), tag or f"{time.strftime('%Y%m%d-%H%M%S')}-{case_id}"
    )
    home = os.path.join(run_dir, "home")
    view = None
    if case.get("world", "view") == "view":
        view = view_dir or ensure_view(cfg).path

    result = RunResult(
        case_id=case_id,
        layer=str(case.get("layer") or ""),
        run_dir=run_dir,
        home=home,
        started=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        duration=0.0,
        exit_code=None,
        timed_out=False,
        engine_log=None,
        stdout=os.path.join(run_dir, "stdout.log"),
        meta={"view": view, "engine_version": engine_version(cfg), "profile_hash": checks.profile_hash_of(cfg)},
    )
    reason = missing(cfg, case)
    need = case.get("requires_plugins") or []
    if need and not reason:
        have = view_plugins(cfg, view, case.get("view_profile")) if view else set()
        absent = [p for p in need if p.lower() not in have]
        if absent:
            reason = f"needs {', '.join(absent)}, which this mod list does not have"
    if reason:
        result.status = "skip"
        result.meta["skip_reason"] = reason
        result.save()
        return result

    folders = [cases_mod.expand(cfg, f, run_dir) for f in case.get("codemods") or []] + list(codemods or [])
    try:
        # The player's own code mods belong to their stack, not to the bare engine.
        result.meta["home"] = prepare_home(
            cfg, home, codemods=folders, live_codemods=bool(view), settings=case.get("ini"))
    except CodeModError as exc:
        result.error = str(exc)
        result.finish()
        return result

    def text(value) -> str:
        return cases_mod.expand(cfg, value, run_dir)

    timed = sorted((cases_mod.shot_entry(s) for s in case.get("shots") or []), key=lambda s: s[0])
    result.shots = {name: os.path.join(run_dir, SHOTS_DIR, name) for _t, name in timed}
    os.makedirs(os.path.join(run_dir, SHOTS_DIR), exist_ok=True)

    aids = {k: text(v) for k, v in (case.get("aids") or {}).items()}
    if timed:
        aids["NVF_PLAY_TEST_SHOTS"] = ",".join(f"{t:g}:{result.shots[name]}" for t, name in timed)
    if case.get("console"):
        aids["NVF_PLAY_TEST_CONSOLE"] = text(cases_mod.console_aid(case["console"]))
    if any(str(c).startswith("not_blank:") for c in case.get("checks") or []):
        aids.setdefault("NVF_PLAY_TEST_SHOT_FLATNESS", "1")

    args = [text(a) for a in case.get("args") or []]
    env = base_env(cfg, home)
    env.update({k: text(v) for k, v in (case.get("env") or {}).items()})
    env.update(aids)
    if "--play" in args:
        # The aids clock is the scripts clock, so times line up with the save's
        # first in-world frame rather than with start-up heavy loading.
        env.setdefault("NVF_PLAY_AIDS_FROM_SCRIPTS", "1")

    profile, extra = case.get("view_profile"), []
    if cells.wanted(case):
        profile, extra = cells.attach(cfg, view, run_dir, args, profile)
    cmd = base_command(cfg, view, profile) + args + extra
    if case.get("load"):
        cmd += ["--load", resolve_save(cfg, text(case["load"]))]
    if not view and not folders and "--version" not in args:
        cmd.append("--no-codemods")
    seconds = case.get("seconds")
    if seconds is None and timed:
        seconds = int(timed[-1][0]) + 10
    if seconds is not None:
        cmd += ["--run-seconds", f"{seconds:g}"]
    timeout = case.get("run_timeout") or (seconds or 60) + cfg.run_timeout_slack
    result.meta.update(cmd=cmd, aids=aids, seconds=seconds, timeout=timeout)

    if not quiet:
        print(f"  run {case_id}: {' '.join(args) or '(main menu)'}", flush=True)
    ran = launch(cfg, cmd, env, run_dir, home, timeout)
    result.exit_code, result.timed_out, result.error = ran.exit_code, ran.timed_out, ran.error
    result.duration, result.engine_log = ran.duration, ran.log
    if not ran.error and (refused := refused_aids(_read_text(ran.log) if ran.log else "", aids)):
        result.error = "the engine refused a test aid, so the case did not do what it says: " + "; ".join(refused)
    if not result.error:
        checks.evaluate(cfg, case, result)
    result.finish()
    return result
