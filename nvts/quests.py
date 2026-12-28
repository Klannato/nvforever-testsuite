"""Play quests offline: ``fnvtool script run`` over quest chains, mods against no mods.

A chain is a list of steps that takes one quest from start to end (go there,
talk, choose, press, kill). The real quest scripts and dialogue run; walking,
fights and scenes are stood in for. No game window opens, and neither the view
nor the run lock is used, so this can run beside a game.

Every chain runs twice: on the masters it was written for (the control) and on
the whole load order. What goes wrong is a *finding*, and a finding fails the
chain unless the suite file names it with a reason.

The chains belong to NVForever (GPL-3) and are not part of this repository. They
are downloaded once, at the tag of the installed engine, into
``<artifacts_dir>/quest-chains/<tag>/``.
"""
from __future__ import annotations

import concurrent.futures
import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request

from . import config as config_mod
from .bisect import _split
from .config import Config
from .engine import new_dir
from .view import _root_files, _sources, enabled_mods, plugin_masters

SCHEMA = "nvts.quests/1"
CHAIN_FORMAT = "fnv.script.actions/1"
TRACE_FORMAT = "fnv.script.trace/1"
RAW = "https://raw.githubusercontent.com/{repo}/{tag}/{path}/{name}.actions.json"
FORM_RE = re.compile(r"\b0x([0-9A-Fa-f]{2})([0-9A-Fa-f]{6})\b")
SUITE_KEYS = {"description", "source", "chains", "accepted"}
CHAIN_KEYS = {"id", "from", "title", "given", "edits", "notes"}
ACCEPT_KEYS = {"chain", "finding", "reason", "bug", "when_plugin"}
TIMEOUT = 300
GB_PER_RUN = 5  # a large load order takes about 4


class QuestError(ValueError):
    """Something the user can fix; printed without a traceback."""


# --- the suite file ---------------------------------------------------------


def suite_path(name: str) -> str:
    if name.endswith(".json"):
        return os.path.abspath(name)
    return str(config_mod.REPO_ROOT / "quests" / f"{name}.json")


def _keys(entry, allowed: set[str], needed: set[str], where: str) -> None:
    if not isinstance(entry, dict):
        raise QuestError(f"{where}: expected an object")
    if set(entry) - allowed:
        raise QuestError(f"{where}: unknown keys: {', '.join(sorted(set(entry) - allowed))}")
    if needed - set(entry):
        raise QuestError(f"{where}: missing {', '.join(sorted(needed - set(entry)))}")


def load_suite(name: str) -> dict:
    path = suite_path(name)
    try:
        with open(path, encoding="utf-8") as fh:
            suite = json.load(fh)
    except OSError as exc:
        raise QuestError(f"cannot read quest suite {path}: {exc.strerror or exc}") from exc
    except ValueError as exc:
        raise QuestError(f"{path}: not valid JSON: {exc}") from exc
    _keys(suite, SUITE_KEYS, {"source", "chains"}, path)
    _keys(suite["source"], {"repo", "path"}, {"repo", "path"}, f"{path}: source")
    ids = set()
    for i, chain in enumerate(suite["chains"]):
        _keys(chain, CHAIN_KEYS, {"id"}, f"{path}: chains[{i}]")
        if chain["id"] in ids:
            raise QuestError(f"{path}: chain {chain['id']} is there twice")
        ids.add(chain["id"])
    for i, entry in enumerate(suite.setdefault("accepted", [])):
        where = f"{path}: accepted[{i}]"
        _keys(entry, ACCEPT_KEYS, {"chain", "finding", "reason"}, where)
        try:
            re.compile(entry["finding"])
        except re.error as exc:
            raise QuestError(f"{where}: {entry['finding']!r} is not a pattern: {exc}") from exc
        if entry["chain"] != "*" and entry["chain"] not in ids:
            raise QuestError(f"{where}: there is no chain {entry['chain']}")
    return suite


def pick(suite: dict, only: list[str] | None) -> list[dict]:
    """The chains asked for: an id, or any part of one."""
    words = [w for value in only or [] for w in value.split(",") if w]
    unknown = [w for w in words if not any(w in c["id"] for c in suite["chains"])]
    if unknown:
        raise QuestError(f"no chain matches: {', '.join(unknown)}")
    return [c for c in suite["chains"] if not words or any(w in c["id"] for w in words)]


