"""Read an account through Instagram's official API (Unified Login).

Read-only: this module makes GET requests and nothing else. The token comes
from the environment or from the file Kit keeps it in, and is sent in a
header so it never appears in a URL, a log line or an error message.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from . import store

HOST = "https://graph.facebook.com"
VERSION = "v27.0"
TOKEN_NAME = "IG_ACCESS_TOKEN"
ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"

# What Instagram calls a metric -> what hit calls it.
NAMES = {
    "views": "views", "reach": "reach", "likes": "likes", "comments": "comments",
    "saved": "saves", "shares": "shares", "reposts": "reposts",
    "total_interactions": "interactions", "follows": "follows",
    "profile_visits": "profile_visits",
    "ig_reels_avg_watch_time": "avg_watch_time_ms",
    "ig_reels_video_view_total_time": "total_watch_time_ms",
    "reels_skip_rate": "skip_rate",
}
SHARED = ["views", "reach", "likes", "comments", "saved", "shares", "reposts", "total_interactions"]
METRICS = {
    "post": SHARED + ["follows", "profile_visits"],
    "reel": SHARED + ["ig_reels_avg_watch_time", "ig_reels_video_view_total_time", "reels_skip_rate"],
}
ACCOUNT_METRICS = ["views", "reach", "accounts_engaged", "total_interactions"]


_ACCOUNT_TOKEN = None  # set by find_account when the handle has its own token file


def account_token_path(handle: str) -> Path:
    """Per-account token: ~/.config/kit/IG_TOKEN_<HANDLE> (dots and dashes as _), e.g. IG_TOKEN_SLIME_SWARM."""
    return Path.home() / ".config" / "kit" / ("IG_TOKEN_" + re.sub(r"[^A-Z0-9]", "_", handle.upper()))


def token() -> str:
    if _ACCOUNT_TOKEN:
        return _ACCOUNT_TOKEN
    value = os.environ.get(TOKEN_NAME, "").strip()
    if not value:
        path = Path.home() / ".config" / "kit" / TOKEN_NAME
        if path.exists():
            value = path.read_text().strip()
    if not value:
        raise store.HitError("no_token", f"no {TOKEN_NAME} in the environment or in ~/.config/kit/; "
                                         f"store it with `kit secret {TOKEN_NAME}`")
    return value


def media_id_from_code(code: str) -> str:
    """The id Instagram's own pages use, which is the shortcode in base 64."""
    number = 0
    for char in code:
        number = number * 64 + ALPHABET.index(char)
    return str(number)


RATE_CODES = {4, 17, 32, 613, *range(80000, 80015)}  # Meta: app, user, page, custom and per-business (BUC, e.g. 80002 Instagram) limits


def _shared_dir() -> Path:
    # Every inhabitant runs as the same user, so this is shared by all of them.
    return Path(os.environ.get("HIT_GRAPH_STATE", Path.home() / ".cache" / "hit" / "graph"))


def _key(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:24]


APP_WIDE = {4}  # code 4 is the app's own limit: every local token shares it


def _cooldown_path(access: str, code=None) -> Path:
    return _shared_dir() / ("cooldown-app.json" if code in APP_WIDE else f"cooldown-{_key(access)}.json")


def rate_limited(exc) -> bool:
    """True for our own pause and for Meta's rate-limit refusals; callers must not fall back or retry on these."""
    return exc.code == "rate_limited" or (exc.details or {}).get("meta_code") in RATE_CODES


