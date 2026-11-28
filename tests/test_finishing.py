import math
import unittest

from hit import speed_ramp, store


class ContinuousSpeedTest(unittest.TestCase):
    def test_constant_first_segment_and_continuous_ramp(self):
        points = speed_ramp.parse_points(["1:2", "3:2", "6:0.5"], 8)
        _, sections, duration = speed_ramp._timeline(points)
        self.assertEqual(sections[1][4], 1.0)
        self.assertAlmostEqual(duration, 1 + math.log(4) / 0.5, places=9)
        raw_map = speed_ramp._audio_map(sections, duration, duration)
        pairs = [tuple(map(int, line.split())) for line in raw_map.splitlines()]
        self.assertEqual(pairs[0], (0, 0))
        self.assertEqual(pairs[-1], (240000, round(duration * 48000)))
        self.assertIn((96000, 48000), pairs)
        self.assertTrue(all(a[0] < b[0] and a[1] < b[1] for a, b in zip(pairs, pairs[1:])))

    def test_nonmonotonic_invalid_and_fractional_frame_points(self):
        with self.assertRaises(store.HitError):
            speed_ramp.parse_points(["0:1", "3:2", "2:.75"], 5)
        with self.assertRaises(store.HitError):
            speed_ramp.parse_points(["0:1", "1:nan"], 5)
        self.assertEqual(speed_ramp.parse_points(["0:1", ".033333:1"], 5)[1][0], 0.033333)