# --- getting the chains -----------------------------------------------------


def engine_tag(cfg: Config) -> str:
    try:
        out = subprocess.run([cfg.fnvtool, "--version"], capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise QuestError(f"cannot run fnvtool ({cfg.fnvtool or 'engine_dir is not set'}): {exc}") from exc
    found = re.search(r"\d+\.\d+\.\d+", out)
    if not found:
        raise QuestError(f"fnvtool --version does not name a version: {out.strip()[:80]!r}")
    return "v" + found[0]


def _download(url: str) -> bytes | None:
    """The file, or None when the server has none of that name."""
    try:
        with urllib.request.urlopen(url, timeout=30) as reply:
            return reply.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise QuestError(f"cannot download {url}: {exc}") from exc
    except OSError as exc:
        raise QuestError(f"cannot download {url}: {exc} (--chains FOLDER uses files you already have)") from exc


def fetch_chain(cfg: Config, suite: dict, name: str, tag: str, folder: str | None) -> dict | None:
    """The chain file ``name``; None when this engine version has none."""
    path = os.path.join(folder or os.path.join(cfg.artifacts_dir, "quest-chains", tag), f"{name}.actions.json")
    if not os.path.isfile(path):
        if folder:
            return None
        data = _download(RAW.format(tag=tag, name=name, **suite["source"]))
        if data is None:
            return None
        _parse_chain(data, name)  # never keep half a file
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".part", "wb") as fh:
            fh.write(data)
        os.replace(path + ".part", path)
    with open(path, "rb") as fh:
        return _parse_chain(fh.read(), path)


def _parse_chain(data: bytes, where: str) -> dict:
    try:
        chain = json.loads(data)
    except ValueError as exc:
        raise QuestError(f"{where}: not valid JSON: {exc}") from exc
    if not isinstance(chain, dict) or chain.get("format") != CHAIN_FORMAT or not chain.get("plugins"):
        raise QuestError(f"{where}: not a {CHAIN_FORMAT} file that names its plugins")
    return chain


def _find(actions: list[dict], at: list[dict], where: str) -> int:
    """The step the last pattern of ``at`` matches, each looked for after the one before."""
    i = -1
    for want in at:
        i = next((k for k in range(i + 1, len(actions))
                  if all(actions[k].get(key) == value for key, value in want.items())), -1)
        if i < 0:
            raise QuestError(f"{where}: no step matches {json.dumps(want)}")
    return i


def adapt(chain: dict, spec: dict) -> dict:
    """The chain with the changes its suite entry asks for."""
    out = copy.deepcopy(chain)
    out["given"] = out.get("given", []) + spec.get("given", [])
    for n, edit in enumerate(spec.get("edits", [])):
        where = f"{spec['id']}: edits[{n}]"
        _keys(edit, {"at", "set", "after", "stop"}, {"at"}, where)
        i = _find(out["actions"], edit["at"], where)
        out["actions"][i].update(edit.get("set", {}))
        if edit.get("stop"):
            del out["actions"][i + 1:]
        out["actions"][i + 1:i + 1] = edit.get("after", [])
    return out


# --- load orders ------------------------------------------------------------


def _data_folders(folder: str) -> list[str]:
    with os.scandir(folder) as entries:
        return [e.path for e in entries if e.name.lower() == "data" and e.is_dir()]


def pack_plugins(cfg: Config) -> tuple[list[tuple[str, str]], list[str]]:
    """(name, file) of every enabled plugin, in load order, from the live mod folders; and those with no file."""
    path = os.path.join(cfg.profile_dir, "plugins.txt")
    if not os.path.isfile(path):
        raise QuestError(f"no plugins.txt at {path}")
    folders, _missing = _sources(cfg, enabled_mods(cfg.profile_dir))
    # As the view does it: a mod's own "Data" folder counts as its root and beats a loose copy.
    roots = [root for _name, folder in reversed(folders) for root in (*_data_folders(folder), folder)]
    files = _root_files(*roots, cfg.data_dir)
    out, absent = [], []
    with open(path, encoding="utf-8-sig", errors="replace") as fh:
        for line in fh:
            name = line.strip()
            if not name or name[0] in "#-":
                continue
            name = name.lstrip("*+")
            found = files.get(name.lower())
            if found:
                out.append((os.path.basename(found), found))
            else:
                absent.append(name)
    return out, absent


