"""Pin and verify the optional local vision model and its isolated runtime."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path

from . import store

MANIFEST = json.loads(Path(__file__).with_name("clip_candidate_model.json").read_text())
REQUIREMENTS = {
    "mlx-vlm": "0.8.1",
    "mlx": "0.32.5",
    "Pillow": "13.0.0",
    "transformers": "5.24.1",
    "huggingface-hub": "2.4.0",
    "opencv-python": "5.1.0.95",
    "numpy": "2.5.5",
}
SETUP = "hit clip candidate-setup"


def cache_dir(cache=None) -> Path:
    return Path(cache or os.environ.get("HIT_CLIP_CANDIDATE_CACHE")
                or store.home() / "vendor" / "clip-candidate").expanduser().resolve()


def supported() -> bool:
    return platform.system() == "Darwin" and platform.machine() == "arm64"


def _signatures(model: Path) -> dict:
    found = {}
    for item in MANIFEST["files"]:
        path = model / item["path"]
        try:
            s = path.stat()
        except OSError:
            continue
        if path.is_file() and not path.is_symlink() and s.st_size == item["bytes"]:
            found[item["path"]] = [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]
    return found


def _verified(path: Path, item: dict) -> bool:
    try:
        if path.stat().st_size != item["bytes"]:
            return False
        if "sha256" in item:
            with path.open("rb") as stream:
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
            return actual == item["sha256"]
        content = path.read_bytes()
        tagged = f"blob {len(content)}\0".encode() + content
        return hashlib.sha1(tagged, usedforsecurity=False).hexdigest() == item["git_oid"]
    except OSError:
        return False


def _receipt(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError, UnicodeError):
        return None


def _runtime_pins(runtime: Path) -> bool:
    if not runtime.is_file() or not os.access(runtime, os.X_OK):
        return False
    location = runtime.parent.parent / "lib" / "python3.12" / "site-packages"
    for name, version in REQUIREMENTS.items():
        metadata = location / f"{name.lower().replace('-', '_')}-{version}.dist-info" / "METADATA"
        try:
            if f"\nVersion: {version}\n" not in metadata.read_text():
                return False
        except (OSError, UnicodeError):
            return False
    return True


def status(cache=None, verify=False) -> dict:
    cache = cache_dir(cache)
    runtime = cache / "runtime" / "bin" / "python"
    model = cache / "model"
    all_files = [item["path"] for item in MANIFEST["files"]]
    signatures = _signatures(model)
    missing = [name for name in all_files if name not in signatures]
    receipt = _receipt(cache / "verified.json")
    registered = not missing and receipt == {"revision": MANIFEST["revision"], "files": signatures}
    invalid = []
    if verify:
        invalid = [item["path"] for item in MANIFEST["files"]
                   if item["path"] in signatures and not _verified(model / item["path"], item)]
        fresh = signatures == _signatures(model)
        verified = not missing and not invalid and fresh
    else:
        verified = registered
    runtime_ready = _runtime_pins(runtime)
    platform_ready = supported()
    return {"supported": platform_ready, "ready": bool(platform_ready and registered and verified and runtime_ready),
            "model_verified": bool(verified), "model_registered": bool(registered), "runtime_ready": runtime_ready,
            "missing_files": missing, "invalid_files": invalid, "cache": str(cache),
            "runtime": str(runtime) if runtime_ready else None, "requirements": REQUIREMENTS,
            "model_path": str(model), "model_repo": MANIFEST["repo"], "model_license": MANIFEST["license"],
            "model_revision": MANIFEST["revision"], "model_files": MANIFEST["files"],
            "setup_command": SETUP if platform_ready else None}


def _download(url: str, path: Path, size: int):
    request = urllib.request.Request(url, headers={"User-Agent": "Hit candidate setup"})
    with urllib.request.urlopen(request, timeout=90) as response, path.open("wb") as stream:
        remaining = size
        while remaining:
            data = response.read(min(2 ** 20, remaining))
            if not data:
                break
            stream.write(data)
            remaining -= len(data)
        if response.read(1) or remaining:
            raise store.HitError("model_download", f"Unexpected byte count for {path.name}.")


def _materialize(item: dict, model: Path, adopt: Path | None, offline: bool):
    dest = model / item["path"]
    if dest.is_file() and not dest.is_symlink() and _verified(dest, item):
        return
    if offline and adopt is None:
        raise store.HitError("needs_setup", f"Missing verified {item['path']}. Supply --adopt-model or allow a download.")
    with tempfile.TemporaryDirectory(prefix=".asset-", dir=model) as scratch:
        path = Path(scratch) / dest.name
        if adopt is not None:
            source = adopt / item["path"]
            if not source.is_file():
                raise store.HitError("invalid_model", f"Adoption source is missing {item['path']}.")
            result = subprocess.run(["/bin/cp", "-c", str(source), str(path)], capture_output=True)
            if result.returncode:
                shutil.copyfile(source, path)
        else:
            url = f"https://huggingface.co/{MANIFEST['repo']}/resolve/{MANIFEST['revision']}/{item['path']}"
            _download(url, path, item["bytes"])
        if not _verified(path, item):
            raise store.HitError("invalid_model", f"{item['path']} failed verification against the pinned revision.")
        os.replace(path, dest)


def _run_setup(command: list[str]):
    result = subprocess.run(command, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if result.returncode:
        raise store.HitError("candidate_setup", (result.stderr or result.stdout).strip()[-1800:])


def setup(cache=None, *, adopt=None, offline=False) -> dict:
    if not supported():
        raise store.HitError("unsupported_platform", "The candidate reviewer requires Apple Silicon macOS.")
    import fcntl

    cache = cache_dir(cache)
    cache.mkdir(parents=True, exist_ok=True)
    adopt = adopt.expanduser().resolve() if adopt else None
    with (cache / "setup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = status(cache)
        if current["ready"]:
            return current
        model = cache / "model"
        model.mkdir(exist_ok=True)
        for item in MANIFEST["files"]:
            _materialize(item, model, adopt, offline)
        # Every file was checked against the pinned manifest above.
        with tempfile.NamedTemporaryFile("w", prefix=".verified-", dir=cache, delete=False) as stream:
            temp = Path(stream.name)
            json.dump({"revision": MANIFEST["revision"], "files": _signatures(model)}, stream)
        try:
            os.replace(temp, cache / "verified.json")
        finally:
            temp.unlink(missing_ok=True)
        if not current["runtime_ready"]:
            uv = shutil.which("uv")
            if not uv:
                raise store.HitError("missing_tool", "Install uv to prepare the isolated candidate runtime.")
            flags = ["--no-config", *(["--offline"] if offline else [])]
            runtime = cache / "runtime"
            if not (runtime / "bin" / "python").is_file():
                _run_setup([uv, *flags, "venv", "--python", "3.12", str(runtime)])
            _run_setup([uv, *flags, "pip", "install", "--python", str(runtime / "bin" / "python"),
                        "--default-index", "https://pypi.org/simple",
                        *(f"{name}=={version}" for name, version in REQUIREMENTS.items())])
        result = status(cache)
        if not result["ready"]:
            raise store.HitError("candidate_setup", "The candidate runtime or model did not pass local readiness checks.")
        return result
