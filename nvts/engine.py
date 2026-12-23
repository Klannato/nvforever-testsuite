"""Launching the engine: isolated homes, test aids, logs and results."""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from dataclasses import asdict

from . import checks
from .config import Config
from .view import ensure_view

SHOTS_DIR = "shots"


class EngineBusy(RuntimeError):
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
    status: str = "error"
    error: str | None = None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["checks"] = [c.to_dict() if isinstance(c, CheckResult) else c for c in self.checks]
        return d

    def failed(self) -> list[CheckResult]:
        return [c for c in self.checks if c.ok is False]

    def describe(self) -> str:
        bits = [f"{self.case_id}: {self.status}"]
        if self.exit_code is not None:
            bits.append(f"exit={self.exit_code}")
        if self.timed_out:
            bits.append("TIMEOUT")
        bad = ", ".join(f"{c.name}: {c.detail}" for c in self.failed())
        if bad:
            bits.append(bad)
        if self.error:
            bits.append(self.error)
        return " | ".join(bits)


@contextlib.contextmanager
def run_lock(cfg: Config, timeout: int = 3600):
    """One engine process at a time (runs are CPU/VRAM heavy)."""
    os.makedirs(cfg.artifacts_dir, exist_ok=True)
    path = os.path.join(cfg.artifacts_dir, "run.lock")
    fh = open(path, "a+")
    deadline = time.time() + timeout
    try:
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.time() > deadline:
                    raise EngineBusy(f"another engine run holds {path}")
                time.sleep(2)
        fh.seek(0)
        fh.truncate()
        fh.write(f"{os.getpid()} {time.strftime('%Y-%m-%dT%H:%M:%S')}\n")
        fh.flush()
        yield
    finally:
        try:
            fcntl.flock(fh, fcntl.LOCK_UN)
        finally:
            fh.close()


def _read_codemods_ini(path: str) -> tuple[list[str], dict[str, str]]:
    enabled: list[str] = []
    perms: dict[str, str] = {}
    section = ""
    if not os.path.isfile(path):
        return enabled, perms
    for raw in open(path, "r", encoding="utf-8", errors="replace"):
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line.strip("[]").strip().lower()
            continue
        if "=" not in line:
            continue
        key, value = (s.strip() for s in line.split("=", 1))
        if section == "codemods" and value.lower() in ("1", "true", "yes", "on"):
            enabled.append(key)
        elif section == "codemodpermissions":
            perms[key] = value
    return enabled, perms


def _toml_permissions(folder: str) -> str:
    """The permission set the code mod declares; the engine approves only exactly these."""
    path = os.path.join(folder, "codemod.toml")
    if not os.path.isfile(path):
        return ""
    try:
        import tomllib

        with open(path, "rb") as fh:
            data = tomllib.load(fh)
        declared = data.get("permissions") or []
        # The engine approves a code mod only when the granted list is exactly
        # the declared set in alphabetical order; any other order is rejected.
        return ", ".join(sorted(str(p) for p in declared))
    except (OSError, ValueError):
        return ""


