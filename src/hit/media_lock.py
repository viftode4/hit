"""Serialize cooperating heavy inference jobs on this machine."""
from __future__ import annotations

import json
import math
import os
import stat
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

if __package__:
    from . import media_memory
    from .store import HitError
else:
    import media_memory
    from store import HitError

LOCK_PATH = Path.home() / ".local" / "share" / "hit" / "media-heavy-inference.lock"
FD_ENV = "HIT_MEDIA_LOCK_FD"
TIMEOUT_ENV = "HIT_MEDIA_LOCK_TIMEOUT"
DEFAULT_TIMEOUT = 7200
_active = threading.local()


@dataclass(frozen=True)
class Lease:
    fd: int | None

    def child_kwargs(self, env=None) -> dict:
        """Forward the lease only to a subprocess doing work for this job."""
        child_env = dict(os.environ if env is None else env)
        child_env.pop(FD_ENV, None)
        if self.fd is None:
            return {"env": child_env}
        child_env[FD_ENV] = str(self.fd)
        return {"env": child_env, "pass_fds": (self.fd,)}


def _inherit(fcntl) -> int | None:
    try:
        fd = int(os.environ.get(FD_ENV, ""))
        opened = os.fstat(fd) if fd >= 3 else None
        target = LOCK_PATH.lstat()
        if opened is not None and stat.S_ISREG(target.st_mode) and os.path.samestat(opened, target):
            # The same open file description succeeds. A different description
            # cannot enter while another process owns the advisory lock.
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
    except (OSError, ValueError, OverflowError):
        pass
    return None


def _holder(fd: int) -> str:
    try:
        info = json.loads(os.pread(fd, 2048, 0))
        pid, started, label = info["pid"], info["since"], info["job"]
        if type(pid) is int and pid > 0 and isinstance(label, str):
            os.kill(pid, 0)
            return f"{label} (PID {pid}, running for {max(0, time.time() - started):.0f}s)"
    except (OSError, KeyError, ValueError, TypeError, OverflowError):
        pass
    if sys.platform == "darwin":
        try:
            opened = subprocess.run(["/usr/sbin/lsof", "-nP", "-Fp", str(LOCK_PATH)], capture_output=True,
                                    text=True, timeout=1.5, check=False).stdout.splitlines()
            candidates = [line[1:] for line in opened if line.startswith("p") and line[1:].isdigit()
                          and int(line[1:]) != os.getpid()]
            if candidates:
                return f"external owner unknown (lock file also open in PID {', '.join(candidates[:5])})"
        except (OSError, subprocess.TimeoutExpired):
            pass
    return "external owner unknown"


def _wait(fd: int, fcntl, job: str, timeout: float) -> None:
    began = time.monotonic()
    last_notice = -30.0
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            elapsed = time.monotonic() - began
            if elapsed >= timeout:
                raise HitError("media_lock_timeout", f"{job} waited {elapsed:.1f}s for heavy inference. Holder: {_holder(fd)}.") from None
            if elapsed - last_notice >= 30:
                print(f"{job} queued for heavy inference ({elapsed:.0f}s waiting). Holder: {_holder(fd)}.",
                      file=sys.stderr, flush=True)
                last_notice = elapsed
            time.sleep(min(0.2, timeout - elapsed))


@contextmanager
def hold(job: str = "Hit", *, timeout: float | None = None):
    """Hold the per-user advisory lock until this job and its delegates finish."""
    if (existing := getattr(_active, "lease", None)) is not None:
        yield existing
        return
    try:
        import fcntl
    except ImportError:
        yield Lease(None)
        return

    inherited = _inherit(fcntl)
    if inherited is not None:
        _active.lease = Lease(inherited)
        try:
            yield _active.lease
        finally:
            del _active.lease
        return

    try:
        seconds = float(os.environ.get(TIMEOUT_ENV, DEFAULT_TIMEOUT) if timeout is None else timeout)
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError
    except (ValueError, TypeError, OverflowError):
        raise HitError("invalid_payload", f"{TIMEOUT_ENV} must be a finite nonnegative number of seconds.") from None
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(LOCK_PATH, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise HitError("io_error", f"Heavy inference lock must be a regular file: {LOCK_PATH}")
        _wait(fd, fcntl, job, seconds)
        try:
            media_memory.preflight(job)
            os.ftruncate(fd, 0)
            info = {"pid": os.getpid(), "since": time.time(), "job": job}
            os.write(fd, json.dumps(info).encode())
            _active.lease = Lease(fd)
            try:
                yield _active.lease
            finally:
                del _active.lease
        finally:
            os.ftruncate(fd, 0)
    finally:
        # Close without LOCK_UN. An in-flight delegate still owns the same
        # open file description, even if the launcher dies.
        os.close(fd)
