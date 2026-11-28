import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from hit import ext_studio, studio_compose, studio_project


class StudioHTTPTest(unittest.TestCase):
    def test_project_media_ranges_and_cross_origin_write(self):
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            source = directory / "private.mp4"
            source.write_bytes(b"0123456789")
            project = studio_project.Project(directory)
            key = "0123456789abcdef"
            project.assets[key] = {"source": str(source), "media": str(source), "name": source.name,
                                   "kind": "video", "duration": 2}
            with ext_studio.StudioServer(0, project) as server:
                thread = threading.Thread(target=server.serve_forever)
                thread.start()
                try:
                    with self.subTest("local source can seek"):
                        connection = http.client.HTTPConnection(server.host, timeout=3)
                        connection.request("GET", f"/media/{key}", headers={"Range": "bytes=3-5"})
                        response = connection.getresponse()
                        self.assertEqual(response.status, 206)
                        self.assertEqual(response.getheader("Content-Range"), "bytes 3-5/10")
                        self.assertEqual(response.read(), b"345")
                    with self.subTest("browser writes stay on the editor's origin"):
                        connection.request("POST", "/api/export", body="{}",
                                           headers={"X-Hit-Studio": "1", "Origin": "https://example.com"})
                        response = connection.getresponse()
                        self.assertEqual(response.status, 403)
                        self.assertIn("error", json.load(response))
                    with self.subTest("unregistered paths do not expose files"):
                        connection.request("GET", f"/export/{key}/../../private.mp4")
                        response = connection.getresponse()
                        self.assertEqual(response.status, 404)
                        response.read()
                finally:
                    connection.close()
                    server.shutdown()
                    thread.join(timeout=3)

    def test_compose_dry_run_resolves_relative_source_and_crop_motion(self):
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name).resolve()
            source = directory / "source.mov"
            source.touch()
            plan = directory / "edit.json"
            points = [{"at": 0, "x": 0.4, "y": 0.5}, {"at": 1.2, "x": 0.6, "y": 0.5}]
            plan.write_text(json.dumps({"version": 1, "shots": [
                {"source": source.name, "start": 1, "end": 4, "fit": "fill",
                 "reframe": points, "fade_out": 0.18}
            ]}))
            output = directory / "export"
            with patch.object(studio_project, "source_details", return_value=({}, "video", 9)):
                result = studio_compose.compose(plan, output, dry_run=True)
            self.assertEqual(result["duration"], 3)
            self.assertEqual(result["shots"][0]["source"], str(source))
            self.assertEqual(result["shots"][0]["reframe"], points)
            self.assertEqual(result["shots"][0]["fade_out"], 0.18)
            self.assertFalse(output.exists())
