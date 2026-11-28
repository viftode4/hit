"""Rank candidate moments from independent local-motion and audio cues."""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from pathlib import Path
from statistics import median

from . import ext_media as media, store

_GRID = 24
_TILES = _GRID * _GRID
_TIME = re.compile(r"\bpts_time:\s*(\S+)")
_SCENE_THRESHOLD = 0.35
_SCENE_BURST_SECONDS = 0.15


def _samples(log: str, prefix: str, key: str, *, floor: float = -96.0) -> list[tuple[float, float]]:
    result = []
    timestamp = None
    for line in log.splitlines():
        if not line.startswith(prefix):
            continue
        match = _TIME.search(line)
        if match:
            timestamp = media._number(match[1])
        value = None
        if key in line:
            raw = line.rsplit(key, 1)[1].strip()
            value = floor if raw == "-inf" else media._number(raw)
        if timestamp is not None and value is not None:
            result.append((timestamp, value))
    return result


def with_scene_edges(graph: str) -> str:
    # Inspect cuts on source-rate frames while the existing motion branch samples for ranking.
    return ("split[shots][motion];[shots]scale=240:144:flags=area,format=gray,"
            f"select='gt(scene,{_SCENE_THRESHOLD})',metadata@shot_edge=mode=print:key=lavfi.scene_score,"
            f"nullsink;[motion]{graph}")


def scene_edges(log: str) -> list[tuple[float, float]]:
    hits = sorted(_samples(log, "[metadata@shot_edge", "lavfi.scene_score="))
    groups = []
    for hit in hits:
        if not groups or hit[0] - groups[-1][-1][0] > _SCENE_BURST_SECONDS:
            groups.append([])
        groups[-1].append(hit)
    # A flash during a cut can trigger nearby spikes. Use the strongest reported edge.
    return [max(group, key=lambda hit: (hit[1], -hit[0])) for group in groups]


def shot_window(peak: float, duration: float, before: float, after: float,
                edges: list[float]) -> tuple[float, float]:
    start, end = max(0, peak - before), min(duration, peak + after)
    boundary = bisect_right if after else bisect_left
    index = boundary(edges, peak)
    left = edges[index - 1] if index else 0
    right = edges[index] if index < len(edges) else duration
    if before and after and (left > 0 or right < duration) and right - left <= before + after:
        return left, right
    if left <= start and end <= right:
        return start, end
    if before and after:
        length = min(right - left, before + after)
        start = max(left, min(start, right - length))
        return start, min(right, start + length)
    return max(left, start), min(right, end)


def _visual(ffmpeg, source, stream, rate, raw):
    sample = f"select='isnan(prev_selected_t)+gt(floor(t*{rate}),floor(prev_selected_t*{rate}))'"
    graph = (
        f"scale=240:144:flags=area,format=gray,{sample},select='gte(scene,0)',"
        "metadata=mode=print:key=lavfi.scene_score,tblend=all_mode=difference,"
        f"scale={_GRID}:{_GRID}:flags=area,showinfo"
    )
    log = media._run([ffmpeg, "-hide_banner", "-nostats", "-v", "info", "-nostdin",
                      "-i", str(source), "-map", f"0:{stream}", "-an", "-vf", with_scene_edges(graph),
                      "-fps_mode", "passthrough", "-c:v", "rawvideo", "-threads:v", "1",
                      "-pix_fmt", "gray", "-f", "rawvideo", str(raw)]).stderr
    cut_times = [t for t, s in _samples(log, "[Parsed_metadata", "lavfi.scene_score=") if s > 0.28]
    times = [float(match[1]) for line in log.splitlines() if line.startswith("[Parsed_showinfo")
             and (match := _TIME.search(line))]
    data = raw.read_bytes()
    if len(data) != len(times) * _TILES:
        raise store.HitError("invalid_media", "FFmpeg returned mismatched motion samples and timestamps")

    general, compact = [], []
    for offset, timestamp in enumerate(times):
        tiles = sorted(data[offset * _TILES:(offset + 1) * _TILES])
        broad = sum(tile >= 15 for tile in tiles) / _TILES
        upper = tiles[int(0.95 * (_TILES - 1))]
        general.append((timestamp, upper if broad < 0.95 else 0))
        # Look separately at changes that occupy too few tiles for the 95th percentile.
        compact.append((timestamp, tiles[-2] - upper if broad < 0.10 else 0))

    return (_visual_peaks(general, cut_times, rate, 0.2),
            _visual_peaks(compact, cut_times, rate, 0.8), len(times), scene_edges(log))


