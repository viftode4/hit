"""Sound for short video: measure, finish, analyse, separate, speak and generate, all on this machine."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import nullcontext
from pathlib import Path

from . import ext_media as media, ext_mix, media_lock, store

COMMANDS = {
    "sound status": "Report which local sound backends and model files are installed",
    "sound setup": "Install one pinned local sound backend and its model files",
    "sound check": "Measure loudness, true peak, silence and length of a file's audio against the Reel target",
    "sound view": "Draw a spectrogram and waveform with second ticks and marks so an agent can inspect audio",
    "sound finish": "Bring audio to a loudness target under a true-peak ceiling and re-measure the result",
    "sound duck": "Lower a music track while speech plays and write the ducked track",
    "sound beats": "Find tempo, beats, downbeats, bars, onsets and sections, and a frame-rounded cut plan",
    "sound events": "Find transients in a file's audio and motion events in its picture",
    "sound stems": "Separate audio into vocals, drums, bass and other, plus everything except vocals",
    "sound voice": "Speak text with a stock local voice and return word timings for captions",
    "sound music": "Generate an instrumental bed from a prompt, length and seed",
    "sound sfx": "Generate a sound effect from a prompt and seed, and report where its hit lands",
    "sound foley": "Give a silent clip synced sound from timed cues and render it through hit mix",
    "sound find": "Search openly licensed sounds without an account and save one with its licence record",
}

# Instagram publishes no loudness number. -14 LUFS integrated with a -1 dBTP ceiling is what
# practitioners converge on; the ceiling follows the published transcoding guidance. See MEDIA-LEDGER.md.
TARGET_LUFS, TARGET_PEAK = -14.0, -1.0
HEAVY_LOCK_NOTE = "Heavy backends share the machine-wide Hit inference lock and check available memory."

CORE_PYTHON = "3.12"
REQUIREMENTS = Path(__file__).with_name("sound_requirements.txt")
WORKER = Path(__file__).with_name("sound_worker.py")
SA3_REPO = "https://github.com/Stability-AI/stable-audio-3.git"
SA3_COMMIT = "4007b6f2987bcb760626c2b4ae3e3541753984e9"
SA3_FILES = "https://huggingface.co/stabilityai/stable-audio-3-optimized/resolve/30cb2644da54bfa63275d1bc7f1fa67fc718680f/MLX/"
ACE_COMMIT = "973517be024ff8b6bbd50e0adc9e308ab2ed71b3"
ACE_FILES = "https://huggingface.co/Serveurperso/ACE-Step-1.5-GGUF/resolve/666ac70204440867d8c01ba4b119cc79c95b370a/"
KOKORO = {"repo": "mlx-community/Kokoro-82M-bf16", "revision": "a71e4d38b236d968966a2002c4c895dbd12b1c3c",
          "patterns": ["*.json", "*.safetensors", "*.txt", "*.yaml", "*.model"]}
KOKORO_FILES = [("config.json", 2351), ("kokoro-v1_0.safetensors", 327115152)]
# (path under the sound home, bytes, sha256, url)
FILES = {
    "beats": [("models/beat_this/final0.ckpt", 81058141,
               "8c328b45f59d8dd3dff219253ff6a8d6482be57d0133a29140e2febbf8eb8331",
               "https://cloud.cp.jku.at/public.php/dav/files/7ik4RrBKTS273gp/final0.ckpt")],
    "stems": [("models/demucs/htdemucs.safetensors", 168005865,
               "339d267a7a6983a11eedbdc00413c602a65e9b9103f695fb5c2b2a481cd9d297",
               "https://huggingface.co/ssmall256/demucs-mlx/resolve/35ecb1a906ec420b1a28069db575ad070d35860e/htdemucs.safetensors"),
              ("models/demucs/htdemucs_config.json", 4215,
               "23657b19db14771aecf366ceedbf846c1386836c10043c97f4569acf05526b78",
               "https://huggingface.co/ssmall256/demucs-mlx/resolve/35ecb1a906ec420b1a28069db575ad070d35860e/htdemucs_config.json")],
    "generate": [("models/sa3/t5gemma_f16.npz", 567443068,
                  "8deb20489f36d9aec539f26c9c67321f99bc5fe300d470435ed6e76be4f16bbd", SA3_FILES + "t5gemma_f16.npz"),
                 ("models/sa3/same_s_decoder_f32.npz", 218090820,
                  "909928a8e6937c1ebe6ac4b729f0462bd3773704a11ea18278e42671dc69bfe4", SA3_FILES + "same_s_decoder_f32.npz"),
                 ("models/sa3/dit_sm-sfx_f16.npz", 919193814,
                  "7e702d2640699a57fe436ca975fda16832040ba568c1e092c2ae826987558118", SA3_FILES + "dit_sm-sfx_f16.npz"),
                 ("models/sa3/dit_sm-music_f16.npz", 919193814,
                  "8ed3f38e2597f361ee675051f1265d9aa2ae2fffce1c61acd2e9fe31e1db1cbc", SA3_FILES + "dit_sm-music_f16.npz")],
    "ace": [("Qwen3-Embedding-0.6B-Q8_0.gguf", 784144960,
             "972f23255e46adfe744a0eb9a0039f3c63988f65753b0968d776e8b27168c321", ACE_FILES + "Qwen3-Embedding-0.6B-Q8_0.gguf"),
            ("vae-BF16.gguf", 337420928,
             "0599862ac5d15cd308e1d2e368373aea6c02e25ebd1737ad4a4562a0901b0ef8", ACE_FILES + "vae-BF16.gguf"),
            ("acestep-v15-turbo-Q4_K_M.gguf", 1445710272,
             "55b4d8514850f3d0f82536f37e99673aaf48df802b5ae5b153eea32a2e2daa5e", ACE_FILES + "acestep-v15-turbo-Q4_K_M.gguf")],
}
PARTS = {
    "core": "Python 3.12 environment with the pinned analysis, separation and speech packages (about 1.4 GB)",
    "beats": "Beat This! final0 checkpoint (81 MB, MIT)",
    "stems": "HTDemucs MLX weights (168 MB, MIT port; trained on MusDB, see the ledger for the weights note)",
    "voice": "Kokoro-82M voices and model (about 340 MB, Apache-2.0)",
    "generate": "Stable Audio 3 small music and SFX on its MLX runtime (2.6 GB, Stability AI Community License)",
    "ace": "ACE-Step 1.5 turbo Q4 through acestep.cpp (2.6 GB, MIT)",
}
LICENSES = {"cc0": "CC0", "pdm": "Public Domain Mark", "by": "CC BY"}


def register(sub, common, account):
    group = sub.add_parser("sound", help="Local sound: check, finish, beats, stems, voice, music and effects")
    options = group.add_subparsers(dest="action", required=True)

    def add(name):
        return options.add_parser(name, parents=[common], help=COMMANDS[f"sound {name}"])

    add("status")
    command = add("setup")
    command.add_argument("--part", choices=(*PARTS, "all"), required=True)
    command = add("check")
    command.add_argument("file", type=Path)
    command.add_argument("--target", type=float, default=TARGET_LUFS, help="integrated LUFS (default -14)")
    command.add_argument("--true-peak", type=float, default=TARGET_PEAK, help="ceiling in dBTP (default -1)")
    command = add("view")
    command.add_argument("file", type=Path)
    command.add_argument("--out", type=Path, required=True, help="new PNG")
    command.add_argument("--mark", type=float, action="append", default=[], help="draw a red line at this second")
    command.add_argument("--start", type=float)
    command.add_argument("--end", type=float)
    command = add("finish")
    command.add_argument("file", type=Path, help="audio, or a video whose picture is copied unchanged")
    command.add_argument("--out", type=Path, required=True, help="new .wav, .flac, .m4a, .mp4 or .mov")
    command.add_argument("--target", type=float, default=TARGET_LUFS)
    command.add_argument("--true-peak", type=float, default=TARGET_PEAK)
    command.add_argument("--mode", choices=("loudness", "peak"), default="loudness",
                         help="peak only raises or lowers to the ceiling; for one-shot effects")
    command.add_argument("--fade-in", type=float, default=0)
    command.add_argument("--fade-out", type=float, default=0)
    command = add("duck")
    command.add_argument("--music", type=Path, required=True)
    command.add_argument("--voice", type=Path, help="speech audio; its non-silent ranges set the ducking")
    command.add_argument("--words", type=Path, help="word-timed JSON instead of, or to refine, the voice file")
    command.add_argument("--voice-at", type=float, default=0, help="second in the music where the voice starts")
    command.add_argument("--amount", type=float, default=-12, help="gain in dB while speech plays")
    command.add_argument("--fade", type=float, default=0.35, help="seconds to move down and back up")
    command.add_argument("--bridge", type=float, default=0.8, help="stay ducked through pauses up to this long")
    command.add_argument("--out", type=Path, required=True, help="new WAV")
    command = add("beats")
    command.add_argument("file", type=Path)
    command.add_argument("--every", choices=("beat", "2beats", "bar", "2bars", "4bars"), default="bar",
                         help="cut spacing for the plan")
    command.add_argument("--fps", type=float, default=30)
    command.add_argument("--out", type=Path, help="new JSON")
    command = add("events")
    command.add_argument("file", type=Path)
    command.add_argument("--limit", type=int, default=8)
    command = add("stems")
    command.add_argument("file", type=Path)
    command.add_argument("--out", type=Path, required=True, help="new folder")
    command = add("voice")
    command.add_argument("--text")
    command.add_argument("--text-file", type=Path)
    command.add_argument("--voice", default="af_heart", help="stock Kokoro voice; see --list")
    command.add_argument("--speed", type=float, default=1.0)
    command.add_argument("--list", action="store_true", help="list installed stock voices")
    command.add_argument("--verify", action="store_true", help="transcribe the result and report word errors")
    command.add_argument("--out", type=Path, help="new folder")
    for name in ("music", "sfx"):
        command = add(name)
        command.add_argument("--prompt", required=True)
        command.add_argument("--seconds", type=float, default=12 if name == "music" else 3)
        command.add_argument("--seed", type=int, default=146)
        command.add_argument("--steps", type=int, default=8)
        command.add_argument("--negative", help="what to steer away from")
        command.add_argument("--out", type=Path, required=True, help="new folder")
        if name == "music":
            command.add_argument("--backend", choices=("sa3", "ace"), default="sa3")
            command.add_argument("--bpm", type=int)
            command.add_argument("--key", help="for ACE-Step, such as 'C minor'")
        else:
            command.add_argument("--at", type=float, help="second in the video where the hit should land")
    command = add("foley")
    command.add_argument("video", type=Path)
    command.add_argument("--cue", action="append", default=[], metavar="TIME:PROMPT",
                         help="second where the hit lands, or 'auto' for the strongest picture event; repeat")
    command.add_argument("--ambience", help="prompt for a quiet bed under the whole clip")
    command.add_argument("--cue-seconds", type=float, default=3)
    command.add_argument("--cue-gain", type=float, default=-3)
    command.add_argument("--ambience-gain", type=float, default=-22)
    command.add_argument("--seed", type=int, default=146)
    command.add_argument("--out", type=Path, required=True, help="new folder")
    command = add("find")
    command.add_argument("--query", required=True)
    command.add_argument("--license", default="cc0,pdm", help="comma list of cc0, pdm, by (default cc0,pdm)")
    command.add_argument("--max-seconds", type=float, default=30)
    command.add_argument("--limit", type=int, default=10)
    command.add_argument("--download", type=int, metavar="N", help="save result N (1 is the first)")
    command.add_argument("--out", type=Path, help="new folder for the download")


# ---------------------------------------------------------------- shared helpers

def _home() -> Path:
    return Path(os.environ.get("HIT_SOUND_HOME") or Path.home() / ".local/share/hit/sound").expanduser()


def _ace_home() -> Path:
    return Path(os.environ.get("HIT_AUDIO_HOME") or Path.home() / ".local/share/hit/audio").expanduser()


def _python() -> Path:
    return _home() / "envs/core/bin/python"


def _sa3_runtime() -> Path:
    return _home() / "src/stable-audio-3/optimized/mlx"


def _new_file(out: Path, *sources) -> Path:
    out = Path(out).expanduser()
    if out.exists() or out.is_symlink():
        raise store.HitError("output_exists", f"choose a new output file: {out}")
    return media._output(out, *sources)


def _new_dir(out: Path) -> Path:
    out = Path(out).expanduser().resolve()
    if out.exists() or out.is_symlink():
        raise store.HitError("output_exists", f"choose a new output folder: {out}")
    out.mkdir(parents=True)
    return out


def _audio(path: Path) -> dict:
    probe = media._probe(path)
    video, audio = media._streams(probe)
    if not audio:
        raise store.HitError("invalid_media", f"no audio stream in {path}")
    seconds = media._number(audio.get("duration")) or media._number(probe.get("format", {}).get("duration"))
    if not seconds or seconds <= 0:
        raise store.HitError("invalid_media", f"audio in {path} has no known duration")
    return {"seconds": seconds, "sample_rate": int(media._number(audio.get("sample_rate")) or 0),
            "channels": int(media._number(audio.get("channels")) or 0), "codec": audio.get("codec_name"),
            "video": video}


def _db(text):
    return None if text in (None, "-inf", "inf", "nan") else float(text)


def _measure(path: Path, floor_db=-50.0) -> dict:
    """EBU R128 integrated loudness and range, sample and true peak, and silent ranges, in one decode."""
    info = _audio(path)
    tool = media._ffmpeg({"ebur128", "silencedetect"})
    log = media._run([tool, "-hide_banner", "-nostats", "-nostdin", "-i", str(path), "-map", "0:a:0", "-af",
                      f"ebur128=peak=sample+true:framelog=quiet,silencedetect=noise={floor_db}dB:d=0.2",
                      "-f", "null", "-"]).stderr
    summary = log[log.rfind("Summary:"):] if "Summary:" in log else ""

    def find(pattern):
        match = re.search(pattern, summary)
        return _db(match.group(1)) if match else None

    loudness = find(r"I:\s+(-?[\d.]+|-inf) LUFS")
    silence, start = [], None
    for kind, value in re.findall(r"silence_(start|end): (-?[\d.]+)", log):
        if kind == "start":
            start = max(0.0, float(value))
        elif start is not None:
            silence.append({"start": round(start, 3), "end": round(float(value), 3)})
            start = None
    if start is not None:
        silence.append({"start": round(start, 3), "end": round(info["seconds"], 3)})
    return {
        "seconds": round(info["seconds"], 3), "sample_rate": info["sample_rate"], "channels": info["channels"],
        "codec": info["codec"],
        "integrated_lufs": loudness if loudness is not None and loudness > -70 else None,
        "loudness_range_lu": find(r"LRA:\s+([\d.]+) LU"),
        "sample_peak_dbfs": find(r"Sample peak:\s+Peak:\s+(-?[\d.]+|-inf) dBFS"),
        "true_peak_dbtp": find(r"True peak:\s+Peak:\s+(-?[\d.]+|-inf) dBFS"),
        "silence": silence,
    }


def _sounding(measured: dict) -> list[tuple[float, float]]:
    """Ranges that are not silent."""
    edges, cursor = [], 0.0
    for gap in measured["silence"]:
        if gap["start"] - cursor > 0.02:
            edges.append((cursor, gap["start"]))
        cursor = gap["end"]
    if measured["seconds"] - cursor > 0.02:
        edges.append((cursor, measured["seconds"]))
    return edges


def _wav(source: Path, out: Path, rate=44100, channels=2) -> Path:
    media._run([media._tool("ffmpeg"), "-v", "error", "-nostdin", "-y", "-i", str(source), "-map", "0:a:0",
                "-vn", "-ar", str(rate), "-ac", str(channels), "-c:a", "pcm_s16le", str(out)])
    return out


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _environment() -> dict:
    home = _home()
    return dict(os.environ, HF_HOME=str(home / "hf"), HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                HF_HUB_DISABLE_TELEMETRY="1", DEMUCS_MLX_CACHE_DIR=str(home / "models/demucs"),
                NUMBA_CACHE_DIR=str(home / "cache/numba"), TOKENIZERS_PARALLELISM="false",
                PATH=f"{media.FULL}:{os.environ.get('PATH', '')}")


def _need(part: str) -> None:
    state = _part_state(part)
    if not state["ready"]:
        raise store.HitError("needs_setup", f"run: hit sound setup --part {part}"
                             + ("" if part == "core" or _part_state("core")["ready"] else " (after --part core)"))


def _worker(action: str, request: dict, online=False, timeout=1800) -> dict:
    _need("core")
    env = _environment()
    if online:
        env.pop("HF_HUB_OFFLINE"), env.pop("TRANSFORMERS_OFFLINE")
    with tempfile.TemporaryDirectory(prefix="hit-sound-") as directory:
        ask, answer = Path(directory) / "request.json", Path(directory) / "result.json"
        ask.write_text(json.dumps(request), encoding="utf-8")
        lock = media_lock.hold(f"sound {action}") if action in {"beats", "voice"} else nullcontext(media_lock.Lease(None))
        try:
            with lock as lease:
                done = subprocess.run([str(_python()), str(WORKER), action, str(ask), str(answer)],
                                      capture_output=True, text=True, timeout=timeout, **lease.child_kwargs(env))
        except subprocess.TimeoutExpired:
            raise store.HitError("tool_timeout", f"sound {action} passed {timeout} s") from None
        try:
            body = json.loads(answer.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise store.HitError("tool_error", f"sound {action} failed: {(done.stderr or '').strip()[-1500:]}") from None
    if not body.get("ok"):
        raise store.HitError("tool_error", f"sound {action} failed: {body.get('error')}")
    return body["data"]


def _free_memory_percent():
    try:
        text = subprocess.run(["memory_pressure"], capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.search(r"free percentage:\s*(\d+)%", text)
    return int(match.group(1)) if match else None


def _track(source: Path, at=0.0, gain_db=0.0, **extra) -> dict:
    """A track object for `hit mix` and for the `mix.tracks` list of a compose recipe."""
    return {"source": str(source), "at": round(max(0.0, at), 3), "gain_db": gain_db, **extra}


# ---------------------------------------------------------------- check, view, finish, duck

def check(path: Path, target=TARGET_LUFS, ceiling=TARGET_PEAK) -> dict:
    path = media._file(path)
    measured = _measure(path)
    loudness, peak = measured["integrated_lufs"], measured["true_peak_dbtp"]
    notes = []
    if loudness is None:
        notes.append("No integrated loudness: the audio is silent or shorter than the 0.4 s measuring window.")
    elif abs(loudness - target) > 1:
        notes.append(f"{loudness:+.1f} LUFS is {abs(loudness - target):.1f} LU "
                     f"{'above' if loudness > target else 'below'} the {target:g} LUFS target; run hit sound finish.")
    if peak is not None and peak > ceiling + 0.05:
        notes.append(f"True peak {peak:+.1f} dBTP is over the {ceiling:g} dBTP ceiling; a lossy re-encode can clip.")
    silence = measured["silence"]
    leading = silence[0]["end"] if silence and silence[0]["start"] <= 0.01 else 0.0
    trailing = (measured["seconds"] - silence[-1]["start"]
                if silence and silence[-1]["end"] >= measured["seconds"] - 0.05 else 0.0)
    silent = bool(silence) and silence[0]["start"] <= 0.01 and silence[0]["end"] >= measured["seconds"] - 0.05
    if silent:
        notes.append("The whole file is below -50 dBFS.")
    return {"file": str(path), **measured, "leading_silence": round(leading, 3),
            "trailing_silence": round(max(0.0, trailing), 3), "silent": silent,
            "target": {"integrated_lufs": target, "true_peak_dbtp": ceiling, "tolerance_lu": 1.0},
            "within_target": loudness is not None and abs(loudness - target) <= 1 and peak <= ceiling + 0.05,
            "notes": notes}


def view(path: Path, out: Path, marks=(), start=None, end=None) -> dict:
    path = media._file(path)
    info = _audio(path)
    start = 0.0 if start is None else start
    end = info["seconds"] if end is None else min(end, info["seconds"])
    if not 0 <= start < end:
        raise store.HitError("invalid_payload", "start must be before end, inside the audio")
    if Path(out).suffix.lower() != ".png":
        raise store.HitError("invalid_payload", "the picture must be a .png")
    out = _new_file(out, path)
    span, width, top, bottom = end - start, 1600, 520, 220
    step = next(size for size in (0.1, 0.25, 0.5, 1, 2, 5, 10, 30, 60, 300) if span / size <= 20)
    font = next((item for item in ("/System/Library/Fonts/Helvetica.ttc", "/System/Library/Fonts/Supplemental/Arial.ttf",
                                   "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf") if Path(item).is_file()), None)
    draw = []
    tick = (int(start / step) + 1) * step if start % step else start
    while tick < end - 1e-9:
        x = round((tick - start) / span * width)
        draw.append(f"drawbox=x={x}:y=0:w=1:h=ih:color=white@0.28:t=fill")
        if font:
            draw.append(f"drawtext=fontfile={font}:text='{tick:g}s':x={x + 4}:y=4:fontsize=18:"
                        "fontcolor=white:box=1:boxcolor=black@0.55")
        tick += step
    shown = [mark for mark in marks if start <= mark <= end]
    for mark in shown:
        x = min(width - 3, round((mark - start) / span * width))
        draw.append(f"drawbox=x={x}:y=0:w=3:h=ih:color=red@0.9:t=fill")
        if font:
            draw.append(f"drawtext=fontfile={font}:text='{mark:g}s':x={x + 6}:y=30:fontsize=18:"
                        "fontcolor=red:box=1:boxcolor=black@0.6")
    graph = (f"[0:a:0]atrim=start={start:.6f}:end={end:.6f},asetpts=PTS-STARTPTS,"
             "aformat=channel_layouts=mono,asplit[spectrum][wave];"
             f"[spectrum]showspectrumpic=s={width}x{top}:legend=0:scale=log:fscale=log:drange=90:color=magma[upper];"
             f"[wave]showwavespic=s={width}x{bottom}:colors=0x9ad1ff:scale=sqrt,format=rgb24[lower];"
             f"[upper]format=rgb24[upper2];[upper2][lower]vstack{',' if draw else ''}{','.join(draw)}[picture]")
    tool = media._ffmpeg({"showspectrumpic", "showwavespic", "vstack", "drawbox", "atrim", "asplit"})
    with tempfile.TemporaryDirectory(prefix=".hit-sound-", dir=out.parent) as temp:
        staged = Path(temp) / "view.png"
        media._run([tool, "-v", "error", "-nostdin", "-i", str(path), "-filter_complex", graph,
                    "-map", "[picture]", "-frames:v", "1", "-update", "1", str(staged)])
        staged.replace(out)
    return {"file": str(out), "source": str(path), "start": start, "end": round(end, 3), "width": width,
            "height": top + bottom, "seconds_per_pixel": round(span / width, 5), "tick_seconds": step,
            "marks": shown, "layout": "top: log-frequency spectrogram, 90 dB range; bottom: waveform (square-root height); "
                                      "white lines are time ticks, red lines are marks"}


def _codec(out: Path, has_video: bool) -> list[str]:
    suffix = out.suffix.lower()
    if suffix == ".wav":
        return ["-vn", "-c:a", "pcm_s24le"]
    if suffix == ".flac":
        return ["-vn", "-c:a", "flac"]
    if suffix == ".m4a":
        return ["-vn", "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart"]
    if suffix in (".mp4", ".mov") and has_video:
        return ["-map", "0:v:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart"]
    raise store.HitError("invalid_payload", "use .wav, .flac or .m4a for audio, and .mp4 or .mov to keep a picture")


def finish(path: Path, out: Path, target=TARGET_LUFS, ceiling=TARGET_PEAK, mode="loudness",
           fade_in=0.0, fade_out=0.0) -> dict:
    path = media._file(path)
    if not -40 <= target <= -5 or not -12 <= ceiling <= 0 or min(fade_in, fade_out) < 0:
        raise store.HitError("invalid_payload", "target must be -40..-5 LUFS, ceiling -12..0 dBTP, fades not negative")
    before = _measure(path)
    if before["true_peak_dbtp"] is None:
        raise store.HitError("invalid_media", "the audio is digital silence; there is nothing to bring up")
    if fade_in + fade_out > before["seconds"]:
        raise store.HitError("invalid_payload", "fades are longer than the audio")
    notes = []
    if mode == "loudness" and before["integrated_lufs"] is None:
        mode = "peak"
        notes.append("Too short or quiet for an integrated measurement; normalised to the peak ceiling instead.")
    has_video = bool(_audio(path)["video"])
    out = _new_file(out, path)
    codec = _codec(out, has_video)
    tool = media._ffmpeg({"volume", "alimiter", "aresample", "afade"})
    gain = (target - before["integrated_lufs"]) if mode == "loudness" else (ceiling - before["true_peak_dbtp"])
    overshoot = before["true_peak_dbtp"] + gain - ceiling
    limiter, limit, passes = mode == "loudness" and overshoot > -0.05, ceiling - 0.1, 0
    with tempfile.TemporaryDirectory(prefix=".hit-sound-", dir=out.parent) as temp:
        staged = Path(temp) / f"finished{out.suffix}"
        while True:
            passes += 1
            chain = [f"volume={gain:.3f}dB"]
            if limiter:
                # alimiter works on samples; running it at 192 kHz makes its ceiling a true-peak ceiling.
                chain += ["aresample=192000", f"alimiter=limit={10 ** (limit / 20):.5f}:attack=5:release=50:level=disabled"]
            chain.append("aresample=48000")
            if fade_in:
                chain.append(f"afade=t=in:d={fade_in:.4f}")
            if fade_out:
                chain.append(f"afade=t=out:st={before['seconds'] - fade_out:.4f}:d={fade_out:.4f}")
            media._run([tool, "-v", "error", "-nostdin", "-y", "-i", str(path), "-map", "0:a:0",
                        "-af", ",".join(chain), "-ar", "48000", *codec, str(staged)])
            after = _measure(staged)
            over = after["true_peak_dbtp"] - ceiling
            miss = (target - after["integrated_lufs"]) if mode == "loudness" and after["integrated_lufs"] is not None else 0.0
            if passes >= 5:
                break
            if over > 0.05:           # encoder or resampler overshoot: pull the limit, or the gain, down
                if mode == "peak":
                    gain -= over + 0.05
                else:
                    limiter, limit = True, limit - over - 0.05
                continue
            if abs(miss) > 0.3 and limiter:     # limiting took level away; give it back and try again
                gain += miss
                continue
            break
        try:
            out.hardlink_to(staged)
        except FileExistsError:
            raise store.HitError("output_exists", f"choose a new output file: {out}") from None
    if limiter and overshoot > 6:
        notes.append(f"The limiter is holding back {overshoot:.1f} dB of peaks. That much limiting is audible; "
                     "lower the loudest track in the mix or accept a quieter target.")
    if mode == "loudness" and after["integrated_lufs"] is not None and abs(after["integrated_lufs"] - target) > 0.5:
        notes.append("The result is more than 0.5 LU off the target; the audio is too dynamic for this ceiling.")
    return {"file": str(out), "source": str(path), "mode": mode,
            "target": {"integrated_lufs": target if mode == "loudness" else None, "true_peak_dbtp": ceiling},
            "gain_db": round(gain, 2), "limiter": limiter,
            "peaks_over_ceiling_before_limiting_db": round(max(0.0, overshoot), 2) if limiter else 0.0,
            "passes": passes, "before": before, "after": after,
            "within_target": after["true_peak_dbtp"] <= ceiling + 0.05 and (
                mode == "peak" or after["integrated_lufs"] is not None and abs(after["integrated_lufs"] - target) <= 0.5),
            "picture": "copied" if has_video and out.suffix.lower() in (".mp4", ".mov") else None, "notes": notes}


def _mean_level(path: Path, start: float, end: float):
    log = media._run([media._ffmpeg({"volumedetect", "atrim"}), "-hide_banner", "-nostats", "-nostdin",
                      "-i", str(path), "-map", "0:a:0", "-af", f"atrim=start={start:.4f}:end={end:.4f},volumedetect",
                      "-f", "null", "-"]).stderr
    match = re.search(r"mean_volume: (-?[\d.]+) dB", log)
    return float(match.group(1)) if match else None


def duck(music: Path, out: Path, voice=None, words=None, voice_at=0.0, amount=-12.0, fade=0.35, bridge=0.8) -> dict:
    music = media._file(music)
    info = _audio(music)
    if not -40 <= amount < 0 or not 0.02 <= fade <= 3 or not 0 <= bridge <= 5 or voice_at < 0:
        raise store.HitError("invalid_payload", "amount must be -40..0 dB, fade 0.02..3 s, bridge 0..5 s")
    if words is not None:
        rows = media._words(media._json(words))
        ranges, basis = [(row["start"], row["end"]) for row in rows], "word timings"
    elif voice is not None:
        ranges, basis = _sounding(_measure(media._file(voice), floor_db=-40.0)), "voice level above -40 dBFS"
    else:
        raise store.HitError("invalid_payload", "give --voice, --words, or both")
    merged = []
    for start, end in sorted((a + voice_at, b + voice_at) for a, b in ranges):
        if start >= info["seconds"]:
            break
        if merged and start - merged[-1][1] <= bridge:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, min(end, info["seconds"])])
    if not merged:
        raise store.HitError("invalid_payload", "no speech falls inside the music")
    if len(merged) > 60:
        raise store.HitError("invalid_payload", "more than 60 separate speech ranges; raise --bridge")
    out = _new_file(out, music, voice, words)
    if out.suffix.lower() != ".wav":
        raise store.HitError("invalid_payload", "the ducked track must be a .wav")
    # 1 while speech plays, 0 outside, with linear moves that finish before the first word and start after the last.
    shapes = [f"clip((t-{a - fade:.4f})/{fade:.4f},0,1)*clip(({b + fade:.4f}-t)/{fade:.4f},0,1)" for a, b in merged]
    envelope = shapes[0]
    for shape in shapes[1:]:
        envelope = f"max({envelope},{shape})"
    expression = f"pow(10,({amount:.3f}/20)*({envelope}))".replace(",", r"\,")
    with tempfile.TemporaryDirectory(prefix=".hit-sound-", dir=out.parent) as temp:
        staged = Path(temp) / "ducked.wav"
        media._run([media._ffmpeg({"volume", "aresample"}), "-v", "error", "-nostdin", "-i", str(music),
                    "-map", "0:a:0", "-af", f"aresample=48000,volume=eval=frame:volume={expression}",
                    "-c:a", "pcm_s24le", str(staged)])
        longest = max(merged, key=lambda pair: pair[1] - pair[0])
        inside = (longest[0], max(longest[0] + 0.05, longest[1]))
        level_before, level_after = _mean_level(music, *inside), _mean_level(staged, *inside)
        try:
            out.hardlink_to(staged)
        except FileExistsError:
            raise store.HitError("output_exists", f"choose a new output file: {out}") from None
    reduction = None if None in (level_before, level_after) else round(level_after - level_before, 2)
    return {"file": str(out), "music": str(music), "basis": basis, "amount_db": amount, "fade_seconds": fade,
            "ducked": [{"start": round(a, 3), "end": round(b, 3)} for a, b in merged],
            "measured_change_db": reduction, "measured_over": {"start": round(inside[0], 3), "end": round(inside[1], 3)},
            "mix_track": _track(out), "note": "Use the ducked file as the music track in hit mix; the voice goes in "
                                              f"its own track at {voice_at:g} s."}


# ---------------------------------------------------------------- beats and events

def _cut_plan(beats: list, downbeats: list, seconds: float, every: str, fps: float) -> dict:
    grid = {"beat": beats, "2beats": beats[::2], "bar": downbeats, "2bars": downbeats[::2], "4bars": downbeats[::4]}[every]
    if every == "2beats" and downbeats and beats:
        # Count from the first downbeat so the kept beats are the strong ones.
        first = min(range(len(beats)), key=lambda i: abs(beats[i] - downbeats[0]))
        grid = beats[first % 2::2]
    frames = sorted({round(t * fps) for t in grid if 0 < t < seconds - 0.2})
    edges = [0, *frames, round(seconds * fps)]
    shots = [{"at": round(a / fps, 4), "length": round((b - a) / fps, 4), "frames": b - a}
             for a, b in zip(edges, edges[1:]) if b > a]
    return {"every": every, "fps": fps, "points": [round(f / fps, 4) for f in frames], "shots": shots,
            "use": "Give each shot in a compose recipe end = start + length, in order, and put the music in "
                   "mix.tracks at 0. Points are music-time seconds rounded to whole frames."}


def beats(path: Path, out=None, every="bar", fps=30.0) -> dict:
    path = media._file(path)
    _audio(path)
    _need("beats")
    if not 1 <= fps <= 120:
        raise store.HitError("invalid_payload", "fps must be between 1 and 120")
    out = _new_file(out, path) if out is not None else None
    with tempfile.TemporaryDirectory(prefix="hit-sound-") as directory:
        wav = _wav(path, Path(directory) / "audio.wav", 44100, 2)
        found = _worker("beats", {"wav": str(wav), "checkpoint": str(_home() / "models/beat_this/final0.ckpt")})
    notes = []
    if len(found["beats"]) < 4:
        notes.append("Fewer than four beats found: this audio has no steady pulse to cut to.")
    elif found["beat_interval_cv"] is not None and found["beat_interval_cv"] > 0.08:
        notes.append("Beat spacing varies by more than 8%: tempo drifts or the pulse is weak; check the picture.")
    if not found["bar_starts"]:
        notes.append("No bar starts found; bar-based plans will be empty. Use --every beat or 2beats.")
    elif found["bars_regularised"]:
        notes.append(f"The tracker's downbeats were uneven, so bars are counted every {found['meter']} beats from "
                     "its most common phase. Bar 1 may be off by a beat; compare bar_starts with the music's accents.")
    result = {"file": str(path), **found, "cut_plan": _cut_plan(found["beats"], found["bar_starts"], found["seconds"], every, fps),
              "backend": {"beats": "Beat This! final0 (CPU)", "onsets_sections": "librosa"},
              "mix_track": _track(path), "notes": notes}
    if out is not None:
        media._write(out, json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        result["saved"] = str(out)
    return result


def _motion(path: Path) -> list[tuple[float, float]]:
    tool = media._ffmpeg({"tblend", "signalstats", "metadata", "scale"})
    text = media._run([tool, "-v", "error", "-nostdin", "-i", str(path), "-map", "0:v:0", "-an", "-vf",
                       "scale=160:-2,format=gray,tblend=all_mode=difference,signalstats,"
                       "metadata=print:key=lavfi.signalstats.YAVG:file=-", "-f", "null", "-"]).stdout
    times = [float(value) for value in re.findall(r"pts_time:(-?[\d.]+)", text)]
    levels = [float(value) for value in re.findall(r"lavfi\.signalstats\.YAVG=(-?[\d.]+)", text)]
    return list(zip(times, levels))


def _picture_events(curve: list[tuple[float, float]], limit: int) -> list[dict]:
    """Bursts of frame-to-frame change. `settle` is where a burst collapses: a landing, a stop, a cut away."""
    if len(curve) < 5:
        return []
    levels = [level for _, level in curve]
    # A repeated frame reads as zero change; bridge it so it does not split one movement into two.
    smooth = [max(levels[max(0, i - 1):i + 2]) if level < 0.25 * max(levels[max(0, i - 1):i + 2]) else level
              for i, level in enumerate(levels)]
    ordered = sorted(smooth)
    median = ordered[len(ordered) // 2]
    spread = sorted(abs(level - median) for level in smooth)[len(smooth) // 2] or 0.5
    floor = median + 3 * spread
    events = []
    for i in range(1, len(smooth) - 1):
        if smooth[i] < floor or smooth[i] < smooth[i - 1] or smooth[i] < smooth[i + 1]:
            continue
        if events and curve[i][0] - events[-1]["peak"] < 0.3:
            if smooth[i] <= events[-1]["_level"]:
                continue
            events.pop()
        rise = i
        while rise > 0 and smooth[rise - 1] > median + 0.25 * (smooth[i] - median):
            rise -= 1
        fall = i
        while fall < len(smooth) - 1 and smooth[fall] > 0.6 * smooth[i]:
            fall += 1
        settle = (curve[fall - 1][0] + curve[fall][0]) / 2 if fall > i else curve[i][0]
        events.append({"start": round(curve[rise][0], 3), "peak": round(curve[i][0], 3), "settle": round(settle, 3),
                       "strength": round((smooth[i] - median) / spread, 1), "_level": smooth[i]})
    events = sorted(events, key=lambda event: -event["strength"])[:limit]
    return [{key: value for key, value in event.items() if key != "_level"} for event in events]


def events(path: Path, limit=8) -> dict:
    path = media._file(path)
    if not 1 <= limit <= 50:
        raise store.HitError("invalid_payload", "limit must be between 1 and 50")
    probe = media._probe(path)
    video, audio = media._streams(probe)
    if not video and not audio:
        raise store.HitError("invalid_media", f"no audio or picture in {path}")
    result = {"file": str(path), "audio": None, "picture": None, "notes": []}
    if audio:
        with tempfile.TemporaryDirectory(prefix="hit-sound-") as directory:
            found = _worker("onsets", {"wav": str(_wav(path, Path(directory) / "audio.wav", 22050, 1)),
                                       "min_strength": 0.15})
        ranked = sorted(found["onsets"], key=lambda row: -row["strength"])[:limit]
        result["audio"] = {"transients": sorted(ranked, key=lambda row: row["time"]),
                           "strongest": found["strongest"], "loudest_attack": found["attack"]}
    else:
        result["notes"].append("No audio stream: picture events only.")
    if video:
        result["picture"] = {"events": _picture_events(_motion(path), limit),
                             "meaning": "start: movement begins; peak: most change between frames; settle: the "
                                        "movement collapses, which is where a landing or impact sound belongs"}
        result["notes"].append("Picture events are frame-difference bursts. A cut, pan or flash also scores; "
                               "look at the frames before placing a sound.")
    return result


# ---------------------------------------------------------------- stems and voice

def stems(path: Path, out: Path) -> dict:
    path = media._file(path)
    info = _audio(path)
    _need("stems")
    out = _new_dir(out)
    started = time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix="hit-sound-") as directory:
            wav = _wav(path, Path(directory) / "source.wav", 44100, 2)
            with media_lock.hold("sound stems") as lease:
                media._run([str(_python().with_name("demucs-mlx")), str(wav), "-n", "htdemucs", "-o", directory],
                           **lease.child_kwargs(_environment()))
            made = Path(directory) / "htdemucs" / "source"
            if not made.is_dir():
                made = next((item.parent for item in Path(directory).rglob("vocals.wav")), made)
            names = ("vocals", "drums", "bass", "other")
            if any(not (made / f"{name}.wav").is_file() for name in names):
                raise store.HitError("missing_output", "the separator did not write all four stems")
            for name in names:
                shutil.move(str(made / f"{name}.wav"), out / f"{name}.wav")
            media._run([media._ffmpeg({"amix"}), "-v", "error", "-nostdin", "-i", str(out / "drums.wav"),
                        "-i", str(out / "bass.wav"), "-i", str(out / "other.wav"), "-filter_complex",
                        "amix=inputs=3:normalize=0", "-c:a", "pcm_s16le", str(out / "no_vocals.wav")])
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise
    levels = {}
    for name in ("vocals", "drums", "bass", "other", "no_vocals"):
        measured = _measure(out / f"{name}.wav")
        levels[name] = {"file": str(out / f"{name}.wav"), "integrated_lufs": measured["integrated_lufs"],
                        "true_peak_dbtp": measured["true_peak_dbtp"],
                        "mix_track": _track(out / f"{name}.wav")}
    return {"folder": str(out), "source": str(path), "seconds": round(info["seconds"], 3),
            "model": "HTDemucs (demucs-mlx)", "stems": levels, "wall_seconds": round(time.monotonic() - started, 2),
            "notes": ["Speech lands in vocals. Ambience and room tone land in other together with melodic "
                      "instruments; this model cannot split ambience from music.",
                      "A stem with no integrated loudness is empty."]}


def _kokoro_snapshot() -> Path:
    return _home() / "hf/hub" / ("models--" + KOKORO["repo"].replace("/", "--")) / "snapshots" / KOKORO["revision"]


def _voices() -> list[str]:
    return sorted(item.stem for item in (_kokoro_snapshot() / "voices").glob("[ab][fm]_*.safetensors")
                  if item.is_file() and item.stat().st_size > 0)


def _normal(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower().replace("’", "'"))


def _roundtrip(wav: Path, words: list[dict]) -> dict:
    """Transcribe the synthetic speech and compare both the words and where they start."""
    import difflib

    heard, engine, problem = None, None, None
    for engine, options in (("apple-speech", {"lang": "en-US", "backend": "apple"}), ("parakeet-mlx", {"lang": "en"})):
        try:
            heard = media.transcribe_file(wav, **options)["words"]
            break
        except store.HitError as error:
            problem = error.message[:300]
    if heard is None:
        return {"error": f"no local transcriber ran: {problem}"}
    said = [(token, word["start"]) for word in words for token in _normal(word["word"])]
    got = [(token, word["start"]) for word in heard for token in _normal(word["word"])]
    matcher = difflib.SequenceMatcher(a=[token for token, _ in said], b=[token for token, _ in got], autojunk=False)
    errors, differences, shifts = 0, [], []
    for kind, a0, a1, b0, b1 in matcher.get_opcodes():
        if kind == "equal":
            shifts += [abs(said[a0 + i][1] - got[b0 + i][1]) for i in range(a1 - a0)]
        else:
            errors += max(a1 - a0, b1 - b0)
            differences.append({"said": " ".join(token for token, _ in said[a0:a1]),
                                "heard": " ".join(token for token, _ in got[b0:b1])})
    shifts.sort()
    return {"engine": engine, "said_words": len(said), "heard_words": len(got), "word_errors": errors,
            "word_error_rate": round(errors / max(1, len(said)), 4), "differences": differences[:12],
            "start_time_median_difference_ms": round(shifts[len(shifts) // 2] * 1000) if shifts else None,
            "start_time_max_difference_ms": round(shifts[-1] * 1000) if shifts else None,
            "note": "A digit heard for a number word counts as a difference; read the list before judging."}


def voice(text, text_file, name, speed, out, verify=False, listing=False) -> dict:
    _need("voice")
    available = _voices()
    if listing:
        return {"voices": available, "naming": "a = American, b = British; f = female, m = male",
                "model": "Kokoro-82M (Apache-2.0); stock voices only, no cloning"}
    if (text is None) == (text_file is None):
        raise store.HitError("invalid_payload", "give exactly one of --text and --text-file")
    if text_file is not None:
        text = media._file(text_file).read_text(encoding="utf-8")
    text = text.strip()
    if not text or len(text) > 5000:
        raise store.HitError("invalid_payload", "the text must have 1 to 5000 characters")
    if name not in available:
        raise store.HitError("invalid_payload", f"unknown voice {name!r}; run hit sound voice --list")
    if not 0.5 <= speed <= 2:
        raise store.HitError("invalid_payload", "speed must be between 0.5 and 2")
    if out is None:
        raise store.HitError("invalid_payload", "--out is required")
    out = _new_dir(out)
    try:
        made = _worker("voice", {"model": str(_kokoro_snapshot().resolve()), "text": text, "voice": name, "speed": speed,
                                 "out": str(out / "voice.wav")})
        words = media._words({"words": made["words"]})
        media._write(out / "words.json", json.dumps({"words": words}, ensure_ascii=False, indent=2) + "\n")
        measured = _measure(out / "voice.wav")
        recipe = {"generated": True, "kind": "synthetic speech", "model": KOKORO["repo"],
                  "model_revision": KOKORO["revision"], "voice": name, "speed": speed, "text": text}
        media._write(out / "recipe.json", json.dumps(recipe, ensure_ascii=False, indent=2) + "\n")
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise
    result = {"file": str(out / "voice.wav"), "words_file": str(out / "words.json"), "recipe": str(out / "recipe.json"),
              "voice": name, "seconds": made["seconds"], "sample_rate": made["sample_rate"], "word_count": len(words),
              "words": words, "untimed_tokens": made["untimed_tokens"],
              "integrated_lufs": measured["integrated_lufs"], "true_peak_dbtp": measured["true_peak_dbtp"],
              "synthesis_seconds": made["synthesis_seconds"], "load_seconds": made["load_seconds"],
              "mix_track": _track(out / "voice.wav"),
              "notes": ["Synthetic voice: label the Reel as AI-generated where the platform asks for it.",
                        "words.json has the shape hit captions reads."]}
    spoken, timed = _normal(text), _normal(" ".join(word["word"] for word in words))
    if spoken != timed:
        result["notes"].append("Timed words differ from the input text (numbers and symbols are read out); "
                               "check captions against the script.")
    if verify:
        result["roundtrip"] = _roundtrip(out / "voice.wav", words)
    return result


# ---------------------------------------------------------------- generation

def _sa3(kind: str, prompt: str, seconds: float, seed: int, steps: int, negative, wav: Path) -> dict:
    _need("generate")
    runtime = _sa3_runtime()
    prefix = {"music": "TrackType: Music, VocalType: Instrumental, ", "sfx": "TrackType: SFX, "}[kind]
    full = prompt if prompt.lstrip().lower().startswith("tracktype") else prefix + prompt
    command = [str(_python()), str(runtime / "scripts/sa3_mlx.py"), "--prompt", full, "--dit", f"sm-{kind}",
               "--decoder", "same-s", "--seconds", f"{seconds:g}", "--seed", str(seed), "--steps", str(steps),
               "--out", str(wav)]
    if negative:
        command += ["--negative-prompt", negative]
    started = time.monotonic()
    with media_lock.hold(f"sound Stable Audio 3 {kind}") as lease:
        media._run(command, cwd=str(runtime), stdin=subprocess.DEVNULL, **lease.child_kwargs(_environment()))
    if not wav.is_file():
        raise store.HitError("missing_output", "Stable Audio 3 finished without writing audio")
    weights = FILES["generate"][2 if kind == "sfx" else 3]
    return {"model": f"Stable Audio 3 small {kind} (MLX)", "runtime_commit": SA3_COMMIT, "prompt_sent": full,
            "weights_sha256": weights[2], "license": "Stability AI Community License",
            "wall_seconds": round(time.monotonic() - started, 2)}


def _ace(prompt: str, seconds: float, seed: int, steps: int, bpm, key, wav: Path) -> dict:
    _need("ace")
    root = _ace_home()
    request = {"caption": prompt, "lyrics": "[Instrumental]", "duration": max(10, round(seconds)), "seed": seed,
               "timesignature": "4", "vocal_language": "unknown", "inference_steps": steps, "guidance_scale": 1.0,
               "shift": 3.0, "output_format": "wav16", "synth_model": "acestep-v15-turbo-Q4_K_M.gguf"}
    if bpm:
        request["bpm"] = bpm
    if key:
        request["keyscale"] = key
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="hit-sound-") as directory:
        ask = Path(directory) / "request.json"
        ask.write_text(json.dumps(request), encoding="utf-8")
        with media_lock.hold("sound ACE-Step music") as lease:
            memory = {"free_percent": _free_memory_percent(), "waited_seconds": round(time.monotonic() - started, 1)}
            media._run([str(root / "acestep.cpp/build/ace-synth"), "--models", str(root / "models"), "--request", str(ask)],
                       stdin=subprocess.DEVNULL, **lease.child_kwargs())
        made = Path(directory) / "request0.wav"
        if not made.is_file():
            raise store.HitError("missing_output", "ACE-Step finished without writing audio")
        end = min(seconds, request["duration"])
        media._run([media._tool("ffmpeg"), "-v", "error", "-nostdin", "-i", str(made), "-af",
                    f"atrim=end={end:.4f},afade=t=out:st={max(0.0, end - 0.25):.4f}:d=0.25", "-c:a", "pcm_s16le", str(wav)])
    return {"model": "ACE-Step 1.5 turbo Q4_K_M (acestep.cpp, Metal)", "runtime_commit": ACE_COMMIT,
            "request": request, "weights_sha256": FILES["ace"][2][2], "license": "MIT",
            "generated_seconds": request["duration"], "wall_seconds": round(time.monotonic() - started, 2),
            "memory": memory}


def _generated(kind: str, out: Path, name: str, prompt: str, seconds: float, seed: int, steps: int, run) -> dict:
    limits = {"music": (5, 120), "sfx": (0.5, 30)}[kind]
    if not prompt.strip() or len(prompt) > 1000:
        raise store.HitError("invalid_payload", "the prompt must have 1 to 1000 characters")
    if not limits[0] <= seconds <= limits[1] or not 1 <= steps <= 100 or not 0 <= seed < 2 ** 31:
        raise store.HitError("invalid_payload", f"{kind} length must be {limits[0]}..{limits[1]} s, steps 1..100, "
                                                "seed 0..2147483647")
    out = _new_dir(out)
    try:
        backend = run(out / name)
        measured = _measure(out / name)
        recipe = {"generated": True, "kind": kind, "prompt": prompt, "seconds": seconds, "seed": seed, "steps": steps,
                  **backend, "file": name, "file_sha256": _sha256(out / name)}
        media._write(out / "recipe.json", json.dumps(recipe, ensure_ascii=False, indent=2) + "\n")
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise
    notes = []
    if measured["sample_peak_dbfs"] is not None and measured["sample_peak_dbfs"] >= -0.05:
        notes.append("Samples reach full scale: the generator clipped. Try another seed or run hit sound finish.")
    if measured["integrated_lufs"] is None and kind == "music":
        notes.append("The result is silent or too short to measure.")
    if kind == "music":
        gaps = [gap for gap in measured["silence"] if gap["end"] < measured["seconds"] - 0.05 and gap["end"] - gap["start"] >= 0.4]
        tail = [gap for gap in measured["silence"] if gap["end"] >= measured["seconds"] - 0.05 and gap["end"] - gap["start"] >= 1]
        if gaps:
            notes.append("The bed drops to silence inside the piece at "
                         + ", ".join(f"{gap['start']:g}-{gap['end']:g} s" for gap in gaps) + "; try another seed.")
        if tail:
            notes.append(f"The music ends at {tail[0]['start']:g} s and the rest is silence; trim there or ask for less.")
    return {"file": str(out / name), "recipe": str(out / "recipe.json"), "prompt": prompt, "seed": seed,
            "backend": backend, "seconds": measured["seconds"], "sample_rate": measured["sample_rate"],
            "integrated_lufs": measured["integrated_lufs"], "true_peak_dbtp": measured["true_peak_dbtp"],
            "silence": measured["silence"], "notes": notes}


def music(prompt, seconds, seed, steps, out, backend="sa3", bpm=None, key=None, negative=None) -> dict:
    if bpm is not None and not 40 <= bpm <= 220:
        raise store.HitError("invalid_payload", "bpm must be between 40 and 220")
    if backend == "ace":
        result = _generated("music", out, "bed.wav", prompt, seconds, seed, steps,
                            lambda wav: _ace(prompt, seconds, seed, steps, bpm, key, wav))
    else:
        text = prompt + (f", {bpm} BPM" if bpm and "bpm" not in prompt.lower() else "")
        result = _generated("music", out, "bed.wav", prompt, seconds, seed, steps,
                            lambda wav: _sa3("music", text, seconds, seed, steps, negative, wav))
    result["mix_track"] = _track(Path(result["file"]), gain_db=-16, fade_in=0.15,
                                 fade_out=round(min(1.0, result["seconds"] / 4), 2))
    result["notes"].append("mix_track sets the bed 16 dB down as a starting level under speech or foley; "
                           "run hit sound beats on the file to cut to it.")
    return result


def _hit_point(wav: Path) -> dict:
    with tempfile.TemporaryDirectory(prefix="hit-sound-") as directory:
        return _worker("onsets", {"wav": str(_wav(wav, Path(directory) / "audio.wav", 22050, 1))})


def _place(source: Path, hit: float, at: float, seconds: float, gain_db: float) -> dict:
    """Start the effect so the hit inside it lands on `at`; trim its head when the hit comes too late."""
    lead = at - hit
    start = round(max(0.0, min(-lead, seconds - 0.05)), 3)
    return _track(source, at=lead, gain_db=gain_db, start=start)


def sfx(prompt, seconds, seed, steps, out, at=None, negative=None) -> dict:
    if at is not None and at < 0:
        raise store.HitError("invalid_payload", "--at must not be negative")
    result = _generated("sfx", out, "sfx.wav", prompt, seconds, seed, steps,
                        lambda wav: _sa3("sfx", prompt, seconds, seed, steps, negative, wav))
    found = _hit_point(Path(result["file"]))
    result["hit"] = {"time": found["attack"], "strongest_onset": found["strongest"], "peak_time": found["peak_time"],
                     "meaning": "time: where the loudest event's attack starts; align this with the picture event"}
    hit = found["attack"] or 0.0
    result["mix_track"] = _place(Path(result["file"]), hit, at if at is not None else hit, result["seconds"], -3)
    if at is None:
        result["notes"].append("To land the hit on video second T, set the track's at to T minus hit.time.")
    return result


def _cue(text: str):
    when, _, prompt = text.partition(":")
    when = when.strip().lower()
    number = None if when == "auto" else media._number(when)
    if not prompt.strip() or (when != "auto" and (number is None or number < 0)):
        raise store.HitError("invalid_payload", f"a cue is TIME:PROMPT or auto:PROMPT, got {text!r}")
    return number, prompt.strip()


def foley(video: Path, cues: list[str], out: Path, ambience=None, cue_seconds=3.0, cue_gain=-3.0,
          ambience_gain=-22.0, seed=146) -> dict:
    video = media._file(video)
    probe = media._probe(video)
    picture, _ = media._streams(probe)
    length = media._number(picture.get("duration")) or media._number(probe.get("format", {}).get("duration"))
    if picture.get("codec_name") not in ("h264", "hevc") or not length:
        raise store.HitError("invalid_media", "foley needs an H.264 or HEVC video with a known duration")
    parsed = [_cue(text) for text in cues]
    if not parsed and not ambience:
        raise store.HitError("invalid_payload", "give at least one --cue or an --ambience prompt")
    if len(parsed) > 8:
        raise store.HitError("invalid_payload", "at most 8 cues")
    _need("generate")
    found = None
    if any(when is None for when, _ in parsed):
        found = _picture_events(_motion(video), 5)
        if not found:
            raise store.HitError("no_event", "no picture event stands out; give the cue a time instead of auto")
    resolved = [((found[0]["settle"] if when is None else when), prompt, when is None) for when, prompt in parsed]
    if any(when >= length for when, _, _ in resolved):
        raise store.HitError("invalid_payload", f"a cue lies outside the {length:.2f} s video")
    out = _new_dir(out)
    try:
        tracks, report = [], []
        if ambience:
            bed = sfx(ambience, min(30.0, max(1.0, round(length + 0.5, 1))), seed + 100, 8, out / "ambience")
            tracks.append(_track(Path(bed["file"]), gain_db=ambience_gain, end=round(min(bed["seconds"], length), 3),
                                 fade_in=0.2, fade_out=round(min(0.5, length / 4), 2)))
        for index, (when, prompt, auto) in enumerate(resolved):
            made = sfx(prompt, cue_seconds, seed + index, 8, out / f"cue-{index + 1}")
            track = _place(Path(made["file"]), made["hit"]["time"] or 0.0, when, made["seconds"], cue_gain)
            tracks.append(track)
            report.append({"cue": index + 1, "prompt": prompt, "target": when, "auto": auto, "file": made["file"],
                           "hit_in_effect": made["hit"]["time"], "seed": made["seed"],
                           "wall_seconds": made["backend"]["wall_seconds"]})
        recipe = {"video": str(video), "tracks": tracks}
        media._write(out / "mix.json", json.dumps(recipe, ensure_ascii=False, indent=2) + "\n")
        mixed = ext_mix.mix(out / "mix.json", out / "foley.mp4")
        # Listen back by measurement: where does the mixed track actually attack around each cue?
        with tempfile.TemporaryDirectory(prefix="hit-sound-") as directory:
            heard = _worker("onsets", {"wav": str(_wav(out / "foley.mp4", Path(directory) / "mix.wav", 22050, 1)),
                                       "min_strength": 0.1})["onsets"]
        for row in report:
            near = [item for item in heard if abs(item["time"] - row["target"]) <= 0.5]
            best = max(near, key=lambda item: item["strength"], default=None)
            row["measured_onset"] = best["time"] if best else None
            row["offset_ms"] = round((best["time"] - row["target"]) * 1000) if best else None
        measured = _measure(out / "foley.mp4")
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise
    frame = None
    try:
        from fractions import Fraction
        frame = round(1000 / float(Fraction(picture.get("avg_frame_rate"))), 1)
    except (ValueError, ZeroDivisionError, TypeError):
        pass
    return {"file": str(out / "foley.mp4"), "mix": str(out / "mix.json"), "video": str(video), "cues": report,
            "ambience": bool(ambience), "picture_events": found, "frame_ms": frame,
            "integrated_lufs": measured["integrated_lufs"], "true_peak_dbtp": measured["true_peak_dbtp"],
            "check": {key: mixed[key] for key in ("ok", "checks", "seconds") if key in mixed},
            "notes": ["offset_ms is the strongest measured onset in the mix within half a second of the target, "
                      "minus the target. Within one frame is in sync.",
                      "Edit mix.json and rerun hit mix to change levels or timing; the effects are kept beside it.",
                      "Generated sound: listen before publishing; a prompt can produce the wrong object."]}


# ---------------------------------------------------------------- openly licensed sounds

def _get(url: str, limit: int) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "hit-sound/0.1 (local media tool)"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read(limit + 1)
    except urllib.error.HTTPError as error:
        raise store.HitError("api_error", f"{urllib.parse.urlsplit(url).netloc} answered {error.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise store.HitError("network_error", f"could not reach {urllib.parse.urlsplit(url).netloc}: {error}") from None
    if len(body) > limit:
        raise store.HitError("invalid_payload", "the download is larger than the 40 MB limit")
    return body


def find(query, licenses, max_seconds, limit, download=None, out=None) -> dict:
    wanted = [item.strip().lower() for item in licenses.split(",") if item.strip()]
    if not query.strip() or not wanted or any(item not in LICENSES for item in wanted):
        raise store.HitError("invalid_payload", "give a query, and licences from: cc0, pdm, by. Non-commercial, "
                                                "no-derivatives and share-alike sounds are not offered for video.")
    if not 1 <= limit <= 20 or max_seconds <= 0:
        raise store.HitError("invalid_payload", "limit must be 1..20 and max-seconds positive")
    if (download is None) != (out is None):
        raise store.HitError("invalid_payload", "--download and --out go together")
    if download is not None:
        out = Path(out).expanduser().resolve()
        if out.exists() or out.is_symlink():
            raise store.HitError("output_exists", f"choose a new output folder: {out}")
    address = "https://api.openverse.org/v1/audio/?" + urllib.parse.urlencode(
        {"q": query, "license": ",".join(wanted), "page_size": 20})
    try:
        body = json.loads(_get(address, 4_000_000))
        rows = body["results"]
    except (ValueError, KeyError, TypeError):
        raise store.HitError("api_error", "Openverse returned an unexpected answer") from None
    results = []
    for row in rows:
        seconds = (row.get("duration") or 0) / 1000
        if not row.get("url") or row.get("license") not in wanted or not 0 < seconds <= max_seconds:
            continue
        results.append({"n": len(results) + 1, "title": row.get("title"), "creator": row.get("creator"),
                        "seconds": round(seconds, 2), "license": LICENSES[row["license"]],
                        "license_url": row.get("license_url"), "attribution_required": row["license"] == "by",
                        "attribution": row.get("attribution"), "source": row.get("source"),
                        "page": row.get("foreign_landing_url"), "url": row["url"], "filetype": row.get("filetype"),
                        "bit_rate": row.get("bit_rate")})
        if len(results) == limit:
            break
    result = {"query": query, "licenses": [LICENSES[item] for item in wanted], "catalogue": "Openverse (anonymous: "
              "100 requests a minute, 1000 a day)", "total_matches": body.get("result_count"), "results": results,
              "notes": ["Freesound items arrive as the public MP3 preview (about 128 kbps); the original needs a "
                        "Freesound login, which Hit does not use.",
                        "CC BY needs the attribution line in the caption. CC0 and public-domain sounds need nothing."]}
    if download is None:
        return result
    chosen = next((row for row in results if row["n"] == download), None)
    if chosen is None:
        raise store.HitError("invalid_payload", f"there is no result {download}; {len(results)} were returned")
    if urllib.parse.urlsplit(chosen["url"]).scheme != "https":
        raise store.HitError("invalid_payload", "the file address is not https")
    data = _get(chosen["url"], 40_000_000)
    suffix = re.sub(r"[^a-z0-9]", "", (chosen.get("filetype") or "mp3").lower())[:5] or "mp3"
    out.mkdir(parents=True)
    try:
        saved = out / f"sound.{suffix}"
        saved.write_bytes(data)
        measured = _measure(saved)
        record = {**{key: chosen[key] for key in ("title", "creator", "license", "license_url", "attribution_required",
                                                  "attribution", "source", "page", "url")},
                  "query": query, "file": saved.name, "sha256": _sha256(saved),
                  "retrieved": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        media._write(out / "LICENSE.json", json.dumps(record, ensure_ascii=False, indent=2) + "\n")
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise
    result["downloaded"] = {"file": str(saved), "license_record": str(out / "LICENSE.json"), **record,
                            "seconds": measured["seconds"], "integrated_lufs": measured["integrated_lufs"],
                            "true_peak_dbtp": measured["true_peak_dbtp"], "mix_track": _track(saved)}
    return result


# ---------------------------------------------------------------- status and setup

def _files_state(root: Path, files) -> list[dict]:
    rows = []
    for path, size, *_ in files:
        target = root / path
        try:
            present = target.is_file() and target.stat().st_size == size
        except OSError:
            present = False
        rows.append({"path": str(target), "bytes": size, "present": present})
    return rows


def _checkout_commit(path: Path) -> str | None:
    if not (path / ".git").exists():
        return None
    try:
        result = subprocess.run(["git", "-C", str(path), "rev-parse", "--verify", "HEAD"],
                                capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def _same_file(first: Path, second: Path) -> bool:
    try:
        return first.samefile(second)
    except OSError:
        return False


def _part_state(part: str) -> dict:
    home = _home()
    if part == "core":
        ready = os.access(_python(), os.X_OK) and (home / "envs/core/.hit-requirements").is_file() and \
            (home / "envs/core/.hit-requirements").read_text() == _sha256(REQUIREMENTS)
        return {"ready": ready, "path": str(home / "envs/core")}
    if part == "voice":
        voices = _voices()
        files = _files_state(_kokoro_snapshot(), KOKORO_FILES)
        return {"ready": bool(voices) and all(row["present"] for row in files) and os.access(_python(), os.X_OK),
                "voices": len(voices), "files": files}
    if part == "ace":
        root = _ace_home()
        files = _files_state(root / "models", FILES["ace"])
        source = root / "acestep.cpp"
        binary = source / "build/ace-synth"
        commit = _checkout_commit(source)
        executable = binary.is_file() and os.access(binary, os.X_OK)
        return {"ready": all(row["present"] for row in files) and executable and commit == ACE_COMMIT,
                "binary": str(binary), "binary_present": executable, "runtime": str(source),
                "runtime_present": commit == ACE_COMMIT, "runtime_commit": commit, "expected_commit": ACE_COMMIT,
                "files": files}
    files = _files_state(home, FILES[part])
    state = {"ready": all(row["present"] for row in files) and os.access(_python(), os.X_OK), "files": files}
    if part == "stems":
        binary = _python().with_name("demucs-mlx")
        executable = binary.is_file() and os.access(binary, os.X_OK)
        state.update(binary=str(binary), binary_present=executable, ready=state["ready"] and executable)
    if part == "generate":
        runtime = _sa3_runtime()
        commit = _checkout_commit(runtime.parents[1])
        present = (runtime / "scripts/sa3_mlx.py").is_file() and commit == SA3_COMMIT
        linked = all(_same_file(runtime / "models/mlx" / Path(path).name, home / path)
                     for path, *_ in FILES["generate"])
        state.update(runtime=str(runtime), runtime_present=present, runtime_commit=commit,
                     expected_commit=SA3_COMMIT, ready=state["ready"] and linked and present)
    return state


def status(*, probe_memory: bool = True) -> dict:
    supported = platform.system() == "Darwin" and platform.machine() == "arm64"
    parts = {name: {"what": text, **_part_state(name), "setup_command": f"hit sound setup --part {name}"}
             for name, text in PARTS.items()}
    needs = {"check": [], "view": [], "finish": [], "duck": [], "find": [], "beats": ["core", "beats"],
             "events": ["core"], "stems": ["core", "stems"], "voice": ["core", "voice"],
             "music": ["core", "generate"], "music --backend ace": ["ace"], "sfx": ["core", "generate"],
             "foley": ["core", "generate"]}
    commands = {name: {"needs": parts_needed, "ready": all(parts[item]["ready"] for item in parts_needed)}
                for name, parts_needed in needs.items()}
    try:
        tool = media._tool("ffmpeg")
    except store.HitError:
        tool = None
    return {"home": str(_home()), "apple_silicon": supported, "ffmpeg": tool, "uv": shutil.which("uv"),
            "parts": parts, "commands": commands, "memory_free_percent": _free_memory_percent() if probe_memory else None,
            "target": {"integrated_lufs": TARGET_LUFS, "true_peak_dbtp": TARGET_PEAK}}


def _download(url: str, target: Path, size: int, digest: str) -> None:
    if target.is_file() and target.stat().st_size == size and _sha256(target) == digest:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    if part.is_file() and part.stat().st_size > size:
        part.unlink()
    media._run(["curl", "--fail", "--location", "--silent", "--show-error", "--retry", "8", "--retry-delay", "3",
                "--retry-all-errors", "--continue-at", "-", "--output", str(part), url])
    if part.stat().st_size != size or _sha256(part) != digest:
        part.unlink(missing_ok=True)
        raise store.HitError("checksum_mismatch", f"{target.name} did not match its pinned size and SHA-256")
    part.replace(target)


def _setup_part(part: str) -> dict:
    home = _home()
    uv = shutil.which("uv")
    if part == "core":
        if not uv:
            raise store.HitError("missing_tool", "uv is needed; install it from https://docs.astral.sh/uv/")
        environment = home / "envs/core"
        if not os.access(_python(), os.X_OK):
            environment.parent.mkdir(parents=True, exist_ok=True)
            media._run([uv, "venv", "--python", CORE_PYTHON, str(environment)])
        media._run([uv, "pip", "install", "--python", str(_python()), "-r", str(REQUIREMENTS)])
        (environment / ".hit-requirements").write_text(_sha256(REQUIREMENTS))
    elif part == "voice":
        _worker("fetch", KOKORO, online=True, timeout=3600)
    elif part == "ace":
        root = _ace_home()
        source = root / "acestep.cpp"
        binary = source / "build/ace-synth"
        commit = _checkout_commit(source)
        if not (binary.is_file() and os.access(binary, os.X_OK)) or commit != ACE_COMMIT:
            if not shutil.which("cmake"):
                raise store.HitError("missing_tool", "cmake is needed to build acestep.cpp")
            if commit != ACE_COMMIT:
                source.mkdir(parents=True, exist_ok=True)
                if not (source / ".git").exists():
                    media._run(["git", "init", "-q", str(source)])
                media._run(["git", "-C", str(source), "fetch", "-q", "--depth", "1",
                            "https://github.com/ServeurpersoCom/acestep.cpp.git", ACE_COMMIT])
                media._run(["git", "-C", str(source), "checkout", "-q", "--detach", "FETCH_HEAD"])
            media._run(["git", "-C", str(source), "submodule", "update", "--init", "--recursive", "--depth", "1"])
            media._run(["cmake", "-S", str(source), "-B", str(source / "build"), "-DGGML_BLAS=ON",
                        "-DCMAKE_BUILD_TYPE=Release"])
            media._run(["cmake", "--build", str(source / "build"), "--config", "Release", "-j", str(os.cpu_count() or 4)])
        for path, size, digest, url in FILES["ace"]:
            _download(url, root / "models" / path, size, digest)
    else:
        for path, size, digest, url in FILES[part]:
            _download(url, home / path, size, digest)
        if part == "generate":
            source = home / "src/stable-audio-3"
            if _checkout_commit(source) != SA3_COMMIT or not (_sa3_runtime() / "scripts/sa3_mlx.py").is_file():
                source.mkdir(parents=True, exist_ok=True)
                if not (source / ".git").exists():
                    media._run(["git", "init", "-q", str(source)])
                media._run(["git", "-C", str(source), "fetch", "-q", "--depth", "1", SA3_REPO, SA3_COMMIT])
                media._run(["git", "-C", str(source), "checkout", "-q", "--detach", "FETCH_HEAD"])
            links = _sa3_runtime() / "models/mlx"
            links.mkdir(parents=True, exist_ok=True)
            for path, *_ in FILES["generate"]:
                link = links / Path(path).name
                target = home / path
                if not _same_file(link, target):
                    if link.exists() and not link.is_symlink():
                        raise store.HitError("output_exists", f"Move {link} before installing model links.")
                    link.unlink(missing_ok=True)
                    link.symlink_to(target.resolve())
    return {"part": part, **_part_state(part)}


def setup(part: str) -> dict:
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise store.HitError("unsupported_platform", "the sound backends are pinned for Apple Silicon macOS")
    order = list(PARTS) if part == "all" else [part]
    if part not in ("core", "ace", "all") and not _part_state("core")["ready"]:
        order.insert(0, "core")
    started = time.monotonic()
    done = [_setup_part(name) for name in order]
    return {"home": str(_home()), "installed": done, "ready": all(item["ready"] for item in done),
            "wall_seconds": round(time.monotonic() - started, 1)}


# ---------------------------------------------------------------- output

def human(data: dict) -> str:
    if "parts" in data and "commands" in data:
        lines = [f"SOUND  {data['home']}"]
        lines += [f"  {'ready' if part['ready'] else 'SETUP':<6} {name:<9} {part['what']}"
                  for name, part in data["parts"].items()]
        lines += ["", "  commands: " + ", ".join(f"{name}{'' if row['ready'] else ' (needs setup)'}"
                                                 for name, row in data["commands"].items())]
        return "\n".join(lines)
    if "within_target" in data and "target" in data and "before" not in data:
        return "\n".join([f"{'PASS' if data['within_target'] else 'CHECK'}  {data['file']}",
                          f"  {data['integrated_lufs']} LUFS  true peak {data['true_peak_dbtp']} dBTP  "
                          f"range {data['loudness_range_lu']} LU  {data['seconds']} s",
                          *(f"  ! {note}" for note in data["notes"])])
    if "before" in data and "after" in data:
        return "\n".join([f"{'PASS' if data['within_target'] else 'CHECK'}  {data['file']}",
                          f"  {data['before']['integrated_lufs']} -> {data['after']['integrated_lufs']} LUFS   "
                          f"true peak {data['before']['true_peak_dbtp']} -> {data['after']['true_peak_dbtp']} dBTP   "
                          f"gain {data['gain_db']:+} dB   limiter {'on' if data['limiter'] else 'off'}",
                          *(f"  ! {note}" for note in data["notes"])])
    if "cut_plan" in data:
        return "\n".join([f"BEATS  {data['file']}",
                          f"  {data['tempo_bpm']} BPM  {len(data['beats'])} beats  {len(data['bar_starts'])} bars of "
                          f"{data['meter']}  {data['seconds']} s",
                          "  cut points: " + " ".join(f"{point:g}" for point in data["cut_plan"]["points"]),
                          *(f"  ! {note}" for note in data["notes"])])
    return json.dumps(data, indent=2, ensure_ascii=False)


def run(args):
    if args.command != "sound":
        return None
    name = f"sound {args.action}"
    try:
        if args.action == "status":
            data = status()
        elif args.action == "setup":
            data = setup(args.part)
        elif args.action == "check":
            data = check(args.file, args.target, args.true_peak)
        elif args.action == "view":
            data = view(args.file, args.out, args.mark, args.start, args.end)
        elif args.action == "finish":
            data = finish(args.file, args.out, args.target, args.true_peak, args.mode, args.fade_in, args.fade_out)
        elif args.action == "duck":
            data = duck(args.music, args.out, args.voice, args.words, args.voice_at, args.amount, args.fade, args.bridge)
        elif args.action == "beats":
            data = beats(args.file, args.out, args.every, args.fps)
        elif args.action == "events":
            data = events(args.file, args.limit)
        elif args.action == "stems":
            data = stems(args.file, args.out)
        elif args.action == "voice":
            data = voice(args.text, args.text_file, args.voice, args.speed, args.out, args.verify, args.list)
        elif args.action == "music":
            data = music(args.prompt, args.seconds, args.seed, args.steps, args.out, args.backend, args.bpm,
                         args.key, args.negative)
        elif args.action == "sfx":
            data = sfx(args.prompt, args.seconds, args.seed, args.steps, args.out, args.at, args.negative)
        elif args.action == "foley":
            data = foley(args.video, args.cue, args.out, args.ambience, args.cue_seconds, args.cue_gain,
                         args.ambience_gain, args.seed)
        else:
            data = find(args.query, args.license, args.max_seconds, args.limit, args.download, args.out)
    except OSError as exc:
        raise store.HitError("io_error", str(exc)) from None
    return name, data, human
