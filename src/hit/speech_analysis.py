"""Local Apple transcription and speech-based clip candidates."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
from bisect import bisect_left, bisect_right
from pathlib import Path

from . import ext_media as media, store

SILENCE = re.compile(r"\bsilence_(start|end):\s*(-?\d+(?:\.\d+)?)")
SENTENCE_END = re.compile(r"""[.!?…]["'”’)\]]*$""")
MAX_PHRASE_SECONDS = 35.0
ZONE_PAUSE_SECONDS = 0.85
SHORT_PAUSE_SECONDS = 0.32
CONTEXT_OPENER = re.compile(
    r"^(?:(?:actually|all right|anyway|because|exactly|hold that thought|okay|right|so|uh|um|well|welcome|yeah)\b"
    r"|for (?:an|another) example of (?:that|this)\b)|\bthese questions\b",
    re.IGNORECASE,
)
HANDOVER_OPENER = re.compile(
    r"^(?:(?:so[\s,]+)?(?:just\s+)?out of (?:my\s+)?curiosity\b"
    r"|(?:all right|alrighty)[,\s]+welcome\b)", re.IGNORECASE,
)
PENDING_QUESTION = re.compile(
    r"\b(?:just\s+)?out of (?:my\s+)?curiosity[.!?…]*$", re.IGNORECASE,
)
DANGLING_WORD = re.compile(
    r'\s*(?:a|an|and|as|at|because|but|by|for|from|how|if|in|of|on|or|our|the|their|to|what|when|why|with)[,;:]?\s*',
    re.IGNORECASE,
)
APPLE_SOURCE = Path(__file__).with_name("speech_analyzer.swift")


def apple_supported() -> bool:
    version = platform.mac_ver()[0].partition(".")[0]
    return platform.system() == "Darwin" and version.isdecimal() and int(version) >= 26


def apple_asset_status(locale: str) -> dict:
    result = {"requested_locale": locale, "locale": None, "asset_status": "unavailable", "swift": None}
    if not apple_supported():
        return result
    swift = shutil.which("swift")
    result.update(swift=swift, asset_status="unknown")
    if not swift or not APPLE_SOURCE.is_file():
        return result
    try:
        with tempfile.TemporaryDirectory(prefix="hit-apple-inventory-", dir="/tmp") as directory:
            env = dict(os.environ, CFFIXED_USER_HOME=directory, HOME=directory, TMPDIR=directory,
                       XDG_CACHE_HOME=directory)
            for name in ("CLANG_MODULE_CACHE_PATH", "SWIFT_MODULE_CACHE_PATH", "SWIFT_MODULECACHE_PATH"):
                env.pop(name, None)
            # Swift uses the macOS compiler cache outside the profile and working directory.
            probe = subprocess.run(
                [swift, str(APPLE_SOURCE.resolve()), "--asset-status", locale],
                cwd=directory, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                timeout=35, check=True,
            )
        inventory = json.loads(probe.stdout)
        if inventory["asset_status"] in {"installed", "supported", "downloading", "unsupported", "unavailable"}:
            result.update(locale=inventory.get("locale"), asset_status=inventory["asset_status"])
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError):
        pass
    return result


def transcribe_apple(path: Path, lang: str, *, install_asset=False, runner=None) -> dict:
    """Return source-time words and longer segments from Apple SpeechAnalyzer."""
    source = media._file(path)
    if not apple_supported():
        raise store.HitError("missing_tool", "Apple SpeechAnalyzer requires macOS 26 or later")
    if lang == "auto":
        raise store.HitError("invalid_payload", "Apple SpeechAnalyzer needs an explicit locale such as en-US")
    swift = media._tool("swift")
    ffmpeg = media._ffmpeg({"aresample"})
    with tempfile.TemporaryDirectory(prefix="hit-apple-speech-") as directory:
        audio = Path(directory) / "source.wav"
        media._run(
            [ffmpeg, "-v", "error", "-nostdin", "-i", str(source), "-map", "0:a:0", "-vn",
             "-af", "aresample=16000:async=1:first_pts=0", "-ac", "1", "-c:a", "pcm_s16le", str(audio)],
            runner,
        )
        command = [swift, str(APPLE_SOURCE), str(audio), lang]
        if install_asset:
            command.append("--asset-install")
        result = media._run(command, runner)
    try:
        transcript = json.loads(result.stdout)
        return {"words": media._words(transcript),
                "segments": media._words({"words": transcript["segments"]})}
    except (AttributeError, TypeError, KeyError, ValueError):
        raise store.HitError("invalid_transcript", "Apple SpeechAnalyzer returned malformed timestamp data") from None


