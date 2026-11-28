"""An append-only approval queue and guarded Reel publishing."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import api, media_provenance, store

COMMANDS = {
    "queue add": "Queue a local Reel and its caption for the owner's approval",
    "queue list": "List queued Reels and their approval state",
    "queue show": "Show one queued Reel",
    "queue approve": "Record the owner's yes for the exact file and caption",
    "queue revoke": "Revoke a Reel's approval",
    "queue remove": "Remove a Reel from the queue without erasing its history",
    "publish": "Publish an approved Reel, or show its requests with --dry-run",
}


def register(sub, common, account) -> None:
    queue = sub.add_parser("queue", help="Prepare and approve Reels").add_subparsers(
        dest="action", required=True)
    for action in ("add", "list", "show", "approve", "revoke", "remove"):
        p = queue.add_parser(action, parents=[common, account], help=COMMANDS[f"queue {action}"])
        if action not in ("add", "list"):
            p.add_argument("--id", required=True)
        if action == "approve":
            p.add_argument("--said", required=True,
                           help="the owner's own words approving this exact item, kept as the record of his yes")
        if action == "add":
            p.add_argument("--file", required=True)
            caption = p.add_mutually_exclusive_group(required=True)
            caption.add_argument("--caption")
            caption.add_argument("--caption-file")
            p.add_argument("--trial", choices=("manual", "auto"))
            p.add_argument("--ai-label", action="store_true", help="Disclose AI generation; set automatically for marked Hit exports")
            p.add_argument("--collab")
            p.add_argument("--cover-ms", type=int)
            p.add_argument("--audio-name")
            p.add_argument("--no-feed", action="store_true")
            p.add_argument("--not-before")
    p = sub.add_parser("publish", parents=[common, account], help=COMMANDS["publish"])
    p.add_argument("--id", required=True)
    p.add_argument("--dry-run", action="store_true")


def _path(handle):
    handle = handle.lstrip("@").lower()
    if not re.fullmatch(r"[a-z0-9_.]+", handle) or handle in (".", ".."):
        raise store.HitError("invalid_account", "use an Instagram account handle")
    return store.account_dir(handle, create=True) / "queue.jsonl"


@contextmanager
def _locked(path):
    lock = path.with_suffix(".lock")
    try:
        lock.mkdir()
    except FileExistsError:
        raise store.HitError("queue_busy", "another queue command is running; if it crashed, inspect queue.lock") from None
    try:
        yield
    finally:
        lock.rmdir()


def _event(path, kind, item_id, **fields):
    row = dict(fields, type=kind, id=item_id, at=store.now_iso())
    # Persist the publish reservation before making the non-idempotent request.
    with path.open("a", encoding="utf-8") as output:
        output.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
        output.flush()
        os.fsync(output.fileno())
    return row


def _items(path):
    items = {}
    for row in store.read_jsonl(path):
        kind, item_id = row.get("type"), row.get("id")
        if kind == "add":
            items[item_id] = dict(row, approved=None, removed=False, published=False,
                                  publish_attempted=False, container_id=None, uploaded=False,
                                  media_id=None, permalink=None, failure=None)
        elif item_id in items:
            item = items[item_id]
            if kind == "approve":
                item["approved"] = {key: row.get(key) for key in ("file_sha256", "caption_sha256", "said")}
            elif kind == "revoke":
                item["approved"] = None
            elif kind == "remove":
                item.update(removed=True, approved=None)
            elif kind == "published":
                item.update(publish_attempted=True, container_id=row["container_id"], uploaded=True)
                if row.get("state") == "confirmed":
                    item.update(published=True, media_id=row["media_id"], permalink=row.get("permalink"),
                                failure=None)
            elif kind == "failed":
                item["failure"] = row
                for key in ("container_id", "uploaded", "media_id"):
                    if row.get(key) is not None:
                        item[key] = row[key]
    return items


def _item(path, item_id):
    item = _items(path).get(item_id)
    if item is None:
        raise store.HitError("unknown_queue_item", f"no queue item '{item_id}'")
    return item


def _hash(path):
    try:
        with Path(path).open("rb") as source:
            digest = hashlib.sha256()
            for block in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(block)
            return digest.hexdigest()
    except OSError:
        raise store.HitError("file_not_found", f"cannot read file: {path}") from None


def _text(path):
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise store.HitError("invalid_caption_file", "caption file must be readable UTF-8 text") from None


def _caption_hash(caption):
    return hashlib.sha256(caption.encode("utf-8")).hexdigest()


def _caption_check(caption):
    if len(caption) > 2200:
        raise store.HitError("caption_too_long", "caption exceeds 2,200 characters")
    if len(re.findall(r"#[\w]+", caption)) > 30:
        raise store.HitError("too_many_hashtags", "caption exceeds 30 hashtags")
    if len(re.findall(r"@[\w.]+", caption)) > 20:
        raise store.HitError("too_many_mentions", "caption exceeds 20 mentions")


def _instant(value):
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.tzinfo is None:
            raise ValueError
        return result
    except (TypeError, ValueError):
        raise store.HitError("invalid_not_before", "not-before must be an ISO timestamp with a timezone") from None


def _media(path):
    try:
        from .ext_media import _probe, check_file
    except ImportError:
        return {"ok": None, "checks": [], "warnings": ["media check is unavailable"]}
    path = Path(path)
    probe = _probe(path)
    result = check_file(path, probe=probe)
    if media_provenance.from_probe(probe):
        result["ai_generated"] = True
    return result


def add(handle, file, caption=None, caption_file=None, trial=None, ai_label=False,
        collab=None, cover_ms=None, audio_name=None, no_feed=False, not_before=None):
    file = str(Path(file).expanduser().resolve())
    caption_file = str(Path(caption_file).expanduser().resolve()) if caption_file else None
    caption = _text(caption_file) if caption_file else caption
    if not isinstance(caption, str):
        raise store.HitError("invalid_caption", "provide caption text or a caption file")
    _caption_check(caption)
    collaborators = [name.strip().lstrip("@") for name in collab.split(",")] if collab else []
    if len(collaborators) > 3:
        raise store.HitError("too_many_collaborators", "at most 3 collaborators are allowed")
    if any(not re.fullmatch(r"[A-Za-z0-9_.]+", name) for name in collaborators):
        raise store.HitError("invalid_collaborator", "collaborators must be Instagram usernames")
    if cover_ms is not None and cover_ms < 0:
        raise store.HitError("invalid_cover", "cover-ms must be nonnegative")
    if trial not in (None, "manual", "auto"):
        raise store.HitError("invalid_trial", "trial must be manual or auto")
    if not_before:
        not_before = _instant(not_before).isoformat()
    file_hash = _hash(file)
    media = _media(file)
    ai_label = ai_label or media.get("ai_generated") is True or media_provenance.has_sidecar(Path(file), file_hash)
    path = _path(handle)
    with _locked(path):
        ids = _items(path)
        number = max((int(key[1:]) for key in ids), default=0) + 1
        item_id = f"q{number}"
        _event(path, "add", item_id, file=file, caption=caption, caption_file=caption_file,
               file_sha256=file_hash, caption_sha256=_caption_hash(caption),
               trial_params={"graduation_strategy": "MANUAL" if trial == "manual" else "SS_PERFORMANCE"}
               if trial else None, is_ai_generated=ai_label, collaborators=collaborators,
               thumb_offset=cover_ms, audio_name=audio_name, share_to_feed=not no_feed,
               not_before=not_before, media_check=media, warnings=media.get("warnings", []))
        return _item(path, item_id)


def _unchanged(item, hashes):
    if _hash(item["file"]) != hashes["file_sha256"]:
        raise store.HitError("file_changed", "file differs from the approved or queued file; add it again")
    caption = _text(item["caption_file"]) if item.get("caption_file") else item["caption"]
    if (_caption_hash(caption) != hashes["caption_sha256"] or
            _caption_hash(item["caption"]) != hashes["caption_sha256"]):
        raise store.HitError("caption_changed", "caption differs from the approved or queued caption; add it again")


def change(handle, item_id, action, said=None):
    path = _path(handle)
    with _locked(path):
        item = _item(path, item_id)
        if item["removed"]:
            raise store.HitError("queue_removed", "this queue item was removed")
        if item["published"]:
            raise store.HitError("already_published", "this queue item was already published")
        fields = {}
        if action == "approve":
            if not (said or "").strip():
                raise store.HitError("approval_required", "an approval needs the owner's own words (--said)")
            _unchanged(item, item)
            fields = {key: item[key] for key in ("file_sha256", "caption_sha256")}
            fields["said"] = said.strip()
        _event(path, action, item_id, **fields)
        return _item(path, item_id)


def _params(item):
    params = {"media_type": "REELS", "upload_type": "resumable", "caption": item["caption"],
              "share_to_feed": "true" if item["share_to_feed"] else "false"}
    if item["is_ai_generated"]:
        params["is_ai_generated"] = "true"
    for key in ("collaborators", "thumb_offset", "audio_name", "trial_params"):
        value = item.get(key)
        if value is not None and value != []:
            params[key] = json.dumps(value) if isinstance(value, (list, dict)) else value
    return params


def _plan(item):
    container = item.get("container_id") or "{container-id}"
    account = "{ig-id}"
    requests = [
        {"method": "GET", "path": "me/assigned_instagram_accounts", "params": {"fields": "id,username"}},
        {"method": "GET", "path": f"{account}/content_publishing_limit",
         "params": {"fields": "quota_usage,config"}},
    ]
    if not item.get("container_id"):
        requests.append({"method": "POST", "path": f"{account}/media", "params": _params(item)})
    if not item.get("uploaded"):
        requests.append({"method": "POST", "url": f"https://rupload.facebook.com/ig-api-upload/v27.0/{container}",
                         "file": item["file"], "offset": 0, "file_size": Path(item["file"]).stat().st_size})
    requests += [
        {"method": "GET", "path": container, "params": {"fields": "status_code,status"},
         "repeat": "until FINISHED; stop on ERROR, EXPIRED or timeout"},
        {"method": "POST", "path": f"{account}/media_publish", "params": {"creation_id": container}},
        {"method": "GET", "path": "{media-id}", "params": {"fields": "permalink"}},
    ]
    return requests


def _quota(body):
    rows = body.get("data") or []
    row = rows[0] if rows else body
    usage, limit = row.get("quota_usage"), (row.get("config") or {}).get("quota_total")
    if (isinstance(usage, bool) or isinstance(limit, bool) or
            not isinstance(usage, (int, float)) or not isinstance(limit, (int, float))):
        raise store.HitError("publishing_quota_unknown", "Instagram did not return quota_usage and config.quota_total")
    if not math.isfinite(usage) or not math.isfinite(limit):
        raise store.HitError("publishing_quota_unknown", "Instagram returned a non-finite publishing quota")
    if usage < 0 or limit <= 0 or usage >= limit:
        raise store.HitError("publishing_quota_exhausted", "Instagram's publishing quota has no space left")


def _identifier(body, name):
    value = body.get("id")
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise store.HitError("api_error", f"Instagram did not return a valid {name} id")
    return value


def _wait(container, client, timeout, interval, sleep, clock):
    deadline = clock() + timeout
    while True:
        body = client.get(container, {"fields": "status_code,status"})
        status = body.get("status_code")
        if status == "FINISHED":
            return
        if status in ("ERROR", "EXPIRED"):
            raise store.HitError(f"container_{status.lower()}", f"Instagram container is {status}")
        if clock() >= deadline:
            raise store.HitError("container_timeout", "Instagram container did not finish before the timeout")
        sleep(min(interval, max(0, deadline - clock())))


def publish(handle, item_id, dry_run=False, client=None, timeout=300, interval=10,
            sleep=None, clock=None):
    with api.publishing():  # reads inside a publish (account lookup, status polls) ignore the shared read pause
        return _publish(handle, item_id, dry_run, client, timeout, interval, sleep, clock)


def _publish(handle, item_id, dry_run, client, timeout, interval, sleep, clock):
    client = client or api
    path = _path(handle)
    with _locked(path):
        item = _item(path, item_id)
        stage = "validation"
        container, uploaded, media_id = item["container_id"], item["uploaded"], item["media_id"]
        try:
            if item["published"]:
                raise store.HitError("already_published", "this queue item was already published")
            if item["removed"]:
                raise store.HitError("queue_removed", "this queue item was removed")
            if not item["approved"]:
                raise store.HitError("approval_required", "the owner's yes is required; use queue approve for this item")
            if item["publish_attempted"]:
                raise store.HitError("publish_uncertain", "a publish was already attempted for this container; inspect Instagram before any new attempt")
            _unchanged(item, item["approved"])
            if item.get("not_before") and datetime.now(timezone.utc) < _instant(item["not_before"]):
                raise store.HitError("not_before", "this queue item's not-before time has not passed")
            check = _media(item["file"])
            if check.get("ok") is None:
                raise store.HitError("media_check_unavailable", "media check is unavailable; publishing is blocked")
            if check.get("ok") is not True:
                raise store.HitError("media_check_failed", "media check failed; run hit check on the file")
            if dry_run:
                return {"id": item_id, "dry_run": True, "requests": _plan(item), "media_check": check,
                        "warnings": ["publishing quota will be checked at execution; no API calls were sent"]}
            stage = "account"
            account_id = client.find_account(handle.lstrip("@").lower())
            stage = "quota"
            _quota(client.get(f"{account_id}/content_publishing_limit", {"fields": "quota_usage,config"}))
            if container is None:
                stage = "create"
                container = _identifier(client.post(f"{account_id}/media", _params(item)), "container")
            if not uploaded:
                stage = "upload"
                result = client.upload(container, item["file"])
                if result.get("success") is not True:
                    raise store.HitError("upload_failed", "Instagram did not confirm a successful upload")
                uploaded = True
            stage = "poll"
            _wait(container, client, timeout, interval, sleep or time.sleep, clock or time.monotonic)
            _unchanged(item, item["approved"])
            stage = "publish"
            _event(path, "published", item_id, state="pending", container_id=container)
            media_id = _identifier(client.post(f"{account_id}/media_publish", {"creation_id": container}), "media")
            _event(path, "published", item_id, state="confirmed", container_id=container,
                   media_id=media_id, permalink=None)
            stage = "permalink"
            permalink = client.get(media_id, {"fields": "permalink"}).get("permalink")
            _event(path, "published", item_id, state="confirmed", container_id=container,
                   media_id=media_id, permalink=permalink)
            return _item(path, item_id)
        except Exception as exc:
            if isinstance(exc, store.HitError):
                error = exc
                if stage in ("account", "quota", "poll", "permalink") and error.code in (
                        "api_error", "network_error", "account_not_assigned"):
                    # The older GET helper can include server text that echoes credentials.
                    error = store.HitError(error.code, f"Instagram request failed during {stage}")
            elif isinstance(exc, OSError):
                error = store.HitError("io_error", f"local I/O failed during {stage}")
            else:
                error = store.HitError("publish_failed", f"unexpected failure during {stage}")
            details = {"details": error.details} if error.details is not None else {}
            _event(path, "failed", item_id, stage=stage, code=error.code, message=error.message,
                   container_id=container, uploaded=uploaded, media_id=media_id, **details)
            raise error from None


def human(data):
    if "items" in data:
        return "\n".join(f"{item['id']}  {'published' if item['published'] else 'approved' if item['approved'] else 'needs approval'}  {item['file']}"
                         for item in data["items"]) or "Queue is empty."
    return json.dumps(data, indent=2, ensure_ascii=False)


def run(args):
    if args.command == "publish":
        return "publish", publish(args.account, args.id, args.dry_run), human
    if args.command != "queue":
        return None
    if args.action == "add":
        fields = {key: getattr(args, key) for key in ("file", "caption", "caption_file", "trial", "ai_label",
                  "collab", "cover_ms", "audio_name", "no_feed", "not_before")}
        data = add(args.account, **fields)
    elif args.action == "list":
        path = _path(args.account)
        with _locked(path):
            data = {"account": args.account, "items": [i for i in _items(path).values() if not i["removed"]]}
    elif args.action == "show":
        path = _path(args.account)
        with _locked(path):
            data = _item(path, args.id)
    else:
        data = change(args.account, args.id, args.action, getattr(args, "said", None))
    return f"queue {args.action}", data, human
