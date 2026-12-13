import argparse
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from hit import analysis, api, boost, cli, store

CAPTURE = {
    "account": "demo",
    "captured_at": "2026-11-15T18:00:00+00:00",
    "source": "test",
    "account_metrics": {"followers": 200, "reels": 0, "profile_visits_90d": 900},
    "posts": [
        {"id": "3979704244727006662", "code": "A", "caption": "strong with strangers",
         "metrics": {"views": 4000, "views_nonfollower_pct": 75, "viewers": 1500, "interactions": 120,
                     "interactions_nonfollower_pct": 30, "likes": 100, "shares": 0, "saves": 0,
                     "from_profile": 2400, "profile_visits": 60, "follows": 1}},
        {"id": "3955517952023392885", "code": "B", "caption": "followers only",
         "metrics": {"views": 2000, "views_nonfollower_pct": 70, "viewers": 1000, "interactions": 60,
                     "interactions_nonfollower_pct": 5, "likes": 55, "shares": 0, "saves": 0,
                     "from_profile": 1600, "profile_visits": 50, "follows": 0}},
        {"id": "3900560426375094962", "code": "C", "caption": "too old for views",
         "metrics": {"likes": 50, "comments": 5}},
    ],
}


class Workspace:
    """Temporary account data and Graph state for each demo test."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.enterContext(mock.patch.dict(os.environ, {
            "HIT_HOME": self.tmp.name,
            "HIT_GRAPH_STATE": os.path.join(self.tmp.name, "graph"),
        }))
        store.ingest(CAPTURE)

    def run_cli(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(list(argv))
        return code, out.getvalue()


class HitTest(Workspace, unittest.TestCase):
    def test_help_for_every_registered_command_and_group(self):
        parser = cli.build_parser()

        def command_paths(node, path=()):
            yield path
            for action in node._actions:
                if isinstance(action, argparse._SubParsersAction):
                    for name, child in action.choices.items():
                        yield from command_paths(child, (*path, name))

        for path in command_paths(parser):
            with self.subTest(path=path):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err), self.assertRaises(SystemExit) as caught:
                    parser.parse_args([*path, "--help"])
                self.assertEqual(caught.exception.code, 0)
                self.assertIn("hit " + " ".join(path), out.getvalue())
                self.assertEqual(err.getvalue(), "")

    def test_posted_at_decodes_instagram_id(self):
        self.assertTrue(store.posted_at_from_id("3979704244727006662").startswith("2026-09-05"))
        self.assertIsNone(store.posted_at_from_id("not-a-number"))

    def test_ingest_is_idempotent_for_same_capture(self):
        again = store.ingest(CAPTURE)
        self.assertEqual(again["snapshots_written"], 0)
        self.assertEqual(again["posts_added"], 0)
        self.assertEqual(again["posts_total"], 3)

    def test_newer_capture_replaces_latest_metrics(self):
        later = json.loads(json.dumps(CAPTURE))
        later["captured_at"] = "2026-11-16T18:00:00+00:00"
        later["posts"][0]["metrics"]["views"] = 5000
        store.ingest(later)
        post = next(p for p in store.load("demo")["posts"] if p["code"] == "A")
        self.assertEqual(post["metrics"]["views"], 5000)

    def test_stranger_response_separates_posts(self):
        rows, median_views = analysis.enrich(store.load("demo")["posts"])
        by_code = {r["code"]: r["derived"] for r in rows}
        self.assertEqual(median_views, 3000)
        self.assertEqual(by_code["A"]["stranger_response_per_1000"], 12.0)   # 36 / 3000
        self.assertAlmostEqual(by_code["B"]["stranger_response_per_1000"], 2.1, places=1)
        self.assertIsNone(by_code["C"]["views"])
        self.assertIsNone(by_code["C"]["stranger_response_per_1000"])

    def test_audit_finds_profile_and_send_problems(self):
        result = analysis.audit(store.load("demo"))
        codes = {f["code"] for f in result["findings"]}
        self.assertEqual(result["ranked_by_stranger_response"][0]["code"], "A")
        self.assertAlmostEqual(result["follows_per_profile_visit"], 1 / 110)
        self.assertLessEqual({"nothing_sent", "profile_not_converting", "views_come_from_profile",
                              "no_reels", "free_profile_traffic"}, codes)

    def test_viewers_are_not_used_as_reach(self):
        for field in ("viewers", "ui_viewers"):
            with self.subTest(field=field):
                metrics = {"views": 21, field: 5, "shares": 2}
                result = analysis.derive({"metrics": metrics})
                self.assertIsNone(result["reach"])
                self.assertEqual(result["ui_viewers"], 5)
                self.assertIsNone(result["sends_per_reach"])
                metrics["reach"] = 0
                self.assertEqual(analysis.derive({"metrics": metrics})["reach"], 0)

    def test_audit_unknown_totals_are_not_zero(self):
        post = {"id": "unknown", "metrics": {"views": 21}}
        result = analysis.audit({"account": "demo", "posts": [post]})
        self.assertTrue(all(value is None for value in result["totals"].values()))
        self.assertIsNone(result["follows_per_profile_visit"])
        self.assertNotIn("nothing_sent", {f["code"] for f in result["findings"]})
        text = cli.human_audit(result)
        self.assertNotIn("0 sends", text)
        self.assertNotIn("None", text)

    def test_audit_partial_totals_remain_unknown_but_known_zeros_survive(self):
        metrics = {"views": 21, "shares": 0, "saves": 0, "follows": 0,
                   "profile_visits": 0, "reach": 0}
        state = {"account": "demo", "posts": [{"id": "known", "metrics": metrics}]}
        result = analysis.audit(state)
        self.assertTrue(all(value == 0 for value in result["totals"].values()))
        state["posts"].append({"id": "missing", "metrics": {"views": 2, "shares": None}})
        result = analysis.audit(state)
        self.assertTrue(all(value is None for value in result["totals"].values()))
        self.assertNotIn("nothing_sent", {f["code"] for f in result["findings"]})

    def test_unknown_reach_and_partial_share_totals_do_not_break_findings(self):
        state = {"account": "demo", "posts": [
            {"id": "sent", "metrics": {"views": 20, "shares": 2, "reach": 10}},
            {"id": "unknown", "metrics": {"views": 5}},
        ]}
        result = analysis.audit(state)
        self.assertIsNone(result["totals"]["shares"])
        self.assertIsNone(result["totals"]["reach"])
        self.assertIn("most_sent", {f["code"] for f in result["findings"]})
        state["posts"] = [{"id": "zero", "metrics": {"views": 5, "shares": 0}}]
        result = analysis.audit(state)
        self.assertIsNone(result["totals"]["reach"])
        finding = next(f for f in result["findings"] if f["code"] == "nothing_sent")
        self.assertIn("unknown", finding["evidence"])

    def test_send_rate_uses_matched_reach_and_preserves_known_zero(self):
        split = {"views": 20, "views_nonfollower_pct": 50,
                 "interactions": 2, "interactions_nonfollower_pct": 50}
        state = {"account": "demo", "posts": [
            {"id": "zero", "caption": "Measured zero", "metrics": dict(split, shares=0, reach=10)},
            {"id": "sent", "caption": "Measured sends", "metrics": dict(split, shares=2, reach=90)},
            {"id": "unknown", "caption": "Missing sends", "metrics": dict(split, reach=80)},
            {"id": "no_reach", "metrics": {"views": 20, "shares": 9}},
            {"id": "zero_reach", "metrics": {"views": 20, "shares": 0, "reach": 0}},
        ]}
        result = analysis.audit(state)
        self.assertEqual(result["send_rate_sample"], {
            "posts": 2, "viewed_posts": 5, "shares": 2,
            "reach": 100, "shares_per_1000_reach": 20.0,
        })
        ranking = next(f for f in result["findings"] if f["code"] == "most_sent")
        self.assertIn("highest recorded send rate", ranking["claim"])
        self.assertIn("2 of 5 posts", ranking["evidence"])
        self.assertIn("2 sends, 100 summed post reach, 20.0/1k", cli.human_audit(result))

        plan = cli.human_plan(boost.plan(state, 50, 5))
        self.assertIn("0 sends (0.0/1k reach)  Measured zero", plan)
        self.assertIn("- sends (-/1k reach)  Missing sends", plan)

    def test_boost_plan_holds_when_profile_does_not_convert(self):
        plan = boost.plan(store.load("demo"), budget=50, days=5)
        self.assertEqual(plan["verdict"], "fix_profile_first")
        self.assertTrue(plan["conversion"]["measured"])
        self.assertEqual(plan["forecast_at_current_conversion"]["impressions"], [4167, 10000])
        self.assertEqual(plan["candidates"][0]["code"], "A")
        self.assertEqual(plan["test"]["spend"], 10)

    def test_boost_plan_with_measured_prices(self):
        plan = boost.plan(store.load("demo"), 50, 5, {"cpm_low": 10, "cpm_high": 10})
        self.assertEqual(plan["forecast_at_current_conversion"]["impressions"], [5000, 5000])

    def test_partial_profile_activity_keeps_unobserved_conversion_unknown(self):
        state = {"account": "demo", "posts": [
            {"id": "both", "metrics": {"views": 21, "profile_visits": 9, "follows": 0}},
            {"id": "visits", "metrics": {"views": 100, "profile_visits": 900}},
            {"id": "follows", "metrics": {"views": 15, "follows": 7}},
        ]}
        audit = analysis.audit(state)
        self.assertEqual(audit["profile_activity_sample"], {
            "posts": 1, "viewed_posts": 3, "profile_visits": 9, "follows": 0,
        })
        self.assertIsNone(audit["follows_per_profile_visit"])
        self.assertIn("1 of 3 posts with views (9 visits, 0 credited follows)", cli.human_audit(audit))

        plan = boost.plan(state, 50, 5)
        self.assertFalse(plan["conversion"]["measured"])
        self.assertEqual(plan["forecast_at_current_conversion"]["followers"], [None, None])
        self.assertEqual(plan["forecast_at_current_conversion"]["profile_visits"], [21, 200])
        self.assertIn("followers unknown", cli.human_plan(plan))

        state["posts"] = state["posts"][:1]
        self.assertEqual(boost.plan(state, 50, 5)["forecast_at_current_conversion"]["followers"], [None, None])
        state["posts"][0]["metrics"]["profile_visits"] = 100
        self.assertEqual(boost.plan(state, 50, 5)["forecast_at_current_conversion"]["followers"], [0.0, 0.0])

    def test_campaign_measures_real_costs(self):
        started = boost.start("demo", "3979704244727006662", 50, 5, "profile_visits", followers=200)
        measured = boost.log("demo", started["campaign"], spend=20, impressions=4000, visits=40,
                             followers=205)["measured"]
        self.assertEqual(measured["cpm"], 5.0)
        self.assertEqual(measured["visit_rate"], 0.01)
        self.assertEqual(measured["cost_per_profile_visit"], 0.5)
        self.assertEqual(measured["cost_per_follower"], 4.0)
        with self.assertRaises(store.HitError):
            boost.log("demo", "c9", 1, 1, 1, 1)

    def test_cli_envelope_and_errors(self):
        code, out = self.run_cli("audit", "--account", "demo")
        body = json.loads(out)
        self.assertEqual((code, body["ok"], body["command"]), (0, True, "audit"))
        code, out = self.run_cli("audit", "--account", "nobody")
        body = json.loads(out)
        self.assertEqual((code, body["ok"], body["error"]["code"]), (1, False, "unknown_account"))
        code, out = self.run_cli("boost", "plan", "--account", "demo", "--budget", "50", "--days", "5",
                                 "--human")
        self.assertEqual(code, 0)
        self.assertIn("VERDICT: fix_profile_first", out)


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def fake_graph(path, params=None, opener=None):
    """A two-post account: one feed post already known from the dashboard, one new reel."""
    params = params or {}
    if path == "me/assigned_instagram_accounts":
        return {"data": [{"id": "178", "username": "Demo"}]}
    if path == "178":
        return {"username": "demo", "followers_count": 230, "follows_count": 210, "media_count": 2}
    if path == "178/media":
        if params.get("after") == "page2":
            return {"data": [{"id": "g-reel", "shortcode": "DRnewReel01", "media_product_type": "REELS",
                              "timestamp": "2026-11-16T10:00:00+0000", "like_count": 9, "comments_count": 1}],
                    "paging": {"cursors": {"after": "end"}}}
        return {"data": [{"id": "g-feed", "shortcode": api_code("3979704244727006662"),
                          "media_product_type": "FEED", "caption": "strong with strangers",
                          "timestamp": "2026-09-05T08:00:00+0000", "like_count": 101, "comments_count": 4}],
                "paging": {"cursors": {"after": "page2"}, "next": "https://example.invalid/?access_token=SECRET"}}
    if path == "g-feed/insights":
        return {"data": [{"name": "views", "values": [{"value": 4400}]},
                         {"name": "profile_visits", "values": [{"value": 70}]},
                         {"name": "saved", "values": [{"value": 2}]}]}
    if path == "g-reel/insights":
        if "," in params["metric"]:
            raise store.HitError("api_error", "one metric is not supported")
        if params["metric"] == "reposts":
            raise store.HitError("api_error", "not supported")
        return {"data": [{"name": params["metric"], "values": [{"value": 7}]}]}
    if path == "178/insights":
        return {"data": [{"name": "views", "total_value": {"value": 9000}}]}
    raise AssertionError(f"unexpected call {path}")


def api_code(media_id):
    number, out = int(media_id), ""
    while number:
        number, digit = divmod(number, 64)
        out = api.ALPHABET[digit] + out
    return out


class SyncTest(Workspace, unittest.TestCase):
    def test_shortcode_round_trip(self):
        self.assertEqual(api.media_id_from_code(api_code("3979704244727006662")), "3979704244727006662")

    def test_token_travels_in_a_header_not_the_url(self):
        seen = {}

        def opener(request, timeout):
            seen["url"], seen["auth"] = request.full_url, request.get_header("Authorization")
            return FakeResponse(b'{"data": []}')

        with mock.patch.dict(os.environ, {"IG_ACCESS_TOKEN": "tok-123"}):
            api.get("me/assigned_instagram_accounts", {"fields": "id"}, opener)
        self.assertNotIn("tok-123", seen["url"])
        self.assertEqual(seen["auth"], "Bearer tok-123")

    def test_missing_token_is_a_clear_error(self):
        with mock.patch.dict(os.environ, {"IG_ACCESS_TOKEN": "", "HOME": self.tmp.name}):
            with self.assertRaises(store.HitError) as caught:
                api.token()
        self.assertEqual(caught.exception.code, "no_token")

    def test_sync_merges_api_numbers_with_the_dashboard_split(self):
        with mock.patch.object(api, "get", fake_graph):
            code, out = self.run_cli("sync", "--account", "demo")
        body = json.loads(out)
        self.assertEqual((code, body["ok"]), (0, True), out)
        self.assertEqual(body["data"]["posts_added"], 1)
        self.assertEqual(body["data"]["account_metrics"]["reels"], 1)
        self.assertEqual(body["data"]["account_metrics"]["views_28d"], 9000)
        self.assertEqual(body["data"]["warnings"], ["DRnewReel01: no reposts"])

        state = store.load("demo")
        feed = next(p for p in state["posts"] if p["code"] == api_code("3979704244727006662"))
        self.assertEqual(feed["graph_id"], "g-feed")
        self.assertEqual(feed["metrics"]["views"], 4400)                 # fresh, from the API
        self.assertEqual(feed["metrics"]["views_nonfollower_pct"], 75)   # kept, from the dashboard
        self.assertEqual(feed["split_captured_at"], CAPTURE["captured_at"])
        self.assertEqual(feed["metrics"]["saves"], 2)
        reel = next(p for p in state["posts"] if p["code"] == "DRnewReel01")
        self.assertEqual((reel["kind"], reel["metrics"]["skip_rate"]), ("reel", 7))
        self.assertEqual(state["posts"][0]["code"], "DRnewReel01")       # newest first
        self.assertEqual(state["account_metrics"]["profile_visits_90d"], 900)
        self.assertEqual(state["account_metrics"]["followers"], 230)
        self.assertNotIn("no_reels", {f["code"] for f in analysis.audit(state)["findings"]})

    def test_post_without_any_insights_gets_one_plain_warning(self):
        def refuse(path, params=None, opener=None):
            if path.endswith("/insights") and path != "178/insights":
                raise store.HitError("api_error", "Invalid parameter")
            return fake_graph(path, params, opener)

        with mock.patch.object(api, "get", refuse):
            payload = api.capture("demo")
        self.assertEqual(len(payload["warnings"]), 2)
        self.assertIn("returns no insights", payload["warnings"][0])
        self.assertEqual(payload["posts"][0]["metrics"], {"likes": 101, "comments": 4})

    def test_targeted_sync_records_only_the_requested_post(self):
        store.ingest({
            "account": "demo", "captured_at": CAPTURE["captured_at"],
            "posts": [{"id": CAPTURE["posts"][0]["id"], "graph_id": "g-feed"}],
        })
        with mock.patch.object(api, "get", side_effect=fake_graph) as graph:
            status, out = self.run_cli("sync", "--account", "demo", "--post", "A")
        self.assertEqual(status, 0, out)
        graph.assert_called_once_with("g-feed/insights", {"metric": ",".join(api.METRICS["post"])}, None)
        receipt = json.loads(out)["data"]
        self.assertEqual(receipt["post_code"], "A")
        self.assertEqual(receipt["post_id"], CAPTURE["posts"][0]["id"])
        snapshots = store.read_jsonl(store.account_dir("demo") / "snapshots.jsonl")
        fresh = [row for row in snapshots if row["captured_at"] == receipt["captured_at"]]
        self.assertEqual(len(fresh), 1)
        self.assertEqual(fresh[0]["source"], "api")
        self.assertEqual(fresh[0]["metrics"], {"views": 4400, "profile_visits": 70, "saves": 2})

    def test_targeted_sync_without_insights_fails_without_writing_a_snapshot(self):
        store.ingest({
            "account": "demo", "captured_at": CAPTURE["captured_at"],
            "posts": [{"id": CAPTURE["posts"][0]["id"], "graph_id": "g-feed"}],
        })
        snapshots = store.account_dir("demo") / "snapshots.jsonl"
        before = snapshots.read_bytes()
        with mock.patch.object(api, "get", return_value={"data": []}):
            status, out = self.run_cli("sync", "--account", "demo", "--post", CAPTURE["posts"][0]["id"])
        self.assertEqual(status, 1)
        self.assertEqual(json.loads(out)["error"]["code"], "no_post_insights")
        self.assertEqual(snapshots.read_bytes(), before)

    def test_publication_sync_resolves_recent_shortcodes_without_insights(self):
        first, second = "DgQj5gdNLLu", "DgQlOGdBBF9"
        missing = "DgQmEFVoHKY"
        media = [
            {"id": "g-orange", "shortcode": first, "media_product_type": "REELS",
             "timestamp": "2026-11-27T20:41:02+0000", "like_count": 7,
             "permalink": f"https://www.instagram.com/reel/{first}/"},
            {"id": "g-toothpaste", "shortcode": second, "media_product_type": "REELS",
             "timestamp": "2026-11-27T20:52:43+0000", "comments_count": 2,
             "permalink": f"https://www.instagram.com/reel/{second}/"},
        ]
        snapshots = store.account_dir("demo") / "snapshots.jsonl"
        before = snapshots.read_bytes()
        with mock.patch.object(api, "find_account", return_value="178"), mock.patch.object(
            api, "get", return_value={"data": media, "paging": {"next": "cached-link", "cursors": {"after": "later"}}},
        ) as graph:
            status, out = self.run_cli("sync", "--account", "demo", "--publications", second, first, second, missing)
        self.assertEqual(status, 0, out)
        graph.assert_called_once_with("178/media", {"fields": api.OWNED_MEDIA_FIELDS, "limit": 50}, None)
        receipt = json.loads(out)["data"]
        self.assertEqual(receipt["posts_added"], 2)
        self.assertEqual(receipt["snapshots_written"], 0)
        self.assertEqual(receipt["missing_codes"], [missing])
        self.assertEqual([row["code"] for row in receipt["publications"]], [second, first])
        saved = {row["code"]: row for row in store.load("demo")["posts"]}
        self.assertEqual(saved[first]["graph_id"], "g-orange")
        self.assertEqual(saved[second]["posted_at"], "2026-11-27T20:52:43+00:00")
        self.assertEqual(snapshots.read_bytes(), before)

    def test_publication_sync_options_are_exclusive(self):
        for options in (("--limit", "0"), ("--check",), ("--post", "A")):
            with self.subTest(options=options), mock.patch.object(api, "get") as graph:
                status, out = self.run_cli("sync", "--account", "demo", "--publications", "A", *options)
                self.assertEqual(status, 1)
                self.assertEqual(json.loads(out)["error"]["code"], "invalid_options")
                graph.assert_not_called()

    def test_audit_names_the_most_sent_post_and_uses_the_first_caption_line(self):
        later = json.loads(json.dumps(CAPTURE))
        later["captured_at"] = "2026-11-17T00:00:00+00:00"
        later["posts"][1]["caption"] = "followers only\n\nsecond line"
        later["posts"][1]["metrics"]["shares"] = 20
        later["posts"][1]["metrics"]["reach"] = 1000
        store.ingest(later)
        result = analysis.audit(store.load("demo"))
        codes = {f["code"]: f for f in result["findings"]}
        self.assertNotIn("nothing_sent", codes)
        self.assertIn("'followers only'", codes["most_sent"]["claim"])
        row = next(r for r in result["ranked_by_stranger_response"] if r["code"] == "B")
        self.assertEqual((row["caption"], row["shares"], row["sends_per_1000_reach"]), ("followers only", 20, 20.0))

    def test_audience_and_scout_read_only(self):
        def graph(path, params=None, opener=None):
            params = params or {}
            if path == "178/insights":
                if params.get("metric") == "online_followers":
                    return {"data": []}
                if params.get("breakdown") == "country":
                    return {"data": [{"total_value": {"breakdowns": [{"results": [
                        {"dimension_values": ["NL"], "value": 3}, {"dimension_values": ["RO"], "value": 9}]}]}}]}
                raise store.HitError("api_error", "Not enough users")
            if path == "178" and "business_discovery" in params.get("fields", ""):
                if "nobody" in params["fields"]:
                    raise store.HitError("api_error", "178: Invalid user id (code 110)")
                return {"business_discovery": {"username": "other", "followers_count": 1000, "media": {"data": [
                    {"permalink": "p1", "like_count": 10, "view_count": 100, "media_product_type": "REELS"},
                    {"permalink": "p2", "like_count": 50, "view_count": 900, "media_product_type": "REELS"},
                    {"permalink": "p3", "like_count": 20, "view_count": 300, "media_product_type": "REELS"}]}}}
            return fake_graph(path, params, opener)

        with mock.patch.object(api, "get", graph):
            code, out = self.run_cli("audience", "--account", "demo")
            body = json.loads(out)["data"]
            self.assertEqual(body["follower_demographics.country"]["by"][0], {"name": "RO", "value": 9})
            self.assertTrue(body["warnings"])
            code, out = self.run_cli("scout", "account", "--account", "demo", "--target", "@other")
            media = json.loads(out)["data"]["media"]
            self.assertEqual([(m["permalink"], m["multiple"]) for m in media], [("p2", 3.0), ("p3", 1.0), ("p1", 0.33)])
            code, out = self.run_cli("scout", "account", "--account", "demo", "--target", "nobody")
            self.assertEqual(json.loads(out)["error"]["code"], "not_professional_account")
        saved = store.home() / "research" / "scout" / "accounts" / "other.jsonl"
        self.assertEqual(len(saved.read_text().splitlines()), 1)

    def test_sync_check_reads_the_accounts_own_follower_count(self):
        with mock.patch.object(api, "get", fake_graph):
            code, out = self.run_cli("sync", "--account", "demo", "--check")
        body = json.loads(out)["data"]
        self.assertEqual((code, body["reachable"], body["followers"], body["posts"]), (0, True, 230, 2))

    def test_sync_reports_a_token_that_cannot_see_the_account(self):
        with mock.patch.object(api, "get", fake_graph):
            code, out = self.run_cli("sync", "--account", "someone-else", "--check")
        self.assertEqual((code, json.loads(out)["error"]["code"]), (1, "account_not_assigned"))


if __name__ == "__main__":
    unittest.main()
