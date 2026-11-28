"""Review a finished video against its measured picture, sound and Reel checks."""

from __future__ import annotations

from bisect import bisect_left
import html
import json
import math
import re
import tempfile
from pathlib import Path

from . import clip_ranking, ext_clips as clips, ext_media as media, store

COMMANDS = {"review": "Inspect a video's export, timestamped frames, cuts and audio levels"}
_SCENE_THRESHOLD = 0.28
_CUT_MARGIN = 0.15
_MAX_REGULAR = 30
_MAX_CUTS = 20
_MAX_AUDIO_WINDOWS = 240
_LOUDNESS = re.compile(r'\{\s*"input_i"\s*:[^}]+\}')
_BLACK_EVENT = re.compile(r"lavfi\.black_(start|end)=(\S+)")
_FREEZE_EVENT = re.compile(r"lavfi\.freezedetect\.freeze_(start|end):\s*(\S+)")
_BLACK_SECONDS = 0.25
_FREEZE_SECONDS = 1.0
_TARGET_LUFS = -14.0
_QUIET_MARGIN = 4.0
_PREVIEW_WIDTH = 360
_PREVIEW_MAX_WIDTH = 1080
_PREVIEW_MAX_HEIGHT = 3840
_FONT = Path("/System/Library/Fonts/Helvetica.ttc")


def register(sub, common, account):
    parser = sub.add_parser("review", parents=[common], help=COMMANDS["review"])
    parser.add_argument("input", type=Path)
    parser.add_argument("--out", type=Path, required=True, help="New directory for the sheet and JSON reports")
    parser.add_argument("--every", type=float, default=1.0, help="Regular sample interval in seconds (default 1)")
    parser.add_argument("--max-cuts", type=int, default=8, metavar="0–20",
                        help="Maximum cut neighborhoods on the sheet (default 8)")
    parser.add_argument("--target-lufs", type=float, default=_TARGET_LUFS,
                        help="Integrated loudness reference for review notes (default -14 LUFS)")
    parser.add_argument("--quiet-margin", type=float, default=_QUIET_MARGIN, metavar="LU",
                        help="Flag tracks this far below the loudness reference (default 4 LU)")
    parser.add_argument("--preview-crop", metavar="WIDTH:HEIGHT:X:Y",
                        help="Add a crop simulation in display-oriented source pixels")
    parser.add_argument("--preview-width", type=int, metavar="PX",
                        help="Width of the crop preview images (default 360)")


def _measure(ffmpeg, source, stream, graph, medium):
    command = [ffmpeg, "-hide_banner", "-nostats", "-v", "info", "-nostdin", "-xerror",
               "-err_detect", "explode", "-i", str(source), "-map", f"0:{stream}",
               f"-{medium}f", graph]
    if medium == "v":
        command += ["-fps_mode", "passthrough"]
    return media._run(command + ["-f", "null", "-"]).stderr


