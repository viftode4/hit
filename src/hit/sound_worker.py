"""Model-backed sound jobs. Runs inside the sound environment that `hit sound setup` installs.

Usage: python sound_worker.py ACTION REQUEST.json RESULT.json
Reads one JSON request and writes one JSON result. Hit itself never imports this module's
dependencies; it starts this file with the environment's own interpreter.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path


def _mono(path, rate=22050):
    import librosa

    samples, rate = librosa.load(path, sr=rate, mono=True)
    return samples, rate


def _strengths(samples, rate, hop=256):
    import librosa
    import numpy as np

    envelope = librosa.onset.onset_strength(y=samples, sr=rate, hop_length=hop)
    frames = librosa.onset.onset_detect(onset_envelope=envelope, sr=rate, hop_length=hop, backtrack=False)
    top = float(envelope.max()) if len(envelope) and envelope.max() > 0 else 1.0
    times = librosa.frames_to_time(frames, sr=rate, hop_length=hop)
    return [{"time": round(float(t), 3), "strength": round(float(envelope[f]) / top, 3)}
            for t, f in zip(times, frames)], np


def onsets(request):
    """Transients with a relative strength, plus the attack that leads into the loudest moment."""
    import librosa

    samples, rate = _mono(request["wav"])
    if not len(samples):
        return {"onsets": [], "strongest": None, "attack": None, "peak_time": None}
    found, np = _strengths(samples, rate)
    floor = float(request.get("min_strength", 0.1))
    found = [row for row in found if row["strength"] >= floor]
    strongest = max(found, key=lambda row: row["strength"], default=None)
    hop = 64
    rms = librosa.feature.rms(y=samples, frame_length=256, hop_length=hop)[0]
    peak = int(np.argmax(rms))
    # Attack: walk back from the loudest short window to where its level first reached a tenth of it.
    start = peak
    while start > 0 and rms[start - 1] > rms[peak] * 0.1 and peak - start < rate // hop // 2:
        start -= 1
    return {"onsets": found, "strongest": strongest,
            "attack": round(float(start * hop / rate), 3),
            "peak_time": round(float(np.argmax(np.abs(samples)) / rate), 3)}


def beats(request):
    import librosa
    import numpy as np
    import torch
    from beat_this.inference import File2Beats

    started = time.time()
    torch.set_num_threads(max(1, min(8, torch.get_num_threads())))
    tracker = File2Beats(checkpoint_path=request["checkpoint"], device="cpu", dbn=False)
    beat_times, downbeat_times = tracker(request["wav"])
    beat_times = [round(float(t), 3) for t in beat_times]
    downbeat_times = [round(float(t), 3) for t in downbeat_times]
    samples, rate = _mono(request["wav"])
    seconds = len(samples) / rate
    gaps = np.diff(beat_times) if len(beat_times) > 1 else np.array([])
    tempo = round(60 / float(np.median(gaps)), 2) if len(gaps) else None
    check, _ = librosa.beat.beat_track(y=samples, sr=rate, units="time")
    per_bar = None
    if len(downbeat_times) > 1:
        counts = [sum(1 for t in beat_times if a - 0.03 <= t < b - 0.03)
                  for a, b in zip(downbeat_times, downbeat_times[1:])]
        per_bar = int(np.bincount(counts).argmax()) if counts else None
    # Downbeat tracking is the weak part on short or swung music: it can double up or switch
    # phase midway. A cut grid needs even bars, so keep the tracker's most common phase and
    # count bars from the beats.
    meter = 3 if per_bar in (3, 6) else 4
    bar_starts, regularised = list(downbeat_times), False
    if len(beat_times) >= meter and downbeat_times:
        nearest = [min(range(len(beat_times)), key=lambda i: abs(beat_times[i] - t)) for t in downbeat_times]
        phase = int(np.bincount([i % meter for i in nearest], minlength=meter).argmax())
        even = beat_times[phase::meter]
        regularised = len(even) != len(downbeat_times) or any(abs(a - b) > 0.05 for a, b in zip(even, downbeat_times))
        bar_starts = even
    found, _ = _strengths(samples, rate)
    bars = []
    for start, end in zip(bar_starts, bar_starts[1:] + [seconds]):
        piece = samples[int(start * rate):int(end * rate)]
        level = 20 * np.log10(max(1e-9, float(np.sqrt(np.mean(piece ** 2))))) if len(piece) else -180.0
        bars.append({"start": start, "end": round(float(end), 3), "level_db": round(level, 1)})
    lifts = [{"time": b["start"], "rise_db": round(b["level_db"] - a["level_db"], 1)}
             for a, b in zip(bars, bars[1:]) if b["level_db"] - a["level_db"] >= 3]
    sections = []
    if seconds >= 20 and len(bar_starts) >= 8:
        # Bar-level timbre and harmony, clustered in time order; boundaries land on bar starts.
        frames = librosa.time_to_frames(bar_starts, sr=rate)
        features = np.vstack([librosa.feature.mfcc(y=samples, sr=rate, n_mfcc=13),
                              librosa.feature.chroma_cqt(y=samples, sr=rate)])
        synced = librosa.util.sync(features, frames, aggregate=np.median)[:, 1:]
        count = int(min(max(2, round(seconds / 12)), 8, synced.shape[1]))
        edges = librosa.segment.agglomerative(synced, count)
        starts = [bar_starts[int(i)] for i in edges if int(i) < len(bar_starts)]
        sections = [{"start": a, "end": round(float(b), 3)} for a, b in zip(starts, starts[1:] + [seconds])]
    return {
        "seconds": round(seconds, 3), "tempo_bpm": tempo,
        "tempo_bpm_librosa": round(float(np.atleast_1d(check)[0]), 2),
        "beat_interval_cv": round(float(np.std(gaps) / np.mean(gaps)), 4) if len(gaps) else None,
        "beats_per_bar_detected": per_bar, "meter": meter, "beats": beat_times,
        "downbeats_detected": downbeat_times, "bar_starts": bar_starts, "bars_regularised": regularised,
        "bars": bars,
        "energy_lifts": lifts, "sections": sections,
        "onsets": [row for row in found if row["strength"] >= 0.15],
        "analysis_seconds": round(time.time() - started, 2),
    }


def _merge_words(tokens):
    """Kokoro times punctuation as its own token; captions want it attached to the word before."""
    words = []
    for text, start, end in tokens:
        if not text.strip():
            continue
        bare = not any(ch.isalnum() for ch in text)
        if bare and words:
            words[-1]["word"] += text.strip()
            if end is not None:
                words[-1]["end"] = max(words[-1]["end"], end)
        elif start is not None and end is not None:
            words.append({"word": text.strip(), "start": start, "end": end})
    return words


def voice(request):
    import numpy as np
    import soundfile as sf
    from mlx_audio.tts.utils import load_model

    started = time.time()
    model = load_model(Path(request["model"]), model_type="kokoro")
    loaded = time.time()
    language = "b" if request["voice"][:1] == "b" else "a"
    pipeline = model._get_pipeline(language)
    chunks, tokens, offset, rate = [], [], 0.0, 24000
    for result in pipeline(request["text"], voice=request["voice"], speed=float(request["speed"]),
                           split_pattern=r"\n+"):
        audio = np.array(result.audio, dtype=np.float32).reshape(-1)
        for token in (result.tokens or []):
            begin, finish = token.start_ts, token.end_ts
            tokens.append((token.text,
                           None if begin is None else round(offset + float(begin), 3),
                           None if finish is None else round(offset + float(finish), 3)))
        chunks.append(audio)
        offset += len(audio) / rate
    if not chunks:
        raise RuntimeError("the voice model returned no audio")
    audio = np.concatenate(chunks)
    if not np.isfinite(audio).all():
        raise RuntimeError("the voice model returned invalid samples")
    sf.write(request["out"], audio, rate, subtype="PCM_16")
    return {"seconds": round(len(audio) / rate, 3), "sample_rate": rate, "words": _merge_words(tokens),
            "untimed_tokens": sum(1 for text, a, b in tokens if text.strip() and (a is None or b is None)
                                  and any(ch.isalnum() for ch in text)),
            "load_seconds": round(loaded - started, 2), "synthesis_seconds": round(time.time() - loaded, 2)}


def fetch(request):
    from huggingface_hub import snapshot_download

    path = snapshot_download(request["repo"], revision=request["revision"], allow_patterns=request["patterns"])
    return {"path": path}


ACTIONS = {"onsets": onsets, "beats": beats, "voice": voice, "fetch": fetch}


def main(argv):
    action, request, result = argv[1], Path(argv[2]), Path(argv[3])
    try:
        body = {"ok": True, "data": ACTIONS[action](json.loads(request.read_text(encoding="utf-8")))}
    except Exception as error:  # the caller turns this into a structured Hit error
        body = {"ok": False, "error": f"{type(error).__name__}: {error}"[:2000]}
    result.write_text(json.dumps(body), encoding="utf-8")
    return 0 if body["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
