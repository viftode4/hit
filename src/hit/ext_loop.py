"""Which posts need another look, checkpoints, metric history, and the hook log."""
from __future__ import annotations

from datetime import datetime, timezone
import re

from . import analysis, store

COMMANDS = {
    "due": "Posts missing a capture after day marks (default 1, 3, 7) or optional hour marks",
    "checkpoint": "Compare saved post captures at the same age and from one source",
    "curve": "A post's metric history and changes between captures",
    "hook set": "Record the first line, formula and series used by a post",
    "hook list": "Rank logged hooks by sends per reach, then lower skip rate",
}


def register(sub, common, account) -> None:
    p = sub.add_parser("due", parents=[common, account], help=COMMANDS["due"])
    p.add_argument("--marks", default="1,3,7", help="comma-separated day marks")
    p.add_argument("--hours", help="comma-separated positive whole hour marks, added to day marks")
    p = sub.add_parser("checkpoint", parents=[common, account], help=COMMANDS["checkpoint"])
    p.add_argument("--hours", type=int, required=True, help="target age in hours")
    p.add_argument("--within-minutes", type=int, required=True, help="allowed distance from the target age")
    p.add_argument("--source", default="api", help="capture source (default: api)")
    p = sub.add_parser("curve", parents=[common, account], help=COMMANDS["curve"])
    p.add_argument("--post", required=True, help="post id or shortcode")
    hooks = sub.add_parser("hook", help="Remember which opening lines worked").add_subparsers(
        dest="action", required=True)
    p = hooks.add_parser("set", parents=[common, account], help=COMMANDS["hook set"])
    p.add_argument("--post", required=True, help="post id or shortcode")
    p.add_argument("--line", required=True)
    p.add_argument("--formula")
    p.add_argument("--series")
    p.add_argument("--note")
    hooks.add_parser("list", parents=[common, account], help=COMMANDS["hook list"])


def _handle(handle):
    handle = handle.lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_.]+", handle) or handle in (".", ".."):
        raise store.HitError("invalid_payload", "account must be a handle")
    return handle


def _instant(stamp):
    try:
        moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError) as exc:
        raise store.HitError("invalid_payload", f"invalid ISO timestamp: {stamp!r}") from exc
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _marks(value, unit="days"):
    message = f"marks must be comma-separated positive whole {unit}"
    try:
        marks = [int(part) for part in value.split(",")]
    except (AttributeError, TypeError, ValueError) as exc:
        raise store.HitError("invalid_payload", message) from exc
    if not marks or any(mark <= 0 for mark in marks):
        raise store.HitError("invalid_payload", message)
    return sorted(set(marks))


def _post(posts, post_id):
    found = next((post for post in posts if post["id"] == post_id), None)
    found = found or next((post for post in posts if post.get("code") == post_id), None)
    if found is None:
        raise store.HitError("unknown_post", f"no post '{post_id}' in this account")
    return found


def due(handle, marks="1,3,7", now=None, *, hours=None):
    handle = _handle(handle)
    marks = _marks(marks)
    hour_marks = _marks(hours, "hours") if hours is not None else []
    as_of = now or store.now_iso()
    moment = _instant(as_of)
    state = store.load(handle)
    snapshots = store.read_jsonl(store.account_dir(handle) / "snapshots.jsonl")
    latest = {}
    for snapshot in snapshots:
        if snapshot.get("scope") != "post":
            continue
        captured = _instant(snapshot["captured_at"])
        if captured <= moment:
            media_id = snapshot["id"]
            latest[media_id] = max(latest.get(media_id, captured), captured)
    rows, unknown = [], []
    for post in state["posts"]:
        stamp = post.get("posted_at")
        if stamp is None:
            unknown.append({"id": post["id"], "code": post.get("code"), "posted_at": None})
            continue
        posted = _instant(stamp)
        age_seconds = (moment - posted).total_seconds()
        age_days = age_seconds / 86400
        captured = latest.get(post["id"])
        captured_age = (captured - posted).total_seconds() if captured else None
        missing = [mark for mark in marks if age_seconds >= mark * 86400
                   and (captured_age is None or captured_age < mark * 86400)]
        missing_hours = [mark for mark in hour_marks if age_seconds >= mark * 3600
                         and (captured_age is None or captured_age < mark * 3600)]
        if missing or missing_hours:
            row = {"id": post["id"], "code": post.get("code"), "posted_at": stamp,
                   "age_days": round(age_days, 3), "due_marks": missing,
                   "captured_at": captured.isoformat() if captured else None}
            if hours is not None:
                row["due_hours"] = missing_hours
            rows.append(row)
    result = {"account": handle, "as_of": as_of, "marks": marks, "posts": rows,
              "sync_needed": bool(rows), "unknown_posted_at": unknown}
    if hours is not None:
        result["hours"] = hour_marks
    return result


