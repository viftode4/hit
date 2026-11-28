"""Mix local source audio, music, and sound effects against a video without re-encoding picture."""
from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path

from . import ext_media as media, store

COMMANDS = {"mix": "Mix timed audio tracks onto a finished video without re-encoding picture"}
SAMPLE_RATE = 48000
MIX_FILTERS = {"adelay", "afade", "aformat", "alimiter", "amix", "apad", "aresample",
               "asetpts", "atrim", "volume"}
USAGE = "hit mix MIX.json --out NEW.mp4"
GAIN_RANGE = (-96, 24)
TRACK_FIELDS = {"source", "at", "start", "end", "gain_db", "fade_in", "fade_out"}
MIX_FIELDS = {"video", "tracks", "source_gain_db", "mute_source"}
EXAMPLE = {"video": "picture.mp4", "tracks": [
    {"source": "bed.wav", "at": 0, "gain_db": -18, "fade_in": 0.2, "fade_out": 0.6},
]}


def schema():
    return {"command": USAGE, "options": {"--out": "New MP4 path (required)"},
            "example": EXAMPLE, "fields": {
                "video": "Local H.264 or HEVC video. Its audio is kept at unity gain by default.",
                "tracks": "1 to 12 audio sources. Paths are relative to the JSON file.",
                "source_gain_db": "Gain of the original video audio, from -96 to 24 dB. Default 0.",
                "mute_source": "Boolean. Disable the automatic original audio. Default false.",
                "tracks[].source": "File with an audio stream",
                "tracks[].at": "Position on the finished picture in seconds. At least 0 and before picture end. Default 0.",
                "tracks[].start": "Source trim start in seconds. At least 0 and before audio source end. Default 0.",
                "tracks[].end": "Source trim end in seconds. After start and within the audio source. Default source duration.",
                "tracks[].gain_db": "Gain in decibels from -96 to 24. Default 0.",
                "tracks[].fade_in": "Fade-in length in seconds. Both fades together fit inside the source trim. Default 0.",
                "tracks[].fade_out": "Fade-out length in seconds, ending at the track or picture end, whichever comes first. Default 0.",
            },
            "original_audio": "A track that uses the video file controls its own placement and gain, replacing the automatic original audio.",
            "compose": {"field": "mix", "example": {"source_gain_db": -9, "tracks": EXAMPLE["tracks"]}}}


def register(sub, common, account):
    command = sub.add_parser("mix", parents=[common], help=COMMANDS["mix"], description=COMMANDS["mix"],
                             formatter_class=argparse.RawDescriptionHelpFormatter,
                             epilog=f"Save this as MIX.json beside picture.mp4 and bed.wav.\n\n{json.dumps(EXAMPLE, indent=2)}"
                                    f"\n\n{USAGE}\n\nJSON fields: video, tracks, source_gain_db (dB), mute_source (boolean).\n"
                                    "Track fields: source, at, start, end, gain_db, fade_in, fade_out.\n"
                                    "Timing is in seconds. Fade-out ends at the earlier of track trim and picture end.\n"
                                    "Original audio stays at unity gain by default. See hit schema and STUDIO.md.")
    command.add_argument("edit", type=Path, metavar="MIX.json", help="JSON with video and tracks")
    command.add_argument("--out", type=Path, required=True, metavar="NEW.mp4", help="new MP4")


def _source(value, directory):
    if not isinstance(value, str) or not value:
        raise store.HitError("invalid_payload", "each source must be a file path")
    return media._file(directory / Path(value).expanduser())


def _known_fields(payload, fields, label):
    unknown = set(payload) - fields
    if unknown:
        raise store.HitError("invalid_payload", f"{label} unknown fields: {', '.join(sorted(unknown))}. "
                             f"Allowed fields: {', '.join(sorted(fields))}.")