def _visual_peaks(scored, cut_times, rate, persistence):
    results = []
    cut_index = 0
    guard = max(0.17, 1.0 / rate)
    radius = max(1, round(rate * 0.14))
    for index, (timestamp, score) in enumerate(scored):
        while cut_index < len(cut_times) and cut_times[cut_index] < timestamp - guard:
            cut_index += 1
        if cut_index < len(cut_times) and cut_times[cut_index] <= timestamp + guard:
            continue
        neighbor = median(s for _, s in scored[max(0, index - radius):index + radius + 1])
        if score >= 5 and neighbor >= 3:
            results.append((timestamp, score * (1 - persistence) + neighbor * persistence))
    return results


def _audio(ffmpeg, source, stream):
    graph = (
        "aresample=8000:async=1:first_pts=0,asetnsamples=n=800:p=0,"
        "astats=metadata=1:reset=1:measure_perchannel=none:measure_overall=RMS_level,"
        "ametadata=mode=print:key=lavfi.astats.Overall.RMS_level"
    )
    log = media._run([ffmpeg, "-hide_banner", "-nostats", "-v", "info", "-nostdin",
                      "-i", str(source), "-map", f"0:{stream}", "-vn", "-af", graph,
                      "-f", "null", "-"]).stderr
    levels = _samples(log, "[Parsed_ametadata", "lavfi.astats.Overall.RMS_level=")
    if not levels:
        return []
    values = sorted(value for _, value in levels)
    noise_floor = values[int(0.3 * (len(values) - 1))]
    threshold = max(-48, noise_floor + 9, values[-1] - 23)
    bursts = []
    for timestamp, value in levels:
        if value < threshold:
            continue
        if not bursts or timestamp - bursts[-1][-1][0] > 0.31:
            bursts.append([])
        bursts[-1].append((timestamp, value))
    result = []
    for burst in bursts:
        if len(burst) < 4:
            continue
        # Require 0.4 seconds of sound so a brief spike cannot dominate a sequence.
        score = median(level - threshold for _, level in burst) * min(1, len(burst) / 8)
        timestamp = burst[len(burst) // 2][0] + 0.05
        result.append((timestamp, score))
    return result


def _rank(samples, signal, weight):
    if not samples:
        return []
    strongest = max(score for _, score in samples)
    if strongest <= 0:
        return []
    return [{"peak": timestamp, "score": round(weight * score / strongest, 3), "signals": [signal]}
            for timestamp, score in samples]


def rank_candidates(ffmpeg: str, source: Path, video: dict, audio: dict, rate: int, raw: Path,
                    limit: int, *, window_seconds: float = 3.0) -> tuple[list[dict], int, list[tuple[float, float]]]:
    """Return scored inspection points, the sample count and strong scene edges."""
    visual, compact, sample_count, edges = _visual(ffmpeg, source, video["index"], rate, raw)
    sound = _audio(ffmpeg, source, audio["index"]) if audio else []
    candidates = (_rank(visual, "motion", 100) + _rank(compact, "small_motion", 92)
                  + _rank(sound, "sustained_audio", 96))
    selected = []
    separation = max(1.5, window_seconds / 2)
    for candidate in sorted(candidates, key=lambda entry: (-entry["score"], entry["peak"])):
        nearby = min(selected, key=lambda entry: abs(candidate["peak"] - entry["peak"]), default=None)
        if nearby is None or abs(candidate["peak"] - nearby["peak"]) >= separation:
            if len(selected) < limit:
                selected.append(candidate)
            continue
        if abs(candidate["peak"] - nearby["peak"]) >= 1.5:
            continue
        for signal in candidate["signals"]:
            if signal not in nearby["signals"]:
                nearby["signals"].append(signal)
    return selected, sample_count, edges
