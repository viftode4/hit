"""Render local HyperFrames compositions using an explicitly installed runtime."""
from __future__ import annotations

from argparse import ArgumentTypeError
import errno
import hashlib
import json
import os
import platform
import shutil
import subprocess
import tempfile
import time
from fractions import Fraction
from pathlib import Path

from . import ext_media, store

COMMANDS = {
    "graphics setup": "Install the pinned HyperFrames runtime and locate its local GSAP asset",
    "graphics render": "Render an HTML motion graphics project to MP4 using local Chrome",
}
REGISTRY = "https://registry.npmjs.org/"
BUNDLE = Path(__file__).with_name("graphics_runtime")
CLI_PATH = Path("node_modules/hyperframes/bin/hyperframes.mjs")
GSAP_PATH = Path("node_modules/gsap/dist/gsap.min.js")
RENDER_PREFERENCES = {"HYPERFRAMES_NO_TELEMETRY": "1", "HYPERFRAMES_NO_UPDATE_CHECK": "1", "DO_NOT_TRACK": "1"}


def register(sub, common, account) -> None:
    group = sub.add_parser("graphics", parents=[common], help="Render HTML motion graphics locally")
    actions = group.add_subparsers(dest="action", required=True)
    setup_parser = actions.add_parser("setup", parents=[common], help=COMMANDS["graphics setup"])
    setup_parser.add_argument("--offline", action="store_true", help="install only from the local npm cache")
    render_parser = actions.add_parser("render", parents=[common], help=COMMANDS["graphics render"])
    render_parser.add_argument("project", type=Path, help="project directory containing index.html")
    render_parser.add_argument("--out", type=Path, required=True, help="new MP4 file")
    render_parser.add_argument("--fps", type=_fps, help="frame rate from 1 to 240, e.g. 30 or 30000/1001")
    render_parser.add_argument("--quality", choices=("draft", "looks", "delivery"), default="looks")
    for parser in (setup_parser, render_parser):
        parser.add_argument("--browser", type=Path, help="Chrome, Chromium or chrome-headless-shell executable")


def _fps(value: str) -> str:
    try:
        rate = Fraction(value)
    except (ValueError, ZeroDivisionError):
        raise ArgumentTypeError("expected an integer or a rational frame rate") from None
    if rate < 1 or rate > 240:
        raise ArgumentTypeError("frame rate must be between 1 and 240")
    return str(rate)


def _cache() -> Path:
    cache = Path.home() / "Library" / "Caches" if platform.system() == "Darwin" else Path(
        os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    )
    lock_digest = hashlib.sha256((BUNDLE / "package-lock.json").read_bytes()).hexdigest()[:16]
    return cache / "hit-studio" / "hyperframes" / f"{platform.machine()}-{lock_digest}"


def _node() -> str:
    executable = ext_media._tool("node")
    version = ext_media._run([executable, "--version"]).stdout.strip()
    major, minor, *_ = version.removeprefix("v").split(".") + ["", ""]
    if not (major.isdecimal() and minor.isdecimal()) or (int(major), int(minor)) < (22, 12):
        raise store.HitError("missing_tool", f"The pinned runtime requires Node.js 22.12 or newer. Found {version}.")
    return executable


def _browser(explicit: Path | None) -> Path:
    configured = explicit or os.environ.get("HYPERFRAMES_BROWSER_PATH") or os.environ.get(
        "PRODUCER_HEADLESS_SHELL_PATH"
    )
    if configured:
        path = Path(configured).expanduser().resolve()
        if path.is_file() and os.access(path, os.X_OK):
            return path
        raise store.HitError("missing_tool", f"Chrome executable is unavailable at {path}. Set --browser to its path.")

    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome-headless-shell"):
        if path := shutil.which(name):
            return Path(path)
    if platform.system() == "Darwin":
        for root in (Path("/Applications"), Path.home() / "Applications"):
            for name in ("Google Chrome", "Chromium"):
                path = root / f"{name}.app" / "Contents" / "MacOS" / name
                if path.is_file() and os.access(path, os.X_OK):
                    return path
    raise store.HitError("missing_tool", "Install Chrome or Chromium, or set --browser to an existing executable.")


def _ready(cache: Path) -> bool:
    return (cache / CLI_PATH).is_file() and (cache / GSAP_PATH).is_file()