def _track(track, directory, video_duration, index, *, legacy_stream=False, deferred=None):
    if not isinstance(track, dict):
        raise store.HitError("invalid_payload", f"Track {index} must be an object.")
    _known_fields(track, TRACK_FIELDS | ({"stream"} if legacy_stream else set()), f"Track {index}")
    source = track.get("source")
    duration, stream = float("inf"), None
    if deferred is None or not deferred(source):
        source = _source(source, directory)
        probe = media._probe(source)
        _, audio = media._streams(probe)
        duration = media._number(audio.get("duration")) or media._number(probe.get("format", {}).get("duration"))
        if not audio or duration is None:
            raise store.HitError("invalid_media", f"no audio with known duration in {source}")
        stream = int(audio["index"])
    options, errors = {}, []

    def field(name, default, low, high, *, open_low=False, open_high=False):
        raw = track.get(name, default)
        if deferred is not None and (deferred(raw) or name == "end" and name not in track and stream is None):
            return None
        value = media._number(raw)
        if (value is None or not low <= value <= high
                or (open_low and value == low) or (open_high and value == high)):
            lower, upper = '<' if open_low else '<=', '<' if open_high else '<='
            unit = "dB" if name == "gain_db" else "seconds"
            scope = " on the finished picture" if name == "at" else ""
            errors.append(f"{name}={raw!r} (allowed {low:.12g} {lower} {name} {upper} {high:.12g} {unit}{scope})")
            value = default
        options[name] = value
        return value

    source_limit = duration + 0.001  # Allow media duration rounding at the source boundary.
    field("at", 0, 0, video_duration if video_duration is not None else 180, open_high=True)
    start = field("start", 0, 0, source_limit, open_high=True)
    end = field("end", duration, start or 0, source_limit, open_low=True)
    field("gain_db", 0, *GAIN_RANGE)
    length = max(0, (end if end is not None else duration) - (start or 0))
    fade_in = field("fade_in", 0, 0, length)
    field("fade_out", 0, 0, max(0, length - fade_in))
    if errors:
        label = source.name if isinstance(source, Path) else "upstream source"
        raise store.HitError("invalid_payload", f"Track {index} ({label}): " + ", ".join(errors))
    return {"source": str(source), "stream": stream, **options}


def _track_filter(track, index, picture_samples, *, picture_lead_samples=0):
    start = round(track["start"] * SAMPLE_RATE)
    delay = round(track["at"] * SAMPLE_RATE)
    audible = min(round(track["end"] * SAMPLE_RATE) - start, max(0, picture_samples - delay))
    filters = [
        f"aresample={SAMPLE_RATE}", "aformat=sample_fmts=fltp:channel_layouts=stereo",
        f"atrim=start_sample={start}:end_sample={start + audible}",
        "asetpts=N/SR/TB", f"volume={track['gain_db']:.12g}dB",
    ]
    fade_in = round(track["fade_in"] * SAMPLE_RATE)
    fade_out = min(round(track["fade_out"] * SAMPLE_RATE), audible)
    if fade_in:
        filters.append(f"afade=t=in:ns={fade_in}")
    if fade_out:
        filters.append(f"afade=t=out:ss={audible - fade_out}:ns={fade_out}")
    delay += picture_lead_samples
    if delay:
        filters.append(f"adelay={delay}S:all=1")
    return f"[{index}:{track['stream']}]{','.join(filters)}[audio{index}]"


def _mix_filter(inputs, samples, output):
    # Use finite padding and sample counts even when an input's timestamps jump.
    return (f"{''.join(inputs)}amix=inputs={len(inputs)}:normalize=0,"
            f"apad=whole_len={samples},atrim=end_sample={samples},"
            f"asetpts=N/SR/TB,alimiter=limit=0.82:level=0:latency=1[{output}]")