def prepare_home(cfg: Config, home: str, recorder: bool = False) -> dict:
    """A throwaway NVForever home seeded from the live one.

    The live profile, its codemods.ini and its saves are never written; the
    engine gets its own settings, codemods, saves and logs.
    """
    os.makedirs(os.path.join(home, "saves"), exist_ok=True)
    os.makedirs(os.path.join(home, "logs"), exist_ok=True)

    live_ini = os.path.join(cfg.live_nvforever_home, "NVForever.ini")
    if os.path.isfile(live_ini):
        shutil.copy2(live_ini, os.path.join(home, "NVForever.ini"))

    live_cm = os.path.join(cfg.live_nvforever_home, "codemods")
    dest_cm = os.path.join(home, "codemods")
    if os.path.isdir(live_cm) and not os.path.isdir(dest_cm):
        shutil.copytree(live_cm, dest_cm)

    enabled, perms = _read_codemods_ini(os.path.join(cfg.live_nvforever_home, "codemods.ini"))
    if recorder:
        if not os.path.isdir(cfg.recorder_dir):
            raise FileNotFoundError(f"recorder codemod missing at {cfg.recorder_dir}")
        target = os.path.join(dest_cm, cfg.recorder_id)
        if os.path.isdir(target):
            shutil.rmtree(target)
        shutil.copytree(cfg.recorder_dir, target)
        if cfg.recorder_id not in enabled:
            enabled.append(cfg.recorder_id)
        perms[cfg.recorder_id] = cfg.recorder_permissions or _toml_permissions(cfg.recorder_dir)

    os.makedirs(dest_cm, exist_ok=True)
    lines = ["[CodeMods]"] + [f"{name}=1" for name in enabled]
    lines += ["", "[CodeModPermissions]"] + [f"{k}={v}" for k, v in perms.items()]
    with open(os.path.join(home, "codemods.ini"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return {"codemods_enabled": enabled, "codemods_permissions": perms}


def resolve_save(cfg: Config, value: str) -> str:
    if os.path.isabs(value) and os.path.isfile(value):
        return value
    for name in (value, value + ".nvfsave"):
        path = os.path.join(cfg.live_saves_dir, name)
        if os.path.isfile(path):
            return path
    raise FileNotFoundError(f"no save named {value!r} in {cfg.live_saves_dir}")


def _new_logs(home: str, before: set[str]) -> list[str]:
    logs = os.path.join(home, "logs")
    if not os.path.isdir(logs):
        return []
    now = [os.path.join(logs, f) for f in os.listdir(logs) if f.endswith(".log")]
    fresh = [p for p in now if p not in before]
    pool = fresh or now
    return sorted(pool, key=lambda p: os.path.getmtime(p))


def _engine_version(cfg: Config) -> str:
    try:
        out = subprocess.run([cfg.engine, "--version"], capture_output=True, text=True, timeout=20)
        return (out.stdout or out.stderr).strip().splitlines()[0] if (out.stdout or out.stderr).strip() else "?"
    except (OSError, subprocess.SubprocessError):
        return "?"


def _materialize_shots(case: dict, run_dir: str) -> tuple[dict[str, str], list[tuple[float, str]]]:
    shots: dict[str, str] = {}
    timed: list[tuple[float, str]] = []
    os.makedirs(os.path.join(run_dir, SHOTS_DIR), exist_ok=True)
    for item in case.get("shots") or []:
        if isinstance(item, str):
            seconds, _, name = item.partition(":")
            if not name:
                name = f"shot-{seconds}.png"
        else:
            seconds = str(item.get("t"))
            name = str(item.get("name") or f"shot-{seconds}.png")
        seconds_f = float(seconds)
        path = os.path.join(run_dir, SHOTS_DIR, name)
        shots[name] = path
        timed.append((seconds_f, path))
    timed.sort(key=lambda x: x[0])
    return shots, timed


def run_case(
    cfg: Config,
    case: dict,
    view_dir: str | None = None,
    extra_aids: dict[str, str] | None = None,
    extra_env: dict[str, str] | None = None,
    tag: str | None = None,
    recorder: bool = False,
    home: str | None = None,
    quiet: bool = False,
) -> RunResult:
    """Run one case dict (see cases/*.json) and evaluate its checks."""
    case_id = str(case.get("id") or "case")
    layer = str(case.get("layer") or "")
    run_id = tag or f"{time.strftime('%Y%m%d-%H%M%S')}-{case_id}"
    run_dir = os.path.join(cfg.artifacts_dir, "runs", run_id)
    os.makedirs(run_dir, exist_ok=True)

    home = home or os.path.join(run_dir, "home")
    os.makedirs(home, exist_ok=True)
    home_meta = prepare_home(cfg, home, recorder=recorder)

    world = case.get("world", "view")
    view = view_dir or cfg.view_dir
    if world == "view" and view_dir is None:
        ensure_view(cfg)

    shots, timed = _materialize_shots(case, run_dir)
    aids: dict[str, str] = {}
    aids.update({str(k): str(v).replace("{run_dir}", run_dir) for k, v in (case.get("aids") or {}).items()})
    if extra_aids:
        aids.update({str(k): str(v).replace("{run_dir}", run_dir) for k, v in extra_aids.items()})
    if timed:
        aids["NVF_PLAY_TEST_SHOTS"] = ",".join(f"{t:g}:{p}" for t, p in timed)

    env = dict(os.environ)
    env.update(cfg.extra_env)
    env["NVFOREVER_HOME"] = home
    env["TMPDIR"] = cfg.tmp_dir
    env.update({str(k): str(v).replace("{run_dir}", run_dir) for k, v in (case.get("env") or {}).items()})
    if extra_env:
        env.update({str(k): str(v) for k, v in extra_env.items()})
    env.update(aids)

    args = [str(a).replace("{run_dir}", run_dir) for a in (case.get("args") or [])]
    if "--play" in args and "NVF_PLAY_AIDS_FROM_SCRIPTS" not in env:
        # The aids clock is the scripts clock, so times line up with the save's
        # first in-world frame rather than with start-up heavy loading.
        env["NVF_PLAY_AIDS_FROM_SCRIPTS"] = "1"
    if case.get("load"):
        args += ["--load", resolve_save(cfg, str(case["load"]))]

    cmd = [cfg.engine, "--esm-schema", os.path.join(cfg.sdk_schema_dir, "fnv"),
           "--nif-schema", os.path.join(cfg.sdk_schema_dir, "nif"),
           "--data", cfg.data_dir]
    if world == "view":
        cmd += ["--mo2", view, "--profile", str(case.get("view_profile") or cfg.view_profile_name)]
    cmd += args

    seconds = case.get("seconds")
    if seconds is None and timed:
        seconds = int(max(t for t, _ in timed)) + 10
    if seconds is not None:
        cmd += ["--run-seconds", str(int(seconds))]
    timeout = case.get("run_timeout") or ((int(seconds) if seconds else 60) + cfg.run_timeout_slack)

    stdout_path = os.path.join(run_dir, "stdout.log")
    before_logs = set(_new_logs(home, set()))
    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    t0 = time.time()
    exit_code: int | None = None
    timed_out = False
    error: str | None = None

    if not quiet:
        print(f"  run {case_id}: {' '.join(cmd[-8:])}", flush=True)
    try:
        with run_lock(cfg):
            with open(stdout_path, "wb") as out:
                proc = subprocess.Popen(cmd, cwd=run_dir, env=env, stdout=out, stderr=subprocess.STDOUT)
                try:
                    exit_code = proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    proc.kill()
                    exit_code = proc.wait(timeout=30)
    except EngineBusy as exc:
        error = str(exc)
    except OSError as exc:
        error = f"launch failed: {exc}"

    duration = time.time() - t0
    fresh = _new_logs(home, before_logs)
    engine_log = fresh[-1] if fresh else None
    log_copy = None
    if engine_log:
        log_copy = os.path.join(run_dir, "engine.log")
        shutil.copy2(engine_log, log_copy)

    result = RunResult(
        case_id=case_id,
        layer=layer,
        run_dir=run_dir,
        home=home,
        started=started,
        duration=round(duration, 1),
        exit_code=exit_code,
        timed_out=timed_out,
        engine_log=engine_log,
        stdout=stdout_path,
        shots=shots,
        meta={
            "cmd": cmd,
            "world": world,
            "view": view if world == "view" else None,
            "aids": aids,
            "seconds": seconds,
            "engine_version": _engine_version(cfg),
            "home": home_meta,
            "profile_hash": checks.profile_hash_of(cfg),
        },
        error=error,
    )
    checks.evaluate(cfg, case, result)
    result.status = "error" if error else ("fail" if result.failed() else "pass")
    with open(os.path.join(run_dir, "result.json"), "w", encoding="utf-8") as fh:
        json.dump(result.to_dict(), fh, indent=2)
    return result
