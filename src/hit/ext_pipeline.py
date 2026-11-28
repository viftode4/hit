"""Expose saved local media chains through Hit's normal CLI and schema."""
from pathlib import Path

from . import pipeline, pipeline_recipe, store

COMMANDS = {"pipeline": "Run an editable local media pipeline with cached stages",
            "pipeline prune": "Preview or remove inactive pipeline cache revisions"}


def register(sub, common, account):
    command = sub.add_parser("pipeline", parents=[common], help=COMMANDS["pipeline"],
                             description=COMMANDS["pipeline"],
                             epilog="Use hit pipeline prune --out DIR to list inactive revisions. "
                                    "Add --apply to remove them. See Hit PIPELINE.md.")
    command.add_argument("recipe", metavar="RECIPE | prune", help="A pipeline JSON file, or prune for cache maintenance")
    command.add_argument("--out", type=Path, required=True, help="New or previously used pipeline directory")
    mode = command.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Validate the plan without creating outputs")
    mode.add_argument("--apply", action="store_true", help="Remove inactive revisions when using prune")


def schema():
    return {"version": 1,
            "final": "Optional recipe field naming the picture step to deliver. Defaults to the last completed picture step.",
            "final_output": "Stable playable path such as DIR/final.mp4, or null if no selected picture was delivered.",
            "final_artifact": "The selected revision's canonical picture file in the pipeline cache, or null.",
            "prune": {"command": "hit pipeline prune --out DIR", "apply": "Add --apply to remove the listed inactive revisions.",
                      "keeps": "Latest successful results, their dependencies and the shared compose shot cache."},
            "example": {"version": 1, "steps": [
                {"id": "find", "command": "clip scan", "input": "footage.mov",
                 "options": {"strategy": "mixed", "before": 2.0, "after": 2.0}},
                {"id": "edit", "command": "compose", "input": {"version": 1, "shots": [
                    {"source": "footage.mov", "fit": "pad",
                     "start": {"step": "find", "field": "candidates.0.start"},
                     "end": {"step": "find", "field": "candidates.0.end"},
                     "transition": {"effect": "whip", "seconds": 0.4}},
                    {"source": "detail.mov", "fit": "fill", "start": 0, "end": 3, "title": "After dark",
                     "speed_ramp": [{"at": 0, "speed": 0.85}, {"at": 3, "speed": 1.1}]},
                ]}},
                {"id": "score", "command": "mix", "input": {
                    "video": {"step": "edit", "field": "preview"},
                    "tracks": [{"source": "bed.wav", "gain_db": -18, "fade_in": 0.2, "fade_out": 0.6}],
                }},
                {"id": "check", "command": "check", "input": {"step": "score", "field": "file"}},
                {"id": "review", "command": "review", "input": {"step": "score", "field": "file"}},
            ]},
            "candidate_example": {"version": 1, "steps": [
                {"id": "find", "command": "clip scan", "input": "footage.mov",
                 "options": {"strategy": "mixed", "before": 2, "after": 3}},
                {"id": "judge", "command": "clip candidate", "input": {"step": "find", "field": "source"},
                 "options": {"query": "Find the moment the subject turns toward the camera.",
                             "start": {"step": "find", "field": "candidates.0.start"},
                             "end": {"step": "find", "field": "candidates.0.end"}}},
                {"id": "edit", "command": "clip cut", "input": {"step": "judge", "field": "source"},
                 "options": {"start": {"step": "judge", "field": "start"},
                             "end": {"step": "judge", "field": "end"}}},
            ]},
            "sound_example": {"version": 1, "steps": [
                {"id": "rhythm", "command": "sound beats", "input": "bed.wav", "options": {"every": "bar"}},
                {"id": "edit", "command": "clip cut", "input": "footage.mov", "options": {
                    "start": 0, "end": {"step": "rhythm", "field": "cut_plan.points.2"}, "fit": "pad"}},
                {"id": "score", "command": "mix", "input": {
                    "video": {"step": "edit", "field": "preview"},
                    "tracks": [{"source": {"step": "rhythm", "field": "file"}, "gain_db": -14, "fade_out": 0.45}],
                }},
                {"id": "listen", "command": "sound check", "input": {"step": "score", "field": "file"}},
            ]},
            "actions": {name: {"options": list(action.options), "fields": action.fields,
                               **({"input": action.input_kind} if action.input_kind != "file" else {})}
                        for name, action in pipeline_recipe.ACTIONS.items()}}


def _human(data):
    lines = [f"Pipeline {data['recipe']}"]
    for step in data["steps"]:
        detail = step.get("status") or ", ".join(step.get("depends_on", []))
        lines.append(f"{step.get('step', step.get('id'))}  {step['command']}  {detail}".rstrip())
    if "manifest" in data:
        lines.append(data["manifest"])
    if data.get("final_output"):
        lines.append(f"Final picture  {data['final_output']}")
    return "\n".join(lines)


def run(args):
    if args.command != "pipeline":
        return None
    if args.recipe == "prune":
        return "pipeline prune", pipeline.prune(args.out, args.apply), _human_prune
    if args.apply:
        raise store.HitError("invalid_pipeline", "Use --apply with pipeline prune.")
    return "pipeline", pipeline.run(Path(args.recipe), args.out, args.dry_run), _human


def _human_prune(data):
    verb = "Removed" if data["applied"] else "Can remove"
    return "\n".join([f"{verb} {len(data['revisions'])} inactive revisions ({data['bytes']} bytes)",
                      *(item["path"] for item in data["revisions"])])
