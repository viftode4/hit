import hashlib
import json
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from hit import ext_insights, store
from test_hit import Workspace


OVERVIEW = ["Summary", "Views", "151", "Viewers", "90", "Average watch time", "8s",
            "Follows", "0", "Views over time", "All", "Followers", "Non-followers"]
ENGAGEMENT = ["Actions after viewing", "Profile visits", "1", "Follows", "0", "Interactions",
              "Likes", "3", "Comments", "3", "Reposts", "3", "Shares", "--", "Saves", "0"]


def xml_panel(body, selected="Overview"):
    root = ET.Element("hierarchy", rotation="0")
    def node(parent, text="", **kwargs):
        return ET.SubElement(parent, "node", text=text, package="com.instagram.android", **kwargs)
    page = node(root)
    node(page, "Reel insights")
    # These anonymous icon totals must never become metrics.
    for value in ("999", "999", "999", "999", "999"):
        node(page, value)
    for tab in ("Overview", "Engagement", "Audience"):
        node(node(page, selected=str(tab == selected).lower()), tab)
    for value in body:
        node(page, value)
    return ET.tostring(root)


class NativeInsightsTest(Workspace, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.file = Path(self.tmp.name) / "panel.xml"
        self.file.write_bytes(xml_panel(OVERVIEW))

    def capture(self, **kwargs):
        options = dict(account="native_demo", post="DEMO_ab-12", kind="reel",
                       posted_at="2026-11-26T19:00:00Z", captured_at="2026-11-26T20:00:00Z",
                       checkpoint="native-retention", format="android-xml")
        options.update(kwargs)
        return ext_insights.build_capture(self.file, **options)

    def test_overview_keeps_viewers_distinct_and_duration_precision(self):
        p = self.capture()
        self.assertEqual(p["source"], "android-native-insights")
        m = p["posts"][0]["metrics"]
        for key, value in dict(views=151, ui_viewers=90, follows=0,
                               avg_watch_time_ms=8000, ui_avg_watch_time_display="8s",
                               native_tab="Overview", age_minutes=60).items():
            self.assertEqual(m[key], value)
        self.assertIn("whole seconds", m["avg_watch_time_precision"])
        self.assertEqual(m["evidence_sha256"], hashlib.sha256(self.file.read_bytes()).hexdigest())
        self.assertNotIn("likes", m)
        self.assertNotIn("shares", m)

    def test_engagement_preserves_unavailable_shares_and_optional_visits(self):
        for body, visits in ((ENGAGEMENT, 1), (ENGAGEMENT[0:1] + ENGAGEMENT[3:], None)):
            with self.subTest(visits=visits):
                self.file.write_bytes(xml_panel(body, "Engagement"))
                m = self.capture()["posts"][0]["metrics"]
                self.assertEqual(m["profile_visits"], visits)
                self.assertIsNone(m["shares"])
                self.assertEqual(m["saves"], 0)
                self.assertEqual(m["reposts"], 3)
                self.assertNotIn("avg_watch_time_ms", m)
                self.assertNotIn("views", m)

    def test_unavailable_average_watch_is_not_zero(self):
        self.file.write_bytes(xml_panel(["--" if v == "8s" else v for v in OVERVIEW]))
        m = self.capture()["posts"][0]["metrics"]
        self.assertIsNone(m["avg_watch_time_ms"])
        self.assertEqual(m["ui_avg_watch_time_display"], "--")

    def test_rejects_ambiguous_incomplete_wrong_tab_and_unsupported_counts(self):
        cases = [
            (OVERVIEW, "Audience"), (ENGAGEMENT, "Overview"),
            (OVERVIEW + ENGAGEMENT, "Overview"),
            (OVERVIEW[:2] + OVERVIEW[3:], "Overview"),
            (OVERVIEW[:3] + ["Views", "151"] + OVERVIEW[3:], "Overview"),
            (["1.2K" if v == "151" else v for v in OVERVIEW], "Overview"),
            (ENGAGEMENT[:-2], "Engagement"),
            (ENGAGEMENT + ["Shares", "--"], "Engagement"),
            (["Average watch time", "8s"], "Overview"),
        ]
        for body, selected in cases:
            with self.subTest(body=body, selected=selected):
                self.file.write_bytes(xml_panel(body, selected))
                with self.assertRaises(store.HitError):
                    self.capture()

    def test_rejects_unobserved_duration_units(self):
        for value in ("0:08", "8", "8.5s", "1m 8s", "8 seconds"):
            with self.subTest(value=value):
                self.file.write_bytes(xml_panel([value if v == "8s" else v for v in OVERVIEW]))
                with self.assertRaises(store.HitError):
                    self.capture()

    def test_rejects_malformed_wrong_app_or_multiple_xml(self):
        valid = xml_panel(OVERVIEW)
        for body in (b"<broken", b"<html/>", valid + valid,
                     valid.replace(b"com.instagram.android", b"other.app"),
                     b'<!DOCTYPE hierarchy [<!ENTITY x "oops">]>' + valid):
            with self.subTest(body=body[:80]):
                self.file.write_bytes(body)
                with self.assertRaises(store.HitError):
                    self.capture()

    def test_common_identity_and_time_validation(self):
        for options in ({"account": "../escape"}, {"post": "bad/code"}, {"kind": "post"},
                        {"captured_at": "2026-11-26T20:00:00"},
                        {"captured_at": "2026-11-26T18:59:00Z"}, {"format": "unknown"}):
            with self.subTest(options=options), self.assertRaises(store.HitError):
                self.capture(**options)

    def test_cli_preview_write_keeps_tabs_as_separate_snapshots(self):
        args = ["insights", "import", "--file", str(self.file), "--format", "android-xml",
                "--account", "native_demo", "--post", "DEMO_ab-12", "--kind", "reel",
                "--posted-at", "2026-11-26T19:00:00Z", "--captured-at", "2026-11-26T20:00:00Z"]
        code, out = self.run_cli(*args)
        self.assertEqual(code, 0, out)
        self.assertFalse(json.loads(out)["data"]["written"])
        self.assertFalse((store.home() / "accounts" / "native_demo").exists())
        code, out = self.run_cli(*args, "--write")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["data"]["ingest"]["snapshots_written"], 1)
        self.file.write_bytes(xml_panel(ENGAGEMENT, "Engagement"))
        args[-1] = "2026-11-26T20:00:15Z"
        code, out = self.run_cli(*args, "--write")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["data"]["ingest"]["snapshots_written"], 1)
        m = json.loads(out)["data"]["payload"]["posts"][0]["metrics"]
        self.assertNotIn("views", m)
        self.assertNotIn("avg_watch_time_ms", m)
        latest, = store.load("native_demo")["posts"]
        self.assertEqual(latest["metrics"]["views"], 151)
        self.assertEqual(latest["metrics"]["ui_viewers"], 90)
        self.assertEqual(latest["metrics"]["avg_watch_time_ms"], 8000)
        self.assertEqual(latest["metrics"]["retention_status"], "average_watch_time_observed_native")
        self.assertIsNone(latest["metrics"]["shares"])
        snapshots = store.read_jsonl(store.account_dir("native_demo") / "snapshots.jsonl")
        self.assertEqual(len(snapshots), 2)
        self.assertNotEqual(snapshots[0]["captured_at"], snapshots[1]["captured_at"])
        self.assertNotIn("avg_watch_time_ms", snapshots[1]["metrics"])
