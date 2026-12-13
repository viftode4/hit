"""hit: account data, audits and boost planning for social media work.

Commands print one JSON object. Add --human for a readable view.
"""
from __future__ import annotations

import argparse
import json
import sys

from . import __version__, analysis, api, boost, doctor, store, studio_compose
from .build_info import build_identity, version_banner
from . import (
    ext_clips, ext_cloud, ext_effects, ext_generate, ext_graphics, ext_hands, ext_image, ext_insights, ext_loop,
    ext_media, ext_mix, ext_pipeline, ext_research, ext_review, ext_sound, ext_studio, ext_watermark,
)

EXTENSIONS = (
    ext_research, ext_media, ext_clips, ext_effects, ext_studio, ext_graphics,
    ext_mix, ext_sound, ext_image, ext_generate, ext_cloud, ext_hands, ext_insights, ext_loop, ext_review, ext_pipeline, ext_watermark,
)

PROTOCOL = 1

COMMANDS = {
    "schema": "Describe the commands and the output envelope",
    "doctor": "Check local production capabilities, runtimes, and model setup",
    "ingest": "Record a capture of posts and their metrics (JSON file or stdin)",
    "sync": "Read the account and its posts through Instagram's official API and record them",
    "audience": "Who follows and engages, and where recent views came from",
    "scout account": "A public professional account's recent posts, ranked against its own median",
    "scout tag": "Top or last-24-hour public posts for a hashtag (needs Meta app review; refused until then)",
    "comments": "One post's comments and replies, and its slides",
    "posts": "List posts with their latest metrics and derived rates",
    "audit": "Rank posts by how non-followers responded and state what the data shows",
    "boost plan": "Decide whether and what to boost, with a forecast",
    "boost start": "Record the start of a boost campaign",
    "boost log": "Record a campaign's running totals and show measured costs",
    "boost result": "Show a campaign's measured costs",
}


for _extension in EXTENSIONS:
    COMMANDS.update(_extension.COMMANDS)


def envelope(command, data):
    return {"protocol_version": PROTOCOL, "ok": True, "command": command, "data": data}


def failure(command, code, message, *, details=None):
    error = {"code": code, "message": message}
    if details is not None:
        error["details"] = details
    return {"protocol_version": PROTOCOL, "ok": False, "command": command,
            "error": error}


def pct(value, digits=0):
    return "-" if value is None else f"{value * 100:.{digits}f}%"


def num(value):
    return "-" if value is None else f"{value:,}" if isinstance(value, int) else f"{value:,.1f}"


def profile_sample(sample):
    coverage = f"Profile activity reported together for {sample['posts']} of {sample['viewed_posts']} posts with views"
    if not sample["posts"]:
        return coverage
    return f"{coverage} ({num(sample['profile_visits'])} visits, {num(sample['follows'])} credited follows)"


def send_rate_sample(sample):
    coverage = f"Sends and reach reported together for {sample['posts']} of {sample['viewed_posts']} posts with views"
    if not sample["posts"]:
        return coverage
    return (f"{coverage} ({num(sample['shares'])} sends, "
            f"{num(sample['reach'])} summed post reach, {num(sample['shares_per_1000_reach'])}/1k)")


def human_audit(d):
    lines = [f"AUDIT  @{d['account']}  {d['posts_with_views']} of {d['posts_total']} posts have view data  "
             f"median views {num(d['median_views'])}", ""]
    lines.append("RANKED BY HOW NON-FOLLOWERS RESPONDED (their interactions per 1,000 of their views)")
    for r in d["ranked_by_stranger_response"]:
        lines.append(f"  {r['stranger_response_per_1000']:>5}  {num(r['views']):>6} views  "
                     f"{r['outlier_multiple']:>4}x  {pct(r['nonfollower_view_share']):>4} non-followers  "
                     f"{num(r['shares']):>3} sends ({num(r['sends_per_1000_reach'])}/1k reach)  "
                     f"{num(r['follows'])} follows / {num(r['profile_visits'])} visits  {r['caption']}")
    for r in d["unranked"]:
        lines.append(f"      -  {num(r['views']):>6} views  {r['outlier_multiple']:>4}x  "
                     f"(no follower split yet)  {num(r['shares']):>3} sends "
                     f"({num(r['sends_per_1000_reach'])}/1k reach)  {r['caption']}")
    t = d["totals"]
    lines += ["", f"TOTALS  {num(t['profile_visits'])} profile visits -> {num(t['follows'])} follows "
                  f"({pct(d['follows_per_profile_visit'], 1)})   {num(t['shares'])} shares   {num(t['saves'])} saves",
              profile_sample(d["profile_activity_sample"]),
              send_rate_sample(d["send_rate_sample"]), "",
              "WHAT THE DATA SAYS"]
    for i, f in enumerate(d["findings"], 1):
        lines.append(f"  {i}. {f['claim']}")
        lines.append(f"     evidence: {f['evidence']}  (confidence: {f['confidence']})")
    return "\n".join(lines)


