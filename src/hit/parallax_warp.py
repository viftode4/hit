"""Worker for Hit parallax, launched in an optional media Python environment."""
from __future__ import annotations

import json
import math
import struct
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps


def load_depth(path: Path, size: tuple[int, int]) -> tuple[np.ndarray, tuple[int, int]]:
    data = path.read_bytes()
    width, height = struct.unpack_from("<II", data)
    raw = np.frombuffer(data, dtype="<f4", offset=8).reshape(height, width)
    if not np.isfinite(raw).all():
        raise ValueError("Core ML returned a non-finite depth map")
    low, high = np.percentile(raw, [2, 98])
    if high <= low:
        raise ValueError("Core ML returned a depth map without useful variation")
    relative = np.clip((raw - low) / (high - low), 0, 1).astype(np.float32)
    return cv2.resize(relative, size, interpolation=cv2.INTER_LINEAR), (width, height)


def render(work: dict, encoding: list[str]) -> None:
    width, height = work["width"], work["height"]
    with Image.open(work["source"]) as source:
        picture = ImageOps.contain(ImageOps.exif_transpose(source).convert("RGB"), (width, height),
                                   Image.Resampling.LANCZOS)
    size = tuple(max(2, value - value % 2) for value in picture.size)
    image = np.asarray(picture.resize(size, Image.Resampling.LANCZOS))
    depth, model_size = load_depth(Path(work["depth"]), size)
    picture_width, picture_height = size

    # Keep the frame boundary fixed and feather depth transitions to temper stretching.
    shorter = min(size)
    y, x = np.indices((picture_height, picture_width), dtype=np.float32)
    depth = cv2.GaussianBlur(depth, (0, 0), sigmaX=0.004 * shorter)
    edge_distance = np.minimum(np.minimum(x, picture_width - 1 - x), np.minimum(y, picture_height - 1 - y))
    taper = np.clip(edge_distance / (0.08 * shorter), 0, 1)
    taper = taper * taper * (3 - 2 * taper)
    flow = (depth - np.median(depth)) * taper
    strength = work["strength"]
    amplitude = shorter * strength
    frames = work["frames"]
    command = [work["ffmpeg"], "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-f", "rawvideo",
               "-pix_fmt", "rgb24", "-s", f"{picture_width}x{picture_height}", "-r", str(work["fps"]), "-i", "pipe:0"]
    if work["audio"]:
        seconds = frames / work["fps"]
        command.extend(["-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={seconds}"])
    command.extend(["-frames:v", str(frames), "-vf", f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black"])
    start = time.monotonic()
    with subprocess.Popen(command + encoding, stdin=subprocess.PIPE) as ffmpeg:
        with ffmpeg.stdin as pipe:
            for index in range(frames):
                phase = 2 * math.pi * index / frames
                dx = amplitude * math.sin(phase)
                dy = amplitude * 0.2 * (1 - math.cos(phase))
                pixels = cv2.remap(image, x - dx * flow, y - dy * flow, cv2.INTER_LINEAR,
                                   borderMode=cv2.BORDER_REPLICATE)
                pipe.write(pixels.tobytes())
        if ffmpeg.wait():
            raise RuntimeError("FFmpeg failed to encode the parallax video")
    report = {"backend": "coreml-opencv", "strength": strength, "model_depth_size": model_size,
              "picture_size": size, "frame_count": frames, "warp_and_encode_seconds": time.monotonic() - start,
              "near_far_disparity_px": float(amplitude * (flow.max() - flow.min())),
              "max_displacement_px": float(amplitude * np.abs(flow).max())}
    Path(work["report"]).write_text(json.dumps(report), encoding="utf-8")


if __name__ == "__main__":
    render(json.loads(sys.argv[1]), sys.argv[2:])