def checkpoint(handle, hours, within_minutes, source="api", *, now=None):
    handle = _handle(handle)
    if hours <= 0 or within_minutes < 0:
        raise store.HitError("invalid_payload", "hours must be positive and within-minutes nonnegative")
    as_of = now or store.now_iso()
    moment = _instant(as_of)
    target_seconds = hours * 3600
    tolerance_seconds = within_minutes * 60
    eligible, unknown = {}, []
    for post in store.load(handle)["posts"]:
        identity = {key: post.get(key) for key in ("id", "code", "kind", "posted_at")}
        if not post.get("posted_at"):
            unknown.append(identity)
            continue
        posted = _instant(post["posted_at"])
        if (moment - posted).total_seconds() >= target_seconds:
            eligible[post["id"]] = identity, posted

    nearest = {}
    for snapshot in store.read_jsonl(store.account_dir(handle) / "snapshots.jsonl"):
        post_id = snapshot.get("id")
        if snapshot.get("scope") != "post" or snapshot.get("source") != source or post_id not in eligible:
            continue
        posted = eligible[post_id][1]
        captured = _instant(snapshot["captured_at"])
        age_seconds = (captured - posted).total_seconds()
        offset = abs(age_seconds - target_seconds)
        if posted <= captured <= moment and offset <= tolerance_seconds:
            rank = (offset, captured)
            if post_id not in nearest or rank < nearest[post_id][0]:
                nearest[post_id] = rank, snapshot, age_seconds

    rows, missing = [], []
    for post_id, (identity, _) in eligible.items():
        if post_id not in nearest:
            missing.append(identity)
            continue
        _, snapshot, age_seconds = nearest[post_id]
        metrics = snapshot.get("metrics") or {}
        rows.append(dict(identity, captured_at=snapshot["captured_at"],
                         age_minutes=round(age_seconds / 60, 2), metrics=metrics,
                         derived=analysis.derive({"metrics": metrics})))
    return {"account": handle, "as_of": as_of, "hours": hours, "within_minutes": within_minutes,
            "source": source, "eligible_posts": len(eligible), "posts": rows,
            "missing_capture": missing, "unknown_posted_at": unknown}


def human_checkpoint(data):
    lines = [f"CHECKPOINT  @{data['account']}  {data['hours']}h ±{data['within_minutes']}min  "
             f"{data['source']}  {len(data['posts'])}/{data['eligible_posts']} covered"]
    for post in data["posts"]:
        metrics = post["metrics"]
        values = {key: metrics.get(key) for key in ("views", "reach", "shares", "follows")}
        ui_viewers = post["derived"]["ui_viewers"]
        if ui_viewers is not None:
            values["owner viewers"] = ui_viewers
        counts = "  ".join(f"{key} {value if value is not None else '-'}" for key, value in values.items())
        lines.append(f"  {post['code'] or post['id']}  {post['age_minutes']:g}min  {counts}")
    if data["missing_capture"]:
        lines.append(f"  {len(data['missing_capture'])} posts have no capture in this window")
    if data["unknown_posted_at"]:
        lines.append(f"  {len(data['unknown_posted_at'])} posts have no posting date")
    return "\n".join(lines)


def curve(handle, post_id):
    handle = _handle(handle)
    post = _post(store.load(handle)["posts"], post_id)
    snapshots = [snap for snap in store.read_jsonl(store.account_dir(handle) / "snapshots.jsonl")
                 if snap.get("scope") == "post" and snap.get("id") == post["id"]]
    snapshots.sort(key=lambda snap: _instant(snap["captured_at"]))
    posted = _instant(post["posted_at"]) if post.get("posted_at") else None
    rows, previous = [], {}
    for snapshot in snapshots:
        metrics = snapshot.get("metrics") or {}
        change = {}
        for key in sorted(metrics.keys() | previous.keys()):
            before, after = previous.get(key), metrics.get(key)
            change[key] = after - before if _number(before) and _number(after) else None
        age = (_instant(snapshot["captured_at"]) - posted).total_seconds() / 3600 if posted else None
        rows.append({"captured_at": snapshot["captured_at"], "age_hours": round(age, 3) if age is not None else None,
                     "source": snapshot.get("source"), "metrics": metrics, "change": change})
        previous = metrics
    return {"account": handle, "id": post["id"], "code": post.get("code"),
            "posted_at": post.get("posted_at"), "snapshots": rows}


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def hook_set(handle, post_id, line, formula=None, series=None, note=None):
    handle = _handle(handle)
    if not isinstance(line, str) or not line.strip():
        raise store.HitError("invalid_payload", "hook line must not be empty")
    post = _post(store.load(handle)["posts"], post_id)
    row = {"id": post["id"], "code": post.get("code"), "line": line,
           "formula": formula, "series": series, "note": note, "captured_at": store.now_iso()}
    store.append_jsonl(store.account_dir(handle) / "hooks.jsonl", [row])
    return dict(row, account=handle)


