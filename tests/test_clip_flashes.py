import io
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from hit import clip_flashes, ext_media, store


class InsertTest(unittest.TestCase):
    def detect(self, values, ticks):
        pixels = b"".join(bytes([v]) * clip_flashes.THUMBNAIL_BYTES for v in values)
        return clip_flashes.find_inserts((f"{t} 1/1000" for t in ticks), io.BytesIO(pixels), 0.2)

    def test_one_frame_and_two_frame_returns_at_source_times(self):
        count, result = self.detect([32, 210, 34, 35, 35, 200, 196, 36, 34],
                                    [0, 30, 55, 300, 370, 405, 452, 490, 580])
        self.assertEqual(count, 9)
        self.assertEqual([(r["first_frame"], r["insert_frames"], r["start"], r["end"]) for r in result],
                         [(1, 1, 0.03, 0.055), (5, 2, 0.405, 0.49)])

    def test_sustained_insert_different_next_shot_and_fade(self):
        _, result = self.detect([20, 180, 180, 20, 20, 230, 230, 80, 70, 60, 50, 40],
                                [0, 40, 150, 280, 320, 360, 380, 415, 455, 495, 535, 575])
        self.assertEqual(result, [])

    def test_rejects_incomplete_decoded_frames(self):
        with self.assertRaises(store.HitError):
            clip_flashes.find_inserts(["0 1/24"], io.BytesIO(b"partial"), 0.2)

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_review_jpegs_point_to_the_flash_after_a_resolution_change(self):
        ffmpeg = ext_media._tool("ffmpeg")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name, base, size, effect in [
                ("opening", "red", "96x64", "null"),
                ("subject", "blue", "128x72", "drawbox=color=white:t=fill:enable='between(n,3,4)'"),
            ]:
                subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                                f"color=c={base}:s={size}:r=10:d=1", "-vf", effect,
                                "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
                                str(root / f"{name}.mp4")], check=True)
            (root / "inputs.txt").write_text("file 'opening.mp4'\nfile 'subject.mp4'\n")
            source = root / "joined.mp4"
            subprocess.run([ffmpeg, "-v", "error", "-f", "concat", "-i", str(root / "inputs.txt"),
                            "-c", "copy", str(source)], check=True)
            out = root / "review"
            result = clip_flashes.inspect(source, out, 200)
            flag, = result["flags"]
            self.assertEqual((flag["start"], flag["end"], flag["insert_frames"]), (1.3, 1.5, 2))
            for role, filename in flag["pictures"].items():
                rgb = subprocess.check_output([ffmpeg, "-v", "error", "-i", str(out / filename),
                                               "-vf", "scale=1:1", "-pix_fmt", "rgb24",
                                               "-frames:v", "1", "-f", "rawvideo", "-"])
                self.assertGreater(rgb[2], 200)
                if role == "insert":
                    self.assertGreater(min(rgb), 200)
                else:
                    self.assertLess(max(rgb[:2]), 40)