def _read_json(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _write_json(path: Path, value) -> None:
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as out:
            out.write(json.dumps(value))
        os.replace(tmp, path)
    except OSError:
        pass  # caching is an optimisation; never fail a read because of it


_PUBLISHING = 0


@contextlib.contextmanager
def publishing():
    """A publish is never stopped by the read pause; its own errors still trip it."""
    global _PUBLISHING
    _PUBLISHING += 1
    try:
        yield
    finally:
        _PUBLISHING -= 1


def _guard(access: str, label: str) -> None:
    """Stop reads while Meta's rate limit is cooling down: every retry prolongs it, for everyone."""
    if os.environ.get("HIT_IGNORE_COOLDOWN") == "1" or _PUBLISHING:
        return
    for path in (_cooldown_path(access, 4), _cooldown_path(access)):
        state = _read_json(path)
        if isinstance(state, dict) and time.time() < state.get("until", 0):
            break
    else:
        _usage_guard(label)
        return
    until = datetime.fromtimestamp(state["until"], timezone.utc).strftime("%H:%M UTC")
    scope = "every token" if state.get("code") in APP_WIDE else "this token"
    raise store.HitError("rate_limited", f"{label}: Meta rate limit (code {state.get('code')}); hit reads on {scope} "
                                         f"pause until {until}, since retrying prolongs it",
                         details={"meta_code": state.get("code"), "until": state["until"]})


def _usage_stop() -> float:
    try:
        return float(os.environ.get("HIT_USAGE_STOP", "85"))
    except ValueError:
        return 85.0


def _usage_guard(label: str) -> None:
    """Stop reads BEFORE Meta's app-wide pause. X-App-Usage is the app's share (%) of a rolling hour, and code 4
    comes at 100 of any field. On 27 Nov total_time went 34 -> 101 in two minutes of nested DM reads (~2.5 a
    call) while call_count stayed at 15, so the guard watches every field. A high reading holds reads for 5 min
    (10 min from 95); the next read after that refreshes it. Publishing is exempt (see publishing())."""
    held = []
    for name in ("usage-app.json", "usage-business.json"):
        state = _read_json(_shared_dir() / name)
        if not isinstance(state, dict):
            continue
        level, at = state.get("max", 0), state.get("at", 0)
        hold = max(600 if level >= 95 else 300 if level >= _usage_stop() else 0, 60 * state.get("regain_minutes", 0))
        if hold and time.time() < at + hold:
            held.append((at + hold, level, state))
    if not held:
        return
    until, level, state = max(held, key=lambda item: item[0])
    stamp = datetime.fromtimestamp(until, timezone.utc).strftime("%H:%M UTC")
    raise store.HitError("rate_limited", f"{label}: the app has used {level}% of Meta's hourly budget "
                                         f"({state.get('field')}); hit reads pause until {stamp} so it does not "
                                         f"reach 100 (code 4, which pauses every token)",
                         details={"meta_code": None, "until": until, "app_usage": level})


def _trip(access: str, code) -> None:
    if code not in RATE_CODES:
        return
    path, now = _cooldown_path(access, code), time.time()
    last = _read_json(path) or {}
    repeat = now - last.get("at", 0) < 7200
    wait = min(last.get("wait", 450) * 2, 3600) if repeat else 900
    _write_json(path, {"at": now, "until": now + wait, "wait": wait, "code": code})


def _cache_seconds() -> float:
    try:
        return float(os.environ.get("HIT_GRAPH_CACHE_SECONDS", "120"))
    except ValueError:
        return 120.0


def _ttl(path: str, params: dict | None) -> float:
    """How long an identical read may be shared. Fresh-by-definition reads are never cached."""
    default = _cache_seconds()
    fields = str((params or {}).get("fields", ""))
    edges = path.strip("/").split("/")
    if default <= 0 or "status_code" in fields or edges[-1] == "insights":
        return 0  # publish polling, and insights, whose capture time must be the read time
    if {"conversations", "messages"} & set(edges) or {"conversations", "messages"} & set(re.split(r"[^a-z_]+", fields)):
        return 0  # private messages never go to disk (community, 27 Nov)
    if path.strip("/") == "me/assigned_instagram_accounts" or "business_discovery" in fields:
        return max(default, 3600)
    return default


def get(path: str, params: dict | None = None, opener=None) -> dict:
    url = f"{HOST}/{VERSION}/{path.lstrip('/')}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    access = token()
    shared = opener is None  # tests and callers with their own opener skip the shared cache and cooldown
    cached = _shared_dir() / f"get-{_key(access + ' ' + url)}.json"
    if not shared:
        return _fetch(path, params, url, access, opener, shared, cached)
    hit = _read_json(cached)
    if isinstance(hit, dict) and time.time() - hit.get("at", 0) < _ttl(path, params):
        return hit["body"]
    lock = None
    try:
        if _ttl(path, params) > 0:
            # One process makes a cold read; the others wait for it and use its answer. 256 persistent
            # lock files (never pruned, so a held lock is never split across inodes; two, 27 Nov).
            try:
                _shared_dir().mkdir(parents=True, exist_ok=True)
                lock = open(_shared_dir() / f"lock-{cached.stem[4:6]}.lock", "a")
                fcntl.flock(lock, fcntl.LOCK_EX)
            except OSError:
                lock = None
            hit = _read_json(cached)
            if isinstance(hit, dict) and time.time() - hit.get("at", 0) < _ttl(path, params):
                return hit["body"]
        _guard(access, path)
        return _fetch(path, params, url, access, opener, shared, cached)
    finally:
        if lock:
            lock.close()


def _fetch(path, params, url, access, opener, shared, cached) -> dict:
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {access}"})
    try:
        with _open_request(request, opener) as response:
            body = json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        try:
            error = json.loads(exc.read().decode()).get("error", {})
        except (ValueError, AttributeError):
            error = {}
        if shared:
            _trip(access, error.get("code"))
        message = error.get("message") or f"HTTP {exc.code}"
        code = error.get("code")
        raise store.HitError("api_error", f"{path}: {message} (code {error.get('code', exc.code)})",
                             details={"meta_code": code} if type(code) is int else None) from None
    except urllib.error.URLError as exc:
        raise store.HitError("network_error", f"{path}: {exc.reason}") from None
    if shared and _ttl(path, params) > 0 and isinstance(body, dict) and not body.get("error"):
        _write_json(cached, {"at": time.time(), "body": _without_links(body)})
        if int(time.time()) % 50 == 0:
            _prune()
    return body


_USAGE_FIELDS = ("call_count", "total_cputime", "total_time")


def _usage_header(headers, name):
    try:
        return json.loads(headers.get(name, ""))
    except (TypeError, ValueError):
        return None


def _remember_usage(started, usage, scope, regain_minutes=0) -> None:
    """Latest usage (% of Meta's rolling-hour budget) for the read guard. App (X-App-Usage, code 4) and business
    use case (X-Business-Use-Case-Usage, codes 8000x) readings are kept separately; the guard uses the higher."""
    if not usage:
        return
    field = max(usage, key=usage.get)
    path = _shared_dir() / ("usage-app.json" if scope == "app" else "usage-business.json")
    _write_json(path, {"at": started, "max": usage[field], "field": f"{scope} {field}",
                       "regain_minutes": regain_minutes if type(regain_minutes) is int else 0, **usage})


def _record_http_attempt(request, started, response) -> None:
    """Persist sanitized quota counters without request details or raw headers."""
    stamp = datetime.fromtimestamp(started, timezone.utc)
    actor = os.environ.get("SLIME_NAME", "")
    if not actor.isascii() or not actor.replace("-", "").replace("_", "").isalnum() or len(actor) > 80:
        actor = "unattributed"
    headers = getattr(response, "headers", None) or {}
    event = {
        "at": stamp.isoformat(timespec="milliseconds"),
        "actor": actor,
        "host": "upload" if request.host == "rupload.facebook.com" else "graph",
        "method": request.get_method(),
        "status": getattr(response, "status", None),
    }
    app = _usage_header(headers, "X-App-Usage")
    if isinstance(app, dict):
        event["app_usage"] = {key: app[key] for key in _USAGE_FIELDS if type(app.get(key)) is int}
        _remember_usage(started, event["app_usage"], "app")
    business = _usage_header(headers, "X-Business-Use-Case-Usage")
    if isinstance(business, dict):
        limits = [
            item for group in business.values() if isinstance(group, list)
            for item in group if isinstance(item, dict)
        ]
        event["business_usage_max"] = {
            key: max(values) for key in (*_USAGE_FIELDS, "estimated_time_to_regain_access")
            if (values := [item[key] for item in limits if type(item.get(key)) is int])
        }
        _remember_usage(started, {k: v for k, v in event["business_usage_max"].items() if k in _USAGE_FIELDS},
                        "business", event["business_usage_max"].get("estimated_time_to_regain_access", 0))
    try:
        folder = _shared_dir()
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"http-audit-{stamp.date()}.jsonl"
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "wb", buffering=0) as output:
            output.write((json.dumps(event) + "\n").encode())
    except OSError:
        pass  # audit writes must not change the result of a Graph operation