def human_plan(d):
    lines = [f"BOOST PLAN  @{d['account']}  budget {d['budget']:g} over {d['days']} days",
             f"VERDICT: {d['verdict']}"]
    lines += [f"  - {r}" for r in d["reasons"]]
    c = d["conversion"]
    lines += ["", f"Follows per recorded profile visit: {pct(c['follows_per_profile_visit'], 1)} "
                  f"({'measured' if c['measured'] else 'too little data'}, {num(c['from_profile_visits'])} visits)",
              profile_sample(d["profile_activity_sample"])]
    if d["organic_profile_visits_per_day"]:
        lines.append(f"Free profile visits already: about {d['organic_profile_visits_per_day']:g} a day")

    def row(label, f):
        cost = f["cost_per_follower"]
        cost_text = "-" if cost[0] is None else f"{cost[0]:g} to {cost[1]:g} each"
        low_follows, high_follows = f["followers"]
        follows_text = "followers unknown" if low_follows is None else f"{low_follows:g}-{high_follows:g} followers"
        return (f"  {label:<26} {f['impressions'][0]:,}-{f['impressions'][1]:,} impressions   "
                f"{f['profile_visits'][0]}-{f['profile_visits'][1]} visits   "
                f"{follows_text}   {cost_text}")

    lines += ["", "FORECAST (ad prices and visit rate are assumed, not measured)",
              row("at today's conversion", d["forecast_at_current_conversion"])]
    for label, f in d["forecast_if_profile_converts"].items():
        lines.append(row(f"if {label} of visits follow", f))
    lines += ["", "BEST CANDIDATES (how non-followers responded)"]
    for r in d["candidates"]:
        note = f"  [{'; '.join(r['concerns'])}]" if r["concerns"] else ""
        lines.append(f"  {r['stranger_response_per_1000']:>5}  {num(r['views']):>6} views  "
                     f"{num(r['shares']):>3} sends ({num(r['sends_per_1000_reach'])}/1k reach)  "
                     f"{r['caption']}{note}")
    t = d["test"]
    lines += ["", f"TEST FIRST: spend {t['spend']:g} for {t['days']} day to {t['purpose']}."]
    return "\n".join(lines)


def human_audience(d):
    lines = [f"AUDIENCE  @{d['account']}  last {d['days']} days"]
    for key, value in d.items():
        if not isinstance(value, dict) or "by" not in value and "total" not in value:
            continue
        parts = ", ".join(f"{row['name']} {row['value']}" for row in value.get("by", []))
        total = f" total {value['total']}" if value.get("total") is not None else ""
        lines.append(f"  {key:<42}{total}  {parts}")
    if d.get("online_followers_by_hour"):
        hours = d["online_followers_by_hour"]["hours"]
        best = sorted(hours.items(), key=lambda kv: -kv[1])[:5]
        lines.append("  followers online, best hours (Pacific time): " + ", ".join(f"{h}h {n}" for h, n in best))
    lines += [f"  ! {w}" for w in d["warnings"]]
    return "\n".join(lines)


def human_scout(d):
    if "target" in d:
        lines = [f"SCOUT  @{d['target']}  {num(d.get('followers'))} followers  {num(d.get('posts'))} posts",
                 f"  bio: {(d.get('bio') or '').replace(chr(10), ' / ')[:140]}"]
    else:
        lines = [f"SCOUT  #{d['tag']}  {d['edge']}  {len(d['media'])} posts"]
    for m in d["media"][:15]:
        first = (m.get("caption") or "").strip().splitlines()
        multiple = f"{m['multiple']}x" if m.get("multiple") else "    "
        lines.append(f"  {multiple:>6}  {num(m.get('views')):>9} views  {num(m.get('likes')):>8} likes  "
                     f"{num(m.get('comments')):>6} com  {m.get('kind') or '':<8} {(m.get('posted_at') or '')[:10]}  "
                     f"{first[0][:70] if first else ''}")
        lines.append(f"          {m.get('permalink')}")
    return "\n".join(lines)


def human_comments(d):
    lines = [f"COMMENTS  {d['code']}  {d['comments_total']} comments, {d['unanswered']} without a reply, "
             f"{len(d['slides'])} slides"]
    for c in d["comments"]:
        lines.append(f"  {(c['at'] or '')[11:16]}  @{c['username']}  ({c['likes'] or 0} likes)  {c['text']}")
        lines += [f"           -> @{r['username']}: {r['text']}" for r in c["replies"]]
    return "\n".join(lines)


