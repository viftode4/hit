"""Opt-in, content-addressed intermediates for `hit compose`."""

from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import os
import platform
import shutil
import stat
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

from . import ext_media as media, store

ROOT = Path(__file__).parent
RENDER_FILES = (
    "studio_shot_cache.py", "studio_post.py", "studio_render.py", "ext_media.py", "ext_effects.py",
    "speed_ramp.py", "studio_shader.py", "shaders/studio.swift", "shaders/studio.metal",
    "studio_masks.py", "vision_matte.swift", "studio_matte_model.py", "studio_sam2.py", "sam2_worker.py",
    "studio_rvm.py", "rvm_matte.swift", "ext_parallax.py", "parallax_setup.py", "parallax_warp.py",
    "parallax_depth.swift",
)


class ShotCache:
    def __init__(self, directory: Path, output: Path):
        self.directory = directory.expanduser().resolve()
        if self.directory.is_relative_to(output.expanduser().resolve()):
            raise store.HitError("invalid_payload", "Choose a cache directory outside the new edit output.")
        self.entries = self.directory / "compose-shots-v1"
        self.entries.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self.entries.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise store.HitError("invalid_payload", "The compose shot cache needs a private local directory.")
        self.hits = self.misses = 0
        self.hashes = {}
        self.tools = {
            "renderers": [self._digest(ROOT / name) for name in RENDER_FILES],
            "host": [platform.platform(), platform.node()],
            "profile": [media.W, media.H, media.FPS],
            "ffmpeg": [media._run([media._tool(name), "-version"]).stdout for name in ("ffmpeg", "ffprobe")],
            "environment": [os.getenv(key) for key in ("PYTHONHOME", "PYTHONPATH", "DYLD_LIBRARY_PATH", "FONTCONFIG_FILE")],
        }

    def report(self):
        return {"directory": str(self.directory), "hits": self.hits, "misses": self.misses}

    def _digest(self, path):
        with path.open("rb") as file:
            info = os.fstat(file.fileno())
            stamp = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            if stamp not in self.hashes:
                self.hashes[stamp] = hashlib.file_digest(file, "sha256").hexdigest()
            return self.hashes[stamp]

    def _tree(self, path):
        members = []
        for item in sorted(path.rglob("*")):
            if item.is_file():
                members.append((item.relative_to(path).as_posix(), self._digest(item)))
            elif item.is_symlink():
                # rglob does not walk subdirectory symlinks. Do not reuse an incomplete model fingerprint.
                raise OSError(f"unresolved member in model bundle: {item}")
        if not members:
            raise FileNotFoundError(path)
        return members

    def _python(self, path):
        command = [str(path), "-c", "import importlib.metadata as m, json, sys; "
                   "print(json.dumps([sys.version, sorted((d.metadata['Name'] or '', d.version or '') "
                   "for d in m.distributions())]))"]
        try:
            return [self._digest(path), media._run(command).stdout]
        except store.HitError:
            raise OSError(f"could not identify Python runtime {path}") from None

    def _models(self, shot):
        versions = {}
        backend = shot.get("subject", {}).get("backend", "vision")
        if backend == "sam2":
            from . import studio_sam2 as sam

            checkpoint = sam.CACHE / sam.CHECKPOINT
            versions[backend] = [self._digest(checkpoint), self._digest(checkpoint.with_suffix(".safetensors.json")),
                                 self._python(sam.PYTHON)]
        elif backend == "rvm":
            from . import studio_rvm as rvm

            versions[backend] = [self._digest(rvm.CACHE / rvm.MODEL), self._tree(rvm.COMPILED)]
        if "parallax" in shot:
            from . import parallax_setup

            parallax = shot["parallax"]
            try:
                installed = parallax_setup.installed()
            except store.HitError:
                installed = {}
            model = parallax.get("model", installed.get("compiled_model"))
            if model is None:
                raise FileNotFoundError("parallax model")
            python = Path(parallax.get("python", installed.get("python", sys.executable)))
            infer = installed.get("infer")
            versions["parallax"] = [self._tree(Path(model).resolve()), self._python(python),
                                    self._digest(infer) if infer is not None else None]
        return versions

    def key(self, shot):
        try:
            dependencies = self._models(shot)
            source = shot["source"]
            content = self._digest(source)
        except OSError:
            # Let the renderer report missing or unreadable dependencies in context.
            return None
        options = {key: value for key, value in shot.items() if key not in {"source", "transition"}}
        if "parallax" in options:
            options["parallax"] = {"strength": options["parallax"]["strength"]}
        value = [content, source.suffix.lower(), options, dependencies, self.tools]
        return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()

    @contextmanager
    def _lock(self):
        fd = os.open(self.entries / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise store.HitError("invalid_payload", "Invalid compose shot cache lock file.")
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def restore(self, key, destination, frames, has_subject):
        manifest = self.entries / f"{key}.json"
        clip = self.entries / f"{key}.mov"
        with self._lock():
            if any(path.is_symlink() or not path.is_file() for path in (manifest, clip)):
                return None
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
                steps, metrics = data["steps"], data["metrics"]
                valid = (data["key"] == key and isinstance(steps, list) and steps[-1]["frames"] == frames
                         and all(isinstance(step["stage"], str) and isinstance(step["wall_seconds"], (int, float))
                                 for step in steps)
                         and (not has_subject and metrics is None or has_subject and isinstance(metrics, dict)
                              and metrics["backend"] in {"vision", "sam2", "rvm"}
                              and metrics["summary"]["tracked_frames"] > 0 and metrics["review_reasons"] == [])
                         and data["sha256"] == self._digest(clip))
            except (ValueError, KeyError, TypeError, IndexError, OSError):
                return None
            if not valid:
                return None
            try:
                os.link(clip, destination)
            except OSError as exc:
                if exc.errno != errno.EXDEV:
                    raise
                shutil.copyfile(clip, destination)
        return steps, metrics

    def save(self, key, clip, steps, metrics):
        with tempfile.TemporaryDirectory(prefix=".render-", dir=self.entries) as scratch:
            staged = Path(scratch) / "shot.mov"
            try:
                os.link(clip, staged)
            except OSError as exc:
                if exc.errno != errno.EXDEV:
                    raise
                shutil.copyfile(clip, staged)
            receipt = staged.with_suffix(".json")
            receipt.write_text(json.dumps({"key": key, "sha256": self._digest(staged),
                                           "steps": steps, "metrics": metrics}) + "\n", encoding="utf-8")
            with self._lock():
                staged.replace(self.entries / f"{key}.mov")
                receipt.replace(self.entries / f"{key}.json")