def hook_list(handle):
    handle = _handle(handle)
    posts, median = analysis.enrich(store.load(handle)["posts"])
    posts = {post["id"]: post for post in posts}
    rows = []
    for hook in store.read_jsonl(store.account_dir(handle) / "hooks.jsonl"):
        post = posts.get(hook["id"])
        metrics = post["metrics"] if post else {}
        derived = post["derived"] if post else analysis.derive({})
        rows.append(dict(hook, metrics=metrics, derived=derived,
                         metrics_captured_at=post.get("captured_at") if post else None))

    def rank(row):
        sends = row["derived"]["sends_per_reach"]
        skip = row["metrics"].get("skip_rate")
        return (sends is None, -sends if sends is not None else 0,
                skip is None, skip if skip is not None else 0)

    rows.sort(key=rank)
    return {"account": handle, "median_views": median, "hooks": rows}


def human_due(data):
    lines = [f"DUE  @{data['account']}  {len(data['posts'])} posts need a re-read"]
    for post in data["posts"]:
        checkpoints = []
        if post.get("due_hours"):
            checkpoints.append("hour " + ", ".join(str(mark) for mark in post["due_hours"]))
        if post["due_marks"]:
            checkpoints.append("day " + ", ".join(str(mark) for mark in post["due_marks"]))
        marks = "; ".join(checkpoints)
        lines.append(f"  {post.get('code') or post['id']}  {marks}  age {post['age_days']:g} days")
    if data["unknown_posted_at"]:
        lines.append(f"  {len(data['unknown_posted_at'])} posts have no posting date; due marks are unknown")
    lines.append(f"sync_needed: {str(data['sync_needed']).lower()}")
    return "\n".join(lines)


def human_curve(data):
    lines = [f"CURVE  @{data['account']}  {data.get('code') or data['id']}"]
    for snapshot in data["snapshots"]:
        age = "unknown age" if snapshot["age_hours"] is None else f"{snapshot['age_hours']:g}h"
        values = []
        for key, value in snapshot["metrics"].items():
            change = snapshot["change"].get(key)
            delta = f" ({change:+g})" if change is not None else ""
            values.append(f"{key} {value if value is not None else '-'}{delta}")
        lines.append(f"  {snapshot['captured_at']}  {age}  " + ", ".join(values))
    return "\n".join(lines)


def human_hook_set(data):
    return f"HOOK  @{data['account']}  {data.get('code') or data['id']}\n  {data['line']}"


def human_hook_list(data):
    lines = [f"HOOKS  @{data['account']}  {len(data['hooks'])} logged"]
    for hook in data["hooks"]:
        sends = hook["derived"]["sends_per_reach"]
        rate = "-" if sends is None else f"{sends:.2%}"
        skip = hook["metrics"].get("skip_rate")
        lines.append(f"  {hook.get('code') or hook['id']}  sends/reach {rate}  "
                     f"skip rate {skip if skip is not None else '-'}  {hook['line']}")
    return "\n".join(lines)


def run(args):
    if args.command == "due":
        return "due", due(args.account, args.marks, hours=args.hours), human_due
    if args.command == "checkpoint":
        return "checkpoint", checkpoint(args.account, args.hours, args.within_minutes, args.source), human_checkpoint
    if args.command == "curve":
        return "curve", curve(args.account, args.post), human_curve
    if args.command == "hook":
        if args.action == "set":
            return "hook set", hook_set(args.account, args.post, args.line, args.formula,
                                        args.series, args.note), human_hook_set
        if args.action == "list":
            return "hook list", hook_list(args.account), human_hook_list
    return None