def human_default(data):
    return json.dumps(data, indent=2, ensure_ascii=False)


def build_parser():
    parser = argparse.ArgumentParser(prog="hit", description=__doc__)
    parser.add_argument("--version", action="version", version=version_banner(__version__))
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--human", action="store_true", help="readable output instead of JSON")
    account = argparse.ArgumentParser(add_help=False)
    account.add_argument("--account", required=True, help="account handle, without @")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("schema", parents=[common], help=COMMANDS["schema"])
    p = sub.add_parser("doctor", parents=[common], help=COMMANDS["doctor"])
    p.add_argument("--locale", default="en-US", help="Apple speech locale to check (default: en-US)")
    p = sub.add_parser("ingest", parents=[common], help=COMMANDS["ingest"])
    p.add_argument("--file", help="JSON capture file; reads stdin when omitted")
    p = sub.add_parser("sync", parents=[common, account], help=COMMANDS["sync"])
    p.add_argument("--check", action="store_true", help="only confirm the token reaches the account; record nothing")
    p.add_argument("--limit", type=int, help="read insights for the newest N posts only")
    p.add_argument("--post", help="read insights only for this previously synced media id or shortcode")
    p.add_argument("--publications", nargs="+", metavar="CODE",
                   help="register selected shortcodes from the 50 most recent owned posts without fetching insights")
    p = sub.add_parser("audience", parents=[common, account], help=COMMANDS["audience"])
    p.add_argument("--days", type=int, default=28)
    sc = sub.add_parser("scout", help="Look at other accounts and hashtags").add_subparsers(dest="action", required=True)
    p = sc.add_parser("account", parents=[common, account], help=COMMANDS["scout account"])
    p.add_argument("--target", required=True, help="the public account to look at")
    p.add_argument("--limit", type=int, default=30)
    p = sc.add_parser("tag", parents=[common, account], help=COMMANDS["scout tag"])
    p.add_argument("--tag", required=True)
    p.add_argument("--recent", action="store_true", help="last 24 hours instead of top posts")
    p = sub.add_parser("comments", parents=[common, account], help=COMMANDS["comments"])
    p.add_argument("--post", required=True, help="media id or shortcode")
    sub.add_parser("posts", parents=[common, account], help=COMMANDS["posts"])
    sub.add_parser("audit", parents=[common, account], help=COMMANDS["audit"])

    b = sub.add_parser("boost", help="Plan and measure paid boosts").add_subparsers(dest="action", required=True)
    p = b.add_parser("plan", parents=[common, account], help=COMMANDS["boost plan"])
    p.add_argument("--budget", type=float, required=True)
    p.add_argument("--days", type=int, required=True)
    for name in boost.ASSUMED:
        p.add_argument(f"--{name.replace('_', '-')}", type=float, help=f"override assumed {name}")
    p = b.add_parser("start", parents=[common, account], help=COMMANDS["boost start"])
    p.add_argument("--post", required=True)
    p.add_argument("--budget", type=float, required=True)
    p.add_argument("--days", type=int, required=True)
    p.add_argument("--goal", default="profile_visits")
    p.add_argument("--followers", type=int, required=True, help="follower count right now")
    p = b.add_parser("log", parents=[common, account], help=COMMANDS["boost log"])
    p.add_argument("--campaign", required=True)
    p.add_argument("--spend", type=float, required=True, help="total spent so far")
    p.add_argument("--impressions", type=int, required=True, help="total ad impressions so far")
    p.add_argument("--visits", type=int, required=True, help="total profile visits from the ad so far")
    p.add_argument("--followers", type=int, required=True, help="follower count right now")
    p = b.add_parser("result", parents=[common, account], help=COMMANDS["boost result"])
    p.add_argument("--campaign", required=True)
    for extension in EXTENSIONS:
        extension.register(sub, common, account)
    return parser


