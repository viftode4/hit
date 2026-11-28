"""Review one bounded clip nominee using timestamped local visual evidence."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from . import clip_candidate_setup as setup, ext_clips, ext_media as media, media_lock, store

WORKER = Path(__file__).with_name("clip_candidate_worker.py")
SAMPLE_RATE = 8
TESTED_SECONDS = (2.0, 7.5)
PTS_US = re.compile(r"\bn:\s*\d+\s+pts:\s*(-?\d+)\s+pts_time:")


def validate_request(query, start=None, end=None) -> str:
    if not isinstance(query, str) or not query.strip() or len(query.strip()) > 500 or "\0" in query:
        raise store.HitError("invalid_payload", "Supply a visual query with 1–500 characters.")
    if start is None and end is None:
        return query.strip()
    if any(type(value) not in (int, float) or media._number(value) is None for value in (start, end)):
        raise store.HitError("invalid_payload", "Supply both finite candidate start and end times.")
    if start < 0 or not 0.5 <= end - start <= 10:
        raise store.HitError("invalid_payload", "Use an ordered nonnegative range of 0.5–10 seconds.")
    return query.strip()


def _nominee(source: Path, scan: Path, candidate: int) -> tuple:
    scan = media._file(scan)
    body = media._json(scan)
    manifest_source = body.get("source")
    rows = body.get("candidates")
    if (not isinstance(manifest_source, str) or "\0" in manifest_source
            or (scan.parent / Path(manifest_source).expanduser()).resolve() != source.resolve()):
        raise store.HitError("invalid_payload", "The selected scan belongs to a different source.")
    if not isinstance(rows, list):
        raise store.HitError("invalid_payload", "Use the scan.json emitted by hit clip scan.")
    found = [item for item in rows if isinstance(item, dict) and type(item.get("id")) is int and item["id"] == candidate]
    if len(found) != 1:
        raise store.HitError("invalid_payload", "The requested candidate ID does not occur exactly once in the scan.")
    return found[0].get("start"), found[0].get("end")


def _frames(source: Path, stream: int, start: float, end: float, directory: Path) -> list[dict]:
    ffmpeg = media._tool("ffmpeg")
    start, end = float(start), float(end)
    # Select one actual decoded frame in each occupied 1/8 s bucket on the source timeline.
    bucket = f"floor((t-{start:.9f})*{SAMPLE_RATE})"
    last = f"floor((prev_selected_t-{start:.9f})*{SAMPLE_RATE})"
    selector = (f"gte(t,{start:.9f})*lt(t,{end:.9f})*"
                f"(isnan(prev_selected_t)+gt({bucket},{last}))")
    graph = (f"select='{selector}',settb=1/1000000,showinfo,"
             "scale=224:224:force_original_aspect_ratio=decrease:reset_sar=1")
    log = media._run([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "info", "-nostats",
                      "-copyts", "-start_at_zero", "-ss", f"{start:.9f}",
                      "-t", f"{end - start:.9f}", "-i", str(source), "-map", f"0:{stream}",
                      "-an", "-vf", graph, "-fps_mode", "passthrough", "-threads:v", "1",
                      str(directory / "frame-%03d.png")]).stderr
    times = [int(value) / 1_000_000 for value in PTS_US.findall(log)]
    if (len(times) < 2 or len(times) != len(list(directory.glob("frame-*.png")))
            or any(not start - 0.000001 <= timestamp < end + 0.000001 for timestamp in times)
            or any(right <= left for left, right in zip(times, times[1:]))):
        raise store.HitError("invalid_media", "The candidate did not yield ordered source frames at the requested range.")
    return [{"frame": index, "seconds": value} for index, value in enumerate(times, 1)]


def _response(raw: str, samples: list[dict]) -> dict:
    empty = {"status": "abstained", "start": None, "end": None,
             "start_frame": None, "end_frame": None, "touches_sample_boundary": False}
    try:
        reply = json.loads(raw)
    except (ValueError, TypeError):
        reply = None
    if (not isinstance(reply, dict) or set(reply) - {"match", "start_frame", "end_frame", "note"}
            or not {"match", "start_frame", "end_frame"} <= reply.keys()):
        return {**empty, "reason": "invalid_model_response"}
    left, right = reply["start_frame"], reply["end_frame"]
    note = reply.get("note")
    note = note.strip()[:500] if isinstance(note, str) else None
    if reply["match"] is False and left is None and right is None:
        return {**empty, "reason": "model_abstained", "note": note}
    if (reply["match"] is not True or type(left) is not int or type(right) is not int
            or not 1 <= left < right <= len(samples)):
        return {**empty, "reason": "invalid_frame_ids", "note": note}
    return {"status": "accepted", "start_frame": left, "end_frame": right,
            "start": samples[left - 1]["seconds"], "end": samples[right - 1]["seconds"],
            "touches_sample_boundary": left == 1 or right == len(samples), "note": note, "reason": None}


def _identity(source):
    found = source.stat()
    return found.st_dev, found.st_ino, found.st_size, found.st_mtime_ns, found.st_ctime_ns


def _worker(runtime, args):
    environment = dict(os.environ, HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                       HF_HUB_DISABLE_TELEMETRY="1", DO_NOT_TRACK="1")
    try:
        media._run([runtime, "-I", str(WORKER), *map(str, args)], env=environment,
                   stdin=subprocess.DEVNULL, timeout=180)
    except subprocess.TimeoutExpired:
        raise store.HitError("candidate_timeout", "The bounded candidate worker did not finish within three minutes.") from None


def review(source, out, query, *, start=None, end=None, scan=None, candidate=None, cache=None):
    token = media.LOCAL_PROTOCOLS.set(True)
    try:
        source, stream, _, duration = ext_clips._source(source)
        nominated = scan is not None or candidate is not None
        explicit = start is not None or end is not None
        if (nominated == explicit or (nominated and (scan is None or candidate is None))
                or (explicit and (start is None or end is None))):
            raise store.HitError("invalid_payload", "Supply --start and --end, or --scan and --candidate.")
        if nominated:
            start, end = _nominee(source, scan, candidate)
        if start is None or end is None:
            raise store.HitError("invalid_payload", "The scan nominee has no complete range.")
        query = validate_request(query, start, end)
        if end > duration + 0.000001:
            raise store.HitError("invalid_payload", "The candidate end exceeds source duration.")
        runtime = setup.status(cache)
        if not runtime["supported"]:
            raise store.HitError("unsupported_platform", "The candidate reviewer requires Apple Silicon macOS.")
        if not runtime["ready"]:
            raise store.HitError("needs_setup", "Candidate review requires a verified local model. Run hit clip candidate-setup.")
        out = ext_clips._new_directory(out)
        original = _identity(source)
        with source.open("rb") as stream_file:
            source_hash = hashlib.file_digest(stream_file, "sha256").hexdigest()
        with tempfile.TemporaryDirectory(prefix=".hit-candidate-", dir=out.parent) as directory:
            work = Path(directory)
            stage = work / "review"
            stage.mkdir()
            samples = _frames(source, stream["index"], start, end, work)
            timestamps = work / "frames.json"
            timestamps.write_text(json.dumps(samples))
            sheet = stage / "contact-sheet.jpg"
            _worker(runtime["runtime"], ["sheet", work, timestamps, sheet])
            answer = work / "answer.json"
            with media_lock.hold("Hit visual candidate review"):
                _worker(runtime["runtime"], ["infer", runtime["model_path"], sheet, query, answer])
            inference = media._json(answer)
            raw = inference.pop("text", None)
            if not isinstance(raw, str):
                raise store.HitError("candidate_inference", "The candidate worker returned no response.")
            if _identity(source) != original or not setup.status(cache)["ready"]:
                raise store.HitError("input_changed", "The source or verified model changed during candidate review.")
            result = {
                "version": 1, "source": str(source), "source_sha256": source_hash, "source_duration": duration,
                "file": str(out / "candidate.json"), "sheet": str(out / sheet.name),
                "input_start": start, "input_end": end, "query": query,
                "scan": str(media._file(scan)) if nominated else None, "candidate_id": candidate,
                "method": "timestamped_contact_sheet", "sample_rate": SAMPLE_RATE, "observed_frames": samples,
                "outside_tested_bounds": not TESTED_SECONDS[0] <= end - start <= TESTED_SECONDS[1],
                "tested_duration_seconds": list(TESTED_SECONDS),
                "model": {"repo": runtime["model_repo"], "revision": runtime["model_revision"],
                          "runtime": runtime["requirements"], "license": runtime["model_license"]},
                "model_response": raw, "inference": inference,
                "review_required": True, **_response(raw, samples),
            }
            (stage / "candidate.json").write_text(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
            ext_clips._save_directory(stage, out)
            return result
    finally:
        media.LOCAL_PROTOCOLS.reset(token)


def human(data):
    if "status" not in data:
        return media.human(data)
    span = f"{data['start']:.3f}–{data['end']:.3f} s" if data["status"] == "accepted" else data["reason"]
    return (f"Candidate {data['status']} · {span}\n{data['sheet']}\n{data['file']}\n"
            "Review the original source range before cutting.")
