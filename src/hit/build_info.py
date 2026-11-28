"""Read identity from the installed distribution that owns this module."""
from importlib import metadata
import json
from pathlib import Path
import re


def build_identity():
    unknown = {"commit": None, "dirty": None}
    try:
        installed = metadata.distribution("hit-social")
        if Path(installed.locate_file("hit")).resolve() != Path(__file__).resolve().parent:
            return unknown
        raw = installed.read_text("extra_metadata/hit_social_build.json")
        record = json.loads(raw) if raw else None
    except (metadata.PackageNotFoundError, OSError, TypeError, ValueError):
        return unknown
    if not isinstance(record, dict):
        return unknown
    commit, dirty = record.get("commit"), record.get("dirty")
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}([0-9a-f]{24})?", commit):
        return unknown
    return {"commit": commit, "dirty": dirty if isinstance(dirty, bool) else None}


def version_banner(version):
    identity = build_identity()
    commit = identity["commit"] or "unknown"
    dirty = ", dirty" if identity["dirty"] else ""
    return f"hit {version} (build {commit}{dirty})"