def setup(*, browser: Path | None = None, offline: bool = False) -> dict:
    _node()
    chrome = _browser(browser)
    ext_media._tool("ffmpeg")
    ext_media._tool("ffprobe")
    cache = _cache()
    reused = _ready(cache)
    if not reused:
        npm = ext_media._tool("npm")
        cache.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".hit-install-", dir=cache.parent) as temp:
            staged = Path(temp) / "runtime"
            staged.mkdir()
            for name in ("package.json", "package-lock.json"):
                shutil.copyfile(BUNDLE / name, staged / name)
            command = [npm, "ci", "--registry", REGISTRY, "--no-audit", "--no-fund", "--ignore-scripts"]
            if offline:
                command.append("--offline")
            try:
                ext_media._run(command, cwd=staged)
            except store.HitError as exc:
                hint = "Run hit graphics setup without --offline to populate the npm cache." if offline else (
                    "Check that npm can reach registry.npmjs.org, then retry hit graphics setup."
                )
                raise store.HitError("graphics_setup_failed", f"{exc.message}\n{hint}") from None
            if not _ready(staged):
                raise store.HitError("graphics_setup_failed", f"npm did not install HyperFrames and GSAP into {staged}.")
            try:
                staged.rename(cache)
            except OSError as exc:
                if exc.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                    raise
                if not _ready(cache):
                    raise store.HitError(
                        "graphics_setup_failed", f"Move the incomplete runtime at {cache} aside and retry setup."
                    ) from None
                reused = True
    versions = json.loads((BUNDLE / "package.json").read_text(encoding="utf-8"))["dependencies"]
    return {
        "runtime": str(cache), "hyperframes": versions["hyperframes"], "gsap": versions["gsap"],
        "gsap_asset": str(cache / GSAP_PATH), "browser": str(chrome), "registry": REGISTRY, "reused": reused,
    }


def render(project: Path, out: Path, *, browser: Path | None = None,
           fps: str | None = None, quality: str = "looks") -> dict:
    project = project.expanduser().resolve()
    if not (project / "index.html").is_file():
        raise store.HitError("invalid_payload", f"Choose a HyperFrames project directory with index.html: {project}")
    out = out.expanduser()
    out = out.parent.resolve() / out.name
    if out.suffix.lower() != ".mp4":
        raise store.HitError("invalid_payload", "Choose a new .mp4 output file.")
    if out.exists() or out.is_symlink():
        raise store.HitError("output_exists", f"Choose a new output file: {out}")
    cache = _cache()
    if not _ready(cache):
        raise store.HitError("missing_runtime", "Run hit graphics setup to install HyperFrames before rendering.")
    chrome = _browser(browser)
    env = {
        **os.environ,
        "HYPERFRAMES_BROWSER_PATH": str(chrome),
        **RENDER_PREFERENCES,
        "NO_COLOR": "1",
        "HYPERFRAMES_FFMPEG_PATH": ext_media._tool("ffmpeg"),
        "HYPERFRAMES_FFPROBE_PATH": ext_media._tool("ffprobe"),
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix=".hit-graphics-", dir=out.parent) as scratch:
        staged = Path(scratch) / "render.mp4"
        command = [
            _node(), str(cache / CLI_PATH), "render", str(project), "--strict",
            "--quality", quality, "--output", str(staged),
        ]
        if fps is not None:
            command.extend(["--fps", fps])
        result = subprocess.run(command, cwd=project, env=env, text=True, errors="replace",
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if result.returncode:
            detail = result.stdout.strip()[-4000:]
            raise store.HitError("graphics_render_failed", f"HyperFrames exited with status {result.returncode}.\n{detail}")
        if not staged.is_file():
            raise store.HitError("graphics_render_failed", "HyperFrames completed without writing an MP4.")
        probe = ext_media._probe(staged)
        video, audio = ext_media._streams(probe)
        if not video:
            raise store.HitError("invalid_media", "The HyperFrames output contains no video stream.")
        try:
            fps_number = _fps(video.get("avg_frame_rate", ""))
        except ArgumentTypeError:
            raise store.HitError("invalid_media", "The HyperFrames output has no valid frame rate.") from None
        seconds = ext_media._number(probe.get("format", {}).get("duration"))
        if seconds is None or seconds <= 0:
            raise store.HitError("invalid_media", "The HyperFrames output has no positive duration.")
        try:
            out.hardlink_to(staged)
        except FileExistsError:
            raise store.HitError("output_exists", f"Choose a new output file: {out}") from None
    frames = video.get("nb_frames", "")
    return {
        "file": str(out), "project": str(project), "strict": True, "quality": quality,
        "width": video["width"], "height": video["height"], "fps": float(Fraction(fps_number)),
        "frames": int(frames) if frames.isdecimal() else None,
        "duration": seconds,
        "video_codec": video.get("codec_name"), "audio_codec": audio.get("codec_name"),
        "render_seconds": round(time.monotonic() - start, 2),
    }


def run(args):
    if args.command != "graphics":
        return None
    try:
        if args.action == "setup":
            data = setup(browser=args.browser, offline=args.offline)
            return "graphics setup", data, lambda result: (
                f"HyperFrames {result['hyperframes']} at {result['runtime']}\n"
                f"Chrome: {result['browser']}\nLocal GSAP {result['gsap']}: {result['gsap_asset']}"
            )
        data = render(args.project, args.out, browser=args.browser, fps=args.fps, quality=args.quality)
    except OSError as exc:
        raise store.HitError("io_error", str(exc)) from None
    return "graphics render", data, lambda result: (
        f"{result['file']} ({result['width']}×{result['height']}, {result['fps']:g} fps, {result['duration']:g}s)"
    )
