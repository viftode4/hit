"""Plain-file storage for account data.

Everything lives under the workspace (HIT_HOME, default ~/.local/share/hit) as
append-only JSON Lines, so it diffs and syncs through git:

  accounts/<handle>/posts.jsonl       one line per post (identity, caption)
  accounts/<handle>/snapshots.jsonl   one line per observation of a post or
                                      of the account at a point in time
  accounts/<handle>/campaigns.jsonl   boost campaigns and their daily logs
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

IG_EPOCH_MS = 1314220021721  # Instagram media ids carry their creation time


class HitError(Exception):
    def __init__(self, code: str, message: str, *, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


def home() -> Path:
    return Path(os.environ.get("HIT_HOME") or Path.home() / ".local" / "share" / "hit")


def account_dir(handle: str, create: bool = False) -> Path:
    path = home() / "accounts" / handle
    if create:
        path.mkdir(parents=True, exist_ok=True)
    elif not path.is_dir():
        raise HitError("unknown_account", f"no data for account '{handle}' under {home()}")
    return path


def posted_at_from_id(media_id: str) -> str | None:
    try:
        ms = (int(media_id) >> 23) + IG_EPOCH_MS
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat(timespec="seconds")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _instant(stamp: str) -> datetime:
    """Captures carry different UTC offsets, so order them as instants, not text."""
    moment = datetime.fromisoformat(stamp)
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    # JSONL records end at LF. Unicode separators can occur literally inside
    # valid JSON strings, so str.splitlines() would split a caption mid-record.
    for number, line in enumerate(path.read_text().split("\n"), 1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise HitError("corrupt_file", f"{path}:{number}: {exc}") from exc
    return rows


def append_jsonl(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    with path.open("a") as handle:
        for row in rows:
            handle.write(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n")


def write_jsonl(path: Path, rows: list[dict]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text("".join(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n" for r in rows))
    tmp.replace(path)


def ingest(payload: dict) -> dict:
    """Record one capture: post identities, per-post metrics, account metrics."""
    handle = payload.get("account")
    captured_at = payload.get("captured_at")
    if not handle or not captured_at:
        raise HitError("invalid_payload", "payload needs 'account' and 'captured_at'")
    posts = payload.get("posts") or []
    if not isinstance(posts, list):
        raise HitError("invalid_payload", "'posts' must be a list")
    source = payload.get("source", "unknown")
    directory = account_dir(handle, create=True)

    known = {row["id"]: row for row in read_jsonl(directory / "posts.jsonl")}
    seen = {(s.get("scope"), s.get("id"), s.get("captured_at"))
            for s in read_jsonl(directory / "snapshots.jsonl")}
    snapshots, added, updated = [], 0, 0

    for post in posts:
        media_id = str(post.get("id") or "")
        if not media_id:
            raise HitError("invalid_payload", "every post needs an 'id'")
        # A capture adds to what is known about a post; a source that lacks a
        # field (the dashboard has no API id) must not erase it.
        before = known.get(media_id, {})
        meta = dict(before, id=media_id)
        for key in ("code", "kind", "caption", "posted_at", "graph_id", "permalink"):
            if post.get(key):
                meta[key] = post[key]
        meta.setdefault("code", None)
        meta.setdefault("kind", "post")
        meta.setdefault("caption", "")
        meta["posted_at"] = meta.get("posted_at") or posted_at_from_id(media_id)
        if media_id not in known:
            added += 1
        elif known[media_id] != meta:
            updated += 1
        known[media_id] = meta
        metrics = post.get("metrics") or {}
        if metrics and ("post", media_id, captured_at) not in seen:
            snapshots.append({"scope": "post", "id": media_id, "captured_at": captured_at,
                              "source": source, "metrics": metrics})

    account_metrics = payload.get("account_metrics") or {}
    if account_metrics and ("account", handle, captured_at) not in seen:
        snapshots.append({"scope": "account", "id": handle, "captured_at": captured_at,
                          "source": source, "metrics": account_metrics})

    post_file = directory / "posts.jsonl"
    if added or updated or not post_file.exists():
        write_jsonl(post_file, sorted(known.values(), key=lambda r: r["id"]))
    append_jsonl(directory / "snapshots.jsonl", snapshots)
    return {"account": handle, "posts_added": added, "posts_updated": updated,
            "snapshots_written": len(snapshots), "posts_total": len(known)}


def load(handle: str) -> dict:
    """Latest known state: each post with its newest metrics, plus the account.

    Sources report different metrics (only the dashboard splits followers from
    non-followers), so the newest value of each metric is kept rather than the
    newest snapshot. `split_captured_at` says how old the follower split is.
    """
    directory = account_dir(handle)
    posts = {row["id"]: dict(row, metrics={}, captured_at=None, split_captured_at=None)
             for row in read_jsonl(directory / "posts.jsonl")}
    account = {"metrics": {}, "captured_at": None}
    for snap in sorted(read_jsonl(directory / "snapshots.jsonl"), key=lambda s: _instant(s["captured_at"])):
        if snap["scope"] == "post" and snap["id"] in posts:
            post = posts[snap["id"]]
            post["metrics"] = dict(post["metrics"], **snap["metrics"])
            post["captured_at"] = snap["captured_at"]
            if "views_nonfollower_pct" in snap["metrics"]:
                post["split_captured_at"] = snap["captured_at"]
        elif snap["scope"] == "account":
            account = {"metrics": dict(account["metrics"], **snap["metrics"]),
                       "captured_at": snap["captured_at"]}
    ordered = sorted(posts.values(), key=lambda p: p.get("posted_at") or "", reverse=True)
    return {"account": handle, "account_metrics": account["metrics"],
            "account_captured_at": account["captured_at"], "posts": ordered}


def save_scout(kind: str, name: str, record: dict) -> Path:
    """Keep every look at another account or hashtag, so trends can be compared over time."""
    directory = home() / "research" / "scout" / kind
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name.lower()}.jsonl"
    append_jsonl(path, [record])
    return path
