"""Find action and speech in footage and export editable local cuts."""

from __future__ import annotations

import errno
import html
import json
import re
import tempfile
from pathlib import Path

from . import clip_ranking, clip_timeline, ext_media as media, store

COMMANDS = {
    "clip scan": "Find motion candidates and generate a source-frame review",
    "clip speech": "Rank sentence-bounded clips from word timestamps and audio pauses",
    "clip flashes": "Find short picture inserts that abruptly return to the preceding shot",
    "clip candidate": "Review one source range with a pinned local vision model",
    "clip candidate-status": "Check the optional local vision model",
    "clip candidate-setup": "Prepare the optional local vision model and runtime",
    "clip cut": "Render a selected source range and an editable timeline",
}
PTS = re.compile(r"\bn:\s*\d+\s+pts:\s*\S+\s+pts_time:(\S+)")
TILES = 12 * 12


def register(sub, common, account):
    actions = sub.add_parser("clip", help="Find and cut moments in local footage").add_subparsers(
        dest="action", required=True,
    )
    scan = actions.add_parser("scan", parents=[common], help=COMMANDS["clip scan"])
    scan.add_argument("input", type=Path)
    scan.add_argument("--out", type=Path, required=True, help="New directory for review.html and scan.json")
    scan.add_argument("--strategy", choices=("motion", "mixed"), default="motion",
                      help="mixed ranks local action and audio with cut/flash penalties")
    scan.add_argument("--words", type=Path, help="Optional word-timed JSON from hit transcribe")
    scan.add_argument("--rate", type=int, choices=range(1, 31), default=12, metavar="1–30")
    scan.add_argument("--limit", type=int, choices=range(1, 21), default=5, metavar="1–20")
    scan.add_argument("--before", type=float, default=1.5, help="Target setup seconds before a peak")
    scan.add_argument("--after", type=float, default=1.5, help="Target payoff seconds after a peak")

    speech = actions.add_parser("speech", parents=[common], help=COMMANDS["clip speech"])
    speech.add_argument("input", type=Path)
    speech.add_argument("--words", type=Path, required=True)
    speech.add_argument("--out", type=Path, required=True, help="new directory for review.html and scan.json")
    speech.add_argument("--limit", type=int, choices=range(1, 21), default=5, metavar="1–20")

    flashes = actions.add_parser("flashes", parents=[common], help=COMMANDS["clip flashes"])
    flashes.add_argument("input", type=Path)
    flashes.add_argument("--out", type=Path, required=True, help="New directory for exact timestamps and review frames")
    flashes.add_argument("--max-ms", type=int, default=200, help="Longest insert to flag, in milliseconds (1–1000)")

    candidate = actions.add_parser("candidate", parents=[common], help=COMMANDS["clip candidate"])
    candidate.add_argument("input", type=Path, help="Original local source")
    candidate.add_argument("--start", type=float)
    candidate.add_argument("--end", type=float)
    candidate.add_argument("--scan", type=Path, help="scan.json from hit clip scan")
    candidate.add_argument("--candidate", type=int, help="Candidate ID in scan.json")
    candidate.add_argument("--query", required=True, help="One visual event to look for")
    candidate.add_argument("--cache", type=Path)
    candidate.add_argument("--out", type=Path, required=True, help="New directory for candidate.json and contact-sheet.jpg")

    status = actions.add_parser("candidate-status", parents=[common], help=COMMANDS["clip candidate-status"])
    status.add_argument("--cache", type=Path)
    status.add_argument("--verify", action="store_true", help="Recheck the model content hashes")

    setup = actions.add_parser("candidate-setup", parents=[common], help=COMMANDS["clip candidate-setup"])
    setup.add_argument("--cache", type=Path)
    setup.add_argument("--adopt-model", type=Path, help="Verify and reuse an existing model directory")
    setup.add_argument("--offline", action="store_true", help="Use existing model files and the local uv cache")

    cut = actions.add_parser("cut", parents=[common], help=COMMANDS["clip cut"])
    cut.add_argument("input", type=Path, help="original local video file")
    cut.add_argument("--out", type=Path, required=True, help="New directory for the MP4 and timeline")
    cut.add_argument("--start", type=float, required=True)
    cut.add_argument("--end", type=float, required=True)
    cut.add_argument("--fit", choices=("pad", "fill", "source"), default="pad",
                     help="Portrait framing or the original source aspect ratio")
    cut.add_argument("--handles", type=float, default=0, metavar="SECONDS",
                     help="Keep up to this many seconds before and after the selected range")


