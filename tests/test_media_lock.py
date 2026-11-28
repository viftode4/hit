import os
import selectors
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

from hit import media_lock


@unittest.skipUnless(os.name == "posix", "POSIX advisory locks are required")
class MediaLockTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.env = {**os.environ, "HOME": temporary.name, "PYTHONPATH": str(Path(media_lock.__file__).parents[1]),
                    media_lock.TIMEOUT_ENV: "8"}
        self.env.pop(media_lock.FD_ENV, None)

    @contextmanager
    def worker(self, program):
        launcher = """
import sys
from unittest.mock import patch
from hit import media_lock

# Lock behavior is independent of the host's current memory pressure.
with patch.object(media_lock.media_memory, "_snapshot", return_value={"pressure": "normal", "available_percent": 100}):
    exec(sys.argv[1])
"""
        with subprocess.Popen([sys.executable, "-c", launcher, program], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                              env=self.env) as worker:
            try:
                yield worker
            finally:
                if worker.poll() is None:
                    worker.kill()

    def read(self, stream):
        with selectors.DefaultSelector() as selector:
            selector.register(stream, selectors.EVENT_READ)
            self.assertTrue(selector.select(timeout=8), "worker made no progress")
        return stream.readline()

    def test_two_processes_serialize_and_report_the_holder(self):
        with self.worker("""
from hit import media_lock
import sys
with media_lock.hold("owner"):
    print("held", flush=True)
    sys.stdin.readline()
""") as owner:
            self.assertEqual(self.read(owner.stdout), "held\n")
            with self.worker("""
from hit import media_lock
with media_lock.hold("second"):
    print("entered", flush=True)
""") as second:
                notice = self.read(second.stderr)
                self.assertIn("queued", notice)
                self.assertIn(f"owner (PID {owner.pid}, running for ", notice)
                self.assertIsNone(second.poll())
                self.assertEqual(owner.communicate(input="release\n", timeout=8), ("", ""))
                self.assertEqual(second.communicate(timeout=8), ("entered\n", ""))

    def test_nested_child_reuses_descriptor_and_does_not_unlock_parent(self):
        with self.worker("""
from hit import media_lock
import subprocess
import sys

child = '''
from hit import media_lock
import os
with media_lock.hold("child", timeout=0) as delegated:
    assert delegated.fd == int(os.environ[media_lock.FD_ENV])
'''
with media_lock.hold("owner") as lease:
    with media_lock.hold("nested", timeout=0) as nested:
        assert nested is lease
    subprocess.run([sys.executable, "-c", child], check=True, timeout=5, **lease.child_kwargs())
    print("delegated", flush=True)
    sys.stdin.readline()
""") as owner:
            self.assertEqual(self.read(owner.stdout), "delegated\n")
            with self.worker("""
from hit import media_lock, store
import os
# A separate descriptor for the right inode is not the owner's lease.
fd = os.open(media_lock.LOCK_PATH, os.O_RDWR)
os.environ[media_lock.FD_ENV] = str(fd)
try:
    with media_lock.hold("second", timeout=.25):
        raise AssertionError("separate descriptor bypassed the lock")
except store.HitError as error:
    assert error.code == "media_lock_timeout"
    print(error)
finally:
    os.close(fd)
""") as second:
                out, err = second.communicate(timeout=8)
                self.assertEqual(second.returncode, 0, (out, err))
                self.assertIn("waited", out)
                self.assertIn(f"owner (PID {owner.pid}", out)

    def test_crashed_worker_releases_and_external_owner_is_reported(self):
        with self.worker("""
from hit import media_lock
import os
with media_lock.hold("crashed"):
    os._exit(12)
""") as crashed:
            self.assertEqual(crashed.wait(timeout=8), 12)
        with self.worker("""
from hit import media_lock
import fcntl
import sys
with media_lock.LOCK_PATH.open("a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    print("held", flush=True)
    sys.stdin.readline()
""") as legacy:
            self.assertEqual(self.read(legacy.stdout), "held\n")
            with self.worker("""
from hit import media_lock, store
try:
    with media_lock.hold("second", timeout=.25):
        raise AssertionError("entered the legacy lock")
except store.HitError as error:
    assert error.code == "media_lock_timeout"
    print(error)
""") as second:
                out, err = second.communicate(timeout=8)
                self.assertEqual(second.returncode, 0, (out, err))
                self.assertIn("external owner unknown", out)
                if sys.platform == "darwin" and Path("/usr/sbin/lsof").is_file():
                    self.assertIn(f"PID {legacy.pid}", out)

    def test_memory_rejection_releases_lock_before_any_work_starts(self):
        with self.worker("""
from unittest.mock import patch
from hit import media_lock, store
with patch.object(media_lock.media_memory, "preflight", side_effect=store.HitError("media_memory_pressure", "fixture")):
    try:
        with media_lock.hold("first"):
            raise AssertionError("inference started despite preflight")
    except store.HitError as error:
        assert error.code == "media_memory_pressure"
with patch.object(media_lock.media_memory, "preflight") as checked:
    with media_lock.hold("second", timeout=0):
        checked.assert_called_once_with("second")
""") as worker:
            out, err = worker.communicate(timeout=8)
            self.assertEqual(worker.returncode, 0, (out, err))
