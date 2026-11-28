"""Read only the observed en-US Instagram Android UIAutomator panels."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from . import store


def _invalid(message):
    raise store.HitError("invalid_insights", message)


def _value(lines, label, *, optional=False):
    positions = [i for i, line in enumerate(lines) if line == label]
    if not positions and optional:
        return None
    if len(positions) != 1 or positions[0] + 1 >= len(lines):
        _invalid(f"native panel: missing or ambiguous {label}")
    return lines[positions[0] + 1]


def _count(lines, label, *, optional=False):
    value = _value(lines, label, optional=optional)
    if value is None or value in ("--", "—", "–"):
        return None
    if not re.fullmatch(r"(?:\d+|[1-9]\d{0,2}(?:,\d{3})+)", value):
        _invalid(f"native {label}: expected exact count or --, got {value!r}")
    return int(value.replace(",", ""))


def parse_panel(raw):
    """Return one tab's metrics; never merge captures or infer post identity."""
    if len(raw) > 4 * 1024 * 1024:
        _invalid("native XML exceeds supported size")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        _invalid("native XML must be UTF-8")
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)", text, re.I):
        _invalid("native XML must not contain a DTD or entities")
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        _invalid("malformed native XML")
    if root.tag != "hierarchy" or any(n.tag != "node" for n in list(root)):
        _invalid("expected one UIAutomator hierarchy")
    nodes = list(root.iter("node"))
    if not nodes or any(n.get("package") != "com.instagram.android" for n in nodes):
        _invalid("native XML must contain only Instagram app nodes")
    lines = [n.get("text", "").strip() for n in nodes if n.get("text", "").strip()]
    for heading in ("Reel insights", "Overview", "Engagement", "Audience"):
        if lines.count(heading) != 1:
            _invalid(f"unsupported native panel: expected one {heading}")
    selected_tabs = [child.get("text") for node in nodes if node.get("selected") == "true"
                     for child in node.iter("node")
                     if child.get("text") in ("Overview", "Engagement", "Audience")]
    summary = lines.count("Summary")
    actions = lines.count("Actions after viewing")
    metrics = {}
    if summary == 1 and actions == 0 and selected_tabs == ["Overview"]:
        if lines.count("Views over time") != 1:
            _invalid("incomplete native Overview: missing Views over time boundary")
        start, end = lines.index("Summary"), lines.index("Views over time")
        if start >= end or "Interactions" in lines:
            _invalid("unsupported native Overview layout")
        section = lines[start + 1:end]
        display = _value(section, "Average watch time")
        if display in ("--", "—", "–"):
            duration = None
        elif re.fullmatch(r"\d+s", display):
            duration = int(display[:-1]) * 1000
        else:
            _invalid("native Average watch time: expected observed whole-second form (e.g. 8s) or --")
        metrics.update({
            "views": _count(section, "Views"),
            "ui_viewers": _count(section, "Viewers"),
            "follows": _count(section, "Follows"),
            "avg_watch_time_ms": duration,
            "ui_avg_watch_time_display": display,
            "avg_watch_time_precision": "displayed whole seconds; millisecond field is a unit conversion, not extra precision",
            "retention_status": "average_watch_time_observed_native" if duration is not None else "average_watch_time_unavailable_native",
            "native_tab": "Overview",
        })
    elif actions == 1 and summary == 0 and selected_tabs == ["Engagement"]:
        if lines.count("Interactions") != 1:
            _invalid("incomplete native Engagement: missing Interactions")
        start, end = lines.index("Actions after viewing"), lines.index("Interactions")
        if start >= end:
            _invalid("unsupported native Engagement layout")
        action_lines = lines[start + 1:end]
        interaction_lines = lines[end + 1:]
        metrics.update({
            "follows": _count(action_lines, "Follows"),
            "profile_visits": _count(action_lines, "Profile visits", optional=True),
            "native_tab": "Engagement",
        })
        for label in ("Likes", "Comments", "Reposts", "Shares", "Saves"):
            metrics[label.lower()] = _count(interaction_lines, label)
    else:
        _invalid("expected exactly one native Overview or Engagement panel")
    return metrics
