"""Storage guards for artifacts and scratch space.

By default artifacts simply go to the configured folders. For large modpacks
and long recordings you can set ``required_mount`` to a mounted disk; the suite
then refuses to run if that mount is missing or if artifacts/tmp are not under
it, instead of silently filling the root filesystem.
"""
from __future__ import annotations

import os
import shutil
import stat
from dataclasses import dataclass

from .config import Config
from .lock import run_lock


class StorageError(RuntimeError):
    pass


@dataclass
class Space:
    path: str
    free_gb: float
    total_gb: float


def is_under(path: str, root: str) -> bool:
    """Whether ``path`` is ``root`` or inside it, links resolved."""
    path, root = (os.path.normcase(os.path.realpath(p)) for p in (path, root))
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:  # different drives
        return False


def ensure_storage(cfg: Config) -> None:
    """Validate configured storage directories and create them if needed."""
    dirs = ((cfg.artifacts_dir, "artifacts"), (cfg.tmp_dir, "tmp"))
    mount = cfg.required_mount
    if mount and not os.path.ismount(mount):
        raise StorageError(
            f"required storage mount {mount} is not mounted; refusing to write artifacts elsewhere"
        )
    for path, what in dirs:
        if mount and not is_under(path, mount):
            raise StorageError(
                f"{what} dir {path} is not under required mount {mount}; "
                "set artifacts_dir/tmp_dir under it or clear required_mount"
            )
        try:
            os.makedirs(path, exist_ok=True)
        except OSError as exc:
            raise StorageError(f"cannot create {what} dir {path}: {exc}") from exc
    if "," in cfg.artifacts_dir:
        # NVF_PLAY_TEST_SHOTS is a comma-separated list of <seconds>:<path>.
        raise StorageError(f"artifacts dir {cfg.artifacts_dir} must not contain a comma")


def space(path: str) -> Space:
    usage = shutil.disk_usage(path)
    return Space(path, round(usage.free / 1e9, 1), round(usage.total / 1e9, 1))


def remove_tree(path: str) -> str:
    """Delete a folder; the reason when something could not be deleted, else "".

    Windows does not delete read-only files, and Mod Organizer marks some that
    way. The mark is taken off here unless the file is also somebody else's: a
    hard link in a view shares its attributes with the live mod.
    """
    errors: list[str] = []

    def retry(delete, p, info):
        try:
            st = os.lstat(p)
            if stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and not st.st_mode & stat.S_IWRITE:
                os.chmod(p, stat.S_IWRITE)
                delete(p)
                return
        except OSError:
            pass
        errors.append(f"{p}: {info[1]}")

    shutil.rmtree(path, onerror=retry)
    return errors[0] if errors else ""


def prune(
    cfg: Config, keep_runs: int = 20, keep_recordings: int = 10, keep_batches: int = 40
) -> tuple[list[str], list[str]]:
    """Delete the oldest run/recording/batch folders, keeping the newest N of each.

    Returns what was removed and what could not be. Takes the run lock, so it
    never deletes the folder of a run that is still going.
    """
    from .view import is_view

    removed: list[str] = []
    failed: list[str] = []

    def drop(path: str) -> None:
        reason = remove_tree(path)
        if reason:
            failed.append(reason)
        else:
            removed.append(path)

    groups = (
        (os.path.join(cfg.artifacts_dir, "runs"), keep_runs),
        (os.path.join(cfg.artifacts_dir, "recordings"), keep_recordings),
        (os.path.join(cfg.artifacts_dir, "batches"), keep_batches),
    )
    with run_lock(cfg, timeout=0):
        for root, keep in groups:
            if not os.path.isdir(root):
                continue
            entries = [e.path for e in os.scandir(root) if e.is_dir(follow_symlinks=False)]
            entries.sort(key=os.path.getmtime, reverse=True)
            for path in entries[max(keep, 0):]:
                drop(path)
        # Bisection scratch views are safe to drop whenever no run is active.
        if is_view(cfg.view_dir + "-bisect"):
            drop(cfg.view_dir + "-bisect")
    return removed, failed