def control_plugins(chain: dict, pack: list[tuple[str, str]]) -> list[tuple[str, str]]:
    have = {name.lower(): (name, path) for name, path in pack}
    missing = [p for p in chain["plugins"] if p.lower() not in have]
    if missing:
        raise QuestError(f"needs {', '.join(missing)}")
    return [have[p.lower()] for p in chain["plugins"]]


def remap(chain: dict, plugins: list[tuple[str, str]]) -> dict:
    """The chain with its FormIDs moved to where ``plugins`` has their plugins."""
    place = {name.lower(): i for i, (name, _path) in enumerate(plugins)}
    old = [p.lower() for p in chain["plugins"]]

    def move(match: re.Match) -> str:
        index = int(match[1], 16)
        return f"0x{place[old[index]]:02X}{match[2]}" if index < len(old) else match[0]

    def walk(value, key=None):
        if isinstance(value, dict):
            return {k: walk(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v, key) for v in value]
        return FORM_RE.sub(move, value) if isinstance(value, str) and key != "text" else value

    return {**chain, "given": walk(chain.get("given", [])), "actions": walk(chain["actions"]),
            "plugins": [name for name, _path in plugins]}


# --- running ----------------------------------------------------------------


def _stamp(path: str) -> list:
    st = os.stat(path)
    return [path, st.st_size, st.st_mtime_ns]


