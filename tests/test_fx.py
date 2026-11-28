import json
import unittest
from pathlib import Path
from unittest import mock

from hit import ext_effects, store, studio_shader, studio_transition
from test_hit import Workspace


class EffectsTest(Workspace, unittest.TestCase):
    def test_shader_cli_routes_to_selected_metal_look(self):
        with mock.patch.object(ext_effects, "shader_effect", return_value={"shader": "split-tone"}) as render:
            code, output = self.run_cli("effect", "shader", "clip.mp4", "--style", "split-tone",
                                        "--strength", ".82", "--fit", "fill", "--out", "look.mp4")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["data"]["shader"], "split-tone")
        render.assert_called_once_with(Path("clip.mp4"), Path("look.mp4"), None, None, "fill", .82, "split-tone")

    def test_transition_cli_supports_prior_default_and_new_styles(self):
        for style in ("whip", "refract", "iris", "luma", "morph"):
            arguments = [] if style == "whip" else ["--style", style]
            with self.subTest(style=style), mock.patch.object(studio_transition, "join_transition", return_value={}) as render:
                code, _ = self.run_cli("effect", "transition", "a.mp4", "b.mp4", "--out", "cut.mp4", *arguments)
                self.assertEqual(code, 0)
                self.assertEqual(render.call_args.kwargs["effect"], style)

    def test_gpu_effects_reject_invalid_parameters_before_opening_inputs(self):
        source, target = Path("source.mp4"), Path("target.mp4")
        with self.assertRaisesRegex(store.HitError, r"unknown Studio shader.*Choose.*zoom-burst"):
            studio_shader.apply_shader(source, target, "unknown", .5)
        with self.assertRaisesRegex(store.HitError, "shader strength"):
            studio_shader.apply_shader(source, target, "silver", float("nan"))
        with self.assertRaisesRegex(store.HitError, "transition strength"):
            studio_transition.apply_transition(source, source, target, effect="iris", strength=1.5)
        with self.assertRaisesRegex(store.HitError, "transition must last"):
            studio_transition.join_transition(source, source, target, seconds=float("nan"))

    def test_join_checks_both_originals_before_rendering(self):
        root = Path(self.tmp.name)
        outgoing = root / "outgoing.mov"
        incoming = root / "incoming"
        outgoing.touch()
        incoming.touch()
        target = root / "result.mp4"
        movie = {"streams": [{"codec_type": "video", "duration": "4.0"}],
                 "format": {"format_name": "mov", "duration": "5.5"}}
        still = {"streams": [{"codec_type": "video", "duration": "0.04"}],
                 "format": {"format_name": "image2", "duration": "0.04"}}
        for probe_result, trim, error in (
            (still, None, "Incoming input incoming is a still image"),
            (movie, .15, "Incoming input incoming trim cannot fit"),
            (movie, 4.2, "Incoming input incoming trim exceeds"),
        ):
            with (self.subTest(error=error),
                  mock.patch.object(studio_transition.media, "_probe", side_effect=[movie, probe_result]),
                  mock.patch.object(studio_transition.media, "render_file") as render):
                with self.assertRaisesRegex(store.HitError, error):
                    studio_transition.join_transition(outgoing, incoming, target, incoming_end=trim)
                render.assert_not_called()
                self.assertFalse(target.exists())

    def test_gpu_intermediate_uses_a_lossless_video_quantizer_and_pcm_audio(self):
        config = studio_shader.fx_encoding(lossless=True)
        self.assertEqual(config[config.index("-qp") + 1], "0")
        self.assertEqual(config[config.index("-c:a") + 1], "pcm_s16le")
        self.assertEqual(config[-2:], ["-f", "mov"])
