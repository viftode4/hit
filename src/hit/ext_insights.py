"""Import an explicitly captured Instagram Insights panel, without logging in."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

from . import api, store

COMMANDS = {"insights import": "Preview or record a saved en-US web or Android Insights panel"}


def register(sub, common, account):
    commands = sub.add_parser("insights", help="Import saved insight evidence").add_subparsers(
        dest="action", required=True)
    p = commands.add_parser("import", parents=[common, account], help=COMMANDS["insights import"])
    p.add_argument("--file", required=True, help="one saved panel: plain text or UIAutomator XML")
    p.add_argument("--format", choices=("web-text", "android-xml"), default="web-text",
                   help="saved evidence format (default: web-text)")
    p.add_argument("--post", required=True, help="Instagram shortcode for this panel")
    p.add_argument("--kind", required=True, choices=("post", "reel"))
    p.add_argument("--posted-at", required=True, help="publication ISO timestamp with timezone")
    p.add_argument("--captured-at", required=True, help="actual capture ISO timestamp with timezone")
    p.add_argument("--checkpoint", help="observation label, e.g. 1h or 24h")
    p.add_argument("--write", action="store_true", help="record the previewed payload through ingest")


def _invalid(message):
    raise store.HitError("invalid_insights", message)


def _stamp(value, label):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        _invalid(f"{label} must be an ISO timestamp with timezone")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        _invalid(f"{label} must include a timezone")
    return parsed


def _number(value, label, *, percent=False):
    if value in ("--", "—", "–"):
        return None
    if percent:
        if not re.fullmatch(r"\d+(?:\.\d+)?%", value):
            _invalid(f"{label}: expected an explicit percentage, got {value!r}")
        result = float(value[:-1])
        if not 0 <= result <= 100:
            _invalid(f"{label}: percentage outside 0–100")
        return result
    if not re.fullmatch(r"(?:\d+|[1-9]\d{0,2}(?:,\d{3})+)", value):
        _invalid(f"{label}: expected an exact count or --, got {value!r}")
    return int(value.replace(",", ""))


def _metric(lines, label, *, required=False, percent=False):
    # Headings can repeat (Views / Views / 30); only label/value pairs count.
    found = []
    for index, line in enumerate(lines):
        if line != label:
            continue
        if index + 1 == len(lines):
            _invalid(f"{label}: missing value")
        value = lines[index + 1]
        if value == label:
            continue
        found.append(_number(value, label, percent=percent))
    if not found:
        if required:
            _invalid(f"incomplete panel: missing {label}")
        return None
    if any(value != found[0] for value in found[1:]):
        _invalid(f"ambiguous panel: conflicting {label} values")
    return found[0]


def build_capture(file, *, account, post, kind, posted_at, captured_at, checkpoint=None, format="web-text"):
    """Build an ingest payload; never mutate the evidence or the account store.

    Only the observed en-US web and Android layouts are supported. Identity and timestamps
    come from the caller, not from a guessed media-id timestamp or file mtime.
    Missing numbers remain null. UI Viewers never substitutes for Reach.
    """
    account = account.lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_.]{1,30}", account) or account in (".", ".."):
        _invalid("account must be an Instagram handle")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", post):
        _invalid("post must be an Instagram shortcode")
    if kind not in ("post", "reel"):
        _invalid("kind must be post or reel")
    published = _stamp(posted_at, "posted_at")
    captured = _stamp(captured_at, "captured_at")
    if captured < published:
        _invalid("capture precedes publication")
    path = Path(file).expanduser().resolve()
    raw = path.read_bytes()
    if format not in ("web-text", "android-xml"):
        _invalid("unsupported insights evidence format")
    if format == "android-xml":
        if kind != "reel":
            _invalid("native XML currently supports reel insights only")
        from .native_insights import parse_panel
        metrics = parse_panel(raw)
        metrics.update({
            "age_minutes": round((captured - published).total_seconds() / 60, 2),
            "evidence_path": str(path),
            "evidence_sha256": hashlib.sha256(raw).hexdigest(),
            "evidence_notes": "Parsed from one en-US Android UIAutomator panel. Identity and timestamps "
                              "supplied by operator, not verified by XML. Overview and Engagement must "
                              "be separate captures. Anonymous icon totals ignored; missing values are "
                              "unavailable, not zero. Average watch time is not completion rate.",
        })
        if checkpoint is not None:
            metrics["checkpoint"] = checkpoint
        return {"account": account, "captured_at": captured.isoformat(), "source": "android-native-insights",
                "posts": [{"id": api.media_id_from_code(post), "code": post, "kind": kind,
                           "posted_at": published.isoformat(),
                           "permalink": f"https://www.instagram.com/reel/{post}/", "metrics": metrics}]}
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        _invalid("panel must be UTF-8 plain text")
    if "--- SCROLL ---" in text:
        _invalid("use one panel snapshot, not concatenated scroll captures")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    try:
        views_start = lines.index("Views")
        interactions_start = lines.index("Interactions", views_start + 1)
        profile_start = lines.index("Profile", interactions_start + 1)
    except ValueError:
        _invalid("expected a complete en-US Views / Interactions / Profile panel")
    if lines.count("Profile") != 1:
        _invalid("expected one panel, found repeated Profile sections")
    if any(re.fullmatch(r"(?:(?:Average|Avg\.?|Total) )?watch time|skip rate|retention",
                        line, re.IGNORECASE) for line in lines[views_start:]):
        _invalid("unrecognized retention layout: use JSON ingest after inspecting metric units")
    views_lines = lines[views_start:interactions_start]
    interaction_lines = lines[interactions_start:profile_start]
    profile_lines = lines[profile_start:]
    metrics = {
        "views": _metric(views_lines, "Views", required=True),
        "ui_viewers": _metric(views_lines, "Viewers"),
        "reach": _metric(views_lines, "Accounts reached"),
        "views_nonfollower_pct": _metric(views_lines, "Non-followers", percent=True),
        "interactions_nonfollower_pct": _metric(interaction_lines, "Non-followers", percent=True),
        "interactions": _metric(interaction_lines, "Interactions", required=True),
        "accounts_engaged": _metric(interaction_lines, "Accounts engaged", required=True),
        "follows": _metric(profile_lines, "Follows", required=True),
        "profile_visits": _metric(profile_lines, "Profile visits"),
        "avg_watch_time_ms": None,
        "skip_rate": None,
        "retention_status": "not_exposed_in_recorded_web_insights" if kind == "reel" else "not_applicable",
        "age_minutes": round((captured - published).total_seconds() / 60, 2),
        "evidence_path": str(path),
        "evidence_sha256": hashlib.sha256(raw).hexdigest(),
        "evidence_notes": "Parsed from saved en-US web Insights text. Identity and capture/publication "
                          "times supplied by operator. Viewers kept separate from Reach; follower "
                          "view percentage retained as displayed; interaction totals not reconciled.",
    }
    for label in ("Likes", "Comments", "Saves", "Shares"):
        metrics[label.lower()] = _metric(interaction_lines, label, required=True)
    for label, key in (("From Home", "from_home"), ("From Profile", "from_profile")):
        metrics[key] = _metric(views_lines, label)
    for label, key in (("Reels interactions", "ui_reel_interactions"),
                       ("Post interactions", "ui_post_interactions")):
        value = _metric(interaction_lines, label)
        if label in interaction_lines:
            metrics[key] = value
    if checkpoint is not None:
        metrics["checkpoint"] = checkpoint
    return {"account": account, "captured_at": captured.isoformat(), "source": "chrome-dashboard",
            "posts": [{"id": api.media_id_from_code(post), "code": post, "kind": kind,
                       "posted_at": published.isoformat(),
                       "permalink": f"https://www.instagram.com/{'reel' if kind == 'reel' else 'p'}/{post}/",
                       "metrics": metrics}]}


def run(args):
    if args.command != "insights":
        return None
    payload = build_capture(args.file, account=args.account, post=args.post, kind=args.kind,
                            posted_at=args.posted_at, captured_at=args.captured_at,
                            checkpoint=args.checkpoint, format=getattr(args, "format", "web-text"))
    result = {"payload": payload, "written": args.write}
    if args.write:
        result["ingest"] = store.ingest(payload)
    return "insights import", result, lambda data: json.dumps(data, indent=2)
