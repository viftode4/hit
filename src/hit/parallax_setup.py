"""Install the pinned local parallax runtime on Apple Silicon."""
from __future__ import annotations

import hashlib
import json
import platform
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from . import ext_media, store

MODEL = "DepthAnythingV2SmallF16"
MODEL_URL = ("https://ml-assets.apple.com/coreml/models/Image/DepthEstimation/DepthAnything/"
             f"{MODEL}.mlpackage.zip")
ARCHIVE_DIGEST = "8e875979ec82fa46f292468a7567a520b2aa07c41008c32141f3396da05a4067"
ARCHIVE_SIZE = 45_828_566
MODEL_FILES = {
    "Manifest.json": "2883ae290c48fe916dc5ececac03a7d847fa277165a49ef5652fa1d2b9cb55f7",
    "Data/com.apple.CoreML/model.mlmodel": "44ac97a3efcfd52113183fb2862ff59cd0368e9ec2e30a90a54980dd11407042",
    "Data/com.apple.CoreML/weights/weight.bin": "fa60d9b6a155734f59029ebb882fd54e549bfaee3539c1a9cbd2cbbab64a0fed",
}
PACKAGES = {"numpy": "2.4.6", "pillow": "13.0.0", "opencv-python-headless": "5.1.0.95"}


def _digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def swift_source() -> Path:
    return Path(__file__).resolve().with_name("parallax_depth.swift")


def _cache() -> Path:
    release = f"small-f16-20240624-{_digest(swift_source())[:12]}"
    return store.home().expanduser().resolve() / "vendor" / "parallax" / release


def _paths(root: Path) -> dict[str, Path]:
    return {"compiled_model": root / f"{MODEL}.mlmodelc", "python": root / ".venv/bin/python",
            "infer": root / "infer-depth"}


def installed() -> dict[str, Path]:
    root = _cache()
    paths = _paths(root)
    if not ((root / "install.json").is_file() and paths["compiled_model"].is_dir()
            and paths["python"].is_file() and paths["infer"].is_file()):
        raise store.HitError("missing_tool", "run hit effect setup parallax")
    return paths


def swift_compiler() -> str:
    if sys.platform != "darwin" or platform.machine() != "arm64":
        raise store.HitError("unsupported_platform", "Core ML parallax requires Apple Silicon macOS")
    return ext_media._tool("swiftc")


def _verified_model(path: Path) -> bool:
    try:
        return all(not (path / name).is_symlink() and _digest(path / name) == digest
                   for name, digest in MODEL_FILES.items())
    except OSError:
        return False


def _prepare_model(destination: Path, archive: Path | None) -> str:
    existing = store.home() / "out/media-tools-bench/depth" / destination.name
    if archive is None and _verified_model(existing):
        for relative in MODEL_FILES:
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(existing / relative, target)
        if not _verified_model(destination):
            raise store.HitError("checksum_mismatch", "local weights changed while copying")
        return "verified-local-model"
    if archive is None:
        archive = destination.parent / "model.zip"
        request = urllib.request.Request(MODEL_URL, headers={"User-Agent": "hit-social"})
        with urllib.request.urlopen(request, timeout=75) as response:
            archive.write_bytes(response.read(ARCHIVE_SIZE + 1))
    if archive.stat().st_size != ARCHIVE_SIZE or _digest(archive) != ARCHIVE_DIGEST:
        raise store.HitError("checksum_mismatch", "Apple model archive does not match the pinned SHA-256")
    with zipfile.ZipFile(archive) as bundle:
        for relative in MODEL_FILES:
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(f"{destination.name}/{relative}") as source, target.open("wb") as output:
                shutil.copyfileobj(source, output)
    if not _verified_model(destination):
        raise store.HitError("checksum_mismatch", "Apple model files do not match the pinned hashes")
    return "pinned-archive"


def verify_python(python: str, pinned: bool = False) -> None:
    script = "import cv2, numpy, PIL"
    if pinned:
        script += "; import importlib.metadata as m; assert " + " and ".join(
            f"m.version({name!r}) == {version!r}" for name, version in PACKAGES.items())
    try:
        ext_media._run([python, "-c", script])
    except store.HitError as exc:
        raise store.HitError("missing_tool", "run hit effect setup parallax or pass --python with numpy, "
                            f"Pillow and opencv-python-headless ({exc})") from None


def setup(archive: Path | None = None) -> dict:
    swiftc = swift_compiler()
    ext_media._ffmpeg({"pad", "anullsrc"})
    ext_media._tool("ffprobe")
    if archive is not None:
        archive = ext_media._file(archive)
        if archive.stat().st_size != ARCHIVE_SIZE or _digest(archive) != ARCHIVE_DIGEST:
            raise store.HitError("checksum_mismatch", "Apple model archive does not match the pinned SHA-256")
    cache = _cache()
    cache.parent.mkdir(parents=True, exist_ok=True)
    import fcntl

    with (cache.parent / ".install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if cache.exists():
            paths = installed()
            verify_python(str(paths["python"]), pinned=True)
            receipt = json.loads((cache / "install.json").read_text(encoding="utf-8"))
            return {**{name: str(path) for name, path in paths.items()}, **receipt, "installed": False}

        uv = ext_media._tool("uv")
        if shutil.disk_usage(cache.parent).free < 512 * 1024**2:
            raise store.HitError("disk_space", "parallax setup needs at least 512 MiB free")
        with tempfile.TemporaryDirectory(prefix=".hit-parallax-setup-", dir=cache.parent) as tmp:
            temp = Path(tmp)
            staged = temp / "runtime"
            staged.mkdir()
            paths = _paths(staged)
            package = temp / f"{MODEL}.mlpackage"
            try:
                model_source = _prepare_model(package, archive)
            except (zipfile.BadZipFile, urllib.error.URLError) as exc:
                raise store.HitError("setup_failed", str(exc)) from None
            ext_media._run([swiftc, "-O", str(swift_source()), "-o", str(paths["infer"])])
            ext_media._run([str(paths["infer"]), "--compile", str(package), str(paths["compiled_model"])])
            ext_media._run([uv, "venv", "--no-config", "--relocatable", "--python", "3.11", str(staged / ".venv")])
            ext_media._run([uv, "pip", "install", "--no-config", "--no-cache", "--no-deps", "--only-binary", ":all:",
                            "--default-index", "https://pypi.org/simple", "--python", str(paths["python"]),
                            *(f"{name}=={version}" for name, version in PACKAGES.items())])
            verify_python(str(paths["python"]), pinned=True)
            receipt = {"ready": True, "model_source": model_source, "model_archive_sha256": ARCHIVE_DIGEST,
                       "packages": PACKAGES}
            (staged / "install.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
            staged.rename(cache)
        paths = installed()
        verify_python(str(paths["python"]), pinned=True)
        return {**{name: str(path) for name, path in paths.items()}, **receipt, "installed": True}
