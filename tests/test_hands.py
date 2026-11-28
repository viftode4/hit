import io
import json
import os
import urllib.error
import urllib.parse
import unittest
from pathlib import Path
from unittest import mock

from hit import api, cli, ext_hands as hands, store
from test_hit import FakeResponse, Workspace


class FakeAPI:
    """Exercise the real request builders against an in-memory Meta endpoint."""
    access = "fake-hands-token-123"

    def __init__(self):
        self.calls = []
        self.statuses = ["IN_PROGRESS", "FINISHED"]
        self.usage = 1
        self.limit = 50
        self.fail = None
        self.failure_payload = {"message": "API refused request", "code": 100}
        self.upload_success = True
        self.create_params = None

    def opener(self, request, timeout):
        url = urllib.parse.urlsplit(request.full_url)
        body = request.data or b""
        assert self.access not in request.full_url
        assert self.access.encode() not in body
        assert request.get_header("Authorization") == (
            "OAuth " if url.hostname == "rupload.facebook.com" else "Bearer ") + self.access
        assert timeout == 30
        method = request.get_method()
        path = url.path.removeprefix("/v27.0/")
        params = dict(urllib.parse.parse_qsl(url.query)) if method == "GET" else (
            dict(urllib.parse.parse_qsl(body.decode())) if url.hostname == "graph.facebook.com" else {})
        self.calls.append((method, path, params))
        if self.fail == path:
            data = json.dumps({"error": self.failure_payload}).encode()
            raise urllib.error.HTTPError(request.full_url, 400, "bad", {}, io.BytesIO(data))
        if path == "me/assigned_instagram_accounts":
            result = {"data": [{"id": "178", "username": "demo"}]}
        elif path == "178/content_publishing_limit":
            result = {"data": [{"quota_usage": self.usage, "config": {"quota_total": self.limit}}]}
        elif path == "178/media":
            self.create_params = params
            result = {"id": "container1"}
        elif url.hostname == "rupload.facebook.com":
            assert body == b"video bytes"
            assert request.get_header("Offset") == "0"
            assert request.get_header("File_size") == str(len(body))
            result = {"success": self.upload_success}
        elif path == "container1":
            status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
            result = {"status_code": status, "status": "processing"}
        elif path == "178/media_publish":
            result = {"id": "media1"}
        elif path == "media1":
            result = {"permalink": "https://www.instagram.com/reel/example/"}
        else:
            raise AssertionError(f"unexpected fake request: {method} {path}")
        return FakeResponse(json.dumps(result).encode())

    def find_account(self, handle):
        return api.find_account(handle, self.opener)

    def get(self, path, params=None):
        return api.get(path, params, self.opener)

    def post(self, path, params):
        return api.post(path, params, self.opener)

    def upload(self, container, path):
        return api.upload(container, path, self.opener)


