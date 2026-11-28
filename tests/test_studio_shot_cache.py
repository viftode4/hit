import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from hit import store, studio_compose, studio_shot_cache


class ShotCacheTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.out = self.root / "output"
        self.cache_dir = self.root / "cache"
        self.source = self.root / "source.mp4"
        self.source.write_bytes(b"original")
        with (patch.object(studio_shot_cache.media, "_tool", side_effect=lambda name: name),
              patch.object(studio_shot_cache.media, "_run", return_value=SimpleNamespace(stdout="test version"))):
            self.cache = studio_shot_cache.ShotCache(self.cache_dir, self.out)

    def test_same_media_and_transition_reuse_but_source_trim_look_and_prompt_changes_miss(self):
        shot = {"source": self.source, "start": 0, "end": 4,
                "subject": {"backend": "vision", "x": .5, "y": .5}}
        alias = self.root / "renamed.mp4"
        alias.write_bytes(self.source.read_bytes())
        key = self.cache.key(shot)
        self.assertEqual(key, self.cache.key({**shot, "source": alias, "transition": {"effect": "whip"}}))
        self.assertNotEqual(key, self.cache.key({**shot, "end": 3}))
        self.assertNotEqual(key, self.cache.key({**shot, "look": {"effect": "silver", "strength": .4}}))
        self.assertNotEqual(key, self.cache.key({**shot, "subject": {**shot["subject"], "x": .7}}))
        self.source.write_bytes(b"switched")
        self.assertNotEqual(key, self.cache.key(shot))

    def test_corrupted_entry_is_a_miss_and_can_be_rebuilt(self):
        key = self.cache.key({"source": self.source})
        rendered = self.root / "rendered.mov"
        rendered.write_bytes(b"lossless pixels")
        steps = [{"stage": "framing", "frames": 120, "wall_seconds": 1.2}]
        hit = self.root / "hit.mov"
        self.cache.save(key, rendered, steps, None)
        self.assertEqual(self.cache.restore(key, hit, 120, False), (steps, None))
        self.assertEqual(hit.read_bytes(), rendered.read_bytes())
        self.assertIsNone(self.cache.restore(key, self.root / "wrong-frames.mov", 119, False))
        edited_cache_file = self.cache.entries / f"{key}.mov"
        corruption = self.root / "corrupt.mov"
        corruption.write_bytes(b"bad")
        corruption.replace(edited_cache_file)
        self.assertIsNone(self.cache.restore(key, self.root / "corrupted.mov", 120, False))
        self.cache.save(key, rendered, steps, None)
        self.assertEqual(self.cache.restore(key, self.root / "repaired.mov", 120, False), (steps, None))

    def test_cache_cannot_create_the_edit_output(self):
        with self.assertRaisesRegex(store.HitError, "outside the new edit output"):
            studio_shot_cache.ShotCache(self.out / "cache", self.out)
        self.assertFalse(self.out.exists())

    def test_dry_run_only_validates(self):
        recipe = self.root / "edit.json"
        recipe.write_text('{"shots":[{"source":"source.mp4","start":0,"end":4}]}')
        absent = self.root / "no-cache"
        with patch.object(studio_compose.project, "source_details", return_value=({}, "video", 10)):
            result = studio_compose.compose(recipe, self.out, True, cache_dir=absent)
        self.assertEqual(result["duration"], 4)
        self.assertFalse(absent.exists())
        self.assertFalse(self.out.exists())
