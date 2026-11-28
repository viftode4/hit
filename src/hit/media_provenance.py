"""Carry explicit generated-picture provenance with the matching media bytes."""
from __future__ import annotations

import json
from pathlib import Path

from . import ext_media as media, store

def _read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        with path.open("rb") as source:
            data = source.read(65537)
        value = json.loads(data) if len(data) <= 65536 else None
    except (OSError, ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def sidecar(path: Path) -> Path:
    return path.with_name(path.name + ".hit-provenance.json")


def has_sidecar(path: Path, digest: str) -> bool:
    marker = _read_json(sidecar(path))
    if (marker.get("version") == 1 and marker.get("ai_generated") is True
            and marker.get("media_sha256") == digest):
        return True
    # Existing hit generate clip exports already carry this exact-byte receipt.
    if path.name == "clip.mp4":
        receipt = _read_json(path.with_name("generation.json"))
        return receipt.get("ai_generated") is True and receipt.get("video_sha256") == digest
    return False


def from_probe(probe: dict) -> bool:
    picture, _ = media._streams(probe)
    if not picture:
        return False
    tags = probe.get("format", {}).get("tags", {})
    comment = tags.get("comment", "")
    if not isinstance(comment, str) or len(comment) > 4096:
        return False
    try:
        marker = json.loads(comment)
    except (ValueError, RecursionError):
        return False
    return isinstance(marker, dict) and marker.get("ai_generated") is True


def source_paths(command: str, source):
    """Inspect pixels feeding the edit, without following analysis or audio references."""
    if command == "compose" and isinstance(source, dict):
        shots = source.get("shots")
        if not isinstance(shots, list):
            return []
        return [Path(shot["source"]) for shot in shots
                if isinstance(shot, dict) and isinstance(shot.get("source"), str)]
    if command == "mix" and isinstance(source, dict):
        path = source.get("video")
        return [Path(path)] if isinstance(path, str) else []
    if command != "generate clip" and isinstance(source, str):
        return [Path(source)]
    return []


def marked(path: Path, digest: str, memo: dict) -> bool:
    # Recheck sidecars before using caches. Embedded metadata depends on the media digest.
    if has_sidecar(path, digest):
        return True
    key = ("ai_generated", path, digest)
    if key not in memo:
        try:
            memo[key] = from_probe(media._probe(path))
        except store.HitError:
            memo[key] = False
    return memo[key]


def write(path: Path, digest: str) -> Path:
    marker = sidecar(path)
    body = {"version": 1, "media_sha256": digest, "ai_generated": True}
    media._write(marker, json.dumps(body) + "\n")
    return marker
