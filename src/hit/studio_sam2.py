"""Install and run the optional SAM 2.1 moving matte model on Apple Silicon."""

from __future__ import annotations

import json
import platform
from pathlib import Path

from . import ext_media as media
from . import media_lock, store, studio_matte_model

MODEL = "avbiswas/sam2.1-hiera-tiny-mlx-8bit"
REVISION = "675a9837e94f08c87a6ef075bf417013c80f9b52"
CHECKPOINT = "sam2.1_hiera_tiny_image_segmenter_q8_g64.safetensors"
CHECKSUM = "a5ced1b836081b28cf695fe5ce8ea3d215ef5f0259993dbd0fa5a5826b2d3c8f"
SIZE = 72_376_874
VERSION = "0.3.0"
CACHE = Path.home() / "Library" / "Caches" / "hit-studio" / "sam2"
RUNTIME = CACHE / f"venv-{VERSION}"
PYTHON = RUNTIME / "bin" / "python"
QUANTIZATION = {"bits": 8, "group_size": 64, "mode": "affine", "recipe": "all"}
LICENSES = {"checkpoint": "Apache-2.0", "mlx_sam": None}


def _supports_mlx() -> None:
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise store.HitError("unsupported_platform", "the SAM 2.1 matte requires Apple Silicon macOS")


def _runtime_ready() -> bool:
    if not PYTHON.is_file():
        return False
    try:
        media._run([str(PYTHON), "-c",
                    f"from importlib.metadata import version; assert version('mlx-sam') == '{VERSION}'; "
                    "from mlx_sam import SAM2VideoPredictor; import mlx.core as mx; assert mx.metal.is_available()"])
    except store.HitError:
        return False
    return True


def setup() -> dict:
    """Install a pinned private interpreter and verify the pinned model checkpoint."""
    _supports_mlx()
    CACHE.mkdir(parents=True, exist_ok=True)
    if not _runtime_ready():
        uv = media._tool("uv")
        if not PYTHON.is_file():
            media._run([uv, "venv", "--no-config", "--python", "3.14", str(RUNTIME)], cwd=CACHE)
        media._run([uv, "pip", "install", "--no-config", "--default-index", "https://pypi.org/simple",
                    "--python", str(PYTHON), f"mlx-sam=={VERSION}", "mlx==0.32.5", "numpy==2.5.5",
                    "opencv-python==5.1.0.95"], cwd=CACHE)
        if not _runtime_ready():
            raise store.HitError("missing_tool", "the SAM 2.1 environment could not load Metal")
    checkpoint = CACHE / CHECKPOINT
    url = f"https://huggingface.co/{MODEL}/resolve/{REVISION}/{CHECKPOINT}"
    studio_matte_model.fetch(checkpoint, url, SIZE, CHECKSUM)
    sidecar = checkpoint.with_suffix(".safetensors.json")
    media._write(sidecar, json.dumps({"quantization": QUANTIZATION, "licenses": LICENSES}))
    return {
        "backend": "sam2",
        "model": MODEL,
        "revision": REVISION,
        "sha256": CHECKSUM,
        "checkpoint": str(checkpoint),
        "checkpoint_bytes": SIZE,
        "python": str(PYTHON),
        "licenses": LICENSES,
    }


def render(source: Path, output: Path, points: list, labels: list, fps: int) -> None:
    _supports_mlx()
    checkpoint = CACHE / CHECKPOINT
    sidecar = checkpoint.with_suffix(".safetensors.json")
    if not all(path.is_file() for path in (PYTHON, checkpoint, sidecar)):
        raise store.HitError("missing_tool", "install the local SAM model first with hit effect matte-setup")
    if not studio_matte_model.verified(checkpoint, SIZE, CHECKSUM) or media._json(sidecar).get("quantization") != QUANTIZATION:
        raise store.HitError("invalid_model", "run hit effect matte-setup to repair the verified SAM model")
    arguments = json.dumps({"points": points, "labels": labels, "fps": fps}, allow_nan=False)
    worker = Path(__file__).with_name("sam2_worker.py")
    with media_lock.hold("SAM 2.1 matte") as lease:
        media._run([str(PYTHON), str(worker), str(source), str(output), str(checkpoint), arguments],
                   **lease.child_kwargs())
