"""Configuration for the NVForever test suite.

Path values are expanded to absolute paths once at load time, so the engine
can be launched from its own working directory later. Values come from, in
increasing priority:

1. the generic defaults below,
2. ``NVTS_*`` environment variables (see ``ENV_OVERRIDES``),
3. ``nvts.json`` in the repository root (gitignored; copy ``nvts.example.json``),
4. ``--config <file>`` on the command line,
5. explicit command-line options (``--engine-dir`` and friends).

A relative path in a config file is relative to that file; everywhere else it
is relative to the current directory.
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field, fields, replace
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
# Environment variable -> Config field. Useful for CI without a config file.
ENV_OVERRIDES = {
    "NVTS_ENGINE_DIR": "engine_dir",
    "NVTS_DATA_DIR": "data_dir",
    "NVTS_PROFILE_DIR": "profile_dir",
    "NVTS_MODS_DIR": "mods_dir",
    "NVTS_OVERWRITE_DIR": "overwrite_dir",
    "NVTS_VIEW_DIR": "view_dir",
    "NVTS_VIEW_PROFILE_NAME": "view_profile_name",
    "NVTS_TEMPLATE_PROFILE_DIR": "template_profile_dir",
    "NVTS_ARTIFACTS_DIR": "artifacts_dir",
    "NVTS_TMP_DIR": "tmp_dir",
    "NVTS_GOLDEN_DIR": "golden_dir",
    "NVTS_CASES_DIR": "cases_dir",
    "NVTS_RECORDER_DIR": "recorder_dir",
    "NVTS_REQUIRED_MOUNT": "required_mount",
}

PATH_FIELDS = {
    "engine_dir",
    "data_dir",
    "profile_dir",
    "mods_dir",
    "overwrite_dir",
    "view_dir",
    "template_profile_dir",
    "artifacts_dir",
    "tmp_dir",
    "golden_dir",
    "cases_dir",
    "recorder_dir",
    "required_mount",
    "sdk_schema_dir",
}


class ConfigError(ValueError):
    """A configuration problem the user can fix; printed without a traceback."""


def _default_tmp_dir() -> str:
    return os.path.join(tempfile.gettempdir(), "nvts")


@dataclass
class Config:
    # Engine and game data. These three have no generic defaults: point them
    # at your NVForever engine, Fallout New Vegas Data_Core and MO2 profile.
    engine_dir: str = ""
    data_dir: str = ""
    profile_dir: str = ""

    # Where the enabled mods and MO2's overwrite folder are. Empty: look in the
    # profile folder first, then in the MO2 instance that holds the profile.
    mods_dir: str = ""
    overwrite_dir: str = ""

    # Snapshot view built by the suite (a directory the suite owns/rebuilds).
    view_dir: str = str(REPO_ROOT / "view")
    view_profile_name: str = "NVForever"
    # Optional profile whose Fallout*.ini / settings.ini / archives.txt seed a
    # new view. Leave empty to copy them from profile_dir.
    template_profile_dir: str = ""

    # Where results go. Keep these on a disk with room for screenshots/logs.
    artifacts_dir: str = str(REPO_ROOT / "artifacts")
    tmp_dir: str = field(default_factory=_default_tmp_dir)
    golden_dir: str = str(REPO_ROOT / "golden")
    cases_dir: str = str(REPO_ROOT / "cases")
    recorder_dir: str = str(REPO_ROOT / "assets" / "nvf-recorder")

    # Optional storage guard: set to a mounted disk path (for example
    # "/mnt/bigdisk"). When set, artifacts_dir and tmp_dir must live under it
    # and the mount must be present, so a detached drive fails loudly instead
    # of silently filling the root disk. Empty disables the guard.
    required_mount: str = ""

    # Run control
    sdk_schema_dir: str = ""  # empty: <engine_dir>/schemas
    # Optional command put in front of the engine, for example
    # ["gamescope", "-W", "1920", "-H", "1080", "--"] or ["nice", "-n", "10"].
    launcher: list[str] = field(default_factory=list)
    run_timeout_slack: int = 240
    lock_timeout: int = 3600
    retries: int = 1
    bisect_on_fail: bool = False
    bisect_max_runs: int = 14

    # Keys used by the recorder code mod. F12 is also the game's screenshot key, so one
    # press marks the moment and takes its picture.
    mark_key: str = "F12"
    stop_key: str = "F11"
    # Permissions granted to the recorder code mod in the throwaway home.
    # Empty means: take exactly the set the code mod declares in codemod.toml
    # (the engine only approves a code mod when the granted set matches).
    recorder_permissions: str = ""
    recorder_id: str = "nvf-recorder"

    extra_env: dict[str, str] = field(default_factory=dict)

    @property
    def schema_dir(self) -> str:
        if self.sdk_schema_dir:
            return self.sdk_schema_dir
        return os.path.join(self.engine_dir, "schemas") if self.engine_dir else ""

    def _binary(self, name: str) -> str:
        if not self.engine_dir:
            return ""
        path = os.path.join(self.engine_dir, name)
        if os.name == "nt" and os.path.isfile(path + ".exe"):
            return path + ".exe"
        return path

    @property
    def engine(self) -> str:
        return self._binary("nvforever")

    @property
    def fnvtool(self) -> str:
        return self._binary("fnvtool")

    @property
    def live_nvforever_home(self) -> str:
        """The live profile's NVForever home (read as a seed, never written)."""
        return os.path.join(self.profile_dir, "NVForever") if self.profile_dir else ""

    def _instance_dirs(self) -> dict[str, str]:
        """``mods`` and ``overwrite`` of the MO2 instance that holds the profile."""
        if not self.profile_dir:
            return {}
        instance = os.path.dirname(os.path.dirname(os.path.abspath(self.profile_dir)))
        found = {name: os.path.join(instance, name) for name in ("mods", "overwrite")}
        base = instance
        settings: dict[str, str] = {}
        try:
            with open(os.path.join(instance, "ModOrganizer.ini"), encoding="utf-8", errors="replace") as fh:
                for raw in fh:
                    key, sep, value = raw.strip().partition("=")
                    if sep:
                        settings[key.strip().lower()] = value.strip().replace("\\\\", "\\")
        except OSError:
            return found
        base = settings.get("base_directory") or base
        for name, key in (("mods", "mod_directory"), ("overwrite", "overwrite_directory")):
            value = settings.get(key) or os.path.join("%BASE_DIR%", name)
            found[name] = os.path.normpath(value.replace("%BASE_DIR%", base))
        return found

    @property
    def live_mods_dir(self) -> str:
        if self.mods_dir or not self.profile_dir:
            return self.mods_dir
        inside = os.path.join(self.profile_dir, "mods")
        if os.path.isdir(inside):
            return inside
        instance = self._instance_dirs().get("mods", "")
        return instance if os.path.isdir(instance) else inside

    @property
    def live_overwrite_dir(self) -> str:
        """MO2's overwrite folder, or "" when the setup has none."""
        if self.overwrite_dir or not self.profile_dir:
            return self.overwrite_dir
        for path in (os.path.join(self.profile_dir, "overwrite"), self._instance_dirs().get("overwrite", "")):
            if path and os.path.isdir(path):
                return path
        return ""

    @property
    def live_saves_dir(self) -> str:
        home = self.live_nvforever_home
        return os.path.join(home, "saves") if home else ""

    def with_overrides(self, **kwargs) -> "Config":
        return replace(self, **{k: v for k, v in kwargs.items() if v is not None})


