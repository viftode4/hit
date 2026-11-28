"""Collect attributed examples and rank them against each account's baseline."""
from __future__ import annotations

import csv
import json
import math
import re
import subprocess
import tempfile
from pathlib import Path
from statistics import median

from . import store

COMMANDS = {
    "swipe shorts": "Read YouTube Shorts counts and optional spoken hooks without video downloads",
    "swipe add": "Record hand-collected reels from flags, TSV or JSON",
    "swipe rank": "Rank captured, Shorts and scouted examples by their account's baseline",
}


def register(sub, common, account) -> None:
    swipe = sub.add_parser("swipe", help="Collect and rank research examples")
    actions = swipe.add_subparsers(dest="action", required=True)
    p = actions.add_parser("shorts", parents=[common], help=COMMANDS["swipe shorts"])
    p.add_argument("--channel", required=True)
    p.add_argument("--limit", type=int, default=40)
    p.add_argument("--hooks", type=int, default=0)
    p = actions.add_parser("add", parents=[common], help=COMMANDS["swipe add"])
    p.add_argument("--file", help="TSV with column headers or a JSON list")
    for field in ("name", "hook", "url", "cta", "note"):
        p.add_argument(f"--{field}")
    for field in ("followers", "views"):
        p.add_argument(f"--{field}", type=int)
    p.add_argument("--median", type=float)
    p.add_argument("--seconds", type=float)
    p.add_argument("--platform", choices=("instagram", "tiktok", "youtube"))
    p = actions.add_parser("rank", parents=[common], help=COMMANDS["swipe rank"])
    p.add_argument("--min-multiple", type=float, default=1.5)
    p.add_argument("--top", type=int, default=30)
    p.add_argument("--near-followers", type=int)
    p.add_argument("--write", action="store_true")


def _handle(value):
    name = (value or "").strip().lstrip("@").lower()
    if not re.fullmatch(r"[\w.-]+", name) or name in (".", ".."):
        raise store.HitError("invalid_payload", "use an account handle, without a URL or path")
    return name


def _number(value, field, integer=False):
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        raise store.HitError("invalid_payload", f"{field} must be a non-negative number") from None
    if isinstance(value, bool) or not math.isfinite(number) or number < 0 or (integer and not number.is_integer()):
        raise store.HitError("invalid_payload", f"{field} must be a non-negative {'integer' if integer else 'number'}")
    return int(number) if integer else number


def _multiple(views, baseline):
    return views / baseline if views is not None and baseline else None


def _label(multiple):
    if multiple is None:
        return None
    return "study" if multiple >= 5 else "signal" if multiple >= 3 else "normal"


def _execute(argv, runner=None):
    try:
        result = (runner or subprocess.run)(argv, capture_output=True, text=True, timeout=180)
    except FileNotFoundError:
        raise store.HitError("tool_not_found", "yt-dlp is not installed") from None
    except (OSError, subprocess.TimeoutExpired):
        raise store.HitError("tool_error", "yt-dlp could not finish the read") from None
    if result.returncode:
        raise store.HitError("tool_error", f"yt-dlp could not complete the read (exit {result.returncode})")
    return result.stdout


def _caption_hook(body):
    words = []
    seen = set()
    for event in body.get("events", []):
        start = event.get("tStartMs")
        if start is None:
            continue
        for segment in event.get("segs", []):
            stamp = start + (segment.get("tOffsetMs") or 0)
            word = segment.get("utf8", "").strip()
            # Auto-captions can repeat the same timed segment in rolling events.
            if 0 <= stamp < 3000 and word and (stamp, word) not in seen:
                seen.add((stamp, word))
                words.append((stamp, word))
    return " ".join(word for _, word in sorted(words, key=lambda item: item[0])) or None


def _hook(url, runner=None):
    with tempfile.TemporaryDirectory(prefix="hit-hook-") as directory:
        _execute(["yt-dlp", "--ignore-config", "--no-cache-dir", "--no-playlist",
                  "--skip-download", "--write-auto-subs", "--sub-langs", "en.*",
                  "--sub-format", "json3", "-o", str(Path(directory) / "hook.%(ext)s"), url], runner)
        files = sorted(Path(directory).glob("hook*.json3"),
                       key=lambda p: (p.name != "hook.en.json3", p.name))
        for path in files:
            try:
                hook = _caption_hook(json.loads(path.read_text(encoding="utf-8")))
            except (ValueError, TypeError, AttributeError):
                continue
            if hook:
                return hook
    return None


