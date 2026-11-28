"""Render restrained depth-driven motion from a local Core ML model."""
from __future__ import annotations

import json
import math
import sys
import tempfile
from pathlib import Path

from . import ext_media, parallax_setup, store

COMMANDS = {
    "effect setup": "Prepare the local Core ML parallax effect",
    "effect parallax": "Move a still image by estimated depth using a local Core ML model",
}
MOTIONS = {"subtle": 0.008, "visible": 0.024, "strong": 0.04}


def register(actions, common) -> None:
    setup = actions.add_parser("setup", parents=[common], help=COMMANDS["effect setup"])
    setup.add_argument("tool", choices=("parallax",), default="parallax", nargs="?")
    setup.add_argument("--archive", type=Path, help="use the pinned Apple model archive already on disk")
    parser = actions.add_parser("parallax", parents=[common], help=COMMANDS["effect parallax"])
    parser.add_argument("input", type=Path, help="still image")
    parser.add_argument("--model", type=Path, help="override the local Core ML model prepared by effect setup")
    parser.add_argument("--out", type=Path, required=True, help="output MP4")
    motion = parser.add_mutually_exclusive_group()
    motion.add_argument("--motion", choices=tuple(MOTIONS), default="subtle",
                        help="depth motion at 0.8%%, 2.4%%, or 4%% of the short side (default subtle)")
    motion.add_argument("--strength", type=float,
                        help="peak near-to-far disparity as a fraction of the short side, 0 to 0.05")
    parser.add_argument("--seconds", type=int, default=4, help="clip duration in seconds (default 4)")
    parser.add_argument("--python", type=Path, help="override the prepared media Python interpreter")


def parallax_file(source: Path, out: Path, model: Path | None = None, *, strength: float = 0.008, seconds: int = 4,
                  python: Path | None = None) -> dict:
    """Animate a still and return the Reel export and warp measurements."""
    if not 3 <= seconds <= 900:
        raise store.HitError("invalid_payload", "duration must be between 3 and 900 seconds")
    return _render(source, out, model, strength, seconds, python, lossless=False)


def parallax_intermediate(source: Path, out: Path, *, strength: float = 0.008, seconds: float = 4,
                          model: Path | None = None, python: Path | None = None) -> dict:
    """Render a lossless, audio-free FFV1 Matroska clip for a subsequent edit."""
    if not 0 < seconds <= 900:
        raise store.HitError("invalid_payload", "intermediate duration must be above 0 and at most 900 seconds")
    return _render(source, out, model, strength, seconds, python, lossless=True)


def _render(source: Path, out: Path, model: Path | None, strength: float, seconds: float,
            python: Path | None, *, lossless: bool) -> dict:
    if not 0 <= strength <= 0.05:
        raise store.HitError("invalid_payload", "strength must be between 0 and 0.05")
    source = ext_media._file(source)
    out = out.expanduser()
    if out.exists() or out.is_symlink():
        raise store.HitError("output_exists", f"choose a new output file: {out}")
    try:
        prepared = parallax_setup.installed()
    except store.HitError:
        if model is None:
            raise
        prepared = {}
    model = model or prepared["compiled_model"]
    model = model.expanduser().resolve()
    if not model.is_dir() or model.suffix not in {".mlpackage", ".mlmodelc"}:
        raise store.HitError("invalid_payload", "--model must be a local .mlpackage or .mlmodelc directory")
    if out.resolve().is_relative_to(model):
        raise store.HitError("invalid_payload", "--out must be outside the model directory")

    # Resolving the interpreter symlink would leave its virtual environment.
    interpreter = str(python.expanduser().absolute()) if python is not None else str(prepared.get("python", sys.executable))
    parallax_setup.verify_python(interpreter)
    ffmpeg = ext_media._ffmpeg({"pad"} if lossless else {"anullsrc", "pad"})
    out = ext_media._output(out, source)
    frames = max(1, math.ceil(seconds * ext_media.FPS - 1e-9))
    expected_seconds = frames / ext_media.FPS
    with tempfile.TemporaryDirectory(prefix=".hit-parallax-", dir=out.parent) as directory:
        temp = Path(directory)
        executable = prepared.get("infer")
        if executable is None:
            executable = temp / "infer-depth"
            ext_media._run([parallax_setup.swift_compiler(), "-O", str(parallax_setup.swift_source()),
                            "-o", str(executable)])
        depth = temp / "depth.f32"
        report = temp / "report.json"
        timings = ext_media._run([str(executable), str(model), str(source), str(depth)]).stdout
        work = {
            "source": str(source), "depth": str(depth), "report": str(report), "ffmpeg": ffmpeg,
            "strength": strength, "frames": frames, "fps": ext_media.FPS, "audio": not lossless,
            "width": ext_media.W, "height": ext_media.H,
        }
        staged = temp / ("parallax.mkv" if lossless else "parallax.mp4")
        encoding = (["-c:v", "ffv1", "-level", "3", "-pix_fmt", "bgr0", "-f", "matroska"]
                    if lossless else ext_media._encoding())
        worker = Path(__file__).resolve().with_name("parallax_warp.py")
        ext_media._run([interpreter, str(worker), json.dumps(work), *encoding, str(staged)])
        result = _check_intermediate(staged, expected_seconds) if lossless else ext_media.check_file(staged)
        result["parallax"] = json.loads(report.read_text(encoding="utf-8"))
        result["parallax"]["model"] = str(model)
        result["parallax"]["coreml_ms"] = {key: float(value) for key, value in
                                          (line.split("=", 1) for line in timings.splitlines())}
        try:
            out.hardlink_to(staged)
        except FileExistsError:
            raise store.HitError("output_exists", f"choose a new output file: {out}") from None
    result["file"] = str(out)
    return result


def _check_intermediate(path: Path, seconds: float) -> dict:
    probe = ext_media._probe(path)
    video, audio = ext_media._streams(probe)
    measured = ext_media._number(probe.get("format", {}).get("duration"))
    if (video.get("codec_name") != "ffv1" or video.get("pix_fmt") != "bgr0" or audio
            or video.get("width") != ext_media.W or video.get("height") != ext_media.H
            or video.get("avg_frame_rate") != f"{ext_media.FPS}/1"
            or measured is None or not math.isclose(measured, seconds, abs_tol=0.002)):
        raise store.HitError("invalid_media", "parallax intermediate failed video format or duration checks")
    return {"ok": True, "width": ext_media.W, "height": ext_media.H, "video_codec": "ffv1",
            "fps": ext_media.FPS, "seconds": seconds}


def run(args):
    if args.command != "effect" or args.action not in {"parallax", "setup"}:
        return None
    try:
        if args.action == "setup":
            return "effect setup", parallax_setup.setup(args.archive), ext_media.human
        strength = args.strength if args.strength is not None else MOTIONS[args.motion]
        result = parallax_file(args.input, args.out, args.model, strength=strength, seconds=args.seconds,
                               python=args.python)
    except OSError as exc:
        raise store.HitError("io_error", str(exc)) from None
    return "effect parallax", result, ext_media.human
