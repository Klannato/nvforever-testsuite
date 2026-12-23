"""Configuration for the NVForever test suite.

Path values are expanded to absolute paths once at load time, so the engine
can be launched from its own working directory later. Values come from, in
increasing priority:

1. the generic defaults below,
2. ``NVTS_*`` environment variables (see ``ENV_OVERRIDES``),
3. ``nvts.json`` in the repository root (gitignored; copy ``nvts.example.json``),
4. ``--config <file>`` on the command line,
5. explicit command-line options (``--engine-dir`` and friends).
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
# Environment variable -> Config field. Useful for CI without a config file.
ENV_OVERRIDES = {
    "NVTS_ENGINE_DIR": "engine_dir",
    "NVTS_DATA_DIR": "data_dir",
    "NVTS_PROFILE_DIR": "profile_dir",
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
    "view_dir",
    "template_profile_dir",
    "artifacts_dir",
    "tmp_dir",
    "golden_dir",
    "cases_dir",
    "recorder_dir",
    "required_mount",
}


def _default_tmp_dir() -> str:
    return os.path.join(tempfile.gettempdir(), "nvts")


@dataclass
class Config:
    # Engine and game data. These three have no generic defaults: point them
    # at your NVForever engine, Fallout New Vegas Data_Core and MO2 profile.
    engine_dir: str = ""
    data_dir: str = ""
    profile_dir: str = ""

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
    sdk_schema_dir: str = ""  # derived: engine_dir/schemas
    run_timeout_slack: int = 240
    retries: int = 1
    bisect_on_fail: bool = False
    bisect_max_runs: int = 14

    # Keys used by the recorder code mod (both unbound in the stock ini).
    mark_key: str = "F10"
    stop_key: str = "F11"
    # Permissions granted to the recorder code mod in the throwaway home.
    # Empty means: take exactly the set the code mod declares in codemod.toml
    # (the engine only approves a code mod when the granted set matches).
    recorder_permissions: str = ""
    recorder_id: str = "nvf-recorder"

    extra_env: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.sdk_schema_dir and self.engine_dir:
            self.sdk_schema_dir = os.path.join(self.engine_dir, "schemas")

    @property
    def engine(self) -> str:
        return os.path.join(self.engine_dir, "nvforever") if self.engine_dir else ""

    @property
    def fnvtool(self) -> str:
        return os.path.join(self.engine_dir, "fnvtool") if self.engine_dir else ""

    @property
    def live_nvforever_home(self) -> str:
        """The live profile's NVForever home (read as a seed, never written)."""
        return os.path.join(self.profile_dir, "NVForever") if self.profile_dir else ""

    @property
    def live_mods_dir(self) -> str:
        return os.path.join(self.profile_dir, "mods") if self.profile_dir else ""

    @property
    def live_saves_dir(self) -> str:
        home = self.live_nvforever_home
        return os.path.join(home, "saves") if home else ""

    def with_overrides(self, **kwargs: str) -> "Config":
        return replace(self, **{k: v for k, v in kwargs.items() if v is not None})


def _normalize_paths(data: dict) -> dict:
    out = {}
    for key, value in data.items():
        if isinstance(value, str) and key in PATH_FIELDS and value:
            out[key] = os.path.abspath(os.path.expanduser(value))
        else:
            out[key] = value
    return out


def load_config(path: str | None = None, overrides: dict[str, str] | None = None) -> Config:
    """Defaults, then environment, then repo nvts.json, then --config, then CLI."""
    data: dict = {}
    for env_name, field_name in ENV_OVERRIDES.items():
        if env_name in os.environ:
            data[field_name] = os.environ[env_name]
    for candidate in (REPO_ROOT / "nvts.json", Path(path) if path else None):
        if candidate and Path(candidate).is_file():
            with open(candidate, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if not isinstance(loaded, dict):
                raise ValueError(f"{candidate}: expected a JSON object")
            data.update(loaded)
    cfg = Config()
    known = {f for f in cfg.__dataclass_fields__}
    unknown = sorted(set(data) - known)
    if unknown:
        raise ValueError(f"unknown config keys: {', '.join(unknown)}")
    data = _normalize_paths(data)
    cfg = replace(cfg, **data)
    if overrides:
        bad = sorted(set(overrides) - known)
        if bad:
            raise ValueError(f"unknown config overrides: {', '.join(bad)}")
        cfg = replace(cfg, **_normalize_paths({k: v for k, v in overrides.items() if v}))
    cfg.__post_init__()
    return cfg


def dump_config(cfg: Config) -> dict:
    return {k: getattr(cfg, k) for k in cfg.__dataclass_fields__}