def _scene_cuts(log, limit, duration):
    cuts = [(time, score) for time, score in clip_ranking._samples(
        log, "[Parsed_metadata", "lavfi.scene_score="
    ) if 0 < time < duration]
    total = len(cuts)
    if 0 < limit < total:
        # Keep coverage across the sequence even when one montage contains most of the strongest cuts.
        cuts = [max(cuts[index * total // limit:(index + 1) * total // limit],
                    key=lambda cut: (cut[1], -cut[0])) for index in range(limit)]
    return total, [{"seconds": time, "score": score} for time, score in cuts[:limit]]


def _spans(log, events, duration):
    spans = []
    start = None
    for edge, value in events.findall(log):
        time = media._number(value)
        if time is None:
            continue
        time = round(max(0, min(duration, time)), 6)
        if edge == "start":
            # A filter can reset at a mid-clip resolution change.
            if start is not None and start < time:
                spans.append({"start_seconds": start, "end_seconds": time})
            start = time
        elif start is not None and start < time:
            spans.append({"start_seconds": start, "end_seconds": time})
            start = None
    if start is not None and start < duration:
        spans.append({"start_seconds": start, "end_seconds": round(duration, 6)})
    return spans


def _picture(log, duration, first_pts):
    black = _spans(log, _BLACK_EVENT, duration)
    freeze = _spans(log, _FREEZE_EVENT, duration)
    first_black = bool(black and abs(black[0]["start_seconds"] - first_pts) <= 0.001)
    return {
        "first_frame_black": first_black,
        "black_spans": [row for row in black if row["end_seconds"] - row["start_seconds"] >= _BLACK_SECONDS],
        "freeze_spans": freeze,
    }


def _notes(picture, audio, target, quiet_margin):
    status = audio["status"]
    loudness = audio["integrated_lufs"]
    true_peak = audio["true_peak_dbtp"]
    peak = audio["peak_dbfs"]
    warnings = []

    def add(code, message, **metrics):
        warnings.append({"code": code, "message": message, **metrics})

    if status == "no_stream":
        add("audio_missing", "The video has no audio stream.")
    elif status == "silent":
        add("audio_silent", "The audio stream is digitally silent.")
    elif status == "below_measurement_gate":
        add("audio_below_gate", "Audio is present but below the integrated loudness measurement gate.")
    elif loudness is not None and loudness < target - quiet_margin:
        add("audio_quiet", f"The mix measures {loudness:.2f} LUFS, {target - loudness:.1f} LU below the review target.")

    if (true_peak is not None and true_peak >= 0) or (peak is not None and peak >= 0):
        add("audio_clipping_risk", "Audio reaches or exceeds full scale. Listen for clipping.",
            peak_dbfs=peak, true_peak_dbtp=true_peak,
            windows=[row for row in audio["windows"] if row["peak_dbfs"] is not None and row["peak_dbfs"] >= 0])
    if picture["first_frame_black"]:
        add("first_frame_black", "The first decoded frame appears black.")
    for key, code, label in (("black_spans", "black_span", "Near-black picture"),
                             ("freeze_spans", "freeze_span", "Nearly static picture")):
        for row in picture[key]:
            add(code, f"{label} from {row['start_seconds']:.2f} to {row['end_seconds']:.2f} s.", **row)
    return warnings


def _audio(ffmpeg, source, stream, duration):
    if not stream:
        return {"status": "no_stream", "integrated_lufs": None, "true_peak_dbtp": None,
                "peak_dbfs": None, "windows": []}
    window = max(1, math.ceil(duration / _MAX_AUDIO_WINDOWS))
    graph = (
        f"aresample=48000,asetnsamples=n={48000 * window}:p=0,"
        "astats=metadata=1:reset=1:measure_perchannel=none:measure_overall=Peak_level+RMS_level,"
        "ametadata=mode=print:key=lavfi.astats.Overall.Peak_level,"
        "ametadata=mode=print:key=lavfi.astats.Overall.RMS_level,loudnorm=print_format=json"
    )
    try:
        log = _measure(ffmpeg, source, stream["index"], graph, "a")
    except store.HitError as exc:
        return {"status": "decode_error", "error": str(exc), "integrated_lufs": None,
                "true_peak_dbtp": None, "peak_dbfs": None, "windows": []}

    def levels(metric):
        return dict(clip_ranking._samples(log, "[Parsed_ametadata", f"lavfi.astats.Overall.{metric}=",
                                          floor=-math.inf))

    peaks, rms = levels("Peak_level"), levels("RMS_level")
    measured_duration = media._number(stream.get("duration"))
    audio_end = min(duration, min(peaks, default=0) + measured_duration) if measured_duration else duration
    windows = [{"start_seconds": time, "end_seconds": round(min(time + window, audio_end), 6),
                "peak_dbfs": media._number(value), "rms_dbfs": media._number(rms.get(time))}
               for time, value in peaks.items() if time < audio_end]
    stats = _LOUDNESS.search(log)
    stats = json.loads(stats[0]) if stats else {}
    peak = media._number(max(peaks.values(), default=-math.inf))
    status = "measured" if peaks else "no_samples"
    integrated = media._number(stats.get("input_i"))
    if peaks and peak is None:
        status, integrated = "silent", None
    elif status == "measured" and integrated is None:
        status = "below_measurement_gate" if stats else "measurement_unavailable"
    return {"status": status, "stream_index": stream["index"], "sample_rate": media._number(stream.get("sample_rate")),
            "channels": stream.get("channels"), "integrated_lufs": integrated,
            "true_peak_dbtp": media._number(stats.get("input_tp")), "peak_dbfs": peak,
            "window_seconds": window, "windows": windows}


def _frame_requests(duration, fps, every, cuts):
    interval = max(every, duration / _MAX_REGULAR)
    end = max(0, duration - max(0.05, 1 / fps))
    requests = [(0.0, {"kind": "start"}), (end, {"kind": "end"})]
    requests.extend((index * interval, {"kind": "regular"})
                    for index in range(1, math.ceil(end / interval)) if index * interval < end)
    for cut in cuts:
        timestamp = cut["seconds"]
        for offset, kind in ((-_CUT_MARGIN, "cut_before"), (0, "cut"), (_CUT_MARGIN, "cut_after")):
            requests.append((max(0, min(end, timestamp + offset)),
                             {"kind": kind, "cut_seconds": timestamp}))
    return interval, sorted(requests, key=lambda request: request[0])


def _frames(ffmpeg, source, stream, requests, staging, preview=None):
    # FFmpeg publishes rounded showinfo timestamps. Allow a small tolerance when selecting a reported cut.
    targets = sorted({max(0, round(time - 0.00005, 6)) for time, _ in requests})
    terms = [f"gte(t,{time:.6f})*if(isnan(prev_selected_t),1,lt(prev_selected_t,{time:.6f}))"
             for time in targets]
    folder = staging / "frames"
    folder.mkdir()
    select = f"select='{' + '.join(terms)}'"
    graph = (f"{select},scale=320:320:force_original_aspect_ratio=decrease,"
             "pad=320:320:(ow-iw)/2:(oh-ih)/2:color=0x0e1116")
    timestamps = clips._timestamped_video(
        ffmpeg, source, stream, graph, ["-q:v", "4", str(folder / "%03d.jpg")],
    )
    images = sorted(folder.glob("*.jpg"))
    if not timestamps or len(timestamps) != len(images):
        raise store.HitError("invalid_media", "FFmpeg returned mismatched review frames and timestamps")
    samples = [{"seconds": pts, "image": f"frames/{image.name}", "reasons": []}
               for pts, image in zip(timestamps, images)]
    if preview:
        crops = staging / "crop-preview"
        crops.mkdir()
        rectangle = ":".join(str(preview[key]) for key in ("width", "height", "x", "y"))
        crop_graph = f"{select},crop={rectangle}:exact=1,scale={preview['image_width']}:-1,setsar=1"
        crop_times = clips._timestamped_video(
            ffmpeg, source, stream, crop_graph, ["-q:v", "4", str(crops / "%03d.jpg")],
        )
        crop_images = sorted(crops.glob("*.jpg"))
        if crop_times != timestamps or len(crop_images) != len(samples):
            raise store.HitError("invalid_media", "Crop preview frames did not match the review timestamps")
        for sample, image in zip(samples, crop_images):
            sample["crop_preview"] = f"crop-preview/{image.name}"
    missed = []
    for target, reason in requests:
        index = bisect_left(timestamps, max(0, target - 0.00006))
        item = {"requested_seconds": round(target, 6), **reason}
        if index < len(samples):
            samples[index]["reasons"].append(item)
        else:
            missed.append(item)
    return samples, missed


def _label(text, x, y, size=15, *, enable=None, color="0xe9eef4"):
    font = f"fontfile={_FONT}:" if _FONT.is_file() else "font=Sans:"
    label = f"drawtext={font}text='{text}':expansion=none:x={x}:y={y}:fontsize={size}:fontcolor={color}"
    return label + f":enable='{enable}'" if enable else label


def _loudness_strip(width, duration, audio):
    left, plot_width = 61, width - 86
    top, bottom = 56, 114

    def height(db):
        return round((max(-60, min(0, db)) + 60) / 60 * (bottom - top))

    def box(x, y, w, h, color):
        return f"drawbox=x={x}:y={y}:w={w}:h={h}:color={color}:t=fill"

    loudness, peak = audio["integrated_lufs"], audio["true_peak_dbtp"]
    integrated = f"{loudness:.1f} LUFS integrated" if loudness is not None else "Integrated loudness unavailable"
    true_peak = f"   {peak:.1f} dBTP" if peak is not None else ""
    graph = [f"color=c=0x17202b:s={width}x150", _label("Audio levels", 16, 9, 19),
             _label(integrated + true_peak, 155, 12),
             _label("Window levels in dBFS", left, 33, 13, color="0xbac8d7"),
             _label("RMS", 225, 33, 13, color="0x64acd2"),
             _label("Peak", 270, 33, 13, color="0xeee0a0")]
    for db in (0, -20, -40, -60):
        y = bottom - height(db)
        graph.extend((box(left, y, plot_width, 1, "0x41566f"), _label(str(db), 21, y - 7, 13)))
    for row in audio["windows"]:
        rms, peak = row["rms_dbfs"], row["peak_dbfs"]
        x = left + round(max(0, row["start_seconds"]) / duration * plot_width)
        end = left + round(min(duration, row["end_seconds"]) / duration * plot_width)
        bar_width = max(1, end - x - 1)
        if rms is not None:
            h = max(1, height(rms))
            graph.append(box(x, bottom - h, bar_width, h, "0x64acd2"))
        if peak is not None:
            color = "0xff7d78" if peak >= 0 else "0xeee0a0"
            graph.append(box(x, bottom - height(peak), bar_width, 2, color))
    if not audio["windows"] or audio["status"] == "silent":
        status = "digitally silent" if audio["status"] == "silent" else audio["status"].replace("_", " ")
        graph.append(_label(status, left + 16, 75, 15))
    for step in range(5):
        ratio = step / 4
        x = left + round(ratio * plot_width)
        graph.extend((box(min(x, left + plot_width - 1), bottom, 1, 6, "0xa9b9ca"),
                      _label(f"{duration * ratio:.1f} s", min(x, width - 62), 125, 13)))
    return ",".join([*graph, "format=yuv444p"])


def _contact_sheet(ffmpeg, result, staging):
    samples = result["samples"]
    columns, thumb, padding, margin = 5, 224, 6, 8
    width = columns * thumb + (columns - 1) * padding + 2 * margin
    rows = math.ceil(len(samples) / columns)
    labels = []
    for index, sample in enumerate(samples):
        reasons = list(dict.fromkeys(item["kind"].replace("_", " ") for item in sample["reasons"]))
        if index == 0 and result["picture"]["first_frame_black"]:
            reasons.insert(0, "black")
        timestamp = f"{sample['seconds']:.3f} s"
        labels.append(_label("  ".join([timestamp, *reasons[:3]]), 7, thumb + 4, 14, enable=f"eq(n,{index})"))
    tile = (f"tile=layout={columns}x{rows}:nb_frames={len(samples)}:padding={padding}:"
            f"margin={margin}:color=0x10151b")
    frames_graph = ",".join([f"[0:v]scale={thumb}:{thumb}", f"pad=iw:{thumb + 24}:0:0:color=0x17202b",
                             *labels, tile, "setsar=1", "format=yuv444p"])
    sound_graph = _loudness_strip(width, result["export"]["seconds"], result["audio"])
    graph = f"{frames_graph}[frames];{sound_graph}[sound];[frames][sound]vstack=shortest=1[contact]"
    media._run([ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-framerate", "1", "-i",
                str(staging / "frames" / "%03d.jpg"), "-filter_complex", graph, "-map", "[contact]",
                "-frames:v", "1", "-q:v", "3", "-update", "1", str(staging / "contact.jpg")])


def _sheet(source, result):
    def figure(frame, image_key="image"):
        reasons = ", ".join(item["kind"].replace("_", " ") for item in frame["reasons"])
        return (f'<figure><img src="{frame[image_key]}" alt="Frame at {frame["seconds"]:.3f} s">'
                f'<figcaption>{frame["seconds"]:.3f} s <span>{reasons}</span></figcaption></figure>')

    def db(value):
        return "–" if value is None else f"{value:.1f}"

    audio, export = result["audio"], result["export"]
    export_rows = "".join(f"<li>{name.replace('_', ' ')} {'pass' if ok else 'needs attention'}</li>"
                          for name, ok in export["checks"].items())
    warnings = "".join(f"<li>{html.escape(warning)}</li>" for warning in export["warnings"])
    advisories = "".join(f"<li>{html.escape(row['message'])}</li>" for row in result["warnings"])
    crop_section = ""
    preview = result.get("crop_preview")
    if preview and result["samples"]:
        crop_frames = "".join(figure(frame, "crop_preview") for frame in result["samples"])
        crop_section = (
            '<h2>Crop simulation</h2>'
            f"<p>{preview['width']} × {preview['height']} at ({preview['x']}, {preview['y']})"
            f" · {preview['image_width']} px preview</p>"
            f'<div class="crops" style="--crop-width: {preview["image_width"]}px">{crop_frames}</div>'
        )
    contact = '<a href="contact.jpg">Contact JPG</a> · ' if result["contact_sheet"] else ""
    windows = "".join(
        f'<tr><td>{row["start_seconds"]:.3f}–{row["end_seconds"]:.3f}</td>'
        f'<td>{db(row["rms_dbfs"])}</td><td>{db(row["peak_dbfs"])}</td></tr>'
        for row in audio["windows"]
    )
    errors = [result["decode"].get("video_error"), audio.get("error")]
    errors_html = "".join(f"<li>{html.escape(error)}</li>" for error in errors if error)
    return f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(source.name)} video review</title>
