import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from hit import cli, store, studio_compose, studio_masks, studio_post, studio_project, studio_render
from hit import studio_shader, studio_transition


class ComposableEditTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.recipe = self.root / "edit.json"
        self.out = self.root / "out"
        for name in ("one.mp4", "two.mp4", "three.mp4"):
            (self.root / name).touch()
        details = patch.object(studio_project, "source_details", return_value=({}, "video", 10))
        self.addCleanup(details.stop)
        details.start()

    def _recipe(self, shots, **options):
        self.recipe.write_text(json.dumps({"version": 1, "shots": shots, **options}))

    def test_compose_schema_example_agrees_with_help_and_dry_run(self):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(cli.main(["schema"]), 0)
        schema = json.loads(stdout.getvalue())["data"]["compose"]
        choices = schema["choices"]
        self.assertEqual(choices["shots[].effect"], sorted(studio_project.EFFECT_LABELS))
        self.assertEqual(choices["look.effect"], sorted(studio_shader.SHADERS))
        self.assertEqual(choices["shots[].look.effect"], choices["look.effect"])
        self.assertEqual(choices["shots[].transition.effect"], sorted(studio_transition.TRANSITIONS))
        prefix = "shots[]."
        shot_fields = {key.removeprefix(prefix) for key in (*schema["fields"], *schema["read_only"])
                       if key.startswith(prefix) and "." not in key.removeprefix(prefix)}
        self.assertEqual(shot_fields, studio_compose.SHOT_FIELDS)

        recipe = schema["example"]
        stdout = io.StringIO()
        with redirect_stdout(stdout), self.assertRaises(SystemExit) as help_exit:
            cli.main(["compose", "--help"])
        self.assertEqual(help_exit.exception.code, 0)
        self.assertIn(json.dumps(recipe, indent=2), stdout.getvalue())
        self.assertIn("strongest at 50%", stdout.getvalue())
        self.assertIn("0.024 for visible motion", stdout.getvalue())

        self.recipe.write_text(json.dumps(recipe))
        for name in ("dessert.mp4", "singer.mp4", "crow.jpg", "bed.wav"):
            (self.root / name).touch()

        def details(path):
            return ({}, "image", 4) if path.suffix == ".jpg" else ({}, "video", 10)

        audio = {"streams": [{"codec_type": "audio", "index": 0, "duration": "10"}]}
        with (patch.object(studio_project, "source_details", side_effect=details),
              patch.object(studio_post.media, "_probe", return_value=audio)):
            result = studio_compose.compose(self.recipe, self.out, True)
        self.assertEqual(result["shots"][0]["look"], {"effect": "zoom-burst", "strength": 0.45})
        self.assertEqual(result["shots"][1]["subject"]["backend"], "vision")
        self.assertEqual(result["shots"][2]["parallax"], {"strength": 0.024})
        self.assertEqual(result["mix"]["tracks"][0]["at"], 0)
        self.assertFalse(self.out.exists())

    def test_unknown_effect_errors_distinguish_shot_effect_from_look(self):
        shot = {"source": "one.mp4", "start": 0, "end": 4}
        for effect, invalid_settings in (
            ("look", {"look": {"effect": "zoom_burst"}}),
            ("transition", {"transition": {"effect": "whp"}}),
            ("shot", {"effect": "zoom-burst"}),
        ):
            with self.subTest(effect=effect):
                self._recipe([shot | invalid_settings, shot])
                with self.assertRaises(store.HitError) as error:
                    studio_compose.compose(self.recipe, self.out, True)
                message = str(error.exception)
                if effect == "look":
                    self.assertIn(", ".join(sorted(studio_shader.SHADERS)), message)
                elif effect == "transition":
                    self.assertIn(", ".join(sorted(studio_transition.TRANSITIONS)), message)
                else:
                    self.assertIn("look.effect", message)
                self.assertFalse(self.out.exists())

    def test_dry_run_uses_retimed_length_and_frame_quantized_overlap(self):
        self._recipe([
            {"source": "one.mp4", "start": 1, "end": 5, "speed_ramp": [
                {"at": 0, "speed": 2}, {"at": 4, "speed": 2},
            ], "transition": {"seconds": 0.65}},
            {"source": "two.mp4", "start": 0, "end": 4, "title": "PARIS",
             "subject": {"x": 0.5, "y": 0.4}, "look": {"effect": "film", "strength": 0.3}},
        ], look={"strength": 0.2}, mix={"source_gain_db": -6})
        result = studio_compose.compose(self.recipe, self.out, True)
        self.assertAlmostEqual(result["duration"], (60 + 120 - 20) / 30, places=5)
        self.assertEqual(result["shots"][0]["transition"]["seconds"], 20 / 30)
        self.assertEqual(result["shots"][1]["subject"], {"x": 0.5, "y": 0.4})
        self.assertEqual(result["look"], {"effect": "film", "strength": 0.2})
        self.assertEqual(result["mix"], {"source_gain_db": -6, "tracks": []})
        self.assertFalse(self.out.exists())

    def test_transition_handles_cannot_overlap_each_other(self):
        self._recipe([
            {"source": "one.mp4", "start": 0, "end": 4, "transition": {"seconds": 1}},
            {"source": "two.mp4", "start": 0, "end": 1.5, "transition": {"seconds": 1}},
            {"source": "three.mp4", "start": 0, "end": 4},
        ])
        with self.assertRaisesRegex(store.HitError, "inside shot 2"):
            studio_compose.compose(self.recipe, self.out, True)
        self.assertFalse(self.out.exists())

    def test_compose_dry_run_finds_typos_before_writing(self):
        shot = {"source": "one.mp4", "start": 0, "end": 4, "title": "PARIS"}
        for bad, expected, options in (
            ({"speedramp": []}, "speed_ramp", {}),
            ({"look": {"strenth": .3}}, "strength", {}),
            ({"subject": {"positve": []}}, "positive", {}),
            ({}, "look", {"lok": {}}),
        ):
            with self.subTest(bad=bad, options=options):
                self._recipe([shot | bad], **options)
                before = sorted(self.root.iterdir())
                with self.assertRaisesRegex(store.HitError, f"Did you mean '{expected}'"):
                    studio_compose.compose(self.recipe, self.out / "nested", True)
                self.assertEqual(sorted(self.root.iterdir()), before)

    def test_matte_cli_reports_retained_diagnostics_on_failure(self):
        matte = self.out / "matte.mp4"
        metrics = self.out / "metrics.json"
        preview = self.out / "selection.png"
        for tracked, title in ((0, []), (20, ["--title", "PARIS"])):
            with self.subTest(tracked=tracked):
                report = {"summary": {"tracked_frames": tracked}, "occlusion": None,
                          "review_reasons": ["Inspect the mask."], "matte": str(matte),
                          "metrics": str(metrics), "selection_preview": str(preview)}
                stdout = io.StringIO()
                with redirect_stdout(stdout), patch.object(studio_masks, "render_matte", return_value=report):
                    result = cli.main(["effect", "matte", "one.mp4", "--out", str(self.out), *title])
                self.assertEqual(result, 1)
                payload = json.loads(stdout.getvalue())
                self.assertFalse(payload["ok"])
                self.assertEqual(payload["error"]["code"], "matte_needs_review")
                self.assertEqual(payload["error"]["details"]["selection_preview"], str(preview))
                self.assertEqual(payload["error"]["details"]["review_reasons"], ["Inspect the mask."])

    def test_render_failure_leaves_source_and_no_partial_bundle(self):
        self._recipe(
            [{"source": "one.mp4", "start": 0, "end": 4}],
            look={"effect": "film"},
        )

        def interrupted(shots, post, directory):
            (directory / "preview.mp4").write_bytes(b"partial render")
            raise store.HitError("tool_error", "test worker failure")

        with patch.object(studio_post, "render", side_effect=interrupted):
            with self.assertRaisesRegex(store.HitError, "test worker failure"):
                studio_compose.compose(self.recipe, self.out, False)
        self.assertFalse(self.out.exists())
        self.assertFalse(list(self.root.glob(".hit-compose-*")))
        self.assertEqual((self.root / "one.mp4").read_bytes(), b"")

    def test_flagged_partial_matte_stops_before_compositing(self):
        self._recipe([{"source": "one.mp4", "start": 0, "end": 4, "title": "PARIS",
                       "subject": {"backend": "rvm"}}])
        report = {"summary": {"tracked_frames": 90}, "review_reasons": ["Subject left the frame."]}
        with (patch.object(studio_render, "_render_base"), patch.object(studio_post, "_record"),
              patch.object(studio_masks, "render_matte", return_value=report), patch.object(studio_post, "_title") as paint):
            with self.assertRaisesRegex(store.HitError, "Subject left the frame") as failure:
                studio_compose.compose(self.recipe, self.out, False)
        self.assertEqual(failure.exception.code, "matte_needs_review")
        self.assertIn("rvm subject matte", str(failure.exception))
        paint.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_sam2_prompts_roundtrip_and_reach_the_worker(self):
        subject = {"backend": "sam2", "x": 0.52, "y": 0.67,
                   "positive": [{"x": 0.4, "y": 0.1}], "negative": [{"x": 0.7, "y": 0.3}]}
        self._recipe([{"source": "one.mp4", "start": 0, "end": 6, "title": "PARIS", "subject": subject,
                       "look": {"effect": "afterimage"}}], look={"effect": "silver"})
        dry = studio_compose.compose(self.recipe, self.out, True)
        self.assertEqual(dry["shots"][0]["subject"], subject)
        self.assertEqual(dry["shots"][0]["look"]["effect"], "afterimage")
        self.assertEqual(dry["look"]["effect"], "silver")
        self._recipe(dry["shots"], look=dry["look"])

        stop = store.HitError("tool_error", "test stop after receiving the prompts")
        with (patch.object(studio_render, "_render_base"), patch.object(studio_post, "_record"),
              patch.object(studio_masks, "render_matte", side_effect=stop) as matte):
            with self.assertRaisesRegex(store.HitError, "receiving the prompts"):
                studio_compose.compose(self.recipe, self.out, False)
        self.assertEqual(matte.call_args.kwargs, {"backend": "sam2", "x": 0.52, "y": 0.67, "lossless": True,
                                                 "positive": [(0.4, 0.1)], "negative": [(0.7, 0.3)]})

    def test_dry_run_rejects_prompts_outside_backend_contract(self):
        for title, subject, end in (
            ("require the sam2 backend", {"positive": [{"x": .5, "y": .5}]}, 4),
            ("without a subject point", {"backend": "rvm", "x": 0.5}, 4),
            ("between 0.25 and 6 seconds", {"backend": "sam2"}, 6.1),
            ("prompt x must be between", {"backend": "sam2", "negative": [{"x": 2, "y": .5}]}, 4),
        ):
            with self.subTest(backend=subject.get("backend"), error=title):
                self._recipe([{"source": "one.mp4", "start": 0, "end": end, "title": "PARIS", "subject": subject}])
                with self.assertRaisesRegex(store.HitError, title):
                    studio_compose.compose(self.recipe, self.out, True)
