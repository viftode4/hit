import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hit import cli, ext_review as review


def metadata(prefix, timestamp, key, value):
    return (f"{prefix} @ test] frame:0 pts:0 pts_time:{timestamp}\n"
            f"{prefix} @ test] {key}={value}\n")


class ExportReviewTest(unittest.TestCase):
    def test_rejected_export_returns_failure_and_retains_review_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, out = root / "wide.mp4", root / "review"
            source.touch()
            probe = {"streams": [{"codec_type": "video", "index": 0}], "format": {"format_name": "mov"}}
            export = {"ok": False, "seconds": 3.0, "width": 1920, "height": 1080, "fps": 30,
                      "checks": {"width": False}, "warnings": ["Width check failed."]}

            def contact(ffmpeg, result, stage):
                (stage / "contact.jpg").touch()

            with (mock.patch.object(review.media, "_probe", return_value=probe),
                  mock.patch.object(review.media, "check_file", return_value=export),
                  mock.patch.object(review.media, "_ffmpeg", return_value="ffmpeg"),
                  mock.patch.object(review, "_measure", return_value=""),
                  mock.patch.object(review, "_frames", return_value=([], [])),
                  mock.patch.object(review, "_contact_sheet", side_effect=contact),
                  contextlib.redirect_stdout(io.StringIO()) as stdout):
                code = cli.main(["review", str(source), "--out", str(out)])
            envelope = json.loads(stdout.getvalue())
            self.assertEqual(code, 1)
            self.assertFalse(envelope["ok"])
            self.assertEqual(envelope["error"]["code"], "review_failed")
            details = envelope["error"]["details"]
            self.assertFalse(details["ok"])
            for key in ("primary", "contact_sheet", "sheet", "report", "agent_notes"):
                self.assertTrue(Path(details[key]).is_file())
            report = json.loads(Path(details["report"]).read_text())
            self.assertEqual(report["decode"], {"video": True, "audio": None})
            self.assertFalse(report["export"]["checks"]["width"])

    def test_still_is_rejected_even_if_it_has_container_duration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, out = root / "still.jpg", root / "review"
            source.touch()
            probe = {"streams": [{"codec_type": "video", "index": 0}],
                     "format": {"format_name": "image2", "duration": "3.0"}}
            with (mock.patch.object(review.media, "_probe", return_value=probe),
                  mock.patch.object(review.media, "check_file", side_effect=AssertionError("still was checked")),
                  contextlib.redirect_stdout(io.StringIO()) as stdout):
                code = cli.main(["review", str(source), "--out", str(out)])
            envelope = json.loads(stdout.getvalue())
            self.assertEqual(code, 1)
            self.assertFalse(envelope["ok"])
            self.assertEqual(envelope["error"]["code"], "invalid_media")
            self.assertFalse(out.exists())

    def test_cut_neighborhoods_remain_bounded_and_cover_the_timeline(self):
        log = "".join(metadata("[Parsed_metadata", time, "lavfi.scene_score", time / 20)
                      for time in range(1, 20))
        count, cuts = review._scene_cuts(log, 3, duration=20)
        self.assertEqual(count, 19)
        self.assertEqual([cut["seconds"] for cut in cuts], [6, 12, 19])
        self.assertEqual(review._scene_cuts(log, 0, duration=20), (19, []))
        interval, requests = review._frame_requests(100, 30, 0.01, cuts)
        self.assertGreaterEqual(interval, 100 / 30)
        regular = [request for _, request in requests if request["kind"] == "regular"]
        self.assertLessEqual(len(regular), 30)
        for cut in cuts:
            tags = {reason["kind"] for _, reason in requests if reason.get("cut_seconds") == cut["seconds"]}
            self.assertEqual(tags, {"cut_before", "cut", "cut_after"})

    def test_crop_preview_keeps_paths_aligned_to_full_frame_timestamps(self):
        with tempfile.TemporaryDirectory() as directory:
            stage = Path(directory)
            requests = [(0.0, {"kind": "start"}), (0.6, {"kind": "regular"})]
            video = {"width": 1920, "height": 1080, "side_data_list": [{"rotation": 90}]}
            preview = review._preview("540:1920:270:0", 180, video)

            def frames(ffmpeg, source, stream, graph, output):
                folder = Path(output[-1]).parent
                if folder.name == "crop-preview":
                    self.assertIn("crop=540:1920:270:0:exact=1,scale=180:-1", graph)
                for index in (1, 2):
                    (folder / f"{index:03d}.jpg").touch()
                return [0.0, 0.625]

            with mock.patch.object(review.clips, "_timestamped_video", side_effect=frames):
                samples, missed = review._frames("ffmpeg", Path("source.mp4"), 0, requests, stage, preview)

            self.assertEqual(missed, [])
            self.assertEqual([sample["seconds"] for sample in samples], [0.0, 0.625])
            self.assertEqual(samples[1]["image"], "frames/002.jpg")
            self.assertEqual(samples[1]["crop_preview"], "crop-preview/002.jpg")

    def test_missing_and_digital_silence_are_distinct_in_report(self):
        source = Path("test.mp4")
        self.assertEqual(review._audio("ffmpeg", source, {}, 3)["status"], "no_stream")
        stream = {"index": 1, "duration": "1.5", "channels": 2, "sample_rate": "48000"}
        log = "".join(
            metadata("[Parsed_ametadata", time, f"lavfi.astats.Overall.{key}", "-inf")
            for time in (0, 1) for key in ("Peak_level", "RMS_level")
        )
        log += '{"input_i":"-inf","input_tp":"-inf"}'
        with mock.patch.object(review, "_measure", return_value=log):
            actual = review._audio("ffmpeg", source, stream, 3)
        self.assertEqual(actual["status"], "silent")
        self.assertIsNone(actual["integrated_lufs"])
        self.assertIsNone(actual["windows"][0]["peak_dbfs"])
        self.assertEqual(actual["windows"][-1]["end_seconds"], 1.5)

    def test_audio_reports_only_measured_loudness_and_window_values(self):
        log = metadata("[Parsed_ametadata", 0.25, "lavfi.astats.Overall.Peak_level", -2.1)
        log += metadata("[Parsed_ametadata", 0.25, "lavfi.astats.Overall.RMS_level", -16.3)
        log += '{"input_i":"-14.50","input_tp":"-1.52"}'
        with mock.patch.object(review, "_measure", return_value=log):
            actual = review._audio("ffmpeg", Path("test.mp4"), {"index": 1}, 3)
        self.assertEqual(actual["status"], "measured")
        self.assertEqual(actual["integrated_lufs"], -14.5)
        self.assertEqual(actual["true_peak_dbtp"], -1.52)
        self.assertEqual(actual["windows"], [{"start_seconds": 0.25, "end_seconds": 1.25,
                                              "peak_dbfs": -2.1, "rms_dbfs": -16.3}])

    def test_picture_recognizes_one_black_opening_frame_and_terminal_freeze(self):
        log = "\n".join(("lavfi.black_start=0", "lavfi.black_end=0.042", "lavfi.black_start=2",
                         "lavfi.black_end=2.42", "lavfi.freezedetect.freeze_start: 3"))
        picture = review._picture(log, 5, 0)
        self.assertTrue(picture["first_frame_black"])
        self.assertEqual(picture["black_spans"], [{"start_seconds": 2, "end_seconds": 2.42}])
        self.assertEqual(picture["freeze_spans"], [{"start_seconds": 3, "end_seconds": 5}])

    def test_quiet_review_threshold_is_configurable_and_clipping_keeps_time(self):
        audio = {"status": "measured", "integrated_lufs": -35.56, "true_peak_dbtp": 0.9,
                 "peak_dbfs": 0.1, "windows": [{"start_seconds": 1, "end_seconds": 2, "peak_dbfs": 0.1}]}
        picture = review._picture("", 5, 0)
        warnings = review._notes(picture, audio, -14, 4)
        self.assertEqual([row["code"] for row in warnings], ["audio_quiet", "audio_clipping_risk"])
        self.assertEqual(warnings[1]["windows"], audio["windows"])
        softer = review._notes(picture, audio, -35, 4)
        self.assertEqual([row["code"] for row in softer], ["audio_clipping_risk"])
