import contextlib
import hashlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from hit import cli, ext_generate, ext_media, local_video_assets as assets, media_lock, store


class DownloadTest(unittest.TestCase):
    def test_resume_range_preserves_bytes_from_an_interrupted_append(self):
        full = b"0123456789"
        spec = assets.ModelFile("model.bin", len(full), hashlib.sha256(full).hexdigest(), "https://example.test/weights")
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            records = assets.file_parts(cache, spec)
            part, start, stop = records[0]
            part.write_bytes(full[:4])
            part.with_suffix(".headers").write_bytes(b"HTTP/2 206\r\nContent-Range: bytes 2-9/10\r\n")
            part.with_suffix(".incoming").write_bytes(full[2:7])

            def transfer(command, **kwargs):
                self.assertEqual(command[command.index("--range") + 1], "7-9")
                part.with_suffix(".headers").write_bytes(b"HTTP/2 206\r\nContent-Range: bytes 7-9/10\r\n")
                part.with_suffix(".incoming").write_bytes(full[7:])
                return subprocess.CompletedProcess(command, 0, b"", b"")

            with patch.object(assets.subprocess, "run", side_effect=transfer):
                self.assertEqual(assets.download_part(spec, part, start, stop, None), len(full))
            assets.assemble_file(cache, spec, records)
            self.assertEqual((cache / spec.path).read_bytes(), full)
            self.assertFalse(part.parent.exists())


class GenerationExportTest(unittest.TestCase):
    def test_export_reads_every_frame_and_keeps_source_path_in_local_recipe(self):
        try:
            ext_media._tool("ffmpeg")
            ext_media._tool("ffprobe")
        except store.HitError as error:
            self.skipTest(str(error))
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            source = cache / "still.ppm"
            source.write_bytes(b"P6\n32 32\n255\n" + b"\x18\x58\x81" * 32 * 32)
            out = cache / "generated"
            args = SimpleNamespace(model="wan", image=source, prompt="A test", width=32, height=32,
                                   frames=5, fps=24, seed=12, steps=None, verify=False, out=out,
                                   timeout=ext_generate.DEFAULT_INFERENCE_TIMEOUT, vae_mode="auto")

            def synthetic_backend(args, cache, plate, staging, prompt):
                command, transcode, commit = real_args(args, cache, plate, staging, prompt)
                make_frames = (
                    "from pathlib import Path;"
                    "from shutil import copyfile;"
                    "import sys;"
                    "[copyfile(sys.argv[1], Path(sys.argv[2]) / f'{i:05d}.png') for i in range(5)]"
                )
                return [sys.executable, "-c", make_frames, str(plate), str(staging / "frames")], transcode, commit

            real_args = ext_generate._generate_args
            with (
                patch.object(media_lock, "LOCK_PATH", cache / "inference.lock"),
                patch.object(ext_generate, "_missing", return_value=[]),
                patch.object(ext_generate, "_runtime_ready", return_value=True),
                patch.object(ext_generate, "_generate_args", side_effect=synthetic_backend),
            ):
                result = ext_generate._render(args, cache)
                with self.assertRaises(store.HitError):
                    ext_generate._render(args, cache)
            self.assertEqual(result["source_sha256"], assets.sha256(source))
            self.assertEqual(result["video_sha256"], assets.sha256(out / "clip.mp4"))
            self.assertEqual(result["frames"], 5)
            self.assertEqual(json.loads((out / "generation.json").read_bytes())["source"], str(source.resolve()))
            media = ext_media._probe(out / "clip.mp4")
            self.assertEqual(media["streams"][0]["nb_frames"], "5")
            self.assertTrue(json.loads(media["format"]["tags"]["comment"])["ai_generated"])
            self.assertNotIn(str(source), media["format"]["tags"]["comment"])


