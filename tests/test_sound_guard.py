import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from hit import ext_sound, media_lock


class SoundGuardTest(unittest.TestCase):
    def test_ready_kokoro_snapshot_synthesizes_timed_speech(self):
        if not ext_sound.status(probe_memory=False)["commands"]["voice"]["ready"]:
            self.skipTest("requires the local Hit sound runtime and pinned Kokoro snapshot")
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {media_lock.TIMEOUT_ENV: "30"}):
            result = ext_sound.voice("Hello.", None, ext_sound._voices()[0], 1.0, Path(directory) / "voice")
            with wave.open(result["file"], "rb") as audio:
                self.assertEqual((audio.getnchannels(), audio.getframerate()), (1, 24000))
                self.assertGreater(audio.getnframes(), 0)
            self.assertIsNotNone(result["integrated_lufs"])
            self.assertGreater(result["words"][0]["end"], result["words"][0]["start"])

    def test_status_checks_pinned_voice_files_without_memory_probe(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            with (patch.dict(os.environ, {"HIT_SOUND_HOME": str(home), "HIT_AUDIO_HOME": str(home / "ace")}),
                  patch.object(ext_sound, "KOKORO_FILES", [("config.json", 2), ("kokoro-v1_0.safetensors", 3)]),
                  patch.object(ext_sound, "_free_memory_percent", side_effect=AssertionError("probed memory")),
                  patch.object(ext_sound.media, "_tool", return_value="ffmpeg")):
                python = ext_sound._python()
                python.parent.mkdir(parents=True)
                python.touch(mode=0o700)
                (python.parent.parent / ".hit-requirements").write_text(ext_sound._sha256(ext_sound.REQUIREMENTS))
                snapshot = ext_sound._kokoro_snapshot()
                (snapshot / "voices").mkdir(parents=True)
                voice = snapshot / "voices/af_test.safetensors"
                voice.write_bytes(b"voice")
                config = snapshot / "config.json"
                config.write_bytes(b"{}")
                weights = snapshot / "kokoro-v1_0.safetensors"
                for payload, ready in ((b"", False), (b"abc", True)):
                    weights.write_bytes(payload)
                    status = ext_sound.status(probe_memory=False)
                    self.assertIsNone(status["memory_free_percent"])
                    self.assertEqual(status["commands"]["voice"]["ready"], ready)
                voice.write_bytes(b"")
                self.assertFalse(ext_sound.status(probe_memory=False)["commands"]["voice"]["ready"])

    def test_matching_runtime_checkout_is_required_with_installed_weights(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = {"generate": [("models/sa3/example.npz", 3, "", "")],
                     "ace": [("example.gguf", 3, "", "")]}
            with (patch.dict(os.environ, {"HIT_SOUND_HOME": str(root / "sound"), "HIT_AUDIO_HOME": str(root / "ace")}),
                  patch.object(ext_sound, "FILES", files),
                  patch.object(ext_sound, "_checkout_commit") as checkout):
                for executable in (ext_sound._python(), ext_sound._ace_home() / "acestep.cpp/build/ace-synth"):
                    executable.parent.mkdir(parents=True, exist_ok=True)
                    executable.touch(mode=0o700)
                runtime = ext_sound._sa3_runtime()
                script = runtime / "scripts/sa3_mlx.py"
                script.parent.mkdir(parents=True)
                script.touch()
                paths = [ext_sound._home() / files["generate"][0][0],
                         ext_sound._ace_home() / "models" / files["ace"][0][0]]
                for asset in paths:
                    asset.parent.mkdir(parents=True)
                    asset.write_bytes(b"new")
                link = runtime / "models/mlx/example.npz"
                link.parent.mkdir(parents=True)
                link.symlink_to(paths[0])
                for commit, part, ready in ((ext_sound.SA3_COMMIT, "generate", True),
                                            (ext_sound.ACE_COMMIT, "ace", True),
                                            ("other revision", "generate", False),
                                            ("other revision", "ace", False)):
                    checkout.return_value = commit
                    state = ext_sound._part_state(part)
                    self.assertEqual(state["ready"], ready)
                    self.assertEqual(state["runtime_present"], ready)
                checkout.return_value = ext_sound.SA3_COMMIT
                link.unlink()
                link.symlink_to(paths[1])  # Same size but a different file.
                self.assertFalse(ext_sound._part_state("generate")["ready"])

    @unittest.skipUnless(os.name == "posix", "POSIX advisory locks are required")
    def test_abc_delegate_retains_lease_after_sound_launcher_exits(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            delegate = root / "delegate.py"
            delegate.write_text("""
import json
import os
import sys
import time
from pathlib import Path
from hit import media_lock

args = json.loads(Path(sys.argv[2]).read_text())
with media_lock.hold("ABC delegate", timeout=0) as lease:
    assert lease.fd == int(os.environ[media_lock.FD_ENV])
    Path(args["ready"]).write_text(str(os.getpid()))
    for _ in range(400):
        if Path(args["release"]).exists():
            break
        time.sleep(.02)
Path(args["finished"]).touch()
""")
            environment = {**os.environ, "HOME": directory, "TMPDIR": directory,
                           "PYTHONPATH": str(Path(media_lock.__file__).parents[1])}
            environment.pop(media_lock.FD_ENV, None)
            launcher_code = """
import json
import sys
from pathlib import Path
from unittest.mock import patch
from hit import ext_sound, media_lock

with (patch.object(ext_sound, "_python", return_value=Path(sys.executable)),
      patch.object(ext_sound, "_need"),
      patch.object(ext_sound, "WORKER", Path(sys.argv[1])),
      patch.object(media_lock.media_memory, "preflight")):
    with media_lock.hold("ABC sound launcher", timeout=1):
        ext_sound._worker("voice", json.loads(sys.argv[2]), timeout=10)
"""
            contender_code = """
import sys
from unittest.mock import patch
from hit import media_lock, store
with patch.object(media_lock.media_memory, "preflight"):
    try:
        with media_lock.hold("ABC contender", timeout=float(sys.argv[1])):
            print("entered")
    except store.HitError as exc:
        print(exc.code)
"""
            ready, release, finished = [root / item for item in ("ready", "release", "finished")]
            request = json.dumps({name: str(path) for name, path in
                                  (("ready", ready), ("release", release), ("finished", finished))})
            with subprocess.Popen([sys.executable, "-c", launcher_code, str(delegate), request],
                                  env=environment, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as launcher:
                try:
                    for _ in range(300):
                        if ready.is_file() or launcher.poll() is not None:
                            break
                        time.sleep(.02)
                    self.assertTrue(ready.is_file(), "sound delegate never received its inherited lease")
                    launcher.kill()
                    launcher.wait(timeout=5)
                    contested = subprocess.run([sys.executable, "-c", contender_code, ".3"], env=environment,
                                               capture_output=True, text=True, timeout=5, check=True)
                    self.assertEqual(contested.stdout.strip(), "media_lock_timeout")
                finally:
                    release.touch()
                    if launcher.poll() is None:
                        launcher.kill()
            entered = subprocess.run([sys.executable, "-c", contender_code, "3"], env=environment,
                                     capture_output=True, text=True, timeout=5, check=True)
            self.assertEqual(entered.stdout.strip(), "entered")
            self.assertTrue(finished.is_file())
