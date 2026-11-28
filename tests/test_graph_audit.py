import io
import json
import os
import time
import tempfile
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from unittest import mock

from hit import api, store


class GraphAuditTest(unittest.TestCase):
    def test_logs_network_attempts_and_only_allowlisted_usage(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {
            "HIT_GRAPH_STATE": folder,
            "IG_ACCESS_TOKEN": "example-credential",
            "HIT_ACTOR": "audit-reader",
            "HIT_GRAPH_CACHE_SECONDS": "120",
            "HIT_IGNORE_COOLDOWN": "0",
        }):
            headers = Message()
            headers["x-app-usage"] = '{"call_count": 78, "total_cputime": 21, "ignored":"example-credential"}'
            headers["x-business-use-case-usage"] = json.dumps({
                "private-business-id": [
                    {"call_count": 12, "total_time": 38},
                    {"call_count": 28, "total_time": 15},
                ],
            })
            response = io.BytesIO(b'{"followers_count": 15}')
            response.headers = headers
            response.status = 200
            with mock.patch("urllib.request.urlopen", return_value=response) as opener:
                api.get("private-media-id")
                api.get("private-media-id")
            self.assertEqual(opener.call_count, 1)

            error = urllib.error.HTTPError(
                "https://graph.facebook.com/private-media-id", 400, "limited", headers,
                io.BytesIO(b'{"error":{"code":4}}'),
            )
            with mock.patch("urllib.request.urlopen", side_effect=error) as opener:
                with self.assertRaises(store.HitError):
                    api.post("private-media-id", {"caption": "private content"})
                with self.assertRaises(store.HitError) as paused:
                    api.get("already-paused")
            self.assertEqual(paused.exception.code, "rate_limited")
            self.assertEqual(opener.call_count, 1)

            raw = next(Path(folder).glob("http-audit-*.jsonl")).read_text()
            events = [json.loads(line) for line in raw.splitlines()]
            self.assertEqual(
                [(event["actor"], event["method"], event["status"]) for event in events],
                [("audit-reader", "GET", 200), ("audit-reader", "POST", 400)],
            )
            for event in events:
                self.assertEqual(event["host"], "graph")
                self.assertEqual(event["app_usage"], {"call_count": 78, "total_cputime": 21})
                self.assertEqual(event["business_usage_max"], {"call_count": 28, "total_time": 38})
            for private_value in ("private-business-id", "private-media-id", "example-credential", "private content"):
                self.assertNotIn(private_value, raw)


class UsageGuardTest(unittest.TestCase):
    def test_high_app_usage_pauses_reads_before_code_4(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {
            "HIT_GRAPH_STATE": folder, "IG_ACCESS_TOKEN": "t", "HIT_GRAPH_CACHE_SECONDS": "0",
            "HIT_IGNORE_COOLDOWN": "0",
        }):
            def answer(usage):
                headers = Message()
                headers["x-app-usage"] = json.dumps(usage)
                response = io.BytesIO(b'{"ok": true}')
                response.headers, response.status = headers, 200
                return response
            with mock.patch("urllib.request.urlopen", side_effect=lambda *a, **k: answer({"call_count": 15, "total_cputime": 3, "total_time": 60})) as opener:
                api.get("a")
                api.get("b")  # 60 < 85: reads go on
            self.assertEqual(opener.call_count, 2)
            with mock.patch("urllib.request.urlopen", side_effect=lambda *a, **k: answer({"call_count": 15, "total_cputime": 3, "total_time": 94})) as opener:
                api.get("c")
                with self.assertRaises(store.HitError) as paused:
                    api.get("d")
            self.assertEqual(opener.call_count, 1)
            self.assertEqual(paused.exception.code, "rate_limited")
            self.assertTrue(api.rate_limited(paused.exception))
            self.assertIn("total_time", str(paused.exception))
            state = json.loads((Path(folder) / "usage-app.json").read_text())
            state["at"] -= 301  # the 5-minute hold has passed: the next read refreshes the reading
            (Path(folder) / "usage-app.json").write_text(json.dumps(state))
            with mock.patch("urllib.request.urlopen", side_effect=lambda *a, **k: answer({"call_count": 5, "total_cputime": 1, "total_time": 40})) as opener:
                api.get("e")
                api.get("f")
            self.assertEqual(opener.call_count, 2)
            with api.publishing(), mock.patch("urllib.request.urlopen", side_effect=lambda *a, **k: answer({"total_time": 99})):
                api.get("g")
                api.get("h")  # publishing is never held by the read pause