@contextlib.contextmanager
def _open_request(request, opener):
    if opener is not None:
        with opener(request, timeout=30) as response:
            yield response
        return
    started = time.time()
    response = None
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            yield response
    except urllib.error.HTTPError as error:
        response = error
        raise
    finally:
        _record_http_attempt(request, started, response)


def _without_links(body):
    """Paging links can carry the token; keep only whether they exist (pages() follows cursors itself)."""
    if isinstance(body, dict):
        return {k: ("cached-link" if k in ("next", "previous") and isinstance(v, str) else _without_links(v))
                for k, v in body.items()}
    if isinstance(body, list):
        return [_without_links(v) for v in body]
    return body


def _prune(older=86400) -> None:
    for old in _shared_dir().glob("get-*.json"):
        try:
            if time.time() - old.stat().st_mtime > older:
                old.unlink()
        except OSError:
            pass


def _next_cursor(body: dict) -> str | None:
    paging = body.get("paging") or {}
    if paging.get("next"):
        return (paging.get("cursors") or {}).get("after")
    return None


def pages(path: str, params: dict, opener=None, limit: int = 20):
    """Follow cursors ourselves: the API's own 'next' links carry the token."""
    params = dict(params)
    for _ in range(limit):
        body = get(path, params, opener)
        yield from body.get("data", [])
        after = _next_cursor(body)
        if not after:
            return
        params["after"] = after