<style>
body {{ max-width: 76rem; margin: 2rem auto; padding: 0 1rem; font: 16px system-ui; color: #eef0f3; background: #15171b; }}
a {{ color: #9ac9ff; }} li {{ margin: .3rem 0; }}
.frames {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(165px, 1fr)); gap: .7rem; }}
figure {{ margin: 0; background: #22252c; border-radius: .25rem; overflow: hidden; }}
img {{ display: block; width: 100%; aspect-ratio: 1; object-fit: contain; background: #0e1014; }}
.crops {{ display: flex; flex-wrap: wrap; gap: .7rem; }}
.crops figure {{ width: min(100%, var(--crop-width)); }}
.crops img {{ aspect-ratio: auto; }}
figcaption {{ padding: .5rem; font-variant-numeric: tabular-nums; }}
figcaption span {{ display: block; color: #b5bac6; font-size: .85rem; }}
table {{ border-collapse: collapse; }} th, td {{ padding: .25rem 1rem .25rem 0; text-align: left; }}
</style>
<h1>{html.escape(source.name)}</h1>
<p>{export['width']} × {export['height']} · {export['seconds']} s · {'Passes' if result['ok'] else 'Review'} export check</p>
<p>{contact}<a href="report.json">Measurement JSON</a> · <a href="agent-notes.json">Reviewer notes</a></p>
{f"<ul>{errors_html}</ul>" if errors_html else ""}
{f"<h2>Review notes</h2><ul>{advisories}</ul>" if advisories else ""}
<h2>Frames</h2>
<p>{result['cuts_reviewed']} sampled cut neighborhoods across {result['cuts_detected']} detected changes.</p>
<div class="frames">{''.join(map(figure, result['samples']))}</div>
{crop_section}
<h2>Audio</h2>
<p>{audio['status'].replace('_', ' ')} · {db(audio['integrated_lufs'])} LUFS integrated · {db(audio['true_peak_dbtp'])} dBTP</p>
<table><thead><tr><th>Seconds</th><th>RMS dBFS</th><th>Peak dBFS</th></tr></thead><tbody>{windows}</tbody></table>
<h2>Reel export measurements</h2>
<ul>{export_rows}{warnings}</ul>
</html>
"""


def validate_options(every: float, max_cuts: int, target_lufs: float, quiet_margin: float) -> None:
    if media._number(every) is None or every <= 0:
        raise store.HitError("invalid_payload", "review interval must be positive and finite")
    if not 0 <= max_cuts <= _MAX_CUTS:
        raise store.HitError("invalid_payload", f"review cut limit must be between 0 and {_MAX_CUTS}")
    if media._number(target_lufs) is None or not -70 <= target_lufs <= 0:
        raise store.HitError("invalid_payload", "review target loudness must be between -70 and 0 LUFS")
    if media._number(quiet_margin) is None or quiet_margin < 0:
        raise store.HitError("invalid_payload", "review quiet margin must be finite and nonnegative")


def _preview(crop, image_width, video):
    if crop is None:
        if image_width is not None:
            raise store.HitError("invalid_payload", "--preview-width requires --preview-crop")
        return None
    if not re.fullmatch(r"[0-9]{1,9}(?::[0-9]{1,9}){3}", crop):
        raise store.HitError("invalid_payload", "--preview-crop must be WIDTH:HEIGHT:X:Y in pixels")
    width, height, x, y = map(int, crop.split(":"))
    source_width, source_height = video.get("width", 0), video.get("height", 0)
    rotation = next((side["rotation"] for side in video.get("side_data_list", []) if "rotation" in side),
                    video.get("tags", {}).get("rotate"))
    if (media._number(rotation) or 0) % 180 == 90:
        source_width, source_height = source_height, source_width
    if not width or not height or x + width > source_width or y + height > source_height:
        raise store.HitError(
            "invalid_payload", f"Preview crop must fit within the {source_width}×{source_height} video frame"
        )
    image_width = _PREVIEW_WIDTH if image_width is None else image_width
    if not 1 <= image_width <= _PREVIEW_MAX_WIDTH:
        raise store.HitError("invalid_payload", f"Preview width must be 1–{_PREVIEW_MAX_WIDTH} pixels")
    if not 1 <= round(image_width * height / width) <= _PREVIEW_MAX_HEIGHT:
        raise store.HitError("invalid_payload", f"Preview image height must be 1–{_PREVIEW_MAX_HEIGHT} pixels")
    return {"width": width, "height": height, "x": x, "y": y, "image_width": image_width}


def review_file(path: Path, out: Path, every: float = 1.0, max_cuts: int = 8, *,
                target_lufs: float = _TARGET_LUFS, quiet_margin: float = _QUIET_MARGIN,
                preview_crop: str | None = None, preview_width: int | None = None) -> dict:
    validate_options(every, max_cuts, target_lufs, quiet_margin)
    source = media._file(path)
    probe = media._probe(source)
    if media._is_still(probe):
        raise store.HitError("invalid_media", "Choose a video source for a motion and audio review.")
    video, audio = media._streams(probe)
    export = media.check_file(source, probe=probe)
    duration = export["seconds"]
    if not video or duration is None or duration <= 0:
        raise store.HitError("invalid_media", "a video with known duration is required")
    preview = _preview(preview_crop, preview_width, video)
    frame_duration = media._number(video.get("duration")) or duration
    out = clips._new_directory(out)
    filters = {"scale", "select", "showinfo", "metadata", "format", "blackdetect", "freezedetect", "pad",
               "color", "drawbox", "drawtext", "setsar", "tile", "vstack"}
    if audio:
        filters |= {"aresample", "asetnsamples", "astats", "ametadata", "loudnorm"}
    if preview:
        filters.add("crop")
    ffmpeg = media._ffmpeg(filters)
    graph = ("scale=240:144:flags=area,format=gray,blackdetect=d=0:pic_th=0.98:pix_th=0.10,"
             "metadata=mode=print:key=lavfi.black_start,metadata=mode=print:key=lavfi.black_end,"
             f"freezedetect=n=-60dB:d={_FREEZE_SECONDS},select='gt(scene,{_SCENE_THRESHOLD})',"
             "metadata=mode=print:key=lavfi.scene_score")
    video_error = None
    try:
        visual_log = _measure(ffmpeg, source, video["index"], graph, "v")
    except store.HitError as exc:
        visual_log, video_error = "", str(exc)
    detected, cuts = _scene_cuts(visual_log, max_cuts, frame_duration)
    interval, requests = _frame_requests(frame_duration, export["fps"] or 30, every, cuts)
    audio_result = _audio(ffmpeg, source, audio, duration)
    first_pts = max(0, (media._number(video.get("start_time")) or 0)
                    - (media._number(probe.get("format", {}).get("start_time")) or 0))
    picture = _picture(visual_log, frame_duration, first_pts) if video_error is None else {
        "first_frame_black": None, "black_spans": [], "freeze_spans": [],
    }
    warnings = _notes(picture, audio_result, target_lufs, quiet_margin)
    decode = {"video": video_error is None, "audio": (audio_result["status"] not in ("decode_error", "no_samples")
                                                     if audio else None)}
    if video_error:
        decode["video_error"] = video_error
    result = {"version": 1, "source": str(source), "output_dir": str(out),
              "report": str(out / "report.json"), "sheet": str(out / "review.html"),
              "contact_sheet": None, "primary": str(out / "review.html"),
              "agent_notes": str(out / "agent-notes.json"),
              "ok": export["ok"] and decode["video"] and decode["audio"] is not False,
              "export": export, "decode": decode, "audio": audio_result, "regular_interval_seconds": interval,
              "picture": picture, "warnings": warnings,
              "thresholds": {"target_lufs": target_lufs, "quiet_margin_lu": quiet_margin,
                             "min_black_seconds": _BLACK_SECONDS, "min_freeze_seconds": _FREEZE_SECONDS},
              "cuts_detected": detected, "cuts_reviewed": len(cuts), "cuts": cuts,
              "scene_threshold": _SCENE_THRESHOLD, "cut_margin_seconds": _CUT_MARGIN}
    if preview:
        result["crop_preview"] = preview
    with tempfile.TemporaryDirectory(prefix=".hit-review-", dir=out.parent) as scratch:
        staging = Path(scratch) / "review"
        staging.mkdir()
        if decode["video"]:
            result["samples"], result["missed_samples"] = _frames(
                ffmpeg, source, video["index"], requests, staging, preview
            )
            _contact_sheet(ffmpeg, result, staging)
            result["contact_sheet"] = result["primary"] = str(out / "contact.jpg")
        else:
            result["samples"], result["missed_samples"] = [], [{"requested_seconds": round(time, 6), **item} for time, item in requests]
        notes = {"summary": "", "observations": [], "changes": [], "ready_to_share": None, "warnings": warnings}
        media._write(staging / "report.json", json.dumps(result, indent=2, allow_nan=False) + "\n")
        media._write(staging / "agent-notes.json", json.dumps(notes, indent=2) + "\n")
        media._write(staging / "review.html", _sheet(source, result))
        clips._save_directory(staging, out)
    return {key: result[key] for key in ("output_dir", "primary", "contact_sheet", "report", "sheet", "agent_notes", "warnings", "ok")}


def human(data):
    warnings = "".join(f"\nReview  {row['message']}" for row in data["warnings"])
    return f"{'PASS' if data['ok'] else 'REVIEW'}  {data['primary']}\nReport  {data['report']}{warnings}"


def run(args):
    if args.command != "review":
        return None
    try:
        data = review_file(args.input, args.out, args.every, args.max_cuts,
                           target_lufs=args.target_lufs, quiet_margin=args.quiet_margin,
                           preview_crop=args.preview_crop, preview_width=args.preview_width)
        if not data["ok"]:
            raise store.HitError("review_failed", "The video failed an export or decode check. Review the saved report.",
                                 details=data)
        return "review", data, human
    except OSError as exc:
        raise store.HitError("io_error", str(exc)) from None
