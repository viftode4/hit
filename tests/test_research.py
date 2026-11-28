import json
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from hit import cli, ext_research as research, store
from test_hit import Workspace


class ResearchTest(Workspace, unittest.TestCase):
    def setUp(self):
        super().setUp()
        dispatch = mock.patch.object(cli, "EXTENSIONS", (research,))
        dispatch.start()
        self.addCleanup(dispatch.stop)

    def row(self, **fields):
        return dict({"name": "@small", "followers": 200, "median": 100,
                     "views": 500, "hook": "Nobody tells you this", "url": "https://example.org/reel"}, **fields)

    def saved(self, relative, records):
        path = store.home() / "research" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        store.append_jsonl(path, records)
        return path

    def fake_runner(self, calls, missing=False):
        def runner(argv, **kwargs):
            calls.append(argv)
            self.assertTrue(kwargs["capture_output"])
            self.assertTrue(kwargs["text"])
            self.assertIn("--skip-download", argv)
            self.assertIn("--ignore-config", argv)
            if "--flat-playlist" in argv:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"channel_follower_count": None, "entries": [
                    {"id": "low", "view_count": 100, "duration": 12},
                    {"id": "high", "view_count": 1000, "title": "winner"},
                    {"id": "middle", "view_count": 200},
                    {"id": "unknown", "view_count": None}]}))
            if not missing:
                output = Path(argv[argv.index("-o") + 1].replace("%(ext)s", "en.json3"))
                output.write_text(json.dumps({"events": [
                    {"tStartMs": 0, "segs": [{"utf8": "Hello", "tOffsetMs": 100},
                                              {"utf8": "world", "tOffsetMs": 2900},
                                              {"utf8": "too late", "tOffsetMs": 3000}]},
                    {"tStartMs": 100, "segs": [{"utf8": "Hello"}]},
                    {"tStartMs": 5000, "segs": [{"utf8": "later"}]}]}))
            return SimpleNamespace(returncode=0, stdout="")
        return runner

    def test_shorts_median_missing_views_ranking_and_timed_hooks(self):
        calls = []
        data = research.shorts("@Public", limit=15, hooks=2, runner=self.fake_runner(calls))
        self.assertEqual(data["median"], 200)
        self.assertIsNone(data["followers"])
        self.assertEqual([(m["id"], m["multiple"]) for m in data["media"]],
                         [("high", 5), ("middle", 1), ("low", .5), ("unknown", None)])
        self.assertEqual(data["media"][0]["hook"], "Hello world")
        self.assertEqual(data["media"][0]["label"], "study")
        self.assertEqual(data["media"][1]["hook"], "Hello world")
        self.assertIsNone(data["media"][2]["hook"])
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0][-1], "https://www.youtube.com/@public/shorts")
        self.assertEqual(calls[0][calls[0].index("--playlist-end") + 1], "15")
        for command in calls[1:]:
            self.assertIn("--no-playlist", command)
            self.assertIn("--write-auto-subs", command)
            self.assertEqual(command[command.index("--sub-langs") + 1], "en.*")
            self.assertEqual(command[command.index("--sub-format") + 1], "json3")
            self.assertFalse(Path(command[command.index("-o") + 1]).parent.exists())
        self.assertEqual(len(store.read_jsonl(Path(data["path"]))), 1)

    def test_missing_and_failed_captions_keep_counts_with_warnings(self):
        data = research.shorts("example", hooks=1, runner=self.fake_runner([], missing=True))
        self.assertIsNone(data["media"][0]["hook"])
        self.assertEqual(len(data["warnings"]), 1)
        fake = self.fake_runner([])
        def fail_captions(argv, **kwargs):
            return fake(argv, **kwargs) if "--flat-playlist" in argv else SimpleNamespace(returncode=1)
        data = research.shorts("example", hooks=2, runner=fail_captions)
        self.assertEqual(len(data["warnings"]), 2)
        self.assertEqual(len(store.read_jsonl(Path(data["path"]))), 2)

    def test_zero_median_and_missing_counts_are_not_estimated(self):
        for values, expected in (([0, 0, 200], 0), ([None, None], None)):
            with self.subTest(values=values):
                runner = mock.Mock(return_value=SimpleNamespace(returncode=0, stdout=json.dumps({
                    "entries": [{"id": str(i), "view_count": value} for i, value in enumerate(values)]})))
                data = research.shorts("example", hooks=2, runner=runner)
                self.assertEqual(data["median"], expected)
                self.assertTrue(all(m["multiple"] is None for m in data["media"]))
                self.assertEqual(runner.call_count, 1)

    def test_shorts_invalid_inputs_and_program_errors(self):
        for channel, limit, hooks in (("../x", 15, 0), ("@x", 0, 0), ("@x", 15, -1)):
            with self.subTest(channel=channel, limit=limit, hooks=hooks), self.assertRaises(store.HitError):
                research.shorts(channel, limit, hooks, runner=mock.Mock())
        for failure, code in ((FileNotFoundError(), "tool_not_found"),
                              (subprocess.TimeoutExpired("yt-dlp", 180), "tool_error")):
            with self.subTest(code=code), self.assertRaises(store.HitError) as caught:
                research.shorts("x", runner=mock.Mock(side_effect=failure))
            self.assertEqual(caught.exception.code, code)
        for stdout, code in (("not JSON", "invalid_json"), ("[]", "invalid_payload"), ("{}", "invalid_payload")):
            with self.subTest(stdout=stdout), self.assertRaises(store.HitError) as caught:
                research.shorts("x", runner=mock.Mock(return_value=SimpleNamespace(returncode=0, stdout=stdout)))
            self.assertEqual(caught.exception.code, code)

    def test_capture_deduplicates_by_url_or_name_and_hook_in_and_across_batches(self):
        rows = [self.row(), self.row(name="other", hook="different"),
                self.row(url="different"), self.row(url=None, hook="new")]
        data = research.add(rows)
        self.assertEqual((data["added"], data["skipped"]), (2, 2))
        again = research.add([self.row(name="SMALL", url=None)])
        self.assertEqual((again["added"], again["skipped"]), (0, 1))
        saved = store.read_jsonl(Path(data["path"]))
        self.assertEqual(len(saved), 2)
        self.assertEqual(saved[0]["multiple"], 5)
        self.assertIn("captured_at", saved[0])

    def test_invalid_batch_writes_nothing(self):
        with self.assertRaises(store.HitError):
            research.add([self.row(), self.row(views=-1)])
        self.assertFalse((store.home() / "research/swipe/captured.jsonl").exists())
        for field, value in (("views", "many"), ("followers", True), ("views", 1.1),
                             ("seconds", float("nan")), ("median", float("inf")),
                             ("hook", " "), ("name", "../escape"), ("platform", "other"), ("url", {})):
            with self.subTest(field=field, value=value), self.assertRaises(store.HitError):
                research.add([self.row(**{field: value})])

    def test_tsv_and_json_cli_with_optional_and_missing_numbers(self):
        path = Path(self.tmp.name) / "rows.tsv"
        path.write_text('name\tfollowers\tmedian\tviews\thook\tseconds\tcta\tplatform\tnote\n'
                        '@small\t200\t100\t500\t"hello\tworld"\t12.5\tsave\ttiktok\tnote\n'
                        '@unknown\t\t\t\tunknown hook\t\t\t\t\n')
        code, output = self.run_cli("swipe", "add", "--file", str(path))
        body = json.loads(output)
        self.assertEqual((code, body["command"], body["data"]["added"]), (0, "swipe add", 2))
        rows = body["data"]["rows"]
        self.assertEqual(rows[0]["hook"], "hello\tworld")
        self.assertEqual(rows[0]["seconds"], 12.5)
        self.assertEqual(rows[0]["platform"], "tiktok")
        self.assertIsNone(rows[1]["views"])
        self.assertIsNone(rows[1]["multiple"])
        path = Path(self.tmp.name) / "rows.json"
        path.write_text(json.dumps([self.row()]))
        code, output = self.run_cli("swipe", "add", "--file", str(path))
        self.assertEqual((code, json.loads(output)["data"]["added"]), (0, 1))

    def test_cli_manual_add_and_errors(self):
        code, output = self.run_cli("swipe", "add", "--name", "@small", "--followers", "200",
                                    "--median", "100", "--views", "500", "--hook", "Say this", "--human")
        self.assertEqual(code, 0)
        self.assertIn("Recorded 1", output)
        for args, error in ((("swipe", "add"), "invalid_payload"),
                             (("swipe", "add", "--file", "missing.tsv"), "file_not_found"),
                             (("swipe", "add", "--file", "missing.tsv", "--hook", "x"), "invalid_payload")):
            code, output = self.run_cli(*args)
            self.assertEqual((code, json.loads(output)["error"]["code"]), (1, error))
        path = Path(self.tmp.name) / "bad.json"
        for contents, error in (("{", "invalid_json"), ('{"rows": []}', "invalid_payload"), ('[1]', "invalid_payload")):
            path.write_text(contents)
            code, output = self.run_cli("swipe", "add", "--file", str(path))
            self.assertEqual((code, json.loads(output)["error"]["code"]), (1, error))

    def test_rank_all_sources_latest_only_labels_and_markdown(self):
        research.add([self.row(views=600), self.row(name="other", hook="signal", url="signal", views=300),
                      self.row(name="normal", hook="normal", url="normal", views=150)])
        self.saved("swipe/shorts/channel.jsonl", [{"channel": "channel", "median": 100, "media": [
            {"url": "short", "views": 99999, "multiple": 999}]},
            {"channel": "channel", "median": 100, "followers": 1000, "media": [
                {"url": "short", "views": 400, "multiple": 4, "basis": "views", "hook": "spoken"}]}])
        self.saved("scout/accounts/scouted.jsonl", [{"target": "scouted", "media": [
            {"permalink": "stale-scout", "multiple": 100}]},
            {"target": "scouted", "followers": 200, "media": [
                {"permalink": "scout", "views": 500, "likes": 10, "multiple": 5, "basis": "views", "caption": "caption"},
                {"permalink": "base", "views": 100, "multiple": 1, "basis": "views"},
                {"permalink": "base2", "views": 100, "multiple": 1, "basis": "views"}]}])
        data = research.rank(write=True)
        self.assertEqual([r["multiple"] for r in data["rows"]], [6, 5, 4, 3, 1.5])
        self.assertEqual([r["label"] for r in data["rows"]], ["study", "study", "signal", "signal", "normal"])
        markdown = Path(data["path"]).read_text()
        for name in ("@small", "@scouted", "@channel", "@other", "@normal"):
            self.assertIn(name, markdown)
        self.assertIn("caption", markdown)
        self.assertIn("spoken", markdown)
        self.assertNotIn("stale", markdown)
        self.assertEqual(len(research.rank(top=2)["rows"]), 2)

    def test_rank_likes_basis_is_explicit_and_not_views(self):
        self.saved("scout/accounts/likes.jsonl", [{"target": "likes", "media": [
            {"permalink": "likes", "views": None, "likes": 500, "multiple": 5, "basis": "likes"}]}])
        data = research.rank()
        row = data["rows"][0]
        self.assertEqual(row["basis"], "likes")
        self.assertIsNone(row["views"])
        self.assertIsNone(row["median"])
        self.assertIn("[likes]", research._human(data))

    def test_shorts_history_keeps_older_videos_and_latest_counts_without_losing_hooks(self):
        self.saved("swipe/shorts/channel.jsonl", [
            {"channel": "channel", "median": 100, "media": [
                {"url": "old", "views": 500, "multiple": 5, "hook": "older example"},
                {"url": "updated", "views": 600, "multiple": 6, "hook": "spoken"}]},
            {"channel": "channel", "median": 200, "media": [
                {"url": "updated", "views": 800, "multiple": 4, "hook": None}]}])
        rows = research.rank()["rows"]
        self.assertEqual([(r["url"], r["views"], r["multiple"], r["hook"]) for r in rows],
                         [("old", 500, 5, "older example"), ("updated", 800, 4, "spoken")])

    def test_rank_near_followers_inclusive_and_unknown_excluded(self):
        research.add([self.row(name=str(n), hook=str(n), url=str(n), followers=n)
                      for n in (19, 20, 200, 2000, 2001, None)])
        data = research.rank(near_followers=200)
        self.assertEqual(sorted(r["followers"] for r in data["rows"]), [20, 200, 2000])

    def test_rank_deduplicates_cross_source_url(self):
        research.add([self.row()])
        self.saved("scout/accounts/small.jsonl", [{"target": "small", "media": [
            {"permalink": "https://example.org/reel", "multiple": 5, "basis": "views"}]}])
        self.assertEqual(research.rank()["total"], 1)

    def test_rank_does_not_round_across_label_boundaries(self):
        research.add([self.row(views=4999, median=1000)])
        self.assertEqual(research.rank()["rows"][0]["label"], "signal")
        self.assertEqual(research.rank(min_multiple=5)["rows"], [])

    def test_rank_empty_invalid_flags_and_cli_output(self):
        self.assertEqual(research.rank()["rows"], [])
        for args in (("--top", "0"), ("--min-multiple", "nan"), ("--near-followers", "0")):
            code, output = self.run_cli("swipe", "rank", *args)
            self.assertEqual((code, json.loads(output)["error"]["code"]), (1, "invalid_payload"))
        code, output = self.run_cli("swipe", "rank", "--write", "--human")
        self.assertEqual(code, 0)
        self.assertIn("SWIPE  0", output)
        self.assertTrue((store.home() / "research/swipe.md").exists())

    def test_shorts_cli_envelope_and_schema(self):
        with mock.patch.object(research.subprocess, "run", side_effect=self.fake_runner([])):
            code, output = self.run_cli("swipe", "shorts", "--channel", "example", "--hooks", "1")
        self.assertEqual((code, json.loads(output)["command"]), (0, "swipe shorts"))
        code, output = self.run_cli("schema")
        self.assertTrue(set(research.COMMANDS) <= set(json.loads(output)["data"]["commands"]))
        self.assertIsNone(research.run(SimpleNamespace(command="posts")))


if __name__ == "__main__":
    unittest.main()