def _source_audio(config, video_source, origin, audio, duration, tracks):
    mute = config.get("mute_source", False)
    if not isinstance(mute, bool):
        raise store.HitError("invalid_payload", f"mute_source={mute!r} (allowed true or false)")
    raw_gain = config.get("source_gain_db", 0)
    gain = media._number(raw_gain)
    if gain is None or not GAIN_RANGE[0] <= gain <= GAIN_RANGE[1]:
        raise store.HitError("invalid_payload",
                             f"source_gain_db={raw_gain!r} (allowed {GAIN_RANGE[0]} <= source_gain_db <= {GAIN_RANGE[1]} dB)")
    if mute or not audio or any(track["source"] == str(video_source) for track in tracks):
        return None
    audio_start = media._number(audio.get("start_time"))
    offset = audio_start - origin if audio_start is not None else 0
    start, at = max(0, -offset), max(0, offset)
    end = media._number(audio.get("duration")) or start + duration
    if at >= duration or start >= end:
        return None
    return {"source": str(video_source), "stream": int(audio["index"]), "at": at,
            "start": start, "end": end, "gain_db": gain, "fade_in": 0, "fade_out": 0}


def mix(edit, out):
    edit = media._file(edit)
    config = media._json(edit)
    _known_fields(config, MIX_FIELDS, "Mix")
    video_source = _source(config.get("video"), edit.parent)
    probe = media._probe(video_source)
    video, audio = media._streams(probe)
    container = probe.get("format", {})
    duration = media._number(video.get("duration")) or media._number(container.get("duration"))
    if video.get("codec_name") not in ("h264", "hevc") or not duration or duration <= 0:
        raise store.HitError("invalid_media", "mix needs an H.264 or HEVC video with a known duration")
    tracks = config.get("tracks")
    if not isinstance(tracks, list) or not 1 <= len(tracks) <= 12:
        raise store.HitError("invalid_payload", "provide between 1 and 12 audio tracks")
    tracks = [_track(track, edit.parent, duration, index) for index, track in enumerate(tracks, 1)]
    picture_start = media._number(video.get("start_time"))
    origin = media._number(container.get("start_time"))
    if origin is None:
        origin = picture_start or 0
    picture_lead = max(0, (picture_start if picture_start is not None else origin) - origin)
    lead_samples = round(picture_lead * SAMPLE_RATE)
    samples = round(duration * SAMPLE_RATE)
    total_samples = lead_samples + samples
    original = _source_audio(config, video_source, origin, audio, total_samples / SAMPLE_RATE, tracks)
    out = out.expanduser()
    if out.exists() or out.is_symlink():
        raise store.HitError("output_exists", f"choose a new output file: {out}")
    out = media._output(out, edit, video_source, *(track["source"] for track in tracks))
    ffmpeg = media._ffmpeg(MIX_FILTERS)
    command = [ffmpeg, "-v", "error", "-nostdin", "-i", str(video_source)]
    for track in tracks:
        command += ["-i", track["source"]]
    filters = [_track_filter(track, index, samples, picture_lead_samples=lead_samples)
               for index, track in enumerate(tracks, 1)]
    inputs = [f"[audio{index}]" for index in range(1, len(tracks) + 1)]
    if original is not None:
        filters.insert(0, _track_filter(original, 0, total_samples))
        inputs.insert(0, "[audio0]")
    filters.append(_mix_filter(inputs, total_samples, "mix"))
    with tempfile.TemporaryDirectory(prefix=".hit-mix-", dir=out.parent) as temp:
        staged = Path(temp) / "mix.mp4"
        media._run(command + ["-filter_complex", ";".join(filters), "-map", f"0:{video['index']}",
                              "-map", "[mix]", "-c:v", "copy", "-c:a", "aac", "-b:a", "256k",
                              "-movflags", "+faststart", str(staged)])
        result = media.check_file(staged)
        try:
            out.hardlink_to(staged)
        except FileExistsError:
            raise store.HitError("output_exists", f"choose a new output file: {out}") from None
    return {**result, "file": str(out), "edit": str(edit), "tracks": tracks, "source_audio": original}


def run(args):
    if args.command != "mix":
        return None
    try:
        return "mix", mix(args.edit, args.out), media.human
    except OSError as exc:
        raise store.HitError("io_error", str(exc)) from None
