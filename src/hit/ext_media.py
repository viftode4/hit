"""Local production: Reel checks, rendering, captions, transcription and cards."""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import struct
import subprocess
import tempfile
import unicodedata
from contextvars import ContextVar
from fractions import Fraction
from pathlib import Path

from . import store

MLX_WHISPER_MODEL = "mlx-community/whisper-large-v3-turbo"

COMMANDS = {
    "check": "Check a video against Instagram's Reel requirements",
    "render": "Make a 1080x1920 Reel, with optional burned captions and an on-screen text label",
    "captions": "Make word-timed ASS captions inside the Reel safe zone",
    "transcribe": "Transcribe local media to word-timed JSON",
    "card": "Render a text and terminal beat sheet as a Reel",
}
FULL = Path("/opt/homebrew/opt/ffmpeg-full/bin")
W, H, FPS = 1080, 1920, 30
LOCAL_PROTOCOLS = ContextVar("hit_local_media_protocols", default=False)


def register(sub, common, account) -> None:
    p = sub.add_parser("check", parents=[common], help=COMMANDS["check"])
    p.add_argument("file", type=Path)
    p = sub.add_parser("render", parents=[common], help=COMMANDS["render"])
    p.add_argument("input", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--captions", type=Path)
    p.add_argument("--start", type=float)
    p.add_argument("--end", type=float)
    p.add_argument("--fit", choices=("fill", "pad"), default="fill")
    p.add_argument("--mute", action="store_true")
    p.add_argument("--text", action="append", default=[], metavar="LINE",
                   help="on-screen label shown for the whole Reel; repeat for a second block")
    p = sub.add_parser("captions", parents=[common], help=COMMANDS["captions"])
    p.add_argument("words", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--max-words", type=int, default=3)
    p.add_argument("--style", choices=("pop", "plain"), default="pop")
    p = sub.add_parser("transcribe", parents=[common], help=COMMANDS["transcribe"])
    p.add_argument("media", type=Path)
    p.add_argument("--lang", help="en, ro or auto for MLX, or a locale such as en-US for Apple")
    p.add_argument("--backend", choices=("auto", "mlx", "apple"), default="auto",
                   help="auto uses an installed Apple speech asset when available, then local MLX")
    p.add_argument("--install-asset", action="store_true", help="allow first-use Apple speech model download")
    p.add_argument("--out", type=Path, help="write word timings to a new JSON file")
    p = sub.add_parser("card", parents=[common], help=COMMANDS["card"])
    p.add_argument("sheet", type=Path)
    p.add_argument("--out", type=Path, required=True)


def _tool(name: str) -> str:
    preferred = FULL / name
    found = str(preferred) if name in ("ffmpeg", "ffprobe") and os.access(preferred, os.X_OK) else shutil.which(name)
    if not found:
        raise store.HitError("missing_tool", f"{name} is needed; install it before running this command")
    return found


def _run(command: list[str], runner=None, *, error_stdout=False, **kwargs):
    if LOCAL_PROTOCOLS.get() or os.environ.get("HIT_LOCAL_MEDIA") == "1":
        local = ["-protocol_whitelist", "file,pipe"]
        name = Path(command[0]).name
        if name == "ffprobe" and "-show_streams" in command:
            command = [command[0], *local, *command[1:]]
        elif name == "ffmpeg":
            command = [part for arg in command for part in ((*local, arg) if arg == "-i" else (arg,))]
    try:
        result = (runner or subprocess.run)(command, capture_output=True, text=True, check=True, **kwargs)
    except FileNotFoundError:
        raise store.HitError("missing_tool", f"{Path(command[0]).name} is not available") from None
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or (exc.stdout if error_stdout else None) or "").strip()[-2000:]
        raise store.HitError("tool_error", f"{Path(command[0]).name} failed: {detail or exc.returncode}") from None
    if result.returncode:
        raise store.HitError("tool_error", f"{Path(command[0]).name} exited with status {result.returncode}")
    return result


def _ffmpeg(filters: set[str]) -> str:
    tool = _tool("ffmpeg")
    listed = _run([tool, "-hide_banner", "-filters"]).stdout
    available = {line.split()[1] for line in listed.splitlines() if len(line.split()) >= 3}
    missing = filters - available
    if missing:
        raise store.HitError("missing_tool", f"{tool} lacks required filters: {', '.join(sorted(missing))}")
    return tool


def _file(path: Path) -> Path:
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise store.HitError("file_not_found", f"no file at {path}")
    return path


def _json(path: Path) -> dict:
    try:
        body = json.loads(_file(path).read_text(encoding="utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise store.HitError("invalid_json", f"{path}: {exc}") from None
    if not isinstance(body, dict):
        raise store.HitError("invalid_payload", f"{path} must contain a JSON object")
    return body


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _probe(path: Path) -> dict:
    raw = _run([_tool("ffprobe"), "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)])
    try:
        body = json.loads(raw.stdout)
        if not isinstance(body, dict) or not isinstance(body.get("streams", []), list):
            raise ValueError("expected stream metadata")
        return body
    except ValueError as exc:
        raise store.HitError("invalid_media", f"ffprobe returned invalid metadata: {exc}") from None


def _streams(probe: dict):
    streams = probe.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
    return video, audio


def _is_still(probe: dict) -> bool:
    container = probe.get("format", {})
    names = container.get("format_name", "").split(",")
    brand = container.get("tags", {}).get("major_brand")
    return (any(name == "image2" or name.endswith("_pipe") for name in names)
            or brand in {"avif", "heic", "heix", "mif1"})


def _faststart(path: Path) -> bool:
    """Walk top-level atoms by size, without reading a potentially huge mdat."""
    total = path.stat().st_size
    moov = mdat = None
    with path.open("rb") as handle:
        offset = 0
        while offset + 8 <= total:
            handle.seek(offset)
            size, kind = struct.unpack(">I4s", handle.read(8))
            header = 8
            if size == 1:
                extended = handle.read(8)
                if len(extended) != 8:
                    return False
                size = struct.unpack(">Q", extended)[0]
                header = 16
            elif size == 0:
                size = total - offset
            if size < header or offset + size > total:
                return False
            if kind == b"moov" and moov is None:
                moov = offset
            if kind == b"mdat" and mdat is None:
                mdat = offset
            offset += size
    return moov is not None and mdat is not None and moov < mdat


def check_file(path: Path, *, probe: dict | None = None) -> dict:
    """Compare measured metadata and atom order with the Reel publishing spec."""
    try:
        path = _file(path)
        probe = _probe(path) if probe is None else probe
        video, audio = _streams(probe)
        try:
            fps = _number(Fraction(video.get("avg_frame_rate", "")))
        except (ValueError, ZeroDivisionError, TypeError):
            fps = None
        seconds = _number(probe.get("format", {}).get("duration"))
        megabytes = path.stat().st_size / 1e6
        width, height = _number(video.get("width")), _number(video.get("height"))
        sample_rate = _number(audio.get("sample_rate"))
        checks = {
            "mp4_or_mov": "mov" in probe.get("format", {}).get("format_name", "").split(","),
            "video_codec": video.get("codec_name") in ("h264", "hevc"),
            "frame_rate": fps is not None and 23 <= fps <= 60,
            "width": width is not None and 0 < width <= 1920,
            "audio_codec": audio.get("codec_name") == "aac",
            "audio_sample_rate": sample_rate is not None and 0 < sample_rate <= 48000,
            "duration": seconds is not None and 3 <= seconds <= 900,
            "file_size": megabytes <= 300,
            "faststart": _faststart(path),
        }
        warnings = []
        if width and height and not math.isclose(width / height, 9 / 16, abs_tol=0.005):
            warnings.append("9:16 is recommended; this video's aspect ratio differs")
        if seconds is not None and seconds > 180:
            warnings.append("Reels longer than 3 minutes are not recommended to non-followers")
        video_seconds = _number(video.get("duration"))
        audio_seconds = _number(audio.get("duration"))
        if (video_seconds is not None and audio_seconds is not None
                and min(video_seconds, audio_seconds) > 0
                and abs(video_seconds - audio_seconds) >= 0.5):
            warnings.append(f"Video ({video_seconds:.2f}s) and audio ({audio_seconds:.2f}s) "
                            "have different durations. Check the ending in playback.")
        return {"file": str(path), "ok": all(checks.values()), "checks": checks,
                "warnings": warnings, "seconds": seconds, "megabytes": megabytes,
                "width": int(width) if width is not None else None,
                "height": int(height) if height is not None else None, "fps": fps,
                "boostable": seconds is not None and seconds <= 60,
                "video_codec": video.get("codec_name"), "audio_codec": audio.get("codec_name"),
                "sample_rate": sample_rate}
    except OSError as exc:
        raise store.HitError("io_error", str(exc)) from None


def _output(out: Path, *sources: Path, overwrite=True) -> Path:
    out = Path(out).expanduser()
    out = out.resolve() if overwrite else out.parent.resolve() / out.name
    if any(out == Path(source).expanduser().resolve() for source in sources if source is not None):
        raise store.HitError("invalid_payload", "output must differ from the input files")
    if overwrite:
        out.parent.mkdir(parents=True, exist_ok=True)
    elif out.exists() or out.is_symlink():
        raise store.HitError("output_exists", f"choose a new output file: {out}")
    return out


def _write(out: Path, text: str, *, overwrite=True) -> None:
    if not overwrite:
        out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=out.parent, delete=False) as handle:
        tmp = Path(handle.name)
        try:
            handle.write(text)
            handle.close()
            if overwrite:
                tmp.replace(out)
            else:
                try:
                    out.hardlink_to(tmp)
                except FileExistsError:
                    raise store.HitError("output_exists", f"choose a new output file: {out}") from None
        finally:
            tmp.unlink(missing_ok=True)


def _encoding() -> list[str]:
    return ["-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p", "-r", str(FPS),
            "-crf", "18", "-preset", "medium", "-c:a", "aac", "-ar", "48000", "-ac", "2",
            "-b:a", "128k", "-movflags", "+faststart", "-f", "mp4"]


def _lossless_encoding() -> list[str]:
    return ["-c:v", "libx264", "-profile:v", "high444", "-qp", "0", "-preset", "ultrafast",
            "-pix_fmt", "yuv420p", "-r", str(FPS), "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2",
            "-f", "mov"]


def _encode_lossless(command: list[str], out: Path, **kwargs) -> dict:
    """Encode an edit-stage MOV whose YUV samples and PCM survive the codec."""
    _run(command + _lossless_encoding() + [str(out)], **kwargs)
    return {"file": str(out)}


def _encode(command: list[str], out: Path) -> dict:
    with tempfile.TemporaryDirectory(prefix="hit-render-", dir=out.parent) as directory:
        staged = Path(directory) / "video.mp4"
        _run(command + _encoding() + [str(staged)])
        result = check_file(staged)
        staged.replace(out)
    result["file"] = str(out)
    return result


def build_label(blocks: list[str]) -> str:
    """A label that stays on screen for the whole Reel, as the persona accounts use.

    It sits in the upper third, centred. Instagram's own buttons and caption
    cover the bottom and the lower right, so a top label may use the width
    between the side margins.
    """
    blocks = [" ".join(str(block).split()) for block in blocks or []]
    if not blocks or not all(blocks):
        raise store.HitError("invalid_payload", "each --text needs words")
    if len(blocks) > 3 or any(len(block) > 80 for block in blocks):
        raise store.HitError("invalid_payload", "a label is at most 3 blocks of 80 characters")
    head = _ass_head("Style: Label,Arial,76,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,5,1,8,90,90,420,1")
    body = "{\\q0}" + "\\N{\\fs26}\\h\\N{\\fs76}".join(clean(block) for block in blocks)
    return head + event(0, 35999, "Label", body) + "\n"


def _crop_position(points, axis):
    expression = f"{points[-1][axis]:.8g}"
    for first, last in reversed(list(zip(points, points[1:]))):
        progress = f"clip((t-{first['at']:.8g})/({last['at'] - first['at']:.8g}),0,1)"
        ease = f"({progress}*{progress}*(3-2*{progress}))"
        expression = (f"if(lt(t,{last['at']:.8g}),"
                      f"{first[axis]:.8g}+({last[axis] - first[axis]:.8g})*{ease},{expression})")
    dimensions = {"x": "in_w-out_w", "y": "in_h-out_h"}
    return f"'({dimensions[axis]})*({expression})'"


def render_file(path: Path, out: Path, captions: Path | None = None, start=None, end=None,
                fit="fill", mute=False, text=None, reframe=None, fade_out=0, *, lossless=False) -> dict:
    path = _file(path)
    label = build_label(text) if text else None
    captions = _file(captions) if captions is not None else None
    if fit not in ("fill", "pad", "source"):
        raise store.HitError("invalid_payload", "fit must be fill, pad or source")
    start = 0.0 if start is None else start
    if _number(start) is None or start < 0 or (end is not None and (_number(end) is None or end <= start)):
        raise store.HitError("invalid_payload", "start must be nonnegative and end must be greater than start")
    probe = _probe(path)
    video, audio = _streams(probe)
    if not video:
        raise store.HitError("invalid_media", "input has no video stream")
    seconds = _number(probe.get("format", {}).get("duration"))
    if seconds is not None and (start >= seconds or end is not None and end > seconds + 0.001):
        raise store.HitError("invalid_payload", "trim range exceeds the input duration")
    silent = mute or not audio
    needed = {"fps", "apad"}
    needed |= {"pad"} if fit == "source" else {"scale", "crop", "setsar"}
    if silent:
        needed.add("anullsrc")
    if fade_out:
        needed.add("afade")
    if fit == "pad":
        needed |= {"split", "gblur", "overlay"}
    if captions or label:
        needed.add("ass")
    else:
        needed.add("null")
    if lossless:
        needed |= {"tpad", "trim"}
    tool = _ffmpeg(needed)
    out = _output(out, path, captions)
    command = [tool, "-y", "-v", "error", "-ss", str(start), "-i", str(path)]
    if silent:
        command += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
    stop = end if end is not None else seconds
    audio_filter = "apad"
    if fade_out:
        if stop is None or not 0 < fade_out <= stop - start:
            raise store.HitError("invalid_payload", "audio fade must fit inside the trim range")
        audio_filter += f",afade=t=out:st={stop-start-fade_out:.8g}:d={fade_out:.8g}"
    # -shortest can retain buffered padded audio beyond the last video frame.
    length = stop - start if stop is not None else None
    frames = max(1, round(length * FPS)) if lossless and length is not None else None
    if length is not None:
        command += ["-t", str(frames / FPS if frames is not None else length)]
    # Stage ASS under a simple name so filtergraph quoting never depends on a user's filename.
    with tempfile.TemporaryDirectory(prefix="hit-ass-") as directory:
        if fit == "fill":
            position = f":{_crop_position(reframe, 'x')}:{_crop_position(reframe, 'y')}" if reframe else ""
            graph = (f"[0:v:0]scale={W}:{H}:force_original_aspect_ratio=increase,"
                     f"crop={W}:{H}{position},setsar=1,fps={FPS}[base]")
        elif fit == "pad":
            graph = (f"[0:v:0]split[bg][fg];[bg]scale={W}:{H}:force_original_aspect_ratio=increase,"
                     f"crop={W}:{H},setsar=1,gblur=sigma=30[blur];"
                     f"[fg]scale={W}:{H}:force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1[front];"
                     f"[blur][front]overlay=(W-w)/2:(H-h)/2,fps={FPS}[base]")
        else:
            graph = f"[0:v:0]pad=ceil(iw/2)*2:ceil(ih/2)*2,fps={FPS}[base]"
        layers = []
        if captions:
            layers.append(Path(directory) / "captions.ass")
            shutil.copyfile(captions, layers[-1])
        if label:
            layers.append(Path(directory) / "label.ass")
            layers[-1].write_text(label, encoding="utf-8")
        if not layers:
            graph += ";[base]null[v]"
        for index, ass_path in enumerate(layers):
            source = "base" if index == 0 else f"l{index}"
            target = "v" if index == len(layers) - 1 else f"l{index + 1}"
            graph += f";[{source}]ass=filename='{ass_path}'[{target}]"
        picture = "v"
        if frames is not None:
            graph += f";[v]tpad=stop_mode=clone:stop=2,trim=end_frame={frames}[fixed]"
            picture = "fixed"
        command += ["-filter_complex", graph, "-map", f"[{picture}]", "-map", "1:a:0" if silent else "0:a:0",
                    "-af", audio_filter, "-shortest"]
        encoder = _encode_lossless if lossless else _encode
        return encoder(command, out)


def _words(body: dict) -> list[dict]:
    rows = body.get("words")
    if not isinstance(rows, list):
        raise store.HitError("invalid_payload", "words must be a list of {word, start, end}")
    words = []
    previous = -1
    for row in rows:
        if not isinstance(row, dict):
            raise store.HitError("invalid_payload", "every word must be an object")
        word = row.get("word")
        start, end = _number(row.get("start")), _number(row.get("end"))
        if not isinstance(word, str) or not word.strip() or start is None or end is None or start < 0 or end < start:
            raise store.HitError("invalid_payload", "every word needs text and finite times with 0 <= start <= end")
        if start < previous:
            raise store.HitError("invalid_payload", "words must be ordered by start time")
        words.append({"word": word.strip(), "start": start, "end": end})
        previous = start
    return words


def stamp(seconds: float) -> str:
    cs = max(0, round(seconds * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def clean(text: str) -> str:
    return text.replace("\\", "＼").replace("{", "（").replace("}", "）").replace("\r", "").replace("\n", "\\N")


def event(start, end, style, body, layer=1):
    return f"Dialogue: {layer},{stamp(start)},{stamp(end)},{style},,0,0,0,,{body}"


def _ass_head(styles: str) -> str:
    return f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{styles}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def build_captions(body: dict, max_words=3, style="pop") -> tuple[str, int]:
    if isinstance(max_words, bool) or not isinstance(max_words, int) or max_words < 1:
        raise store.HitError("invalid_payload", "max-words must be a positive integer")
    if style not in ("pop", "plain"):
        raise store.HitError("invalid_payload", "style must be pop or plain")
    words = _words(body)
    groups = []
    group = []
    for word in words:
        if group and (len(group) >= max_words or word["start"] - group[-1]["end"] > 0.35
                      or re.search(r'[.!?…]["\'”’)]*$', group[-1]["word"])):
            groups.append(group)
            group = []
        group.append(word)
    if group:
        groups.append(group)
    head = _ass_head("Style: Caption,Arial,86,&H00FFFFFF,&H00FFFFFF,&H00101418,&H80000000,-1,0,0,0,100,100,0,0,1,4,1,5,35,245,0,1")
    events = []
    for group in groups:
        texts = [clean(" ".join(w["word"].split())) for w in group]
        # Approximate glyph widths keep common phrases legible; clipping enforces the safe zone.
        units = sum(1 if unicodedata.east_asian_width(c) in ("W", "F") or c in "MWmw@%"
                    else 0.3 if c in " ilI.,!'|" else 0.75 if c.isupper() else 0.58
                    for c in " ".join(texts) if not unicodedata.combining(c))
        size = min(86, max(1, int(740 / max(units, 1))))
        scale = min(100, 74000 / max(units * size, 1))
        place = f"{{\\an5\\pos(435,1280)\\clip(35,230,835,1440)\\q2\\fs{size}\\fscx{scale:.2f}}}"
        boundaries = sorted({w[k] for w in group for k in ("start", "end")})
        for start, end in zip(boundaries, boundaries[1:]):
            active = next((i for i in reversed(range(len(group))) if group[i]["start"] <= start < group[i]["end"]), None)
            parts = []
            for i, text in enumerate(texts):
                colour = "&H0080DE4A&" if i == active else "&H00FFFFFF&"
                extra = "\\bord6" if style == "pop" and i == active else "\\bord4"
                parts.append(f"{{\\c{colour}{extra}}}{text}")
            events.append(event(start, end, "Caption", place + " ".join(parts)))
    return head + "\n".join(events) + "\n", len(groups)


def captions_file(path: Path, out: Path, max_words=3, style="pop") -> dict:
    text, groups = build_captions(_json(path), max_words, style)
    out = _output(out, path)
    _write(out, text)
    return {"file": str(out), "groups": groups, "style": style, "max_words": max_words}


def _transcript(body: dict, engine: str) -> list[dict]:
    if engine == "mlx_whisper":
        rows = [{"word": w.get("word"), "start": w.get("start"), "end": w.get("end")}
                for segment in body.get("segments", []) for w in segment.get("words", [])]
    else:
        rows = []
        for sentence in body.get("sentences", []):
            current = None
            for token in sentence.get("tokens", []):
                text = token.get("text", "")
                # Parakeet emits subword tokens; whitespace starts a new word.
                for part in re.findall(r"\s+|\S+", text):
                    if part.isspace():
                        if current:
                            rows.append(current)
                            current = None
                    elif current is None:
                        current = {"word": part, "start": token.get("start"), "end": token.get("end")}
                    else:
                        current["word"] += part
                        current["end"] = token.get("end")
            if current:
                rows.append(current)
    if not rows and (body.get("text") or "").strip():
        raise store.HitError("invalid_transcript", "transcriber returned text without word timestamps")
    return _words({"words": rows})


def _speech_route(backend: str, lang: str | None) -> tuple[str, str]:
    if backend != "auto":
        return backend, lang if lang is not None else ("en-US" if backend == "apple" else "auto")
    from . import speech_analysis

    if lang == "auto":
        return "mlx", lang
    if lang not in (None, "en", "ro"):
        return "apple", lang
    locale = "ro-RO" if lang == "ro" else "en-US"
    if speech_analysis.apple_asset_status(locale)["asset_status"] == "installed":
        return "apple", locale
    return "mlx", lang or "auto"


def _mlx_setup(engine: str, *, install_runtime=False) -> str:
    from . import speech_models

    commands = []
    if install_runtime:
        commands.append(f"uv tool install {engine.replace('_', '-')}")
    download = speech_models.download_command(engine == "parakeet-mlx")
    if download:
        commands.append(download)
    setup = " && ".join(commands)
    hint = f"Run {setup}." if setup else "Set PARAKEET_MODEL to a model already in the local cache."
    return f"{hint} See hit doctor --human for local speech readiness."


def transcribe_file(path: Path, lang="auto", out: Path | None = None, runner=None, *,
                    backend="mlx", install_asset=False) -> dict:
    path = _file(path)
    out = _output(out, path, overwrite=False) if out is not None else None
    if not _streams(_probe(path))[1]:
        raise store.HitError("no_audio", "input has no audio stream to transcribe")
    if install_asset and backend != "apple":
        raise store.HitError("invalid_payload", "select --backend apple to install an Apple speech asset")
    backend, lang = _speech_route(backend, lang)
    if backend == "apple":
        from . import speech_analysis

        result = speech_analysis.transcribe_apple(path, lang, install_asset=install_asset, runner=runner)
        words = _words(result)
        output = {**result, "words": words, "engine": "apple-speech", "language": lang}
        if out is not None:
            _write(out, json.dumps(output, ensure_ascii=False, indent=2) + "\n", overwrite=False)
        return {**output, "file": str(out) if out else None}
    if backend != "mlx":
        raise store.HitError("invalid_payload", "transcription backend must be auto, apple or mlx")
    if lang not in ("en", "ro", "auto"):
        raise store.HitError("invalid_payload", "lang must be en, ro or auto for MLX")
    engine = "parakeet-mlx" if lang == "en" else "mlx_whisper"
    try:
        tool = _tool(engine)
    except store.HitError as exc:
        if exc.code != "missing_tool":
            raise
        raise store.HitError("missing_tool", f"{engine} is unavailable. {_mlx_setup(engine, install_runtime=True)}") from None
    with tempfile.TemporaryDirectory(prefix="hit-transcribe-") as directory:
        command = [tool, str(path), "--output-dir", directory, "--output-format", "json"]
        if engine == "parakeet-mlx":
            command += ["--output-template", "transcript"]
        else:
            command += ["--model", MLX_WHISPER_MODEL, "--word-timestamps", "True",
                        "--output-name", "transcript", "--verbose", "False"]
            if lang != "auto":
                command += ["--language", lang]
        env = dict(os.environ, HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
        try:
            _run(command, runner, env=env, error_stdout=True)
        except store.HitError as exc:
            message = str(exc)
            missing_cache = ("LocalEntryNotFoundError" in message
                             or "Cannot find an appropriate cached snapshot" in message
                             or ("Error loading model" in message and "No such file" in message))
            if not missing_cache:
                raise
            raise store.HitError("missing_model", f"{engine} needs a cached speech model. {_mlx_setup(engine)}") from None
        raw = Path(directory) / "transcript.json"
        if not raw.is_file():
            raise store.HitError("invalid_transcript", f"{engine} did not produce transcript.json")
        try:
            words = _transcript(_json(raw), engine)
        except (AttributeError, TypeError, KeyError):
            raise store.HitError("invalid_transcript", f"{engine} returned malformed word data") from None
    if out is not None:
        _write(out, json.dumps({"words": words}, ensure_ascii=False, indent=2) + "\n", overwrite=False)
    return {"words": words, "engine": engine, "language": lang, "file": str(out) if out else None}


# Beat-sheet drawing follows social/tools/reel.py.
COLORS = {"text": "F2F4F7", "dim": "7A8594", "accent": "4ADE80", "warn": "FF5C5C",
          "window": "151B23", "bar": "1F2732"}
CARD_FONT, CARD_WIDTH_FACTOR = "Avenir Next Condensed", 0.40   # heavy weight, measured on screen
TERM_FONT, TERM_WIDTH_FACTOR = "Menlo", 0.517
CARD_MAX_WIDTH, CARD_CENTER_Y = 900, 760
TERM = {"x0": 60, "x1": 1020, "y0": 430, "bar": 78, "pad": 44, "size": 42, "line": 68}
TYPE_STEP = 0.045   # seconds per typed character


def ass_color(name: str) -> str:
    rgb = COLORS.get(name, name)
    return f"&H{rgb[4:6]}{rgb[2:4]}{rgb[0:2]}&"


def card(beat: dict) -> list[str]:
    lines = beat["lines"]
    sizes = []
    for line in lines:
        size = line.get("size", 120)
        fit = CARD_MAX_WIDTH / (max(len(line["text"]), 1) * CARD_WIDTH_FACTOR)
        sizes.append(max(1, int(min(size, fit))))
    gap = 1.02
    y = beat.get("y", CARD_CENTER_Y) - sum(s * gap for s in sizes) / 2
    out = []
    for line, size in zip(lines, sizes):
        y += size * gap / 2
        start = beat["start"] + line.get("at", 0)
        pop = (f"{{\\an5\\pos({W // 2},{y:.0f})\\fs{size}\\c{ass_color(line.get('color', 'text'))}"
               f"\\fscx82\\fscy82\\alpha&HFF&\\t(0,130,\\fscx100\\fscy100\\alpha&H00&)\\fad(0,90)}}")
        out.append(event(start, beat["end"], "Card", pop + clean(line["text"])))
        y += size * gap / 2
    return out


def rounded_box(x0, y0, x1, y1, r) -> str:
    return (f"m {x0 + r} {y0} l {x1 - r} {y0} b {x1} {y0} {x1} {y0} {x1} {y0 + r} "
            f"l {x1} {y1 - r} b {x1} {y1} {x1} {y1} {x1 - r} {y1} "
            f"l {x0 + r} {y1} b {x0} {y1} {x0} {y1} {x0} {y1 - r} "
            f"l {x0} {y0 + r} b {x0} {y0} {x0} {y0} {x0 + r} {y0}")


def terminal(beat: dict) -> list[str]:
    t = TERM
    start, end = beat["start"], beat["end"]
    rows = 1 + len(beat.get("output", []))
    y1 = t["y0"] + t["bar"] + t["pad"] * 2 + rows * t["line"]
    draw = lambda shape, colour: (f"{{\\an7\\pos(0,0)\\p1\\bord0\\shad0\\c{ass_color(colour)}"
                                  f"\\fad(120,90)}}{shape}{{\\p0}}")
    out = [event(start, end, "Term", draw(rounded_box(t["x0"], t["y0"], t["x1"], y1, 28), "window"), 0),
           event(start, end, "Term", draw(rounded_box(t["x0"], t["y0"], t["x1"], t["y0"] + t["bar"], 28), "bar"), 0)]
    for i, colour in enumerate(("FF5F57", "FEBC2E", "28C840")):
        out.append(event(start, end, "Term",
                         f"{{\\an5\\pos({t['x0'] + 52 + i * 44},{t['y0'] + t['bar'] // 2})\\fs34"
                         f"\\c{ass_color(colour)}\\fad(120,90)}}●"))
    if beat.get("title"):
        out.append(event(start, end, "Term",
                         f"{{\\an5\\pos({W // 2},{t['y0'] + t['bar'] // 2})\\fs30\\c{ass_color('dim')}"
                         f"\\fad(120,90)}}{clean(beat['title'])}"))

    x, y = t["x0"] + t["pad"], t["y0"] + t["bar"] + t["pad"]
    place = f"{{\\an7\\pos({x},{y})}}"
    prompt = f"{{\\c{ass_color('accent')}}}$ {{\\c{ass_color('text')}}}"
    command = beat["command"]
    typing_from = start + beat.get("type_at", 0.35)
    out.append(event(start, typing_from, "Term", place + prompt + "█"))
    for n in range(1, len(command) + 1):
        a = typing_from + (n - 1) * TYPE_STEP
        if a >= end:
            break
        b = min(typing_from + n * TYPE_STEP, end) if n < len(command) else end
        cursor = "█" if n < len(command) else ""
        out.append(event(a, b, "Term", place + prompt + clean(command[:n]) + cursor))
    for row, line in enumerate(beat.get("output", []), 1):
        when = start + line["at"]
        body = (f"{{\\an7\\pos({x},{y + row * t['line']})\\c{ass_color(line.get('color', 'text'))}"
                f"\\alpha&HFF&\\t(0,90,\\alpha&H00&)}}{clean(line['text'])}")
        out.append(event(when, end, "Term", body))
    return out



def _validate_sheet(sheet: dict) -> None:
    beats = sheet.get("beats")
    if not isinstance(beats, list) or not beats:
        raise store.HitError("invalid_payload", "sheet needs a nonempty beats list")
    if not isinstance(sheet.get("tag", ""), str):
        raise store.HitError("invalid_payload", "tag must be text")
    for beat in beats:
        if not isinstance(beat, dict) or beat.get("type") not in ("card", "terminal"):
            raise store.HitError("invalid_payload", "every beat must have type card or terminal")
        start, end = _number(beat.get("start")), _number(beat.get("end"))
        if start is None or end is None or start < 0 or end <= start:
            raise store.HitError("invalid_payload", "every beat needs finite times with 0 <= start < end")
        beat["start"], beat["end"] = start, end
        if beat["type"] == "card":
            lines = beat.get("lines")
            y = _number(beat.get("y", CARD_CENTER_Y))
            if y is None:
                raise store.HitError("invalid_payload", "card y must be finite")
            beat["y"] = y
        else:
            if not isinstance(beat.get("command"), str) or not isinstance(beat.get("title", ""), str):
                raise store.HitError("invalid_payload", "terminal command and title must be text")
            type_at = _number(beat.get("type_at", 0.35))
            if type_at is None or not 0 <= type_at < end - start:
                raise store.HitError("invalid_payload", "terminal type_at must fall inside its beat")
            beat["type_at"] = type_at
            lines = beat.get("output", [])
        if not isinstance(lines, list):
            raise store.HitError("invalid_payload", "beat lines/output must be a list")
        for line in lines:
            if not isinstance(line, dict) or not isinstance(line.get("text"), str):
                raise store.HitError("invalid_payload", "every line needs text")
            at = _number(line.get("at", 0))
            size = _number(line.get("size", 120))
            colour = line.get("color", "text")
            if at is None or not 0 <= at < end - start or size is None or size <= 0:
                raise store.HitError("invalid_payload", "line at must fall inside its beat and size must be positive")
            if not isinstance(colour, str) or colour not in COLORS and not re.fullmatch(r"[0-9A-Fa-f]{6}", colour):
                raise store.HitError("invalid_payload", "line color must be a named colour or six hexadecimal digits")
            line["at"], line["size"] = at, size


def build_ass(sheet: dict) -> tuple[str, float]:
    _validate_sheet(sheet)
    duration = max(b["end"] for b in sheet["beats"])
    head = _ass_head(
        f"Style: Card,{CARD_FONT},120,&H00F7F4F2,&H00F7F4F2,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1\n"
        f"Style: Term,{TERM_FONT},{TERM['size']},&H00F7F4F2,&H00F7F4F2,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1")
    events = []
    if sheet.get("tag"):
        events.append(event(0, duration, "Term",
                            f"{{\\an5\\pos({W // 2},285)\\fs32\\c{ass_color('dim')}}}{clean(sheet['tag'])}"))
    for beat in sheet["beats"]:
        events += card(beat) if beat["type"] == "card" else terminal(beat)
    return head + "\n".join(events) + "\n", duration


def card_file(path: Path, out: Path) -> dict:
    ass, duration = build_ass(_json(path))
    tool = _ffmpeg({"gradients", "noise", "ass", "format", "anullsrc"})
    out = _output(out, path)
    with tempfile.TemporaryDirectory(prefix="hit-card-") as directory:
        ass_path = Path(directory) / "card.ass"
        ass_path.write_text(ass, encoding="utf-8")
        background = (f"gradients=s={W}x{H}:r={FPS}:d={duration}:c0=0x0A0E13:c1=0x18222F:"
                      f"x0=0:y0=0:x1={W}:y1={H}:speed=0.012")
        filters = f"noise=alls=4:allf=t,ass=filename='{ass_path}',format=yuv420p"
        command = [tool, "-y", "-v", "error", "-f", "lavfi", "-i", background,
                   "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", str(duration),
                   "-map", "0:v:0", "-map", "1:a:0", "-vf", filters]
        return _encode(command, out)


def human(data: dict) -> str:
    if "checks" in data:
        lines = [f"{'PASS' if data['ok'] else 'FAIL'}  {data['file']}",
                 f"  {data['width']}x{data['height']}  {data['fps']} fps  "
                 f"{data['seconds']} seconds  {data['megabytes']:.2f} MB",
                 f"  60-second boost limit: {'within' if data['boostable'] else 'outside or unknown'}"]
        lines += [f"  {'pass' if passed else 'FAIL'}  {name}" for name, passed in data["checks"].items()]
        lines += [f"  ! {warning}" for warning in data["warnings"]]
        return "\n".join(lines)
    return json.dumps(data, indent=2, ensure_ascii=False)


def run(args):
    if args.command not in COMMANDS:
        return None
    try:
        if args.command == "check":
            data = check_file(args.file)
        elif args.command == "render":
            data = render_file(args.input, args.out, args.captions, args.start, args.end, args.fit, args.mute,
                               args.text)
        elif args.command == "captions":
            data = captions_file(args.words, args.out, args.max_words, args.style)
        elif args.command == "transcribe":
            data = transcribe_file(args.media, args.lang, args.out, backend=args.backend,
                                   install_asset=args.install_asset)
        else:
            data = card_file(args.sheet, args.out)
    except OSError as exc:
        raise store.HitError("io_error", str(exc)) from None
    return args.command, data, human