def shorts(channel, limit=40, hooks=0, runner=None):
    name = _handle(channel)
    if limit <= 0 or hooks < 0:
        raise store.HitError("invalid_payload", "limit must be positive and hooks non-negative")
    raw = _execute(["yt-dlp", "--ignore-config", "--no-cache-dir", "--skip-download",
                    "--flat-playlist", "--playlist-end", str(limit), "-J",
                    f"https://www.youtube.com/@{name}/shorts"], runner)
    try:
        body = json.loads(raw)
    except (ValueError, TypeError):
        raise store.HitError("invalid_json", "yt-dlp returned invalid JSON") from None
    if not isinstance(body, dict) or not isinstance(body.get("entries"), list):
        raise store.HitError("invalid_payload", "yt-dlp returned no Shorts playlist")
    media = []
    for item in body["entries"][:limit]:
        if not isinstance(item, dict):
            continue
        video_id = item.get("id")
        url = f"https://www.youtube.com/watch?v={video_id}" if video_id else None
        media.append({"id": video_id, "url": url, "title": item.get("title"),
                      "views": _number(item.get("view_count"), "views", True),
                      "seconds": _number(item.get("duration"), "seconds"), "hook": None})
    counts = [m["views"] for m in media if m["views"] is not None]
    baseline = median(counts) if counts else None
    for item in media:
        item.update(multiple=_multiple(item["views"], baseline), basis="views")
        item["label"] = _label(item["multiple"])
    media.sort(key=lambda m: (m["multiple"] is not None, m["multiple"] or 0), reverse=True)
    warnings = []
    for item in [m for m in media if m["multiple"] is not None and m["url"]][:hooks]:
        try:
            item["hook"] = _hook(item["url"], runner)
        except store.HitError as exc:
            warnings.append(f"{item['id']}: {exc.message}")
            continue
        if item["hook"] is None:
            warnings.append(f"{item['id']}: no English auto-caption words before 3 seconds")
    record = {"name": f"@{name}", "channel": name, "platform": "youtube",
              "followers": _number(body.get("channel_follower_count"), "followers", True),
              "captured_at": store.now_iso(), "median": baseline, "media": media, "warnings": warnings}
    path = store.home() / "research" / "swipe" / "shorts" / f"{name}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    store.append_jsonl(path, [record])
    return dict(record, path=str(path))


def _capture(row):
    if not isinstance(row, dict):
        raise store.HitError("invalid_payload", "each captured row must be an object")
    if not isinstance(row.get("hook"), str) or not row["hook"].strip():
        raise store.HitError("invalid_payload", "each captured row needs a hook")
    if not isinstance(row.get("name"), str):
        raise store.HitError("invalid_payload", "each captured row needs a name")
    platform = row.get("platform") or "instagram"
    if platform not in ("instagram", "tiktok", "youtube"):
        raise store.HitError("invalid_payload", "platform must be instagram, tiktok or youtube")
    result = {"name": "@" + _handle(row["name"]), "hook": row["hook"].strip(),
              "platform": platform, "captured_at": store.now_iso()}
    for field in ("followers", "median", "views", "seconds"):
        result[field] = _number(row.get(field), field, field in ("followers", "views"))
    for field in ("url", "cta", "note"):
        value = row.get(field)
        if value is not None and not isinstance(value, str):
            raise store.HitError("invalid_payload", f"{field} must be text")
        result[field] = (value.strip() or None) if value else None
    result.update(multiple=_multiple(result["views"], result["median"]), basis="views")
    result["label"] = _label(result["multiple"])
    return result


def _read_rows(filename):
    path = Path(filename)
    try:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            rows = json.load(stream) if path.suffix.lower() == ".json" else list(csv.DictReader(stream, delimiter="\t"))
    except json.JSONDecodeError:
        raise store.HitError("invalid_json", "capture file is not valid JSON") from None
    if not isinstance(rows, list):
        raise store.HitError("invalid_payload", "JSON capture file must contain a list of rows")
    return rows


def add(rows):
    records = [_capture(row) for row in rows]
    path = store.home() / "research" / "swipe" / "captured.jsonl"
    existing = store.read_jsonl(path)
    urls = {r["url"] for r in existing if r.get("url")}
    hooks = {(_handle(r["name"]), r.get("hook")) for r in existing}
    added = []
    for row in records:
        key = (_handle(row["name"]), row["hook"])
        if (row["url"] and row["url"] in urls) or key in hooks:
            continue
        added.append(row)
        hooks.add(key)
        if row["url"]:
            urls.add(row["url"])
    path.parent.mkdir(parents=True, exist_ok=True)
    store.append_jsonl(path, added)
    return {"added": len(added), "skipped": len(records) - len(added), "path": str(path), "rows": added}


def _media_rows(record, source, fallback_name):
    name = record.get("target") if source == "scout" else record.get("channel")
    name = name or record.get("name") or fallback_name
    media = record.get("media") or []
    counts = [m["views"] for m in media if m.get("views") is not None]
    baseline = record.get("median") if source == "shorts" else median(counts) if counts else None
    return [dict(item, name="@" + _handle(name), followers=record.get("followers"),
                 platform="instagram" if source == "scout" else "youtube", source=source,
                 captured_at=record.get("captured_at"), url=item.get("url") or item.get("permalink"),
                 hook=item.get("hook"), caption=item.get("caption") or "",
                 median=baseline if item.get("basis", "views") == "views" else None)
            for item in media]


