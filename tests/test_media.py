import copy
import json
import re
import struct
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from hit import cli, ext_media as media, speech_analysis, store
from test_hit import Workspace


PROBE = {
    "streams": [
        {"codec_type": "video", "codec_name": "h264", "width": 1080, "height": 1920,
         "avg_frame_rate": "30000/1001"},
        {"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000"},
    ],
    "format": {"duration": "4.0", "format_name": "mov,mp4,m4a,3gp,3g2,mj2"},
}
WORDS = {"words": [{"word": "Hello", "start": 0.2, "end": 0.5},
                   {"word": "world.", "start": 0.6, "end": 1.0},
                   {"word": "Again", "start": 1.1, "end": 1.3},
                   {"word": "later", "start": 1.9, "end": 2.2}]}
SHEET = {"tag": "a test", "beats": [
    {"type": "card", "start": 0, "end": 1.5, "lines": [{"text": "A card", "size": 120}]},
    {"type": "terminal", "start": 1.5, "end": 4, "title": "Example",
     "command": "hit check", "output": [{"text": "PASS", "at": 1.2, "color": "accent"}]},
]}
FILTERS = {"scale", "crop", "setsar", "fps", "null", "anullsrc", "apad", "split", "gblur", "overlay",
           "ass", "gradients", "noise", "format"}


def atom(kind, body=b"", extended=False):
    return (struct.pack(">I4sQ", 1, kind, len(body) + 16) if extended
            else struct.pack(">I4s", len(body) + 8, kind)) + body