def run(args):
    if args.command == "doctor":
        return "doctor", doctor.inspect(args.locale), doctor.human
    for extension in EXTENSIONS:
        handled = extension.run(args)
        if handled:
            return handled
    if args.command == "schema":
        return "schema", {
            "format": "hit.schema", "version": __version__, "protocol_version": PROTOCOL,
            "build": build_identity(),
            "home": str(store.home()), "commands": COMMANDS,
            "output": {"success": ["protocol_version", "ok", "command", "data"],
                       "failure": ["protocol_version", "ok", "command", "error{code,message}"]},
            "mix": ext_mix.schema(), "compose": studio_compose.schema(), "pipeline": ext_pipeline.schema(),
            "ingest_payload": {
                "account": "handle", "captured_at": "ISO 8601", "source": "chrome-dashboard | api",
                "account_metrics": "optional object, e.g. followers, reels, profile_visits_90d",
                "posts": [{"id": "media id", "code": "shortcode", "kind": "post | reel | story",
                           "caption": "text", "posted_at": "optional ISO 8601", "metrics": "object"}]},
        }, human_default
    if args.command == "ingest":
        raw = open(args.file).read() if args.file else sys.stdin.read()
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise store.HitError("invalid_json", str(exc)) from exc
        return "ingest", store.ingest(payload), human_default
    if args.command == "sync":
        if args.publications is not None:
            if args.check or args.limit is not None or args.post is not None:
                raise store.HitError("invalid_options", "--publications cannot be used with --check, --limit or --post")
            payload = api.capture_publications(args.account, args.publications)
            result = store.ingest(payload)
            result.update(captured_at=payload["captured_at"], publications=payload["posts"],
                          missing_codes=payload["missing_codes"])
            return "sync", result, human_default
        post = None
        if args.post is not None:
            if args.check or args.limit is not None:
                raise store.HitError("invalid_options", "--post cannot be used with --check or --limit")
            post = next((p for p in store.load(args.account)["posts"]
                         if args.post in (p["id"], p.get("code"))), None)
            if not post or not post.get("graph_id"):
                raise store.HitError("unknown_post", f"no synced post '{args.post}' for {args.account}; run hit sync")
            payload = api.capture_post(args.account, post)
        elif args.check:
            return "sync", api.check_account(args.account), human_default
        else:
            payload = api.capture(args.account, limit=args.limit)
        result = store.ingest(payload)
        result.update(captured_at=payload["captured_at"], account_metrics=payload["account_metrics"],
                      warnings=payload["warnings"])
        if post:
            result.update(post_id=post["id"], post_code=post.get("code"))
        return "sync", result, human_default
    if args.command == "audience":
        return "audience", api.audience(args.account, days=args.days), human_audience
    if args.command == "scout":
        if args.action == "account":
            found = api.discover(args.account, args.target, limit=args.limit)
            found["media"] = analysis.rank_scouted(found["media"], found.get("followers"))
            store.save_scout("accounts", found["target"], found)
        else:
            found = api.hashtag(args.account, args.tag, recent=args.recent)
            found["media"] = sorted(found["media"], key=lambda m: m.get("likes") or 0, reverse=True)
            store.save_scout("tags", found["tag"], found)
        return f"scout {args.action}", found, human_scout
    if args.command == "comments":
        post = next((p for p in store.load(args.account)["posts"] if args.post in (p["id"], p.get("code"))), None)
        if not post or not post.get("graph_id"):
            raise store.HitError("unknown_post", f"no synced post '{args.post}' for {args.account}; run hit sync")
        api.prefer_account_token(args.account)
        detail = api.post_detail(post["graph_id"])
        replied = {r["username"] for c in detail["comments"] for r in c["replies"]}
        return "comments", {"account": args.account, "post": post["id"], "code": post.get("code"),
                            "caption": post.get("caption"), "comments_total": len(detail["comments"]),
                            "unanswered": sum(1 for c in detail["comments"]
                                              if c["username"] != args.account and not c["replies"]),
                            "owner_replied": args.account in replied, **detail}, human_comments
    if args.command == "posts":
        rows, med = analysis.enrich(store.load(args.account)["posts"])
        return "posts", {"account": args.account, "median_views": med, "posts": rows}, human_default
    if args.command == "audit":
        return "audit", analysis.audit(store.load(args.account)), human_audit
    name = f"boost {args.action}"
    if args.action == "plan":
        overrides = {k: getattr(args, k) for k in boost.ASSUMED}
        return name, boost.plan(store.load(args.account), args.budget, args.days, overrides), human_plan
    if args.action == "start":
        return name, boost.start(args.account, args.post, args.budget, args.days, args.goal,
                                 args.followers), human_default
    if args.action == "log":
        return name, boost.log(args.account, args.campaign, args.spend, args.impressions,
                               args.visits, args.followers), human_default
    return name, boost.result(args.account, args.campaign), human_default


def main(argv=None):
    args = build_parser().parse_args(argv)
    label = " ".join(part for part in (args.command, getattr(args, "action", None)) if part)
    try:
        command, data, render = run(args)
    except store.HitError as exc:
        print(json.dumps(failure(label, exc.code, exc.message, details=exc.details)))
        return 1
    except FileNotFoundError as exc:
        print(json.dumps(failure(label, "file_not_found", str(exc))))
        return 1
    if getattr(args, "human", False):
        print(render(data))
    else:
        print(json.dumps(envelope(command, data), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
