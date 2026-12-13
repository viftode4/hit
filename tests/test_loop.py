import argparse
import json
import sys
import unittest
from unittest import mock

from hit import cli, ext_loop, store
from test_hit import Workspace


class LoopTest(Workspace, unittest.TestCase):
    def setUp(self):
        super().setUp()
        extensions = mock.patch.object(cli, "EXTENSIONS", (ext_loop,))
        extensions.start()
        self.addCleanup(extensions.stop)

    def seed(self, posts, snapshots=()):
        directory = store.account_dir("demo")
        store.write_jsonl(directory / "posts.jsonl", posts)
        store.write_jsonl(directory / "snapshots.jsonl", list(snapshots))

    def snap(self, post_id, captured_at, **metrics):
        return {"scope": "post", "id": post_id, "captured_at": captured_at,
                "source": "test", "metrics": metrics}

    def test_due_marks_need_capture_at_or_after_each_mark(self):
        self.seed([
            {"id": "a", "code": "A", "posted_at": "2026-11-01T00:00:00+00:00"},
            {"id": "b", "code": "B", "posted_at": "2026-11-01T00:00:00+00:00"},
            {"id": "c", "code": "C", "posted_at": "2026-11-07T12:00:00+00:00"},
            {"id": "d", "code": "D", "posted_at": None},
        ], [self.snap("a", "2026-11-03T23:59:59+00:00", views=100),
            self.snap("b", "2026-11-08T01:00:00+01:00", views=100)])
        result = ext_loop.due("demo", now="2026-11-08T00:00:00+00:00")
        self.assertEqual(result["marks"], [1, 3, 7])
        self.assertTrue(result["sync_needed"])
        self.assertEqual([(p["id"], p["due_marks"]) for p in result["posts"]], [("a", [3, 7])])
        self.assertEqual(result["unknown_posted_at"], [{"id": "d", "code": "D", "posted_at": None}])

    def test_due_without_any_snapshot_and_future_posts(self):
        self.seed([{"id": "a", "posted_at": "2026-11-01T00:00:00+00:00"},
                   {"id": "b", "posted_at": "2026-11-20T00:00:00+00:00"}])
        result = ext_loop.due("demo", "7,1,3,3", now="2026-11-04T00:00:00+00:00")
        self.assertEqual(result["posts"][0]["due_marks"], [1, 3])
        self.assertIsNone(result["posts"][0]["captured_at"])
        self.assertEqual(len(result["posts"]), 1)

    def test_due_hour_mark_cli_at_exact_boundary(self):
        self.seed([{"id": "a", "code": "A", "posted_at": "2026-11-01T00:00:00+00:00"}])
        with mock.patch.object(store, "now_iso", return_value="2026-11-01T01:00:00+00:00"):
            code, out = self.run_cli("due", "--account", "demo", "--hours", "1")
        self.assertEqual(code, 0)
        result = json.loads(out)["data"]
        self.assertEqual(result["marks"], [1, 3, 7])
        self.assertEqual(result["hours"], [1])
        self.assertTrue(result["sync_needed"])
        self.assertEqual(result["posts"][0]["due_marks"], [])
        self.assertEqual(result["posts"][0]["due_hours"], [1])

    def test_hour_due_and_capture_boundaries(self):
        before = "2026-11-01T00:59:59.999999+00:00"
        exact = "2026-11-01T01:00:00+00:00"
        after = "2026-11-01T01:00:00.000001+00:00"
        for now, captured, expected in (
            (before, None, False), (exact, None, True), (after, None, True),
            (exact, before, True), (exact, exact, False), (exact, after, True),
            (after, after, False), (after, "2026-11-01T02:00:00+01:00", False),
        ):
            with self.subTest(now=now, captured=captured):
                snapshots = [self.snap("a", captured, views=10)] if captured else []
                self.seed([{"id": "a", "posted_at": "2026-11-01T00:00:00+00:00"}], snapshots)
                result = ext_loop.due("demo", now=now, hours="1")
                self.assertEqual(result["sync_needed"], expected)
                self.assertEqual([p["due_hours"] for p in result["posts"]], [[1]] if expected else [])

    def test_hour_marks_combine_with_day_marks_and_human_labels(self):
        self.seed([{"id": "a", "code": "A", "posted_at": "2026-11-01T00:00:00+00:00"}])
        with mock.patch.object(store, "now_iso", return_value="2026-11-02T00:00:00+00:00"):
            code, out = self.run_cli("due", "--account", "demo", "--marks", "1", "--hours", "24,1,1")
            self.assertEqual(code, 0)
            result = json.loads(out)["data"]
            self.assertEqual(result["hours"], [1, 24])
            self.assertEqual(result["posts"][0]["due_hours"], [1, 24])
            self.assertEqual(result["posts"][0]["due_marks"], [1])
            code, out = self.run_cli("due", "--account", "demo", "--marks", "1",
                                     "--hours", "1", "--human")
            self.assertEqual(code, 0)
            self.assertIn("A  hour 1; day 1  age 1 days", out)
        # A capture at 1h satisfies that checkpoint, but not later hour/day marks.
        self.seed([{"id": "a", "posted_at": "2026-11-01T00:00:00+00:00"}],
                  [self.snap("a", "2026-11-01T01:00:00+00:00", views=10)])
        result = ext_loop.due("demo", now="2026-11-02T00:00:00+00:00", hours="1,24")
        self.assertEqual(result["posts"][0]["due_hours"], [24])
        self.assertEqual(result["posts"][0]["due_marks"], [1])

    def test_default_day_output_is_unchanged(self):
        self.seed([{"id": "a", "code": "A", "posted_at": "2026-11-01T00:00:00+00:00"}])
        result = ext_loop.due("demo", now="2026-11-02T00:00:00+00:00")
        self.assertEqual(result, {
            "account": "demo", "as_of": "2026-11-02T00:00:00+00:00", "marks": [1, 3, 7],
            "posts": [{"id": "a", "code": "A", "posted_at": "2026-11-01T00:00:00+00:00",
                       "age_days": 1.0, "due_marks": [1], "captured_at": None}],
            "sync_needed": True, "unknown_posted_at": [],
        })
        self.assertEqual(ext_loop.human_due(result),
                         "DUE  @demo  1 posts need a re-read\n  A  day 1  age 1 days\nsync_needed: true")

    def test_account_snapshots_do_not_satisfy_post_marks(self):
        self.seed([{"id": "a", "posted_at": "2026-11-01T00:00:00+00:00"}], [
            {"scope": "account", "id": "demo", "captured_at": "2026-11-08T00:00:00+00:00",
             "metrics": {"followers": 200}}])
        self.assertEqual(ext_loop.due("demo", now="2026-11-08T00:00:00+00:00")["posts"][0]["due_marks"],
                         [1, 3, 7])

    def test_future_snapshot_does_not_satisfy_a_mark(self):
        self.seed([{"id": "a", "posted_at": "2026-11-01T00:00:00+00:00"}], [
            self.snap("a", "2026-11-20T00:00:00+00:00", views=100)])
        self.assertTrue(ext_loop.due("demo", now="2026-11-08T00:00:00+00:00")["sync_needed"])

    def test_due_empty_or_unknown_dates_do_not_guess(self):
        self.seed([{"id": "a", "posted_at": None}])
        result = ext_loop.due("demo", now="2026-11-08T00:00:00+00:00")
        self.assertEqual(result["posts"], [])
        self.assertFalse(result["sync_needed"])
        self.assertEqual(len(result["unknown_posted_at"]), 1)
        self.seed([])
        self.assertEqual(ext_loop.due("demo")["unknown_posted_at"], [])

    def test_invalid_marks_are_structured_errors(self):
        for option in ("--marks", "--hours"):
            for marks in ("", "1,,3", "0", "-1", "nan", "inf", "-inf", "1.5"):
                with self.subTest(option=option, marks=marks):
                    code, out = self.run_cli("due", "--account", "demo", f"{option}={marks}")
                    self.assertEqual(code, 1)
                    self.assertEqual(json.loads(out)["error"]["code"], "invalid_payload")

    def test_checkpoint_selects_one_same_source_snapshot_per_mature_post(self):
        self.seed([
            {"id": "A", "code": "a", "posted_at": "2026-11-20T00:00:00Z"},
            {"id": "B", "code": "b", "posted_at": "2026-11-20T00:00:00Z"},
            {"id": "C", "code": "c", "posted_at": "2026-11-20T01:00:00Z"},
            {"id": "D", "code": "d"},
        ], [
            self.snap("A", "2026-11-20T01:03:00Z", views=11, shares=5),
            dict(self.snap("A", "2026-11-20T01:00:00Z", views=22, shares=2), source="other"),
            self.snap("A", "2026-11-20T01:25:00Z", views=27, shares=4),
            self.snap("A", "2026-11-20T00:57:00Z", views=10, reach=8, shares=0),
            self.snap("B", "2026-11-20T01:16:00Z", views=9),
            self.snap("C", "2026-11-20T01:58:00Z", views=3),
        ])
        with mock.patch.object(store, "now_iso", return_value="2026-11-20T01:59:00Z"):
            args = ("checkpoint", "--account", "demo", "--source", "test",
                    "--hours", "1", "--within-minutes", "15")
            code, out = self.run_cli(*args)
            self.assertEqual(code, 0)
            data = json.loads(out)["data"]
            self.assertEqual(data["eligible_posts"], 2)
            self.assertEqual([post["id"] for post in data["missing_capture"]], ["B"])
            self.assertEqual([post["id"] for post in data["unknown_posted_at"]], ["D"])
            self.assertEqual(len(data["posts"]), 1)
            row = data["posts"][0]
            self.assertEqual((row["id"], row["age_minutes"]), ("A", 57.0))
            self.assertEqual(row["metrics"], {"views": 10, "reach": 8, "shares": 0})
            self.assertEqual(row["derived"]["sends_per_reach"], 0)
            code, out = self.run_cli(*args, "--human")
            self.assertEqual(code, 0)
            self.assertIn("1/2 covered", out)
            self.assertIn("shares 0  follows -", out)

    def test_curve_orders_instants_and_keeps_partial_captures_separate(self):
        self.seed([{"id": "a", "code": "A", "posted_at": "2026-11-01T00:00:00+00:00"}], [
            self.snap("a", "2026-11-01T03:00:00+00:00", views=150, shares=1),
            self.snap("a", "2026-11-01T03:00:00+02:00", views=100, likes=10),
            self.snap("a", "2026-11-01T02:00:00+00:00", views=120, likes=8),
            self.snap("other", "2026-11-01T00:00:00+00:00", views=9999),
        ])
        result = ext_loop.curve("demo", "A")
        self.assertEqual(result["id"], "a")
        snapshots = result["snapshots"]
        self.assertEqual([s["age_hours"] for s in snapshots], [1, 2, 3])
        self.assertEqual(snapshots[0]["change"], {"views": None, "likes": None})
        self.assertEqual(snapshots[1]["change"], {"views": 20, "likes": -2})
        self.assertEqual(snapshots[2]["metrics"], {"views": 150, "shares": 1})
        self.assertEqual(snapshots[2]["change"], {"views": 30, "likes": None, "shares": None})
        self.assertEqual(ext_loop.curve("demo", "a"), result)

    def test_curve_missing_date_and_null_metrics_remain_unknown(self):
        self.seed([{"id": "a", "code": "A", "posted_at": None}], [
            self.snap("a", "2026-11-01T00:00:00+00:00", views=None),
            self.snap("a", "2026-11-02T00:00:00+00:00", views=10),
        ])
        snapshots = ext_loop.curve("demo", "a")["snapshots"]
        self.assertTrue(all(s["age_hours"] is None for s in snapshots))
        self.assertTrue(all(s["change"]["views"] is None for s in snapshots))

    @unittest.skipIf(sys.version_info < (3, 11), "store timestamp parsing requires Python 3.11")
    def test_z_timestamps_on_supported_python(self):
        self.seed([{"id": "a", "code": "A", "posted_at": "2026-11-01T00:00:00Z"}], [
            self.snap("a", "2026-11-02T00:00:00Z", views=100, reach=50, shares=5)])
        result = ext_loop.due("demo", now="2026-11-04T00:00:00Z")
        self.assertEqual(result["posts"][0]["due_marks"], [3])
        self.assertEqual(ext_loop.curve("demo", "A")["snapshots"][0]["age_hours"], 24)
        ext_loop.hook_set("demo", "A", "hello")
        self.assertEqual(ext_loop.hook_list("demo")["hooks"][0]["derived"]["sends_per_reach"], 0.1)

    def test_curve_without_snapshots(self):
        self.seed([{"id": "a", "posted_at": None}])
        self.assertEqual(ext_loop.curve("demo", "a")["snapshots"], [])

    def test_hook_set_resolves_code_and_appends_without_rewriting(self):
        code, out = self.run_cli("hook", "set", "--account", "demo", "--post", "A", "--line", "first line",
                                 "--formula", "nobody tells you", "--series", "NL", "--note", "spoken")
        result = json.loads(out)
        self.assertEqual((code, result["command"]), (0, "hook set"))
        row = result["data"]
        self.assertEqual(row["id"], "3979704244727006662")
        self.assertEqual((row["line"], row["formula"], row["series"], row["note"]),
                         ("first line", "nobody tells you", "NL", "spoken"))
        path = store.account_dir("demo") / "hooks.jsonl"
        first = path.read_bytes()
        ext_loop.hook_set("demo", row["id"], "second line")
        self.assertTrue(path.read_bytes().startswith(first))
        self.assertEqual(len(store.read_jsonl(path)), 2)

    def test_hook_list_ranks_sends_then_lower_skip_and_preserves_zero(self):
        self.seed([
            {"id": "a", "code": "A", "posted_at": None},
            {"id": "b", "code": "B", "posted_at": None},
            {"id": "c", "code": "C", "posted_at": None},
            {"id": "d", "code": "D", "posted_at": None},
            {"id": "e", "code": "E", "posted_at": None},
        ], [self.snap("a", "2026-11-01T00:00:00+00:00", reach=100, shares=5, skip_rate=20, views=100),
            self.snap("a", "2026-11-02T00:00:00+00:00", views=200),
            self.snap("b", "2026-11-01T00:00:00+00:00", reach=100, shares=5, skip_rate=0, views=300),
            self.snap("c", "2026-11-01T00:00:00+00:00", reach=100, shares=10, skip_rate=90),
            self.snap("d", "2026-11-01T00:00:00+00:00", reach=100, shares=0),
            self.snap("e", "2026-11-01T00:00:00+00:00", reach=100)])
        for post in ("a", "b", "c", "d", "e"):
            ext_loop.hook_set("demo", post, f"hook {post}")
        result = ext_loop.hook_list("demo")
        self.assertEqual([row["id"] for row in result["hooks"]], ["c", "b", "a", "d", "e"])
        a = result["hooks"][2]
        self.assertEqual(a["metrics"]["views"], 200)
        self.assertEqual(a["metrics"]["shares"], 5)
        self.assertEqual(a["derived"]["sends_per_reach"], 0.05)
        self.assertEqual(a["derived"]["outlier_multiple"], 0.8)
        self.assertEqual(a["metrics_captured_at"], "2026-11-02T00:00:00+00:00")
        self.assertIsNone(result["hooks"][-1]["derived"]["sends_per_reach"])

    def test_hook_list_keeps_every_logged_line_and_empty_list_works(self):
        self.assertEqual(ext_loop.hook_list("demo")["hooks"], [])
        ext_loop.hook_set("demo", "A", "one")
        ext_loop.hook_set("demo", "A", "two")
        self.assertEqual([row["line"] for row in ext_loop.hook_list("demo")["hooks"]], ["one", "two"])

    def test_invalid_hook_does_not_append(self):
        for line in ("", "  "):
            code, out = self.run_cli("hook", "set", "--account", "demo", "--post", "A", "--line", line)
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)["error"]["code"], "invalid_payload")
        self.assertFalse((store.account_dir("demo") / "hooks.jsonl").exists())

    def test_unknown_account_and_post_errors(self):
        for args, error in [(("due", "--account", "absent"), "unknown_account"),
                            (("curve", "--account", "demo", "--post", "absent"), "unknown_post"),
                            (("hook", "set", "--account", "demo", "--post", "absent", "--line", "x"),
                             "unknown_post")]:
            code, out = self.run_cli(*args)
            self.assertEqual((code, json.loads(out)["error"]["code"]), (1, error))
        self.assertFalse((store.account_dir("demo") / "hooks.jsonl").exists())

    def test_unsafe_account_is_rejected(self):
        code, out = self.run_cli("hook", "set", "--account", "../demo", "--post", "A", "--line", "x")
        self.assertEqual((code, json.loads(out)["error"]["code"]), (1, "invalid_payload"))

    def test_cli_due_curve_hooks_human_and_schema(self):
        with mock.patch.object(store, "now_iso", return_value="2026-11-20T00:00:00+00:00"):
            for command in (("due",), ("curve", "--post", "A"), ("hook", "list")):
                args = (*command, "--account", "demo")
                code, out = self.run_cli(*args)
                self.assertEqual((code, json.loads(out)["ok"]), (0, True))
                code, out = self.run_cli(*args, "--human")
                self.assertEqual(code, 0)
                self.assertTrue(out.strip())
            code, out = self.run_cli("hook", "set", "--account", "demo", "--post", "A", "--line", "hello", "--human")
            self.assertEqual(code, 0)
            self.assertIn("hello", out)
            code, out = self.run_cli("hook", "list", "--account", "demo", "--human")
            self.assertIn("hello", out)
        code, out = self.run_cli("schema")
        self.assertTrue(set(ext_loop.COMMANDS).issubset(json.loads(out)["data"]["commands"]))

    def test_run_leaves_other_commands_alone(self):
        self.assertIsNone(ext_loop.run(argparse.Namespace(command="audit")))


if __name__ == "__main__":
    unittest.main()
