"""Decide whether and what to boost, then measure what the money bought.

A plan uses the account's own numbers wherever they exist and labels every
other input as assumed. A campaign log replaces the assumptions with measured
cost per profile visit and per follower.
"""
from __future__ import annotations

from . import analysis, store

# Not measured for this account. Replace with real values once a test has run.
ASSUMED = {
    "cpm_low": 5.0,            # cost per 1,000 ad impressions, account currency
    "cpm_high": 12.0,
    "visit_rate_low": 0.005,   # share of ad impressions that visit the profile
    "visit_rate_high": 0.02,
}
MIN_VISITS_FOR_MEASURED_CONVERSION = 100
HEALTHY_CONVERSION = 0.03


def plan(state: dict, budget: float, days: int, overrides: dict | None = None) -> dict:
    result = analysis.audit(state)
    inputs = dict(ASSUMED, **{k: v for k, v in (overrides or {}).items() if v is not None})
    visits = result["totals"]["profile_visits"]
    conversion = result["follows_per_profile_visit"]
    conversion_measured = conversion is not None and visits >= MIN_VISITS_FOR_MEASURED_CONVERSION

    def forecast(rate):
        low_impr = budget / inputs["cpm_high"] * 1000
        high_impr = budget / inputs["cpm_low"] * 1000
        low_visits = low_impr * inputs["visit_rate_low"]
        high_visits = high_impr * inputs["visit_rate_high"]
        return {
            "impressions": [round(low_impr), round(high_impr)],
            "profile_visits": [round(low_visits), round(high_visits)],
            "followers": [round(estimated_visits * rate, 1) if rate is not None else None
                          for estimated_visits in (low_visits, high_visits)],
            "cost_per_follower": [round(budget / (high_visits * rate), 2) if rate else None,
                                  round(budget / (low_visits * rate), 2) if rate else None],
        }

    candidates = []
    for row in result["ranked_by_stranger_response"]:
        reasons = []
        if row["outlier_multiple"] is not None and row["outlier_multiple"] < 1:
            reasons.append("below the account's median views")
        candidates.append(dict(row, concerns=reasons))

    account = state.get("account_metrics") or {}
    organic_daily = account["profile_visits_90d"] / 90 if account.get("profile_visits_90d") else None

    reasons, verdict = [], "test"
    if conversion_measured and conversion < HEALTHY_CONVERSION:
        verdict = "fix_profile_first"
        reasons.append(f"the measured posts show {conversion:.1%} follows per recorded profile visit")
    if organic_daily:
        paid_high = forecast(None)["profile_visits"][1]
        if organic_daily * days >= paid_high:
            reasons.append(f"the profile already gets about {organic_daily * days:.0f} free visits in {days} days, "
                           f"as many as the budget is forecast to buy at best ({paid_high})")
    if not candidates:
        verdict = "no_candidate"
        reasons.append("no post has a follower versus non-follower split yet")

    return {
        "account": state["account"],
        "budget": budget,
        "days": days,
        "verdict": verdict,
        "reasons": reasons,
        "candidates": candidates[:5],
        "conversion": {"follows_per_profile_visit": conversion, "measured": conversion_measured,
                       "from_profile_visits": visits},
        "profile_activity_sample": result["profile_activity_sample"],
        "forecast_at_current_conversion": forecast(conversion if conversion_measured else None),
        "forecast_if_profile_converts": {"5%": forecast(0.05), "10%": forecast(0.10)},
        "organic_profile_visits_per_day": round(organic_daily, 1) if organic_daily else None,
        "assumed_inputs": inputs,
        "test": {"spend": round(budget / days, 2), "days": 1,
                 "purpose": "measure the real cost per 1,000 impressions and profile-visit rate "
                            "before spending the rest"},
    }


def _campaigns_path(handle: str):
    return store.account_dir(handle) / "campaigns.jsonl"


def start(handle: str, post_id: str, budget: float, days: int, goal: str, followers: int) -> dict:
    rows = store.read_jsonl(_campaigns_path(handle))
    campaign_id = f"c{sum(1 for r in rows if r['type'] == 'start') + 1}"
    row = {"type": "start", "campaign": campaign_id, "post": post_id, "budget": budget,
           "days": days, "goal": goal, "followers_at_start": followers, "at": store.now_iso()}
    store.append_jsonl(_campaigns_path(handle), [row])
    return row


def log(handle: str, campaign: str, spend: float, impressions: int, visits: int, followers: int) -> dict:
    rows = store.read_jsonl(_campaigns_path(handle))
    if not any(r["type"] == "start" and r["campaign"] == campaign for r in rows):
        raise store.HitError("unknown_campaign", f"no campaign '{campaign}' for {handle}")
    row = {"type": "log", "campaign": campaign, "spend_total": spend, "impressions_total": impressions,
           "profile_visits_total": visits, "followers_now": followers, "at": store.now_iso()}
    store.append_jsonl(_campaigns_path(handle), [row])
    return result(handle, campaign)


def result(handle: str, campaign: str) -> dict:
    rows = [r for r in store.read_jsonl(_campaigns_path(handle)) if r.get("campaign") == campaign]
    begin = next((r for r in rows if r["type"] == "start"), None)
    if not begin:
        raise store.HitError("unknown_campaign", f"no campaign '{campaign}' for {handle}")
    logs = [r for r in rows if r["type"] == "log"]
    if not logs:
        return {"campaign": begin, "measured": None}
    last = logs[-1]
    gained = last["followers_now"] - begin["followers_at_start"]

    def per(amount, count):
        return round(amount / count, 2) if count else None

    return {
        "campaign": begin,
        "measured": {
            "spend": last["spend_total"],
            "impressions": last["impressions_total"],
            "profile_visits": last["profile_visits_total"],
            "followers_gained": gained,
            "cpm": per(last["spend_total"] * 1000, last["impressions_total"]),
            "visit_rate": round(last["profile_visits_total"] / last["impressions_total"], 4)
            if last["impressions_total"] else None,
            "cost_per_profile_visit": per(last["spend_total"], last["profile_visits_total"]),
            "cost_per_follower": per(last["spend_total"], gained) if gained > 0 else None,
            "note": "followers gained includes any organic growth during the campaign",
            "as_of": last["at"],
        },
    }
