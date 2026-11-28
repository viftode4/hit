import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from hit import clip_ranking, clip_timeline, ext_clips, speech_analysis, store


class ClipTest(unittest.TestCase):
    def test_cut_reports_still_even_when_the_demuxer_invents_a_duration(self):
        probe = {"streams": [{"codec_type": "video", "duration": "0.04"}],
                 "format": {"format_name": "image2", "duration": "0.04"}}
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "still.jpg"
            source.touch()
            with patch.object(ext_clips.media, "_probe", return_value=probe):
                with self.assertRaisesRegex(store.HitError, "still.jpg is a still image") as failure:
                    ext_clips.cut_file(source, Path(directory) / "cut", 0, 3)
            self.assertEqual(failure.exception.code, "invalid_media")

    def test_cut_keeps_handles_within_source_and_rejects_invalid_values(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.webm"
            out = Path(directory) / "cut"
            video = {"width": 320, "height": 180, "index": 0, "avg_frame_rate": "30/1"}
            with (patch.object(ext_clips, "_source", return_value=(source, video, {}, 10)),
                  patch.object(ext_clips.media, "render_file", return_value={"file": "preview.mp4"}) as render):
                for invalid in (-1, float("nan"), float("inf")):
                    with self.assertRaisesRegex(store.HitError, "finite and nonnegative"):
                        ext_clips.cut_file(source, out, 0.5, 8.5, "source", handles=invalid)
                result = ext_clips.cut_file(source, out, 0.5, 8.5, "source", handles=2)
            self.assertEqual((result["requested_start"], result["requested_end"]), (0.5, 8.5))
            self.assertEqual((result["start"], result["end"]), (0, 10))
            self.assertEqual(render.call_args.kwargs, {"start": 0, "end": 10, "fit": "source"})
            entry = ET.parse(out / "timeline.mlt").find("playlist[@id='video']/entry")
            self.assertEqual((entry.get("in"), entry.get("out")), ("0", "299"))

    def test_speech_padding_cannot_occupy_the_same_gap_twice(self):
        first = "One complete thought here needs seven words."
        second = "This next topic also needs seven words."
        words = [
            {"word": word, "start": offset + index, "end": offset + index + 0.95}
            for phrase, offset in [(first, 0), (second, 7.05)]
            for index, word in enumerate(phrase.split())
        ]
        with patch.object(speech_analysis, "MAX_PHRASE_SECONDS", 8):
            clips = sorted(speech_analysis.speech_groups(words, 14.1), key=lambda clip: clip["start"])
        self.assertEqual([clip["text"] for clip in clips], [first, second])
        self.assertEqual((clips[0]["end"], clips[1]["start"]), (7.0, 7.0))

    def test_speech_ranks_self_contained_openings_above_dependent_openings(self):
        lines = [
            "So, just out of my curiosity, who has given a talk?",
            "Please welcome our guest. So, just out of my curiosity.",
            "I want your answers to these questions in a minute.",
            "For an example of that I gave a personal talk.",
            "Every conference needs a fresh group of speakers each year.",
        ]
        words = []
        pauses = []
        for index, line in enumerate(lines):
            start = index * 7
            words.extend({"word": word, "start": start + i * 0.4, "end": start + (i + 1) * 0.4}
                         for i, word in enumerate(line.split()))
            if index < len(lines) - 1:
                pauses.append((words[-1]["end"], start + 7))
        clips = speech_analysis.speech_groups(words, 35, pauses=pauses)
        self.assertEqual(clips[0]["text"], lines[4])
        self.assertEqual({clip["text"] for clip in clips if clip["context_opener"]}, {lines[0], *lines[2:4]})
        self.assertEqual({clip["text"] for clip in clips if clip["handover"]}, set(lines[:2]))
        self.assertEqual(clips[-1]["text"], lines[0])

    def test_timed_speech_keeps_a_pause_within_a_sentence(self):
        text = "We can explain why this setting matters. Then show a real world example."
        words = []
        for number, word in enumerate(text.split()):
            start = number * 0.4 + (1 if number >= 4 else 0) + (1 if number >= 7 else 0)
            words.append({"word": word, "start": start, "end": start + 0.4})
        pauses = [(1.6, 2.6), (3.8, 4.8)]
        candidates = speech_analysis.speech_groups(words, 7.2, pauses=pauses)
        self.assertEqual([clip["text"] for clip in candidates], [
            "We can explain why this setting matters.", "Then show a real world example.",
        ])

    def test_equal_speech_scores_cover_a_long_source(self):
        words = []
        pauses = []
        for start in range(0, 600, 60):
            words.extend(
                {"word": word, "start": start + 2 * index, "end": start + 2 * index + 1}
                for index, word in enumerate("Here is one complete example ready now.".split())
            )
            pauses.append((start + 15, start + 60))

        candidates = speech_analysis.speech_groups(words, 600, pauses=pauses, limit=3)
        starts = [result["start"] for result in candidates]
        self.assertEqual(starts[0], 0)
        self.assertGreater(starts[1], 180)
        self.assertGreater(starts[2], 500)

    def test_unpunctuated_speech_uses_short_acoustic_break(self):
        words = [
            {"word": f"word{index}", "start": index, "end": index + 0.3}
            for index in range(61)
        ]
        words[32]["word"] = "and"
        candidates = speech_analysis.speech_groups(words, 61, short_pauses=[(27.3, 27.8), (32.3, 33)])
        self.assertEqual(candidates[0]["ending_boundary"], "audio_pause")
        self.assertFalse(candidates[0]["sentence_ending"])
        self.assertTrue(candidates[0]["text"].endswith("word27"))
        self.assertEqual(candidates[1]["opening_boundary"], "audio_pause")
        self.assertTrue(candidates[1]["text"].startswith("word28"))

    def test_peak_selection_keeps_separated_motion_and_skips_still_frames(self):
        motion = [(0.125, 0), (1.01, 30), (1.14, 60), (1.90, 15), (4.0, 0)]
        self.assertEqual(ext_clips._motion_peaks(motion, 5), [(1.14, 60), (1.90, 15)])
        self.assertEqual(ext_clips._motion_peaks(motion, 1), [(1.14, 60)])

    def test_scene_window_uses_available_shot_time_without_crossing_cuts(self):
        cuts = [1, 5.5, 12.0]
        self.assertEqual(clip_ranking.shot_window(1.1, 19, 2.5, 2.5, cuts), (1, 5.5))
        self.assertEqual(clip_ranking.shot_window(11.7, 19, 2.5, 2.5, cuts), (7, 12))
        self.assertEqual(clip_ranking.shot_window(0.2, 19, 2.5, 2.5, cuts), (0, 1))
        self.assertEqual(clip_ranking.shot_window(11.7, 19, 2.5, 2.5, []), (9.2, 14.2))
        self.assertEqual(clip_ranking.shot_window(5.5, 19, 2, 0, cuts), (3.5, 5.5))
        self.assertEqual(clip_ranking.shot_window(5.5, 19, 0, 2, cuts), (5.5, 7.5))

    def test_scene_edges_keep_strongest_cut_in_a_flash_burst(self):
        log = "\n".join(
            f"[{tag} @ 0x0] frame:0 pts:10 pts_time:{time}\n[{tag} @ 0x0] lavfi.scene_score={strength}"
            for tag, time, strength in (
                ("metadata@shot_edge", 2.0, 0.41), ("metadata@shot_edge", 2.1, 0.76),
                ("Parsed_metadata", 3.0, 0.9), ("metadata@shot_edge", 5.0, 0.4),
            )
        )
        self.assertEqual(clip_ranking.scene_edges(log), [(2.1, 0.76), (5.0, 0.4)])

    def test_timeline_uses_source_and_exclusive_end_with_rotation(self):
        video = {
            "index": 1, "width": 320, "height": 180, "avg_frame_rate": "24000/1001",
            "sample_aspect_ratio": "4:3", "side_data_list": [{"rotation": -90}],
        }
        with tempfile.TemporaryDirectory() as name:
            source = Path(name) / "Source & original.mov"
            path = Path(name) / "clip.mlt"
            clip_timeline.write_timeline(path, source, 1.001, 2.002, video, {"index": 2})
            timeline = ET.parse(path)
            profile = timeline.find("profile")
            self.assertEqual((profile.get("width"), profile.get("height")), ("180", "320"))
            self.assertEqual((profile.get("sample_aspect_num"), profile.get("sample_aspect_den")), ("3", "4"))
            self.assertEqual(timeline.findtext(".//chain/property[@name='resource']"), str(source.resolve()))
            self.assertEqual(timeline.findtext(".//chain/property[@name='audio_index']"), "2")
            cut = timeline.find("playlist[@id='video']/entry")
            self.assertEqual((cut.get("in"), cut.get("out")), ("24", "47"))
            self.assertIsNone(timeline.find("playlist[@id='main_bin']/entry").get("out"))