def _normalize_paths(data: dict, base: str | None = None) -> dict:
    out = {}
    for key, value in data.items():
        if isinstance(value, str) and key in PATH_FIELDS and value:
            value = os.path.expanduser(value)
            out[key] = os.path.abspath(os.path.join(base, value) if base else value)
        else:
            out[key] = value
    return out


def _check_types(data: dict, source: str) -> None:
    """Reject a wrong value type here, not halfway through a batch."""
    kinds = {f.name: str(f.type) for f in fields(Config)}
    unknown = sorted(set(data) - set(kinds))
    if unknown:
        raise ConfigError(f"{source}: unknown config keys: {', '.join(unknown)}")
    for key, value in data.items():
        kind = kinds[key]
        if kind == "str":
            ok = isinstance(value, str)
        elif kind == "bool":
            ok = isinstance(value, bool)
        elif kind == "int":
            ok = isinstance(value, int) and not isinstance(value, bool) and value >= 0
            kind = "whole number, 0 or more"
        elif kind.startswith("list"):
            ok = isinstance(value, list) and all(isinstance(v, str) for v in value)
            kind = "list of strings"
        else:
            ok = isinstance(value, dict) and all(isinstance(v, str) for v in value.values())
            kind = "object of strings"
        if not ok:
            raise ConfigError(f"{source}: {key} must be a {kind}, not {value!r}")


def _read_file(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            loaded = json.load(fh)
    except OSError as exc:
        raise ConfigError(f"cannot read config file {path}: {exc.strerror or exc}") from exc
    except ValueError as exc:
        raise ConfigError(f"{path}: not valid JSON: {exc}") from exc
    if not isinstance(loaded, dict):
        raise ConfigError(f"{path}: expected a JSON object")
    _check_types(loaded, path)
    return _normalize_paths(loaded, os.path.dirname(os.path.abspath(path)))


def load_config(path: str | None = None, overrides: dict[str, str] | None = None) -> Config:
    """Defaults, then environment, then repo nvts.json, then --config, then CLI."""
    data: dict = {}
    for env_name, field_name in ENV_OVERRIDES.items():
        if os.environ.get(env_name):
            data[field_name] = os.environ[env_name]
    data = _normalize_paths(data)
    repo_file = REPO_ROOT / "nvts.json"
    if repo_file.is_file():
        data.update(_read_file(str(repo_file)))
    if path:
        # Named on the command line, so a missing file is an error.
        data.update(_read_file(path))
    if overrides:
        given = {k: v for k, v in overrides.items() if v}
        _check_types(given, "command line")
        data.update(_normalize_paths(given))
    return replace(Config(), **data)


def dump_config(cfg: Config) -> dict:
    out = {k: getattr(cfg, k) for k in cfg.__dataclass_fields__}
    # What the empty "work it out" fields came to.
    out["sdk_schema_dir"] = cfg.schema_dir
    out["mods_dir"] = cfg.live_mods_dir
    out["overwrite_dir"] = cfg.live_overwrite_dir
    return out
