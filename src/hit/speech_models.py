"""Read-only local model checks for the MLX routes used by Hit transcription."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import tempfile
from pathlib import Path

from .ext_media import MLX_WHISPER_MODEL
from .local_video_assets import sha256


PARAKEET_DEFAULT = "mlx-community/parakeet-tdt-0.6b-v3"
MODEL_FILES = {
    PARAKEET_DEFAULT: (
        "ed2b7e8c15f9aaa0b5772e2efb986255eaef7e15",
        {"config.json": (244093, "f320f1292511f34ec47f513755fe20fd01dbfc09a925d42730e66059a6e1ef4c"),
         "model.safetensors": (2508288736, "05e01c7f396c298cf7d23f61da7b504adeab698f0aaeafd9c82d198625464592")},
    ),
    "animaslabs/parakeet-tdt-0.6b-v3-mlx-8bit": (
        "18498133db8b4c8753bf98b3c5b6639b2a791be3",
        {"config.json": (318494, "4768f18c42b6609471aff2ae317831ab2d0861cb746b690f0207a3686251608b"),
         "model.safetensors": (908392684, "3b11b8e228a2c865721f17ce7d7800cc5232872a53c3ed8f5140c1e3bd1b3ab2")},
    ),
    MLX_WHISPER_MODEL: (
        "a4aaeec0636e6fef84abdcbe3544cb2bf7e9f6fb",
        {"config.json": (268, "b34fc29e4e11e0a25e812775dd67f4dd16fc2c8eb43d28ae25ff7d660ecb6379"),
         "weights.safetensors": (1613977612, "951ed3fc1203e6a62467abb2144a96ce7eafca8fa77e3704fdb8635ff3e7f8a6")},
    ),
}


def _path(value: str | Path) -> Path:
    return Path(os.path.expandvars(str(value))).expanduser()


def _cache(parakeet: bool) -> Path:
    if parakeet and os.environ.get("PARAKEET_CACHE_DIR"):
        return Path(os.environ["PARAKEET_CACHE_DIR"])
    xdg = os.environ.get("XDG_CACHE_HOME", "~/.cache")
    hf_home = _path(os.environ.get("HF_HOME", Path(xdg) / "huggingface"))
    legacy = os.environ.get("HUGGINGFACE_HUB_CACHE", str(hf_home / "hub"))
    return _path(os.environ.get("HF_HUB_CACHE", legacy))


def _selected_model(parakeet: bool) -> str:
    return (os.environ.get("PARAKEET_MODEL") or PARAKEET_DEFAULT) if parakeet else MLX_WHISPER_MODEL


def download_command(parakeet: bool) -> str | None:
    name = _selected_model(parakeet)
    if name not in MODEL_FILES or (parakeet and name == MLX_WHISPER_MODEL):
        return None
    filenames = " ".join(shlex.quote(filename) for filename in MODEL_FILES[name][1])
    return (f"HF_HUB_DISABLE_IMPLICIT_TOKEN=1 uvx --from huggingface_hub hf download {shlex.quote(name)} "
            f"{filenames} --cache-dir {shlex.quote(str(_cache(parakeet)))}")


def _model(name: str, parakeet: bool) -> dict:
    revision, expected = MODEL_FILES[name]
    repo = _cache(parakeet) / f"models--{name.replace('/', '--')}"
    try:
        cached = (repo / "refs/main").read_text().strip()
    except (OSError, UnicodeError):
        cached = ""
    cached = cached if re.fullmatch(r"[a-f0-9]{40}", cached) else None
    snapshot = repo / "snapshots" / (cached or revision)
    files = []
    for filename, (size, digest) in expected.items():
        path = snapshot / filename
        actual = 0
        verified = False
        try:
            if cached and path.is_file():
                actual = path.stat().st_size
                verified = actual == size and sha256(path) == digest
        except OSError:
            pass
        files.append({"name": filename, "path": str(path), "present": verified, "expected_bytes": size,
                      "installed_bytes": actual, "sha256": digest})
    return {"name": name, "reference_revision": revision, "cached_main_revision": cached,
            "bytes": sum(item["expected_bytes"] for item in files), "files": files}


def _supported_cli(cli: str, parakeet: bool, explicit_model: bool) -> bool:
    with tempfile.TemporaryDirectory(prefix="hit-mlx-speech-", dir="/tmp") as directory:
        env = dict(os.environ, HOME=directory, TMPDIR=directory, XDG_CACHE_HOME=directory,
                   COLUMNS="240", TERM="dumb", NO_COLOR="1", PYTHONDONTWRITEBYTECODE="1",
                   HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
        try:
            help_text = subprocess.run(
                [cli, "--help"], cwd=directory, env=env, stdin=subprocess.DEVNULL, text=True,
                capture_output=True, timeout=25, check=True,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return False
    common = ("--output-dir", "--output-format")
    options = ("--output-template", "--model") if parakeet else ("--model", "--output-name", "--word-timestamps", "--verbose", "--language")
    return all(option in help_text for option in (*common, *options)) and (
        not parakeet or explicit_model or PARAKEET_DEFAULT in help_text
    )


def inspect(cli: str | None, *, parakeet: bool, apple: bool) -> dict:
    name = _selected_model(parakeet)
    if not apple:
        return {"model": None, "model_supported": False, "runtime_verified": False}
    if name not in MODEL_FILES or (parakeet and name == MLX_WHISPER_MODEL):
        return {"model": None, "model_supported": False, "runtime_verified": False}
    model = _model(name, parakeet)
    verified = bool(cli and all(item["present"] for item in model["files"])
                    and _supported_cli(cli, parakeet, parakeet and bool(os.environ.get("PARAKEET_MODEL"))))
    return {"model": model, "model_supported": True, "runtime_verified": verified}