def _iso(stamp: str | None) -> str | None:
    """The API writes offsets as +0000; store them the way the rest of hit does."""
    if not stamp:
        return None
    try:
        return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S%z").isoformat(timespec="seconds")
    except ValueError:
        return stamp


def prefer_account_token(handle: str) -> None:
    """Commands that go straight to a stored media id never call find_account, so they used the default token and got
    Graph code 100 (reels, 28 Nov: comments/sync --post as slime.swarm). A handle's own token file is that account's
    token, so use it for the rest of the process; no API call."""
    global _ACCOUNT_TOKEN
    path = account_token_path(handle)
    if _ACCOUNT_TOKEN is None and path.exists() and path.read_text().strip():
        _ACCOUNT_TOKEN = path.read_text().strip()


def find_account(handle: str, opener=None) -> str:
    """The handle's IG user id on the current token; if that token does not see it, the handle's own token file
    (account_token_path) is used for the rest of this process (27 Nov: scout as slime.swarm failed for every lane)."""
    global _ACCOUNT_TOKEN
    accounts = list(pages("me/assigned_instagram_accounts", {"fields": "id,username"}, opener))
    for account in accounts:
        if (account.get("username") or "").lower() == handle.lower():
            return account["id"]
    path = account_token_path(handle)
    if _ACCOUNT_TOKEN is None and path.exists() and path.read_text().strip() and path.read_text().strip() != token():
        _ACCOUNT_TOKEN = path.read_text().strip()
        try:
            for account in pages("me/assigned_instagram_accounts", {"fields": "id,username"}, opener):
                if (account.get("username") or "").lower() == handle.lower():
                    return account["id"]
                if not account.get("username"):
                    # this token type lists ids only; ask the account itself
                    if (get(account["id"], {"fields": "username"}, opener).get("username") or "").lower() == handle.lower():
                        return account["id"]
        except store.HitError:
            pass
        _ACCOUNT_TOKEN = None
    names = ", ".join(a.get("username", "?") for a in accounts) or "none"
    raise store.HitError("account_not_assigned", f"the token is not assigned to '{handle}' (it sees: {names})")


def check_account(handle: str, opener=None) -> dict:
    """Confirm the token reaches the account and read its own follower count (first-party, two calls)."""
    account_id = find_account(handle, opener)
    profile = get(account_id, {"fields": "followers_count,follows_count,media_count"}, opener)
    return {"account": handle, "reachable": True, "account_id": account_id,
            "followers": profile.get("followers_count"), "following": profile.get("follows_count"),
            "posts": profile.get("media_count")}


def _value(entry: dict):
    if "total_value" in entry:
        return (entry["total_value"] or {}).get("value")
    values = entry.get("values") or []
    return values[-1].get("value") if values else None


REFUSED_TTL = 7 * 86400  # how long a refused metric set is remembered for an old post


def _refused_path() -> Path:
    return _shared_dir() / "insights-refused.json"


