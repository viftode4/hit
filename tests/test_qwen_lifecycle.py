import hashlib
import os
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from hit import ext_image, media_lock, qwen_edit


SERVER = """\
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import sys


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({'system': {'argv': sys.argv, 'pid': os.getpid()},
                                    'devices': [{'type': 'mps'}]}).encode())


HTTPServer(('127.0.0.1', int(sys.argv[sys.argv.index('--port') + 1])), Handler).serve_forever()
"""


class QwenLifecycleTest(unittest.TestCase):
    def test_image_edit_marks_the_bytes_of_the_published_png(self):
        payload = b"generated image fixture"
        def generate(command, **kwargs):
            Path(command[command.index("--out") + 1]).write_bytes(payload)
            return SimpleNamespace(returncode=0, stdout='{"ok": true, "seed": 1, "seconds": 0.2}')

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "source.jpg", root / "edit"
            source.write_bytes(b"source")
            args = SimpleNamespace(ref=[source], prompt="Warm light", width=16, height=16,
                                   steps=4, seed=1, full=False, out=output)
            status = {"ready": True, "runtime": tmp, "model_config": None}
            probe = {"streams": [{"codec_type": "video", "codec_name": "png", "width": 16, "height": 16}]}
            with (patch.object(ext_image.studio_qwen, "status", return_value=status),
                  patch.object(media_lock, "hold", return_value=nullcontext(media_lock.Lease(None))),
                  patch.object(ext_image.subprocess, "run", side_effect=generate),
                  patch.object(ext_image.media, "_probe", return_value=probe)):
                result = ext_image.image_edit(args)
            picture = Path(result["image"])
            self.assertEqual(result["image_sha256"], hashlib.sha256(payload).hexdigest())
            self.assertTrue(ext_image.media_provenance.has_sidecar(picture, result["image_sha256"]))
            self.assertFalse(ext_image.media_provenance.has_sidecar(picture, hashlib.sha256(b"replacement").hexdigest()))

    def test_one_edit_process_and_directories_are_removed_on_success_and_failure(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "main.py").write_text(SERVER)
            python = root / ".venv/bin/python"
            python.parent.mkdir(parents=True)
            python.symlink_to(sys.executable)
            with (patch.object(qwen_edit, "COMFY", root),
                  patch.object(qwen_edit, "LOG", root / ".server.log"),
                  patch.object(qwen_edit, "check_legacy_queue")):
                for fail in (False, True):
                    pid = None
                    try:
                        with qwen_edit.start_server(media_lock.Lease(None)) as get:
                            stats = get("/system_stats")
                            pid = stats["system"]["pid"]
                            self.assertNotEqual(pid, os.getpid())
                            if fail:
                                raise ValueError("inference failed")
                    except ValueError as error:
                        self.assertTrue(fail)
                        self.assertEqual(str(error), "inference failed")
                    with self.assertRaises(ProcessLookupError):
                        os.kill(pid, 0)
                    self.assertEqual(list(root.glob(".hit-qwen-*")), [])

    def test_busy_legacy_server_uses_read_only_queue_request(self):
        with patch.object(qwen_edit, "request", return_value={"queue_running": [1], "queue_pending": []}) as request:
            with self.assertRaisesRegex(RuntimeError, "Wait for that queue"):
                qwen_edit.check_legacy_queue()
        request.assert_called_once_with(qwen_edit.LEGACY_SERVER, "/queue", timeout=2)

    def test_canvas_follows_landscape_square_and_portrait_references(self):
        for reference_size, expected in (((3000, 2000), (1216, 816)), ((2000, 2000), (1008, 1008)),
                                         ((1800, 2400), (864, 1168)), ((320, 240), (320, 240))):
            with (self.subTest(reference_size=reference_size),
                  patch.object(ext_image, "_reference_size", return_value=reference_size)):
                self.assertEqual(ext_image._canvas(None, None, Path("reference"), Path("runtime")), (*expected, True))
        with patch.object(ext_image, "_reference_size", return_value=(3000, 2000)) as inspect:
            self.assertEqual(ext_image._canvas(640, 960, Path("reference"), Path("runtime")), (640, 960, False))
            inspect.assert_not_called()
            self.assertEqual(ext_image._canvas(960, None, Path("reference"), Path("runtime")), (960, 640, True))
            self.assertEqual(ext_image._canvas(None, 640, Path("reference"), Path("runtime")), (960, 640, True))

    def test_implicit_canvas_keeps_photo_edges_in_both_model_paths(self):
        implicit = qwen_edit.build_workflow(["reference.png"], "Change the light", 9, 1216, 816, fit_reference=True)
        explicit = qwen_edit.build_workflow(["reference.png"], "Change the light", 9, 832, 1216)
        self.assertNotIn("160", implicit)
        self.assertEqual(implicit["171"]["inputs"]["image"], ["41", 0])
        self.assertEqual(implicit["171"]["inputs"]["crop"], "disabled")
        self.assertEqual(implicit["149"]["inputs"]["image1"], ["171", 0])
        self.assertEqual(implicit["156"]["inputs"]["pixels"], ["171", 0])
        self.assertEqual(explicit["171"]["inputs"]["crop"], "center")
        self.assertEqual(explicit["149"]["inputs"]["image1"], ["160", 0])
