import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hit import ext_generate, ext_sound, pipeline, store, studio_project, studio_stabilize


INVOKE = pipeline._invoke


class PipelineTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.out = self.root / "work"
        self.plan = self.root / "plan.json"
        self.source = self.root / "source with spaces.mov"
        self.source.write_bytes(b"source")
        self.calls = []
        for mock in (patch.object(pipeline, "_tools", return_value={"hit": "fixture"}),
                     patch.object(pipeline, "_invoke", side_effect=self._action)):
            mock.start()
            self.addCleanup(mock.stop)
        self.steps = [
            {"id": "find", "command": "clip scan", "input": self.source.name, "options": {"limit": 1}},
            {"id": "cut", "command": "clip cut", "input": self.source.name, "options": {
                "start": {"step": "find", "field": "candidates.0.start"},
                "end": {"step": "find", "field": "candidates.0.end"},
            }},
            {"id": "check", "command": "check", "input": {"step": "cut", "field": "preview"}},
        ]

    def _action(self, step, source, options, output):
        self.calls.append(step.id)
        if step.command == "clip scan":
            output.mkdir()
            report = output / "scan.json"
            report.write_text("{}")
            return {"source": source, "manifest": str(report), "candidates": [{"start": 0.5, "end": 4.5}]}
        if step.command == "clip candidate":
            output.mkdir()
            report, sheet = output / "candidate.json", output / "contact.jpg"
            report.write_text("{}")
            sheet.write_bytes(b"evidence")
            start, end = options["start"], options["end"]
            abstain = options["query"] == "Find a dinosaur."
            return {"file": str(report), "sheet": str(sheet), "source": source,
                    "input_start": start, "input_end": end,
                    "start": None if abstain else start + 0.25, "end": None if abstain else end - 0.25,
                    "status": "abstained" if abstain else "accepted"}
        if step.command in ("clip cut", "compose"):
            output.mkdir()
            preview = output / "preview.mp4"
            preview.write_bytes(f"preview:{options}".encode())
            if options.get("start") == 50:
                raise store.HitError("test_failure", "cut invalid")
            return {"preview": str(preview)}
        if step.command == "effect stabilize":
            output.write_bytes(f"stabilized:{options}".encode())
            return {"file": str(output)}
        if step.command == "sound beats":
            output.write_text("{}")
            return {"file": source, "cut_plan": {"points": [0.8, 2, 3.4]}}
        return {"ok": True, "file": source}

    def _run(self, steps=None, dry=False):
        self.plan.write_text(json.dumps({"version": 1, "steps": steps or self.steps}))
        return pipeline.run(self.plan, self.out, dry)

    def test_standalone_review_qa_failure_keeps_pipeline_evidence(self):
        step = {"id": "review", "command": "review", "input": self.source.name}
        measurements = {"export": {"ok": False, "checks": {"width": False}},
                        "decode": {"video": True, "audio": True}}

        def review_command(args, **kwargs):
            result_dir = Path(next(arg.removeprefix("--out=") for arg in args if arg.startswith("--out=")))
            result_dir.mkdir()
            report = result_dir / "report.json"
            report.write_text(json.dumps(measurements))
            details = {"ok": False, "report": str(report)}
            failure = {"ok": False, "command": "review",
                       "error": {"code": "review_failed", "message": "Width check failed.", "details": details}}
            return subprocess.CompletedProcess(args, 1, stdout=json.dumps(failure), stderr="")

        with (patch.object(pipeline, "_invoke", INVOKE),
              patch.object(pipeline.subprocess, "run", side_effect=review_command)):
            item = self._run([step])["steps"][0]
            self.assertEqual(item["status"], "rendered")
            self.assertFalse(item["result"]["ok"])
            self.assertTrue(Path(item["result"]["report"]).is_file())
            self.assertEqual(item["result"]["decode"], measurements["decode"])
            self.assertEqual(self._run([step])["steps"][0]["status"], "cached")

    def _candidate_steps(self):
        scan, cut, check = self.steps
        review = {"id": "judge", "command": "clip candidate", "input": {"step": "find", "field": "source"},
                  "options": {**cut["options"], "query": "Find the cake."}}
        cut["input"] = {"step": "judge", "field": "source"}
        cut["options"] = {field: {"step": "judge", "field": field} for field in ("start", "end")}
        independent = {"id": "independent", "command": "check", "input": self.source.name}
        reviewed_source = {"id": "read_source", "command": "check", "input": {"step": "judge", "field": "source"}}
        return [scan, review, cut, check, independent, reviewed_source]

    def test_candidate_abstention_keeps_evidence_and_blocks_only_refined_cuts(self):
        steps = self._candidate_steps()
        with patch.object(pipeline, "_candidate_versions", return_value={"revision": "test"}):
            completed = self._run(steps)
            alias = Path(completed["final_output"])
            accepted = completed["steps"]
            self.assertEqual([item["status"] for item in accepted], ["rendered"] * 6)
            cut = Path(accepted[2]["result"]["preview"])
            self.assertIn(b"'start': 0.75", cut.read_bytes())
            steps[1]["options"]["query"] = "Find a dinosaur."
            blocked = self._run(steps)
            self.assertIsNone(blocked["final_output"])
            self.assertFalse(alias.is_symlink())
            self.assertTrue(cut.is_file())
            abstained = blocked["steps"]
            self.assertEqual([item["status"] for item in abstained],
                             ["cached", "rendered", "skipped", "skipped", "cached", "rendered"])
            self.assertIsNone(abstained[1]["result"]["start"])
            self.assertTrue(Path(abstained[1]["result"]["sheet"]).is_file())
            self.assertNotIn("result", abstained[2])
            self.assertEqual({entry["reason"] for entry in abstained[2]["blocked_by"]}, {"candidate_abstained"})
            self.assertEqual(abstained[3]["blocked_by"],
                             [{"step": "cut", "field": "preview", "reason": "upstream_skipped"}])
            rerun = self._run(steps)["steps"]
            self.assertEqual(rerun[1]["status"], "cached")
            self.assertEqual(rerun[2]["status"], "skipped")
            saved = json.loads((self.out / "pipeline.json").read_text())
            self.assertEqual(saved["steps"], rerun)
            steps[1]["options"]["query"] = "Find the cake."
            self.assertTrue(all(item["status"] == "cached" for item in self._run(steps)["steps"]))

    def test_candidate_dry_run_validates_window_without_model_readiness_check(self):
        steps = self._candidate_steps()
        review = steps[1]
        with patch.object(pipeline, "_candidate_versions", side_effect=AssertionError("dry-run checked model")):
            planned = self._run(steps, dry=True)["steps"]
            self.assertEqual(planned[1]["depends_on"], ("find",))
            self.assertEqual(planned[2]["depends_on"], ("judge",))
            review["options"].update(start=1, end=15)
            with self.assertRaises(store.HitError):
                self._run(steps, dry=True)
            review["options"].update(start=1, end=2, query=" " * 4)
            with self.assertRaises(store.HitError):
                self._run(steps, dry=True)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.out.exists())

    def test_candidate_weight_replacement_invalidates_refined_cut_only(self):
        from hit import clip_candidate_setup

        weight = self.root / "weights.safetensors"
        weight.write_bytes(b"old checkpoint")
        steps = self._candidate_steps()
        state = {"ready": True, "cache": str(self.root), "runtime": None, "requirements": {"fixture": "1"},
                 "model_repo": "test", "model_revision": "revision", "model_path": str(self.root),
                 "model_files": [{"path": weight.name, "bytes": weight.stat().st_size, "sha256": "pinned"}]}
        with patch.object(clip_candidate_setup, "status", return_value=state):
            first = self._run(steps)["steps"]
            self.assertTrue(all(item["status"] == "rendered" for item in first))
            weight.write_bytes(b"new checkpoint")
            second = self._run(steps)["steps"]
            self.assertEqual([item["status"] for item in second],
                             ["cached", "rendered", "rendered", "rendered", "cached", "rendered"])
        receipt = json.loads(Path(second[1]["receipt"]).read_text())
        model = receipt["provenance"]["tools"]["candidate"]
        self.assertEqual(model["model_revision"], "revision")
        self.assertIn(str(weight), model["installed_file_signatures"])

    def test_plan_resolves_paths_and_validates_references_without_output(self):
        dry = self._run(dry=True)
        self.assertEqual(dry["steps"][2]["depends_on"], ("cut",))
        self.assertEqual(dry["steps"][1]["references"][0]["field"], "candidates.0.start")
        self.assertEqual(self.calls, [])
        self.assertFalse(self.out.exists())
        ref = self.steps[1]["options"]["start"]
        for field, note in (("bad.start", "unavailable"), ("preview", "unavailable"),
                            ("candidates.x.start", "unavailable"), ("candidates.1.start", "exceeds")):
            with self.subTest(field=field):
                ref["field"] = field
                with self.assertRaisesRegex(store.HitError, note):
                    self._run(dry=True)

    def test_disallows_arbitrary_command_options_and_parallax_executables(self):
        self.steps[0]["command"] = "sync"
        with self.assertRaisesRegex(store.HitError, "allowed local Hit command"):
            self._run(dry=True)
        self.steps[0]["command"] = "clip scan"
        self.steps[0]["options"]["out"] = "elsewhere"
        with self.assertRaisesRegex(store.HitError, "chooses --out"):
            self._run(dry=True)
        compose = {"id": "edit", "command": "compose", "input": {"shots": [
            {"source": self.source.name, "start": 0, "end": 4, "parallax": {"python": "/bin/sh"}},
        ]}}
        with self.assertRaisesRegex(store.HitError, "installed Hit model"):
            self._run([compose], dry=True)

    def test_stabilize_dry_run_validates_tracking_without_discovering_gyroflow(self):
        stabilize = {"id": "stable", "command": "effect stabilize", "input": self.source.name,
                     "options": {"tracking": "dis"}}
        check = {"id": "check", "command": "check", "input": {"step": "stable", "field": "file"}}
        with patch.object(studio_stabilize, "find_tool", side_effect=AssertionError("dry run discovered Gyroflow")):
            result = self._run([stabilize, check], dry=True)
            self.assertEqual(result["steps"][1]["references"][0]["field"], "file")
            stabilize["options"]["tracking"] = "bad"
            with self.assertRaisesRegex(store.HitError, "invalid choice"):
                self._run([stabilize, check], dry=True)
            stabilize["options"] = {"gyroflow": "/bin/sh"}
            with self.assertRaisesRegex(store.HitError, "Supported options are tracking"):
                self._run([stabilize, check], dry=True)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.out.exists())

    def test_replaced_gyroflow_invalidates_only_its_stage_and_dependents(self):
        stabilize = {"id": "stable", "command": "effect stabilize", "input": self.source.name}
        check = {"id": "check", "command": "check", "input": {"step": "stable", "field": "file"}}
        binary = self.root / "gyroflow"
        binary.write_bytes(b"first installed tool")
        steps = [self.steps[0], stabilize, check]
        with patch.object(studio_stabilize, "find_tool", return_value=binary):
            first = self._run(steps)
            self.assertEqual([entry["status"] for entry in first["steps"]], ["rendered"] * 3)
            self.assertEqual([entry["status"] for entry in self._run(steps)["steps"]], ["cached"] * 3)
            binary.write_bytes(b"new installed tool")
            second = self._run(steps)
        self.assertEqual([entry["status"] for entry in second["steps"]], ["cached", "rendered", "rendered"])
        previous_receipt = json.loads(Path(first["steps"][1]["receipt"]).read_text())
        current_receipt = json.loads(Path(second["steps"][1]["receipt"]).read_text())
        tool = current_receipt["provenance"]["tools"]["gyroflow"]
        self.assertEqual(tool["path"], str(binary))
        self.assertEqual(tool["state"], "version_unverified")
        self.assertNotEqual(previous_receipt["provenance"]["tools"]["gyroflow"]["sha256"], tool["sha256"])

    def test_generation_pins_the_effective_seed_during_planning(self):
        generate = {"id": "motion", "command": "generate clip", "input": self.source.name,
                    "options": {"model": "wan", "prompt": "Pan slowly."}}
        default = self._run([generate], dry=True)
        self.assertEqual(default["steps"][0]["options"]["seed"], 146)
        generate["options"]["seed"] = 17
        explicit = self._run([generate], dry=True)
        self.assertEqual(explicit["steps"][0]["options"]["seed"], 17)
        generate["options"]["seed"] = -1
        with self.assertRaisesRegex(store.HitError, "32-bit integer"):
            self._run([generate], dry=True)

    def test_sound_generation_dry_run_validates_and_records_seeds_without_loading(self):
        from hit import ext_sound, pipeline_sound

        script = self.root / "lines.txt"
        script.write_text("The city wakes up.", encoding="utf-8")
        steps = [
            {"id": "music", "command": "sound music", "options": {"prompt": "Muted piano.", "backend": "ace"}},
            {"id": "beats", "command": "sound beats", "input": {"step": "music", "field": "file"}},
            {"id": "sfx", "command": "sound sfx", "options": {
                "prompt": "A soft bell.", "at": {"step": "beats", "field": "cut_plan.points.0"}, "seed": 17}},
            {"id": "voice", "command": "sound voice", "input": script.name},
            {"id": "captions", "command": "captions", "input": {"step": "voice", "field": "words_file"}},
            {"id": "stems", "command": "sound stems", "input": {"step": "music", "field": "file"}},
            {"id": "foley", "command": "sound foley", "input": self.source.name,
             "options": {"cue": ["2.1:Footstep", "auto:Glass clink"]}},
        ]
        with (patch.object(ext_sound, "_need", side_effect=AssertionError("dry-run loaded models")),
              patch.object(pipeline_sound, "dependencies", side_effect=AssertionError("dry-run fingerprinted models"))):
            planned = self._run(steps, dry=True)["steps"]
            self.assertEqual(planned[0]["options"]["seed"], 146)
            self.assertEqual(planned[2]["options"]["seed"], 17)
            self.assertEqual(planned[2]["references"][0]["kind"], "number")
            self.assertEqual(planned[-1]["options"]["seed"], 146)
            steps[3]["options"] = {"text": "Two scripts were supplied."}
            with self.assertRaisesRegex(store.HitError, "input for a script file or options.text"):
                self._run(steps, dry=True)
            del steps[3]["input"]
            steps[-1]["options"]["cue"] = ["-1:Invalid"]
            with self.assertRaisesRegex(store.HitError, "TIME:PROMPT"):
                self._run(steps, dry=True)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.out.exists())

    def test_cut_handles_and_source_fit_in_saved_recipe(self):
        cut = self.steps[1]
        cut["options"].update({"handles": 0.75, "fit": "source"})
        steps = self._run(dry=True)["steps"]
        self.assertEqual(steps[1]["options"]["fit"], "source")
        self.assertEqual(steps[1]["options"]["handles"], 0.75)
        cut["options"]["handles"] = -0.75
        with self.assertRaisesRegex(store.HitError, "finite and nonnegative"):
            self._run(dry=True)
        cut["options"].update({"handles": 0.75, "start": 6, "end": 4})
        with self.assertRaisesRegex(store.HitError, "0 <= start < end"):
            self._run(dry=True)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.out.exists())

    def test_beat_reference_and_model_cache_invalidation(self):
        from hit import ext_sound

        beats = {"id": "rhythm", "command": "sound beats", "input": self.source.name}
        cut = {"id": "cut", "command": "clip cut", "input": self.source.name, "options": {
            "start": 0, "end": {"step": "rhythm", "field": "cut_plan.points.2"},
        }}
        weight = self.root / ext_sound.FILES["beats"][0][0]
        weight.parent.mkdir(parents=True)
        weight.write_bytes(b"old checkpoint")
        steps = [self.steps[0], beats, cut]
        with patch.object(ext_sound, "_home", return_value=self.root):
            first = self._run(steps)["steps"]
            self.assertEqual([entry["status"] for entry in first], ["rendered"] * 3)
            self.assertIn(b"3.4", Path(first[-1]["result"]["preview"]).read_bytes())
            same = self._run(steps)["steps"]
            self.assertEqual([entry["status"] for entry in same], ["cached"] * 3)
            weight.write_bytes(b"new checkpoint")
            changed = self._run(steps)["steps"]
            self.assertEqual([entry["status"] for entry in changed], ["cached", "rendered", "rendered"])
        receipt = json.loads(Path(changed[1]["receipt"]).read_text())
        saved = receipt["provenance"]["tools"]["sound"]
        self.assertEqual(saved["weights"][0]["expected_sha256"], ext_sound.FILES["beats"][0][2])

    def test_mix_timestamps_accept_numeric_sound_refs(self):
        beat = {"id": "rhythm", "command": "sound beats", "input": self.source.name}
        mix = {"id": "mix", "command": "mix", "input": {"video": self.source.name, "tracks": [
            {"source": self.source.name, "at": {"step": "rhythm", "field": "cut_plan.points.2"}},
        ]}}
        planned = self._run([beat, mix], dry=True)["steps"]
        self.assertEqual(planned[-1]["references"][0]["field"], "cut_plan.points.2")
        mix["input"]["tracks"][0]["at"]["field"] = "made_up.0"
        with self.assertRaisesRegex(store.HitError, "unavailable as a number reference"):
            self._run([beat, mix], dry=True)

    def test_sfx_placement_references_resolve_with_or_without_a_head_trim(self):
        def generate(kind, output, name, *args):
            output.mkdir()
            audio = output / name
            audio.write_bytes(b"fixture effect")
            return {"file": str(audio), "seconds": 3.0, "notes": []}

        tracks = []

        def invoke(step, source, options, output):
            if step.command == "sound sfx":
                return ext_sound.sfx(options["prompt"], 3, options["seed"], 8, output, options.get("at"))
            tracks.extend(json.loads(Path(source).read_text())["tracks"])
            output.write_bytes(b"fixture mix")
            return {"file": str(output)}

        steps = []
        for name, at in (("unplaced", None), ("delayed", 1.5), ("trimmed", 0.25)):
            options = {"prompt": "A bell."}
            if at is not None:
                options["at"] = at
            steps.append({"id": name, "command": "sound sfx", "options": options})
        steps.append({"id": "mix", "command": "mix", "input": {"video": self.source.name, "tracks": [
            {"source": {"step": step["id"], "field": "file"},
             "at": {"step": step["id"], "field": "mix_track.at"},
             "start": {"step": step["id"], "field": "mix_track.start"}} for step in steps
        ]}})
        self.assertEqual(len(self._run(steps, dry=True)["steps"][-1]["references"]), 9)
        with (patch.object(pipeline, "_invoke", side_effect=invoke),
              patch.object(ext_sound, "_generated", side_effect=generate),
              patch.object(ext_sound, "_hit_point", return_value={"attack": 0.75, "strongest": None, "peak_time": 0.8})):
            completed = self._run(steps)["steps"]
        for entry in completed[:-1]:
            effect = entry["result"]
            self.assertEqual((effect["seconds"], effect["hit"]["time"], effect["hit"]["peak_time"]), (3.0, 0.75, 0.8))
        self.assertEqual([(track["at"], track["start"]) for track in tracks],
                         [(0.0, 0.0), (0.75, 0.0), (0.0, 0.5)])

    def test_generation_pipeline_streams_progress_and_keeps_a_failed_step_log(self):
        generation = {"id": "motion", "command": "generate clip", "input": self.source.name,
                      "options": {"model": "wan", "prompt": "Pan slowly.", "timeout": 90.5, "vae-mode": "tiled"}}
        options = self._run([generation], dry=True)["steps"][0]["options"]
        self.assertEqual((options["timeout"], options["vae-mode"]), (90.5, "tiled"))
        state = self.out.resolve() / pipeline.STATE / "steps" / "motion"
        log = state / "artifact.backend-attempt.log"

        def child(command, *, env, stdout, stderr, **kwargs):
            self.assertIn("--timeout=90.5", command)
            self.assertIn("--vae-mode=tiled", command)
            self.assertEqual(stdout, subprocess.PIPE)
            self.assertIsNone(stderr)
            self.assertEqual(Path(env[ext_generate.FAILURE_LOG_DIR]), state)
            log.write_text("VAE decode started\n")
            body = {"ok": False, "error": {"code": "generation_timeout", "message": "Fixture timeout",
                                           "details": {"backend_log": str(log)}}}
            return subprocess.CompletedProcess(command, 1, json.dumps(body), None)

        with (patch.object(pipeline, "_invoke", INVOKE), patch.object(pipeline.subprocess, "run", side_effect=child),
              self.assertRaises(store.HitError) as raised):
            self._run([generation])
        self.assertEqual(raised.exception.details["backend_log"], str(log))
        self.assertEqual(list(state.iterdir()), [log])
        self.assertEqual(log.read_text(), "VAE decode started\n")
        self.assertFalse((self.out / pipeline.MANIFEST).exists())

    def test_dynamic_compose_rejects_invalid_literal_trim_during_dry_run(self):
        compose = {"id": "edit", "command": "compose", "input": {"shots": [
            {"source": self.source.name, "start": {"step": "find", "field": "candidates.0.start"}, "end": "later"},
        ]}}
        with self.assertRaisesRegex(store.HitError, "timestamps must be finite"):
            self._run([self.steps[0], compose], dry=True)
        self.assertFalse(self.out.exists())

    def test_dynamic_compose_validates_known_shot_fields_and_defers_only_the_bounds(self):
        ref = {"step": "find", "field": "candidates.0.start"}
        shot = {"source": self.source.name, "start": ref, "end": 4}
        compose = {"id": "edit", "command": "compose", "input": {"shots": [shot, {
            "source": self.source.name, "start": 0, "end": 4,
        }]}}
        cases = [({"speed_ramp": [{"at": 0, "speed": 99}, {"at": 3, "speed": 1}]}, "Speed must"),
                 ({"transition": {"effect": "unknown"}}, "Unknown transition effect.*whip"),
                 ({"look": "film"}, "Use a look object"),
                 ({"speed_ramp": [{"at": 0, "speed": 1}, {"at": 5, "speed": 1}]}, "Speed point time"),
                 ({"end": 60}, "video trims within the source"),
                 ({"fit": "shrink"}, "Unknown framing.*pad or fill")]
        with patch.object(studio_project, "source_details", return_value=({}, "video", 12)):
            for extra, message in cases:
                with self.subTest(extra=extra), self.assertRaisesRegex(store.HitError, message):
                    compose["input"]["shots"][0] = {**shot, **extra}
                    self._run([self.steps[0], compose], dry=True)
            compose["input"]["shots"][0] = {**shot, "speed_ramp": [{"at": 0, "speed": 1}, {"at": 3, "speed": 1}]}
            self.assertTrue(self._run([self.steps[0], compose], dry=True)["dry_run"])
        self.assertFalse(self.out.exists())

    def test_compose_reuses_a_pipeline_owned_shot_cache_across_edits(self):
        compose = {"id": "edit", "command": "compose", "input": {"shots": [
            {"source": self.source.name, "start": {"step": "find", "field": "candidates.0.start"}, "end": 4},
        ]}}
        cache = str(self.out / pipeline.STATE / "compose-shots")
        with patch.object(studio_project, "source_details", return_value=({}, "video", 8)):
            for title in ("Old title", "New title"):
                compose["input"]["shots"][0]["title"] = title
                item = self._run([self.steps[0], compose])["steps"][1]
                receipt = json.loads(Path(item["receipt"]).read_text())
                self.assertEqual(receipt["provenance"]["definition"]["options"], {})
                self.assertIn(cache.encode(), Path(item["result"]["preview"]).read_bytes())

    def test_resolved_compose_trim_fails_before_an_unrelated_later_step(self):
        pending = {"step": "find", "field": "candidates.0.start"}
        unrelated = {"id": "independent", "command": "check", "input": self.source.name}
        compose = {"id": "edit", "command": "compose", "input": {"shots": [
            {"source": self.source.name, "start": pending, "end": 4,
             "speed_ramp": [{"at": 0, "speed": 1}, {"at": 3, "speed": 1}]},
        ]}}
        with patch.object(studio_project, "source_details", return_value=({}, "video", 8)):
            self.assertTrue(self._run([self.steps[0], unrelated, compose], dry=True)["dry_run"])
            with self.assertRaisesRegex(store.HitError, "Step 'edit'.*end at the source trim duration"):
                self._run([self.steps[0], unrelated, compose])
        self.assertEqual(self.calls, ["find"])

    def test_explicit_final_picture_and_prune_preserve_active_and_literal_dependencies(self):
        first = self._run()
        first_cut = first["final_artifact"]
        self.assertEqual(first["final_step"], "cut")
        self.steps[1]["options"]["end"] = 5
        newest = self._run()
        self.assertNotEqual(newest["final_artifact"], first_cut)
        plan = json.loads(self.plan.read_text())
        plan["steps"][2]["input"] = first_cut
        plan["final"] = "cut"
        self.plan.write_text(json.dumps(plan))
        latest = pipeline.run(self.plan, self.out, False)
        self.assertEqual(latest["final_output"], newest["final_output"])
        preview = pipeline.prune(self.out)
        self.assertFalse(preview["applied"])
        self.assertTrue(all(Path(item["path"]).is_dir() for item in preview["revisions"]))
        self.assertTrue(all(item["step"] != "cut" for item in preview["revisions"]))

        cache = self.out / pipeline.STATE / "compose-shots"
        cache.mkdir()
        (cache / "keep").write_text("intermediate")
        result = pipeline.prune(self.out, apply=True)
        self.assertTrue(result["applied"])
        self.assertEqual(result["revisions"], preview["revisions"])
        self.assertTrue(Path(first_cut).exists())
        self.assertTrue((cache / "keep").exists())
        rerun = pipeline.run(self.plan, self.out, False)
        self.assertEqual([step["status"] for step in rerun["steps"]], ["cached"] * 3)

        plan["final"] = "check"
        self.plan.write_text(json.dumps(plan))
        with self.assertRaisesRegex(store.HitError, "Final must name a picture-producing step"):
            pipeline.run(self.plan, self.out, True)

    def test_prune_removes_superseded_cut_and_keeps_latest_manifest(self):
        first = self._run()
        self.steps[1]["options"]["end"] = 5
        current = self._run()
        manifest = self.out / pipeline.MANIFEST
        untouched = manifest.read_bytes()
        result = pipeline.prune(self.out, apply=True)
        self.assertGreater(result["bytes"], 0)
        self.assertEqual({item["step"] for item in result["revisions"]}, {"cut", "check"})
        self.assertFalse(Path(first["final_artifact"]).exists())
        self.assertTrue(Path(current["final_output"]).exists())
        self.assertEqual(manifest.read_bytes(), untouched)

    def test_edit_invalidates_dependents_and_removal_changes_active_manifest(self):
        first = self._run()
        self.steps[1]["options"]["end"] = 5
        second = self._run()
        self.assertEqual([entry["status"] for entry in second["steps"]], ["cached", "rendered", "rendered"])
        self.assertEqual(first["steps"][0]["created_at"], second["steps"][0]["created_at"])
        third = self._run(self.steps[:2])
        self.assertEqual([entry["step"] for entry in third["steps"]], ["find", "cut"])
        self.assertTrue(all(entry["status"] == "cached" for entry in third["steps"]))
        self.assertEqual(json.loads((self.out / "pipeline.json").read_text()), third)
        self.assertEqual(self.source.read_bytes(), b"source")

    def test_failed_rerun_preserves_latest_success_and_same_failure_can_retry(self):
        first = self._run()
        alias = Path(first["final_output"])
        previous = alias.read_bytes()
        self.steps[1]["options"].update(start=50, end=52)
        for _ in range(2):
            with self.assertRaisesRegex(store.HitError, "cut invalid"):
                self._run()
        self.assertEqual(json.loads((self.out / "pipeline.json").read_text()), first)
        self.assertEqual(alias.read_bytes(), previous)
        self.assertEqual(self.calls.count("find"), 1)
        self.assertEqual(self.calls.count("cut"), 3)
        self.assertEqual(len(list((self.out / pipeline.STATE / "steps" / "cut").iterdir())), 1)

    def test_final_alias_reopens_new_bytes_at_the_same_path_and_migrates_legacy(self):
        first = self._run()
        alias = Path(first["final_output"])
        snapshot = alias.read_bytes()
        self.assertEqual(alias, self.out.resolve() / "final.mp4")
        self.assertEqual(alias.resolve(), Path(first["final_artifact"]))
        # A previous release wrote the artifact directly and created no alias.
        alias.unlink()
        legacy = {**first, "final_output": first["final_artifact"]}
        legacy.pop("final_artifact")
        (self.out / "pipeline.json").write_text(json.dumps(legacy))
        migrated = self._run()
        self.assertEqual(migrated["final_output"], str(alias))
        self.assertEqual(alias.read_bytes(), snapshot)
        self.steps[1]["options"]["end"] = 5
        latest = self._run()
        self.assertEqual(latest["final_output"], str(alias))
        self.assertNotEqual(alias.read_bytes(), snapshot)
        self.assertEqual(alias.resolve(), Path(latest["final_artifact"]))

    def test_final_alias_will_not_overwrite_a_collision(self):
        first = self._run()
        alias = Path(first["final_output"])
        alias.unlink()
        alias.write_bytes(b"my export")
        self.steps[1]["options"]["end"] = 5
        with self.assertRaisesRegex(store.HitError, "unmanaged file"):
            self._run()
        self.assertEqual(alias.read_bytes(), b"my export")
        self.assertEqual(json.loads((self.out / "pipeline.json").read_text()), first)

    def test_publication_write_error_restores_previous_alias(self):
        first = self._run()
        alias = Path(first["final_output"])
        original = alias.read_bytes()
        write = pipeline._write

        def fail(path, body):
            if path == self.out.resolve() / pipeline.MANIFEST:
                raise OSError("manifest failed")
            write(path, body)

        self.steps[1]["options"]["end"] = 5
        with patch.object(pipeline, "_write", side_effect=fail), self.assertRaisesRegex(store.HitError, "manifest failed"):
            self._run()
        self.assertEqual(alias.read_bytes(), original)
        self.assertEqual(json.loads((self.out / "pipeline.json").read_text()), first)

    def test_artifact_integrity_and_source_content_are_checked_on_reuse(self):
        first = self._run()
        preview = Path(first["steps"][1]["result"]["preview"])
        preview.write_bytes(b"corrupt")
        repaired = self._run()
        self.assertEqual([x["status"] for x in repaired["steps"]], ["cached", "rendered", "cached"])
        self.source.write_bytes(b"replaced source")
        next_run = self._run()
        self.assertEqual([x["status"] for x in next_run["steps"]], ["rendered"] * 3)