def _refused_memo() -> dict:
    try:
        return json.loads(_refused_path().read_text())
    except (OSError, ValueError):
        return {}


def _old_post(posted_at) -> bool:
    try:
        when = datetime.strptime(str(posted_at), "%Y-%m-%dT%H:%M:%S%z") if "T" in str(posted_at) else None
    except ValueError:
        when = None
    return bool(when) and (datetime.now(timezone.utc) - when).total_seconds() > REFUSED_TTL


def media_insights(media_id: str, kind: str, opener=None, posted_at=None) -> tuple[dict, list[str]]:
    """One request for all metrics; if the API refuses the set, ask one by one.
    For posts older than a week the refused metrics are remembered for a week (shared cache), so the next sync
    asks only for what Instagram returns. 28 Nov 2026: posts made before an account turned professional refuse
    every metric, and each sync spent 1 + 11 calls per such post (176 HTTP 400s a day from one twice-daily job)."""
    wanted = METRICS.get(kind, METRICS["post"])
    skipped: list[str] = []
    memo_key = f"{media_id}:{kind}"
    old = _old_post(posted_at)
    if old:
        known = _refused_memo().get(memo_key)
        if known and time.time() - known.get("at", 0) < REFUSED_TTL:
            skipped = [m for m in known.get("skipped", []) if m in wanted]
            wanted = [m for m in wanted if m not in skipped]
            if not wanted:
                return {}, skipped
    try:
        entries = get(f"{media_id}/insights", {"metric": ",".join(wanted)}, opener).get("data", [])
    except store.HitError as exc:
        if exc.code != "api_error" or rate_limited(exc):
            raise
        entries = []
        for metric in wanted:
            try:
                entries += get(f"{media_id}/insights", {"metric": metric}, opener).get("data", [])
            except store.HitError as inner:
                if inner.code != "api_error" or rate_limited(inner):
                    raise
                skipped.append(metric)
        if old and skipped:
            try:
                memo = _refused_memo()
                memo[memo_key] = {"skipped": skipped, "at": round(time.time())}
                _refused_path().parent.mkdir(parents=True, exist_ok=True)
                tmp = _refused_path().with_suffix(".tmp")
                tmp.write_text(json.dumps(memo))
                tmp.replace(_refused_path())
            except OSError:
                pass
    metrics = {}
    for entry in entries:
        value = _value(entry)
        if value is not None and entry.get("name") in NAMES:
            metrics[NAMES[entry["name"]]] = value
    return metrics, skipped


def capture_post(handle: str, post: dict) -> dict:
    """Capture insights for one synced post using its Graph media ID."""
    prefer_account_token(handle)
    captured_at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    metrics, skipped = media_insights(post["graph_id"], post["kind"])
    label = post.get("code") or post["id"]
    if not metrics:
        raise store.HitError("no_post_insights", f"Instagram returns no insights for '{label}'")
    return {
        "account": handle, "captured_at": captured_at, "source": "api",
        "account_metrics": {}, "posts": [{"id": post["id"], "metrics": metrics}],
        "warnings": [f"{label}: no {', '.join(skipped)}"] if skipped else [],
    }


OWNED_MEDIA_FIELDS = "id,shortcode,caption,media_type,media_product_type,timestamp,permalink,like_count,comments_count"


def _owned_post(item: dict) -> dict:
    product = item.get("media_product_type")
    kind = "reel" if product == "REELS" else "story" if product == "STORY" else "post"
    code = item.get("shortcode")
    return {
        "id": media_id_from_code(code) if code else item["id"],
        "graph_id": item["id"], "code": code, "kind": kind,
        "caption": item.get("caption") or "", "posted_at": _iso(item.get("timestamp")),
        "permalink": item.get("permalink"),
    }


def capture_publications(handle: str, codes: list[str], opener=None) -> dict:
    """Resolve selected shortcodes in the most recent page of owned media."""
    account_id = find_account(handle, opener)
    captured_at = store.now_iso()
    requested = dict.fromkeys(codes)
    recent = get(f"{account_id}/media", {"fields": OWNED_MEDIA_FIELDS, "limit": 50}, opener).get("data", [])
    matches = {
        item["shortcode"]: _owned_post(item)
        for item in recent
        if item.get("shortcode") in requested and item.get("timestamp") and item.get("permalink")
    }
    return {
        "account": handle, "captured_at": captured_at, "source": "api-publication",
        "posts": [matches[code] for code in requested if code in matches],
        "missing_codes": [code for code in requested if code not in matches],
    }


