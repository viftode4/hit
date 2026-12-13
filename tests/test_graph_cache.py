import io
import json
import os
import tempfile
import unittest
import urllib.error
from urllib.parse import parse_qs, urlparse
from unittest import mock

from hit import api, store


class Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class SharedGraphReadsTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.dict(os.environ, {"HIT_GRAPH_STATE": folder, "IG_ACCESS_TOKEN": "tok"}))
        os.environ.pop("HIT_IGNORE_COOLDOWN", None)
        os.environ.pop("HIT_GRAPH_CACHE_SECONDS", None)
        self.calls = []

    def urlopen(self, answers):
        def fake(request, timeout=30):
            self.calls.append(request.full_url)
            answer = answers.pop(0)
            if isinstance(answer, int):
                body = json.dumps({"error": {"message": "Application request limit reached", "code": answer}}).encode()
                raise urllib.error.HTTPError(request.full_url, 400, "bad", {}, io.BytesIO(body))
            return Reply(json.dumps(answer).encode())
        return mock.patch("urllib.request.urlopen", fake)

    def test_identical_reads_share_one_call_within_the_cache_window(self):
        with self.urlopen([{"followers_count": 14}, {"followers_count": 15}]):
            self.assertEqual(api.get("178", {"fields": "followers_count"}), {"followers_count": 14})
            self.assertEqual(api.get("178", {"fields": "followers_count"}), {"followers_count": 14})
            self.assertEqual(len(self.calls), 1)
            with mock.patch.dict(os.environ, {"HIT_GRAPH_CACHE_SECONDS": "0"}):
                self.assertEqual(api.get("178", {"fields": "followers_count"}), {"followers_count": 15})

    def test_post_detail_follows_reply_cursors_on_fresh_and_cached_reads(self):
        comment_page = {"data": [
            {"id": "c1", "text": "KEEP", "replies": {
                "data": [{"id": "r1", "text": "Keep it until the train."}],
                "paging": {"cursors": {"after": "one"}, "next": "https://example.test/?access_token=tok"},
            }},
            {"id": "c2", "text": "GIVE", "replies": {"data": [{"id": "r4", "text": "Give it back."}]}},
        ]}
        reply_page = {
            "data": [{"id": "r2", "text": "Make that the last train."}],
            "paging": {"cursors": {"after": "two"}, "next": "https://example.test/?access_token=tok"},
        }
        with self.urlopen([{"data": []}, comment_page, reply_page,
                           {"data": [{"id": "r3", "text": "Use the evening train."}]}]):
            detail = api.post_detail("178")
            self.assertEqual(detail, api.post_detail("178"))

        self.assertEqual([[reply["id"] for reply in comment["replies"]]
                          for comment in detail["comments"]], [["r1", "r2", "r3"], ["r4"]])
        self.assertEqual(detail["comments"][0]["replies"][-1]["text"], "Use the evening train.")
        calls = [urlparse(url) for url in self.calls]
        self.assertEqual([url.path.rsplit("/", 2)[-2:] for url in calls],
                         [["178", "children"], ["178", "comments"], ["c1", "replies"], ["c1", "replies"]])
        self.assertEqual([parse_qs(url.query).get("after") for url in calls],
                         [None, None, ["one"], ["two"]])
        self.assertTrue(all(url.netloc == "graph.facebook.com" for url in calls))

    def test_a_rate_limit_pauses_every_read_on_that_token_and_doubles_on_repeat(self):
        with self.urlopen([4]):
            with self.assertRaises(store.HitError) as first:
                api.get("178/media")
            self.assertEqual(first.exception.code, "api_error")
            with self.assertRaises(store.HitError) as paused:
                api.get("179")  # a different read never reaches Meta
            self.assertEqual(paused.exception.code, "rate_limited")
            self.assertEqual(len(self.calls), 1)
        state = json.loads(api._cooldown_path("tok", 4).read_text())
        self.assertEqual(state["wait"], 900)
        with mock.patch.dict(os.environ, {"HIT_IGNORE_COOLDOWN": "1"}), self.urlopen([4]):
            with self.assertRaises(store.HitError):
                api.get("180")
        self.assertEqual(json.loads(api._cooldown_path("tok", 4).read_text())["wait"], 1800)
        with mock.patch.dict(os.environ, {"IG_ACCESS_TOKEN": "other"}):
            with self.assertRaises(store.HitError) as app_wide:
                api.get("181")  # code 4 is the app's limit: other tokens pause too
            self.assertEqual(app_wide.exception.code, "rate_limited")

    def test_instagram_business_throttling_pauses_that_token(self):
        with self.urlopen([80002]):
            with self.assertRaises(store.HitError):
                api.get("178")
        with self.assertRaises(store.HitError) as paused:
            api.get("179")
        self.assertEqual(paused.exception.code, "rate_limited")
        self.assertEqual(len(self.calls), 1)

    def test_a_user_level_limit_pauses_only_that_token(self):
        with self.urlopen([17]):
            with self.assertRaises(store.HitError):
                api.get("178")
        with self.assertRaises(store.HitError):
            api.get("179")
        with mock.patch.dict(os.environ, {"IG_ACCESS_TOKEN": "other"}), self.urlopen([{"ok": 1}]):
            self.assertEqual(api.get("181"), {"ok": 1})

    def test_publish_status_and_insights_are_always_read_fresh(self):
        answers = [{"status_code": "IN_PROGRESS"}, {"status_code": "FINISHED"},
                   {"data": [{"name": "reach", "values": [{"value": 5}]}]}, {"data": [{"name": "reach", "values": [{"value": 6}]}]}]
        with self.urlopen(answers):
            self.assertEqual(api.get("c1", {"fields": "status_code,status"})["status_code"], "IN_PROGRESS")
            self.assertEqual(api.get("c1", {"fields": "status_code,status"})["status_code"], "FINISHED")
            api.get("m1/insights", {"metric": "reach"})
            self.assertEqual(api.get("m1/insights", {"metric": "reach"})["data"][0]["values"][0]["value"], 6)
        self.assertEqual(len(self.calls), 4)

    def test_insights_fallback_does_not_fan_out_on_a_rate_limit(self):
        with self.urlopen([4]):
            with self.assertRaises(store.HitError) as raised:
                api.media_insights("m1", "reel")
        self.assertTrue(api.rate_limited(raised.exception))
        self.assertEqual(len(self.calls), 1)

    def test_reads_inside_a_publish_ignore_the_pause(self):
        api._trip("tok", 4)
        with self.urlopen([{"status_code": "FINISHED"}]), api.publishing():
            self.assertEqual(api.get("c1", {"fields": "status_code,status"})["status_code"], "FINISHED")
        with self.assertRaises(store.HitError):
            api.get("c1", {"fields": "status_code,status"})

    def test_messages_are_never_written_and_paging_links_are_stripped(self):
        page = {"data": [{"id": "1"}], "paging": {"cursors": {"after": "a"}, "next": "https://x/?access_token=tok"}}
        with self.urlopen([{"data": [{"id": "c"}]}, {"data": [{"id": "c"}]}, page]):
            api.get("178/conversations", {"fields": "messages{message}"})
            api.get("178/conversations", {"fields": "messages{message}"})
            self.assertEqual(len(self.calls), 2)
            api.get("178/media", {"fields": "id"})
        stored = "".join(p.read_text() for p in api._shared_dir().glob("get-*.json"))
        self.assertNotIn("access_token", stored)
        self.assertIn("cached-link", stored)
        self.assertNotIn('"c"', stored)

    def test_ordinary_errors_do_not_pause_reads(self):
        with self.urlopen([100, {"ok": 1}]):
            with self.assertRaises(store.HitError):
                api.get("bad")
            self.assertEqual(api.get("good"), {"ok": 1})