class MediaTest(Workspace, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.root = Path(self.tmp.name)
        self.clip = self.root / "clip.mp4"
        self.clip.write_bytes(atom(b"ftyp") + atom(b"moov") + atom(b"mdat", b"moov fake payload"))
        self.probe = copy.deepcopy(PROBE)
        self.commands = []
        self.burned = []
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(media, "_tool", side_effect=lambda name: "/fake/" + name).start()
        mock.patch.object(media.subprocess, "run", side_effect=self.runner).start()

    def runner(self, command, **kwargs):
        self.commands.append(command)
        if command[0] == "/fake/ffprobe":
            return subprocess.CompletedProcess(command, 0, json.dumps(self.probe), "")
        if command[0] == "/fake/ffmpeg":
            if "-filters" in command:
                return subprocess.CompletedProcess(command, 0, "\n".join(f" ... {f} V->V description" for f in FILTERS), "")
            graph = command[command.index("-filter_complex") + 1] if "-filter_complex" in command else command[command.index("-vf") + 1]
            for name in re.findall(r"ass=filename='([^']+)'", graph):
                self.burned.append(Path(name).read_text())
            Path(command[-1]).write_bytes(self.clip.read_bytes())
            return subprocess.CompletedProcess(command, 0, "", "")
        self.fail(f"unexpected external command: {command[0]}")

    def json_file(self, name, body):
        path = self.root / name
        path.write_text(json.dumps(body))
        return path

    def test_check_returns_measured_values_and_boost_limit(self):
        result = media.check_file(self.clip)
        self.assertTrue(result["ok"])
        self.assertAlmostEqual(result["fps"], 30000 / 1001)
        self.assertEqual(result["megabytes"], self.clip.stat().st_size / 1e6)
        for duration, valid, boostable in [(2.99, False, True), (3, True, True), (60, True, True),
                                           (60.01, True, False), (900, True, False), (900.01, False, False)]:
            with self.subTest(duration=duration):
                self.probe["format"]["duration"] = duration
                checked = media.check_file(self.clip)
                self.assertEqual(checked["checks"]["duration"], valid)
                self.assertEqual(checked["boostable"], boostable)

    def test_landscape_is_a_warning_and_hevc_is_valid(self):
        self.probe["streams"][0].update(width=1920, height=1080, codec_name="hevc")
        result = media.check_file(self.clip)
        self.assertTrue(result["ok"])
        self.assertTrue(result["warnings"])

    def test_stream_duration_difference_warns_without_failing(self):
        video, audio = self.probe["streams"]
        video["duration"] = "4.0"
        for duration in ("3.5", "4.75"):
            with self.subTest(duration=duration):
                audio["duration"] = duration
                result = media.check_file(self.clip)
                self.assertTrue(result["ok"])
                self.assertEqual(len(result["warnings"]), 1)
                self.assertIn(f"Video (4.00s) and audio ({float(duration):.2f}s)", result["warnings"][0])
        for duration in ("3.98", "N/A", "0", "-1"):
            with self.subTest(duration=duration):
                audio["duration"] = duration
                self.assertEqual(media.check_file(self.clip)["warnings"], [])

    def test_invalid_codecs_rates_and_width_fail(self):
        for index, field, value, check in [(0, "codec_name", "vp9", "video_codec"),
                                           (0, "width", 1921, "width"),
                                           (0, "avg_frame_rate", "22/1", "frame_rate"),
                                           (0, "avg_frame_rate", "61/1", "frame_rate"),
                                           (1, "codec_name", "mp3", "audio_codec"),
                                           (1, "sample_rate", "96000", "audio_sample_rate")]:
            with self.subTest(field=field, value=value):
                self.probe = copy.deepcopy(PROBE)
                self.probe["streams"][index][field] = value
                self.assertFalse(media.check_file(self.clip)["checks"][check])

    def test_missing_numbers_remain_none(self):
        self.probe = {"streams": [{"codec_type": "video", "avg_frame_rate": "0/0"}], "format": {}}
        result = media.check_file(self.clip)
        for name in ("seconds", "fps", "width", "height", "sample_rate"):
            self.assertIsNone(result[name])
        self.assertFalse(result["ok"])
        self.assertFalse(result["boostable"])

    def test_atom_order_extended_sizes_and_malformed_atoms(self):
        for raw, valid in [(atom(b"moov", extended=True) + atom(b"mdat"), True),
                           (atom(b"mdat", b"moov") + atom(b"moov"), False),
                           (atom(b"moov") + struct.pack(">I4s", 0, b"mdat") + b"payload", True),
                           (struct.pack(">I4s", 7, b"moov"), False),
                           (struct.pack(">I4s", 1, b"moov"), False),
                           (atom(b"moov"), False)]:
            with self.subTest(raw=raw):
                self.clip.write_bytes(raw)
                self.assertEqual(media.check_file(self.clip)["checks"]["faststart"], valid)

    def test_file_size_uses_inclusive_decimal_megabytes(self):
        for size, passes in [(300_000_000, True), (300_000_001, False)]:
            with self.clip.open("r+b") as handle:
                handle.truncate(size)
            self.assertEqual(media.check_file(self.clip)["checks"]["file_size"], passes)

    def test_render_fill_and_audio_encoding(self):
        result = media.render_file(self.clip, self.root / "fill.mp4", start=0.5, end=3.5)
        command = next(c for c in self.commands if "-filter_complex" in c)
        self.assertTrue(result["ok"])
        self.assertIn("crop=1080:1920", command[command.index("-filter_complex") + 1])
        for flag, value in [("-ss", "0.5"), ("-t", "3.0"), ("-profile:v", "high"), ("-pix_fmt", "yuv420p"),
                            ("-ar", "48000"), ("-ac", "2"), ("-movflags", "+faststart")]:
            self.assertEqual(command[command.index(flag) + 1], value)
        self.assertIn("0:a:0", command)

    def test_render_pad_silence_and_caption_filename(self):
        self.probe["streams"] = self.probe["streams"][:1]
        caption = self.root / "it's [a,b]: captions.ass"
        caption.write_text("[Script Info]\n")
        media.render_file(self.clip, self.root / "pad.mp4", captions=caption, fit="pad")
        command = next(c for c in self.commands if "-filter_complex" in c)
        graph = command[command.index("-filter_complex") + 1]
        self.assertIn("gblur", graph)
        self.assertIn("overlay", graph)
        self.assertIn("1:a:0", command)
        self.assertIn("anullsrc=r=48000:cl=stereo", command)
        self.assertNotIn(str(caption), graph)
        self.assertEqual(self.burned, [caption.read_text()])

    def test_text_label_is_burned_for_the_whole_reel_after_captions(self):
        caption = self.root / "captions.ass"
        caption.write_text("[Script Info]\n")
        media.render_file(self.clip, self.root / "label.mp4", captions=caption,
                          text=['"Buy the dip"', "second {block}\nhere"])
        command = next(c for c in self.commands if "-filter_complex" in c)
        graph = command[command.index("-filter_complex") + 1]
        self.assertEqual(graph.count("ass=filename="), 2)
        self.assertTrue(graph.endswith("[v]"))
        self.assertEqual(self.burned[0], caption.read_text())
        label = self.burned[1]
        self.assertIn("Style: Label,", label)
        self.assertIn('"Buy the dip"', label)
        self.assertIn("second （block） here", label)
        self.assertIn("0:00:00.00,9:59:59.00", label)

    def test_text_label_alone_and_bad_labels(self):
        media.render_file(self.clip, self.root / "only.mp4", text=["one line"])
        self.assertEqual(len(self.burned), 1)
        for bad in ([" "], ["a", "b", "c", "d"], ["x" * 81]):
            with self.assertRaises(store.HitError) as caught:
                media.render_file(self.clip, self.root / "bad.mp4", text=bad)
            self.assertEqual(caught.exception.code, "invalid_payload")

    def test_mute_replaces_audio_with_silence(self):
        media.render_file(self.clip, self.root / "mute.mp4", mute=True)
        command = next(c for c in self.commands if "-filter_complex" in c)
        self.assertIn("1:a:0", command)
        self.assertNotIn("-an", command)
        self.assertEqual(command[command.index("-t") + 1], "4.0")

    def test_bad_trim_ranges_fail_before_encoding(self):
        for start, end in [(-1, None), (2, 1), (0, 5), (4, None), (float("nan"), None), (0, float("inf"))]:
            with self.subTest(start=start, end=end), self.assertRaises(store.HitError):
                media.render_file(self.clip, self.root / "bad.mp4", start=start, end=end)
        self.assertFalse(any("-filter_complex" in c for c in self.commands))

    def test_failed_render_preserves_existing_output_and_cleans_staging(self):
        out = self.root / "existing.mp4"
        out.write_bytes(b"original")
        with mock.patch.object(media, "_run", side_effect=subprocess_failure):
            with self.assertRaises(store.HitError):
                media._encode(["/fake/ffmpeg"], out)
        self.assertEqual(out.read_bytes(), b"original")
        self.assertFalse(list(self.root.glob("hit-render-*")))

    def test_captions_break_on_punctuation_pause_and_word_limit(self):
        ass, groups = media.build_captions(WORDS)
        self.assertEqual(groups, 3)
        self.assertIn("PlayResX: 1080", ass)
        self.assertIn("PlayResY: 1920", ass)
        events = [s for s in ass.splitlines() if s.startswith("Dialogue:")]
        self.assertTrue(all("\\clip(35,230,835,1440)" in s for s in events))
        self.assertIn("0:00:00.20,0:00:00.50", events[0])
        self.assertIn("\\c&H0080DE4A&", events[0])
        gap = next(s for s in events if "0:00:00.50,0:00:00.60" in s)
        self.assertNotIn("&H0080DE4A&", gap)
        self.assertEqual(media.build_captions(WORDS, 1)[1], 4)
        self.assertNotIn("\\bord6", media.build_captions(WORDS, style="plain")[0])

    def test_captions_escape_overrides_and_shrink_long_text(self):
        body = {"words": [{"word": "W" * 100 + r"{\pos(0,0)}", "start": 0, "end": 1}]}
        ass, _ = media.build_captions(body)
        self.assertNotIn(r"{\pos(0,0)}", ass)
        self.assertLess(int(re.search(r"\\fs(\d+)", ass).group(1)), 12)

    def test_invalid_word_payloads_are_hit_errors(self):
        for body in [{}, {"words": "text"}, {"words": [1]},
                     {"words": [{"word": "hi", "start": None, "end": 1}]},
                     {"words": [{"word": "hi", "start": 1, "end": 0}]},
                     {"words": [{"word": "hi", "start": 0, "end": float("nan")}]},
                     {"words": list(reversed(WORDS["words"]))}]:
            with self.subTest(body=body), self.assertRaises(store.HitError):
                media.build_captions(body)
        with self.assertRaises(store.HitError):
            media.build_captions(WORDS, max_words=0)

    def test_card_uses_both_beat_types_and_returns_check(self):
        sheet = self.json_file("sheet.json", SHEET)
        result = media.card_file(sheet, self.root / "card.mp4")
        self.assertTrue(result["ok"])
        self.assertIn("A card", self.burned[0])
        self.assertIn("PASS", self.burned[0])
        self.assertIn("\\p1", self.burned[0])
        self.assertIn("a test", self.burned[0])
        self.assertEqual(result["file"], str((self.root / "card.mp4").resolve()))

    def test_invalid_beat_sheets_fail_cleanly(self):
        for sheet in [{}, {"beats": []}, {"beats": [1]}, {"beats": [{"type": "unknown"}]},
                      {"beats": [{"type": "card", "start": 0, "end": 3, "lines": [{"text": "x", "at": 4}]}]}]:
            with self.subTest(sheet=sheet), self.assertRaises(store.HitError):
                media.build_ass(sheet)

    def transcript_runner(self, body, commands):
        def runner(command, **kwargs):
            commands.append((command, kwargs))
            directory = Path(command[command.index("--output-dir") + 1])
            (directory / "transcript.json").write_text(json.dumps(body))
            return subprocess.CompletedProcess(command, 0, "progress hidden", "")
        return runner

    def test_english_transcription_combines_parakeet_subwords(self):
        raw = {"text": "Hello world.", "sentences": [{"tokens": [
            {"text": " Hel", "start": 0.1, "end": 0.2}, {"text": "lo", "start": 0.2, "end": 0.4},
            {"text": " world", "start": 0.6, "end": 0.9}, {"text": ".", "start": 0.9, "end": 1.0}]}]}
        commands = []
        out = self.root / "words.json"
        data = media.transcribe_file(self.clip, "en", out, self.transcript_runner(raw, commands))
        self.assertEqual(data["words"], [{"word": "Hello", "start": 0.1, "end": 0.4},
                                         {"word": "world.", "start": 0.6, "end": 1.0}])
        self.assertEqual(json.loads(out.read_text()), {"words": data["words"]})
        command, kwargs = commands[0]
        self.assertEqual(command[0], "/fake/parakeet-mlx")
        self.assertIn("--output-template", command)
        self.assertEqual(kwargs["env"]["HF_HUB_OFFLINE"], "1")
        self.assertFalse(Path(command[command.index("--output-dir") + 1]).exists())

    def test_romanian_and_auto_use_whisper_with_real_flags(self):
        raw = {"segments": [{"words": [{"word": " Bună", "start": 0.1, "end": 0.4}]}]}
        for language in ("ro", "auto"):
            commands = []
            result = media.transcribe_file(self.clip, language, runner=self.transcript_runner(raw, commands))
            command = commands[0][0]
            self.assertEqual(command[0], "/fake/mlx_whisper")
            self.assertIn("mlx-community/whisper-large-v3-turbo", command)
            self.assertEqual(command[command.index("--word-timestamps") + 1], "True")
            self.assertEqual("--language" in command, language == "ro")
            self.assertEqual(result["words"][0]["word"], "Bună")

    def test_transcription_never_fabricates_timestamps(self):
        for raw in [{"text": "Hello", "segments": []},
                    {"segments": [{"words": [{"word": "hello", "start": None, "end": 1}]}]}]:
            with self.subTest(raw=raw), self.assertRaises(store.HitError):
                media.transcribe_file(self.clip, runner=self.transcript_runner(raw, []))

    def test_default_transcription_picks_installed_apple_asset(self):
        transcript = {"words": WORDS["words"], "segments": []}
        with (mock.patch.object(speech_analysis, "apple_asset_status", return_value={"asset_status": "installed"}) as asset,
              mock.patch.object(speech_analysis, "transcribe_apple", return_value=transcript) as apple):
            code, raw = self.run_cli("transcribe", str(self.clip))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(raw)["data"]["engine"], "apple-speech")
        asset.assert_called_once_with("en-US")
        apple.assert_called_once_with(self.clip.resolve(), "en-US", install_asset=False, runner=None)

    def test_missing_fallback_runtime_and_model_have_setup_commands(self):
        def lookup(name):
            if name == "parakeet-mlx":
                raise store.HitError("missing_tool", "missing")
            return "/fake/" + name

        with (mock.patch.object(speech_analysis, "apple_asset_status", return_value={"asset_status": "unsupported"}),
              mock.patch.object(media, "_tool", side_effect=lookup),
              mock.patch.dict(media.os.environ, {"PARAKEET_MODEL": ""})):
            code, raw = self.run_cli("transcribe", str(self.clip), "--lang", "en")
        error = json.loads(raw)["error"]
        self.assertEqual((code, error["code"]), (1, "missing_tool"))
        self.assertIn("uv tool install parakeet-mlx", error["message"])
        self.assertIn("hf download mlx-community/parakeet-tdt-0.6b-v3", error["message"])

        failure = subprocess.CalledProcessError(1, ["mlx_whisper"], stderr="LocalEntryNotFoundError: no cached snapshot")
        runner = mock.Mock(side_effect=failure)
        with self.assertRaises(store.HitError) as caught:
            media.transcribe_file(self.clip, runner=runner, backend="mlx")
        self.assertEqual(caught.exception.code, "missing_model")
        self.assertIn("hf download mlx-community/whisper-large-v3-turbo", str(caught.exception))

        output = "Error loading model mlx-community/parakeet-tdt-0.6b-v3: [Errno 2] No such file or directory: config.json"
        runner = mock.Mock(side_effect=subprocess.CalledProcessError(1, ["parakeet-mlx"], output=output))
        with mock.patch.dict(media.os.environ, {"PARAKEET_MODEL": ""}), self.assertRaises(store.HitError) as caught:
            media.transcribe_file(self.clip, "en", runner=runner, backend="mlx")
        self.assertEqual(caught.exception.code, "missing_model")
        self.assertIn("hf download mlx-community/parakeet-tdt-0.6b-v3", str(caught.exception))

    def test_transcribe_no_audio_is_reported_before_loading_any_speech_backend(self):
        self.probe["streams"].pop()
        with mock.patch.object(speech_analysis, "apple_asset_status") as asset:
            code, raw = self.run_cli("transcribe", str(self.clip))
        self.assertEqual((code, json.loads(raw)["error"]["code"]), (1, "no_audio"))
        asset.assert_not_called()
        self.assertEqual([command[0] for command in self.commands], ["/fake/ffprobe"])

    def test_transcription_does_not_clobber_outputs_or_follow_dangling_symlinks(self):
        out = self.root / "words.json"
        out.write_text("keep this")
        code, raw = self.run_cli("transcribe", str(self.clip), "--out", str(out))
        self.assertEqual((code, json.loads(raw)["error"]["code"]), (1, "output_exists"))
        self.assertEqual(out.read_text(), "keep this")
        self.assertEqual(self.commands, [])
        absent = self.root / "absent.json"
        link = self.root / "link.json"
        link.symlink_to(absent)
        code, raw = self.run_cli("transcribe", str(self.clip), "--out", str(link))
        self.assertEqual((code, json.loads(raw)["error"]["code"]), (1, "output_exists"))
        self.assertFalse(absent.exists())

    def test_transcription_does_not_clobber_a_file_created_while_it_runs(self):
        out = self.root / "words.json"
        runner = self.transcript_runner({"segments": []}, [])

        def competing_output(command, **kwargs):
            out.write_text("competing transcript")
            return runner(command, **kwargs)

        with self.assertRaises(store.HitError) as caught:
            media.transcribe_file(self.clip, out=out, runner=competing_output)
        self.assertEqual(caught.exception.code, "output_exists")
        self.assertEqual(out.read_text(), "competing transcript")

    def test_cli_envelopes_for_all_media_commands_and_human_check(self):
        words = self.json_file("words.json", WORDS)
        sheet = self.json_file("sheet.json", SHEET)
        invocations = [("check", str(self.clip)),
                       ("render", str(self.clip), "--out", str(self.root / "out.mp4")),
                       ("captions", str(words), "--out", str(self.root / "captions.ass")),
                       ("card", str(sheet), "--out", str(self.root / "card.mp4")),
                       ("transcribe", str(self.clip), "--backend", "mlx", "--lang", "en")]
        original = media.transcribe_file
        def fake_transcribe(path, lang, out, **options):
            return original(path, lang, out, self.transcript_runner({"text": "", "sentences": []}, []), **options)
        with mock.patch.object(media, "transcribe_file", side_effect=fake_transcribe):
            for invocation in invocations:
                code, raw = self.run_cli(*invocation)
                body = json.loads(raw)
                self.assertEqual((code, body["ok"], body["command"]), (0, True, invocation[0]))
        code, raw = self.run_cli("check", str(self.clip), "--human")
        self.assertEqual(code, 0)
        self.assertTrue(raw.startswith("PASS"))
        self.assertTrue(set(media.COMMANDS) <= set(cli.COMMANDS))

    def test_io_and_json_failures_are_single_envelopes(self):
        for invocation, error in [(("check", str(self.root / "missing.mp4")), "file_not_found"),
                                  (("captions", str(self.clip), "--out", str(self.root / "c.ass")), "invalid_json"),
                                  (("render", str(self.clip), "--out", str(self.clip)), "invalid_payload")]:
            code, raw = self.run_cli(*invocation)
            self.assertEqual((code, json.loads(raw)["error"]["code"]), (1, error))

    def test_filter_and_tool_failures_use_hit_errors(self):
        with mock.patch.object(media, "_run", return_value=subprocess.CompletedProcess([], 0, "", "")):
            with self.assertRaises(store.HitError) as caught:
                media._ffmpeg({"ass"})
            self.assertEqual(caught.exception.code, "missing_tool")
        with mock.patch.object(media.subprocess, "run", side_effect=FileNotFoundError):
            with self.assertRaises(store.HitError) as caught:
                media._run(["missing"])
            self.assertEqual(caught.exception.code, "missing_tool")
        with mock.patch.object(media.subprocess, "run", side_effect=subprocess.CalledProcessError(1, [], stderr="bad media")):
            with self.assertRaises(store.HitError) as caught:
                media._run(["ffprobe"])
            self.assertEqual(caught.exception.code, "tool_error")


def subprocess_failure(*args):
    raise store.HitError("tool_error", "fake encoding failure")


class ToolTest(unittest.TestCase):
    def test_prefers_full_ffmpeg_then_path_and_reports_missing(self):
        with mock.patch.object(media.os, "access", return_value=True), mock.patch.object(media.shutil, "which") as which:
            self.assertEqual(media._tool("ffmpeg"), str(media.FULL / "ffmpeg"))
            which.assert_not_called()
        with mock.patch.object(media.os, "access", return_value=False), mock.patch.object(media.shutil, "which", return_value="/path/ffprobe"):
            self.assertEqual(media._tool("ffprobe"), "/path/ffprobe")
        with mock.patch.object(media.os, "access", return_value=False), mock.patch.object(media.shutil, "which", return_value=None):
            with self.assertRaises(store.HitError) as caught:
                media._tool("ffmpeg")
            self.assertEqual(caught.exception.code, "missing_tool")


if __name__ == "__main__":
    unittest.main()