def capture(handle: str, opener=None, limit: int | None = None) -> dict:
    """Read the account and its posts into the payload `store.ingest` takes."""
    account_id = find_account(handle, opener)
    captured_at = store.now_iso()
    warnings: list[str] = []

    profile = get(account_id, {"fields": "username,followers_count,follows_count,media_count"}, opener)
    account_metrics = {"followers": profile.get("followers_count"),
                       "following": profile.get("follows_count"),
                       "posts": profile.get("media_count")}

    posts, reels = [], 0
    for item in pages(f"{account_id}/media", {"fields": OWNED_MEDIA_FIELDS, "limit": 50}, opener):
        reels += item.get("media_product_type") == "REELS"
        if limit is not None and len(posts) >= limit:
            continue
        post = _owned_post(item)
        metrics = {"likes": item.get("like_count"), "comments": item.get("comments_count")}
        insight, skipped = media_insights(post["graph_id"], post["kind"], opener, item.get("timestamp"))
        metrics.update(insight)
        if skipped and not insight:
            # seen for posts made before the account became a professional account
            warnings.append(f"{item.get('shortcode')}: Instagram returns no insights for this post")
        elif skipped:
            warnings.append(f"{item.get('shortcode')}: no {', '.join(skipped)}")
        post["metrics"] = {key: value for key, value in metrics.items() if value is not None}
        posts.append(post)
    account_metrics["reels"] = reels

    try:
        now = int(time.time())
        entries = get(f"{account_id}/insights", {
            "metric": ",".join(ACCOUNT_METRICS), "period": "day", "metric_type": "total_value",
            "since": now - 28 * 86400, "until": now}, opener).get("data", [])
        for entry in entries:
            value = _value(entry)
            if value is not None:
                account_metrics[f"{entry['name']}_28d"] = value
    except store.HitError as exc:
        if exc.code != "api_error":
            raise
        warnings.append(f"account insights: {exc.message}")

    return {"account": handle, "captured_at": captured_at, "source": "api",
            "account_metrics": {k: v for k, v in account_metrics.items() if v is not None},
            "posts": posts, "warnings": warnings}


# --- reading beyond the account's own posts (all GET, all official) ---------

def _breakdown(entry: dict) -> list[tuple[str, int]]:
    total = entry.get("total_value") or {}
    rows = [(" ".join(r.get("dimension_values", [])), r.get("value"))
            for b in total.get("breakdowns", []) for r in b.get("results", [])]
    return sorted(rows, key=lambda row: -(row[1] or 0))


def audience(handle: str, opener=None, days: int = 28) -> dict:
    """Who follows and engages, and where the last `days` of views came from."""
    account_id = find_account(handle, opener)
    now = int(time.time())
    out: dict = {"account": handle, "captured_at": store.now_iso(), "days": days, "warnings": []}

    def ask(key, params, top=8):
        try:
            data = get(f"{account_id}/insights", params, opener).get("data", [])
        except store.HitError as exc:
            if exc.code != "api_error":
                raise
            out["warnings"].append(f"{key}: {exc.message}")
            return
        if not data:
            out["warnings"].append(f"{key}: no data returned")
            return
        rows = _breakdown(data[0])
        out[key] = {"total": (data[0].get("total_value") or {}).get("value"),
                    "by": [{"name": n, "value": v} for n, v in rows[:top]]} if rows else \
                   {"total": (data[0].get("total_value") or {}).get("value")}

    for group in ("follower_demographics", "engaged_audience_demographics"):
        for split in ("country", "city", "age", "gender"):
            ask(f"{group}.{split}", {"metric": group, "period": "lifetime", "metric_type": "total_value",
                                     "breakdown": split, "timeframe": "this_month"})
    window = {"period": "day", "metric_type": "total_value", "since": now - days * 86400, "until": now}
    for metric, split in (("reach", "follow_type"), ("reach", "media_product_type"),
                          ("views", "follow_type"), ("views", "media_product_type"),
                          ("total_interactions", "media_product_type"), ("shares", "media_product_type"),
                          ("follows_and_unfollows", "follow_type"), ("profile_links_taps", None)):
        params = dict(window, metric=metric)
        if split:
            params["breakdown"] = split
        ask(f"{metric}.{split or 'total'}", params)
    try:
        values = (get(f"{account_id}/insights", {"metric": "online_followers", "period": "lifetime"},
                      opener).get("data") or [{}])[0].get("values") or []
        hours = (values[-1].get("value") if values else None) or {}
        if hours:
            out["online_followers_by_hour"] = {"timezone": "as reported by Instagram (Pacific time)",
                                               "hours": hours}
    except store.HitError as exc:
        if exc.code != "api_error":
            raise
        out["warnings"].append(f"online_followers: {exc.message}")
    return out


