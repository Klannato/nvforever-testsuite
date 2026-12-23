"""One engine process at a time (runs are CPU/VRAM heavy), on Linux and Windows."""
from __future__ import annotations

import contextlib
import os
import sys
import time

from .config import Config

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

# Windows locks are mandatory, so lock a byte far past the owner text: another
# process can then still read who holds the lock.
_WIN_LOCK_OFFSET = 1 << 20


class EngineBusy(RuntimeError):
    pass


def _try_lock(fh) -> bool:
    try:
        if fcntl:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            fh.seek(_WIN_LOCK_OFFSET)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        return True
    except OSError:
        return False


def _unlock(fh) -> None:
    if fcntl:
        fcntl.flock(fh, fcntl.LOCK_UN)
    else:
        fh.seek(_WIN_LOCK_OFFSET)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)


@contextlib.contextmanager
def run_lock(cfg: Config, timeout: float | None = None, poll: float = 1.0):
    """Hold the suite's run lock; raise EngineBusy when it stays taken."""
    os.makedirs(cfg.artifacts_dir, exist_ok=True)
    path = os.path.join(cfg.artifacts_dir, "run.lock")
    timeout = cfg.lock_timeout if timeout is None else timeout
    deadline = time.monotonic() + timeout
    told = False
    with open(path, "a+", encoding="utf-8") as fh:
        while not _try_lock(fh):
            fh.seek(0)
            owner = fh.readline().strip()
            busy = f"another engine run holds {path}" + (f" ({owner})" if owner else "")
            if time.monotonic() >= deadline:
                raise EngineBusy(busy)
            if not told:
                told = True
                print(f"  {busy}; waiting up to {timeout:.0f}s for it", file=sys.stderr, flush=True)
            time.sleep(min(poll, max(0.05, deadline - time.monotonic())))
        try:
            fh.seek(0)
            fh.truncate()
            fh.write(f"pid {os.getpid()} since {time.strftime('%Y-%m-%dT%H:%M:%S')}\n")
            fh.flush()
            yield
        finally:
            _unlock(fh)
