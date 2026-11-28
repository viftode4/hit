"""Render a Studio edit from a local recipe without a browser."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from . import ext_clips, ext_media as media, ext_mix, ext_parallax, store, studio_post, studio_project as project
from . import studio_shader, studio_transition

EDIT_FIELDS = {"version", "name", "shots", "look", "mix", "duration", "checks", "megabytes", "render_report"}
SHOT_FIELDS = {"source", "kind", "start", "end", "fit", "effect", "title", "strength", "mute", "fade_out",
               "reframe", "look", "transition", "speed_ramp", "subject", "parallax"}


def schema() -> dict:
    example = {
        "version": 1,
        "name": "Paris dessert and singer",
        "shots": [
            {"source": "dessert.mp4", "start": 1, "end": 5, "fit": "fill",
             "speed_ramp": [{"at": 0, "speed": 1}, {"at": 2, "speed": 0.65}, {"at": 4, "speed": 1}],
             "look": {"effect": "zoom-burst", "strength": 0.45},
             "transition": {"effect": "whip", "seconds": 0.65}},
            {"source": "singer.mp4", "start": 1.8, "end": 6, "fit": "fill", "title": "PARIS",
             "subject": {"backend": "vision", "x": 0.58, "y": 0.51}},
            {"source": "crow.jpg", "start": 0, "end": 4, "parallax": {"strength": ext_parallax.MOTIONS["visible"]}},
        ],
        "mix": {"source_gain_db": -6, "tracks": [{"source": "bed.wav", "at": 0, "gain_db": -18, "fade_out": 0.6}]},
    }
    mix_fields = ext_mix.schema()["fields"]
    return {
        "command": "hit compose EDIT.json --out NEW_DIR",
        "validation": "hit compose EDIT.json --dry-run",
        "guide": "$(chezmoi source-path)/shared/tools/hit/STUDIO.md",
        "output": f"preview.mp4 ({media.W} × {media.H} H.264/AAC at {media.FPS} fps), edit.json and timeline.vedit.json",
        "required": ["shots", "shots[].source", "shots[].start", "shots[].end"],
        "read_only": ["duration", "checks", "megabytes", "render_report", "shots[].kind"],
        "fields": {
            "version": "1 (default).",
            "name": "Optional display name, up to 160 characters.",
            "shots": "1–12 shot objects. Up to 180 s total. Post-processed edits need 3–180 s after overlaps and retiming.",
            "shots[].source": "Local video or still. Relative paths resolve next to EDIT.json.",
            "shots[].start": "Source in point in seconds, at least 0. Use 0 on stills.",
            "shots[].end": "Source out point in seconds. Keep video trims within the source and at least 0.1 s long. Use a whole 3–12 s on stills.",
            "shots[].fit": "pad (default) preserves the frame. fill crops to portrait.",
            "shots[].title": "Text up to 72 characters. Default empty.",
            "shots[].effect": "Basic effect ID. Default none. light-sweep is for stills.",
            "shots[].strength": "Basic effect amount from 0 to 1. Default 0.55.",
            "shots[].mute": "Boolean. Disable the shot source audio. Default false.",
            "shots[].fade_out": "Shot audio end fade in seconds. At most 2 s or the shot length, whichever is shorter. Default 0.",
            "shots[].reframe": (
                "Up to 12 crop keyframes on fill-framed videos. Each has at, x and y. "
                "at is increasing trim-relative seconds between 0 and the trim length. x and y are 0–1."
            ),
            "shots[].speed_ramp": (
                "Video only. 2–24 points with at and speed, at least one frame apart. "
                "at uses trim-relative source seconds, from 0 through the entire trim. speed is a factor from 0.25 to 4."
            ),
            "shots[].transition": (
                "Outgoing overlap with the next shot. effect defaults to whip, seconds defaults to 0.65 (0.2–2 s), "
                "and strength defaults to 0.72 (0–1). Length rounds to a frame. "
                "The incoming and outgoing overlap must fit inside each shot."
            ),
            "shots[].look": (
                "Shader on the framed and retimed shot, before its title and transition. "
                "effect defaults to film. strength is 0–1, default 0.55."
            ),
            "look": "Same effect and strength fields as shot look, applied to the assembled picture with transitions and titles.",
            "shots[].subject": (
                "Video shot with a title. On the framed first frame, x and y are 0–1 with origin at top left. "
                "Default is vision at (0.5, 0.5). Retimed shot length is 0.25–30 s, or 0.25–6 s for sam2. "
                "Set up alternative backends with hit effect matte-setup --backend sam2 or --backend rvm."
            ),
            "shots[].subject.positive": "SAM 2.1 only. Each point has x and y in 0–1. Up to 31 additional points across positive and negative.",
            "shots[].subject.negative": "SAM 2.1 only. Same format as positive.",
            "shots[].parallax": (
                "Still only. Use a neutral effect or shader. strength is 0–0.05, default 0.008. "
                "Optional model (.mlpackage/.mlmodelc) and python (interpreter) paths are relative to the recipe. "
                "Run hit effect setup parallax once."
            ),
            "mix": "Final timeline audio. Includes source_gain_db and up to 12 additional tracks.",
            "mix.source_gain_db": mix_fields["source_gain_db"],
            **{f"mix.{key}": value for key, value in mix_fields.items() if key.startswith("tracks[].")},
        },
        "choices": {
            "shots[].fit": ["pad", "fill"],
            "shots[].effect": sorted(project.EFFECT_LABELS),
            "shots[].look.effect": sorted(studio_shader.SHADERS),
            "look.effect": sorted(studio_shader.SHADERS),
            "shots[].transition.effect": sorted(studio_transition.TRANSITIONS),
            "shots[].subject.backend": {
                "vision": "Point-selected foreground.",
                "sam2": "Point-selected object with optional extra inclusion and exclusion points.",
                "rvm": "Human alpha. Omit x and y.",
            },
        },
        "parallax_strength_presets": ext_parallax.MOTIONS.copy(),
        "shader_timing": {
            "zoom-burst": "zoom-burst is active from 20% to 80% of the processed span, strongest at 50%.",
            "impact": "The expanding ring starts near 34% and fades out by 88% of the processed span.",
            "placement": "Use a shot look and trim around the action to move a timed effect. The span is the retimed shot, or the full assembled video for a top-level look.",
        },
        "example": example,
    }


def help_text() -> str:
    guide = schema()
    choices = guide["choices"]
    return (
        "Save the example as EDIT.json beside its local source files.\n"
        f"Check with {guide['validation']}.\n\n"
        f"{json.dumps(guide['example'], indent=2)}\n\n"
        f"Basic shot effects include {', '.join(choices['shots[].effect'])}.\n"
        f"Available look.effect values are {', '.join(choices['look.effect'])}.\n"
        f"Transition effects include {', '.join(choices['shots[].transition.effect'])}.\n"
        "Effect, look and transition strength use 0–1. Transition overlap is 0.2–2 s.\n"
        "Video trims need at least 0.1 s. Stills use start 0 and a whole 3–12 s end.\n"
        "Speed ramps use trim-relative source time and speeds 0.25–4.\n"
        "Subject requires a video and title. Set x and y on the framed first frame, 0–1.\n"
        "Vision and RVM track 0.25–30 s. RVM uses no point. SAM 2.1 tracks 0.25–6 s.\n"
        f"Parallax strength is 0–0.05. Use {guide['parallax_strength_presets']['visible']:g} for visible motion on a still.\n"
        f"{guide['shader_timing']['zoom-burst']}\n"
        f"{guide['shader_timing']['placement']}\n"
        "Mix track at uses final picture time. start and end use audio source time.\n"
        "See the compose object in hit schema for the full field reference and guide path."
    )


def selection(body: dict, relative: Path, *, force=False, deferred=None):
    if body.get("version", 1) != 1:
        project._reject("Use version 1 of the Hit edit format.")
    project._reject_unknown(body, EDIT_FIELDS, "edit")
    name = body.get("name", "")
    if not isinstance(name, str) or len(name) > 160:
        project._reject("Use a short text name for the edit.")
    raw_shots = project.shot_list(body.get("shots"))
    for index, shot in enumerate(raw_shots, start=1):
        project._reject_unknown(shot, SHOT_FIELDS, f"shot {index}")
        if not {"source", "start", "end"} <= shot.keys():
            project._reject("Each shot needs its source, start and end.")
    shots = []
    sources = {}
    for item in raw_shots:
        source = item["source"]
        kind = duration = None
        if deferred is None or not deferred(source):
            if not isinstance(source, str) or not source:
                project._reject("Each shot needs the path to its original source.")
            source = media._file(relative / Path(source).expanduser())
            if source not in sources:
                _, kind, duration = project.source_details(source)
                sources[source] = kind, duration
            kind, duration = sources[source]
        pending = tuple(key for key in ("start", "end") if deferred is not None and deferred(item[key]))
        shots.append(project.normalize_shot(source, kind, duration, item, pending=pending))
    post = studio_post.normalize(shots, raw_shots, body, relative, force=force, deferred=deferred)
    if post is not None:
        duration = None if post["frames"] is None else post["frames"] / media.FPS
    else:
        duration = project.edit_duration(shots)
    return shots, post, duration


def compose(plan: Path, out: Path | None, dry_run: bool, *, cache_dir: Path | None = None) -> dict:
    plan = media._file(plan)
    body = media._json(plan)
    shots, post, duration = selection(body, plan.parent, force=cache_dir is not None)
    options = studio_post.recipe_options(post) if post is not None else {}
    if dry_run:
        return {"duration": round(duration, 6), "shots": project.serializable_shots(shots), **options}
    if out is None:
        raise store.HitError("invalid_payload", "Pass --out NEW_DIRECTORY to render an edit.")
    out = ext_clips._new_directory(out)
    name = body.get("name") or plan.stem
    cache = None
    if cache_dir is not None:
        from .studio_shot_cache import ShotCache

        cache = ShotCache(cache_dir, out)
    with tempfile.TemporaryDirectory(prefix=".hit-compose-", dir=out.parent) as scratch:
        staging = Path(scratch) / "export"
        staging.mkdir()
        result = project.render_bundle(shots, staging, name, post=post, cache=cache)
        ext_clips._save_directory(staging, out)
    result.update(preview=str(out / "preview.mp4"), edit=str(out / "edit.json"),
                  vedit=str(out / "timeline.vedit.json"))
    if (out / "timeline.mlt").is_file():
        result["timeline"] = str(out / "timeline.mlt")
    if post is not None:
        result["render_report"] = str(out / "render-report.json")
    return result
