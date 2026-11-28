"""Run the optional Robust Video Matting Core ML model for human alpha."""

from __future__ import annotations

import platform
import tempfile
from pathlib import Path

from . import ext_media as media
from . import media_lock, store, studio_matte_model

MODEL = "rvm_mobilenetv3_1280x720_s0.375_fp16.mlmodel"
URL = f"https://github.com/PeterL1n/RobustVideoMatting/releases/download/v1.0.0/{MODEL}"
CHECKSUM = "b1b60ff93d57ba4c3c0eeedd1d38590ccbd498144d4ddcdaf8624dbe69e901ad"
SIZE = 7_490_077
CACHE = Path.home() / "Library" / "Caches" / "hit-studio" / "rvm"
COMPILED = CACHE / f"model-{CHECKSUM[:16]}.mlmodelc"


def _supports_rvm() -> None:
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise store.HitError("unsupported_platform", "the RVM matte requires Apple Silicon macOS")


def setup(worker: Path) -> dict:
    """Download the tagged Core ML graph and compile it with the local framework."""
    _supports_rvm()
    CACHE.mkdir(parents=True, exist_ok=True)
    checkpoint = CACHE / MODEL
    studio_matte_model.fetch(checkpoint, URL, SIZE, CHECKSUM)
    if not COMPILED.is_dir():
        with tempfile.TemporaryDirectory(prefix=".hit-rvm-", dir=CACHE) as work:
            staged = Path(work) / COMPILED.name
            media._run([str(worker), "--compile", str(checkpoint), str(staged)])
            try:
                staged.rename(COMPILED)
            except FileExistsError:
                if not COMPILED.is_dir():
                    raise
    return {"backend": "rvm", "model": MODEL, "source": URL, "sha256": CHECKSUM,
            "checkpoint": str(checkpoint), "checkpoint_bytes": SIZE, "compiled": str(COMPILED)}


def render(ffmpeg: str, worker: Path, source: Path, scratch: Path) -> None:
    _supports_rvm()
    if not COMPILED.is_dir():
        raise store.HitError("missing_tool", "install the local RVM model with hit effect matte-setup --backend rvm")
    if not studio_matte_model.verified(CACHE / MODEL, SIZE, CHECKSUM):
        raise store.HitError("invalid_model", "run hit effect matte-setup --backend rvm to repair the model")
    video = next(stream for stream in media._probe(source)["streams"] if stream["codec_type"] == "video")
    factor = min(1280 / video["width"], 720 / video["height"])
    width = max(2, 2 * int(video["width"] * factor / 2))
    height = max(2, 2 * int(video["height"] * factor / 2))
    left = 2 * ((1280 - width) // 4)
    top = 2 * ((720 - height) // 4)
    proxy = scratch / "rvm.mp4"
    graph = f"scale={width}:{height},pad=1280:720:{left}:{top}:color=black,setsar=1"
    media._run([ffmpeg, "-v", "error", "-nostdin", "-i", str(source), "-an", "-vf", graph,
                "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-crf", "15", str(proxy)])
    with media_lock.hold("RVM matte") as lease:
        media._run([str(worker), str(COMPILED), str(proxy), str(scratch),
                    str(left), str(top), str(width), str(height)], **lease.child_kwargs())
