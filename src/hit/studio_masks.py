"""Moving mattes using Vision, SAM 2.1 or Robust Video Matting."""

from __future__ import annotations

import hashlib
import json
import math
import platform
import statistics
import tempfile
from collections.abc import Sequence
from pathlib import Path
from time import perf_counter

from . import ext_clips as clips
from . import ext_media as media
from . import store


FPS = 24
FONT = Path("/System/Library/Fonts/Helvetica.ttc")


def _worker(backend: str = "vision") -> Path:
    swiftc = media._tool("swiftc")
    source = Path(__file__).with_name(f"{backend}_matte.swift")
    digest = hashlib.sha256(platform.machine().encode() + source.read_bytes()).hexdigest()[:20]
    cache = Path.home() / "Library" / "Caches" / "hit-studio" / backend
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    worker = cache / f"matte-{digest}"
    if worker.is_file():
        return worker
    with tempfile.TemporaryDirectory(prefix=".hit-vision-build-", dir=cache) as root:
        staging = Path(root) / "matte"
        media._run([swiftc, "-O", str(source), "-o", str(staging)])
        staging.replace(worker)
    return worker


def setup_backend(backend: str) -> dict:
    if backend == "sam2":
        from . import studio_sam2

        return studio_sam2.setup()
    if backend == "rvm":
        from . import studio_rvm

        studio_rvm._supports_rvm()
        return studio_rvm.setup(_worker("rvm"))
    raise store.HitError("invalid_payload", "setup supports sam2 and rvm")


def _quality(frames: list[dict], *, max_coverage: float = 0.4) -> tuple[dict, list[str]]:
    selected = [frame for frame in frames if frame.get("instance")]
    coverage = [frame["coverage"] for frame in selected]
    temporal = [current["iouFromPrevious"] for previous, current in zip(frames, frames[1:])
                if previous["instance"] and current["instance"]]
    movement = 0.0
    if selected:
        first = selected[0]
        movement = max(math.hypot(frame["centroidX"] - first["centroidX"],
                                  frame["centroidY"] - first["centroidY"])
                       for frame in selected)
    summary = {
        "frames": len(frames),
        "tracked_frames": len(selected),
        "first_frame_found": bool(frames and frames[0]["instance"]),
        "first_frame_coverage": frames[0]["coverage"] if frames else 0,
        "last_frame_found": bool(frames and frames[-1]["instance"]),
        "coverage_min": min(coverage, default=0),
        "coverage_max": max(coverage, default=0),
        "previous_mask_iou_median": statistics.median(temporal) if temporal else None,
        "previous_mask_iou_min": min(temporal, default=None),
        "centroid_displacement_fraction": movement,
    }
    if frames and "largestOtherCoverage" in frames[0]:
        summary["first_frame_largest_other_coverage"] = frames[0]["largestOtherCoverage"]
    reasons = []
    if len(selected) != len(frames):
        reasons.append("The tracker lost or failed to select part of the subject during the shot.")
    if not coverage or min(coverage) < 0.003:
        reasons.append("The selected mask covers less than 0.3% of at least one frame.")
    if coverage and max(coverage) > max_coverage:
        reasons.append(f"The selected mask covers over {max_coverage:.0%} of a frame. Inspect for background spill.")
    if temporal and min(temporal) < 0.45:
        reasons.append("Adjacent predictions changed substantially. Inspect motion, occlusions, and identity.")
    return summary, reasons


def _normalized_source(ffmpeg: str, source: Path, path: Path, index: int, start: float, length: float) -> None:
    graph = ("fps=24,scale='min(iw,1920)':'min(ih,1920)':force_original_aspect_ratio=decrease:"
             "force_divisible_by=2,setsar=1")
    media._run([ffmpeg, "-v", "error", "-nostdin", "-ss", str(start), "-i", str(source), "-t",
                str(length), "-map", f"0:{index}", "-map", "0:a:0?", "-vf", graph, "-pix_fmt",
                "yuv420p", "-c:v", "libx264", "-preset", "medium", "-crf", "17", "-c:a", "aac",
                str(path)])


def _mask_proxy(ffmpeg: str, source: Path, proxy: Path, size: int) -> None:
    media._run([ffmpeg, "-v", "error", "-nostdin", "-i", str(source), "-map", "0:v:0", "-an",
                "-vf", f"scale='min(iw,{size})':'min(ih,{size})':force_original_aspect_ratio=decrease:"
                "force_divisible_by=2,setsar=1", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset",
                "veryfast", "-crf", "15", str(proxy)])