def _silences(log: str, duration: float) -> list[tuple[float, float]]:
    pauses = []
    start = None
    for edge, timestamp in SILENCE.findall(log):
        seconds = min(max(0, float(timestamp)), duration)
        if edge == "start":
            start = seconds
        elif start is not None:
            if start < seconds:
                pauses.append((start, seconds))
            start = None
    if start is not None and start < duration:
        pauses.append((start, duration))
    return pauses


def _speech_zones(pauses: list[tuple[float, float]], duration: float) -> list[tuple[float, float]]:
    zones = []
    cursor = 0.0
    for start, end in pauses:
        if start > cursor:
            zones.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < duration:
        zones.append((cursor, duration))
    return zones


def _zone_words(words: list[dict], zones: list[tuple[float, float]]) -> list[list[dict]]:
    midpoints = [(left[1] + right[0]) / 2 for left, right in zip(zones, zones[1:])]
    chunks = [[] for _ in zones]
    for word in words:
        midpoint = (word["start"] + word["end"]) / 2
        location = bisect_right(midpoints, midpoint)

        def overlap(index):
            start, end = zones[index]
            return min(end, word["end"]) - max(start, word["start"])

        # Some recognizers assign a boundary word a range that straddles a long pause.
        candidates = range(max(0, location - 1), min(len(zones), location + 2))
        if not candidates:
            break
        best = max(candidates, key=overlap)
        if overlap(best) >= -0.25:
            chunks[best].append(word)
    return chunks


def _sentence_chunks(words: list[dict], short_pauses):
    starts = [word["start"] for word in words]
    lo = 0
    while lo < len(words):
        hi = lo + 1
        sentence_end = None
        while hi < len(words) and words[hi]["end"] - starts[lo] <= MAX_PHRASE_SECONDS:
            if SENTENCE_END.search(words[hi - 1]["word"]):
                sentence_end = hi
            hi += 1
        boundary = "zone_end"
        if hi < len(words):
            boundary = "duration_limit"
            if sentence_end is not None:
                hi = sentence_end
                boundary = "punctuation"
            elif short_pauses:
                # A short rest near the duration limit offers an acoustic cut
                # when the transcript supplies no sentence marks in this span.
                earliest = starts[lo] + MAX_PHRASE_SECONDS - 10
                options = []
                for start, end in short_pauses:
                    middle = (start + end) / 2
                    if earliest <= middle <= starts[hi]:
                        split = bisect_left(starts, middle)
                        if not DANGLING_WORD.fullmatch(words[split - 1]["word"]):
                            options.append((end - start, end, split))
                if options:
                    _, _, hi = max(options)
                    boundary = "audio_pause"
        yield lo, hi, boundary
        lo = hi


def _has_sentence_marks(words: list[dict]) -> bool:
    return sum(bool(SENTENCE_END.search(word["word"])) for word in words) >= max(2, len(words) / 50)


def _phrase_pauses(words: list[dict], pauses):
    # A breath or an audience beat can occur between words of one sentence.
    midpoints = [(word["start"] + word["end"]) / 2 for word in words]
    if any(left > right for left, right in zip(midpoints, midpoints[1:])):
        return pauses
    phrase_pauses = []
    for start, end in pauses:
        split = bisect_right(midpoints, (start + end) / 2)
        if 0 < split < len(words) and end - start <= 2.0:
            previous, following = words[split - 1], words[split]
            continuation = following["word"].lstrip("\"'‘“(*")[:1].islower()
            edges_match = previous["end"] >= start - 0.25 and following["start"] <= end + 0.25
            if edges_match and continuation and not SENTENCE_END.search(previous["word"]):
                continue
        phrase_pauses.append((start, end))
    return phrase_pauses


def _select_candidates(candidates: list[dict], limit: int) -> list[dict]:
    candidates.sort(key=lambda row: (-row["score"], row["start"]))
    if len(candidates) <= limit or limit < 2:
        return candidates[:limit]
    cutoff = candidates[limit - 1]["score"]
    stronger = [row for row in candidates if row["score"] > cutoff]
    tied = [row for row in candidates if row["score"] == cutoff]
    slots = limit - len(stronger)
    # Equal structural scores leave room to review a long source across time.
    # Sample the tied pool only when it spans several candidate-length windows.
    if slots < 2 or len(tied) <= slots or tied[-1]["start"] - tied[0]["start"] <= 2 * MAX_PHRASE_SECONDS * slots:
        return candidates[:limit]
    return stronger + [tied[round(index * (len(tied) - 1) / (slots - 1))] for index in range(slots)]


