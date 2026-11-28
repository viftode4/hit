"""Render Studio's procedural shaders on an Apple Metal device."""

from __future__ import annotations

import hashlib
import platform
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path

from . import ext_media as media, store

SHADERS = {"prism", "glass", "impact", "film", "halation", "silver", "split-tone", "afterimage",
           "rgb-tear", "mosh", "zoom-burst", "film-burn", "kaleidoscope", "fold"}
SOURCES = Path(__file__).parent / "shaders"


def _worker() -> Path:
    if sys.platform != "darwin":
        raise store.HitError("missing_tool", "shader exports require a Mac with Metal and Swift")
    swift = media._tool("swiftc")
    source = SOURCES / "studio.swift"
    digest = hashlib.sha256(platform.machine().encode() + source.read_bytes()).hexdigest()[:20]
    cache = Path.home() / "Library" / "Caches" / "hit-studio" / "metal"
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    executable = cache / f"render-{digest}"
    if executable.is_file():
        return executable
    with tempfile.TemporaryDirectory(dir=cache, prefix="build-") as temp:
        staged = Path(temp) / "render"
        media._run([swift, "-O", "-framework", "Metal", str(source), "-o", str(staged)])
        staged.replace(executable)
    return executable


def _pipeline(decode: list[str], shader: list[str], encode: list[str]) -> None:
    with ExitStack() as resources:
        logs = [resources.enter_context(tempfile.TemporaryFile()) for _ in range(3)]
        processes = []
        try:
            decoder = subprocess.Popen(decode, stdout=subprocess.PIPE, stderr=logs[0])
            processes.append(decoder)
            assert decoder.stdout is not None
            with decoder.stdout:
                gpu = subprocess.Popen(shader, stdin=decoder.stdout, stdout=subprocess.PIPE, stderr=logs[1])
                processes.append(gpu)
            assert gpu.stdout is not None
            with gpu.stdout:
                encoder = subprocess.Popen(encode, stdin=gpu.stdout, stderr=logs[2])
                processes.append(encoder)
            if encoder.wait() == 0:
                gpu.wait()
                decoder.wait()
        finally:
            for process in reversed(processes):
                if process.poll() is None:
                    process.kill()
                process.wait()

        errors = []
        for label, process, log in zip(("Decode", "Metal", "Encode"), processes, logs):
            if process.returncode:
                log.seek(0)
                detail = log.read().decode("utf-8", errors="replace").strip()[-1200:]
                errors.append(f"{label} failed ({process.returncode}) {detail}".strip())
        if errors:
            raise store.HitError("tool_error", "\n".join(errors))


def fx_encoding(lossless: bool) -> list[str]:
    if lossless:
        # MOV retains the frame count needed by the next shader and carries PCM.
        return ["-c:v", "libx264", "-profile:v", "high444", "-qp", "0", "-preset", "ultrafast",
                "-pix_fmt", "yuv420p", "-r", str(media.FPS), "-c:a", "pcm_s16le",
                "-ar", "48000", "-ac", "2", "-f", "mov"]
    return media._encoding()


def apply_shader(source: Path, output: Path, effect: str, strength: float, *,
                 lossless: bool = False) -> dict:
    """Apply a GPU shader to an already encoded Hit portrait shot."""
    if not isinstance(effect, str) or effect not in SHADERS:
        raise store.HitError("invalid_payload",
                             f"unknown Studio shader: {effect!r}. Choose {', '.join(sorted(SHADERS))}.")
    strength = media._number(strength)
    if strength is None or not 0 <= strength <= 1:
        raise store.HitError("invalid_payload", "shader strength must be between 0 and 1")
    source = media._file(source)
    output = output.expanduser()
    if output.exists() or output.is_symlink():
        raise store.HitError("output_exists", f"choose a new output file: {output}")
    output = media._output(output, source)
    video, _ = media._streams(media._probe(source))
    if (video.get("width"), video.get("height"), video.get("avg_frame_rate")) != (media.W, media.H, "30/1"):
        raise store.HitError("invalid_media", "shader input must be a normalized 1080×1920, 30 fps Hit render")
    count = media._number(video.get("nb_frames"))
    if count is None or count < 1:
        raise store.HitError("invalid_media", "shader input must have a known frame count")
    ffmpeg = media._tool("ffmpeg")
    executable = _worker()
    size = f"{media.W}x{media.H}"
    decode = [ffmpeg, "-v", "error", "-nostdin", "-i", str(source), "-map", "0:v:0",
              "-an", "-fps_mode", "passthrough", "-c:v", "rawvideo", "-threads:v", "1",
              "-pix_fmt", "bgra", "-f", "rawvideo", "pipe:1"]
    shader = [str(executable), str(media.W), str(media.H), str(int(count)), effect.replace("-", "_"),
              str(strength), str(SOURCES / "studio.metal")]

    with tempfile.TemporaryDirectory(prefix=".hit-shader-", dir=output.parent) as temp:
        staged = Path(temp) / ("shader.mov" if lossless else "shader.mp4")
        encode = [ffmpeg, "-v", "error", "-nostdin", "-f", "rawvideo", "-pixel_format", "bgra",
                  "-video_size", size, "-framerate", str(media.FPS), "-i", "pipe:0", "-i", str(source),
                  "-map", "0:v:0", "-map", "1:a:0?", *fx_encoding(lossless),
                  "-vf", "scale=out_color_matrix=bt709:out_range=tv", "-colorspace", "bt709",
                  "-color_range", "tv", "-c:a", "copy", str(staged)]
        _pipeline(decode, shader, encode)
        result = media.check_file(staged)
        try:
            output.hardlink_to(staged)
        except FileExistsError:
            raise store.HitError("output_exists", f"choose a new output file: {output}") from None
    result["file"] = str(output)
    result["shader"] = effect
    result["strength"] = strength
    return result