class OverrideTest(unittest.TestCase):
    def test_only_one_overrides_the_pause(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"HIT_GRAPH_STATE": folder, "HIT_IGNORE_COOLDOWN": "0"}):
            api._trip("tok", 4)
            with self.assertRaises(store.HitError):
                api._guard("tok", "x")
            with mock.patch.dict(os.environ, {"HIT_IGNORE_COOLDOWN": "1"}):
                api._guard("tok", "x")


class ColdMissTest(unittest.TestCase):
    def test_concurrent_cold_reads_make_one_call(self):
        with tempfile.TemporaryDirectory() as folder:
            script = f"""
import io, json, os, sys, time
from unittest import mock
os.environ.update(HIT_GRAPH_STATE={folder!r}, IG_ACCESS_TOKEN="tok")
from hit import api
class R(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False
def fake(req, timeout=30):
    open(os.path.join({folder!r}, "calls"), "a").write("x")
    time.sleep(0.5)
    return R(b'{{"n": 1}}')
with mock.patch("urllib.request.urlopen", fake):
    print(api.get("178", {{"fields": "followers_count"}}))
"""
            import subprocess, sys
            procs = [subprocess.Popen([sys.executable, "-c", script]) for _ in range(3)]
            for p in procs:
                self.assertEqual(p.wait(timeout=20), 0)
            self.assertEqual(open(os.path.join(folder, "calls")).read(), "x")