def _source(path):
    path = media._file(path)
    probe = media._probe(path)
    if media._is_still(probe):
        raise store.HitError("invalid_media", f"{path.name} is a still image. Choose a video file.")
    video, audio = media._streams(probe)
    duration = media._number(probe.get("format", {}).get("duration"))
    if not video or duration is None or duration <= 0:
        raise store.HitError("invalid_media", "a video with a known duration is required")
    return path, video, audio, duration


def _new_directory(path):
    path = path.expanduser()
    if path.exists() or path.is_symlink():
        raise store.HitError("output_exists", f"choose a new output directory: {path}")
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _save_directory(staging, out):
    try:
        staging.rename(out)
    except OSError as exc:
        if exc.errno in (errno.EEXIST, errno.ENOTEMPTY):
            raise store.HitError("output_exists", f"choose a new output directory: {out}") from None
        raise


def _seconds(value):
    seconds = media._number(value)
    if seconds is None or seconds < 0:
        raise store.HitError("invalid_payload", "times must be finite and nonnegative")
    return seconds


def _sample(rate):
    return f"select='isnan(prev_selected_t)+gt(floor(t*{rate}),floor(prev_selected_t*{rate}))'"


def _video_log(ffmpeg, source, stream, graph, output, *, seek=None):
    command = [ffmpeg, "-hide_banner", "-nostats", "-loglevel", "info", "-nostdin"]
    if seek is not None:
        command.extend(["-ss", str(seek), "-copyts", "-start_at_zero"])
    command.extend(["-i", str(source), "-map", f"0:{stream}", "-an",
                    "-vf", graph + ",showinfo", "-fps_mode", "passthrough", *output])
    return media._run(command).stderr


def _timestamps(log):
    return [float(value) for value in PTS.findall(log) if media._number(value) is not None]


def _timestamped_video(ffmpeg, source, stream, graph, output, *, seek=None):
    return _timestamps(_video_log(ffmpeg, source, stream, graph, output, seek=seek))


def _motion_peaks(samples, limit):
    selected = []
    for timestamp, score in sorted(samples, key=lambda pair: (-pair[1], pair[0])):
        if score == 0:
            break
        if all(abs(timestamp - peak) >= 0.65 for peak, _ in selected):
            selected.append((timestamp, score))
            if len(selected) == limit:
                break
    return selected


def _motion(ffmpeg, source, stream, rate, raw, limit):
    graph = (f"scale=192:192:flags=area,format=gray,{_sample(rate)},"
             f"tblend=all_mode=difference,scale=12:12:flags=area")
    log = _video_log(
        ffmpeg, source, stream, clip_ranking.with_scene_edges(graph),
        ["-c:v", "rawvideo", "-threads:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", str(raw)],
    )
    timestamps = _timestamps(log)
    diff = raw.read_bytes()
    if len(diff) != len(timestamps) * TILES:
        raise store.HitError("invalid_media", "FFmpeg returned mismatched motion samples and timestamps")
    # The 95th percentile responds to local action even when most of the frame is still.
    tile_index = int(0.95 * (TILES - 1))
    samples = [(timestamp, sorted(diff[index:index + TILES])[tile_index])
               for index, timestamp in zip(range(0, len(diff), TILES), timestamps)]
    return _motion_peaks(samples, limit), len(samples), clip_ranking.scene_edges(log)


def _evidence(ffmpeg, source, stream, peak, index, directory, *, start, end):
    prefix = f"moment-{index}"
    graph = f"trim=start={start:.9f}:end={end:.9f},{_sample(12)},scale=280:280:force_original_aspect_ratio=decrease"
    times = _timestamped_video(
        ffmpeg, source, stream, graph, ["-frames:v", "9", "-q:v", "4", str(directory / f"{prefix}-%02d.jpg")],
        seek=max(start, peak - 0.34),
    )
    images = sorted(directory.glob(f"{prefix}-*.jpg"))
    return [{"pts": timestamp, "image": frame.name} for timestamp, frame in zip(times, images)]