def run_chain(cfg: Config, chain: dict, plugins: list[tuple[str, str]], out: str, cache: str | None = None) -> dict:
    """Run a chain over a load order; its trace, or ``{"error": why}``."""
    chain = remap(chain, plugins)
    saved = None
    if cache:
        key = json.dumps([chain, [_stamp(p) for _n, p in plugins], _stamp(cfg.fnvtool), cfg.data_dir], sort_keys=True)
        saved = os.path.join(cache, hashlib.sha256(key.encode()).hexdigest()[:32] + ".json")
        if os.path.isfile(saved):
            shutil.copyfile(saved, out + ".trace.json")
            with open(saved, encoding="utf-8") as fh:
                return json.load(fh)
    actions = out + ".actions.json"
    with open(actions, "w", encoding="utf-8") as fh:
        json.dump(chain, fh, indent=1)
    low = ["nice", "-n", "15"] if os.name != "nt" and shutil.which("nice") else []
    cmd = [*low, cfg.fnvtool, "script", "run", "--schema", os.path.join(cfg.schema_dir, "fnv"), "--actions", actions,
           cfg.data_dir, *(path for _name, path in plugins)]
    try:
        done = subprocess.run(cmd, capture_output=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        return {"error": f"no end after {TIMEOUT} s"}
    except OSError as exc:
        return {"error": f"cannot run fnvtool: {exc}"}
    if done.returncode:
        text = done.stderr.decode("utf-8", "replace").strip().splitlines()
        return {"error": f"fnvtool ended with {done.returncode}: {(text or ['no message'])[-1][:300]}"}
    try:
        trace = json.loads(done.stdout)
        if trace["format"] != TRACE_FORMAT:
            raise ValueError(trace["format"])
    except (ValueError, KeyError, TypeError) as exc:
        return {"error": f"fnvtool's output is not a trace: {exc}"}
    trace["load_order"] = [name for name, _path in plugins]
    with open(out + ".trace.json", "w", encoding="utf-8") as fh:
        json.dump(trace, fh)
    if saved:
        os.makedirs(cache, exist_ok=True)
        shutil.copyfile(out + ".trace.json", saved + f".{os.getpid()}")
        os.replace(saved + f".{os.getpid()}", saved)
    return trace


# --- what went wrong --------------------------------------------------------


def named(trace: dict, value: str) -> str:
    """``value`` with its FormIDs as ``Plugin.esm:001234``, the same in every load order."""
    order = trace.get("load_order", [])

    def name(match: re.Match) -> str:
        index = int(match[1], 16)
        return f"{order[index]}:{match[2].upper()}" if index < len(order) else match[0]

    return FORM_RE.sub(name, value)


def _quest(trace: dict, form: str) -> str:
    return (trace["final"]["quests"].get(form) or {}).get("edid") or named(trace, form)


def _script_errors(trace: dict) -> set[str]:
    return {
        named(trace, f"script error: {e.get('name') or e['kind']} in {e.get('unit', '?')}: "
                     f"{e.get('error') or e.get('reason') or e.get('what') or ''}")
        for e in trace["events"] if e["kind"] in ("call_failed", "skipped")
    }


def _stages(trace: dict) -> set[tuple[str, int]]:
    return {(_quest(trace, e["quest"]), e["stage"]) for e in trace["events"] if e["kind"] == "stage_set"}


def _broken(trace: dict) -> set[str]:
    """What is wrong with a run by itself."""
    if "error" in trace:
        return {f"did not run: {trace['error']}"}
    out = {f"start state not set: {named(trace, json.dumps(e))}" for e in trace.get("given_errors", [])}
    labels = {o["step"]: o.get("label") for o in trace["observations"]}
    for step in trace["steps"]:
        if step.get("error"):
            what = f"step {step['step']}" + (f" ({labels[step['step']]})" if labels.get(step["step"]) else "")
            out.add(named(trace, f"step failed: {what}: {step['error']}"))
    out |= {f"not reached: {o['label']}" for o in trace["observations"] if o.get("found") is False}
    for e in trace["events"]:
        if e["kind"] == "stage_ignored" and e.get("reason") == "undefined_stage":
            out.add(f"stage does not exist: {_quest(trace, e['quest'])} {e['stage']}")
    return out


def findings(control: dict, pack: dict) -> list[dict]:
    """Everything wrong with the full load order; ``where`` says if the control has it too.

    An old engine bug is in both. A script error or a changed value counts only
    where the control does not have it, as the unmodded game has many of its own.
    """
    alone = _broken(control)
    out = [{"what": w, "where": "both" if w in alone else "pack"} for w in sorted(_broken(pack))]
    out += [{"what": w, "where": "control"} for w in sorted(alone - _broken(pack))]
    if "error" in control or "error" in pack:
        return out
    new = sorted(_script_errors(pack) - _script_errors(control))
    if alone - _broken(pack):
        # The mods get further than the control does, so stages and values differ for that reason alone.
        return out + [{"what": w, "where": "pack"} for w in new]
    had, has = _stages(control), _stages(pack)
    quests = {q for q, _stage in had}
    new += [f"stage no longer set: {q} {s}" for q, s in sorted(had - has)]
    new += [f"stage newly set: {q} {s}" for q, s in sorted(has - had) if q in quests]
    values = {o["step"]: o for o in control["observations"]}
    for o in pack["observations"]:
        before = values.get(o["step"], {})
        if "errors" in o or "errors" in before or o.get("found") is False or before.get("found") is False:
            continue  # said above
        for key in sorted((set(o) | set(before)) - {"step", "label", "frames"}):
            a, b = (named(t, json.dumps(x.get(key))) for t, x in ((control, before), (pack, o)))
            if a != b:
                new.append(f"changed: {o.get('label') or o['step']} {key}: {a[:120]} -> {b[:120]}")
    return out + [{"what": w, "where": "pack"} for w in new]


def judge(suite: dict, chain_id: str, found: list[dict], plugins: list[tuple[str, str]]) -> dict:
    """Put the suite's reasons next to the findings; what has none fails the chain."""
    have = {name.lower() for name, _path in plugins}
    entries = [e for e in suite["accepted"] if e["chain"] in ("*", chain_id)
               and (not e.get("when_plugin") or e["when_plugin"].lower() in have)]
    used = []
    for f in found:
        entry = next((e for e in entries if re.search(e["finding"], f["what"])), None)
        if f["where"] == "control" and not f["what"].startswith("did not run"):
            f["status"] = "fixed"  # by the mods: it goes wrong only without them
        else:
            f["status"] = "new" if entry is None else "known bug" if entry.get("bug") else "accepted"
        if entry:
            f["reason"] = entry["reason"]
            used.append(entry)
    gone = [e["finding"] for e in entries if e["chain"] == chain_id and e not in used]
    ran = not any(f["what"].startswith("did not run") for f in found)
    states = {f["status"] for f in found}
    status = "fail" if "new" in states else "known bug" if "known bug" in states else "pass"
    return {"status": status, "findings": found, "gone": gone if ran else []}


# --- which plugin does it ---------------------------------------------------


def bisect(cfg: Config, chain: dict, plugins: list[tuple[str, str]], what: str, folder: str, progress,
           limit: int = 40) -> dict:
    """The fewest added plugins that still bring the finding ``what``."""
    base = control_plugins(chain, plugins)
    fixed = {name.lower() for name, _path in base}
    pool = [p for p in plugins if p[0].lower() not in fixed]
    control = run_chain(cfg, chain, base, os.path.join(folder, "bisect-control"))
    tried: dict[tuple, bool] = {}

    def closed(chosen: list) -> list:
        """The plugins of ``chosen`` whose masters are all there."""
        keep = {p[0].lower() for p in chosen} | fixed
        while True:
            out = {p[0].lower() for p in plugins if p[0].lower() in keep
                   and p[0].lower() not in fixed and any(m.lower() not in keep for m in plugin_masters(p[1]))}
            if not out:
                return [p for p in plugins if p[0].lower() in keep]
            keep -= out

    def shows(chosen: list) -> bool:
        order = closed(chosen)
        key = tuple(name for name, _path in order)
        if key not in tried:
            if len(tried) >= limit:
                raise StopIteration
            trace = run_chain(cfg, chain, order, os.path.join(folder, f"bisect-{len(tried) + 1:02d}"))
            tried[key] = any(f["what"] == what and f["where"] == "pack" for f in findings(control, trace))
            progress(f"      {len(order) - len(base)} added plugin(s): {'still there' if tried[key] else 'gone'}")
        return tried[key]

    current, parts, finished = pool, 2, False
    try:
        if not shows(pool):
            return {"what": what, "status": "not repeated", "runs": len(tried)}
        while len(current) >= 2:
            chunks = _split(current, parts)
            tests = [(c, 2) for c in chunks]
            if len(chunks) > 2:
                tests += [([p for p in current if p not in c], max(parts - 1, 2)) for c in chunks]
            for chosen, after in tests:
                if shows(chosen):
                    current, parts = chosen, after
                    break
            else:
                if parts >= len(current):
                    break
                parts = min(len(current), parts * 2)
        finished = True
    except StopIteration:
        pass
    kept = [name for name, _path in closed(current) if name.lower() not in fixed]
    return {"what": what, "status": "found" if finished else "run limit reached", "plugins": kept, "runs": len(tried)}


# --- the whole thing --------------------------------------------------------


def default_jobs() -> int:
    """As many runs at once as free memory and half the processor allow, at most 3."""
    try:
        with open("/proc/meminfo", encoding="ascii") as fh:
            free = next(int(line.split()[1]) for line in fh if line.startswith("MemAvailable")) / 1024 / 1024
    except (OSError, StopIteration):
        free = 2 * GB_PER_RUN
    return max(1, min(3, int(free // GB_PER_RUN), (os.cpu_count() or 2) // 2))


def run(cfg: Config, suite: dict, chains: list[dict], jobs: int, folder: str | None = None, bisect_new: bool = False,
        progress=print) -> dict:
    tag = "local files" if folder else engine_tag(cfg)
    pack, absent = pack_plugins(cfg)
    if absent:
        progress(f"  WARNING: {len(absent)} plugin(s) have no file: {', '.join(absent[:5])}")
    batch = new_dir(os.path.join(cfg.artifacts_dir, "batches"), time.strftime("%Y%m%d-%H%M%S") + "-quests")
    cache = os.path.join(cfg.artifacts_dir, "quest-chains", "control")
    results, ready = [], {}
    for spec in chains:
        result = {"id": spec["id"], "title": spec.get("title", ""), "findings": [], "gone": []}
        results.append(result)
        chain = fetch_chain(cfg, suite, spec.get("from", spec["id"]), tag, folder)
        if chain is None:
            result.update(status="skip", reason=f"no such chain for {tag}")
            continue
        chain = adapt(chain, spec)
        result["title"] = result["title"] or chain.get("title", "")
        try:
            ready[spec["id"]] = (chain, control_plugins(chain, pack))
        except QuestError as exc:
            result.update(status="skip", reason=str(exc))

    with concurrent.futures.ThreadPoolExecutor(max(1, jobs)) as pool:
        waiting = {}
        for spec_id, (chain, base) in ready.items():
            out = os.path.join(batch, spec_id)
            waiting[spec_id] = (pool.submit(run_chain, cfg, chain, base, out + ".control", cache),
                                pool.submit(run_chain, cfg, chain, pack, out + ".pack"))
        try:
            for result in results:
                if result["id"] in waiting:
                    control, full = (f.result() for f in waiting[result["id"]])
                    result.update(judge(suite, result["id"], findings(control, full), pack))
                progress(describe(result))
        except BaseException:
            pool.shutdown(wait=False, cancel_futures=True)
            raise

    if bisect_new:
        for result in results:
            new = [f for f in result["findings"] if f["status"] == "new" and f["where"] == "pack"]
            if not new:
                continue
            progress(f"  bisect {result['id']}: {new[0]['what']}")
            work = os.path.join(batch, f"{result['id']}.bisect")
            os.makedirs(work)
            result["bisect"] = bisect(cfg, ready[result["id"]][0], pack, new[0]["what"], work, progress)
            progress(f"    {result['bisect']['status']}: {', '.join(result['bisect'].get('plugins', [])) or '-'}")

    payload = {"schema": SCHEMA, "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "chains_from": tag,
               "plugins": len(pack), "plugins_without_file": absent, "headline": headline(results), "results": results, "folder": batch}
    with open(os.path.join(batch, "summary.json"), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
    with open(os.path.join(batch, "summary.md"), "w", encoding="utf-8") as fh:
        fh.write(markdown(payload))
    return payload


def headline(results: list[dict]) -> str:
    count = {s: sum(r["status"] == s for r in results) for s in ("pass", "fail", "known bug", "skip")}
    bits = [f"{count['pass']}/{len(results) - count['skip']} passed"]
    bits += [f"{count[s]} {word}" for s, word in
             (("fail", "failed"), ("known bug", "with a known bug"), ("skip", "skipped")) if count[s]]
    return ", ".join(bits)


def describe(result: dict) -> str:
    lines = [f"  {result['status'].upper():<9} {result['id']}" + (f": {result['reason']}" if "reason" in result else "")]
    where = {"pack": "with your mods", "both": "with and without mods", "control": "only without your mods, which fix it"}
    for f in result["findings"]:
        if f["status"] != "accepted":
            lines.append(f"      {f['what']} [{where[f['where']]}]" + (f"\n        {f['reason']}" if "reason" in f else ""))
    lines += [f"      no longer happens, so its entry can go: {g}" for g in result["gone"]]
    return "\n".join(lines)


def markdown(payload: dict) -> str:
    lines = ["# Quest runs, offline", "", f"**{payload['headline']}** ({payload['created']})", "",
             f"- chains: {payload['chains_from']}", f"- plugins: {payload['plugins']}", ""]
    for r in payload["results"]:
        lines += [f"## {r['id']}: {r['status']}", "", r["title"], ""]
        if "reason" in r:
            lines += [r["reason"], ""]
        lines += [f"- {f['status']} ({f['where']}): {f['what']}" + (f"  \n  {f['reason']}" if "reason" in f else "")
                  for f in r["findings"]]
        lines += [f"- no longer happens: {g}" for g in r["gone"]]
        if "bisect" in r:
            lines.append(f"- bisect, {r['bisect']['status']}: {', '.join(r['bisect'].get('plugins', []))}")
        lines.append("")
    return "\n".join(lines)
