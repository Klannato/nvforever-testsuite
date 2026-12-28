"""Batch reports: one JSON and one Markdown summary per invocation."""
from __future__ import annotations

import json
import os
import time

from .config import Config
from .engine import RunResult, new_dir


def headline(results: list[RunResult]) -> str:
    """"5/6 passed, 1 failed, 1 flaky, 2 skipped": nothing hides behind the pass count."""
    count = {s: sum(r.status == s for r in results) for s in ("pass", "fail", "inconclusive", "error", "skip")}
    bits = [f"{count['pass']}/{len(results) - count['skip']} passed"]
    for status, word in (("fail", "failed"), ("inconclusive", "too slow to tell"), ("error", "did not run")):
        if count[status]:
            bits.append(f"{count[status]} {word}")
    flaky = sum(r.flaky for r in results)
    if flaky:
        bits.append(f"{flaky} flaky")
    if count["skip"]:
        bits.append(f"{count['skip']} case(s) skipped")
    checks = sum(len(r.skipped()) for r in results)
    if checks:
        bits.append(f"{checks} check(s) skipped")
    return ", ".join(bits)


def _cell(value) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def write_report(cfg: Config, results: list[RunResult], extra: dict | None = None) -> str:
    batch = new_dir(os.path.join(cfg.artifacts_dir, "batches"), time.strftime("%Y%m%d-%H%M%S"))
    payload = {
        "schema": "nvts.batch/1",
        "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "headline": headline(results),
        "results": [r.to_dict() for r in results],
        "extra": extra or {},
    }
    with open(os.path.join(batch, "summary.json"), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)

    lines = ["# NVForever test suite", ""]
    lines += [f"- **{k}:** {v}" for k, v in (extra or {}).items() if v]
    lines += ["", f"**{headline(results)}** ({time.strftime('%Y-%m-%d %H:%M:%S')})", ""]
    lines.append("| case | layer | status | exit | s | fps | errors | warnings | script errors | failed checks |")
    lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|---|")
    for r in results:
        row = [
            r.case_id, r.layer, "pass (flaky)" if r.flaky else r.status,
            "-" if r.exit_code is None else r.exit_code, f"{r.duration:.0f}",
            *(r.meta.get(k, "-") for k in ("fps", "errors", "warnings", "script_errors")),
            ", ".join(c.name for c in r.failed()),
        ]
        lines.append("| " + " | ".join(_cell(v) for v in row) + " |")
    lines += ["", "## Runs"]
    for r in results:
        lines.append(f"- `{r.case_id}`: `{r.run_dir}`: {r.describe()}")
        if r.status == "skip":
            lines.append(f"  - skipped: {r.meta.get('skip_reason')}")
        lines += [f"  - failed first in `{path}`" for path in r.failed_attempts]
        lines += [f"  - skipped `{c.name}`: {c.detail}" for c in r.skipped()]
    with open(os.path.join(batch, "summary.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return batch
