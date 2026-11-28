"""Prepare the pinned local Qwen Image Edit 2511 runtime on Apple Silicon."""
from __future__ import annotations

import json
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import ext_media, local_video_assets as assets, store

COMFY_REV = "e9afbccc2669677076feb08e52658f129cd8c12b"
COMFY_REPO = "https://github.com/Comfy-Org/ComfyUI.git"
PYTHON_VERSION = "3.12.13"
BUNDLE = Path(__file__).with_name("qwen_runtime")
CLIENT = Path(__file__).with_name("qwen_edit.py")
SETUP_COMMAND = "hit image setup"
MODEL_NAME = "Qwen Image Edit 2511"
LICENSES = {"model_weights": "Apache-2.0", "comfyui": "GPL-3.0", "comfyui_workflow_template": "MIT"}


def _paths() -> tuple[Path, Path, Path, Path]:
    vendor = store.home().expanduser().resolve() / "vendor"
    managed = vendor / "qwen"
    return vendor / "ComfyUI", vendor / "models", managed / f"ComfyUI-{COMFY_REV[:8]}", managed / "models"


def _models() -> list[assets.ModelFile]:
    return [assets.ModelFile(**item) for item in json.loads((BUNDLE / "models.json").read_bytes())]


def _mac() -> bool:
    return sys.platform == "darwin" and platform.machine() == "arm64"


def _python(comfy: Path) -> Path:
    return comfy / ".venv" / "bin" / "python"


def _source_ready(comfy: Path) -> bool:
    return (comfy / "main.py").is_file() and _python(comfy).is_file()


def _available(path: Path, model: assets.ModelFile) -> bool:
    try:
        return path.is_file() and path.stat().st_size == model.bytes
    except FileNotFoundError:
        return False


def _has_all(directory: Path, models: list[assets.ModelFile]) -> bool:
    return all(_available(directory / item.path, item) for item in models)


def status() -> dict:
    """Report whether the expected runtime and model paths exist without installing or hashing."""
    legacy, legacy_models, managed, managed_models = _paths()
    models = _models()
    legacy_candidates = (legacy_models, legacy / "models")
    installed_legacy = next((root for root in legacy_candidates if _has_all(root, models)), None)
    config = None
    if _source_ready(managed) and (managed / ".hit-setup.json").is_file():
        comfy, model_root, mode = managed, managed_models, "managed"
        config = managed / ".hit-model-paths.yaml"
        runtime_ready = config.is_file()
    elif _source_ready(legacy) and installed_legacy is not None:
        comfy, model_root, mode = legacy, installed_legacy, "existing"
        runtime_ready = True
    else:
        comfy, model_root, mode = managed, managed_models, "missing"
        runtime_ready = False
    files = [
        {"path": str(model_root / item.path), "bytes": item.bytes, "sha256": item.sha256, "source": item.url,
         "present": _available(model_root / item.path, item)}
        for item in models
    ]
    supported = _mac()
    return {
        "ready": supported and runtime_ready and all(item["present"] for item in files),
        "supported": supported, "runtime": str(comfy), "model_root": str(model_root), "mode": mode,
        "model_config": str(config) if config else None, "models": files,
        "components": [
            {"name": "ComfyUI source", "path": str(comfy / "main.py"), "present": (comfy / "main.py").is_file()},
            {"name": "ComfyUI Python", "path": str(_python(comfy)), "present": _python(comfy).is_file()},
        ],
        "model": MODEL_NAME, "comfyui_revision": COMFY_REV, "setup_command": SETUP_COMMAND,
        "licenses": LICENSES,
    }


def _commit(comfy: Path, *, clean: bool = False) -> bool:
    if not (comfy / ".git").exists():
        return False
    git = ext_media._tool("git")
    base = [git, "--no-optional-locks", "-C", str(comfy)]
    if ext_media._run([*base, "rev-parse", "HEAD"]).stdout.strip() != COMFY_REV:
        return False
    return not clean or not ext_media._run([*base, "status", "--porcelain", "-uno"]).stdout.strip()