class BusinessUsageGuardTest(unittest.TestCase):
    def test_business_usage_and_regain_time_hold_reads(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {
            "HIT_GRAPH_STATE": folder, "IG_ACCESS_TOKEN": "t", "HIT_GRAPH_CACHE_SECONDS": "0",
            "HIT_IGNORE_COOLDOWN": "0",
        }):
            def answer(*a, **k):
                headers = Message()
                headers["x-business-use-case-usage"] = json.dumps({"b": [
                    {"type": "instagram", "call_count": 20, "total_cputime": 5, "total_time": 30,
                     "estimated_time_to_regain_access": 3}]})
                response = io.BytesIO(b'{"ok": true}')
                response.headers, response.status = headers, 200
                return response
            with mock.patch("urllib.request.urlopen", side_effect=answer) as opener:
                api.get("a")
                with self.assertRaises(store.HitError) as paused:
                    api.get("b")  # usage is low, but Meta says access returns in 3 min
            self.assertEqual(opener.call_count, 1)
            self.assertEqual(paused.exception.code, "rate_limited")
            state = json.loads((Path(folder) / "usage-business.json").read_text())
            self.assertEqual((state["max"], state["regain_minutes"]), (30, 3))


class AccountTokenTest(unittest.TestCase):
    def test_handle_with_own_token_file_is_found(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"HOME": home, "IG_ACCESS_TOKEN": "default"}), \
                mock.patch.object(Path, "home", return_value=Path(home)):
            (Path(home) / ".config" / "hit").mkdir(parents=True)
            (Path(home) / ".config" / "hit" / "IG_TOKEN_BRAND_ACCOUNT").write_text("swarm-token\n")
            def pages(path, params, opener=None):
                return [{"id": "1", "username": "owner.account"}] if api.token() == "default" else [{"id": "2"}]
            def get(path, params=None, opener=None):
                self.assertEqual(api.token(), "swarm-token")
                return {"username": "brand.account"} if path == "2" else {}
            try:
                with mock.patch.object(api, "pages", side_effect=pages), mock.patch.object(api, "get", side_effect=get):
                    self.assertEqual(api.find_account("brand.account"), "2")
                    self.assertEqual(api.token(), "swarm-token")
            finally:
                api._ACCOUNT_TOKEN = None
            with mock.patch.object(api, "pages", side_effect=pages), mock.patch.object(api, "get", side_effect=get):
                with self.assertRaises(store.HitError):
                    api.find_account("someone-else")
            self.assertIsNone(api._ACCOUNT_TOKEN)


class PreferAccountTokenTest(unittest.TestCase):
    def test_handle_token_file_is_used_without_api_calls(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        from hit import api
        with tempfile.TemporaryDirectory() as d, mock.patch.object(Path, "home", lambda: Path(d)), \
                mock.patch.object(api, "_ACCOUNT_TOKEN", None):
            (Path(d) / ".config/hit").mkdir(parents=True)
            (Path(d) / ".config/hit/IG_TOKEN_BRAND_ACCOUNT").write_text("tok-swarm\n")
            api.prefer_account_token("missing.handle")
            self.assertIsNone(api._ACCOUNT_TOKEN)
            api.prefer_account_token("brand.account")
            self.assertEqual(api.token(), "tok-swarm")


class RefusedInsightsMemoTest(unittest.TestCase):
    def test_old_post_refusals_are_remembered_and_new_posts_are_not(self):
        import tempfile
        from unittest import mock
        from hit import api, store
        calls = []

        def refuse(path, params, opener=None):
            calls.append(params["metric"])
            raise store.HitError("api_error", "unsupported")

        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"HIT_GRAPH_STATE": d}), \
                mock.patch.object(api, "get", refuse):
            n = len(api.METRICS["post"])
            self.assertEqual(api.media_insights("m1", "post", posted_at="2020-01-01T00:00:00+0000"), ({}, api.METRICS["post"]))
            self.assertEqual(len(calls), 1 + n)
            self.assertEqual(api.media_insights("m1", "post", posted_at="2020-01-01T00:00:00+0000"), ({}, api.METRICS["post"]))
            self.assertEqual(len(calls), 1 + n)  # no new calls
            fresh = time.strftime("%Y-%m-%dT%H:%M:%S+0000", time.gmtime())
            api.media_insights("m2", "post", posted_at=fresh)
            api.media_insights("m2", "post", posted_at=fresh)
            self.assertEqual(len(calls), 3 * (1 + n))  # new posts are always asked