def _review(directory, source, candidates, label="Motion"):
    rows = []
    for item in candidates:
        images = "".join(
            f'<figure><img src="{frame["image"]}" alt="Source frame at {frame["pts"]:.3f} seconds">'
            f'<figcaption>{frame["pts"]:.3f} s</figcaption></figure>'
            for frame in item["frames"]
        )
        transcript = html.escape(item.get("text") or " ".join(word["word"] for word in item.get("words", [])))
        rows.append(
            f'<section><h2>{item["id"]}. {label} near {item["peak"]:.3f} s</h2>'
            f'<p>Suggested range {item["start"]:.3f}–{item["end"]:.3f} s</p>'
            f'<div class="frames">{images}</div>'
            + (f'<p>{transcript}</p>' if transcript else "") + '</section>'
        )
    content = "".join(rows) or "<p>No candidates found.</p>"
    media._write(directory / "review.html", f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Clip review</title>
<style>
body {{ margin: 2rem auto; padding: 0 1rem; max-width: 72rem; font: 16px system-ui; background: #18191d; color: #f5f2eb; }}
section {{ border-top: 1px solid #49494c; padding: 1rem 0; }}
h2 {{ font-size: 1.15rem; }}
.frames {{ display: grid; grid-template-columns: repeat(auto-fit,minmax(110px,1fr)); gap: .5rem; }}
figure {{ margin: 0; }}
img {{ width: 100%; aspect-ratio: 1; object-fit: contain; background: #101115; }}
figcaption {{ font-size: .85rem; font-variant-numeric: tabular-nums; }}
</style>
<h1>{html.escape(source.name)}</h1><p>{label} candidates and their source frames. Check setup and payoff before cutting.</p>
{content}</html>""")


def scan_file(path, out, words_path=None, rate=12, limit=5, before=1.5, after=1.5, strategy="motion"):
    source, video, audio, duration = _source(path)
    out = _new_directory(out)
    before, after = _seconds(before), _seconds(after)
    if before == after == 0:
        raise store.HitError("invalid_payload", "give the suggested range a nonzero duration")
    words = media._words(media._json(words_path)) if words_path else []
    filters = {"scale", "format", "select", "tblend", "showinfo", "metadata", "split", "nullsink", "trim"}
    if strategy == "mixed" and audio:
        filters.update({"astats", "ametadata", "aresample", "asetnsamples"})
    ffmpeg = media._ffmpeg(filters)
    with tempfile.TemporaryDirectory(prefix=".hit-clip-", dir=out.parent) as scratch:
        staging = Path(scratch) / "review"
        staging.mkdir()
        raw = Path(scratch) / "tiles.gray"
        if strategy == "mixed":
            peaks, count, edges = clip_ranking.rank_candidates(
                ffmpeg, source, video, audio, rate, raw, limit, window_seconds=before + after,
            )
        else:
            motion, count, edges = _motion(ffmpeg, source, video["index"], rate, limit=limit, raw=raw)
            peaks = [{"peak": peak, "score": score} for peak, score in motion]
        edges = [(time, score) for time, score in edges if 0 < time < duration]
        cut_times = [time for time, _ in edges]
        candidates = []
        windows = set()
        for candidate in peaks:
            peak = candidate["peak"]
            start, end = clip_ranking.shot_window(peak, duration, before, after, cut_times)
            window = (round(start, 6), round(end, 6))
            if window[0] >= window[1] or window in windows:
                continue
            windows.add(window)
            index = len(candidates) + 1
            candidates.append({
                **candidate, "id": index, "start": window[0], "end": window[1],
                "frames": _evidence(ffmpeg, source, video["index"], peak, index, staging, start=start, end=end),
                "words": [word for word in words if word["end"] > start and word["start"] < end],
            })
        report = {
            "source": str(source), "duration": duration, "audio": bool(audio),
            "sample_rate": rate, "motion_samples": count, "candidates": candidates,
            "scene_edges": [{"seconds": time, "score": score} for time, score in edges],
        }
        if strategy == "mixed":
            report["strategy"] = strategy
        media._write(staging / "scan.json", json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        _review(staging, source, candidates, "Action or audio" if strategy == "mixed" else "Motion")
        _save_directory(staging, out)
    return {**report, "review": str(out / "review.html"), "manifest": str(out / "scan.json")}


def speech_file(path, out, words_path, limit=5):
    from . import speech_analysis

    source, video, audio, duration = _source(path)
    if not audio:
        raise store.HitError("invalid_media", "speech clipping requires an audio stream")
    words = media._words(media._json(words_path))
    out = _new_directory(out)
    ffmpeg = media._ffmpeg({"scale", "select", "showinfo"})
    report = speech_analysis.scan_speech(source, words, duration, limit=limit)
    with tempfile.TemporaryDirectory(prefix=".hit-clip-", dir=out.parent) as scratch:
        staging = Path(scratch) / "review"
        staging.mkdir()
        for candidate in report["candidates"]:
            peak = (candidate["start"] + candidate["end"]) / 2
            candidate["peak"] = round(peak, 6)
            candidate["frames"] = _evidence(ffmpeg, source, video["index"], peak, candidate["id"], staging)
        media._write(staging / "scan.json", json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        _review(staging, source, report["candidates"], "Speech")
        _save_directory(staging, out)
    return {**report, "review": str(out / "review.html"), "manifest": str(out / "scan.json")}


def validate_cut_range(start, end, handles, *, duration=None):
    # A recipe can defer bounds resolved from earlier steps until rendering.
    start, end, handles = (
        None if value is None and duration is None else _seconds(value)
        for value in (start, end, handles)
    )
    if end is not None and (end <= (start or 0) or duration is not None and end > duration):
        raise store.HitError("invalid_payload", "require 0 <= start < end <= source duration")
    return start, end, handles


def cut_file(path, out, start, end, fit="pad", *, handles=0):
    source, video, audio, duration = _source(path)
    requested_start, requested_end, handles = validate_cut_range(
        start, end, handles, duration=duration,
    )
    start, end = max(0, requested_start - handles), min(duration, requested_end + handles)
    out = _new_directory(out)
    with tempfile.TemporaryDirectory(prefix=".hit-clip-", dir=out.parent) as scratch:
        staging = Path(scratch) / "cut"
        staging.mkdir()
        check = media.render_file(source, staging / "preview.mp4", start=start, end=end, fit=fit)
        clip_timeline.write_timeline(staging / "timeline.mlt", source, start, end, video, audio)
        _save_directory(staging, out)
    check["file"] = str(out / "preview.mp4")
    return {"source": str(source), "start": start, "end": end, "fit": fit, "handles": handles,
            "requested_start": requested_start, "requested_end": requested_end, "preview": check["file"],
            "timeline": str(out / "timeline.mlt"), "check": check}


def run(args):
    if args.command != "clip":
        return None
    try:
        if args.action == "scan":
            data = scan_file(args.input, args.out, args.words, args.rate, args.limit, args.before, args.after,
                             args.strategy)
        elif args.action == "speech":
            data = speech_file(args.input, args.out, args.words, args.limit)
        elif args.action == "flashes":
            from . import clip_flashes

            data = clip_flashes.inspect(args.input, args.out, args.max_ms)
        elif args.action == "candidate":
            from . import clip_candidate

            data = clip_candidate.review(args.input, args.out, args.query, start=args.start, end=args.end,
                                         scan=args.scan, candidate=args.candidate, cache=args.cache)
            return "clip candidate", data, clip_candidate.human
        elif args.action in {"candidate-setup", "candidate-status"}:
            from . import clip_candidate_setup

            if args.action == "candidate-setup":
                data = clip_candidate_setup.setup(args.cache, adopt=args.adopt_model, offline=args.offline)
            else:
                data = clip_candidate_setup.status(args.cache, verify=args.verify)
        else:
            data = cut_file(args.input, args.out, args.start, args.end, args.fit, handles=args.handles)
    except OSError as exc:
        raise store.HitError("io_error", str(exc)) from None
    return "clip " + args.action, data, media.human