class HandsTest(Workspace, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.file = Path(self.tmp.name) / "reel.mp4"
        self.file.write_bytes(b"video bytes")
        self.caption_file = Path(self.tmp.name) / "caption.txt"
        self.caption_file.write_text("hello #reel @friend", encoding="utf-8")
        self.media = mock.patch.object(hands, "_media", return_value={"ok": True, "checks": [], "warnings": []}).start()
        self.addCleanup(mock.patch.stopall)
        mock.patch.dict(os.environ, {"IG_ACCESS_TOKEN": FakeAPI.access}).start()
        # Any accidental real request or process execution fails this test.
        mock.patch("urllib.request.urlopen", side_effect=AssertionError("real network is forbidden")).start()
        mock.patch("subprocess.run", side_effect=AssertionError("real programs are forbidden")).start()
        self.client = FakeAPI()

    def add(self, **kwargs):
        options = {"file": self.file, "caption": "hello #reel @friend"}
        options.update(kwargs)
        return hands.add("demo", **options)

    def approved(self, **kwargs):
        item = self.add(**kwargs)
        return hands.change("demo", item["id"], "approve", said="yes, post q1")

    def publish(self, item_id="q1", **kwargs):
        return hands.publish("demo", item_id, client=self.client, sleep=lambda _: None, **kwargs)

    def error(self, code, function, *args, **kwargs):
        with self.assertRaises(store.HitError) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)
        return caught.exception

    def events(self):
        return store.read_jsonl(hands._path("demo"))

    def test_queue_cli_lifecycle_and_append_only_ids(self):
        code, text = self.run_cli("queue", "add", "--account", "demo", "--file", str(self.file),
                                  "--caption-file", str(self.caption_file), "--trial", "manual", "--ai-label",
                                  "--collab", "a,b,c", "--cover-ms", "100", "--audio-name", "original", "--no-feed")
        body = json.loads(text)
        self.assertEqual((code, body["command"], body["ok"]), (0, "queue add", True))
        item = body["data"]
        self.assertEqual(item["id"], "q1")
        self.assertEqual(item["trial_params"], {"graduation_strategy": "MANUAL"})
        self.assertEqual(item["caption"], self.caption_file.read_text())
        self.assertEqual(len(item["file_sha256"]), 64)
        self.assertEqual(len(item["caption_sha256"]), 64)
        self.assertFalse(item["share_to_feed"])
        original = hands._path("demo").read_bytes()
        for action in ("show", "approve", "revoke", "remove"):
            said = ["--said", "yes post it"] if action == "approve" else []
            code, text = self.run_cli("queue", action, "--account", "demo", "--id", "q1", *said)
            self.assertEqual(code, 0, text)
            data = json.loads(text)["data"]
            if action == "approve":
                self.assertEqual(data["approved"]["file_sha256"], item["file_sha256"])
                self.assertEqual(data["approved"]["said"], "yes post it")
            if action == "revoke":
                self.assertIsNone(data["approved"])
        self.assertTrue(hands._path("demo").read_bytes().startswith(original))
        code, text = self.run_cli("queue", "list", "--account", "demo")
        self.assertEqual(json.loads(text)["data"]["items"], [])
        second = self.add(trial="auto")
        self.assertEqual(second["id"], "q2")
        self.assertEqual(second["trial_params"], {"graduation_strategy": "SS_PERFORMANCE"})
        code, text = self.run_cli("queue", "list", "--account", "demo", "--human")
        self.assertIn("needs approval", text)
        code, text = self.run_cli("queue", "show", "--account", "demo", "--id", "q1")
        self.assertTrue(json.loads(text)["data"]["removed"])

    def test_caption_and_option_limits(self):
        for code, options in [
            ("caption_too_long", {"caption": "x" * 2201}),
            ("too_many_hashtags", {"caption": " ".join(f"#t{i}" for i in range(31))}),
            ("too_many_mentions", {"caption": " ".join(f"@a{i}" for i in range(21))}),
            ("too_many_collaborators", {"collab": "a,b,c,d"}),
            ("invalid_collaborator", {"collab": "a,,c"}),
            ("invalid_cover", {"cover_ms": -1}),
            ("invalid_not_before", {"not_before": "tomorrow"}),
            ("invalid_not_before", {"not_before": "2030-01-01T00:00:00"}),
            ("invalid_trial", {"trial": "surprise"}),
        ]:
            with self.subTest(code=code):
                self.error(code, self.add, **options)
        self.add(caption="x" * 2200)
        self.add(caption=" ".join([f"#t{i}" for i in range(30)] + [f"@a{i}" for i in range(20)]))
        self.error("file_not_found", self.add, file=self.file.with_name("missing.mp4"))
        self.error("invalid_caption_file", self.add, caption_file=self.file.with_name("missing.txt"))
        self.error("invalid_account", hands.add, "../outside", self.file, caption="hi")

    def test_missing_media_module_is_a_warning_on_add_and_blocks_publish(self):
        with mock.patch.dict("sys.modules", {"hit.ext_media": None}):
            self.assertIsNone(HandsTest.real_media(self.file)["ok"])
        self.media.return_value = {"ok": None, "warnings": ["media check is unavailable"], "checks": []}
        item = self.approved()
        self.assertTrue(item["warnings"])
        self.error("media_check_unavailable", self.publish)
        self.assertEqual(self.client.calls, [])

    real_media = staticmethod(hands._media)

    def test_unapproved_revoked_removed_and_unknown_are_refused(self):
        self.add()
        self.error("approval_required", self.publish)
        hands.change("demo", "q1", "approve", said="go")
        hands.change("demo", "q1", "revoke")
        self.error("approval_required", self.publish)
        hands.change("demo", "q1", "remove")
        self.error("queue_removed", self.publish)
        self.error("queue_removed", hands.change, "demo", "q1", "approve", "go")
        self.error("unknown_queue_item", self.publish, "q999")
        self.assertEqual(self.client.calls, [])

    def test_changed_file_after_approval_is_refused_and_logged(self):
        self.approved()
        self.file.write_bytes(b"different bytes")
        self.error("file_changed", self.publish)
        self.assertEqual(self.client.calls, [])
        self.assertEqual(self.events()[-1]["stage"], "validation")
        self.assertEqual(self.events()[-1]["type"], "failed")

    def test_file_changed_before_approval_cannot_be_silently_approved(self):
        self.add()
        self.file.write_bytes(b"different bytes")
        self.error("file_changed", hands.change, "demo", "q1", "approve", "go")

    def test_missing_approved_file_is_refused(self):
        self.approved()
        self.file.unlink()
        self.error("file_not_found", self.publish)
        self.assertEqual(self.client.calls, [])

    def test_changed_caption_file_is_refused(self):
        self.approved(caption=None, caption_file=self.caption_file)
        self.caption_file.write_text("changed", encoding="utf-8")
        self.error("caption_changed", self.publish)
        self.assertEqual(self.client.calls, [])

    def test_changed_stored_caption_is_refused(self):
        item = self.approved()
        item["caption"] = "tampered"
        self.error("caption_changed", hands._unchanged, item, item["approved"])

    def test_not_before_is_refused_but_a_past_time_passes(self):
        self.approved(not_before="2099-01-01T00:00:00+00:00")
        self.error("not_before", self.publish)
        self.assertEqual(self.client.calls, [])
        self.approved(not_before="2000-01-01T00:00:00Z")
        self.assertTrue(self.publish("q2")["published"])

    def test_failed_media_check_is_refused(self):
        self.approved()
        self.media.return_value = {"ok": False, "warnings": [], "checks": [{"ok": False}]}
        self.error("media_check_failed", self.publish)
        self.assertEqual(self.client.calls, [])

    def test_quota_exhausted_and_unknown_are_refused(self):
        self.approved()
        for usage, limit, code in ((50, 50, "publishing_quota_exhausted"),
                                   (None, 50, "publishing_quota_unknown"),
                                   (1, None, "publishing_quota_unknown")):
            with self.subTest(code=code):
                self.client.calls.clear()
                self.client.usage, self.client.limit = usage, limit
                self.error(code, self.publish)
                self.assertEqual([call[0] for call in self.client.calls], ["GET", "GET"])
                self.assertEqual(self.events()[-1]["stage"], "quota")

    def test_dry_run_sends_nothing_and_needs_no_token(self):
        self.approved(trial="manual")
        before = hands._path("demo").read_bytes()
        with mock.patch.object(api, "token", side_effect=AssertionError("dry run read a token")):
            result = self.publish(dry_run=True)
            code, text = self.run_cli("publish", "--account", "demo", "--id", "q1", "--dry-run")
        self.assertEqual(code, 0, text)
        self.assertTrue(json.loads(text)["data"]["dry_run"])
        self.assertEqual(self.client.calls, [])
        self.assertEqual(hands._path("demo").read_bytes(), before)
        self.assertIn("quota", result["warnings"][0])
        self.assertEqual(result["requests"][2]["params"]["trial_params"], '{"graduation_strategy": "MANUAL"}')
        self.assertNotIn(FakeAPI.access, json.dumps(result))
        self.assertNotIn("Authorization", json.dumps(result))

    def test_happy_path_wire_order_options_and_no_token_in_storage(self):
        self.approved(trial="auto", ai_label=True, collab="a,b,c", cover_ms=123,
                      audio_name="my audio", no_feed=True)
        result = self.publish()
        self.assertTrue(result["published"])
        self.assertEqual(result["media_id"], "media1")
        self.assertEqual(result["permalink"], "https://www.instagram.com/reel/example/")
        self.assertEqual([(m, p) for m, p, _ in self.client.calls], [
            ("GET", "me/assigned_instagram_accounts"), ("GET", "178/content_publishing_limit"),
            ("POST", "178/media"), ("POST", "/ig-api-upload/v27.0/container1"),
            ("GET", "container1"), ("GET", "container1"),
            ("POST", "178/media_publish"), ("GET", "media1")])
        self.assertEqual(self.client.create_params, {
            "media_type": "REELS", "upload_type": "resumable", "caption": "hello #reel @friend",
            "share_to_feed": "false", "is_ai_generated": "true", "collaborators": '["a", "b", "c"]',
            "thumb_offset": "123", "audio_name": "my audio",
            "trial_params": '{"graduation_strategy": "SS_PERFORMANCE"}'})
        self.assertNotIn(FakeAPI.access, hands._path("demo").read_text())
        before = len(self.client.calls)
        self.error("already_published", self.publish)
        self.assertEqual(len(self.client.calls), before)
        self.error("already_published", hands.change, "demo", "q1", "approve", "go")

    def test_trial_create_failure_preserves_meta_codes_in_cli_and_queue(self):
        self.approved(trial="manual")
        self.client.fail = "178/media"
        self.client.failure_payload = {
            "message": f"Permission denied for {self.client.access}",
            "code": 10,
            "error_subcode": 1234567,
            "error_data": {"untrusted": self.client.access},
        }
        with mock.patch("urllib.request.urlopen", self.client.opener):
            code, text = self.run_cli("publish", "--account", "demo", "--id", "q1")
        expected = {"meta_code": 10, "meta_subcode": 1234567}
        self.assertNotEqual(code, 0)
        self.assertEqual(json.loads(text)["error"]["details"], expected)
        self.assertNotIn(self.client.access, text)
        item = hands._item(hands._path("demo"), "q1")
        self.assertEqual(item["failure"]["stage"], "create")
        self.assertEqual(item["failure"]["details"], expected)
        self.assertFalse(item["publish_attempted"])
        self.assertIsNone(item["container_id"])
        self.assertEqual(self.client.calls[-1][:2], ("POST", "178/media"))
        self.assertNotIn(self.client.access, hands._path("demo").read_text())

    def test_failed_upload_keeps_container_and_retry_does_not_create_another(self):
        self.approved()
        self.client.fail = "/ig-api-upload/v27.0/container1"
        self.error("api_error", self.publish)
        event = self.events()[-1]
        self.assertEqual((event["stage"], event["container_id"], event["uploaded"]), ("upload", "container1", False))
        self.assertNotIn("178/media_publish", [call[1] for call in self.client.calls])
        self.client.fail = None
        self.assertTrue(self.publish()["published"])
        self.assertEqual(sum(path == "178/media" for _, path, _ in self.client.calls), 1)

    def test_upload_without_success_confirmation_blocks_publish(self):
        self.approved()
        self.client.upload_success = False
        self.error("upload_failed", self.publish)
        self.assertEqual(self.events()[-1]["stage"], "upload")

    def test_container_error_expired_and_timeout_stop_without_publishing(self):
        self.approved()
        for status, code in (("ERROR", "container_error"), ("EXPIRED", "container_expired"),
                             ("IN_PROGRESS", "container_timeout")):
            with self.subTest(status=status):
                self.client.statuses = [status]
                self.error(code, self.publish, timeout=0)
                event = self.events()[-1]
                self.assertEqual((event["stage"], event["uploaded"]), ("poll", True))
        self.assertEqual(sum(path == "178/media" for _, path, _ in self.client.calls), 1)
        self.assertEqual(sum("ig-api-upload" in path for _, path, _ in self.client.calls), 1)
        self.assertFalse(any(path == "178/media_publish" for _, path, _ in self.client.calls))

    def test_failed_publish_is_never_sent_twice(self):
        self.approved()
        self.client.fail = "178/media_publish"
        self.error("api_error", self.publish)
        self.assertEqual(self.events()[-1]["stage"], "publish")
        self.assertTrue(hands._item(hands._path("demo"), "q1")["publish_attempted"])
        self.client.fail = None
        before = len(self.client.calls)
        self.error("publish_uncertain", self.publish)
        self.assertEqual(len(self.client.calls), before)
        self.assertEqual(sum(path == "178/media_publish" for _, path, _ in self.client.calls), 1)

    def test_reservation_survives_interruption_before_publish_response(self):
        self.approved()
        original = self.client.post

        def interrupted(path, params):
            if path.endswith("/media_publish"):
                self.assertTrue(hands._item(hands._path("demo"), "q1")["publish_attempted"])
                raise KeyboardInterrupt
            return original(path, params)

        self.client.post = interrupted
        with self.assertRaises(KeyboardInterrupt):
            self.publish()
        self.client.post = original
        self.error("publish_uncertain", self.publish)

    def test_permalink_failure_retains_known_published_id(self):
        self.approved()
        self.client.fail = "media1"
        self.error("api_error", self.publish)
        item = hands._item(hands._path("demo"), "q1")
        self.assertEqual((item["published"], item["media_id"], item["permalink"]), (True, "media1", None))
        self.assertEqual(item["failure"]["stage"], "permalink")
        self.client.fail = None
        self.error("already_published", self.publish)
        self.assertEqual(sum(path == "178/media_publish" for _, path, _ in self.client.calls), 1)

    def test_old_get_errors_cannot_write_an_echoed_token_to_queue_or_cli(self):
        self.approved()
        message = "server echoed " + FakeAPI.access
        self.client.get = mock.Mock(side_effect=store.HitError("api_error", message))
        exc = self.error("api_error", self.publish)
        self.assertNotIn(FakeAPI.access, exc.message)
        self.assertNotIn(FakeAPI.access, hands._path("demo").read_text())
        with mock.patch.object(api, "find_account", side_effect=store.HitError("api_error", message)):
            code, text = self.run_cli("publish", "--account", "demo", "--id", "q1")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(text)["error"]["code"], "api_error")
        self.assertNotIn(FakeAPI.access, text)

    def test_bad_create_response_stops_before_upload(self):
        self.approved()
        self.client.post = mock.Mock(return_value={})
        self.error("api_error", self.publish)
        self.assertEqual(self.events()[-1]["stage"], "create")
        self.assertFalse(any("ig-api-upload" in path for _, path, _ in self.client.calls))

    def test_trial_refusal_is_reported_without_dropping_trial(self):
        self.approved(trial="manual")
        self.client.fail = "178/media"
        exc = self.error("api_error", self.publish)
        self.assertIn("API refused request", exc.message)
        self.assertEqual(self.events()[-1]["stage"], "create")
        self.assertIn("trial_params", self.client.calls[-1][2])

    def test_queue_lock_blocks_simultaneous_writers(self):
        path = hands._path("demo")
        with hands._locked(path):
            self.error("queue_busy", self.add)
        self.assertFalse(path.with_suffix(".lock").exists())

    def test_changed_file_during_upload_does_not_publish(self):
        self.approved()
        original = self.client.upload

        def change(container, path):
            result = original(container, path)
            self.file.write_bytes(b"changed during upload")
            return result

        self.client.upload = change
        self.error("file_changed", self.publish)
        self.assertFalse(any(path == "178/media_publish" for _, path, _ in self.client.calls))


