import array
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hit import ext_media as media, ext_mix, store, studio_compose


class TimedMixTest(unittest.TestCase):
    def test_trimmed_track_starts_at_offset_and_ends_with_picture(self):
        try:
            ffmpeg = media._ffmpeg(ext_mix.MIX_FILTERS)
            ffprobe = media._tool("ffprobe")
        except store.HitError as error:
            self.skipTest(str(error))

        run = subprocess.run

        def bounded(command, **kwargs):
            return run(command, timeout=30, **kwargs)

        def ff(*args):
            return bounded(args, check=True, capture_output=True).stdout

        def packets(source):
            return ff(ffprobe, "-v", "error", "-select_streams", "v:0", "-show_packets",
                      "-show_data_hash", "sha256", "-show_entries", "packet=pts,dts,duration,data_hash",
                      "-of", "csv=p=0", source)

        def audio(source):
            ff(ffmpeg, "-v", "error", "-xerror", "-i", source, "-f", "null", "-")
            pcm = array.array("f", ff(ffmpeg, "-v", "error", "-i", source, "-map", "0:a:0",
                                      "-ac", "1", "-f", "f32le", "-"))
            self.assertEqual(len(pcm), 3 * 48000)
            self.assertLess(max(map(abs, pcm[:int(.49 * 48000)])), .001)
            first_sample = next(i for i, sample in enumerate(pcm) if abs(sample) > .015)
            self.assertAlmostEqual(first_sample / 48000, .5, delta=.007)
            self.assertGreater(max(map(abs, pcm[25000:28000])), .05)
            self.assertLess(max(map(abs, pcm[round(2.7 * 48000):])), .001)

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            video = root / "video.mp4"
            source = root / "tone.wav"
            metadata = media._run([ffmpeg, "-hide_banner", "-encoders"]).stdout
            if " libx264 " not in metadata:
                self.skipTest("FFmpeg with libx264 is required")
            ff(ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=s=96x160:r=30:d=3",
               "-f", "lavfi", "-i", "anullsrc=r=48000:d=4", "-c:v", "libx264", "-c:a", "aac", video)
            ff(ffmpeg, "-v", "error", "-f", "lavfi", "-i", "sine=f=1000:r=16000:d=27", source)
            track = {"source": source.name, "start": 23.845, "end": 26, "at": .5}
            recipe = root / "mix.json"
            recipe.write_text(json.dumps({"video": video.name, "tracks": [track]}))
            out = root / "mixed.mp4"
            with patch.object(subprocess, "run", side_effect=bounded):
                self.assertEqual(float(media._probe(video)["format"]["duration"]), 4)
                ext_mix.mix(recipe, out)
                stream, _ = media._streams(media._probe(out))
                self.assertEqual(float(stream["duration"]), 3)
            self.assertEqual(packets(out), packets(video))
            audio(out)

            recipe.write_text(json.dumps({"version": 1, "shots": [{"source": video.name, "start": 0, "end": 3}],
                                          "mix": {"tracks": [track]}}))
            bundle = root / "compose"
            with patch.object(subprocess, "run", side_effect=bounded):
                studio_compose.compose(recipe, bundle, dry_run=False)
            audio(bundle / "preview.mp4")

            track.update(end=27, fade_out=0.5)
            recipe.write_text(json.dumps({"video": video.name, "tracks": [track]}))
            faded = root / "faded.mp4"
            with patch.object(subprocess, "run", side_effect=bounded):
                ext_mix.mix(recipe, faded)
            self.assertEqual(packets(faded), packets(video))
            pcm = array.array("f", ff(ffmpeg, "-v", "error", "-i", faded, "-map", "0:a:0",
                                      "-ac", "1", "-f", "f32le", "-"))
            self.assertEqual(len(pcm), 3 * 48000)
            self.assertGreater(max(map(abs, pcm[2 * 48000:round(2.4 * 48000)])), .05)
            self.assertLess(max(map(abs, pcm[round(2.95 * 48000):])), .016)

            leading_audio = root / "leading-audio.mp4"
            ff(ffmpeg, "-v", "error", "-itsoffset", "0.37", "-i", video, "-i", video,
               "-map", "0:v:0", "-map", "1:a:0", "-c", "copy", leading_audio)
            recipe.write_text(json.dumps({"video": leading_audio.name, "tracks": [track]}))
            synced = root / "sync.mp4"
            with patch.object(subprocess, "run", side_effect=bounded):
                ext_mix.mix(recipe, synced)
                video_stream, audio_stream = media._streams(media._probe(synced))
            self.assertGreater(float(video_stream["start_time"]), .35)
            self.assertEqual(packets(synced), packets(leading_audio))
            picture_end = float(video_stream["start_time"]) + float(video_stream["duration"])
            audio_end = float(audio_stream["start_time"]) + float(audio_stream["duration"])
            self.assertAlmostEqual(audio_end, picture_end, delta=1 / ext_mix.SAMPLE_RATE)

    def test_invalid_track_reports_values_and_allowed_ranges(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "audio.wav").touch()
            probe = {"streams": [{"codec_type": "audio", "index": 0, "duration": "10"}]}
            track = {"source": "audio.wav", "at": 3.5, "start": -1, "end": 12,
                     "gain_db": "loud", "fade_in": -0.2, "fade_out": 11}
            with patch.object(media, "_probe", return_value=probe):
                with self.assertRaises(store.HitError) as error:
                    ext_mix._track(track, root, 3, 2)
            message = error.exception.message
            self.assertIn("Track 2 (audio.wav)", message)
            for detail in ("at=3.5 (allowed 0 <= at < 3 seconds on the finished picture)",
                           "start=-1 (allowed 0 <= start < 10.001 seconds",
                           "end=12 (allowed 0 < end <= 10.001 seconds", "gain_db='loud' (allowed -96 <= gain_db <= 24 dB",
                           "fade_in=-0.2 (allowed 0 <= fade_in <= 10 seconds", "fade_out=11 (allowed 0 <= fade_out <= 10 seconds"):
                self.assertIn(detail, message)
            with self.assertRaisesRegex(store.HitError, r"Track 2 unknown fields: gain.*Allowed fields:.*gain_db"):
                ext_mix._track({"source": "audio.wav", "gain": 4}, root, 3, 2)
