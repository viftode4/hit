"""Export a rough cut for vedit 0.6.0 using original media and source times."""

from __future__ import annotations

import json
from pathlib import Path

from . import ext_media as media
from .clip_timeline import _ratio


def _source_entry(source: Path, kind: str, media_id: str) -> dict:
    probe = media._probe(source)
    video, audio = media._streams(probe)
    width, height = video.get("width", 0), video.get("height", 0)
    rotation = next(
        (entry["rotation"] for entry in video.get("side_data_list", []) if "rotation" in entry),
        video.get("tags", {}).get("rotate"),
    )
    if (media._number(rotation) or 0) % 180 == 90:
        width, height = height, width
    fps = _ratio(video.get("avg_frame_rate")) or _ratio(video.get("r_frame_rate"))
    duration = media._number(probe.get("format", {}).get("duration")) if kind == "video" else 0
    return {
        "id": media_id, "path": str(source), "kind": kind, "name": source.name,
        "duration": duration or 0, "width": width, "height": height, "fps": float(fps or 0),
        "has_audio": bool(audio), "sample_rate": int(media._number(audio.get("sample_rate")) or 0),
        "channels": audio.get("channels", 0), "acodec": audio.get("codec_name", ""),
        "vcodec": video.get("codec_name", ""), "pix_fmt": video.get("pix_fmt", ""),
    }


def write_vedit(path: Path, shots: list[dict]) -> None:
    """Write an editable sequence. Titles and effects stay in the Hit edit."""
    sources = {}
    clips = []
    position = 0.0
    for index, shot in enumerate(shots, start=1):
        source = Path(shot["source"]).resolve()
        if source not in sources:
            sources[source] = _source_entry(source, shot["kind"], f"m{index:08x}")
        duration = shot["end"] - shot["start"]
        clips.append({
            "id": f"c{index:08x}", "media": sources[source]["id"], "name": source.name,
            "start": position, "in": shot["start"], "duration": duration,
            "fit": {"pad": "contain", "fill": "cover"}[shot["fit"]],
        })
        position += duration

    project = {
        "version": 1, "name": "Hit Studio Reel",
        "settings": {"width": media.W, "height": media.H, "fps": media.FPS},
        "media": list(sources.values()),
        "tracks": [{"id": "V1", "name": "V1", "kind": "video", "clips": clips}],
    }
    media._write(path, json.dumps(project, ensure_ascii=False, indent=2) + "\n")
