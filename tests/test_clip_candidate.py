import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hit import clip_candidate as candidate, clip_candidate_setup as setup, store
from hit.cli import build_parser


class CandidateTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.samples = [{"frame": 1, "seconds": 41.25}, {"frame": 2, "seconds": 41.38},
                        {"frame": 3, "seconds": 41.5}]

    def test_model_cites_observed_source_frames_only(self):
        def result(match, start, end):
            return candidate._response(json.dumps({"match": match, "start_frame": start, "end_frame": end}),
                                       self.samples)

        chosen = result(True, 1, 2)
        self.assertEqual((chosen["status"], chosen["start"], chosen["end"]), ("accepted", 41.25, 41.38))
        self.assertTrue(chosen["touches_sample_boundary"])
        self.assertEqual(result(False, None, None)["reason"], "model_abstained")
        for bounds in ((0, 2), (2, 4), (3, 2), (2, 2), (True, 2), (1.0, 2), (41.25, 41.38)):
            with self.subTest(bounds=bounds):
                abstained = result(True, *bounds)
                self.assertEqual(abstained["status"], "abstained")
                self.assertEqual((abstained["start"], abstained["end"]), (None, None))
                self.assertEqual(abstained["reason"], "invalid_frame_ids")
        for raw in ("", "[]", '{"start": 1, "end": 2}', '{"match":true,"start_frame":1,"end_frame":2} extra'):
            self.assertEqual(candidate._response(raw, self.samples)["reason"], "invalid_model_response")

    def test_request_and_nominee_validate_range_and_source(self):
        self.assertEqual(candidate.validate_request("  a fall ", 41, 42), "a fall")
        for query, start, end in (("", 41, 42), ("a" * 501, 41, 42), ("a fall", 10, 30),
                                  ("a fall", 10, 10.1), ("a fall", True, 2), ("a fall", 0, float("inf"))):
            with self.subTest(query=query[:15], start=start, end=end):
                with self.assertRaises(store.HitError):
                    candidate.validate_request(query, start, end)
        source = self.root / "source.webm"
        source.touch()
        manifest = self.root / "scan.json"
        manifest.write_text(json.dumps({"source": str(source), "candidates": [{"id": 2, "start": 41, "end": 42}]}))
        self.assertEqual(candidate._nominee(source, manifest, 2), (41, 42))
        with self.assertRaisesRegex(store.HitError, "different source"):
            candidate._nominee(self.root / "other.webm", manifest, 2)
        with self.assertRaisesRegex(store.HitError, "does not occur"):
            candidate._nominee(source, manifest, 3)
        args = build_parser().parse_args(["clip", "candidate", str(source), "--scan", str(manifest),
                                         "--candidate", "2", "--query", "a fall", "--out", "new"])
        self.assertEqual((args.action, args.candidate), ("candidate", 2))

    def test_review_writes_abstention_and_evidence_with_source_hash(self):
        source = self.root / "source.webm"
        source.write_bytes(b"original media")
        out = self.root / "reviewed"
        answer = {"text": '{"match":true,"start_frame":1,"end_frame":88}'}
        ready = {"supported": True, "ready": True, "runtime": "python", "model_path": "/model",
                 "model_repo": "example", "model_revision": "123", "requirements": {}, "model_license": "Apache-2.0"}

        def worker(runtime, args):
            if args[0] == "sheet":
                args[-1].write_bytes(b"sheet")
            else:
                args[-1].write_text(json.dumps(answer))

        with (patch.object(candidate.ext_clips, "_source", return_value=(source, {"index": 0}, {}, 100)),
              patch.object(candidate.setup, "status", return_value=ready),
              patch.object(candidate.media_lock, "LOCK_PATH", self.root / "inference.lock"),
              patch.object(candidate, "_frames", return_value=self.samples),
              patch.object(candidate, "_worker", side_effect=worker)):
            first = candidate.review(source, out, "a skater falls", start=41, end=42)
            self.assertEqual(first["status"], "abstained")
            self.assertEqual(first["reason"], "invalid_frame_ids")
            self.assertTrue(first["outside_tested_bounds"])
            self.assertEqual(first["source_sha256"], hashlib.sha256(source.read_bytes()).hexdigest())
            self.assertEqual(first["observed_frames"], self.samples)
            self.assertEqual(json.loads(Path(first["file"]).read_text()), first)
            self.assertEqual(Path(first["sheet"]).read_bytes(), b"sheet")
            with self.assertRaisesRegex(store.HitError, "new output"):
                candidate.review(source, out, "a skater falls", start=41, end=42)

    def test_missing_model_reports_error_without_starting_inference_or_creating_output(self):
        source, out = self.root / "source.webm", self.root / "untouched"
        with (patch.object(candidate.ext_clips, "_source", return_value=(source, {"index": 0}, {}, 10)),
              patch.object(candidate.setup, "supported", return_value=True),
              patch.object(candidate, "_worker", side_effect=AssertionError("worker ran"))):
            with self.assertRaisesRegex(store.HitError, "candidate-setup"):
                candidate.review(source, out, "a skater falls", start=1, end=3, cache=self.root / "missing")
        self.assertFalse(out.exists())

    def test_readiness_requires_verified_model_bytes_and_detects_changed_cache(self):
        source = self.root / "adopt"
        source.mkdir()
        original = b"valid"
        (source / "model.safetensors").write_bytes(original)
        manifest = {"repo": "example", "revision": "abc", "license": "Apache-2.0",
                    "files": [{"path": "model.safetensors", "bytes": len(original),
                               "sha256": hashlib.sha256(original).hexdigest()}]}
        cache = self.root / "cache"
        with (patch.object(setup, "MANIFEST", manifest), patch.object(setup, "supported", return_value=True),
              patch.object(setup, "_runtime_pins", return_value=True),
              patch.object(setup, "_download", side_effect=AssertionError("unexpected download"))):
            self.assertFalse(setup.status(cache)["ready"])
            installed = setup.setup(cache, adopt=source, offline=True)
            self.assertTrue(installed["ready"])
            self.assertEqual(installed["model_revision"], "abc")
            self.assertTrue(setup.status(cache, verify=True)["ready"])
            (cache / "model" / "model.safetensors").write_bytes(b"wrong")
            self.assertFalse(setup.status(cache)["ready"])
            self.assertEqual(setup.status(cache, verify=True)["invalid_files"], ["model.safetensors"])
            (source / "model.safetensors").write_bytes(b"wrong")
            with self.assertRaisesRegex(store.HitError, "failed verification"):
                setup.setup(cache, adopt=source, offline=True)
