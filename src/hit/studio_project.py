"""On-disk media, motion reviews, and exports for Hit Studio."""

from __future__ import annotations

import json
import re
import tempfile
import threading
from difflib import get_close_matches
from pathlib import Path
from uuid import uuid4

from . import ext_clips, ext_media as media, store

IMAGES = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
VIDEOS = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
ID = re.compile(r"[0-9a-f]{16}")
EFFECT_LABELS = {"none": "Reel", "light-sweep": "Light sweep", "prism": "Prism",
                 "glass": "Liquid Glass", "impact": "Impact Pulse", "film": "Film Look"}


def _new_id():
    return uuid4().hex[:16]


def _reject(message):
    raise store.HitError("invalid_payload", message)


def _reject_unknown(value, fields, name):
    unknown = sorted(value.keys() - fields)
    if unknown:
        key = unknown[0]
        match = get_close_matches(key, sorted(fields), n=1)
        hint = f" Did you mean {match[0]!r}?" if match else f" Fields are {', '.join(sorted(fields))}."
        _reject(f"Unknown {name} field {key!r}.{hint}")


def _json(path, value):
    media._write(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def source_details(source):
    suffix = source.suffix.lower()
    if suffix not in IMAGES | VIDEOS:
        _reject("Choose an MP4, MOV, WebM, MKV, JPEG, PNG, WebP or HEIC file.")
    probe = media._probe(source)
    video, _ = media._streams(probe)
    kind = "image" if suffix in IMAGES else "video"
    duration = media._number(probe.get("format", {}).get("duration")) if kind == "video" else 4
    if not video or not duration or duration <= 0:
        _reject("Could not find a usable picture stream and duration.")
    return video, kind, duration


def normalize_shot(source, kind, duration, raw, *, pending=()):
    start, end = (None if key in pending else media._number(raw.get(key)) for key in ("start", "end"))
    fit, effect, title = raw.get("fit", "pad"), raw.get("effect", "none"), raw.get("title", "")
    strength = media._number(raw.get("strength", 0.55))
    mute = raw.get("mute", False)
    if ((start is None and "start" not in pending) or (end is None and "end" not in pending)
            or (start is not None and start < 0)
            or (end is not None and end - (start or 0) < 0.1 - 1e-9)):
        _reject("Give each shot at least 0.1 seconds.")
    if fit not in ("pad", "fill"):
        _reject(f"Unknown framing {fit!r}. Use pad or fill.")
    if not isinstance(effect, str) or effect not in EFFECT_LABELS:
        _reject(f"Unknown shot effect {effect!r}. Choose {', '.join(sorted(EFFECT_LABELS))}. "
                "Use look.effect for the full shader list in hit schema.")
    if strength is None or not 0 <= strength <= 1:
        _reject("Set effect strength between 0 and 1.")
    if not isinstance(title, str) or len(title) > 72 or not isinstance(mute, bool):
        _reject("Keep each title within 72 characters and use a boolean mute value.")
    if kind == "image":
        if start not in (None, 0) or (end is not None and (end != int(end) or not 3 <= end <= 12)):
            _reject("Set each still to a whole duration between 3 and 12 seconds.")
    elif kind == "video":
        if ((end is not None and end > duration + 0.001) or effect == "light-sweep"
                or (end is None and start is not None and duration - start < 0.1 - 1e-9)):
            _reject("Set video trims within the source. The light sweep is for stills.")
        if end is not None:
            end = min(end, duration)
    latest_end = end if end is not None else (12 if kind == "image" else duration)
    max_length = float("inf") if latest_end is None else latest_end - (start or 0)
    fade_out = media._number(raw.get("fade_out", 0))
    if fade_out is None or not 0 <= fade_out <= min(2, max_length):
        _reject("The audio fade must fit inside the shot and be at most two seconds.")
    reframe = raw.get("reframe", [])
    if not isinstance(reframe, list) or len(reframe) > 12 or (reframe and (kind == "image" or fit != "fill")):
        _reject("Use up to 12 crop keyframes on a video shot with fill framing.")
    points = []
    for point in reframe:
        if not isinstance(point, dict):
            _reject("A crop keyframe needs at, x and y values.")
        _reject_unknown(point, {"at", "x", "y"}, "crop keyframe")
        at, x, y = (media._number(point.get(key)) for key in ("at", "x", "y"))
        if (at is None or not 0 <= at <= max_length or (points and at <= points[-1]["at"])
                or x is None or not 0 <= x <= 1 or y is None or not 0 <= y <= 1):
            _reject("Use increasing shot-relative times and crop coordinates from 0 to 1.")
        points.append({"at": at, "x": x, "y": y})
    return dict(source=source, kind=kind, start=start, end=end, fit=fit, effect=effect,
                title=title.strip(), strength=strength, mute=mute, fade_out=fade_out, reframe=points,
                **({"trim_limit": max_length} if pending else {}))


def shot_list(raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= 12 or not all(isinstance(s, dict) for s in raw):
        _reject("Add between 1 and 12 shots to your sequence.")
    return raw


def edit_duration(shots):
    duration = sum(shot["end"] - shot["start"] for shot in shots)
    if duration > 180:
        _reject("Keep the edit at 180 seconds or less.")
    return duration


def serializable_shots(shots):
    return [{**shot, "source": str(shot["source"])} for shot in shots]


def render_bundle(shots, directory, name, *, post=None, cache=None):
    from .studio_render import render_sequence
    from .studio_vedit import write_vedit

    options = {}
    if post is None:
        result = render_sequence(shots, directory)
    else:
        from . import studio_post

        result = (studio_post.render(shots, post, directory) if cache is None else
                  studio_post.render(shots, post, directory, cache=cache))
        options = studio_post.recipe_options(post)
    write_vedit(directory / "timeline.vedit.json", shots)
    data = {"version": 1, "name": name, **result, **options, "shots": serializable_shots(shots)}
    _json(directory / "edit.json", {key: value for key, value in data.items() if key != "cache"})
    return data


class Project:
    def __init__(self, directory):
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.index = directory / "library.json"
        self.draft = directory / "draft.json"
        self.assets = media._json(self.index).get("assets", {}) if self.index.is_file() else {}
        self.lock = threading.RLock()
        self.render_lock = threading.Lock()

    def _asset(self, identifier):
        if not isinstance(identifier, str) or not ID.fullmatch(identifier) or identifier not in self.assets:
            _reject("Choose media from this project.")
        asset = self.assets[identifier]
        if not Path(asset["source"]).is_file():
            _reject(f'The source file for {asset["name"]} moved. Import it again from its new location.')
        return asset

    def _asset_view(self, key, asset):
        return {"id": key, "name": asset["name"], "kind": asset["kind"], "duration": asset["duration"],
                "url": f"/media/{key}", "thumbnail": f"/thumbnail/{key}"}

    def add(self, source, name=None, identifier=None):
        source = media._file(source)
        suffix = source.suffix.lower()
        with self.lock:
            for key, asset in self.assets.items():
                if asset["source"] == str(source):
                    return self._asset_view(key, asset)
        video, kind, duration = source_details(source)
        key = identifier or _new_id()
        proxy = None
        ffmpeg = media._tool("ffmpeg")
        media_dir = self.directory / "media"
        media_dir.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".import-", dir=media_dir) as scratch:
            scratch = Path(scratch)
            thumbnail = scratch / "thumb.jpg"
            media._run([ffmpeg, "-v", "error", "-nostdin", "-i", str(source), "-map", f"0:{video['index']}",
                        "-frames:v", "1", "-vf", "scale=320:320:force_original_aspect_ratio=decrease",
                        "-q:v", "4", str(thumbnail)])
            if suffix in {".heic", ".heif"}:
                proxy = scratch / "browser.jpg"
                media._run([ffmpeg, "-v", "error", "-nostdin", "-i", str(source), "-frames:v", "1",
                            "-vf", "scale=1080:1080:force_original_aspect_ratio=decrease", str(proxy)])
            elif kind == "video" and (suffix not in {".mp4", ".m4v", ".webm"}
                                       or video.get("codec_name") not in {"h264", "vp8", "vp9", "av1"}):
                proxy = scratch / "browser.mp4"
                media._run([ffmpeg, "-v", "error", "-nostdin", "-i", str(source), "-map", f"0:{video['index']}",
                            "-map", "0:a:0?", "-vf",
                            "scale=720:720:force_original_aspect_ratio=decrease:force_divisible_by=2",
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-pix_fmt", "yuv420p",
                            "-c:a", "aac", "-movflags", "+faststart", str(proxy)])
            thumb_path = thumbnail.replace(media_dir / f"{key}.jpg")
            proxy_path = proxy.replace(media_dir / f"{key}-proxy{proxy.suffix}") if proxy else source
        asset = {"source": str(source), "name": name or source.name, "kind": kind, "duration": duration,
                 "media": str(proxy_path), "thumbnail": str(thumb_path)}
        with self.lock:
            updated = self.assets | {key: asset}
            _json(self.index, {"assets": updated})
            self.assets = updated
        return self._asset_view(key, asset)

    def import_media(self, reader, length, name):
        suffix = Path(name).suffix.lower()
        if suffix not in IMAGES | VIDEOS:
            _reject("Choose a supported video or image file.")
        key = _new_id()
        inbox = self.directory / "imports"
        inbox.mkdir(exist_ok=True)
        target = inbox / f"{key}{suffix}"
        try:
            with target.open("xb") as output:
                remaining = length
                while remaining:
                    chunk = reader.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        _reject("The import stopped before the file was received.")
                    output.write(chunk)
                    remaining -= len(chunk)
            return self.add(target, name, identifier=key)
        except (OSError, store.HitError):
            target.unlink(missing_ok=True)
            raise

    def state(self):
        with self.lock:
            assets = [self._asset_view(key, asset) for key, asset in self.assets.items()
                      if Path(asset["source"]).is_file()]
        manifests = (self.directory / "exports").glob("*/edit.json")
        exports = [self._export_view(path.parent, media._json(path))
                   for path in sorted(manifests, key=lambda path: path.stat().st_mtime_ns)]
        draft = media._json(self.draft) if self.draft.is_file() else {}
        return {"id": self.directory.name, "assets": assets, "exports": exports,
                "draft": draft.get("shots", []), "draftRevision": draft.get("revision", "")}

    def seed(self, raw, relative_to=None):
        shots = []
        for item in shot_list(raw):
            if not isinstance(item.get("source"), str):
                _reject("A saved shot needs a source path.")
            source = Path(item["source"]).expanduser()
            if relative_to and not source.is_absolute():
                source = relative_to / source
            asset = self.add(source)
            raw_shot = {**item, "asset": asset["id"]}
            shot = self._shot(raw_shot)
            shots.append({k: shot[k] for k in ("start", "end", "fit", "title", "effect", "strength", "mute",
                                              "fade_out", "reframe")}
                         | {"asset": asset["id"]})
        edit_duration(shots)
        _json(self.draft, {"shots": shots, "revision": _new_id()})

    def scan(self, identifier):
        asset = self._asset(identifier)
        if asset["kind"] != "video":
            _reject("Find moments in a video.")
        output = self.directory / "scans" / identifier
        with self.render_lock:
            manifest = output / "scan.json"
            if not manifest.is_file():
                ext_clips.scan_file(Path(asset["source"]), output, before=1.5, after=1.5)
            candidates = media._json(manifest)["candidates"]
        for item in candidates:
            for frame in item["frames"]:
                frame["url"] = f'/frame/{identifier}/{frame.pop("image")}'
        return {"candidates": candidates}

    def _shot(self, raw):
        asset = self._asset(raw.get("asset"))
        return normalize_shot(Path(asset["source"]), asset["kind"], asset["duration"], raw)

    def export(self, raw):
        shots = [self._shot(shot) for shot in shot_list(raw)]
        edit_duration(shots)
        root = self.directory / "exports"
        root.mkdir(exist_ok=True)
        identifier = _new_id()
        output = root / identifier
        with self.render_lock, tempfile.TemporaryDirectory(prefix=".render-", dir=root) as scratch:
            staging = Path(scratch) / "result"
            staging.mkdir()
            label = EFFECT_LABELS[shots[0]["effect"]] if len(shots) == 1 else "Reel"
            data = render_bundle(shots, staging, f"{label} · {identifier[:6]}")
            staging.rename(output)
        return self._export_view(output, data)

    def _export_view(self, directory, data):
        url = f"/export/{directory.name}"
        result = {k: data[k] for k in ("name", "duration", "checks")}
        result.update(url=f"{url}/preview.mp4", download=f"{url}/preview.mp4?download=1",
                      edit=f"{url}/edit.json?download=1", path=str(directory / "preview.mp4"))
        if (directory / "timeline.mlt").is_file():
            result["timeline"] = f"{url}/timeline.mlt?download=1"
        if (directory / "timeline.vedit.json").is_file():
            result["vedit"] = f"{url}/timeline.vedit.json?download=1"
        return result

    def file(self, path):
        parts = path.strip("/").split("/")
        if len(parts) not in (2, 3) or not ID.fullmatch(parts[1]):
            return None
        group, key = parts[:2]
        if len(parts) == 2 and group in ("media", "thumbnail"):
            asset = self.assets.get(key)
            return Path(asset[group]) if asset else None
        if len(parts) == 3:
            name = parts[2]
            if group == "frame" and re.fullmatch(r"moment-\d+-\d+\.jpg", name):
                return self.directory / "scans" / key / name
            if group == "export" and name in ("preview.mp4", "timeline.mlt", "edit.json", "timeline.vedit.json"):
                return self.directory / "exports" / key / name
        return None
