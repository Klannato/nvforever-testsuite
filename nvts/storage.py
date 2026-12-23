"""Storage guards for artifacts and scratch space.

By default artifacts simply go to the configured folders. For large modpacks
and long recordings you can set ``required_mount`` to a mounted disk; the suite
then refuses to run if that mount is missing or if artifacts/tmp are not under
it, instead of silently filling the root filesystem.
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass

from .config import Config


class StorageError(RuntimeError):
    pass


@dataclass
class Space:
    path: str
    free_gb: float
    total_gb: float


def ensure_storage(cfg: Config) -> None:
    """Validate configured storage directories and create them if needed."""
    mount = cfg.required_mount
    if mount:
        if not os.path.ismount(mount):
            raise StorageError(
                f"required storage mount {mount} is not mounted; refusing to write artifacts elsewhere"
            )
        mount_real = os.path.realpath(mount)
        for path, what in ((cfg.artifacts_dir, "artifacts"), (cfg.tmp_dir, "tmp")):
            real = os.path.realpath(path)
            if real != mount_real and not real.startswith(mount_real + os.sep):
                raise StorageError(
                    f"{what} dir {path} is not under required mount {mount}; "
                    "set artifacts_dir/tmp_dir under it or clear required_mount"
                )
            try:
                os.makedirs(real, exist_ok=True)
            except OSError as exc:
                raise StorageError(f"cannot create {what} dir {path}: {exc}") from exc
    else:
        for path, what in ((cfg.artifacts_dir, "artifacts"), (cfg.tmp_dir, "tmp")):
            try:
                os.makedirs(path, exist_ok=True)
            except OSError as exc:
                raise StorageError(f"cannot create {what} dir {path}: {exc}") from exc
    if not os.path.isdir(cfg.tmp_dir):
        raise StorageError(f"tmp dir {cfg.tmp_dir} does not exist")


def space(path: str) -> Space:
    usage = shutil.disk_usage(path)
    return Space(path, round(usage.free / 1e9, 1), round(usage.total / 1e9, 1))


def prune(cfg: Config, keep_runs: int = 20, keep_recordings: int = 10, keep_batches: int = 40) -> list[str]:
    """Delete the oldest run/recording/batch folders, keeping the newest N of each."""
    removed: list[str] = []
    groups = (
        (os.path.join(cfg.artifacts_dir, "runs"), keep_runs),
        (os.path.join(cfg.artifacts_dir, "recordings"), keep_recordings),
        (os.path.join(cfg.artifacts_dir, "batches"), keep_batches),
    )
    for root, keep in groups:
        if not os.path.isdir(root):
            continue
        entries = [
            os.path.join(root, name)
            for name in os.listdir(root)
            if os.path.isdir(os.path.join(root, name))
        ]
        entries.sort(key=os.path.getmtime, reverse=True)
        for path in entries[max(keep, 0):]:
            shutil.rmtree(path, ignore_errors=True)
            removed.append(path)
    # Bisection scratch views are safe to drop whenever no run is active.
    for path in (cfg.view_dir + "-bisect",):
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
            removed.append(path)
    return removed
