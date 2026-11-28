import base64
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from hit import cli, ext_cloud

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
VIDEO_MODELS = {"data": [{"id": "google/veo-3.1-lite", "supported_durations": [4, 6, 8],
                          "pricing_skus": {"duration_seconds_with_audio": "0.08", "duration_seconds_without_audio": "0.05",
                                           "duration_seconds_with_audio_720p": "0.05", "duration_seconds_without_audio_720p": "0.03"}},
                         {"id": "x-ai/grok-imagine-video", "supported_durations": [1, 2, 3, 4, 5],
                          "pricing_skus": {"cents_per_image_input": "0.2", "cents_per_video_output_second_480p": "5",
                                           "cents_per_video_output_second_720p": "7"}}]}


def run(argv):
    out = io.StringIO()
    with redirect_stdout(out):
        code = cli.main(argv)
    return code, json.loads(out.getvalue())


class CloudTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        self.env = patch.dict(os.environ, {"HIT_HOME": str(self.root), "OPENROUTER_API_KEY": "test"})
        self.env.start()
        (self.root / "still.png").write_bytes(PNG)

    def tearDown(self):
        self.env.stop()
        self.dir.cleanup()

    def test_advertised_price_reads_resolution_and_audio(self):
        with patch.object(ext_cloud, "_call", return_value=VIDEO_MODELS):
            self.assertEqual(ext_cloud._advertised("google/veo-3.1-lite", 4, "720p", False), 0.12)
            self.assertEqual(ext_cloud._advertised("google/veo-3.1-lite", 4, "720p", True), 0.2)
            self.assertEqual(ext_cloud._advertised("x-ai/grok-imagine-video", 5, "720p", False), 0.35)

    def test_clip_over_budget_is_refused_before_any_job(self):
        calls = []
        def fake(path, body=None, **kw):
            calls.append(path)
            return VIDEO_MODELS
        with patch.object(ext_cloud, "_call", side_effect=fake):
            code, reply = run(["cloud", "clip", str(self.root / "still.png"), "--prompt", "hold", "--max-cost", "0.05",
                               "--out", str(self.root / "c")])
        self.assertEqual(reply["error"]["code"], "over_budget")
        self.assertEqual(calls, ["/videos/models"])
        self.assertFalse((self.root / "c").exists())

    def test_image_strips_boilerplate_writes_recipe_provenance_and_ledger(self):
        sent = {}
        def fake(path, body=None, **kw):
            if path == "/credits":
                return {"data": {"total_credits": 100, "total_usage": 10}}
            if path == "/key":
                return {"data": {"limit_remaining": None}}
            sent.update(body)
            return {"choices": [{"message": {"images": [{"image_url": {"url": "data:image/png;base64," + base64.b64encode(PNG).decode()}}]}}],
                    "usage": {"cost": 0.07}}
        with patch.object(ext_cloud, "_call", side_effect=fake):
            code, reply = run(["cloud", "image", "--prompt", "stunning 8k woodcut of a kettle", "--ref", str(self.root / "still.png"),
                               "--aspect", "9:16", "--out", str(self.root / "i")])
        self.assertEqual(code, 0)
        self.assertEqual(sent["messages"][0]["content"][0]["text"], "woodcut of a kettle")
        self.assertEqual(sent["image_config"], {"aspect_ratio": "9:16"})
        self.assertEqual(len(sent["messages"][0]["content"]), 2)
        recipe = json.loads((self.root / "i" / "recipe.json").read_text())
        self.assertEqual(recipe["cost_usd"], 0.07)
        self.assertTrue(recipe["ai_generated"])
        self.assertTrue(any(p.name.startswith("image.png") and p.name != "image.png" for p in (self.root / "i").iterdir()))
        ledger = [json.loads(l) for l in (self.root / "cloud-ledger.jsonl").read_text().splitlines()]
        self.assertEqual(ledger[0]["cost"], 0.07)

    def credit(self, total, usage, key_left=None, log=None):
        def fake(path, body=None, **kw):
            if log is not None:
                log.append(path)
            if path == "/credits":
                return {"data": {"total_credits": total, "total_usage": usage}}
            if path == "/key":
                return {"data": {"limit_remaining": key_left}}
            if path == "/videos/models":
                return VIDEO_MODELS
            raise AssertionError("a paid call was made: " + path)
        return fake

    def test_image_refused_when_it_would_eat_the_reserve(self):
        calls = []
        with patch.object(ext_cloud, "_call", side_effect=self.credit(20, 14.39, log=calls)):
            code, reply = run(["cloud", "image", "--prompt", "kettle", "--out", str(self.root / "i")])
        self.assertEqual(reply["error"]["code"], "over_budget")
        self.assertIn("$5.61", reply["error"]["message"])
        self.assertNotIn("/chat/completions", calls)
        self.assertFalse((self.root / "i").exists())

    def test_clip_refused_by_the_key_limit_even_with_account_credit(self):
        calls = []
        with patch.object(ext_cloud, "_call", side_effect=self.credit(500, 0, key_left=3, log=calls)):
            code, reply = run(["cloud", "clip", str(self.root / "still.png"), "--prompt", "hold", "--out", str(self.root / "c")])
        self.assertEqual(reply["error"]["code"], "over_budget")
        self.assertNotIn("/videos", calls)

    def test_reserve_can_be_set(self):
        with patch.dict(os.environ, {"HIT_OPENROUTER_RESERVE": "2"}), \
             patch.object(ext_cloud, "_call", side_effect=self.credit(20, 14.39)):
            remaining, reserve = ext_cloud._guard(0.2)
            self.assertAlmostEqual(remaining, 5.61)
            self.assertEqual(reserve, 2.0)

    def test_unreadable_credit_spends_nothing(self):
        def fake(path, body=None, **kw):
            if path in ("/credits", "/key"):
                raise ext_cloud.store.HitError("api_error", "OpenRouter 403")
            raise AssertionError("a paid call was made: " + path)
        with patch.object(ext_cloud, "_call", side_effect=fake):
            code, reply = run(["cloud", "image", "--prompt", "kettle", "--out", str(self.root / "i")])
        self.assertEqual(reply["error"]["code"], "credit_unknown")

    def test_incomplete_or_malformed_credit_never_submits_image(self):
        valid_credit = {"total_credits": 100, "total_usage": 10}
        unlimited_key = {"limit_remaining": None}
        cases = [({}, {"limit_remaining": 100}),
                 ({"total_credits": 100}, unlimited_key),
                 (valid_credit, {}), (None, unlimited_key),
                 (valid_credit, []), (valid_credit, None)]
        for bad in ("NaN", "Infinity", "-Infinity", "bad", None, True, [], -1):
            cases.append(({"total_credits": bad, "total_usage": 0}, unlimited_key))
            cases.append(({"total_credits": 100, "total_usage": bad}, unlimited_key))
        for bad in ("NaN", "Infinity", "bad", True, []):
            cases.append((valid_credit, {"limit_remaining": bad}))
        for credit, key in cases:
            with self.subTest(credit=credit, key=key):
                calls = []
                def fake(path, body=None, **kw):
                    calls.append(path)
                    if body is not None:
                        self.fail("paid request submitted")
                    return {"data": credit if path == "/credits" else key}
                with patch.object(ext_cloud, "_call", side_effect=fake):
                    code, reply = run(["cloud", "image", "--prompt", "kettle", "--out", str(self.root / "bad")])
                self.assertNotEqual(code, 0)
                self.assertEqual(reply["error"]["code"], "credit_unknown")
                self.assertNotIn("/chat/completions", calls)
                self.assertFalse((self.root / "bad").exists())

    def test_invalid_reserve_or_estimate_is_rejected_before_credit_lookup(self):
        for bad in ("NaN", "Infinity", "-Infinity", "-1", "bad"):
            with self.subTest(reserve=bad), patch.dict(os.environ, {"HIT_OPENROUTER_RESERVE": bad}), \
                 patch.object(ext_cloud, "_call") as call:
                with self.assertRaises(ext_cloud.store.HitError) as error:
                    ext_cloud._guard(.2)
                self.assertEqual(error.exception.code, "invalid_payload")
                call.assert_not_called()
        for bad in (float("nan"), float("inf"), -1, None, True):
            with self.subTest(estimate=bad), patch.object(ext_cloud, "_call") as call:
                with self.assertRaises(ext_cloud.store.HitError):
                    ext_cloud._guard(bad)
                call.assert_not_called()

    def test_balance_is_not_rounded_up_across_reserve(self):
        with patch.object(ext_cloud, "_call", side_effect=self.credit(10.19999, 0)):
            with self.assertRaises(ext_cloud.store.HitError):
                ext_cloud._guard(.2)

    def test_negative_key_balance_is_known_but_not_spendable(self):
        with patch.object(ext_cloud, "_call", side_effect=self.credit(100, 0, key_left=-1)):
            with self.assertRaises(ext_cloud.store.HitError) as error:
                ext_cloud._guard(.2)
            self.assertEqual(error.exception.code, "over_budget")

    def test_hit_key_wins_over_the_shared_one(self):
        with patch.dict(os.environ, {"HIT_OPENROUTER_KEY": "hit-only", "OPENROUTER_API_KEY": "shared"}):
            self.assertEqual(ext_cloud._key(), "hit-only")
        (self.root / ".env").write_text('HIT_OPENROUTER_KEY="from-file"\n')
        with patch.dict(os.environ, {"HIT_OPENROUTER_KEY": "", "OPENROUTER_API_KEY": "shared"}):
            self.assertEqual(ext_cloud._key(), "from-file")

    def test_missing_key(self):
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": ""}):
            code, reply = run(["cloud", "models"])
        self.assertEqual(reply["error"]["code"], "no_token")


if __name__ == "__main__":
    unittest.main()
