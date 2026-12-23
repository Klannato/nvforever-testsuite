"""Batch reports: one JSON and one Markdown summary per invocation."""
from __future__ import annotations

import json
import os
import time

from .config import Config


def write_report(cfg: Config, results, extra: dict | None = None) -> str:
    batch = os.path.join(cfg.artifacts_dir, "batches", time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(batch, exist_ok=True)
    payload = {
        "schema": "nvts.batch/1",
        "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "results": [r.to_dict() for r in results],
        "extra": extra or {},
    }
    with open(os.path.join(batch, "summary.json"), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)

    lines = ["# NVForever test suite", ""]
    if extra:
        for k, v in extra.items():
            lines.append(f"- **{k}:** {v}")
        lines.append("")
    passed = sum(1 for r in results if r.status == "pass")
    lines.append(f"**{passed}/{len(results)} passed** — {time.strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append("")
    lines.append("| case | layer | status | exit | s | errors | warnings | script errors | failed checks |")
    lines.append("|---|---|---|---:|---:|---:|---:|---:|---|")
    for r in results:
        bad = ", ".join(c.name for c in r.failed()) or ""
        meta = r.meta or {}
        lines.append(
            "| {id} | {layer} | {status} | {exit} | {dur} | {err} | {warn} | {serr} | {bad} |".format(
                id=r.case_id,
                layer=r.layer,
                status=r.status,
                exit="-" if r.exit_code is None else r.exit_code,
                dur=f"{r.duration:.0f}",
                err=meta.get("errors", "?"),
                warn=meta.get("warnings", "?"),
                serr=meta.get("script_errors", "?"),
                bad=bad,
            )
        )
    lines.append("")
    lines.append("## Runs")
    for r in results:
        lines.append(f"- `{r.case_id}`: `{r.run_dir}` — {r.describe()}")
        skipped = [c for c in r.checks if c.ok is None]
        for c in skipped:
            lines.append(f"  - skipped `{c.name}`: {c.detail}")
    lines.append("")
    path = os.path.join(batch, "summary.md")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    return batch
