"""Turn raw post metrics into the numbers that say what worked and why.

Raw views mostly reflect how many people already follow the account, so the
audit ranks by how people who do not follow responded, and separates a hook
problem (nobody watches) from a profile problem (they watch and do not follow).
"""
from __future__ import annotations

from statistics import median


def _ratio(top, bottom):
    if top is None or not bottom:
        return None
    return top / bottom


def _complete_sum(values):
    """A total is known only when every contributing value is known."""
    values = list(values)
    return sum(values) if values and all(value is not None for value in values) else None


def derive(post: dict) -> dict:
    """Rates for one post. Missing inputs give None, never a guessed value."""
    m = post.get("metrics") or {}
    views = m.get("views")
    reach = m.get("reach")
    nf_views_pct = m.get("views_nonfollower_pct")
    nf_inter_pct = m.get("interactions_nonfollower_pct")
    interactions = m.get("interactions")
    if interactions is None:
        interactions = _complete_sum(m.get(k) for k in ("likes", "comments", "saves", "shares"))

    stranger_views = views * nf_views_pct / 100 if views is not None and nf_views_pct is not None else None
    stranger_interactions = (interactions * nf_inter_pct / 100
                             if interactions is not None and nf_inter_pct is not None else None)
    response = _ratio(stranger_interactions, stranger_views)

    return {
        "views": views,
        "reach": reach,
        "ui_viewers": m.get("ui_viewers", m.get("viewers")),
        "interactions": interactions,
        "nonfollower_view_share": nf_views_pct / 100 if nf_views_pct is not None else None,
        "stranger_views": round(stranger_views) if stranger_views is not None else None,
        "stranger_interactions": round(stranger_interactions, 1) if stranger_interactions is not None else None,
        # interactions from people who do not follow, per 1,000 of their views
        "stranger_response_per_1000": round(response * 1000, 1) if response is not None else None,
        "likes_per_reach": _ratio(m.get("likes"), reach),
        "sends_per_reach": _ratio(m.get("shares"), reach),
        "saves_per_reach": _ratio(m.get("saves"), reach),
        "visits_per_reach": _ratio(m.get("profile_visits"), reach),
        "follows_per_visit": _ratio(m.get("follows"), m.get("profile_visits")),
        "from_profile_share": _ratio(m.get("from_profile"), views),
    }


def enrich(posts: list[dict]) -> tuple[list[dict], float | None]:
    """Attach derived rates and the outlier multiple (views / account median)."""
    rows = [dict(p, derived=derive(p)) for p in posts]
    viewed = [r["derived"]["views"] for r in rows if r["derived"]["views"] is not None]
    med = median(viewed) if viewed else None
    for row in rows:
        views = row["derived"]["views"]
        row["derived"]["outlier_multiple"] = round(views / med, 2) if med and views is not None else None
    return rows, med


def _sum(rows, key):
    return _complete_sum((r.get("metrics") or {}).get(key) for r in rows)


def _sample_confidence(posts):
    return "low" if posts < 10 else "medium" if posts < 30 else "high"