class NativeGenerationTest(unittest.TestCase):
    def test_wan_vae_modes_and_timeout_are_validated_and_forwarded(self):
        parser = cli.build_parser()
        common = ["generate", "clip", "still.png", "--prompt", "Move the camera", "--out", "clip"]
        defaults = parser.parse_args(common)
        ext_generate._validate(defaults)
        self.assertEqual((defaults.model, defaults.width, defaults.height, defaults.frames, defaults.fps),
                         ("ltx", 384, 384, 25, 12))
        for mode, backend in (("auto", "MTL0"), ("tiled", "MTL0"), ("cpu", "diffusion=MTL0,te=MTL0,vae=cpu")):
            with self.subTest(mode=mode):
                args = parser.parse_args([*common, "--model", "wan", "--vae-mode", mode, "--timeout", "90.5"])
                prompt = ext_generate._validate(args)
                command, _, _ = ext_generate._generate_args(args, Path("cache"), Path("source"), Path("stage"), prompt)
                self.assertEqual(args.timeout, 90.5)
                self.assertEqual(command[command.index("--backend") + 1], backend)
                self.assertEqual("--vae-tiling" in command, mode == "tiled")
                if mode == "tiled":
                    self.assertIn("--temporal-tiling", command)
                    self.assertIn("256x256", command)
                    self.assertIn("temporal_tile_frames=4,temporal_decode_frames=1", command)
        for flags, reason in ((["--timeout", "nan"], "finite positive"),
                              (["--timeout", "0"], "finite positive"),
                              (["--vae-mode", "cpu"], "Only Wan")):
            args = parser.parse_args([*common, "--model", "ltx", *flags])
            with self.assertRaisesRegex(store.HitError, reason):
                ext_generate._validate(args)

    def test_timeout_reports_steps_and_decode_then_keeps_a_private_log(self):
        backend = (
            "import signal,sys,time\n"
            "def stop(*_):\n print('backend received SIGTERM', flush=True)\n sys.exit(0)\n"
            "signal.signal(signal.SIGTERM, stop)\n"
            "print('[I] sampling started: method=euler, steps=2', flush=True)\n"
            "sys.stdout.write('\\r  |====>  | 1/2 - 1s/it\\x1b[K'); sys.stdout.flush()\n"
            "print('[I] sampling completed, taking 2s', flush=True)\n"
            "time.sleep(20)\n"
        )
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stderr(io.StringIO()) as messages:
            root = Path(directory)
            log = root / "backend.log"
            out = root / "output"
            with patch.object(ext_generate, "PROGRESS_INTERVAL", 0.01), self.assertRaises(store.HitError) as raised:
                ext_generate._run_backend([sys.executable, "-c", backend], log, os.environ, media_lock.Lease(None),
                                          "wan", 0.7)
            retained = ext_generate._retain_failure_log(log, out, raised.exception)
            self.assertEqual(retained.code, "generation_timeout")
            self.assertEqual(retained.details["stage"], "VAE decode")
            self.assertEqual(retained.details["timeout_seconds"], 0.7)
            self.assertIn("--vae-mode tiled", retained.message)
            saved = Path(retained.details["backend_log"])
            self.assertEqual(saved.parent, out.parent)
            self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
            self.assertIn("backend received SIGTERM", saved.read_text())
            self.assertFalse(out.exists())
            self.assertIn("denoising step 1/2", messages.getvalue())
            self.assertGreaterEqual(messages.getvalue().count("VAE decode"), 2)

    def test_sigterm_stops_an_active_backend_and_reports_the_interrupted_phase(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "backend.log"
            parent = f"""
import json, os, sys
from pathlib import Path
from hit import ext_generate, media_lock, store
code = 'import signal, sys, time; signal.signal(signal.SIGTERM, lambda *_: sys.exit(0)); print(\"[Decoding video (--no-audio)] ...\", flush=True); time.sleep(20)'
try:
    ext_generate._run_backend([sys.executable, '-c', code], Path({str(log)!r}), os.environ,
                              media_lock.Lease(None), 'ltx', 15)
except store.HitError as error:
    print(json.dumps([error.code, error.details]))
"""
            with subprocess.Popen([sys.executable, "-c", parent], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  env={**os.environ, "PYTHONPATH": str(Path(ext_generate.__file__).resolve().parents[1])},
                                  text=True) as process:
                try:
                    until = time.monotonic() + 4
                    while not (log.exists() and "[Decoding video" in log.read_text()):
                        self.assertLess(time.monotonic(), until, "backend did not reach decode")
                        time.sleep(0.02)
                    process.send_signal(signal.SIGTERM)
                    output, warnings = process.communicate(timeout=5)
                finally:
                    if process.poll() is None:
                        process.kill()
                self.assertEqual(json.loads(output), ["generation_interrupted", {"stage": "VAE decode"}])
                self.assertIn("VAE decode", warnings)
