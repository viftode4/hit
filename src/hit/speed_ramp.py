"""Map source time to output time with a continuous, pitch-preserving speed ramp."""
from __future__ import annotations

import json
import math
import tempfile
from pathlib import Path

from . import ext_clips, ext_media as media, store

SAMPLE_RATE = 48000


def parse_points(values, duration):
    points = []
    for value in values:
        at, separator, speed = value.partition(":")
        at, speed = media._number(at), media._number(speed)
        if not separator or at is None or speed is None or not 0 <= at <= duration or not 0.25 <= speed <= 4:
            raise store.HitError("invalid_payload", "use source seconds:speed within the clip and speed 0.25–4")
        points.append((at, speed))
    if not 2 <= len(points) <= 24 or any(b[0] - a[0] + 1e-6 < 1 / media.FPS for a, b in zip(points, points[1:])):
        raise store.HitError("invalid_payload", "use 2–24 points in strictly increasing source order, at least one frame apart")
    return points


def _elapsed(delta, length, first, last):
    slope = (last - first) / length
    if abs(slope) < 1e-7:
        return delta / first
    return math.log1p(delta * slope / first) / slope


def _timeline(points):
    origin = points[0][0]
    elapsed = 0.0
    sections = []
    for (left, speed), (right, next_speed) in zip(points, points[1:]):
        start, end = left - origin, right - origin
        length = right - left
        slope = (next_speed - speed) / length
        if abs(slope) < 1e-7:
            mapped = f"(T-{start:.12g})/{speed:.12g}"
        else:
            mapped = f"log(1+(T-{start:.12g})*({slope / speed:.12g}))/({slope:.12g})"
        sections.append((start, end, speed, next_speed, elapsed, mapped))
        elapsed += _elapsed(length, length, speed, next_speed)
    expression = f"{elapsed:.12g}"
    for _, end, _, _, offset, mapped in reversed(sections):
        expression = f"if(lt(T,{end:.12g}),{offset:.12g}+{mapped},{expression})"
    return expression, sections, elapsed


def _audio_map(sections, actual_seconds, expected_seconds):
    # Rubber Band interprets the time map as straight lines. Sample the
    # curved map in short spans so the audio follows the video during ramps.
    entries = [(0, 0)]
    for start, end, first, last, offset, _ in sections:
        intervals = max(1, math.ceil((end - start) / 0.1))
        for i in range(1, intervals + 1):
            delta = i / intervals * (end - start)
            src = round((start + delta) * SAMPLE_RATE)
            dst = round((offset + _elapsed(delta, end - start, first, last))
                        * actual_seconds / expected_seconds * SAMPLE_RATE)
            if src > entries[-1][0] and dst > entries[-1][1]:
                entries.append((src, dst))
    return "".join(f"{source} {target}\n" for source, target in entries)


def _render_normalized(base, output, points, audible, scratch, encoder):
    """Retime an already framed shot so compose can preserve its edit-stage samples."""
    expression, sections, exact_seconds = _timeline(points)
    frames = round(exact_seconds * media.FPS)
    if frames == 0:
        raise store.HitError("invalid_payload", "the retimed selection is shorter than one output frame")
    seconds = frames / media.FPS
    ffmpeg = media._ffmpeg({"settb", "setpts", "fps", "tpad", "apad"})
    config = [ffmpeg, "-v", "error", "-nostdin", "-i", str(base)]
    if audible:
        rubberband = media._tool("rubberband")
        input_audio, output_audio = scratch / "base.wav", scratch / "ramp.wav"
        time_map = scratch / "timemap.txt"
        duration = points[-1][0] - points[0][0]
        media._run([ffmpeg, "-v", "error", "-nostdin", "-i", str(base),
                    "-map", "0:a:0", "-t", str(duration), "-ar", str(SAMPLE_RATE),
                    "-c:a", "pcm_f32le", str(input_audio)])
        time_map.write_text(_audio_map(sections, seconds, exact_seconds), encoding="ascii")
        media._run([rubberband, "--quiet", "--fine", "--duration", str(seconds),
                    "--timemap", str(time_map), str(input_audio), str(output_audio)])
        config += ["-i", str(output_audio)]
    else:
        config += ["-f", "lavfi", "-i", f"anullsrc=r={SAMPLE_RATE}:cl=stereo"]
    video_filter = (f"settb=AVTB,setpts='{expression}/TB',"
                    f"fps={media.FPS}:eof_action=pass,tpad=stop_mode=clone:stop_duration={seconds}")
    result = encoder(config + ["-map", "0:v:0", "-map", "1:a:0", "-vf", video_filter,
                               "-af", "apad", "-t", str(seconds)], output)
    return result, seconds


def render(source, out, values, fit, mute):
    source, video, source_audio, duration = ext_clips._source(source)
    video_duration = media._number(video.get("duration")) or duration
    points = parse_points(values, video_duration)
    start, end = points[0][0], points[-1][0]
    audible = bool(source_audio and not mute)
    out = ext_clips._new_directory(out)
    with tempfile.TemporaryDirectory(prefix=".hit-speed-", dir=out.parent) as temp:
        scratch = Path(temp)
        staging = scratch / "cut"
        staging.mkdir()
        base = scratch / "base.mp4"
        media.render_file(source, base, start=start, end=end, fit=fit, mute=not audible)
        output = staging / "preview.mp4"
        result, seconds = _render_normalized(base, output, points, audible, scratch, media._encode)
        recipe = {
            "source": str(source), "points": [{"source_time": at, "speed": speed} for at, speed in points],
            "fit": fit, "audio": "pitch-preserved" if audible else "silent",
            "expected_duration": seconds,
        }
        media._write(staging / "speed-ramp.json", json.dumps(recipe, indent=2) + "\n")
        ext_clips._save_directory(staging, out)
    return {**result, "file": str(out / "preview.mp4"), "recipe": str(out / "speed-ramp.json"),
            "audio": recipe["audio"]}