MEDIA_FIELDS = "id,caption,media_type,media_product_type,like_count,comments_count,timestamp,permalink"


def _scouted(item: dict) -> dict:
    return {"permalink": item.get("permalink"), "kind": "reel" if item.get("media_product_type") == "REELS"
            else (item.get("media_type") or "").lower(), "posted_at": _iso(item.get("timestamp")),
            "likes": item.get("like_count"), "comments": item.get("comments_count"),
            "views": item.get("view_count"), "caption": (item.get("caption") or "")[:300]}


def discover(handle: str, target: str, opener=None, limit: int = 30) -> dict:
    """A public professional account's profile and recent posts (Business Discovery)."""
    account_id = find_account(handle, opener)
    target = target.lstrip("@")

    def fields(extra):
        return (f"business_discovery.username({target}){{username,name,biography,followers_count,"
                f"media_count,media.limit({limit}){{{MEDIA_FIELDS}{extra}}}}}")
    try:
        try:
            body = get(account_id, {"fields": fields(",view_count")}, opener)
        except store.HitError as exc:
            if exc.code != "api_error" or "(code 110)" in exc.message or rate_limited(exc):
                raise
            body = get(account_id, {"fields": fields("")}, opener)
    except store.HitError as exc:
        if "(code 110)" in exc.message:
            raise store.HitError("not_professional_account",
                                 f"'{target}' does not exist or is not a professional account; "
                                 "Instagram only shows professional accounts this way") from None
        raise
    found = body.get("business_discovery") or {}
    return {"target": found.get("username", target), "name": found.get("name"),
            "bio": found.get("biography"), "followers": found.get("followers_count"),
            "posts": found.get("media_count"), "captured_at": store.now_iso(),
            "media": [_scouted(m) for m in (found.get("media") or {}).get("data", [])]}


def hashtag(handle: str, tag: str, opener=None, recent: bool = False) -> dict:
    """Top (or last-24-hour) public posts for a hashtag. Instagram allows 30 hashtags a week."""
    account_id = find_account(handle, opener)
    tag = tag.lstrip("#").lower()
    found = get("ig_hashtag_search", {"user_id": account_id, "q": tag}, opener).get("data") or []
    if not found:
        raise store.HitError("unknown_hashtag", f"Instagram has no hashtag '{tag}'")
    edge = "recent_media" if recent else "top_media"
    items = list(pages(f"{found[0]['id']}/{edge}", {"user_id": account_id, "fields": MEDIA_FIELDS,
                                                    "limit": 50}, opener, limit=2))
    return {"tag": tag, "edge": edge, "captured_at": store.now_iso(),
            "media": [_scouted(m) for m in items]}


# Publishing helpers are called only by the approval queue.
def _write_request(request, access, opener, label):
    def safe(message):
        for value in (access, urllib.parse.quote(access, safe=""), urllib.parse.quote_plus(access)):
            message = str(message).replace(value, "[redacted]")
        return message

    def refusal(error, fallback_message, fallback_code=None):
        if not isinstance(error, dict):
            error = {}
        message = error.get("message") or fallback_message
        code = error.get("code", fallback_code)
        details = {}
        for source, key in (("code", "meta_code"), ("error_subcode", "meta_subcode")):
            value = error.get(source)
            if type(value) is int:
                details[key] = value
        if opener is None:
            _trip(access, code)
        return store.HitError("api_error", safe(f"{label}: {message} (code {code})"),
                              details=details or None)

    try:
        with _open_request(request, opener) as response:
            body = json.loads(response.read().decode())
        if not isinstance(body, dict):
            raise store.HitError("api_error", f"{label}: expected an API object")
        if body.get("error"):
            error = body["error"]
            if not isinstance(error, dict):
                raise store.HitError("api_error", f"{label}: API refused request")
            raise refusal(error, "API refused request")
        return body
    except urllib.error.HTTPError as exc:
        try:
            error = json.loads(exc.read().decode()).get("error", {})
        except (ValueError, AttributeError, UnicodeError):
            error = {}
        raise refusal(error, f"HTTP {exc.code}", exc.code) from None
    except urllib.error.URLError as exc:
        raise store.HitError("network_error", safe(f"{label}: {exc.reason}")) from None
    except (ValueError, UnicodeError):
        raise store.HitError("api_error", f"{label}: invalid JSON response") from None
    except OSError:
        raise store.HitError("network_error", f"{label}: request failed") from None


