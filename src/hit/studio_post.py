"""Validate and render the composable Studio edit stages."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from time import perf_counter

from . import ext_media as media, ext_mix, speed_ramp, store, studio_project as project
from . import studio_shader, studio_transition

FPS = media.FPS


def _object(value, fields, name):
    if not isinstance(value, dict):
        project._reject(f"Use a {name} object with fields {', '.join(sorted(fields))}.")
    project._reject_unknown(value, fields, name)
    return value


def _number(value, lo, hi, name):
    number = media._number(value)
    if number is None or not lo <= number <= hi:
        project._reject(f"{name} must be between {lo:g} and {hi:g}.")
    return number


def _look(raw):
    raw = _object(raw, {"effect", "strength"}, "look")
    effect = raw.get("effect", "film")
    if not isinstance(effect, str) or effect not in studio_shader.SHADERS:
        project._reject(f"Unknown look effect {effect!r}. Choose {', '.join(sorted(studio_shader.SHADERS))}.")
    return {"effect": effect, "strength": _number(raw.get("strength", 0.55), 0, 1, "Look strength")}


def _ramp(raw, duration, limit):
    if not isinstance(raw, list):
        project._reject("Speed ramp needs increasing shot-relative at and speed points.")
    values = []
    for point in raw:
        point = _object(point, {"at", "speed"}, "speed point")
        at = _number(point.get("at"), 0, limit + 1e-6, "Speed point time")
        speed = _number(point.get("speed"), 0.25, 4, "Speed")
        values.append(f"{min(limit, at):.12f}:{speed:.12f}")
    points = speed_ramp.parse_points(values, limit + 1e-9)
    if points[0][0] > 1e-6 or (duration is not None and abs(points[-1][0] - duration) > 1e-6):
        project._reject("Start speed points at zero and end at the source trim duration.")
    return [{"at": at, "speed": speed} for at, speed in points]


def _points(shot):
    return [(point["at"], point["speed"]) for point in shot["speed_ramp"]]


def _frames(shot):
    if "speed_ramp" in shot:
        _, _, length = speed_ramp._timeline(_points(shot))
    elif shot["start"] is None or shot["end"] is None:
        return None
    else:
        length = shot["end"] - shot["start"]
    return round(length * FPS)


def _subject(raw, frames):
    raw = _object(raw, {"backend", "x", "y", "positive", "negative"}, "subject")
    backend = raw.get("backend", "vision")
    if backend not in ("vision", "sam2", "rvm"):
        project._reject("Subject backend must be vision, sam2 or rvm.")
    maximum = 6 if backend == "sam2" else 30
    if frames is not None and not 0.25 <= frames / FPS <= maximum:
        project._reject(f"The {backend} subject matte needs a retimed shot between 0.25 and {maximum} seconds.")
    if backend != "sam2" and ("positive" in raw or "negative" in raw):
        project._reject("Additional subject prompts require the sam2 backend.")
    if backend == "rvm":
        if "x" in raw or "y" in raw:
            project._reject("Use rvm for human alpha without a subject point.")
        return {"backend": backend}
    subject = {axis: _number(raw.get(axis, 0.5), 0, 1, f"Subject {axis}") for axis in ("x", "y")}
    if "backend" in raw:
        subject["backend"] = backend
    for label in ("positive", "negative"):
        if label in raw:
            points = raw[label]
            if not isinstance(points, list) or len(points) > 31:
                project._reject("Use a list of up to 31 additional subject prompts.")
            subject[label] = []
            for point in points:
                point = _object(point, {"x", "y"}, "subject prompt")
                subject[label].append({axis: _number(point.get(axis), 0, 1, f"{label.title()} prompt {axis}")
                                       for axis in ("x", "y")})
    if len(subject.get("positive", [])) + len(subject.get("negative", [])) > 31:
        project._reject("Use at most 31 additional subject prompts in total.")
    return subject


def _parallax(raw, relative):
    raw = _object(raw, {"model", "python", "strength"}, "parallax")
    options = {"strength": _number(raw.get("strength", 0.008), 0, 0.05, "Parallax strength")}
    for key in ("model", "python"):
        if key in raw:
            value = raw[key]
            if not isinstance(value, str) or not value:
                project._reject(f"Set a local path for parallax {key}.")
            path = relative / Path(value).expanduser()
            if key == "model" and (path.suffix not in {".mlpackage", ".mlmodelc"} or not path.is_dir()):
                project._reject("Parallax model must be a local .mlpackage or .mlmodelc directory.")
            if key == "python":
                # Keep a venv symlink un-resolved. Python uses its invoked path to locate that environment.
                if not path.is_file():
                    project._reject("Parallax Python must point to an existing interpreter.")
            options[key] = str(path.absolute())
    return options


def normalize(shots, raw_shots, body, relative, *, force=False, deferred=None):
    """Resolve effect references before creating the export directory."""
    enabled = force or "look" in body or "mix" in body
    for shot, raw in zip(shots, raw_shots):
        if "look" in raw:
            shot["look"] = _look(raw["look"])
        if "transition" in raw:
            transition = _object(raw["transition"], {"effect", "seconds", "strength"}, "transition")
            effect = transition.get("effect", "whip")
            if not isinstance(effect, str) or effect not in studio_transition.TRANSITIONS:
                project._reject(f"Unknown transition effect {effect!r}. Choose {', '.join(sorted(studio_transition.TRANSITIONS))}.")
            seconds = _number(transition.get("seconds", 0.65), 0.2, 2, "Transition length")
            shot["transition"] = {"effect": effect, "seconds": round(seconds * FPS) / FPS,
                                  "strength": _number(transition.get("strength", 0.72), 0, 1, "Transition strength")}
        if "speed_ramp" in raw:
            if shot["kind"] == "image":
                project._reject("Speed ramps need a video shot.")
            length = None if None in (shot["start"], shot["end"]) else shot["end"] - shot["start"]
            shot["speed_ramp"] = _ramp(raw["speed_ramp"], length, shot.get("trim_limit", length))
        if "subject" in raw:
            if shot["kind"] == "image" or not shot["title"] or "\x00" in shot["title"]:
                project._reject("A subject needs a video shot and visible title text.")
            shot["subject"] = _subject(raw["subject"], _frames(shot))
        if "parallax" in raw:
            if shot["kind"] == "video" or shot["effect"] == "light-sweep":
                project._reject("Use parallax on a still with a neutral or shader effect.")
            shot["parallax"] = _parallax(raw["parallax"], relative)
        enabled |= any(key in shot for key in ("look", "transition", "speed_ramp", "subject", "parallax"))
    if not enabled:
        return None

    counts = [_frames(shot) for shot in shots]
    overlaps = [round(shot.get("transition", {}).get("seconds", 0) * FPS) for shot in shots]
    if overlaps[-1]:
        project._reject("A transition goes on the outgoing shot and needs a next shot.")
    for index, (count, overlap) in enumerate(zip(counts, overlaps)):
        prior = overlaps[index - 1] if index else 0
        if count is not None and (count < 1 or prior + overlap > count):
            project._reject(f"Speed and overlaps must fit inside shot {index + 1}.")
    total_frames = None if None in counts else sum(counts) - sum(overlaps)
    if total_frames is not None and not 3 * FPS <= total_frames <= 180 * FPS:
        project._reject("A finished Reel needs between 3 and 180 seconds after speed changes and overlaps.")
    result = {"frames": total_frames}
    if "look" in body:
        result["look"] = _look(body["look"])
    if "mix" in body:
        config = _object(body["mix"], {"source_gain_db", "tracks"}, "mix")
        tracks = config.get("tracks", [])
        if not isinstance(tracks, list) or len(tracks) > 12:
            project._reject("A mix supports up to 12 additional audio tracks.")
        result["mix"] = {
            "source_gain_db": _number(config.get("source_gain_db", 0), -96, 24, "Source gain"),
            "tracks": [ext_mix._track(track, relative, None if total_frames is None else total_frames / FPS,
                                      index, legacy_stream=True, deferred=deferred)
                       for index, track in enumerate(tracks, 1)],
        }
    return result


def recipe_options(options):
    result = {key: options[key] for key in ("look", "mix") if key in options}
    if "mix" in result:
        config = result["mix"]
        result["mix"] = {**config, "tracks": [
            {key: value for key, value in track.items() if key != "stream"} for track in config["tracks"]
        ]}
    return result


def _record(path, stage, started, receipt):
    video, audio = media._streams(media._probe(path))
    frames = media._number(video.get("nb_frames"))
    receipt.append({"stage": stage, "wall_seconds": round(perf_counter() - started, 3),
                    "video_codec": video.get("codec_name"), "video_profile": video.get("profile"),
                    "pixel_format": video.get("pix_fmt"), "frames": int(frames) if frames is not None else None,
                    "audio_codec": audio.get("codec_name"), "bytes": path.stat().st_size})


def _grade(source, dest, look):
    if look and look["strength"]:
        studio_shader.apply_shader(source, dest, look["effect"], look["strength"], lossless=True)
        return dest
    return source


def _depth(shot, target, scratch, note):
    from .ext_parallax import parallax_intermediate

    from .studio_render import _fill_still

    source = shot["source"]
    if shot["fit"] == "fill":
        source = _fill_still(source, scratch / "crop.png")
    output = scratch / "depth.mkv"
    start = perf_counter()
    options = {key: Path(value) if key in ("model", "python") else value
               for key, value in shot["parallax"].items()}
    parallax_intermediate(source, output, seconds=shot["end"], **options)
    _record(output, "depth warp", start, note)
    start = perf_counter()
    media.render_file(output, target, start=0, end=shot["end"], fit="fill", lossless=True)
    return start


def _title(source, target, title, matte, frames, scratch):
    if not matte:
        media.render_file(source, target, start=0, end=frames / FPS, fit="fill", text=[title], lossless=True)
        return
    from .studio_masks import FONT

    ffmpeg = media._ffmpeg({"alphamerge", "drawtext", "fps", "gblur", "overlay", "scale", "tpad"})
    title_file = scratch / "title.txt"
    title_file.write_text(title, encoding="utf-8")
    size = min(0.17, 0.9 / len(title))
    graph = (
        f"[0:v]split[base][fg];[1:v]fps={FPS},scale={media.W}:{media.H},format=gray,"
        f"tpad=stop_mode=clone:stop=2,trim=end_frame={frames},gblur=sigma=0.8[alpha];"
        f"[base]drawtext=fontfile={FONT}:textfile=title.txt:expansion=none:fontsize=w*{size}:"
        "fontcolor=0xFFF5E3:x=(w-tw)/2:y=(h-th)*0.4[label];"
        "[fg][alpha]alphamerge[foreground];[label][foreground]overlay=shortest=1[v]"
    )
    media._encode_lossless(
        [ffmpeg, "-v", "error", "-nostdin", "-i", str(source), "-i", matte,
         "-filter_complex", graph, "-map", "[v]", "-map", "0:a", "-t", str(frames / FPS)],
        target, cwd=scratch,
    )


def _render_shot(shot, index, scratch, notes):
    from . import studio_render

    start = perf_counter()
    base = scratch / "base.mov"
    frames = _frames(shot)
    if "parallax" in shot:
        start = _depth(shot, base, scratch, notes)
    else:
        studio_render._render_base({**shot, "title": ""}, base, lossless=True)
    _record(base, "framing", start, notes)
    if "speed_ramp" in shot:
        start = perf_counter()
        ramp = scratch / "ramp.mov"
        _, audio = media._streams(media._probe(shot["source"]))
        speed_ramp._render_normalized(base, ramp, _points(shot), bool(audio and not shot["mute"]),
                                      scratch, media._encode_lossless)
        base = ramp
        _record(base, "speed ramp", start, notes)

    matte = None
    metrics = None
    if "subject" in shot:
        from . import studio_masks

        start = perf_counter()
        subject = shot["subject"].copy()
        for label in ("positive", "negative"):
            if label in subject:
                subject[label] = [(point["x"], point["y"]) for point in subject[label]]
        report = studio_masks.render_matte(base, scratch / "matte", **subject, lossless=True)
        if report["review_reasons"] or not report["summary"]["tracked_frames"]:
            reasons = " ".join(report["review_reasons"])
            backend = subject.get("backend", "vision")
            suggestion = "framing or trim" if backend == "rvm" else "subject point, framing or trim"
            raise store.HitError("matte_needs_review", f"The {backend} subject matte for shot {index} needs review. "
                                 f"{reasons} Try a different {suggestion}.")
        matte = report["matte"]
        _record(Path(matte), "matte", start, notes)
        metrics = media._json(Path(report["metrics"]))
        metrics.pop("source", None)

    effect = shot["effect"]
    for name, look in (("effect", {"effect": effect, "strength": shot["strength"]}
                        if effect in studio_shader.SHADERS else None), ("look", shot.get("look"))):
        start = perf_counter()
        graded = _grade(base, scratch / f"{name}.mov", look)
        if graded != base:
            _record(graded, name, start, notes)
        base = graded

    if shot["title"]:
        start = perf_counter()
        title = scratch / "title.mov"
        _title(base, title, shot["title"], matte, frames, scratch)
        base = title
        _record(base, "subject title" if matte else "title", start, notes)
    actual = notes[-1]["frames"]
    if actual != frames:
        project._reject(f"Shot {index} rendered {actual} frames, expected {frames}.")
    return base, metrics


def _prepared_shot(shot, index, scratch, directory, notes, mattes, cache):
    scratch.mkdir()
    frames = _frames(shot)
    steps = []
    key = cache.key(shot) if cache is not None else None
    cached = cache.restore(key, scratch / "cached.mov", frames, "subject" in shot) if key else None
    if cached is None:
        clip, metrics = _render_shot(shot, index, scratch, steps)
        if cache is not None:
            cache.misses += 1
            if key and cache.key(shot) == key:
                cache.save(key, clip, steps, metrics)
    else:
        clip = scratch / "cached.mov"
        steps, metrics = cached
        cache.hits += 1
    for step in steps:
        stage = step["stage"]
        note = {**step, "stage": stage if stage == "depth warp" else f"shot {index} {stage}"}
        if cached is not None:
            note.update(cached=True, original_wall_seconds=note["wall_seconds"], wall_seconds=0)
        notes.append(note)
    if metrics is not None:
        metrics_name = f"subject-{index:02d}.json"
        metrics.update(source=str(shot["source"]), source_trim={"start": shot["start"], "end": shot["end"]},
                       time_basis="framed and retimed shot", title=shot["title"])
        media._write(directory / metrics_name, json.dumps(metrics, indent=2) + "\n")
        mattes.append({"shot": index, "backend": metrics["backend"], "report": metrics_name,
                       "summary": metrics["summary"], "review_reasons": metrics["review_reasons"]})
    return clip, frames


def _splice(pieces, dest, frames, mix, encoder):
    ffmpeg = media._ffmpeg({"trim", "setpts", "scale", "setsar", "format", "aresample",
                            "aformat", "apad", "atrim", "asetpts", "concat"} | (ext_mix.MIX_FILTERS if mix else set()))
    command = [ffmpeg, "-v", "error", "-nostdin"]
    graph = []
    pads = []
    for index, (path, start, end) in enumerate(pieces):
        command += ["-threads", "2", "-i", str(path)]
        graph.append(f"[{index}:v]trim=start_frame={start}:end_frame={end},setpts=PTS-STARTPTS,"
                     f"scale=in_color_matrix=auto:out_color_matrix=bt709:out_range=tv,setsar=1,"
                     f"format=yuv420p[v{index}]")
        graph.append(studio_transition._audio_filter(index, start, end - start, True, f"a{index}"))
        pads.append(f"[v{index}][a{index}]")
    output = "source_audio" if mix else "audio"
    graph.append(f"{''.join(pads)}concat=n={len(pads)}:v=1:a=1[video][{output}]")
    if mix:
        graph.append(f"[source_audio]volume={mix['source_gain_db']:.12g}dB[base_audio]")
        pads = ["[base_audio]"]
        samples = frames * studio_transition.SAMPLES_PER_FRAME
        for index, track in enumerate(mix["tracks"], len(pieces)):
            command += ["-i", track["source"]]
            graph.append(ext_mix._track_filter(track, index, samples))
            pads.append(f"[audio{index}]")
        graph.append(ext_mix._mix_filter(pads, samples, "audio"))
    return encoder(command + ["-filter_complex", ";".join(graph), "-map", "[video]", "-map", "[audio]",
                              "-colorspace", "bt709", "-color_range", "tv"], dest)


def render(shots, options, directory, *, cache=None):
    from .studio_render import _write_source_timeline

    preview = directory / "preview.mp4"
    notes, mattes = [], []
    with tempfile.TemporaryDirectory(prefix="hit-post-", dir=directory) as temp:
        scratch = Path(temp)
        clips = [_prepared_shot(shot, index, scratch / f"shot-{index}", directory, notes, mattes, cache)
                 for index, shot in enumerate(shots, 1)]
        pieces = []
        consumed = 0
        for index, ((source, count), shot) in enumerate(zip(clips, shots)):
            transition = shot.get("transition")
            outgoing = count
            bridge = None
            if transition:
                start = perf_counter()
                bridge = scratch / f"transition-{index}.mov"
                metadata = studio_transition.apply_transition(source, clips[index + 1][0], bridge,
                                                               **transition, lossless=True)
                outgoing = metadata["outgoing_start_frame"]
                _record(bridge, f"shot {index + 1} {transition['effect']} transition", start, notes)
            if outgoing > consumed:
                pieces.append((source, consumed, outgoing))
            consumed = 0
            if bridge:
                consumed = metadata["overlap_frames"]
                pieces.append((bridge, 0, consumed))
        total = sum(end - start for _, start, end in pieces)
        if total != options["frames"]:
            project._reject("Rendered transition overlaps differ from the validated edit.")
        if options.get("look", {}).get("strength"):
            start = perf_counter()
            joined = scratch / "joined.mov"
            _splice(pieces, joined, total, None, media._encode_lossless)
            _record(joined, "sequence before global look", start, notes)
            start = perf_counter()
            graded = _grade(joined, scratch / "look.mov", options["look"])
            _record(graded, "global look", start, notes)
            pieces = [(graded, 0, total)]
        start = perf_counter()
        result = _splice(pieces, preview, total, options.get("mix"), media._encode)
        _record(preview, "final Reel", start, notes)
        if not result["ok"] or notes[-1]["frames"] != total:
            project._reject("The final render did not pass export checks or match the edit frame count.")
    if len(shots) == 1 and shots[0]["kind"] == "video":
        _write_source_timeline(shots[0], directory)
    render_report = {"frames": total, "steps": notes, "mattes": mattes}
    cache_info = {"cache": cache.report()} if cache is not None else {}
    render_report.update(cache_info)
    media._write(directory / "render-report.json", json.dumps(render_report, indent=2) + "\n")
    return {"duration": result["seconds"], "checks": result["checks"],
            "megabytes": result["megabytes"], "render_report": "render-report.json", **cache_info}
