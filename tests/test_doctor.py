import hashlib
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hit import doctor, ext_media, ext_sound, speech_analysis, speech_models, studio_stabilize


class DoctorTest(unittest.TestCase):
    def test_ffmpeg_path_failure_and_working_hit_override_are_distinct(self):
        with (
            patch.object(doctor.shutil, "which", side_effect=lambda name: f"/old/bin/{name}"),
            patch.object(ext_media, "_tool", side_effect=lambda name: str(ext_media.FULL / name)),
            patch.object(doctor, "_run_ok", side_effect=lambda args: args[0].startswith(str(ext_media.FULL))),
        ):
            result = doctor._media_binaries(darwin=True)
        self.assertEqual(result["ffmpeg"]["path_default"], {"path": "/old/bin/ffmpeg", "runnable": False})
        self.assertEqual(result["ffmpeg"]["hit_selected"], {"path": str(ext_media.FULL / "ffmpeg"), "runnable": True})
        self.assertIn(str(ext_media.FULL), result["path_fix"])

    def test_non_apple_platform_reports_native_backends_unavailable(self):
        with (
            patch.object(doctor.platform, "system", return_value="Linux"),
            patch.object(doctor.platform, "machine", return_value="x86_64"),
        ):
            status = doctor.inspect()
        capabilities = {item["id"]: item for item in status["capabilities"]}
        self.assertFalse(status["platform"]["apple_silicon_macos"])
        for key in ("metal_studio", "parallax", "vision_matte", "sam2", "rvm", "generate_wan", "generate_ltx",
                    "image_edit", "apple_speech", "parakeet_mlx", "whisper_mlx", "sound_music", "sound_music_ace",
                    "sound_sfx", "sound_stems", "sound_beats", "sound_voice"):
            self.assertEqual(capabilities[key]["state"], "unavailable")
            self.assertIsNone(capabilities[key]["setup_command"])

    def test_sound_reports_model_parts_core_dependencies_and_media_readiness(self):
        needs = {
            "music": ["core", "generate"], "music --backend ace": ["ace"], "sfx": ["core", "generate"],
            "stems": ["core", "stems"], "beats": ["core", "beats"], "voice": ["core", "voice"],
        }
        parts = {
            name: {"what": name, "ready": False, "path": f"/sound/{name}",
                   "setup_command": f"hit sound setup --part {name}"}
            for name in ("core", "generate", "ace", "stems", "beats", "voice")
        }
        parts["stems"]["files"] = [{"path": "/sound/stems/weights.safetensors", "bytes": 32, "present": True}]
        parts["ace"].update(binary="/sound/ace/ace-synth", binary_present=True)
        report = {"apple_silicon": True, "parts": parts, "commands": {
            name: {"needs": dependencies} for name, dependencies in needs.items()
        }}

        with patch.object(ext_sound, "status", return_value=report) as status:
            cold = {item["id"]: item for item in doctor._sound(True, None)}
            status.assert_called_once_with(probe_memory=False)
            self.assertEqual(cold["sound_music"]["state"], "needs_setup")
            self.assertEqual(cold["sound_music_ace"]["state"], "partial")
            self.assertEqual(cold["sound_sfx"]["setup_command"], "hit sound setup --part generate")
            self.assertEqual(cold["sound_stems"]["state"], "partial")
            self.assertEqual(cold["sound_stems"]["components"][2]["expected_bytes"], 32)

            parts["voice"]["ready"] = True
            partial = {item["id"]: item for item in doctor._sound(True, None)}
            self.assertEqual(partial["sound_voice"]["state"], "partial")
            self.assertEqual(partial["sound_voice"]["setup_command"], "hit sound setup --part core")

            for part in parts.values():
                part["ready"] = True
            ready = doctor._sound(True, None)
            self.assertTrue(all(item["state"] == "ready" for item in ready))
            self.assertTrue(all(item["setup_command"] is None for item in ready))
            missing_media = doctor._sound(False, "brew install ffmpeg-full")
            self.assertTrue(all(item["state"] == "partial" for item in missing_media))
            self.assertTrue(all(item["setup_command"] == "brew install ffmpeg-full" for item in missing_media))

    def test_gyroflow_readiness_uses_bundle_metadata_without_execution(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(ext_media, "_run", side_effect=AssertionError):
            root = Path(directory)
            path = root / "Gyroflow.app" / "Contents" / "MacOS" / "gyroflow"
            path.parent.mkdir(parents=True)
            path.write_text("#!/bin/sh\nexit 91\n")
            path.chmod(0o755)
            plist = path.parent.parent / "Info.plist"
            for version, state, capability in (
                ("1.7.0", "ready", "ready"),
                ("1.6.3", "unsupported_version", "needs_setup"),
                ("unknown", "version_unverified", "partial"),
            ):
                with self.subTest(version=version):
                    with plist.open("wb") as stream:
                        plistlib.dump({"CFBundleIdentifier": "xyz.gyroflow", "CFBundleShortVersionString": version}, stream)
                    status = studio_stabilize.tool_status(path)
                    self.assertEqual(status["state"], state)
                    report = doctor._stabilize({**status, "path": str(path)}, True)
                    self.assertEqual(report["state"], capability)
                    if state == "ready":
                        self.assertEqual(report["components"][0]["version"], "1.7.0")
                    elif state == "unsupported_version":
                        self.assertIn("1.6.3", report["detail"])
                        with self.assertRaisesRegex(doctor.store.HitError, "1.7 or newer"):
                            studio_stabilize._tool(path)
            plist.write_text('<?xml version="1.0"?><plist><dict><')
            self.assertEqual(studio_stabilize.tool_status(path)["state"], "version_unverified")
            bare_cli = root / "gyroflow"
            bare_cli.touch()
            self.assertEqual(studio_stabilize.tool_status(bare_cli)["state"], "version_unverified")
            missing = doctor._stabilize({**studio_stabilize.tool_status(None), "path": None}, True)
            self.assertEqual(missing["state"], "needs_setup")
            self.assertIsNone(missing["setup_command"])
            self.assertEqual(missing["setup_url"], studio_stabilize.RELEASE_URL)

    def test_clean_home_status_is_read_only_and_in_schema(self):
        source = Path(doctor.__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            profile = Path(directory)
            home = profile / "home"
            cwd = profile / "work"
            home.mkdir()
            cwd.mkdir()
            env = {"HOME": str(home), "USERPROFILE": str(home), "PATH": os.defpath, "PYTHONPATH": str(source)}
            command = [sys.executable, "-B", "-m", "hit.cli"]
            result = subprocess.run(command + ["doctor", "--locale", "zz-ZZ"], capture_output=True,
                                    text=True, cwd=cwd, env=env, check=True)
            schema = subprocess.run(command + ["schema"], capture_output=True, text=True, cwd=cwd, env=env, check=True)
            self.assertEqual(result.stderr, "")
            report = json.loads(result.stdout)
            self.assertEqual(report["command"], "doctor")
            self.assertIn("doctor", json.loads(schema.stdout)["data"]["commands"])
            models = {item["id"]: item for item in report["data"]["capabilities"]}
            expected = "needs_setup" if report["data"]["platform"]["apple_silicon_macos"] else "unavailable"
            self.assertEqual(models["generate_wan"]["state"], expected)
            self.assertEqual(models["generate_ltx"]["state"], expected)
            self.assertEqual(models["sam2"]["state"], expected)
            self.assertEqual(models["rvm"]["state"], expected)
            self.assertEqual(models["parallax"]["state"], expected)
            for key in ("sound_music", "sound_music_ace", "sound_sfx", "sound_stems", "sound_beats", "sound_voice"):
                self.assertEqual(models[key]["state"], expected)
            self.assertIn("Hit doctor", doctor.human(report["data"]))
            self.assertEqual(models["apple_speech"]["models"][0]["requested_locale"], "zz-ZZ")
            self.assertEqual(list(home.iterdir()), [])
            self.assertEqual(list(cwd.iterdir()), [])

    def test_apple_status_only_reports_missing_locale_and_exact_first_use(self):
        def probe(args, **options):
            self.assertEqual(args[-2:], ["--asset-status", "en-US"])
            self.assertEqual(options["env"]["HOME"], options["cwd"])
            self.assertEqual(options["env"]["TMPDIR"], options["cwd"])
            return subprocess.CompletedProcess(args, 0, stdout='{"locale":"en-US","asset_status":"supported"}')

        with (
            patch.object(speech_analysis, "apple_supported", return_value=True),
            patch.object(speech_analysis.shutil, "which", return_value="/usr/bin/swift"),
            patch.object(speech_analysis.subprocess, "run", side_effect=probe),
        ):
            result = doctor._speech("en-US", {"parakeet-mlx": {"path": None}, "mlx_whisper": {"path": None},
                                    "ffmpeg": {"path_default": {"path": None, "runnable": False}}},
                                    False, True, True)[0]
        self.assertEqual(result["state"], "partial")
        self.assertEqual(result["models"][0]["locale"], "en-US")
        self.assertEqual(result["setup_command"], "hit transcribe INPUT --backend apple --lang en-US --install-asset --out WORDS.json")

    def test_mlx_readiness_requires_verified_config_weights_and_cli(self):
        model = ext_media.MLX_WHISPER_MODEL
        revision = "0" * 40
        content = {"config.json": b"{}", "weights.safetensors": b"weights"}
        expected = {name: (len(data), hashlib.sha256(data).hexdigest()) for name, data in content.items()}
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / "models--mlx-community--whisper-large-v3-turbo"
            snapshot = repo / "snapshots" / revision
            snapshot.mkdir(parents=True)
            (repo / "refs").mkdir()
            (repo / "refs/main").write_text(revision)
            for name, data in content.items():
                (snapshot / name).write_bytes(data)
            with (
                patch.dict(os.environ, {"HF_HUB_CACHE": directory}, clear=True),
                patch.dict(speech_models.MODEL_FILES, {model: (revision, expected)}),
                patch.object(speech_models, "_supported_cli", return_value=True) as probe,
            ):
                self.assertTrue(speech_models.inspect("/bin/whisper", parakeet=False, apple=True)["runtime_verified"])
                probe.assert_called_once_with("/bin/whisper", False, False)
                (snapshot / "weights.safetensors").write_bytes(b"garbage")
                result = speech_models.inspect("/bin/whisper", parakeet=False, apple=True)
                self.assertFalse(result["runtime_verified"])
                self.assertFalse(result["model"]["files"][1]["present"])
