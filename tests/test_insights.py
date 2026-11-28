import hashlib
import json
import unittest
from pathlib import Path

from hit import ext_insights, store
from test_hit import Workspace


INSIGHTS = """Views
Views
30
Followers
20%
Non-followers
80%
Viewers
18
Interactions
Interactions
7
Reels interactions
0
Likes
1
Comments
5
Saves
0
Shares
0
Accounts engaged
2
Profile
Profile activity
0
Follows
0
Ad
"""


class InsightsTest(Workspace, unittest.TestCase):
    account = "insights_demo"
    post = "DEMO_ab-12"
    posted_at = "2026-11-15T17:00:00+00:00"
    captured_at = "2026-11-15T19:00:00+01:00"

    def setUp(self):
        super().setUp()
        self.evidence = Path(self.tmp.name) / "insights.txt"
        self.evidence.write_bytes(INSIGHTS.replace("\n", "\r\n").encode("utf-8"))

    def build_capture(self, **overrides):
        options = {
            "account": self.account,
            "post": self.post,
            "kind": "reel",
            "posted_at": self.posted_at,
            "captured_at": self.captured_at,
            "checkpoint": "1h",
        }
        options.update(overrides)
        return ext_insights.build_capture(self.evidence, **options)

    def test_capture_preserves_ui_metrics_and_evidence(self):
        payload = self.build_capture()
        self.assertEqual(payload["account"], self.account)
        post, = payload["posts"]
        self.assertEqual(post["code"], self.post)
        self.assertEqual(post["kind"], "reel")
        expected_metrics = {
            "views": 30,
            "ui_viewers": 18,
            "reach": None,
            "views_nonfollower_pct": 80,
            "interactions": 7,
            "ui_reel_interactions": 0,
            "likes": 1,
            "comments": 5,
            "saves": 0,
            "shares": 0,
            "follows": 0,
            "avg_watch_time_ms": None,
            "skip_rate": None,
            "retention_status": "not_exposed_in_recorded_web_insights",
            "evidence_path": str(self.evidence.resolve()),
            "evidence_sha256": hashlib.sha256(self.evidence.read_bytes()).hexdigest(),
            "age_minutes": 60,
            "checkpoint": "1h",
        }
        for key, value in expected_metrics.items():
            with self.subTest(metric=key):
                self.assertEqual(post["metrics"][key], value)

    def test_capture_parses_exact_grouped_counts_and_unavailable_values(self):
        body = INSIGHTS.replace("Views\n30\n", "Views\n1,234\n")
        self.evidence.write_text(body.replace("Saves\n0\n", "Saves\n--\n"), encoding="utf-8")
        metrics = self.build_capture()["posts"][0]["metrics"]
        self.assertEqual(metrics["views"], 1234)
        self.assertIsNone(metrics["saves"])
        self.assertEqual(metrics["shares"], 0)

    def test_post_capture_keeps_follower_splits_and_view_sources_separate(self):
        body = INSIGHTS.replace("Viewers\n18\n", "Viewers\n18\nFrom Home\n9\nFrom Profile\n21\n")
        body = body.replace(
            "Reels interactions\n0\n",
            "Followers\n71.4%\nNon-followers\n28.6%\nPost interactions\n6\n",
        )
        self.evidence.write_text(body, encoding="utf-8")
        post, = self.build_capture(kind="post")["posts"]
        self.assertEqual(post["kind"], "post")
        metrics = post["metrics"]
        self.assertEqual(metrics["views_nonfollower_pct"], 80)
        self.assertEqual(metrics["interactions_nonfollower_pct"], 28.6)
        self.assertEqual(metrics["from_home"], 9)
        self.assertEqual(metrics["from_profile"], 21)
        self.assertEqual(metrics["interactions"], 7)
        self.assertEqual(metrics["ui_post_interactions"], 6)

    def test_capture_rejects_unsupported_retention_metric_inside_panel(self):
        body = "What was the watch time for this reel?\n" + INSIGHTS
        self.evidence.write_text(body, encoding="utf-8")
        self.assertEqual(self.build_capture()["posts"][0]["metrics"]["views"], 30)

        body = body.replace("Viewers\n18\n", "Viewers\n18\nAverage watch time\n0:08\n")
        self.evidence.write_text(body, encoding="utf-8")
        with self.assertRaisesRegex(store.HitError, "retention layout"):
            self.build_capture()

    def test_capture_rejects_incomplete_or_ambiguous_counts(self):
        invalid_bodies = {
            "missing Shares": INSIGHTS.replace("Shares\n0\n", ""),
            "missing Follows": INSIGHTS.replace("Follows\n0\n", ""),
            "conflicting Shares": INSIGHTS.replace("Shares\n0\n", "Shares\n0\nShares\n2\n"),
            "rounded Views": INSIGHTS.replace("Views\n30\n", "Views\n1.2K\n"),
            "two panels with identical counts": INSIGHTS + INSIGHTS,
        }
        for case, body in invalid_bodies.items():
            with self.subTest(case=case):
                self.evidence.write_text(body, encoding="utf-8")
                with self.assertRaises(store.HitError):
                    self.build_capture()

    def test_capture_rejects_invalid_identity_and_timestamps(self):
        invalid_options = (
            {"account": "../demo"},
            {"post": "invalid/code"},
            {"posted_at": "2026-11-15T17:00:00"},
            {"captured_at": "2026-11-15T18:00:00"},
            {"captured_at": "yesterday"},
            {"captured_at": "2026-11-15T17:59:59+01:00"},
        )
        for options in invalid_options:
            with self.subTest(options=options), self.assertRaises(store.HitError):
                self.build_capture(**options)

    def test_cli_preview_write_and_replay(self):
        args = (
            "insights", "import", "--file", str(self.evidence),
            "--account", self.account, "--post", self.post, "--kind", "reel",
            "--posted-at", self.posted_at, "--captured-at", self.captured_at,
            "--checkpoint", "1h",
        )
        directory = store.home() / "accounts" / self.account
        code, out = self.run_cli(*args)
        self.assertEqual(code, 0, out)
        preview = json.loads(out)["data"]
        self.assertIs(preview["written"], False)
        self.assertEqual(preview["payload"], self.build_capture())
        self.assertFalse(directory.exists())

        code, out = self.run_cli(*args, "--write")
        self.assertEqual(code, 0, out)
        result = json.loads(out)["data"]
        self.assertIs(result["written"], True)
        self.assertEqual(result["ingest"]["snapshots_written"], 1)
        post, = store.load(self.account)["posts"]
        self.assertEqual(post["code"], self.post)
        self.assertEqual(post["metrics"], preview["payload"]["posts"][0]["metrics"])

        code, out = self.run_cli(*args, "--write")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["data"]["ingest"]["snapshots_written"], 0)
        self.assertEqual(len(store.read_jsonl(directory / "snapshots.jsonl")), 1)
