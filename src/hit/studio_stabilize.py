"""Create a local, optically stabilized working clip with Gyroflow 1.7+."""

from __future__ import annotations

import json
import os
import plistlib
import re
import shutil
import tempfile
from pathlib import Path
from xml.parsers.expat import ExpatError

from . import ext_media as media, store, studio_transition

APP_CLI = "Gyroflow.app/Contents/MacOS/gyroflow"
MINIMUM_VERSION = (1, 7, 0)
RELEASE_URL = "https://github.com/gyroflow/gyroflow/releases/tag/v1.7.0"
AUDIO_COPY = {"aac", "mp3", "alac", "ac3", "eac3"}


def find_tool() -> Path | None:
    paths = [Path.home() / "Applications" / APP_CLI, Path("/Applications") / APP_CLI]
    installed = next((path for path in paths if path.is_file() and os.access(path, os.X_OK)), None)
    discovered = installed or shutil.which("gyroflow")
    return Path(discovered).resolve() if discovered else None


def _parse_version(text: str) -> tuple[int, ...] | None:
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", text, re.IGNORECASE)
    return tuple(map(int, match.groups())) if match else None


def tool_status(path: Path | None) -> dict:
    """Read installation metadata without executing or opening Gyroflow."""
    if path is None:
        return {"state": "missing", "version": None}
    version = None
    if path.parent.name == "MacOS" and path.parent.parent.name == "Contents":
        try:
            with (path.parent.parent / "Info.plist").open("rb") as stream:
                metadata = plistlib.load(stream)
            if isinstance(metadata, dict) and metadata.get("CFBundleIdentifier") == "xyz.gyroflow":
                version = _parse_version(str(metadata.get("CFBundleShortVersionString")))
        except (OSError, ValueError, plistlib.InvalidFileException, ExpatError):
            pass
    if version is None:
        return {"state": "version_unverified", "version": None}
    return {"state": "ready" if version >= MINIMUM_VERSION else "unsupported_version",
            "version": ".".join(map(str, version))}


def _tool(executable: Path | None) -> tuple[str, str]:
    path = find_tool() if executable is None else media._file(executable)
    status = tool_status(path)
    if path is None:
        raise store.HitError("missing_tool", f"Install Gyroflow 1.7 or newer from {RELEASE_URL}, or pass --gyroflow.")
    if status["state"] == "unsupported_version":
        raise store.HitError("unsupported_tool", f"Gyroflow {status['version']} is installed. Optical tracking requires 1.7 or newer.")
    command = str(path)
    info = media._run([command, "--version"])
    match = re.search(r"\bGyroflow\s+(v?\d+\.\d+\.\d+)\b", info.stdout + info.stderr, re.IGNORECASE)
    version = _parse_version(match[1]) if match else None
    if not version or version < MINIMUM_VERSION:
        raise store.HitError("unsupported_tool", "Optical tracking requires Gyroflow 1.7 or newer.")
    return command, ".".join(map(str, version))


def stabilize(source: Path, out: Path, *, tracking: str = "klt", executable: Path | None = None) -> dict:
    """Use image-derived motion and retain the original audio and video timing."""
    if out.suffix.lower() != ".mp4" or tracking not in {"klt", "dis"}:
        raise store.HitError("invalid_payload", "Use a new MP4 and choose KLT or DIS optical tracking.")
    source = media._file(source)
    out = studio_transition._destination(out, source)
    video, audio = media._streams(media._probe(source))
    width, height = video.get("width", 0), video.get("height", 0)
    if not width or not height or width % 2 or height % 2:
        raise store.HitError("invalid_media", "Stabilization requires a video with even dimensions.")
    rotation = next((side["rotation"] for side in video.get("side_data_list", []) if "rotation" in side), 0)
    if round(abs(rotation) / 90) % 2:
        width, height = height, width
    app, version = _tool(executable)
    ffmpeg = media._tool("ffmpeg")
    with tempfile.TemporaryDirectory(prefix=".hit-stabilize-", dir=out.parent) as scratch:
        intermediate = Path(scratch) / "stabilized.mp4"
        staged = Path(scratch) / "with-source-audio.mp4"
        options = {"codec": "H.264/AVC", "output_path": str(intermediate), "output_width": width,
                   "output_height": height, "audio": False, "use_gpu": True}
        media._run([app, str(source), "--ignore-file-motion", "--optical-per-frame", "--optical-tracking", tracking,
                    "-p", json.dumps(options)])
        audio_codec = "copy" if audio.get("codec_name") in AUDIO_COPY else "aac"
        media._run([ffmpeg, "-v", "error", "-nostdin", "-i", str(intermediate), "-i", str(source),
                    "-map", "0:v:0", "-map", "1:a:0?", "-c:v", "copy", "-c:a", audio_codec,
                    "-movflags", "+faststart", str(staged)])
        final, final_audio = media._streams(media._probe(staged))
        frames, output_frames = media._number(video.get("nb_frames")), media._number(final.get("nb_frames"))
        seconds, output_seconds = media._number(video.get("duration")), media._number(final.get("duration"))
        if ((final.get("width"), final.get("height")) != (width, height) or bool(final_audio) != bool(audio)
                or (frames is not None and frames != output_frames)
                or (seconds is not None and (output_seconds is None or abs(seconds - output_seconds) > 0.05))):
            raise store.HitError("invalid_media", "Gyroflow changed the source dimensions, frame count or timing.")
        studio_transition._publish(staged, out)
    return {"file": str(out), "backend": "gyroflow", "version": version, "tracking": tracking,
            "width": width, "height": height, "frames": int(output_frames) if output_frames is not None else None,
            "seconds": output_seconds, "audio_codec": final_audio.get("codec_name"),
            "audio_stream_copied": bool(final_audio) and audio_codec == "copy"}
