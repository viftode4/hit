import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hit import ext_hands, media_provenance, pipeline, store


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class MediaProvenanceTests(unittest.TestCase):
    def test_embedded_provenance_requires_explicit_true_and_picture(self):
        probe = {"streams": [{"codec_type": "video"}],
                 "format": {"tags": {"comment": '{"ai_generated":true,"model":"LTX"}'}}}
        self.assertTrue(media_provenance.from_probe(probe))
        probe["streams"][0]["codec_type"] = "audio"
        self.assertFalse(media_provenance.from_probe(probe))
        probe["streams"][0]["codec_type"] = "video"
        for comment in ('["AI"]', '{"ai_generated":"true"}', '{"ai_generated":false}', "ordinary comment"):
            probe["format"]["tags"]["comment"] = comment
            self.assertFalse(media_provenance.from_probe(probe))

    def test_saved_picture_edits_retain_only_matching_provenance_across_cache(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            generated = root / "generated.mp4"
            generated.write_bytes(b"generated input")
            real = root / "camera.mp4"
            real.write_bytes(b"camera input")
            marker = media_provenance.write(generated, _digest(generated))
            plan = root / "pipeline-recipe.json"
            timeline = {
                "shots": [
                    {"source": real.name, "start": 0, "end": 2},
                    {"source": generated.name, "start": 0, "end": 2},
                ],
            }
            plan.write_text(json.dumps({"version": 1, "steps": [
                {"id": "inspect", "command": "clip scan", "input": generated.name},
                {"id": "plain", "command": "clip cut", "input": real.name, "options": {
                    "start": {"step": "inspect", "field": "candidates.0.start"},
                    "end": {"step": "inspect", "field": "candidates.0.end"},
                }},
                {"id": "merge", "command": "compose", "input": timeline},
                {"id": "publishable", "command": "render", "input": {"step": "merge", "field": "preview"}},
            ]}))

            def invoke(step, source, options, output):
                if step.command == "render":
                    output.write_bytes(b"edited picture")
                    return {"file": str(output)}
                output.mkdir()
                if step.command == "clip scan":
                    return {"candidates": [{"start": 0, "end": 1}]}
                picture = output / "preview.mp4"
                picture.write_bytes(b"picture")
                return {"preview": str(picture)}

            probe = {"streams": [{"codec_type": "video"}], "format": {"duration": "5"}}
            with (patch.object(pipeline, "_invoke", side_effect=invoke),
                  patch.object(pipeline, "_tools", return_value={"hit": "fixture"}),
                  patch.object(media_provenance.media, "_probe", return_value=probe)):
                first = pipeline.run(plan, root / "work", False)["steps"]
                cached = pipeline.run(plan, root / "work", False)["steps"]
                self.assertEqual([entry["status"] for entry in cached], ["cached"] * 4)
                self.assertEqual(cached[-1]["result"], first[-1]["result"])
                self.assertTrue(cached[2]["result"]["ai_generated"])
                self.assertNotIn("ai_generated", cached[0]["result"])
                self.assertNotIn("ai_generated", cached[1]["result"])

                result = cached[-1]["result"]
                final = Path(result["file"])
                self.assertEqual(Path(result["ai_provenance"]), media_provenance.sidecar(final))
                with (patch.object(store, "home", return_value=root / "queue"),
                      patch.object(ext_hands, "_media", return_value={"ok": True, "checks": [], "warnings": []})):
                    self.assertTrue(ext_hands.add("demo", final, caption="Example")["is_ai_generated"])
                    ext_hands.change("demo", "q1", "approve", said="Isolated dry-run fixture")
                    dry_run = ext_hands.publish("demo", "q1", dry_run=True)
                    self.assertEqual(dry_run["requests"][2]["params"]["is_ai_generated"], "true")
                    self.assertFalse(ext_hands.add("demo", cached[1]["result"]["preview"],
                                                   caption="Example")["is_ai_generated"])
                    final.write_bytes(b"artwork swapped")
                    self.assertFalse(ext_hands.add("demo", final, caption="Example")["is_ai_generated"])

                repaired = pipeline.run(plan, root / "work", False)["steps"][-1]
                self.assertEqual(repaired["status"], "rendered")
                self.assertTrue(media_provenance.has_sidecar(final, _digest(final)))
                marker.unlink()
                changed = pipeline.run(plan, root / "work", False)["steps"]
                self.assertEqual([entry["status"] for entry in changed], ["cached", "cached", "rendered", "rendered"])
                self.assertNotIn("ai_generated", changed[-1]["result"])