def speech_groups(words: list[dict], duration: float, *, pauses=(), short_pauses=(), limit=8) -> list[dict]:
    """Rank clips by pause boundaries, sentence structure and opening context."""
    has_sentence_marks = _has_sentence_marks(words)
    # Sentence continuation can override a breath only with regular punctuation.
    zones = _speech_zones(_phrase_pauses(words, pauses) if has_sentence_marks else pauses, duration)
    word_indices = {id(word): index for index, word in enumerate(words)}
    candidates = []
    for (speech_start, speech_end), chunk in zip(zones, _zone_words(words, zones)):
        opening = "source_edge" if speech_start == 0 else "audio_pause"
        for lo, hi, ending in _sentence_chunks(chunk, short_pauses):
            if ending == "zone_end":
                ending = "source_edge" if speech_end == duration else "audio_pause"
            clip_opening, opening = opening, ending
            phrase = chunk[lo:hi]
            spoken_in = max(speech_start, phrase[0]["start"])
            spoken_out = min(speech_end, phrase[-1]["end"])
            if lo == 0 and speech_start > 0 and spoken_in - speech_start < 1.0:
                spoken_in = speech_start
            if hi == len(chunk) and speech_end < duration and speech_end - spoken_out < 1.0:
                spoken_out = speech_end
            start = max(0, spoken_in - 0.2) if lo == 0 else max(speech_start, spoken_in - 0.1)
            end = min(duration, spoken_out + 0.24) if hi == len(chunk) else min(speech_end, spoken_out + 0.12)
            # Split a shared gap at its midpoint. If recognizer timings already
            # overlap, preserve each candidate's spoken words without adding pad.
            first, last = word_indices[id(phrase[0])], word_indices[id(phrase[-1])]
            if first:
                opening_word = phrase[0]["start"]
                middle = (words[first - 1]["end"] + opening_word) / 2
                start = max(start, min(opening_word, middle))
            if last + 1 < len(words):
                closing_word = phrase[-1]["end"]
                middle = (closing_word + words[last + 1]["start"]) / 2
                end = min(end, max(closing_word, middle))
            if end - start < 2.5 or len(phrase) < 5:
                continue
            text = " ".join(word["word"] for word in phrase)
            has_sentence_end = bool(SENTENCE_END.search(text))
            opening_words = []
            for word in phrase[:16]:
                opening_words.append(word["word"])
                if SENTENCE_END.search(word["word"]):
                    break
            opening_text = " ".join(opening_words)
            handover_opener = bool(HANDOVER_OPENER.search(opening_text))
            context_opener = handover_opener or bool(CONTEXT_OPENER.search(opening_text))
            handover = handover_opener or bool(PENDING_QUESTION.search(text))
            natural_pause = ending == "audio_pause" and not DANGLING_WORD.fullmatch(phrase[-1]["word"])
            preferred_end = has_sentence_end or (not has_sentence_marks and natural_pause)
            score = 2 * preferred_end - 2 * context_opener - 2 * handover + min(1.0, (end - start) / 12)
            candidates.append({
                "start": round(start, 6), "end": round(end, 6), "text": text,
                "sentence_ending": has_sentence_end, "context_opener": context_opener,
                "handover": handover,
                "opening_boundary": clip_opening,
                "ending_boundary": "punctuation" if has_sentence_end else ending,
                "score": round(score, 3),
            })
    return [dict(candidate, id=index) for index, candidate in enumerate(_select_candidates(candidates, limit), 1)]


def scan_speech(path: Path, words: list[dict], duration: float, *, limit=8, runner=None) -> dict:
    """Find speech regions with local audio energy and return ranked source ranges."""
    source = media._file(path)
    ffmpeg = media._ffmpeg({"silencedetect"})
    pause_seconds = ZONE_PAUSE_SECONDS if _has_sentence_marks(words) else SHORT_PAUSE_SECONDS
    log = media._run(
        [ffmpeg, "-hide_banner", "-nostats", "-loglevel", "info", "-nostdin", "-i", str(source),
         "-map", "0:a:0", "-af", f"silencedetect=noise=-30dB:d={pause_seconds}", "-vn", "-f", "null", "-"],
        runner,
    ).stderr
    detected = _silences(log, duration)
    pauses = detected if pause_seconds == ZONE_PAUSE_SECONDS else [
        (start, end) for start, end in detected if end - start >= ZONE_PAUSE_SECONDS
    ]
    short_pauses = [(start, end) for start, end in detected if end - start < ZONE_PAUSE_SECONDS]
    return {"source": str(source), "duration": duration, "word_count": len(words),
            "pauses": [{"start": start, "end": end} for start, end in pauses],
            "candidates": speech_groups(words, duration, pauses=pauses, short_pauses=short_pauses, limit=limit)}
