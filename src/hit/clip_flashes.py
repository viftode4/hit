"""Detect one- or multi-frame inserts bounded by two abrupt changes and a return."""

from __future__ import annotations

import html
import json
import tempfile
from collections import deque
from fractions import Fraction
from pathlib import Path

from . import ext_clips as clips, ext_media as media, store

THUMBNAIL_BYTES = 24 * 16 * 3


def distance(a, b):
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


def find_inserts(timestamps, pixels, max_seconds):
    # Retain abrupt entries for just long enough to see the source picture return.
    entries = deque()
    flags = []
    previous = None
    previous_time = None
    count = 0
    for index, row in enumerate(timestamps):
        try:
            pts, time_base = row.split()
            timestamp = float(int(pts) * Fraction(time_base))
        except (ValueError, ZeroDivisionError):
            raise store.HitError("invalid_media", "invalid presentation timestamp from FFmpeg") from None
        current = pixels.read(THUMBNAIL_BYTES)
        if len(current) != THUMBNAIL_BYTES:
            raise store.HitError("invalid_media", "decoded frame and timestamp counts differ")
        while entries and timestamp - entries[0][1] > max_seconds + 1e-6:
            entries.popleft()
        if previous is not None:
            change = distance(previous, current)
            if change >= 20:
                for first, start, before, before_time, entry_change in reversed(entries):
                    return_difference = distance(before, current)
                    if return_difference <= min(12, min(entry_change, change) / 3):
                        flags.append({
                            "start": start, "end": timestamp, "before_time": before_time, "first_frame": first,
                            "return_frame": index, "insert_frames": index - first,
                            "entry_difference": round(entry_change, 2),
                            "exit_difference": round(change, 2),
                            "return_difference": round(return_difference, 2),
                        })
                        break
                entries.append((index, timestamp, previous, previous_time, change))
        previous = current
        previous_time = timestamp
        count += 1
    if not count or pixels.read(1):
        raise store.HitError("invalid_media", "no complete timestamped picture stream")
    return count, flags


def _review(ffmpeg, source, stream, flags, directory):
    # FFmpeg may reset a filter's frame number when a concatenated stream changes
    # colour metadata or geometry. Source timestamps remain continuous across that reset.
    rows = []
    samples = flags[:40]
    sample_times = sorted({item[key] for item in samples for key in ("before_time", "start", "end")})
    if sample_times:
        selector = "+".join(f"lt(abs(t-{t:.12f}),0.0000001)" for t in sample_times)
        media._run([ffmpeg, "-nostdin", "-v", "error", "-xerror", "-copyts", "-start_at_zero", "-i", str(source),
                    "-map", f"0:{stream}", "-an", "-vf",
                    f"select='{selector}',scale=280:280:force_original_aspect_ratio=decrease",
                    "-fps_mode", "passthrough", "-q:v", "3", str(directory / "sample-%04d.jpg")])
    files = sorted(directory.glob("sample-*.jpg"))
    if len(files) != len(sample_times):
        raise store.HitError("invalid_media", "could not extract the flagged source frames")
    images = dict(zip(sample_times, files))
    for item in samples:
        item["pictures"] = {key: images[t].name for key, t in (
            ("before", item["before_time"]), ("insert", item["start"]), ("return", item["end"]),
        )}
        pictures = "".join(f'<figure><img src="{file}" alt="{role} frame"><figcaption>{role}</figcaption></figure>'
                           for role, file in item["pictures"].items())
        rows.append(f'<section><h2>{item["start"]:.3f} to {item["end"]:.3f} s'
                    f' · {item["insert_frames"]} frame(s)</h2><div>{pictures}</div></section>')
    label = f"{len(flags)} short returns found. Showing {len(samples)}."
    media._write(directory / "review.html", (
        '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>Short picture inserts</title><style>body{font:16px system-ui;margin:3vw}div{display:flex;gap:1em}'
        'figure{margin:0;min-width:0}img{max-width:100%;height:auto}</style>'
        f'<h1>{html.escape(source.name)}</h1><p>{label} Review whether each change is intentional.</p>'
        + "".join(rows) + "</html>"
    ))


def inspect(path: Path, out: Path, max_ms: int):
    if not 1 <= max_ms <= 1000:
        raise store.HitError("invalid_payload", "--max-ms must be 1 to 1000")
    source, video, _, _ = clips._source(path)
    out = clips._new_directory(out)
    ffmpeg = media._ffmpeg({"scale", "format", "select"})
    with tempfile.TemporaryDirectory(prefix=".hit-flashes-", dir=out.parent) as scratch:
        scratch = Path(scratch)
        directory = scratch / "review"
        directory.mkdir()
        timestamps, pixels = scratch / "timestamps", scratch / "rgb"
        media._run([ffmpeg, "-nostdin", "-v", "error", "-xerror", "-copyts", "-start_at_zero",
                    "-i", str(source), "-map", f'0:{video["index"]}', "-an",
                    "-vf", "scale=24:16:flags=area,format=rgb24", "-fps_mode", "passthrough",
                    "-enc_time_base", "filter", "-threads:v", "1", "-c:v", "rawvideo",
                    "-stats_mux_pre", str(timestamps), "-stats_mux_pre_fmt", "{pts} {tb}",
                    "-f", "rawvideo", str(pixels)])
        with timestamps.open() as times, pixels.open("rb") as rgb:
            count, flags = find_inserts(times, rgb, max_ms / 1000)
        _review(ffmpeg, source, video["index"], flags, directory)
        report = {"source": str(source), "frames": count, "max_ms": max_ms, "flags": flags,
                  "review": str(out / "review.html"), "report": str(out / "flashes.json")}
        media._write(directory / "flashes.json", json.dumps(report, indent=2) + "\n")
        clips._save_directory(directory, out)
    return report