class APIWriteTest(unittest.TestCase):
    def setUp(self):
        self.access = "fake-token/with+special=chars"
        self.token = mock.patch.object(api, "token", return_value=self.access).start()
        self.addCleanup(mock.patch.stopall)
        mock.patch("urllib.request.urlopen", side_effect=AssertionError("real network is forbidden")).start()

    def test_post_uses_form_and_header_only(self):
        def opener(request, timeout):
            self.assertEqual(request.full_url, "https://graph.facebook.com/v27.0/178/media")
            self.assertEqual(request.get_header("Authorization"), "Bearer " + self.access)
            self.assertEqual(request.get_header("Content-type"), "application/x-www-form-urlencoded")
            self.assertEqual(urllib.parse.parse_qs(request.data.decode()), {"caption": ["hello + #世界"]})
            self.assertNotIn(self.access.encode(), request.data)
            return FakeResponse(b'{"id":"1"}')

        self.assertEqual(api.post("/178/media", {"caption": "hello + #世界"}, opener), {"id": "1"})

    def test_api_errors_and_network_errors_redact_token(self):
        def http_error(request, timeout):
            body = json.dumps({"error": {"message": "rejected " + self.access, "code": 100}}).encode()
            raise urllib.error.HTTPError(request.full_url, 400, "bad", {}, io.BytesIO(body))

        def network_error(request, timeout):
            raise urllib.error.URLError("failed " + urllib.parse.quote_plus(self.access))

        for opener, code in ((http_error, "api_error"), (network_error, "network_error")):
            with self.subTest(code=code):
                with self.assertRaises(store.HitError) as caught:
                    api.post("178/media", {}, opener)
                self.assertEqual(caught.exception.code, code)
                self.assertNotIn(self.access, str(caught.exception))
                self.assertNotIn(urllib.parse.quote_plus(self.access), str(caught.exception))

    def test_bad_json_and_http_body_are_handled(self):
        for body in (b"not json", b"[]", b'{"error":"bad"}', b'{"error":{"message":"no","code":100}}'):
            with self.subTest(body=body):
                with self.assertRaises(store.HitError) as caught:
                    api.post("178/media", {}, lambda *a, **k: FakeResponse(body))
                self.assertEqual(caught.exception.code, "api_error")

        def bad_http(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 500, "bad", {}, io.BytesIO(b"not json"))

        with self.assertRaises(store.HitError) as caught:
            api.post("178/media", {}, bad_http)
        self.assertIn("HTTP 500", str(caught.exception))
        self.assertIsNone(caught.exception.details)

    def test_structured_error_with_success_status_filters_non_numeric_subcodes(self):
        for subcode, details in ((123, {"meta_code": 10, "meta_subcode": 123}),
                                 (self.access, {"meta_code": 10})):
            with self.subTest(details=details):
                body = json.dumps({"error": {"message": "denied", "code": 10,
                                             "error_subcode": subcode}}).encode()
                with self.assertRaises(store.HitError) as caught:
                    api.post("178/media", {}, lambda *a, **k: FakeResponse(body))
                self.assertEqual(caught.exception.details, details)

    def test_credentials_and_arbitrary_urls_are_rejected(self):
        for path, params in (("https://evil.invalid", {}), ("178/media?access_token=oops", {}),
                             ("178/media", {"access_token": "oops"}),
                             ("178/media", {"caption": self.access})):
            with self.subTest(path=path):
                with self.assertRaises(store.HitError):
                    api.post(path, params)
        with self.assertRaises(store.HitError):
            api.upload("../bad", "/missing")

    def test_upload_errors_are_redacted_and_missing_file_is_clear(self):
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "reel.mp4"
            path.write_bytes(b"local video")

            def error(request, timeout):
                body = json.dumps({"error": {"message": "bad " + self.access}}).encode()
                raise urllib.error.HTTPError(request.full_url, 400, "bad", {}, io.BytesIO(body))

            with self.assertRaises(store.HitError) as caught:
                api.upload("container1", path, error)
            self.assertEqual(caught.exception.code, "api_error")
            self.assertNotIn(self.access, str(caught.exception))
            path.unlink()
            with self.assertRaises(store.HitError) as caught:
                api.upload("container1", path)
            self.assertEqual(caught.exception.code, "file_not_found")


if __name__ == "__main__":
    unittest.main()