def _research_rows():
    root = store.home() / "research"
    rows = [dict(r, source="captured") for r in store.read_jsonl(root / "swipe" / "captured.jsonl")]
    for path in sorted((root / "scout" / "accounts").glob("*.jsonl")):
        records = store.read_jsonl(path)
        if records:
            rows.extend(_media_rows(records[-1], "scout", path.stem))
    for path in sorted((root / "swipe" / "shorts").glob("*.jsonl")):
        latest = {}
        for record in store.read_jsonl(path):
            for row in _media_rows(record, "shorts", path.stem):
                key = row.get("url") or row.get("id") or row.get("title")
                previous = latest.get(key, {})
                # A later counts-only read should keep a hook already transcribed.
                row["hook"] = row.get("hook") or previous.get("hook")
                latest[key] = row
        rows.extend(latest.values())
    return rows


def rank(min_multiple=1.5, top=30, near_followers=None, write=False):
    if not math.isfinite(min_multiple) or min_multiple < 0 or top <= 0 or (near_followers is not None and near_followers <= 0):
        raise store.HitError("invalid_payload", "min-multiple must be non-negative; top and near-followers positive")
    rows = []
    for item in _research_rows():
        row = dict(item)
        row.setdefault("basis", "views")
        row.setdefault("multiple", _multiple(row.get("views"), row.get("median")))
        row["label"] = _label(row["multiple"])
        if row["multiple"] is None or row["multiple"] < min_multiple:
            continue
        followers = row.get("followers")
        if near_followers is not None and (followers is None or not near_followers / 10 <= followers <= near_followers * 10):
            continue
        rows.append(row)
    rows.sort(key=lambda r: r["multiple"], reverse=True)
    # A manually captured example can also occur in the latest scout read.
    seen, unique = set(), []
    for row in rows:
        key = ("url", row["url"]) if row.get("url") else (row.get("platform"), row["name"], row.get("id"), row.get("hook"), row.get("caption"))
        if key not in seen:
            unique.append(row)
            seen.add(key)
    data = {"rows": unique[:top], "total": len(unique), "min_multiple": min_multiple,
            "near_followers": near_followers, "path": None}
    if write:
        path = store.home() / "research" / "swipe.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_markdown(data), encoding="utf-8")
        data["path"] = str(path)
    return data


def _markdown(data):
    lines = ["# Swipe file", "", "Multiples use each account's own baseline; the basis is shown per row.", ""]
    for row in data["rows"]:
        lines += [f"## {row['multiple']:.2f}x {row['label']} · {row['name']} ({row.get('platform')})",
                  f"Basis: {row['basis']}; views: {row.get('views')}; likes: {row.get('likes')}; median views: {row.get('median')}",
                  f"Source: {row['source']}; captured: {row.get('captured_at')}",
                  f"Hook: {row.get('hook') or '(not captured)'}"]
        if row.get("caption"):
            lines.append(f"Caption: {row['caption']}")
        if row.get("url"):
            lines.append(f"URL: {row['url']}")
        for field in ("seconds", "cta", "note"):
            if row.get(field) is not None:
                lines.append(f"{field}: {row[field]}")
        lines.append("")
    return "\n".join(lines) + "\n"


def _human(data):
    if "added" in data:
        return f"Recorded {data['added']}; skipped {data['skipped']} duplicates.\n{data['path']}"
    rows = data.get("rows", data.get("media", []))
    lines = [f"SWIPE  {len(rows)} examples" + (f" from {data['name']}" if "name" in data else "")]
    for row in rows:
        multiple = "?" if row.get("multiple") is None else f"{row['multiple']:.2f}x"
        lines.append(f"  {multiple} {row.get('label') or 'unmeasured'} {row.get('name', data.get('name', ''))} "
                     f"[{row.get('basis', 'views')}] "
                     + ((row.get('hook') or row.get('caption') or row.get('title') or '').strip().splitlines() or [''])[0][:90])
        if row.get("url"):
            lines.append(f"    {row['url']}")
    lines += [f"  ! {warning}" for warning in data.get("warnings", [])]
    if data.get("path"):
        lines.append(data["path"])
    return "\n".join(lines)


def run(args):
    if args.command != "swipe":
        return None
    if args.action == "shorts":
        data = shorts(args.channel, args.limit, args.hooks)
    elif args.action == "add":
        fields = ("name", "followers", "median", "views", "hook", "url", "seconds", "cta", "platform", "note")
        row = {key: getattr(args, key) for key in fields}
        if args.file:
            if any(value is not None for value in row.values()):
                raise store.HitError("invalid_payload", "use --file or individual capture flags, not both")
            rows = _read_rows(args.file)
        else:
            if any(row[key] is None for key in ("name", "followers", "median", "views", "hook")):
                raise store.HitError("invalid_payload", "provide --name, --followers, --median, --views and --hook, or --file")
            rows = [row]
        data = add(rows)
    else:
        data = rank(args.min_multiple, args.top, args.near_followers, args.write)
    return f"swipe {args.action}", data, _human