def _matte_input(path: Path, width: int, height: int) -> list[str]:
    return ["-f", "rawvideo", "-pixel_format", "gray", "-video_size", f"{width}x{height}",
            "-framerate", str(FPS), "-i", str(path)]


def _selection_preview(ffmpeg: str, source: Path, matte: list[str], output: Path,
                       width: int, height: int, points: list[tuple[float, float]], labels: list[int]) -> None:
    radius = max(4, min(width, height) // 80)
    side = radius * 2 + 1
    marks = []
    for (x, y), label in zip(points, labels):
        px, py = round(x * (width - 1)), round(y * (height - 1))
        left, top = px - radius, py - radius
        color = "0xFFF075" if label else "0xFF805B"
        marks.append(f"drawbox=x={left - 1}:y={top - 1}:w={side + 2}:h={side + 2}:c=black:t=3")
        marks.append(f"drawbox=x={left}:y={top}:w={side}:h={side}:c={color}:t=1")
        marks.append(f"drawbox=x={px - 1}:y={py - 1}:w=3:h=3:c={color}:t=fill")
    graph = (f"[0:v]scale={width}:{height}[base];[1:v]format=gray,lutyuv=y=val*0.5[alpha];"
             f"color=c=0x2CC9E8:s={width}x{height}:r={FPS}[tint];[tint][alpha]alphamerge[mask];"
             f"[base][mask]overlay,{','.join(marks)}[preview]")
    media._run([ffmpeg, "-v", "error", "-nostdin", "-i", str(source), *matte, "-filter_complex",
                graph, "-map", "[preview]", "-frames:v", "1", "-pix_fmt", "rgb24", "-update", "1", str(output)])


def _occlude(ffmpeg: str, source: Path, matte: list[str], output: Path, title: str) -> None:
    scratch = output.parent
    video = next(stream for stream in media._probe(source)["streams"] if stream["codec_type"] == "video")
    (scratch / "title.txt").write_text(title, encoding="utf-8")
    size = min(0.17, 0.9 / len(title))
    graph = (f"[0:v]split[base][fg];[1:v]format=gray,scale={video['width']}:{video['height']}[mask];"
             f"[base]drawtext=fontfile={FONT}:textfile=title.txt:"
             f"expansion=none:fontsize=w*{size}:fontcolor=0xFFF5E3:x=(w-tw)/2:y=(h-th)*0.4[label];"
             "[mask]gblur=sigma=0.8[alpha];[fg][alpha]alphamerge[foreground];"
             "[label][foreground]overlay=shortest=1,format=yuv420p[video]")
    media._run([ffmpeg, "-v", "error", "-nostdin", "-i", str(source), *matte, "-filter_complex",
                graph, "-map", "[video]", "-map", "0:a:0?", "-c:v", "libx264", "-preset", "medium",
                "-crf", "17", "-c:a", "copy", "-movflags", "+faststart", str(output)],
               cwd=scratch)
    (scratch / "title.txt").unlink()


def _point(x, y) -> tuple[float, float]:
    px, py = media._number(x), media._number(y)
    if px is None or py is None or not 0 <= px <= 1 or not 0 <= py <= 1:
        raise store.HitError("invalid_payload", "point x and y must be between 0 and 1")
    return px, py


def render_matte(source: Path, output_directory: Path, *, start: float = 0, end: float | None = None,
                 x: float = 0.5, y: float = 0.5, title: str | None = None, backend: str = "vision",
                 positive: Sequence[tuple[float, float]] = (), negative: Sequence[tuple[float, float]] = (),
                 lossless: bool = False) -> dict:
    """Generate a 24 fps matte and compose the title when the quality checks pass."""
    entered = perf_counter()
    macos = platform.mac_ver()[0]
    if platform.system() != "Darwin" or not macos or int(macos.split(".")[0]) < 14:
        raise store.HitError("unsupported_platform", "moving mattes require macOS 14 or later")
    source, video, _, duration = clips._source(Path(source))
    start_value = media._number(start)
    end_value = duration if end is None else media._number(end)
    if start_value is None or end_value is None or not 0 <= start_value < end_value <= duration:
        raise store.HitError("invalid_payload", "choose a range within the source duration")
    length = end_value - start_value
    if not 0.25 <= length <= 30:
        raise store.HitError("invalid_payload", "choose a shot between 0.25 and 30 seconds")
    if backend not in {"vision", "sam2", "rvm"}:
        raise store.HitError("invalid_payload", "backend must be vision, sam2 or rvm")
    if backend != "sam2" and (positive or negative):
        raise store.HitError("invalid_payload", "additional prompts require the sam2 backend")
    if backend == "sam2" and length > 6:
        raise store.HitError("invalid_payload", "SAM 2.1 tracks up to 6 seconds per shot")
    if len(positive) + len(negative) > 31:
        raise store.HitError("invalid_payload", "use at most 31 additional prompts")
    px, py = _point(x, y)
    points = [(px, py), *(_point(*pair) for pair in positive), *(_point(*pair) for pair in negative)]
    labels = [1] * (1 + len(positive)) + [0] * len(negative)
    title = " ".join((title or "").split())
    if len(title) > 80 or "\x00" in title:
        raise store.HitError("invalid_payload", "the title must be 80 characters or fewer")
    filters = {"scale", "setsar", "fps"}
    if backend == "rvm":
        filters.add("pad")
    else:
        filters.update({"alphamerge", "color", "drawbox", "format", "lutyuv", "overlay"})
    ffmpeg = media._ffmpeg(filters)
    output = clips._new_directory(Path(output_directory))

    with tempfile.TemporaryDirectory(prefix=".hit-matte-", dir=output.parent) as root:
        scratch = Path(root)
        staging = scratch / "deliverables"
        staging.mkdir()
        full = scratch / "source.mp4"
        proxy = scratch / "proxy.mp4"
        _normalized_source(ffmpeg, source, full, video["index"], start_value, length)
        if backend == "sam2":
            from . import studio_sam2

            _mask_proxy(ffmpeg, full, proxy, 1024)
            studio_sam2.render(proxy, scratch, points, labels, FPS)
        elif backend == "rvm":
            from . import studio_rvm

            studio_rvm.render(ffmpeg, _worker("rvm"), full, scratch)
        else:
            _mask_proxy(ffmpeg, full, proxy, 640)
            binary = _worker()
            media._run([str(binary), str(proxy), str(scratch), str(px), str(py)])
        raw = media._json(scratch / f"{backend}-metrics.json")
        frames = raw["frames"]
        width, height = raw["width"], raw["height"]
        if not frames or width <= 0 or height <= 0:
            raise store.HitError("invalid_media", "the tracker found no frames")
        summary, review = _quality(frames, max_coverage=0.90 if backend == "rvm" else 0.40)
        summary["wall_seconds"] = raw["wallSeconds"]
        summary["median_frame_ms"] = statistics.median(frame["wallMs"] for frame in frames)
        if backend in {"sam2", "rvm"}:
            summary.update(preparation_seconds=raw["prepareSeconds"], peak_rss_bytes=raw["peakRssBytes"])
        if backend == "sam2":
            summary["peak_mlx_bytes"] = raw["peakMlxBytes"]
        matte = _matte_input(scratch / f"{backend}-mask.gray", width, height)
        matte_name = "matte.mkv" if lossless else "matte.mp4"
        metrics_name = "metrics.json"
        encoding = ["-c:v", "ffv1", "-pix_fmt", "gray"] if lossless else [
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "12", "-movflags", "+faststart",
        ]
        media._run([ffmpeg, "-v", "error", "-nostdin", *matte, *encoding, str(staging / matte_name)])
        selection_name = None
        if backend != "rvm":
            selection_name = "selection.png"
            _selection_preview(ffmpeg, full, matte, staging / selection_name, width, height, points, labels)
        occlusion_name = None
        if title and not review:
            compose = media._ffmpeg({"drawtext", "alphamerge", "overlay", "gblur", "scale"})
            occlusion_name = "occlusion.mp4"
            _occlude(compose, full, matte, staging / occlusion_name, title)
        summary["total_seconds"] = perf_counter() - entered
        report = {"source": str(source), "start": start_value, "end": end_value, "fps": FPS, "backend": backend,
                  "seed": {"x": px, "y": py} if backend != "rvm" else None,
                  "width": width, "height": height, "summary": summary,
                  "prompts": [] if backend == "rvm" else [
                      {"x": a, "y": b, "positive": bool(label)} for (a, b), label in zip(points, labels)
                  ],
                  "review_reasons": review, "title": title or None, "frames": frames}
        media._write(staging / metrics_name, json.dumps(report, indent=2))
        clips._save_directory(staging, output)
    return {"backend": backend, "matte": str(output / matte_name), "metrics": str(output / metrics_name),
            "selection_preview": str(output / selection_name) if selection_name else None,
            "occlusion": str(output / occlusion_name) if occlusion_name else None,
            "summary": summary, "review_reasons": review}