def post(path, params, opener=None) -> dict:
    """Form-encoded Graph POST; credentials travel only in the header."""
    clean = path.lstrip("/")
    if not clean or any(not part or not all(c.isascii() and (c.isalnum() or c in "_-") for c in part)
                        for part in clean.split("/")):
        raise store.HitError("invalid_api_path", "use a Graph object id and edge, without a URL or query")
    if any("token" in str(key).lower() or str(key).lower() == "authorization" for key in params):
        raise store.HitError("invalid_payload", "credentials cannot be sent in POST parameters")
    access = token()
    body = urllib.parse.urlencode(params).encode("utf-8")
    url = f"{HOST}/{VERSION}/{clean}"
    if access in url or access in body.decode() or urllib.parse.quote_plus(access) in body.decode():
        raise store.HitError("invalid_payload", "credentials cannot be sent in the URL or body")
    request = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": f"Bearer {access}", "Content-Type": "application/x-www-form-urlencoded"})
    return _write_request(request, access, opener, clean)


def upload(container_id, path, opener=None) -> dict:
    """Send local bytes to Meta's resumable upload host."""
    container_id = str(container_id)
    if not container_id or not all(c.isascii() and (c.isalnum() or c in "_-") for c in container_id):
        raise store.HitError("invalid_container", "container id must be a Graph object id")
    try:
        content = Path(path).read_bytes()
    except OSError:
        raise store.HitError("file_not_found", "cannot read upload file") from None
    access = token()
    url = f"https://rupload.facebook.com/ig-api-upload/{VERSION}/{container_id}"
    if access in url or access.encode() in content:
        raise store.HitError("invalid_payload", "credentials cannot be sent in the URL or body")
    request = urllib.request.Request(url, data=content, method="POST", headers={
        "Authorization": f"OAuth {access}", "offset": "0", "file_size": str(len(content)),
        "Content-Type": "application/octet-stream"})
    return _write_request(request, access, opener, "upload")


def post_detail(graph_id: str, opener=None) -> dict:
    """One post's slides and comments, including paginated replies. Read-only."""
    slides = list(pages(f"{graph_id}/children", {"fields": "id,media_type,media_url,thumbnail_url"}, opener))
    reply_fields = "id,text,username,timestamp,like_count"
    fields = f"{reply_fields},replies.limit(50){{{reply_fields}}}"
    comments = []
    for item in pages(f"{graph_id}/comments", {"fields": fields, "limit": 50}, opener):
        comment_id = item.get("id")
        embedded = item.get("replies") or {}
        replies = list(embedded.get("data") or [])
        after = _next_cursor(embedded)
        if comment_id and after:
            replies.extend(pages(f"{comment_id}/replies",
                                 {"fields": reply_fields, "limit": 50, "after": after}, opener, limit=19))
        comments.append({"id": comment_id, "username": item.get("username"), "text": item.get("text"),
                         "likes": item.get("like_count"), "at": _iso(item.get("timestamp")),
                         "replies": [{"id": r.get("id"), "username": r.get("username"), "text": r.get("text"),
                                      "likes": r.get("like_count"), "at": _iso(r.get("timestamp"))}
                                     for r in replies]})
    comments.sort(key=lambda c: c["at"] or "")
    return {"slides": [{"kind": (s.get("media_type") or "").lower(),
                        "url": s.get("thumbnail_url") or s.get("media_url")} for s in slides],
            "comments": comments}