def _requirements_ready(comfy: Path) -> bool:
    check = (
        "import pathlib, sys\n"
        "from importlib.metadata import version\n"
        "assert sys.version.split()[0] == sys.argv[2]\n"
        "for r in pathlib.Path(sys.argv[1]).read_text().splitlines():\n"
        "    if r and not r.startswith('#'):\n"
        "        name, expected = r.split('==', 1)\n"
        "        assert version(name) == expected, name\n"
    )
    result = subprocess.run(
        [str(_python(comfy)), "-I", "-c", check, str(BUNDLE / "requirements.txt"), PYTHON_VERSION],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return result.returncode == 0


def _checkout(legacy: Path, managed: Path, offline: bool) -> None:
    if managed.exists():
        if not _commit(managed, clean=True):
            raise store.HitError("setup_conflict", f"Move the modified checkout at {managed} aside before setup.")
        return
    source = str(legacy) if _commit(legacy) else COMFY_REPO
    if offline and source == COMFY_REPO:
        raise store.HitError("missing_runtime", f"Pinned ComfyUI source is unavailable locally. Run {SETUP_COMMAND}.")
    git = ext_media._tool("git")
    with tempfile.TemporaryDirectory(prefix=".hit-comfy-", dir=managed.parent) as temp:
        stage = Path(temp) / "ComfyUI"
        ext_media._run([git, "init", "--quiet", str(stage)])
        ext_media._run([git, "fetch", "--quiet", "--depth", "1", source, COMFY_REV], cwd=stage)
        ext_media._run([git, "checkout", "--detach", "--quiet", "FETCH_HEAD"], cwd=stage)
        if not _commit(stage):
            raise store.HitError("setup_failed", "ComfyUI checkout did not match the pinned commit.")
        stage.rename(managed)


def _install_requirements(comfy: Path, offline: bool) -> None:
    if _python(comfy).is_file() and _requirements_ready(comfy):
        return
    uv = ext_media._tool("uv")
    options = ["--offline"] if offline else []
    if not _python(comfy).is_file():
        ext_media._run([uv, "venv", "--no-config", "--python", PYTHON_VERSION,
                        *options, str(comfy / ".venv")])
    wheels = _paths()[0].parent / "pypi-wheels"
    wheel_options = ["--find-links", str(wheels)] if wheels.is_dir() else []
    ext_media._run([
        uv, "pip", "sync", "--no-config", "--python", str(_python(comfy)),
        "--default-index", "https://pypi.org/simple", *options, *wheel_options, str(BUNDLE / "requirements.txt"),
    ])
    if not _requirements_ready(comfy):
        raise store.HitError("setup_failed", "Installed ComfyUI dependencies did not match the pinned versions.")


def _reuse_models(destination: Path, legacy_roots: tuple[Path, ...],
                  models: list[assets.ModelFile]) -> list[assets.ModelFile]:
    missing = []
    for item in models:
        path = destination / item.path
        if assets.verified(path, item):
            continue
        source = next((root / item.path for root in legacy_roots if assets.verified(root / item.path, item)), None)
        if source is None:
            missing.append(item)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".reuse-", dir=path.parent) as temp:
            link = Path(temp) / path.name
            try:
                link.hardlink_to(source)
            except OSError:
                link.symlink_to(source.resolve())
            link.replace(path)
    return missing


def _check_download_space(root: Path, missing: list[assets.ModelFile]) -> None:
    outstanding = 0
    for item in missing:
        pieces = root / ".partial" / item.sha256
        received = sum(part.stat().st_size for part in pieces.glob("*.part"))
        outstanding += max(0, item.bytes - received)
    needed = outstanding + max(item.bytes for item in missing)
    if shutil.disk_usage(root.parent).free < needed:
        raise store.HitError("disk_space", f"Free {needed / 1e9:.1f} GB for the remaining Qwen transfer and assembly.")


def setup(*, offline: bool = False) -> dict:
    if not _mac():
        raise store.HitError("unsupported_platform", "This ComfyUI workflow requires Apple Silicon macOS.")
    legacy, legacy_models, managed, model_root = _paths()
    models = _models()
    old_roots = (legacy_models, legacy / "models")
    with assets.cache_lock(managed.parent, ".setup.lock"):
        current = status()
        if current["mode"] == "existing" and _commit(legacy, clean=True) and _requirements_ready(legacy):
            if all(assets.verified(Path(item["path"]), model) for item, model in zip(current["models"], models)):
                return {**current, "verified": True}
        _checkout(legacy, managed, offline)
        missing = _reuse_models(model_root, old_roots, models)
        if missing and offline:
            names = ", ".join(Path(item.path).name for item in missing)
            raise store.HitError("missing_models", f"Missing verified weights: {names}. Run {SETUP_COMMAND}.")
        _install_requirements(managed, offline)
        if missing:
            ext_media._tool("curl")
            _check_download_space(model_root, missing)
            assets.pull_files(model_root, missing, workers=8)
        config = managed / ".hit-model-paths.yaml"
        categories = sorted({str(Path(item.path).parent) for item in models})
        ext_media._write(config, "hit_qwen:\n  base_path: " + json.dumps(str(model_root)) + "\n" +
                         "".join(f"  {name}: {name}/\n" for name in categories))
        ext_media._write(managed / ".hit-setup.json",
                         json.dumps({"comfyui_revision": COMFY_REV, "licenses": LICENSES}) + "\n")
        return {**status(), "verified": True}
