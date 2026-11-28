"""Turn a Studio edit into a checked portrait video."""

from __future__ import annotations

import tempfile
from pathlib import Path

from . import clip_timeline, ext_effects, ext_media as media, store


def _fill_still(source: Path, crop: Path) -> Path:
    width, height = media.W, media.H
    ffmpeg = media._ffmpeg({"scale", "crop", "setsar"})
    graph = (f"scale={width}:{height}:force_original_aspect_ratio=increase,"
             f"crop={width}:{height},setsar=1")
    media._run([ffmpeg, "-v", "error", "-nostdin", "-i", str(source),
                "-vf", graph, "-frames:v", "1", str(crop)])
    return crop


def _still(shot: dict, out: Path, *, lossless=False) -> dict:
    source = shot["source"]
    duration = int(shot["end"])
    strength = 0.29 * shot.get("strength", 0.55) if shot["effect"] == "light-sweep" else 0

    with tempfile.TemporaryDirectory(prefix="hit-still-", dir=out.parent) as temporary:
        scratch = Path(temporary)
        if shot["fit"] == "fill":
            source = _fill_still(source, scratch / "portrait.png")
        encoding = {"lossless": True} if lossless else {}
        if not shot["title"]:
            return ext_effects.light_sweep(source, out, duration, strength, **encoding)

        base = scratch / ("base.mov" if lossless else "base.mp4")
        ext_effects.light_sweep(source, base, duration, strength, **encoding)
        # The still is already portrait with its chosen framing and effect.
        return media.render_file(base, out, text=[shot["title"]], **encoding)


def _render_base(shot: dict, out: Path, *, lossless=False) -> dict:
    if shot["kind"] == "image":
        return _still(shot, out, lossless=lossless)
    return media.render_file(shot["source"], out, start=shot["start"],
                             end=shot["end"], fit=shot["fit"],
                             text=[shot["title"]] if shot["title"] else None,
                             mute=shot.get("mute", False), reframe=shot.get("reframe"),
                             fade_out=shot.get("fade_out", 0), lossless=lossless)


def _write_source_timeline(shot: dict, directory: Path) -> None:
    source = shot["source"]
    video, audio = media._streams(media._probe(source))
    clip_timeline.write_timeline(directory / "timeline.mlt", source, shot["start"], shot["end"], video, audio)


def _render(shot: dict, out: Path) -> dict:
    if shot["effect"] not in ("prism", "glass", "impact", "film") or shot.get("strength", 0.55) == 0:
        return _render_base(shot, out)

    from .studio_shader import apply_shader

    with tempfile.TemporaryDirectory(prefix="hit-fx-", dir=out.parent) as temporary:
        scratch = Path(temporary)
        base = scratch / "base.mp4"
        _render_base({**shot, "effect": "none", "title": ""}, base)
        effect = scratch / "effect.mp4" if shot["title"] else out
        result = apply_shader(base, effect, shot["effect"], shot.get("strength", 0.55))
        return media.render_file(effect, out, text=[shot["title"]]) if shot["title"] else result


def _join(clips: list[Path], out: Path) -> dict:
    ffmpeg = media._ffmpeg({"concat", "setpts", "asetpts", "apad", "atrim"})
    command = [ffmpeg, "-v", "error", "-nostdin"]
    graphs = []
    pads = []
    for index, clip in enumerate(clips):
        command.extend(["-threads", "2", "-i", str(clip)])
        video, _ = media._streams(media._probe(clip))
        duration = media._number(video.get("duration"))
        if duration is None or duration <= 0:
            raise store.HitError("invalid_media", "a rendered shot has no measurable video duration")
        # Match each audio segment to its video frames before joining, including
        # generated silence. Avoid carrying AAC encoder padding across edits.
        graphs += [f"[{index}:v]setpts=PTS-STARTPTS[v{index}]",
                   f"[{index}:a]apad,atrim=duration={duration},asetpts=PTS-STARTPTS[a{index}]"]
        pads += [f"[v{index}][a{index}]"]
    graphs.append(f"{''.join(pads)}concat=n={len(clips)}:v=1:a=1[video][audio]")
    return media._encode(command + ["-filter_complex", ";".join(graphs),
                                    "-map", "[video]", "-map", "[audio]"], out)


def render_sequence(shots: list[dict], directory: Path) -> dict:
    """Render normalized shots and include a source trim for a single video."""
    preview = directory / "preview.mp4"
    if len(shots) == 1:
        shot = shots[0]
        result = _render(shot, preview)
        if shot["kind"] == "video":
            _write_source_timeline(shot, directory)
    else:
        with tempfile.TemporaryDirectory(prefix="hit-sequence-", dir=directory) as temporary:
            clips = []
            for index, shot in enumerate(shots, start=1):
                clip = Path(temporary) / f"shot-{index:02d}.mp4"
                _render(shot, clip)
                clips.append(clip)
            result = _join(clips, preview)
    return {"duration": result["seconds"], "checks": result["checks"],
            "megabytes": result["megabytes"]}
