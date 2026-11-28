"""Fetch optional matte weights into a local cache after checking their identity."""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

from . import ext_media as media
from . import store


def verified(path: Path, size: int, digest: str) -> bool:
    if not path.is_file() or path.stat().st_size != size:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == digest


def fetch(path: Path, url: str, size: int, digest: str) -> None:
    if verified(path, size, digest):
        return
    curl = media._tool("curl")
    with tempfile.TemporaryDirectory(prefix=".hit-matte-model-", dir=path.parent) as work:
        staged = Path(work) / path.name
        media._run([curl, "--fail", "--location", "--silent", "--show-error", "--retry", "2",
                    "--connect-timeout", "20", "--max-time", "900", "--max-filesize", str(size),
                    "--output", str(staged), url])
        if not verified(staged, size, digest):
            raise store.HitError("invalid_model", f"{path.name} failed SHA-256 verification")
        staged.replace(path)