def audit(state: dict) -> dict:
    rows, med = enrich(state["posts"])
    measured = [r for r in rows if r["derived"]["views"] is not None]
    visits, follows = _sum(measured, "profile_visits"), _sum(measured, "follows")
    paired_profile_metrics = [
        row["metrics"] for row in measured
        if all(row["metrics"].get(key) is not None for key in ("profile_visits", "follows"))
    ]
    shares, saves = _sum(measured, "shares"), _sum(measured, "saves")
    reach_total = _complete_sum(r["derived"]["reach"] for r in measured)
    send_rows = [r for r in measured if r["derived"]["sends_per_reach"] is not None]
    paired_shares = _sum(send_rows, "shares")
    paired_reach = _sum(send_rows, "reach")
    send_rate = _ratio(paired_shares, paired_reach)
    conversion = _ratio(follows, visits)
    account = state.get("account_metrics") or {}

    findings = []

    def add(code, claim, evidence, confidence):
        findings.append({"code": code, "claim": claim, "evidence": evidence, "confidence": confidence})

    n = len(measured)
    sample = _sample_confidence(n)

    if n and shares == 0:
        reach_evidence = (f"sum of post reach {reach_total:,}" if reach_total is not None
                          else "reach unknown")
        add("nothing_sent",
            "No shares were recorded for the measured posts.",
            f"0 shares across {n} posts; {reach_evidence}", sample)
    sent = [r for r in send_rows if r["metrics"]["shares"] > 0]
    if sent:
        top = max(sent, key=lambda r: r["derived"]["sends_per_reach"])
        title = ((top.get("caption") or "").strip().splitlines() or [""])[0][:60]
        add("most_sent",
            f"'{title}' had the highest recorded send rate per reach.",
            f"{top['metrics']['shares']} sends from a reach of {top['derived']['reach']:,} "
            f"({top['derived']['sends_per_reach'] * 1000:.1f} per 1,000); "
            f"{len(send_rows)} of {n} posts with views had both inputs",
            _sample_confidence(len(send_rows)))
    if visits is not None and visits >= 100 and conversion is not None and conversion < 0.03:
        add("profile_not_converting",
            "The measured posts report few follows per recorded profile visit.",
            f"{follows} follows from {visits} profile visits ({conversion:.1%})", "medium" if visits < 1000 else "high")
    profile_shares = [r["derived"]["from_profile_share"] for r in measured
                      if r["derived"]["from_profile_share"] is not None]
    if profile_shares and median(profile_shares) > 0.5:
        add("views_come_from_profile",
            "Most views come from people browsing the profile, not from Instagram recommending the posts.",
            f"median {median(profile_shares):.0%} of a post's views come from the profile "
            f"({len(profile_shares)} posts)", sample)
    if account.get("reels") == 0:
        add("no_reels",
            "The account has never posted a Reel, the format Instagram uses most to reach people who do not follow.",
            "0 reels on the profile", "high")
    daily = account.get("profile_visits_90d")
    if daily:
        add("free_profile_traffic",
            "The profile already gets steady visits without paying for them.",
            f"{daily} profile visits in 90 days, about {daily / 90:.0f} a day", "high")

    ranked = sorted((r for r in measured if r["derived"]["stranger_response_per_1000"] is not None),
                    key=lambda r: r["derived"]["stranger_response_per_1000"], reverse=True)

    def brief(row):
        d = row["derived"]
        metrics = row.get("metrics") or {}
        title = (row.get("caption") or "").strip().splitlines()
        sends = d["sends_per_reach"]
        return {"id": row["id"], "code": row.get("code"), "caption": title[0][:60] if title else "",
                "kind": row.get("kind"), "shares": metrics.get("shares"), "reposts": metrics.get("reposts"),
                "sends_per_1000_reach": round(sends * 1000, 1) if sends is not None else None,
                "posted_at": row.get("posted_at"), "views": d["views"],
                "outlier_multiple": d["outlier_multiple"],
                "nonfollower_view_share": d["nonfollower_view_share"],
                "stranger_response_per_1000": d["stranger_response_per_1000"],
                "follows": (row.get("metrics") or {}).get("follows"),
                "profile_visits": (row.get("metrics") or {}).get("profile_visits"),
                # the follower split only comes from the dashboard and can be older than the views
                "split_as_of": row.get("split_captured_at")}

    return {
        "account": state["account"],
        "posts_total": len(rows),
        "posts_with_views": n,
        "median_views": med,
        "totals": {"profile_visits": visits, "follows": follows, "shares": shares, "saves": saves,
                   "reach": reach_total},
        "follows_per_profile_visit": conversion,
        "profile_activity_sample": {
            "posts": len(paired_profile_metrics),
            "viewed_posts": n,
            "profile_visits": _complete_sum(m["profile_visits"] for m in paired_profile_metrics),
            "follows": _complete_sum(m["follows"] for m in paired_profile_metrics),
        },
        "send_rate_sample": {
            "posts": len(send_rows),
            "viewed_posts": n,
            "shares": paired_shares,
            "reach": paired_reach,
            "shares_per_1000_reach": round(send_rate * 1000, 1) if send_rate is not None else None,
        },
        "ranked_by_stranger_response": [brief(r) for r in ranked],
        "unranked": [brief(r) for r in measured if r["derived"]["stranger_response_per_1000"] is None],
        "findings": findings,
        "sample_confidence": sample,
    }


def rank_scouted(media: list[dict], followers: int | None = None) -> list[dict]:
    """Rank someone else's posts by how far each beat that account's own median.

    Views are used when Instagram reports them, likes otherwise; `basis` says which.
    """
    basis = "views" if sum(1 for m in media if m.get("views")) >= len(media) / 2 and media else "likes"
    values = [m[basis] for m in media if m.get(basis)]
    med = median(values) if values else None
    rows = []
    for m in media:
        value = m.get(basis)
        rows.append(dict(m, basis=basis,
                         multiple=round(value / med, 2) if med and value else None,
                         likes_per_1000_followers=round(m["likes"] / followers * 1000, 1)
                         if followers and m.get("likes") is not None else None))
    return sorted(rows, key=lambda r: r["multiple"] or 0, reverse=True)
