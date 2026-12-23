"""Pass/fail checks over an engine run's log and screenshots.

Hard failures: non-zero exit, a timeout, an ERROR-level log line, a panic, or a
missing requested screenshot. Everything else is opt-in per case:
``log_re:``, ``log_not_re:``, ``golden:``, ``fps_min:``, ``script_errors_max:``.
"""
from __future__ import annotations

import os
import re
import subprocess

from .config import Config

ERROR_RE = re.compile(r"\bERROR\b")
PANIC_RE = re.compile(r"panicked at|thread 'main' panicked|RUST_BACKTRACE")
EXIT_OK_RE = re.compile(r"the game exited normally|exit: tail done, code 0")
RUN_RE = re.compile(r"run finished after ([0-9.]+)s.*?\(([0-9.]+) per second\)")
FPS_RE = re.compile(r"\(([0-9.]+) per second\)")
SCRIPTS_RE = re.compile(r"scripts: (\d+) frames.*?unhandled calls (\d+), stubbed (\d+)")
WARN_RE = re.compile(r"\bWARN\b")
SCRIPT_ERROR_RE = re.compile(r"script error|error in script", re.IGNORECASE)

DEFAULT_CHECKS = ["exit_ok", "no_errors", "exited_normally"]


def read_log(result) -> str:
    path = result.engine_log
    if path and os.path.isfile(path):
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    return ""


def profile_hash_of(cfg: Config) -> str | None:
    try:
        from .view import profile_hash

        return profile_hash(cfg)
    except Exception:
        return None


def image_rmse(a: str, b: str) -> float | None:
    try:
        out = subprocess.run(
            ["compare", "-metric", "RMSE", a, b, "null:"],
            capture_output=True,
            text=True,
            timeout=120,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    text = (out.stderr or "") + (out.stdout or "")
    m = re.search(r"\(([0-9.eE+-]+)\)", text)
    return float(m.group(1)) if m else None


def read_stdout(result) -> str:
    path = getattr(result, "stdout", None)
    if path and os.path.isfile(path):
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    return ""


def _check(name: str, log: str, result, cfg: Config) -> tuple[bool | None, str]:
    name = name.strip()
    if not name:
        return None, "empty check"
    if name == "exit_ok":
        if result.timed_out:
            return False, "timed out"
        if result.exit_code != 0:
            return False, f"exit code {result.exit_code}"
        return True, ""
    if name == "no_errors":
        hits = [l for l in log.splitlines() if ERROR_RE.search(l)]
        return (not hits), (f"{len(hits)} ERROR line(s): {hits[0][:160]}" if hits else "")
    if name == "no_panic":
        hits = [l for l in log.splitlines() if PANIC_RE.search(l)]
        return (not hits), (hits[0][:160] if hits else "")
    if name == "exited_normally":
        return bool(EXIT_OK_RE.search(log)), "" if EXIT_OK_RE.search(log) else "no clean-exit line"
    if name == "ran":
        return bool(RUN_RE.search(log)), "" if RUN_RE.search(log) else "no run-summary line"
    if name.startswith("shot:"):
        shot = name.split(":", 1)[1]
        path = result.shots.get(shot)
        if not path:
            return False, f"{shot} was not requested by the case"
        ok = os.path.isfile(path) and os.path.getsize(path) > 0
        return ok, "" if ok else f"missing {path}"
    if name.startswith("file:"):
        raw = name.split(":", 1)[1].replace("{run_dir}", result.run_dir)
        path = raw if os.path.isabs(raw) else os.path.join(result.run_dir, raw)
        ok = os.path.isfile(path) and os.path.getsize(path) > 0
        return ok, "" if ok else f"missing {path}"
    if name.startswith("log_re:"):
        pat = name.split(":", 1)[1]
        return bool(re.search(pat, log, re.MULTILINE)), "" if re.search(pat, log, re.MULTILINE) else f"no match for {pat}"
    if name.startswith("log_not_re:"):
        pat = name.split(":", 1)[1]
        hit = re.search(pat, log, re.MULTILINE)
        return (not hit), (f"matched {pat}: {hit.group(0)[:120]}" if hit else "")
    if name.startswith("stdout_re:"):
        pat = name.split(":", 1)[1]
        text = read_stdout(result)
        return bool(re.search(pat, text, re.MULTILINE)), "" if re.search(pat, text, re.MULTILINE) else f"no match for {pat} in stdout"
    if name.startswith("stdout_not_re:"):
        pat = name.split(":", 1)[1]
        text = read_stdout(result)
        hit = re.search(pat, text, re.MULTILINE)
        return (not hit), (f"matched {pat}: {hit.group(0)[:120]}" if hit else "")
    if name.startswith("script_errors_max:"):
        limit = int(name.split(":", 1)[1])
        count = sum(1 for l in log.splitlines() if SCRIPT_ERROR_RE.search(l))
        return count <= limit, f"{count} script-error line(s), limit {limit}"
    if name.startswith("fps_min:"):
        limit = float(name.split(":", 1)[1])
        m = FPS_RE.search(log)
        if not m:
            return False, "no fps figure in the run summary"
        fps = float(m.group(1))
        return fps >= limit, f"{fps:.1f} fps, want >= {limit:g}"
    if name.startswith("golden:"):
        spec = name.split(":", 1)[1]
        shot_part, _, opts = spec.partition(";")
        shot, _, ref = shot_part.partition("=")
        shot = shot.strip()
        ref = ref.strip()
        rmse_limit = 0.15
        for opt in opts.split(";"):
            if opt.startswith("rmse="):
                rmse_limit = float(opt.split("=", 1)[1])
        got = result.shots.get(shot)
        if not got or not os.path.isfile(got):
            return False, f"missing shot {shot}"
        ref_path = ref if os.path.isabs(ref) else os.path.join(cfg.golden_dir, ref)
        if not os.path.isfile(ref_path):
            return None, f"golden {ref_path} not captured yet"
        value = image_rmse(got, ref_path)
        if value is None:
            return None, "ImageMagick compare unavailable"
        return value <= rmse_limit, f"RMSE {value:.4f} (limit {rmse_limit:g})"
    return False, f"unknown check {name!r}"


def evaluate(cfg: Config, case: dict, result) -> None:
    log = read_log(result)

    m = RUN_RE.search(log)
    if m:
        result.meta["run_seconds"] = float(m.group(1))
        result.meta["fps"] = float(m.group(2))
    m = SCRIPTS_RE.search(log)
    if m:
        result.meta["script_frames"] = int(m.group(1))
        result.meta["unhandled_calls"] = int(m.group(2))
        result.meta["stubbed_calls"] = int(m.group(3))
    result.meta["warnings"] = sum(1 for l in log.splitlines() if WARN_RE.search(l))
    result.meta["errors"] = sum(1 for l in log.splitlines() if ERROR_RE.search(l))
    result.meta["script_errors"] = sum(1 for l in log.splitlines() if SCRIPT_ERROR_RE.search(l))
    result.meta["log_bytes"] = len(log)

    from .engine import CheckResult

    for spec in case.get("checks") or DEFAULT_CHECKS:
        ok, detail = _check(str(spec), log, result, cfg)
        result.checks.append(CheckResult(str(spec), ok, detail))
